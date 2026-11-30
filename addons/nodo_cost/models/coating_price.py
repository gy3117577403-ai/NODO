import math
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


COATING_FINISHES = [('gloss', '平光'), ('orange', '橘纹')]
COLOR_CODE = re.compile(r'[A-Z0-9][A-Z0-9 ./_-]{0,39}\Z')


class CoatingPrice(models.Model):
    _name = 'nodo.cost.coating.price'
    _description = '喷涂原料价格'
    _order = 'effective_from desc, id desc'
    _rec_name = 'color_code'

    company_id = fields.Many2one('res.company', string='公司', required=True, index=True,
                                 default=lambda self: self.env.company)
    color_code = fields.Char(string='色号', required=True, size=40)
    color_name = fields.Char(string='颜色名称', required=True, size=60)
    finish = fields.Selection(COATING_FINISHES, string='纹理', required=True, default='orange')
    price_per_m2 = fields.Float(string='原料单价（元/㎡）', digits=(14, 4), required=True)
    effective_from = fields.Date(string='生效日期', required=True, default=fields.Date.context_today)
    basis = fields.Selection([('reference', '参考价'), ('business', '业务价')], string='价格性质',
                             required=True, default='reference')
    source_note = fields.Char(string='原料价格依据', size=240)
    active = fields.Boolean(string='启用', default=True)

    _price = models.Constraint(
        "CHECK(price_per_m2 > 0 AND price_per_m2 < 'Infinity'::numeric)", '每平方米喷涂原料单价须大于零。')
    _unique_rate = models.Constraint('UNIQUE(company_id, color_code, finish, effective_from)',
                                     '本公司同一色号、纹理和日期已有单价，请维护原记录。')

    def _validated(self, values):
        if 'company_id' in values and not self.env.su and values['company_id'] not in self.env.companies.ids:
            raise AccessError('只能维护获授权公司的喷涂价格。')
        if 'color_code' in values:
            code = values['color_code']
            code = re.sub(r'^RAL\s+(?=\d)', 'RAL', code.strip().upper()) if isinstance(code, str) else ''
            if not COLOR_CODE.fullmatch(code):
                raise ValidationError('请填写有效的色号，如 RAL7035。')
            values = {**values, 'color_code': code}
        if 'price_per_m2' in values:
            value = values['price_per_m2']
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValidationError('每平方米喷涂原料单价须大于零。')
        return values

    def _notify_workbenches(self):
        roles = self.env.ref('nodo_base.group_role_engineering') | self.env.ref('base.group_system')
        roles._bus_send('nodo.cost/coating_prices_changed', {})

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create([self._validated(vals) for vals in vals_list])
        records._notify_workbenches()
        return records

    def write(self, vals):
        result = super().write(self._validated(vals))
        self._notify_workbenches()
        return result

    def _rate_key(self):
        return f'{self.color_code}|{self.finish}'

    def _rate_details(self):
        return dict(id=self.id, key=self._rate_key(), code=self.color_code, name=self.color_name,
                    finish=dict(COATING_FINISHES)[self.finish], price=self.price_per_m2, basis=self.basis,
                    source=self.source_note or '', date=fields.Date.to_string(self.effective_from))

    @api.model
    def _coating_rates(self, company):
        prices = self.search([('company_id', '=', company.id),
                              ('effective_from', '<=', fields.Date.context_today(self))])
        rates = {}
        for price in prices:
            rates.setdefault(price._rate_key(), price)
        return {key: price._rate_details() for key, price in rates.items()}
