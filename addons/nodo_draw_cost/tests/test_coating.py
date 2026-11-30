import copy
import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.addons.nodo_draw.models import specification, workbench


def coating_face(part, index, side, area):
    return dict(id=f'{part}:{index:03d}', side=side, name=side, area_mm2=area, view='door')


GEOMETRY = dict(signature='geometry-1', parts=[
    dict(id='door', name='左门板', code='AE04.1000.700.01', signature='door-original', faces=[
        coating_face('door', 1, 'outer', 250_000), coating_face('door', 2, 'inner', 240_000)]),
    dict(id='mount', name='安装板', code='AE03', signature='mount-original',
         faces=[coating_face('mount', 1, 'outer', 500_000)]),
])
READY = dict(default_rate='RAL7035|gloss', parts={'door': {
    'door:001': 'RAL7035|gloss', 'door:002': 'RAL5015|orange',
}, 'mount': {}})


@tagged('nodo', 'post_install', '-at_install')
class TestCoating(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.engineer = new_test_user(cls.env, login='coating.unit@nodo.test',
                                     groups='nodo_base.group_role_engineering')
        cls.sales = new_test_user(cls.env, login='coating.sale@nodo.test', groups='nodo_base.group_role_sales')
        cls.costing = new_test_user(cls.env, login='coating.prices@nodo.test', groups='nodo_base.group_role_costing')
        cls.company = cls.env.company
        designs = cls.env['nodo.draw.design']
        sample = next(item for item in specification.SAMPLES if item['source'] == 'AE-202')
        cls.design = designs.browse(designs.handoff_bom(sample)['design_id']).with_user(cls.engineer)
        cls.book = cls.env['nodo.cost.coating.price']
        cls.grey = cls.book.create(dict(color_code='ral 7035', color_name='浅灰', finish='gloss', price_per_m2=10))
        cls.blue = cls.book.create(dict(color_code='RAL5015', color_name='天蓝', finish='orange', price_per_m2=16))

    @contextmanager
    def geometry(self):
        design = self.design
        with tempfile.TemporaryDirectory() as directory, patch.object(workbench, 'EXCHANGE', Path(directory)), \
                patch.object(workbench, 'online', return_value=True):
            model = self.env['nodo.draw.job'].browse(
                design.preview_cabinet(design.edit_number, design.workspace()['settings'], 'cabinet'))
            model._folder().mkdir()
            (model._folder() / 'status.json').write_text(json.dumps({
                'state': 'done', 'files': {'mesh': 'mesh.json'}}), encoding='utf-8')
            geometry_id = design.request_coating_geometry(design.edit_number, model.id)
            self.assertEqual(design.request_coating_geometry(design.edit_number, model.id), geometry_id)
            job = self.env['nodo.draw.job'].browse(geometry_id)
            output = job._folder() / ('run-' + 'a' * 32)
            output.mkdir(parents=True)
            (output / 'coating.json').write_text(json.dumps(GEOMETRY), encoding='utf-8')
            (job._folder() / 'status.json').write_text(json.dumps({
                'state': 'done', 'run': output.name, 'files': {'coating': 'coating.json', 'mesh': 'mesh.json'},
            }), encoding='utf-8')
            yield geometry_id, output / 'coating.json'

    def test_saved_coating_prices_use_each_face_once(self):
        with self.geometry() as (geometry_id, _path):
            before = self.design.read_coating(geometry_id)
            self.assertEqual((before['report']['pending'], before['report']['total']), (2, None))
            result = self.design.save_coating(self.design.edit_number, geometry_id, 0, READY)
            self.assertEqual(result['plan'], READY)
            self.assertEqual(result['revision'], 1)
            self.assertEqual((result['report']['area'], result['report']['total']), (.49, 6.34))
            self.assertEqual([row['amount'] for row in result['report']['rows']], [2.50, 3.84, 0])
            with self.assertRaisesRegex(UserError, '另一窗口'):
                self.design.save_coating(self.design.edit_number, geometry_id, 0, READY)
            self.assertEqual(self.design.read_coating(geometry_id)['plan'], READY)

    def test_incomplete_and_wrong_geometry_never_price_as_zero(self):
        with self.geometry() as (geometry_id, path):
            wrong = copy.deepcopy(READY)
            wrong['parts']['door']['mount:001'] = 'RAL7035|gloss'
            with self.assertRaisesRegex(UserError, '喷涂面已变化'):
                self.design.save_coating(self.design.edit_number, geometry_id, 0, wrong)
            self.design.save_coating(self.design.edit_number, geometry_id, 0, READY)
            self.blue.active = False
            data = self.design.read_coating(geometry_id)
            self.assertEqual(data['report']['missing'], 1)
            self.assertEqual(data['report']['subtotal'], 2.50)
            with self.assertRaisesRegex(UserError, '原料单价'):
                self.design.save_coating_version(self.design.edit_number, geometry_id, data['fingerprint'])
            changed = copy.deepcopy(GEOMETRY)
            changed['signature'] = 'geometry-2'
            changed['parts'][0]['signature'] = 'door-updated'
            path.write_text(json.dumps(changed), encoding='utf-8')
            refreshed = self.design.read_coating(geometry_id)
            self.assertTrue(refreshed['stale'])
            self.assertEqual(refreshed['report']['pending'], 1)
            self.assertEqual(refreshed['plan']['parts'], {'mount': {}})

    def test_version_keeps_model_faces_and_prices(self):
        with self.geometry() as (geometry_id, _path):
            data = self.design.save_coating(self.design.edit_number, geometry_id, 0, READY)
            save = self.design.save_coating_version
            args = (self.design.edit_number, geometry_id)
            first = save(*args, data['fingerprint'])
            self.assertEqual(first, save(*args, data['fingerprint']))
            self.grey.price_per_m2 = 11
            with self.assertRaisesRegex(UserError, '价格已变化'):
                save(*args, data['fingerprint'])
            second = save(*args, self.design.read_coating(geometry_id)['fingerprint'])
        v1 = self.design.read_coating_version(first['id'])
        v2 = self.design.read_coating_version(second['id'])
        self.assertEqual((v1['snapshot']['total'], v2['snapshot']['total']), (6.34, 6.59))
        self.assertEqual((v1['snapshot']['plan'], v1['snapshot']['geometry']), (READY, 'geometry-1'))
        self.assertEqual(v2['changes']['delta'], .25)
        self.assertEqual([row['name'] for row in v2['changes']['rows']], ['左门板'])
        with self.assertRaises(AccessError):
            self.design.with_user(self.sales).read_coating_version(first['id'])

    def test_effective_prices_and_company_roles(self):
        self.assertEqual(self.grey.color_code, 'RAL7035')
        with self.assertRaises(AccessError):
            self.grey.with_user(self.engineer).price_per_m2 = 20
        with self.assertRaises(ValidationError):
            self.grey.with_user(self.costing).price_per_m2 = 0
        other = self.env['res.company'].create({'name': 'NODO 喷涂实验室'})
        self.book.create(dict(company_id=other.id, color_code='RAL7035', color_name='浅灰',
                              finish='gloss', price_per_m2=999))
        self.book.create(dict(color_code='RAL7035', color_name='浅灰', finish='gloss',
                              effective_from='2099-12-31', price_per_m2=50))
        rates = self.book.with_user(self.engineer)._coating_rates(self.company)
        self.assertEqual(rates['RAL7035|gloss']['price'], 10)
        self.assertEqual(self.book.with_user(self.costing)._coating_rates(self.company)['RAL5015|orange']['price'], 16)

    def test_template_rebinds_named_main_faces_with_current_area_and_prices(self):
        design = self.design
        with self.geometry() as (geometry_id, path):
            edit = design.edit_number
            original = design.save_coating(edit, geometry_id, 0, READY)
            v1 = design.save_coating_version(edit, geometry_id, original['fingerprint'])
            template = design.save_coating_template(edit, geometry_id, 1, '双门内外双色', '同版范围复核')
            self.assertEqual((template['source'], template['edit'], template['note']), ('AE-202', edit, '同版范围复核'))
            self.assertEqual(design.read_coating(geometry_id)['templates'], [template])

            changed = copy.deepcopy(GEOMETRY)
            changed['signature'] = 'geometry-2'
            changed['parts'][0].update(code='AE04.1000.800.01', signature='door-taller', faces=[
                coating_face('door', 4, 'outer', 300_000), coating_face('door', 5, 'inner', 288_000),
                coating_face('door', 6, 'other', 10_000),
            ])
            path.write_text(json.dumps(changed), encoding='utf-8')
            self.grey.price_per_m2 = 11
            preview = design.preview_coating_template(geometry_id, template['id'])
            self.assertTrue(design.read_coating(geometry_id)['stale'])
            self.assertEqual(preview['issues'], {})
            self.assertEqual(preview['plan']['parts'], {'door': {'door:004': 'RAL7035|gloss',
                                                               'door:005': 'RAL5015|orange'}, 'mount': {}})
            self.assertEqual((preview['report']['area'], preview['report']['total']), (.588, 7.91))
            with self.assertRaisesRegex(UserError, '重新预览'):
                design.apply_coating_template(edit, geometry_id, 1, template['id'], 'expired')
            applied = design.apply_coating_template(edit, geometry_id, 1, template['id'], preview['token'])
            self.assertEqual((applied['plan'], applied['template'], applied['revision']), (preview['plan'], template, 2))
            self.assertFalse(applied['stale'])
            with self.assertRaisesRegex(UserError, '另一窗口'):
                design.apply_coating_template(edit, geometry_id, 1, template['id'], preview['token'])
            v2 = design.save_coating_version(edit, geometry_id, applied['fingerprint'])
            self.assertEqual(design.read_coating_version(v1['id'])['snapshot']['total'], 6.34)
            self.assertEqual(design.read_coating_version(v2['id'])['snapshot']['template'], template)
            adjusted = design.save_coating(edit, geometry_id, 2, dict(default_rate='', parts={'door': {}, 'mount': {}}))
            self.assertTrue(adjusted['template']['adjusted'])

    def test_template_exact_other_faces_and_ambiguous_main_faces_need_review(self):
        design = self.design
        with self.geometry() as (geometry_id, path):
            edit = design.edit_number
            geometry = copy.deepcopy(GEOMETRY)
            geometry['parts'][0]['faces'].append(coating_face('door', 3, 'other', 15_000))
            path.write_text(json.dumps(geometry), encoding='utf-8')
            plan = copy.deepcopy(READY)
            plan['parts']['door']['door:003'] = 'RAL7035|gloss'
            design.save_coating(edit, geometry_id, 0, plan)
            self.blue.active = False
            template = design.save_coating_template(edit, geometry_id, 1, '折边也喷')
            preview = design.preview_coating_template(geometry_id, template['id'])
            self.assertEqual(preview['plan'], plan)
            self.assertEqual(preview['report']['missing'], 1)
            design.save_coating(edit, geometry_id, 1, READY)
            main_template = design.save_coating_template(edit, geometry_id, 2, '只喷主面')

            geometry['signature'] = 'geometry-2'
            geometry['parts'][0]['signature'] = 'door-changed'
            geometry['parts'][0]['faces'].append(coating_face('door', 4, 'outer', 8_000))
            path.write_text(json.dumps(geometry), encoding='utf-8')
            other_preview = design.preview_coating_template(geometry_id, template['id'])
            self.assertIn('其他面', other_preview['issues']['door'])
            self.assertEqual(other_preview['plan']['parts'], {'mount': {}})
            main_preview = design.preview_coating_template(geometry_id, main_template['id'])
            self.assertIn('主面无法唯一对应', main_preview['issues']['door'])
            self.assertEqual(main_preview['report']['pending'], 1)

    def test_template_requires_reviewed_parts_and_is_company_scoped(self):
        design = self.design
        templates = self.env['nodo.draw.coating.template']
        with self.geometry() as (geometry_id, _path):
            edit = design.edit_number
            with self.assertRaisesRegex(UserError, '请先保存'):
                design.save_coating_template(edit, geometry_id, 0, '未保存')
            unassigned = dict(default_rate='', parts={'door': {'door:001': ''}, 'mount': {}})
            design.save_coating(edit, geometry_id, 0, unassigned)
            with self.assertRaisesRegex(UserError, '指定颜色'):
                design.save_coating_template(edit, geometry_id, 1, '缺颜色')
            design.save_coating(edit, geometry_id, 1, READY)
            template = design.save_coating_template(edit, geometry_id, 2, '公司内双门规则')
            foreign = self.env['res.company'].create({'name': 'NODO 柜体二部'})
            outside = templates.create(dict(company_id=foreign.id, name='另一公司方案',
                                            payload=templates.browse(template['id']).payload))
            self.assertEqual(design.read_coating(geometry_id)['templates'], [template])
            with self.assertRaisesRegex(UserError, '找不到此公司'):
                design.preview_coating_template(geometry_id, outside.id)
            with self.assertRaises(AccessError):
                design.with_user(self.sales).preview_coating_template(geometry_id, template['id'])
            with self.assertRaises(AccessError):
                templates.with_user(self.engineer).create(dict(name='跳过喷涂核对'))

    def test_draft_preview_distinguishes_unset_exempt_and_missing_price(self):
        design = self.design
        with self.geometry() as (geometry_id, _path):
            unset = design.preview_coating_plan(geometry_id, dict(default_rate='', parts={'mount': {}}))
            self.assertEqual((unset['pending'], unset['total']), (1, None))
            self.assertEqual(next(row for row in unset['rows'] if row['part'] == 'mount')['scope'], '免喷')
            custom = copy.deepcopy(READY)
            custom['parts']['door']['door:002'] = 'RAL9016|gloss'
            report = design.preview_coating_plan(geometry_id, custom)
            self.assertEqual((report['area'], report['pending'], report['missing'], report['subtotal']), (.49, 0, 1, 2.50))
            self.assertIsNone(report['total'])
            self.assertEqual(design.read_coating(geometry_id)['revision'], 0)
            saved = design.save_coating(design.edit_number, geometry_id, 0, custom)
            self.assertEqual(saved['plan'], custom)
            with self.assertRaisesRegex(UserError, '原料单价'):
                design.save_coating_version(design.edit_number, geometry_id, saved['fingerprint'])

    def test_template_draft_saves_explicit_changes_and_keeps_existing_colors(self):
        design = self.design
        with self.geometry() as (geometry_id, _path):
            edit = design.edit_number
            design.save_coating(edit, geometry_id, 0, READY)
            template = design.save_coating_template(edit, geometry_id, 1, 'AE 双色方案')
            custom = copy.deepcopy(READY)
            custom['parts']['door']['door:002'] = 'RAL9016|gloss'
            del custom['parts']['mount']
            saved = design.save_coating(edit, geometry_id, 1, custom)
            preview = design.preview_coating_template(geometry_id, template['id'])
            self.assertEqual(design.read_coating(geometry_id)['plan'], custom)
            merged = copy.deepcopy(custom)
            merged['parts']['mount'] = preview['plan']['parts']['mount']
            with self.assertRaisesRegex(UserError, '重新预览'):
                design.save_coating(edit, geometry_id, saved['revision'], merged, template['id'], 'expired')
            result = design.save_coating(edit, geometry_id, saved['revision'], merged, template['id'], preview['token'])
            self.assertEqual(result['plan'], merged)
            self.assertEqual(result['template'], {**template, 'adjusted': True})
            applied = design.apply_coating_template(edit, geometry_id, result['revision'], template['id'], preview['token'])
            self.assertEqual(applied['plan'], merged)
