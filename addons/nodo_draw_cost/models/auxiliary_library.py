from sys import float_info

from psycopg2.extras import Json

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL

from odoo.addons.nodo_cost.models.auxiliary_price import UNITS
from odoo.addons.nodo_draw.models.workbench import guard

from .. import auxiliary_rules as rules


class DrawAccessory(models.Model):
    _inherit = 'nodo.draw.accessory'
    _rec_names_search = ('code', 'name')

    @api.depends('code', 'name', 'version')
    def _compute_display_name(self):
        for item in self:
            item.display_name = f'{item.code} · {item.name} · V{item.version:02}'


class AuxiliaryPrice(models.Model):
    _inherit = 'nodo.cost.auxiliary.price'
    _check_company_auto = True

    cad_model_id = fields.Many2one(
        'nodo.draw.accessory', string='模型版本', groups='base.group_system',
        check_company=True, ondelete='restrict', domain=[('state', '!=', 'retired')], copy=False,
    )
    cad_match_note = fields.Char(string='模型待匹配原因', size=240, groups='base.group_system', copy=False)
    cad_model_label = fields.Char(string='关联型号', compute='_compute_cad_model_label', compute_sudo=True)
    cad_imported_at = fields.Datetime(string='接入时间', related='cad_model_id.create_date', compute_sudo=True)
    cad_model_status = fields.Selection(
        [('unlinked', '待关联模型'), ('unmatched', '待匹配'), ('available', '已关联'),
         ('pending', '待工程核对'), ('retired', '模型已停用')],
        string='模型状态', compute='_compute_cad_model_status', store=True,
    )
    directory_category = fields.Selection(
        rules.DIRECTORY_CATEGORIES[:-1], string='目录类别', groups='base.group_system',
        help='留空时按料号或已登记模型的类别归类。',
    )
    directory_info = fields.Json(string='目录分类与标配规则', compute='_compute_directory_info', compute_sudo=True)

    @api.depends('code', 'variant', 'directory_category', 'cad_model_id.category')
    def _compute_directory_info(self):
        for item in self:
            item.directory_info = rules.directory_info(item.code, item.variant, item.cad_model_id.category,
                                                       item.directory_category)

    @api.depends('cad_model_id.display_name')
    def _compute_cad_model_label(self):
        for item in self:
            item.cad_model_label = item.cad_model_id.display_name if item.cad_model_id else False

    @api.depends('cad_model_id.state', 'cad_match_note')
    def _compute_cad_model_status(self):
        for item in self:
            item.cad_model_status = item.cad_model_id.state or ('unmatched' if item.cad_match_note else 'unlinked')

    @api.constrains('cad_model_id')
    def _check_cad_model_status(self):
        for item in self.sudo():
            model = item.cad_model_id
            if model.state == 'retired':
                raise ValidationError('请选择尚未停用的模型版本。')
            if model and model.definition.get('auxiliary') and (item.code, item.variant) not in self._model_price_keys(model):
                raise ValidationError('该辅料型号有独立单价，请从对应型号的档案维护。')

    def _read_linked_cad_model(self):
        self.ensure_one()
        guard(self.env)
        self.check_access('read')
        model = self.sudo().cad_model_id.with_env(self.env)
        if model:
            model.check_access('read')
        return model

    def auxiliary_model_preview(self):
        model = self._read_linked_cad_model()
        if not model:
            if self.cad_model_status == 'unmatched':
                return {'status': 'unmatched', 'note': self.sudo().cad_match_note}
            return {'status': 'unlinked'}
        if model.state == 'retired':
            return {'status': 'retired'}
        if model.company_id != self.env.company:
            return {'status': 'other_company'}
        card = model._card()
        return {'status': 'ready' if card['mesh'] else 'no_mesh', 'model': card}

    def _material_references(self):
        references = super()._material_references()
        usage = rules.standard_usage(self.code, self.variant)
        if usage:
            lock = usage['lock']
            references.append('AE 柜标配规则 · ' + (f'{lock} 锁具组合' if lock else rules.ITEMS[self.code][0]))

        self.env['nodo.draw.design'].flush_model(['company_id', 'auxiliary_choices', 'bom'])
        [(saved, handoff)] = self.env.execute_query(SQL("""
            SELECT count(*) FILTER (WHERE auxiliary_choices @> %s),
                   count(*) FILTER (WHERE EXISTS (
                       SELECT 1 FROM jsonb_array_elements(bom->'lines') AS line(value)
                       WHERE upper(btrim(line.value->>'code')) = %s
                   ))
              FROM nodo_draw_design
             WHERE company_id = %s
        """, Json({'items': [{'id': self.id}]}), self.code, self.company_id.id))
        if saved:
            references.append(f'{saved} 份柜体的已保存自选使用此档案')
        if handoff:
            references.append(f'{handoff} 份交接清单包含此料号')
        return references

    def _mark_material_reference_change(self):
        if self:
            # A new row version makes concurrent deletion recheck JSON references without changing price history.
            self.env.cr.execute(SQL('UPDATE %s SET write_date = write_date WHERE id IN %s',
                                    SQL.identifier(self._table), tuple(self.ids)))

    @api.model
    def list_auxiliary_models(self):
        guard(self.env)
        company = [('company_id', '=', self.env.company.id)]
        linked = set(self.search(company).sudo().mapped('cad_model_id').ids)
        models = self.env['nodo.draw.accessory'].search(
            company + [('state', '!=', 'retired')], order='create_date desc, code, version desc',
        )
        cards = []
        for model in models:
            usage = model.definition.get('auxiliary')
            if usage:
                cards.append(dict(model._card(), imported_at=fields.Datetime.to_string(model.create_date),
                                  linked=model.id in linked,
                                  match_note=usage.get('matchNote', '') if isinstance(usage, dict) else ''))
        return cards

    @api.model
    def _model_price_keys(self, model):
        own = (model.code.strip().upper(), 'common')
        registered = model.definition.get('auxiliary')
        legacy = tuple(registered) if isinstance(registered, list) and len(registered) == 2 else None
        return own, legacy

    @api.model
    def _rates_for_model_prices(self, models):
        codes = {key[0] for model in models for key in self._model_price_keys(model) if key}
        rates = self.with_context(active_test=False).search([
            ('company_id', '=', self.env.company.id), ('code', 'in', list(codes)),
        ])
        return {(rate.code, rate.variant): rate for rate in rates}

    @api.model
    def _own_model_rate(self, model, rates):
        own, legacy = self._model_price_keys(model)
        if own in rates:
            return rates[own]
        rate = rates.get(legacy)
        if rate and rate.sudo().cad_model_id.code == model.code:
            return rate
        return self.browse()

    @api.model
    def list_auxiliary_model_prices(self):
        self.check_access('read')
        user = self.env.user
        preview = user.has_group('base.group_system') or user.has_group('nodo_base.group_role_engineering')
        if not preview and not user.has_group('nodo_base.group_role_costing'):
            raise AccessError('您没有查看辅料目录的权限。')
        company_id = self.env.company.id
        models = self.env['nodo.draw.accessory']
        if not preview:
            models = models.sudo()
        models = models.search([('company_id', '=', company_id), ('state', '!=', 'retired')],
                               order='create_date desc, code, version desc').filtered(lambda model: model.definition.get('auxiliary'))
        rates = self._rates_for_model_prices(models)
        cards = []
        for model in models:
            card = model._card() if preview else {key: model[key] for key in ('id', 'code', 'name', 'version', 'state')}
            card['imported_at'] = fields.Datetime.to_string(model.create_date)
            card['directory_info'] = rules.directory_info(model.code.strip().upper(), 'common', model.category)
            rate = self._own_model_rate(model, rates)
            if rate:
                archive = rate.sudo()
                linked = archive.cad_model_id
                if linked and linked.code != model.code:
                    card['price_conflict'] = True
                else:
                    card['directory_info'] = rules.directory_info(rate.code, rate.variant, model.category,
                                                                  archive.directory_category)
                    card['rate'] = dict(id=rate.id, code=rate.code, unit=rate.unit, price=rate.price_per_unit,
                                        name=rate.name, variant=rate.variant, scope=rate.scope, selectable=rate.selectable,
                                        model_status=rate.cad_model_status, company_id=rate.company_id.id,
                                        basis=rate.basis, note=rate.source_note or '', active=rate.active,
                                        revision=rate.write_date.isoformat(), model_id=linked.id or False)
            cards.append(card)
        return cards

    @api.model
    def save_auxiliary_model_price(self, model_id, revision, data):
        user = self.env.user
        if not (user.has_group('base.group_system') or user.has_group('nodo_base.group_role_costing')):
            raise AccessError('仅核算员和管理员可维护辅料单价。')
        if type(model_id) is not int or not isinstance(data, dict) or set(data) != {'unit', 'price', 'basis', 'note'}:
            raise ValidationError('请核对型号、计价单位和单价。')
        company = self.env.company
        model = self.env['nodo.draw.accessory'].sudo().search([
            ('id', '=', model_id), ('company_id', '=', company.id), ('state', '!=', 'retired'),
        ], limit=1)
        if not model or not model.definition.get('auxiliary'):
            raise UserError('该型号已停用、不可用或不属于当前公司的辅料库。')
        if not model.try_lock_for_update(allow_referencing=True):
            raise UserError('该型号正在维护，请重新打开后再保存。')
        unit, amount, basis, note = (data[key] for key in ('unit', 'price', 'basis', 'note'))
        if unit not in tuple(value for value, _ in UNITS):
            raise ValidationError('请选择计价单位。')
        if type(amount) not in (int, float) or not 0 <= amount <= float_info.max:
            raise ValidationError('单价须为有效的非负金额。')
        if basis not in ('reference', 'business') or not isinstance(note, str) or len(note) > 240:
            raise ValidationError('请选择有效的价格性质，价格依据最多 240 个字。')
        values = dict(price_per_unit=amount, basis=basis, source_note=note.strip())
        rate = self._own_model_rate(model, self._rates_for_model_prices(model))
        if not rate:
            self.check_access('create')
            if revision is not None:
                raise UserError('型号单价已更新，请重新打开后填写。')
            own, _ = self._model_price_keys(model)
            return self.sudo().create(dict(values, company_id=company.id, code=own[0], name=model.name,
                                           variant=own[1], unit=unit, cad_model_id=model.id)).id

        rate.check_access('write')
        if not rate.try_lock_for_update() or revision != rate.write_date.isoformat():
            raise UserError('型号单价已更新，请重新打开后填写。')
        linked = rate.sudo().cad_model_id
        if linked and linked.code != model.code:
            raise UserError('该型号编码已用于其他档案，请核对编码。')
        if not rate.active:
            raise UserError('此型号的单价档案已归档，请先启用。')
        if unit != rate.unit:
            raise ValidationError('已建档型号的计价单位固定。')
        if linked:
            rate.write(values)
        else:
            rate.sudo().write(dict(values, cad_model_id=model.id))
        return rate.id

    def action_open_cad_model(self):
        model = self._read_linked_cad_model()
        if not model or model.state == 'retired':
            raise UserError('当前辅料没有可查看的模型版本。')
        if model.company_id != self.env.company:
            raise UserError('请切换到此辅料所属公司后查看模型。')
        if model.definition.get('auxiliary'):
            return {
                'type': 'ir.actions.client',
                'tag': 'nodo_draw_cost.auxiliary_model_view',
                'name': self.name,
                'target': 'new',
                'context': {'dialog_size': 'large', 'footer': False},
                'params': {'rateId': self.id},
            }
        action = self.env['ir.actions.actions']._for_xml_id('nodo_draw.action_accessory_library')
        return dict(action, params={'modelId': model.id})
