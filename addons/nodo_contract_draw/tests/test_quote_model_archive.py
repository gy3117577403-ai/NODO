from contextlib import contextmanager
from copy import deepcopy
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from ..models.quote_model_artifacts import archive_items
from ..models.release_artifacts import digest, json_bytes
from ..models.sale_order import A3_ASSET, A3_CODE, A3_SPEC
from .customer_archive_history_fixture import CustomerArchiveHistoryFixture, HISTORY_REFERENCE


def preview_mesh(payload):
    parameters = deepcopy(payload['parameters'])
    part = dict(valid=True, vertices=[[0, 0, 0], [0, 10, 0], [0, 0, 10]], triangles=[[0, 1, 2]])
    return dict(
        dimensions={axis: parameters[axis] for axis in ('width', 'depth', 'height')},
        parameters=parameters, faces=[dict(id='door_right', part='door_right')],
        accessoryValidation={'issues': []}, parts=[
            dict(part, id='door_right', name='右门板', code='R', group='door_right'),
            dict(part, id='hinge_top_right', name='上铰链管', code='30209000002', group='door_right'),
        ] + [dict(part, id=f"{item['id']}_model", name=item['definition']['name'], code=item['definition']['code'],
                  definitionVersion=item['definition']['version'], group='door_right', accessoryId=item['id'])
             for item in parameters['accessories']],
    )


