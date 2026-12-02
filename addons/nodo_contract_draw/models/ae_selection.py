"""Resolve sales drawing selections against the current company's cabinet rules and catalogs."""

import json
from collections import defaultdict

from odoo import api, models
from odoo.exceptions import ValidationError
from odoo.tools import SQL

from odoo.addons.nodo_contract.services.ae_selection import selection_data
from odoo.addons.nodo_contract.services.quote_price import checked_number
from odoo.addons.nodo_cost.models.accessory_price import CATEGORIES, DEFAULT_SPECIFICATION
from odoo.addons.nodo_cost.models.auxiliary_price import UNITS
from odoo.addons.nodo_draw_cost import auxiliary_rules
from odoo.addons.nodo_draw_cost.models.auxiliary_cost import option_quantity


BODY_MATERIAL = {'SECC': 'galvanized', 'SUS304': 'stainless', 'SUS316': 'stainless'}
CABINET_SOURCE = {'single': 'AE-101', 'double': 'AE-202'}
UNITS_BY_KEY = dict(UNITS)
SAMPLE_MODELS = {'FC-CORNER-2020', 'FJ.AE.DZ.800.100.350.02'}
# The imported document-box drawings record the paper size. Their carbon-steel price rows use a longer label.
DOCUMENT_BOX_PREVIEW_SPECS = {
    ('JN-ATT-010', 'a3 · 碳钢'): 'a3',
    ('JN-ATT-011', 'a4 · 碳钢'): 'a4',
}


def _quote_attachment_model(model):
    return model.category != '样件' and model.code not in SAMPLE_MODELS and not model.definition.get('auxiliary')


def _linked_auxiliary_model(rate):
    model = rate.cad_model_id
    if (model and model.company_id == rate.company_id and model.state != 'retired'
            and (not model.definition.get('auxiliary') or (rate.code, rate.variant) in rate._model_price_keys(model))):
        return model
    return model.browse()


def _stock_references(record, group, drawing_id, stock_key, stock_id):
    env = record.env
    env['nodo.contract.drawing'].flush_model(['company_id', 'ae_selection_data'])
    env['sale.order.line'].flush_model(['company_id', 'nodo_ae_stock_snapshot'])
    [(buffers, confirmed)] = env.execute_query(SQL("""
        SELECT (SELECT count(*) FROM nodo_contract_drawing
                 WHERE company_id = %s AND ae_selection_data -> %s @> %s::jsonb),
               (SELECT count(*) FROM sale_order_line
                 WHERE company_id = %s AND nodo_ae_stock_snapshot -> %s @> %s::jsonb)
    """, record.company_id.id, group, json.dumps([{'id': drawing_id}]),
        record.company_id.id, group, json.dumps([{stock_key: stock_id}])))
    return [*([f'{buffers} 份销售图纸已选用'] if buffers else []),
            *([f'{confirmed} 行已确认销售选型'] if confirmed else [])]


class AccessoryPrice(models.Model):
    _inherit = 'nodo.cost.accessory.price'

    def _price_references(self):
        references = super()._price_references()
        return references + _stock_references(self, 'accessories', f'rate:{self.id}', 'rate_id', self.id)


class AuxiliaryPrice(models.Model):
    _inherit = 'nodo.cost.auxiliary.price'

    def _material_references(self):
        references = super()._material_references()
        return references + _stock_references(self, 'auxiliary', self.id, 'id', self.id)


