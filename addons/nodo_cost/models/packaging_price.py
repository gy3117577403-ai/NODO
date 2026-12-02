import math

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


class PackagingPrice(models.Model):
    _name = 'nodo.cost.packaging.price'
    _description = '包装价格'
    _order = 'name, effective_from desc, id desc'

    company_id = fields.Many2one('res.company', string='公司', required=True, index=True,
                                 default=lambda self: self.env.company)
    name = fields.Char(string='包装名称', required=True, size=80)
    specification = fields.Char(string='规格／材质', size=160)
    unit = fields.Char(string='计价单位', required=True, size=16)
    price_per_unit = fields.Float(string='单价（元）', required=True, digits=(14, 4))
    effective_from = fields.Date(string='生效日期', required=True, default=fields.Date.context_today)
    source_note = fields.Char(string='价格来源', size=240)
    active = fields.Boolean(string='启用', default=True)

    _positive_price = models.Constraint(
        "CHECK(price_per_unit > 0 AND price_per_unit < 'Infinity'::numeric)",
        '包装单价须大于零。',
    )

    def _validate_values(self, values):
        if 'company_id' in values and not self.env.su and values['company_id'] not in self.env.companies.ids:
            raise AccessError('只能维护获授权公司的包装价格。')
        if 'price_per_unit' in values:
            price = values['price_per_unit']
            if type(price) not in (int, float) or not math.isfinite(price) or price < 0.0001:
                raise ValidationError('请填写有效的包装单价，最小金额为 0.0001 元。')

    @api.constrains('name', 'unit')
    def _check_name_and_unit(self):
        if any(not (row.name or '').strip() or not (row.unit or '').strip() for row in self):
            raise ValidationError('请填写包装名称和计价单位。')

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            self._validate_values(values)
        return super().create(vals_list)

    def write(self, vals):
        self._validate_values(vals)
        return super().write(vals)
