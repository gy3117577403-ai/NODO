import re

from odoo import api, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from odoo.addons.nodo_contract.models.customer import CUSTOMER_SUBJECT
from odoo.addons.nodo_contract.models.workflow import APPROVAL, COSTING, SALES, has_role, require_role
from odoo.addons.nodo_contract.services.ae_selection import AE_CABINETS
from odoo.addons.nodo_contract.services.drawing_selection import SELECTION_DEFAULTS
from odoo.addons.nodo_contract.services.quote_price import DOORS
from odoo.addons.nodo_contract_draw.models.ae_selection import CABINET_SOURCE
from odoo.addons.nodo_contract_draw.models.sale_order import (
    A3_ASSET, A3_CODE, A3_SPEC, A3_TRIAL_RULE, AE_202_TRIAL_HEIGHTS, AE_LOCAL_SOURCE, ENGINEERING,
)
from odoo.addons.nodo_draw.models import sheet_settings, specification, standard_drawings, workbench
from odoo.addons.nodo_draw_cost import auxiliary_rules

from .product_configuration import selection_options


BASE_LABELS = {'single': 'AE 单门柜', 'double': 'AE 双门柜'}


def base_preset(kind, dimensions, label, status, reference=False):
    return dict(kind=kind, dimensions=dimensions, label=label, status=status, reference=reference)


BASE_PRESETS = {
    'ae101-reference': base_preset('single', standard_drawings.STANDARDS['single']['dimensions'], '标准原图', '原图基准', True),
    'ae101-260': base_preset('single', dict(width=260, depth=150, height=260), '既有变型', '核算待核对'),
    'ae202-reference': base_preset('double', standard_drawings.STANDARDS['double']['dimensions'], '标准原图', '原图基准', True),
    'ae202-800': base_preset('double', dict(width=1000, depth=300, height=800), 'MS813 试装', '待实物核对'),
    'ae202-801': base_preset('double', dict(width=1000, depth=300, height=801), 'MS821 试装', '安装待核对'),
}


