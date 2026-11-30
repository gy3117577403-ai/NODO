import re
from collections import defaultdict
from math import isfinite

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL

from odoo.addons.nodo_cost.models.accessory_price import BASIS, CATEGORIES, DEFAULT_SPECIFICATION, STANDARD_ROLES
from odoo.addons.nodo_cost.models.auxiliary_price import UNITS
from odoo.addons.nodo_draw.models.accessory_library import PREVIEW_KEY


_SAMPLE_CODES = {'FC-CORNER-2020', 'FJ.AE.DZ.800.100.350.02'}
_CATEGORY_BY_LABEL = {label: key for key, label in CATEGORIES}
_CATEGORY_BY_LABEL.update({'防护与通风': 'ventilation', '安装与固定': 'connection'})
_PRICING_MODEL_FIELDS = ('id', 'code', 'name', 'version', 'state', 'aliases', 'faces', 'kinds', 'model_type')
_JINGNENG_REPOSITORY = 'daidai1007/jingneng-odoo'
_SOURCE_FOLDER = re.compile(r'附件模型/(\d{3})(?:_[^/]+)?/')
_CASTER_SERIES = re.compile(r'(GD-\d+)-F(?:-[A-Z0-9]+)?')


def source_identity(asset):
    return (asset.get('repository'), asset.get('path'), asset.get('sha256'))