@tagged('nodo', 'post_install', '-at_install')
class TestQuoteModelArchive(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.case = CustomerArchiveHistoryFixture(cls.env)
        cls.env['nodo.draw.design'].handoff_bom(dict(source='AE-202', title='双门基础柜', kind='double', quantity=1,
                                                     width=1000, depth=300, height=700, lines=[]))
        for code, name, specification in ((A3_CODE, 'A3 资料盒', A3_SPEC), ('JN-ATT-011', 'A4 资料盒', 'A4 · 碳钢')):
            rate = cls.env['nodo.cost.accessory.price'].create(dict(code=code, name=name, specification=specification,
                                                                  unit='piece', price_per_unit=10))
            cls.env['product.product'].create(dict(name=name, company_id=cls.env.company.id,
                                                 nodo_quote_accessory_name=name, nodo_draw_accessory_price_id=rate.id))
            cls.env['nodo.draw.accessory'].create(dict(code=code, name=name, company_id=cls.env.company.id,
                                                     version=1, category='柜内安装', state='pending',
                                                     preview_key=f'{code.lower()}-v1', definition={'kind': 'step', 'assetHash': A3_ASSET}))
        cls.engineer = new_test_user(cls.env, login='quote-model-tech@nodo.test', groups='nodo_base.group_role_engineering')

    def _archive(self, order):
        return self.env['nodo.contract.quote.model.archive']._for_version(order.sudo().nodo_active_version_id)

    def _save_selection(self, order, with_a3=False):
        order.save_selection_line(dict(line_id=order.order_line.id, product_id=self.case.product.id,
                                       width_mm=1000, depth_mm=300, height_mm=801, quantity=1,
                                       accessory_selection_data=dict(choices={'A3 资料盒': with_a3, 'A4 资料盒': with_a3},
                                           allocations=[dict(name='A3 资料盒', quantity=1), dict(name='A4 资料盒', quantity=2)])))

    @contextmanager
    def _ready_worker(self, order, alter=None):
        def read(path):
            return (dict(state='done', run='run-' + 'a' * 32, files={'mesh': 'mesh.json'})
                    if path.name == 'status.json' else self._archive(order).job_id.payload)

        def mesh(*_):
            output = preview_mesh(self._archive(order).payload)
            if alter:
                alter(output)
            return json_bytes(output)

        source = 'odoo.addons.nodo_contract_draw.models.quote_model_artifacts'
        with patch(f'{source}.read_json', side_effect=read), patch(f'{source}.candidate_file', side_effect=mesh):
            yield

    def test_issue_archives_exact_models_and_does_not_read_new_catalog(self):
        order = self.case.make_quote(HISTORY_REFERENCE)
        self._save_selection(order)
        with self._ready_worker(order):
            self.case.issue(order, 720, self.case.previous_year_end)
        first = self._archive(order)
        self.assertEqual(first.archive_kind, 'original', first.issue)
        self.assertFalse(first.manifest['mounted'])
        order.with_user(self.case.approval).action_nodo_return_selection()
        self._save_selection(order, with_a3=True)
        with self._ready_worker(order):
            self.case.issue(order, 800, self.case.new_year_start)
        second = self._archive(order)
        [box] = second.manifest['mounted']
        self.assertEqual((box['code'], box['face'], box['group'], box['model_version']), (A3_CODE, '右门板', 'door_right', 1))
        self.assertEqual(second.manifest['hardware'][0]['group'], 'door_right')
        rows = {item['code']: item for item in second.manifest['items']}
        self.assertEqual(rows[A3_CODE]['shown'], 1)
        for code in ('JN-ATT-011', '30104000002'):
            self.assertTrue(rows[code]['review'])
            self.assertNotIn('instances', rows[code])
        archived_bytes = second._published_mesh()
        model = self.env['nodo.draw.accessory'].search([('code', '=', A3_CODE)])
        model.copy(dict(version=2, state='pending', preview_key='jn-att-010-v2'))
        model.state = 'retired'
        with patch('odoo.addons.nodo_draw.models.workbench.online', return_value=False):
            self.assertEqual(second._published_mesh(), archived_bytes)
            self.assertEqual(digest(first._published_mesh()), first.mesh_sha256)
        self.assertNotEqual(first.mesh_sha256, second.mesh_sha256)
        with self.assertRaises(UserError):
            second.write({'issue': '改动旧档'})

    def test_late_file_requires_technical_review_on_same_handoff(self):
        order = self.case.make_quote(HISTORY_REFERENCE)
        self._save_selection(order)
        self.case.issue(order, 800, self.case.previous_year_end)
        archive = self._archive(order)
        self.assertFalse(archive.archive_kind)
        self.case.accept(order, self.case.new_year_start)
        self.case.confirm(order, self.case.new_year_start)
        handoff = self.env['nodo.contract.handoff'].search([('order_id', '=', order.id)])
        with self.assertRaises(AccessError):
            handoff.with_user(self.case.sales).action_nodo_supplement_quote_model()
        self.assertTrue(handoff.with_user(self.engineer).quote_model_can_supplement)
        with self._ready_worker(order):
            handoff.with_user(self.engineer).action_nodo_supplement_quote_model()
            handoff.with_user(self.engineer).action_nodo_supplement_quote_model()
        self.assertEqual(archive.archive_kind, 'supplement')
        self.assertEqual(archive.archived_by, self.engineer)
        self.assertFalse(archive.with_user(self.case.sales).has_access('read'))
        partner = self.case.customer.with_user(self.case.sales)
        details = partner.get_nodo_order_quote_version_detail(order.id, archive.version_id.id)
        self.assertEqual(details['cabinets'][0]['model_archive']['state'], 'supplement')
        with self.assertRaises(UserError):
            self.case.homonym.with_user(self.case.sales).get_nodo_order_quote_version_detail(order.id, archive.version_id.id)

    def test_geometry_mismatch_is_not_archived_and_does_not_block_issue(self):
        order = self.case.make_quote(HISTORY_REFERENCE)
        self._save_selection(order, with_a3=True)
        with self._ready_worker(order, lambda mesh: mesh['parts'][-1].update(group='body')):
            self.case.issue(order, 800, self.case.previous_year_end)
        archive = self._archive(order)
        self.assertTrue(archive.version_id.sent_at)
        self.assertFalse(archive.mesh)
        self.assertIn('随动板件', archive.issue)

    def test_confirmed_auxiliary_matches_frozen_model_revision_and_hinge_group(self):
        part = dict(key='a1n1', code='CAD-AUX', model_version=2, group='door_right',
                    nodes=['a1n1_model'], host_node='door_right')
        rows = [dict(name='归档辅材', code='AUX', category='auxiliary', model_code='CAD-AUX', model_version=2,
                     unit='piece', quantity=1, model_available=True, review=False)]
        [row] = archive_items({'items': rows, 'recipe': {'assembly_confirmed': True}}, {'mounted': [part]})
        self.assertEqual((row['shown'], row['status']), (1, '模型装配已校核'))
        self.assertEqual(row['instances'][0]['host_node'], 'door_right')
        rows[0]['model_version'] = 3
        unmatched, orphan = archive_items({'items': rows}, {'mounted': [dict(part, name='模型辅材')]})
        self.assertTrue(unmatched['review'])
        self.assertNotIn('instances', unmatched)
        self.assertEqual(orphan['category'], 'model')