class BaseModels(models.Model):
    _inherit = 'nodo.product.configuration'

    @api.model
    def _base_preset(self, key):
        require_role(self.env, ENGINEERING, SALES, COSTING, APPROVAL)
        if not isinstance(key, str) or key not in BASE_PRESETS:
            raise UserError('请选择已定义的 AE 基础规格。')
        return BASE_PRESETS[key]

    def _base_design(self, preset):
        return self.env['nodo.draw.design'].sudo().search([
            ('company_id', '=', self.env.company.id), ('source', '=', CABINET_SOURCE[preset['kind']]),
        ], order='id desc', limit=1).filtered(lambda record: record.bom.get('kind') == preset['kind'])

    def _base_product(self, preset):
        series, _door = AE_CABINETS[preset['kind']]
        products = self.env['product.product'].sudo().search([
            ('company_id', 'in', [False, self.env.company.id]), ('sale_ok', '=', True), ('nodo_cabinet_series', '=', series),
        ])
        if preset['kind'] == 'double':
            products = products.filtered(lambda item: item.product_tmpl_id.nodo_draw_profile == AE_LOCAL_SOURCE)
        else:
            products = products.filtered(lambda item: not item.product_tmpl_id.nodo_draw_profile)
        exact = products.filtered(lambda item: item.nodo_cabinet_model == CABINET_SOURCE[preset['kind']])
        chosen = exact or products
        return chosen.with_env(self.env) if len(chosen) == 1 else products.browse().with_env(self.env)

    def _base_header(self, key, preset):
        dimensions = {f'{axis}_mm': preset['dimensions'][axis] for axis in ('width', 'depth', 'height')}
        size = ' × '.join(str(value) for value in dimensions.values())
        kind = preset['kind']
        return dict(id=key, kind=kind, model=CABINET_SOURCE[kind], name=BASE_LABELS[kind], dimensions=dimensions,
                    specification=size, nickname=preset['label'], status=preset['status'], reference=preset['reference'])

    def _base_can_quote(self, preset, base=None):
        base = self._base_design(preset) if base is None else base
        if not base or not self._base_product(preset):
            return False
        return preset['kind'] == 'single' or (
            preset['dimensions']['height'] in AE_202_TRIAL_HEIGHTS
            and sheet_settings.panel_thickness(base.settings, 'door') == 2
        )

    @api.model
    @api.readonly
    def get_base_models(self):
        require_role(self.env, ENGINEERING, SALES, COSTING, APPROVAL)
        return [
            dict(kind=kind, model=CABINET_SOURCE[kind], name=label,
                 variants=[self._base_header(key, preset) for key, preset in BASE_PRESETS.items() if preset['kind'] == kind])
            for kind, label in BASE_LABELS.items()
        ]

    @api.model
    @api.readonly
    def get_base_quote_options(self, query=''):
        require_role(self.env, SALES)
        query = str(query or '').strip().casefold()
        rows = []
        for key, preset in BASE_PRESETS.items():
            row = self._base_header(key, preset)
            text = ' '.join(str(row[field]) for field in ('name', 'model', 'specification', 'nickname'))
            if not query or query in text.casefold():
                rows.append(dict(row, can_apply=self._base_can_quote(preset)))
        return dict(rows=rows, total=len(rows), page_size=20)

    @api.model
    @api.readonly
    def get_base_model(self, key):
        preset = self._base_preset(key)
        base = self._base_design(preset)
        header = self._base_header(key, preset)
        spec = {**header['dimensions'], 'material': SELECTION_DEFAULTS['material']}
        kind = preset['kind']
        order = self.env['sale.order'].sudo().new({'company_id': self.env.company.id})
        drawing = self.env['nodo.contract.drawing'].sudo().new({'order_id': order.id})
        report = drawing._ae_stock_preview(spec, {'kind': kind, 'reviewed': ['material']})
        accessories = [dict(row, usage='标配') for row in report['standard'] if row['type'] == 'accessory']
        selected_codes = {row['code'] for row in accessories}
        if kind == 'double':
            accessories.extend(self._base_accessory_options(preset, base, selected_codes))
        auxiliary = [dict(row, installation=self._base_auxiliary_status(kind, row['code']))
                     for row in report['standard'] if row['type'] == 'auxiliary']
        # Expose configuration and status, never cost rows from the underlying auxiliary calculation.
        scoped = ('name', 'code', 'quantity', 'unit', 'specification', 'issue', 'installation', 'usage', 'condition')
        reference_files = []
        can_read_drawings = has_role(self.env, ENGINEERING)
        if preset['reference'] and can_read_drawings:
            standard = standard_drawings.catalog(workbench.EXCHANGE)[kind]
            reference_files = [
                dict(key=sheet['key'], name=sheet['filename'],
                     url=f"/nodo/draw/reference/{kind}/{sheet['key']}/svg",
                     download=f"/nodo/draw/reference/{kind}/{sheet['key']}/dwg")
                for sheet in standard['sheets']
            ]
        return dict(header=header, accessories=[{key: row.get(key) for key in scoped} for row in accessories],
                    auxiliary=[{key: row.get(key) for key in scoped} for row in auxiliary],
                    lock=report['lock'], rule=auxiliary_rules.RULE_VERSION,
                    material=spec['material'], reference_files=reference_files, can_read_drawings=can_read_drawings,
                    can_preview=bool(base), can_quote=has_role(self.env, SALES) and self._base_can_quote(preset, base))

    def _base_accessory_options(self, preset, base, standard_codes):
        rows = []
        prices = self.env['nodo.cost.accessory.price'].sudo().search([
            ('company_id', '=', self.env.company.id), ('code', 'in', [A3_CODE, 'JN-ATT-011']),
            ('unit', '=', 'piece'),
        ])
        for rate in prices:
            if rate.code in standard_codes:
                continue
            if rate.code == A3_CODE:
                if rate.specification != A3_SPEC or preset['dimensions']['height'] not in AE_202_TRIAL_HEIGHTS:
                    continue
                model = rate._company_models([('code', '=', A3_CODE)])[:1]
                ready = (base and sheet_settings.panel_thickness(base.settings, 'door') == 2 and model.version == 1
                         and (model.definition or {}).get('assetHash') == A3_ASSET)
                note = f"右门内侧 · 每台可选 {A3_TRIAL_RULE['maxQuantity']} 件"
                mount = '定位已试装' if ready else '安装待核对'
            else:
                note = '数量与安装位置按单核对'
                mount = '安装待核对'
            rows.append(dict(name=rate.name, code=rate.code, specification=rate.specification, quantity=None,
                             unit='件', usage='选配', condition=note, installation=mount,
                             issue='' if rate.price_per_unit else '待补价'))
        return rows

    def _base_auxiliary_status(self, kind, code):
        if code in auxiliary_rules.LOCKS['MS821']:
            return '安装待核对'
        if kind == 'double' and code in auxiliary_rules.LOCKS['MS813']:
            return '安装待实物核对'
        return ''

    def _base_quote_values(self, key):
        preset = self._base_preset(key)
        base = self._base_design(preset)
        if not self._base_can_quote(preset, base):
            raise UserError('此规格的报价配置待核对。')
        product = self._base_product(preset)
        kind = preset['kind']
        door = DOORS[AE_CABINETS[kind][1]][0]
        selected = dict(SELECTION_DEFAULTS, **self._base_header(key, preset)['dimensions'],
                        product_series=product.nodo_cabinet_series, door_type=door,
                        thickness_mm=sheet_settings.panel_thickness(base.settings, 'wrap'),
                        cabinet_configuration={'cabinets': [dict(door_type=door, door_manual=True)]})
        return product, selected, selection_options(kind, {})

    @api.model
    def create_base_quote(self, key, customer_id, inputs=None):
        require_role(self.env, SALES)
        self._base_quote_values(key)
        if type(customer_id) is not int or customer_id < 1:
            raise ValidationError('请选择客户档案。')
        company = self.env.company
        customer = self.env['res.partner'].search(
            CUSTOMER_SUBJECT & Domain('id', '=', customer_id) & Domain('company_id', 'in', [False, company.id]), limit=1,
        )
        if not customer:
            raise AccessError('请选择当前公司可用的客户档案。')
        action = customer.action_nodo_new_customer_quote()
        order = self.env['sale.order'].with_context(action['context']).create(dict(
            nodo_contract=True, partner_id=customer.id, company_id=company.id,
        ))
        order.apply_product_source('base', key, inputs)
        return dict(action, res_id=order.id, target='current')

    def _base_preview(self, key):
        preset = self._base_preset(key)
        base = self._base_design(preset)
        if not base:
            raise UserError('当前公司尚未准备此基础柜。')
        settings = specification.initial(dict(base.bom, **preset['dimensions']))
        settings.update(sheet_settings.for_design(base.settings))
        return base, base._job_payload(settings, 'preview', 0)

    @api.model
    def request_base_preview(self, key):
        base, payload = self._base_preview(key)
        return base._private_preview(payload)

    def _base_preview_job(self, key, job_id):
        if type(job_id) is not int or job_id < 1:
            raise AccessError('请选择自己的基础柜预览。')
        design, payload = self._base_preview(key)
        job = self.env['nodo.draw.job'].sudo().search([
            ('id', '=', job_id), ('design_id', '=', design.id), ('company_id', '=', self.env.company.id),
            ('edit_number', '=', design.edit_number), ('operation', '=', 'preview'), ('preview_user_id', '=', self.env.uid),
        ], limit=1)
        if not job or job.payload != payload:
            raise AccessError('预览与当前账号或基础规格不匹配。')
        return job

    @api.model
    def get_base_preview(self, key, job_id):
        job = self._base_preview_job(key, job_id)
        data = job.design_id.cabinet_preview_status(job.id)
        data['src'] = f'/nodo/product-base/{key}/mesh/{job.id}' if self._base_mesh_path(job) else ''
        return data

    def _base_mesh_path(self, job):
        folder = job._folder()
        status = workbench.read_json(folder / 'status.json')
        run = status.get('run', '')
        if (status.get('state') != 'done' or not re.fullmatch(r'run-[0-9a-f]{32}', run)
                or status.get('files', {}).get('mesh') != 'mesh.json'):
            return None
        path = (folder / run / 'mesh.json').resolve()
        return path if path.is_relative_to(folder.resolve()) and path.is_file() else None