class QuoteDrawing(models.Model):
    _inherit = 'nodo.contract.drawing'

    def _ae_attachment_catalog(self, include_previews=False):
        company = self.company_id
        book = self.env['nodo.cost.accessory.price'].sudo().with_company(company)
        models_by_code = defaultdict(list)
        for model in book._company_models([]).sorted(key=lambda row: -row.version):
            if _quote_attachment_model(model):
                models_by_code[model.code].append(model)
        rates = book.search([('company_id', '=', company.id), ('category', '!=', 'sample')])
        rate_ids_by_code = {rate.code for rate in rates}
        rows = {}
        mapped_rates = set()
        for name, item in self.order_id._nodo_accessory_catalog().items():
            products = self.env['product.product'].sudo().browse(item['product_ids'])
            if len(products) != 1:
                continue
            rate = products.product_tmpl_id.nodo_draw_accessory_price_id
            if rate.active and rate.company_id == company:
                mapped_rates.add(rate.id)
            rows[f'sale:{name}'] = dict(
                id=f'sale:{name}', sale_name=name, name=name, category=item['category'],
                code=(item['part_numbers'] or [''])[0], specification=rate.specification or '',
                measure='piece', unit=UNITS_BY_KEY['piece'], type='accessory',
                model_id=0, rate_id=rate.id if rate.active and rate.company_id == company else False,
            )
        for rate in rates:
            if rate.id in mapped_rates:
                continue
            candidates = models_by_code.get(rate.code, [])
            key = f'rate:{rate.id}'
            rows[key] = dict(id=key, code=rate.code, name=rate.name, type='accessory',
                             category=dict(CATEGORIES).get(rate.category, '附件'), specification=rate.specification,
                             measure=rate.unit, unit=UNITS_BY_KEY[rate.unit], model_id=candidates[0].id if candidates else 0,
                             rate_id=rate.id)
        mapped_codes = {row['code'] for row in rows.values() if row.get('sale_name')}
        for code, candidates in models_by_code.items():
            if code in rate_ids_by_code or code in mapped_codes:
                continue
            model = candidates[0]
            key = f'model:{model.id}'
            rows[key] = dict(id=key, code=code, name=model.name, type='accessory',
                             category=model.category or '附件', model_id=model.id, rate_id=False,
                             specification=model.definition.get('catalogSpecification') or DEFAULT_SPECIFICATION,
                             measure='piece', unit=UNITS_BY_KEY['piece'])
        if include_previews:
            for row in rows.values():
                code = row['code'] or book.browse(row['rate_id']).code
                candidates = models_by_code.get(code, [])
                row['preview'] = self._ae_attachment_preview(code, row['specification'], candidates)
        return rows

    def _ae_attachment_preview(self, code, specification, candidates):
        specification = (specification or DEFAULT_SPECIFICATION).strip().casefold()
        model_specifications = [(model, (model.definition.get('catalogSpecification') or DEFAULT_SPECIFICATION).strip().casefold())
                                for model in candidates]
        keys = (specification, DOCUMENT_BOX_PREVIEW_SPECS.get((code, specification)))
        for key in keys:
            for model, model_specification in model_specifications:
                if key == model_specification:
                    return self._ae_model_preview(model)
        return {'issue': '待匹配模型' if candidates else '暂无三维'}

    def _ae_model_preview(self, model):
        if not model:
            return {'issue': '暂无三维'}
        url = f'/nodo/contract/drawing/{self.id}/selection-preview/{model.id}'
        files = {kind: f'{url}/{kind}' for kind in ('thumbnail', 'mesh') if model._preview_path(kind)}
        if not files:
            return {'issue': '暂无三维'}
        return dict(files, code=model.code, version=f'V{model.version:02}', pending=model.state == 'pending')

    def _ae_selection_preview_file(self, model_id, kind):
        self.ensure_one()
        self.check_access('read')
        model = self.env['nodo.draw.accessory'].sudo().search([
            ('id', '=', model_id), ('company_id', '=', self.company_id.id), ('state', '!=', 'retired'),
        ], limit=1)
        if not model:
            return None
        if not _quote_attachment_model(model):
            if not model.definition.get('auxiliary'):
                return None
            rates = self.env['nodo.cost.auxiliary.price'].sudo().search([
                ('company_id', '=', self.company_id.id), ('selectable', '=', True), ('cad_model_id', '=', model.id),
            ])
            if not any(_linked_auxiliary_model(rate) for rate in rates):
                return None
        path = model._preview_path(kind)
        return (path, f'{model.code}-V{model.version:02}{path.suffix}') if path else None

    def _ae_reference_attachments(self, values, kind, catalog):
        # Only the base cabinet's matching BOM can establish each standard quantity.
        if not kind:
            return []
        base = self.env['nodo.draw.design'].sudo().search([
            ('company_id', '=', self.company_id.id), ('source', '=', CABINET_SOURCE[kind]),
        ], order='id desc', limit=1)
        if (not base or any(base.bom.get(key) != values[key + '_mm'] for key in ('width', 'depth', 'height'))
                or base.bom.get('kind') != kind):
            return []
        price = self.env['nodo.cost.accessory.price'].sudo()
        eligible = {}
        for row in catalog.values():
            if row['rate_id'] and price.browse(row['rate_id']).standard_role in ('fixed', 'conditional'):
                eligible.setdefault(row['code'], []).append(row)
        standard = {}
        for part in base.bom.get('lines', []):
            matches = eligible.get(part['code'].strip().upper(), [])
            if len(matches) == 1 and matches[0]['measure'] == 'piece':
                row = matches[0]
                standard.setdefault(row['id'], dict(row, quantity=0, source='standard'))
                standard[row['id']]['quantity'] += part['quantity']
        return list(standard.values())

    def _ae_auxiliary_report(self, values, data):
        kind = data.get('kind') or None
        sizes = {key: values[key + '_mm'] or None for key in ('width', 'height', 'depth')}
        material = BODY_MATERIAL.get(values['material'], '') if 'material' in data.get('reviewed', []) else ''
        design = self.env['nodo.draw.design'].sudo().with_company(self.company_id).new({
            'company_id': self.company_id.id, 'bom': {'lines': []},
            'settings': dict(sizes, kind=kind, materials={'body': {'category': material}}, thickness={}),
        })
        return design._auxiliary_calculation(dict(sizes, kind=kind, material=material),
                                              {'items': data.get('auxiliary', []), 'lock': None},
                                              excluded_auxiliary=data.get('excluded_auxiliary', ()))

    def _ae_stock_preview(self, values, data, include_catalog=False):
        self.ensure_one()
        kind = data.get('kind') or ''
        ready = kind and all(values[key] for key in ('width_mm', 'depth_mm', 'height_mm'))
        accessories = self._ae_attachment_catalog(include_previews=include_catalog)
        standard = self._ae_reference_attachments(values, kind, accessories) if ready else []
        accessory_options = []
        rates = self.env['nodo.cost.accessory.price'].sudo()
        for pick in data.get('accessories', []):
            catalog_row = accessories.get(pick['id'])
            if not catalog_row:
                accessory_options.append(dict(pick, name='附件档案已停用', issue='请重新选取', type='accessory',
                                              code='', specification='', unit='', rate_id=False, model_id=0))
                continue
            issue = ''
            rate = rates.browse(catalog_row['rate_id'])
            if not option_quantity(pick['quantity'], catalog_row['measure']):
                issue = '请核对计价单位和每台用量'
            elif not rate or not rate.price_per_unit:
                issue = '待补价'
            accessory_options.append(dict(catalog_row, quantity=pick['quantity'], issue=issue))
        auxiliary = self._ae_auxiliary_report(values, data)
        material_reviewed = 'material' in data.get('reviewed', [])
        book = self.env['nodo.cost.auxiliary.price'].sudo()
        linked_rates = book.browse({row['rate_id'] for row in auxiliary['standard'] + auxiliary['optional'] if row['rate_id']})
        rates_by_id = {rate.id: rate for rate in linked_rates}

        def public_row(row, item_id, *, standard=False):
            issue = row['issue']
            if standard and not material_reviewed and row['variant'] != 'common':
                issue = '请选择材质'
            model = _linked_auxiliary_model(rates_by_id.get(row['rate_id'], book))
            has_3d = bool(model and model._preview_path('mesh')) if issue != '请选择材质' else None
            removal_key = auxiliary_rules.standard_key(row) if standard and material_reviewed and row['variant'] else ''
            lock_group = auxiliary['selected_lock'] if row.get('lock_item') else ''
            return dict(id=item_id, name=row['name'], code=row['code'], type='auxiliary',
                        unit=row['unit_label'], quantity=row['quantity'], issue=issue,
                        condition=row.get('condition', ''), specification=row.get('variant_label', ''),
                        source='standard' if standard else 'manual', removal_key=removal_key, lock_group=lock_group,
                        has_3d=has_3d, model_pending=has_3d and model.state == 'pending')

        if ready:
            standard.extend(public_row(row, f"standard:{row['code']}", standard=True) for row in auxiliary['standard'])
        options = [public_row(row, row['id']) for row in auxiliary['optional'] if row['source'] == 'manual']
        removed = [dict(key=auxiliary_rules.standard_key(row), name=row['name'], code=row['code'])
                   for row in auxiliary['removed']] if ready else []
        catalog = {}
        if include_catalog:
            catalog = {'accessory': list(accessories.values()), 'auxiliary': []}
            if ready and material_reviewed:
                catalog_rates = {rate.id: rate for rate in book.browse([row['id'] for row in auxiliary['catalog']])}
                for row in auxiliary['catalog']:
                    rate = catalog_rates[row['id']]
                    catalog['auxiliary'].append(dict(
                        id=rate.id, name=row['name'], code=row['code'], type='auxiliary', unit=row['unit'],
                        measure=row['measure'], specification=row['variant'], category=rate.directory_info['category']['label'],
                        preview=self._ae_model_preview(_linked_auxiliary_model(rate)),
                    ))
        return dict(standard=standard, accessories=accessory_options, auxiliary=options, catalog=catalog,
                    available=True, ready=bool(ready), lock=auxiliary['auto_lock'] if ready else '',
                    rule=auxiliary_rules.RULE_VERSION, removed_auxiliary=removed,
                    auxiliary_notice=auxiliary_rules.PARTIAL_LOCK_NOTE if ready and auxiliary['lock_partial'] else '')

    @api.readonly
    def get_ae_selection_addons(self, spec, data, include_catalog=False):
        self.ensure_one()
        self.check_access('read')
        if not isinstance(spec, dict) or spec.keys() != {'width_mm', 'depth_mm', 'height_mm', 'material'}:
            raise ValidationError('图纸规格已变化，请重新打开选型。')
        if any(not checked_number(spec[key]) or not 0 <= spec[key] <= 10000
               for key in ('width_mm', 'depth_mm', 'height_mm')) or spec['material'] not in ('', *BODY_MATERIAL):
            raise ValidationError('请核对柜体尺寸和材质。')
        return self._ae_stock_preview(spec, selection_data(data), include_catalog=include_catalog is True)

    def _check_ae_addon_choices(self, data, spec, previous):
        if all(previous.get(key, []) == data.get(key, []) for key in ('auxiliary', 'accessories', 'excluded_auxiliary')):
            return
        preview = self._ae_stock_preview(spec, data)
        added = set(data.get('excluded_auxiliary', ())) - set(previous.get('excluded_auxiliary', ()))
        if added - {row['key'] for row in preview['removed_auxiliary']} or added and 'material' not in data['reviewed']:
            raise ValidationError('请核对柜体尺寸、门型和材质，再移除当前标配辅料。')
        prior = {row['id']: row['quantity'] for key in ('accessories', 'auxiliary') for row in previous.get(key, [])}
        for row in [*preview['accessories'], *preview['auxiliary']]:
            if row['issue'] not in ('', '待补价') and prior.get(row['id']) != row['quantity']:
                raise ValidationError(f"{row['name']} · {row['issue']}。")

    def _ae_has_plinth(self, values):
        if super()._ae_has_plinth(values):
            return True
        picks = (self.ae_selection_data or {}).get('accessories', [])
        if not picks:
            return False
        catalog = self._ae_attachment_catalog()
        return any('底座' in catalog.get(row['id'], {}).get('name', '')
                   for row in picks)

    def _ae_stock_snapshot(self, values):
        data = self.ae_selection_data or {}
        if not data.get('kind'):
            return False
        preview = self._ae_stock_preview(values, data)
        for row in [*preview['accessories'], *preview['auxiliary']]:
            if row['issue'] not in ('', '待补价'):
                raise ValidationError(f"{row['name']} · {row['issue']}。")
        standard_accessories = [row for row in preview['standard'] if row['type'] == 'accessory']
        stock = dict(kind=data['kind'], rule=preview['rule'], standard=preview['standard'],
                     accessories=[*standard_accessories, *preview['accessories']], auxiliary=data['auxiliary'])
        if data.get('excluded_auxiliary'):
            stock['excluded_auxiliary'] = data['excluded_auxiliary']
        return stock