class AccessoryPrice(models.Model):
    _inherit = 'nodo.cost.accessory.price'

    @api.model
    def _company_models(self, domain):
        return self.env['nodo.draw.accessory'].sudo().search([
            ('company_id', '=', self.env.company.id), ('state', '!=', 'retired'), *domain,
        ]).filtered(lambda item: not item.definition.get('auxiliary'))

    def _price_references(self):
        reasons = super()._price_references()
        self.env['nodo.draw.design'].flush_model(['company_id', 'bom', 'settings'])
        # Saved designs reference an attachment code without a purchase specification.
        [(handoffs, assemblies, quotes)] = self.env.execute_query(SQL("""
            SELECT count(*) FILTER (WHERE EXISTS (
                       SELECT 1 FROM jsonb_path_query(bom, '$.lines[*].code') AS line(value)
                        WHERE upper(btrim(line.value #>> '{}')) = %s
                   )),
                   count(*) FILTER (WHERE EXISTS (
                       SELECT 1 FROM jsonb_path_query(settings, '$.matches.*.code') AS choice(value)
                        WHERE upper(btrim(choice.value #>> '{}')) = %s
                   ) OR EXISTS (
                       SELECT 1 FROM jsonb_path_query(settings, '$.instances[*].code') AS instance(value)
                        WHERE upper(btrim(instance.value #>> '{}')) = %s
                   )),
                   count(*) FILTER (WHERE EXISTS (
                       SELECT 1 FROM jsonb_path_query(settings, '$.accessory_picks[*]') AS pick(value)
                        WHERE pick.value->>'code' = %s AND lower(pick.value->>'specification') = lower(%s)
                   ))
              FROM nodo_draw_design
             WHERE company_id = %s
        """, self.code, self.code, self.code, self.code, self.specification, self.company_id.id))
        if handoffs:
            reasons.append(f'{handoffs} 份柜体交接清单使用此型号')
        if assemblies:
            reasons.append(f'{assemblies} 份柜体已保存此型号的装配选型')
        if quotes:
            reasons.append(f'{quotes} 份柜体报价选用了此采购规格')
        return reasons

    @api.model
    def list_accessory_price_catalog(self):
        self.check_access('read')
        user = self.env.user
        preview = user.has_group('base.group_system') or user.has_group('nodo_base.group_role_engineering')
        items = []
        by_reference = defaultdict(list)
        for model in self._company_models([]):
            card = model._card()
            if not preview:
                card = {key: card[key] for key in _PRICING_MODEL_FIELDS}
            sample = model.code in _SAMPLE_CODES
            category = 'sample' if sample else _CATEGORY_BY_LABEL.get(model.category, 'other')
            definition = model.definition
            specification = definition.get('catalogSpecification') or ''
            asset = definition.get('sourceAsset') or {}
            origin = _SOURCE_FOLDER.match(asset.get('path') or '') if asset.get('repository') == _JINGNENG_REPOSITORY else None
            folder = origin[1] if origin else None
            family = f'jingneng:{folder}:{model.name}' if folder else model.code.strip().upper()
            series = _CASTER_SERIES.fullmatch(specification) if folder == '037' else None
            bounds = definition.get('previewBoundsMm') or []
            if (not isinstance(bounds, list) or len(bounds) != 3
                    or not all(type(value) in (int, float) and isfinite(value) and value > 0 for value in bounds)):
                bounds = []
            card.update(sample=sample, directory_category=category, catalog_specification=specification,
                        family_key=family, series=series[1] if series else '', model_bounds_mm=bounds,
                        model_length_mm=bounds[0] if folder == '003' and bounds else None,
                        shared_reference=False, imported_at=fields.Datetime.to_string(model.create_date))
            items.append(card)
            if folder and asset.get('sha256'):
                by_reference[family, asset['sha256']].append(card)

        for cards in by_reference.values():
            if len({card['code'] for card in cards}) > 1:
                for card in cards:
                    card['shared_reference'] = True

        rates = []
        for rate in self.with_context(active_test=False).search([('company_id', '=', self.env.company.id)]):
            classification = rate.sudo()
            rates.append(dict(id=rate.id, code=rate.code, name=rate.name, specification=rate.specification,
                              unit=rate.unit, price=rate.price_per_unit, basis=rate.basis, note=rate.source_note or '',
                              active=rate.active, revision=rate.write_date.isoformat(),
                              updated_at=fields.Datetime.to_string(rate.write_date),
                              category=classification.category, role=classification.standard_role,
                              selection_note=classification.selection_note or ''))
        return dict(models=items, rates=rates, can_preview=preview, categories=CATEGORIES, roles=STANDARD_ROLES,
                    default_specification=DEFAULT_SPECIFICATION)

    @api.model
    def _import_jingneng_attachments(self, index):
        if not self.env.su:
            raise AccessError('附件原件只能通过本机开发库登记命令导入。')
        repository = index.get('repository')
        commit = index.get('commit', '')
        entries = index.get('models')
        if repository != _JINGNENG_REPOSITORY or not re.fullmatch(r'[0-9a-f]{40}', commit) or not entries:
            raise UserError('请先准备可核对的京能附件目录。')

        company = self.env.company
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', [f'nodo.draw.catalog/{company.id}'])
        catalog = self.env['nodo.draw.accessory']
        existing = catalog.search([('company_id', '=', company.id)])
        by_code = {(model.code.strip().upper(), model.version): model for model in existing}
        by_source = {source_identity(model.definition['sourceAsset']): model for model in existing
                     if model.definition.get('sourceAsset')}
        reused = []
        for item in index.get('excluded', []):
            if not item.get('reuse'):
                continue
            model = by_source.get((repository, item['path'], item['sha256']))
            if (not model or model.code != item['code']
                    or bool(model.definition.get('auxiliary')) != (item['reuse'] == 'auxiliary')):
                raise UserError(f"{item['code']} 的原入库档案与京能源文件不符，请核对后再登记。")
            reused.append(model.code)

        allowed_categories = {label for _, label in CATEGORIES} - {'样件', '未分类'}
        created, kept = [], []
        for item in entries:
            code, version = item['code'], item['version']
            asset = item.get('sourceAsset', {})
            identity = source_identity(asset)
            preview_key = f"{item['id']}-v{version}"
            if (not PREVIEW_KEY.fullmatch(preview_key) or item.get('auxiliary') or item['kind'] not in ('step', 'mesh')
                    or item['categoryName'] not in allowed_categories or identity[0] != repository
                    or not (identity[1] or '').startswith('附件模型/')
                    or not re.fullmatch(r'[0-9a-f]{64}', identity[2] or '') or asset.get('commit') != commit):
                raise UserError(f'{code} 的来源、分类或预览编号无效。')
            by_version = by_code.get((code, version))
            linked = by_source.get(identity)
            if by_version and by_version != linked:
                raise UserError(f'{code} 同版本已有不同源文件，请核对型号与版次。')
            if linked:
                kept.append(linked.code)
                continue
            model = catalog.create(dict(company_id=company.id, code=code, name=item['name'], version=version,
                                        category=item['categoryName'], state='pending', definition=item,
                                        preview_key=preview_key))
            if not all(model._preview_path(kind) for kind in ('mesh', 'thumbnail')):
                raise UserError(f'{code} 缺少模型预览或缩略图，请完成原件转换后再登记。')
            by_code[(code, version)] = by_source[identity] = model
            created.append(code)
        return dict(created=created, kept=kept, reused=reused)

    @api.model
    def save_accessory_price(self, model_id, rate_id, revision, data):
        self.check_access('write' if rate_id else 'create')
        if (model_id is not False and type(model_id) is not int
                or rate_id is not False and type(rate_id) is not int
                or not isinstance(data, dict)
                or set(data) != {'specification', 'unit', 'price', 'basis', 'note'}):
            raise ValidationError('请核对附件型号、采购规格和单价。')
        unit, price, basis, note = (data[key] for key in ('unit', 'price', 'basis', 'note'))
        specification = data['specification']
        if not isinstance(specification, str) or not isinstance(note, str) or len(note) > 240:
            raise ValidationError('请填写有效的采购规格及价格依据。')
        specification = ' '.join(specification.split())
        if not specification or len(specification) > 120:
            raise ValidationError('采购规格须填写，最多 120 个字。')
        if (not isinstance(unit, str) or unit not in dict(UNITS)
                or not isinstance(basis, str) or basis not in dict(BASIS)
                or type(price) not in (int, float) or not 0 <= price < 10**10):
            raise ValidationError('请选择单位和价格性质，并输入有效的非负单价。')

        model = self._company_models([('id', '=', model_id)]) if model_id else self.env['nodo.draw.accessory']
        if (model_id or not rate_id) and not model:
            raise UserError('该附件型号不可用或不属于当前公司。')
        values = dict(price_per_unit=price, basis=basis, source_note=note.strip())
        if not rate_id:
            if revision is not None:
                raise UserError('附件价格档案已更新，请重新打开后填写。')
            return self.create(dict(values, code=model.code, name=model.name, specification=specification, unit=unit)).id

        rate = self.with_context(active_test=False).search([('id', '=', rate_id), ('company_id', '=', self.env.company.id)])
        if not rate or (model and rate.code != model.code.strip().upper()):
            raise UserError('请选择当前型号在本公司的价格档案。')
        if not rate.try_lock_for_update() or revision != rate.write_date.isoformat():
            raise UserError('附件单价已更新，请重新打开后编辑。')
        if not rate.active:
            raise UserError('附件价格档案已归档，请先恢复。')
        if rate.specification != specification or rate.unit != unit:
            raise ValidationError('已建档的采购规格和计价单位固定。')
        rate.write(values)
        return rate.id
