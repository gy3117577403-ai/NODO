from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .auxiliary_price import UNITS


CATEGORIES = [
    ('base', '底座与支撑'), ('interior', '柜内安装'), ('door', '门与隔板'),
    ('ventilation', '通风与防护'), ('mounting', '挂装与移动'), ('connection', '连接与固定'),
    ('electrical', '电气与布线'), ('sample', '样件'), ('other', '未分类'),
]
STANDARD_ROLES = [
    ('fixed', '固定标配'), ('conditional', '条件标配'),
    ('nonstandard', '非标配'), ('pending', '标配待核'),
]
BASIS = [('reference', '参考价'), ('business', '业务价')]
DEFAULT_SPECIFICATION = '标准规格'
PRICE_TOPIC = 'nodo.cost/accessory_prices_changed'


class AccessoryPrice(models.Model):
    _name = 'nodo.cost.accessory.price'
    _description = '附件价格档案'
    _order = 'code, specification, id'

    company_id = fields.Many2one('res.company', string='公司', required=True, index=True,
                                 default=lambda self: self.env.company)
    code = fields.Char(string='附件型号', required=True, size=100, index=True)
    name = fields.Char(string='附件名称', required=True, size=120)
    specification = fields.Char(string='采购规格', required=True, size=120, default=DEFAULT_SPECIFICATION)
    unit = fields.Selection(UNITS, string='计价单位', required=True)
    price_per_unit = fields.Float(string='附件单价（元）', digits=(14, 4), required=True, default=0)
    basis = fields.Selection(BASIS, string='价格性质', required=True, default='reference')
    source_note = fields.Char(string='价格依据', size=240)
    category = fields.Selection(CATEGORIES, string='目录类别', groups='base.group_system')
    standard_role = fields.Selection(STANDARD_ROLES, string='标配身份', required=True, default='pending',
                                     groups='base.group_system')
    selection_note = fields.Char(string='选用条件或依据', size=240, groups='base.group_system')
    active = fields.Boolean(string='启用', default=True)

    _unique_specification = models.UniqueIndex(
        '(company_id, code, lower(specification))', '此附件型号和采购规格已有档案，请维护原记录。',
    )
    _valid_price = models.Constraint(
        'CHECK(price_per_unit >= 0 AND price_per_unit < 10000000000)', '附件单价须为有效的非负金额。',
    )

    def _notify_price_change(self):
        roles = self.env.ref('nodo_base.group_role_engineering') | self.env.ref('base.group_system')
        roles._bus_send(PRICE_TOPIC, {})

    @api.constrains('standard_role', 'selection_note')
    def _check_selection_note(self):
        if any(item.standard_role in ('fixed', 'conditional') and not (item.selection_note or '').strip()
               for item in self.sudo()):
            raise ValidationError('请填写标配的适用条件或规则依据。')

    @api.model_create_multi
    def create(self, vals_list):
        normalized = []
        for vals in vals_list:
            code = (vals.get('code') or '').strip().upper()
            specification = ' '.join((vals.get('specification', DEFAULT_SPECIFICATION) or '').split())
            name = (vals.get('name') or '').strip()
            if not (code and name and specification):
                raise ValidationError('请填写附件型号、名称和采购规格。')
            if len(code) > 100 or len(name) > 120 or len(specification) > 120:
                raise ValidationError('附件型号、名称或采购规格超出允许长度。')
            if vals.get('company_id', self.env.company.id) != self.env.company.id:
                raise AccessError('请切换到附件档案所属公司后建档。')
            if not vals.get('active', True) or not self.env.context.get('default_active', True):
                self._check_management_role()
            normalized.append(dict(vals, code=code, name=name, specification=specification,
                                   company_id=self.env.company.id))
        prices = super().create(normalized)
        prices._notify_price_change()
        return prices

    def write(self, vals):
        self.check_access('write')
        self._check_current_company()
        fields_ = {'company_id', 'code', 'specification', 'unit'} & vals.keys()
        for item in self:
            for name in fields_:
                original = item.company_id.id if name == 'company_id' else item[name]
                if vals[name] != original:
                    raise ValidationError('已建档的型号、采购规格和计价单位固定。请为新规格建立独立档案。')
        if 'active' in vals:
            changed = self.filtered(lambda item: item.active != bool(vals['active']))
            if changed:
                changed._check_management_role()
                if not vals['active']:
                    changed._check_prices_unused()
        result = super().write(vals)
        if vals.keys() & {'price_per_unit', 'basis', 'source_note', 'active', 'name'}:
            self._notify_price_change()
        return result

    def _check_current_company(self):
        if any(item.company_id != self.env.company for item in self):
            raise AccessError('请切换到附件档案所属公司后维护。')

    def _check_management_role(self):
        if not self.env.su and not self.env.user.has_group('base.group_system'):
            raise AccessError('仅系统管理员可归档、恢复或删除附件价格档案。')

    def _price_references(self):
        self.ensure_one()
        return []

    def accessory_price_management(self):
        self.ensure_one()
        self._check_management_role()
        self.check_access('read')
        self._check_current_company()
        return dict(active=self.active, references=self._price_references())

    def _check_prices_unused(self):
        if len(self.try_lock_for_update()) != len(self):
            raise UserError('价格档案正在变更，请重新打开菜单核对。')
        for price in self:
            reasons = price._price_references()
            if reasons:
                raise UserError(f'「{price.name} · {price.specification}」正在使用（' + '、'.join(reasons) + '）。')

    @api.ondelete(at_uninstall=False)
    def _unlink_if_price_unused(self):
        self._check_management_role()
        self._check_current_company()
        self._check_prices_unused()

    def unlink(self):
        result = super().unlink()
        self._notify_price_change()
        return result
