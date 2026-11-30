import hashlib
import json
import re
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.nodo_contract.models.workflow import APPROVAL, COSTING, COST_GROUPS, has_role
from odoo.addons.nodo_contract.services.quote_price import checked_number
from odoo.addons.nodo_draw.models.workbench import read_json
from odoo.addons.nodo_draw_cost.models.auxiliary_cost import money, rounded_money


JE_BASE = Decimal('160.7556')
JE_WEIGHT_RATE = Decimal('1.685943')
JE_ADJUSTMENT = Decimal('1.0')
JE_REFERENCE = dict(width=1000, height=1000, depth=300, weight=62.4, source='人工公式表xlsx.xlsx · JE 第 7 行')
STEEL_KG_PER_MM3 = Decimal('0.00000785')
AUTO_FREIGHT_RATE = Decimal('1')
MANUFACTURING_RATE = Decimal('0.04')
MANAGEMENT_RATE = Decimal('0.05')
TAX_RATE = Decimal('0.15')
PRICING_RATES = dict(manufacturing=int(MANUFACTURING_RATE * 100), management=int(MANAGEMENT_RATE * 100),
                     tax=int(TAX_RATE * 100))
AE_PLATES = {
    'wrap': ('围板', ['wrap']),
    'top': ('顶板', ['top']),
    'bottom': ('底板', ['bottom']),
    'door': ('左门板', ['door']),
    'door_right': ('右门板', ['door_right']),
    'mount': ('安装板', ['mount']),
    'brace': ('门内加强件', ['brace_left', 'brace_right', 'brace_left_right', 'brace_right_right']),
}


def trial_fingerprint(payload):
    values = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(values.encode()).hexdigest()


def trial_options(values):
    if (not isinstance(values, dict) or set(values) not in ({'mode', 'manual'}, {'mode', 'manual', 'quote'})
            or values['mode'] not in ('auto', 'manual')):
        raise ValidationError('请选择自动或手填成本运费。')
    manual = values['manual'] if values['mode'] == 'manual' else None
    if manual is not None and (type(manual) not in (int, float) or not 0 <= manual < 10**14):
        raise ValidationError('单台成本运费须为有效的非负金额。')
    options = dict(mode=values['mode'], manual=money(Decimal(str(manual))) if manual is not None else None)
    quote = values.get('quote')
    if quote is not None:
        if type(quote) not in (int, float) or not 0.01 <= quote < 10**14:
            raise ValidationError('请填写大于零的每台试算报价，最小金额为 0.01 元。')
        options['quote'] = money(Decimal(str(quote)))
    return options


def trial_pricing(quote, four_costs, freight, base_cost):
    quote = Decimal(str(quote))
    manufacturing = rounded_money(quote * MANUFACTURING_RATE)
    management = rounded_money(quote * MANAGEMENT_RATE)
    pricing = dict(
        rates=PRICING_RATES,
        manufacturing=float(manufacturing), management=float(management), tax_base=None, tax=None,
        gross_margin=None, net_margin=None, error='',
    )
    if four_costs is None or freight is None:
        return None, pricing
    tax_base = quote - Decimal(str(four_costs)) - Decimal(str(freight))
    pricing['tax_base'] = float(tax_base)
    if tax_base < 0:
        pricing['error'] = f'税基为负（{tax_base:.2f} 元/台）。请核对试算报价和扣减项。'
        return None, pricing
    tax = rounded_money(tax_base * TAX_RATE)
    pricing['tax'] = float(tax)
    if base_cost is None:
        return None, pricing
    production_and_freight = Decimal(str(base_cost)) + manufacturing
    total = production_and_freight + management + tax
    pricing.update(gross_margin=money((quote - production_and_freight) * 100 / quote),
                   net_margin=money((quote - total) * 100 / quote))
    return money(total), pricing


def je_labor(job, info, eligible):
    reference = JE_REFERENCE
    empty = dict(amount=None, net_weight=None, parts=[], reference=reference)
    if not eligible:
        return dict(empty, label='待核对人工规则')
    if not job or info.get('state') != 'done' or info.get('issues') or 'mesh' not in info.get('files', ()):
        return dict(empty, label='待同版三维净重')
    folder = job._folder()
    status = read_json(folder / 'status.json')
    run = status.get('run') or ''
    if not re.fullmatch(r'run-[a-f0-9]{32}', run) or status.get('files', {}).get('mesh') != 'mesh.json':
        return dict(empty, label='待读取同版实体')
    model = read_json(folder / run / 'mesh.json')
    members = {part['id']: part for part in model.get('parts', []) if not part.get('accessoryId')}
    net, measured = Decimal(0), []
    for label, identities in AE_PLATES.values():
        volumes = [members.get(identity, {}).get('volume') for identity in identities]
        if not all(checked_number(volume) and volume > 0 for volume in volumes):
            return dict(empty, label=f'{label}净重待核对')
        kg = sum(Decimal(str(volume)) for volume in volumes) * STEEL_KG_PER_MM3
        net += kg
        measured.append(dict(name=label, quantity=len(identities), weight=float(kg)))
    amount = (JE_BASE + JE_WEIGHT_RATE * net) * JE_ADJUSTMENT
    return dict(amount=money(amount), net_weight=float(net), parts=measured, label='旧 JE 公式试算',
                base=float(JE_BASE), rate=float(JE_WEIGHT_RATE), adjustment=float(JE_ADJUSTMENT),
                reference={**reference, 'difference': float(net - Decimal(str(reference['weight'])))})


def trial_freight(company, cabinet_weight, rows, options, quantity):
    known_kg = Decimal(str(cabinet_weight)) if cabinet_weight is not None else None
    prices = company.env['nodo.cost.accessory.price'].browse([row['rate_id'] for row in rows if row['rate_id']]).exists()
    by_id = {price.id: price for price in prices if price.company_id == company and price.active}
    attachments = []
    for row in rows:
        rate = by_id.get(row['rate_id'])
        eligible = rate and row['issue'] not in ('待核对每台件数', '填写的型号与附件成本规格待核对')
        state = rate.freight_weight_state if eligible else 'pending'
        weight = Decimal(str(rate.freight_weight_kg)) * Decimal(str(row['quantity'])) if state == 'include' else None
        if known_kg is not None and weight is not None:
            known_kg += weight
        attachments.append(dict(name=row['name'], code=row['code'], quantity=row['quantity'], state=state,
                                weight=float(weight) if weight is not None else None))
    known = money(known_kg * AUTO_FREIGHT_RATE) if known_kg is not None else None
    pending = known is None or any(row['state'] == 'pending' for row in attachments)
    auto = None if pending else known
    amount = options['manual'] if options['mode'] == 'manual' else auto
    label = '手填' if amount is not None and options['mode'] == 'manual' else ''
    if amount is None:
        label = '待填每台运费' if options['mode'] == 'manual' else '待核对计重'
    return dict(amount=amount, line=money(Decimal(str(amount)) * quantity) if amount is not None and quantity else None,
                label=label, rate=float(AUTO_FREIGHT_RATE), cabinet_weight=cabinet_weight,
                known=known, known_line=money(Decimal(str(known)) * quantity) if known is not None and quantity else None,
                pending=pending, rows=attachments)


def calculate_trial(design, job, info, costs, options, quantity, freight_rows, *, use_je_labor):
    labor = je_labor(job, info, use_je_labor)
    if labor['amount'] is not None and quantity:
        labor['line'] = money(Decimal(str(labor['amount'])) * quantity)
    freight = trial_freight(design.company_id, costs['sheet'].get('billable'), freight_rows, options, quantity)
    amounts = [costs['total'], labor['amount'], freight['amount']]
    unit = None if None in amounts else money(sum(Decimal(str(amount)) for amount in amounts))
    values = dict(design=design.id, model=job.id or None, quantity=quantity, options=options, labor=labor,
                  freight=freight, components={key: costs[key]['amount'] for key in ('sheet', 'auxiliary', 'accessory', 'coating')},
                  prior=costs['total'], unit=unit, line=None)
    if 'quote' in options:
        unit, pricing = trial_pricing(options['quote'], costs['total'], freight['amount'], unit)
        values.update(pricing=pricing, unit=unit)
    if unit is not None and quantity:
        values['line'] = money(Decimal(str(unit)) * quantity)
    return values


class AccessoryPrice(models.Model):
    _inherit = 'nodo.cost.accessory.price'

    freight_weight_state = fields.Selection([
        ('pending', '待核对'), ('include', '计入自动运费'), ('exclude', '确认免计'),
    ], default='pending', required=True, string='运费计重')
    freight_weight_kg = fields.Float(string='单件计重（kg）', digits=(16, 6))

    @api.constrains('freight_weight_state', 'freight_weight_kg', 'unit')
    def _check_freight_weight(self):
        for price in self:
            if price.freight_weight_state == 'include' and (
                    price.unit != 'piece' or not checked_number(price.freight_weight_kg) or price.freight_weight_kg <= 0):
                raise ValidationError('按件计价的附件须填写大于零的单件重量。')


class CostTrial(models.Model):
    _name = 'nodo.contract.cost.trial'
    _description = '单柜成本试算版本'
    _order = 'number desc, id desc'
    _rec_name = 'number'
    _check_company_auto = True

    line_id = fields.Many2one('sale.order.line', required=True, index=True, ondelete='cascade', check_company=True)
    company_id = fields.Many2one(related='line_id.company_id', store=True, index=True)
    number = fields.Integer(required=True)
    fingerprint = fields.Char(required=True, groups=COST_GROUPS)
    payload = fields.Json(required=True, groups=COST_GROUPS)
    basis_snapshot = fields.Json(string='保存时的成本依据', groups=COST_GROUPS)

    _unique_line_version = models.Constraint('UNIQUE(line_id, number)', '当前报价行已有此试算版本。')

    def write(self, vals):
        raise UserError('已保存的成本试算版本只读。')

    @api.ondelete(at_uninstall=False)
    def _unlink_except_uninstall(self):
        raise UserError('已保存的成本试算版本须保留。')

    def _header(self):
        self.ensure_one()
        data = self.payload
        return dict(id=self.id, name=f'V{self.number:02}', quantity=data['quantity'], mode=data['options']['mode'])


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    nodo_draw_cost_version_id = fields.Many2one(
        'nodo.contract.cost.trial', string='最近成本试算', groups=COST_GROUPS, check_company=True,
        readonly=True, copy=False, ondelete='set null',
    )

    def _nodo_cost_trial(self, design, job, info, costs, draft):
        self.ensure_one()
        line = self.sudo()
        latest = line.nodo_draw_cost_version_id
        options = (latest.payload['options'] if latest and latest.payload['design'] == design.id else
                   dict(mode='auto', manual=None)) if draft is None else trial_options(draft)
        quantity = line.product_uom_qty
        quantity = int(quantity) if checked_number(quantity) and quantity >= 1 and quantity == int(quantity) else None
        values = calculate_trial(design, job, info, costs, options, quantity, design.sale_assembly_rows or [],
                                 use_je_labor=line.product_id.nodo_cabinet_series == 'JE' and line.nodo_material == 'SECC')
        fingerprint = trial_fingerprint(values)
        versions = self.env['nodo.contract.cost.trial'].search([('line_id', '=', self.id)])
        editable = has_role(self.env, COSTING) and line.order_id.nodo_quote_stage == 'costing'
        return dict(values=values, fingerprint=fingerprint, versions=[record._header() for record in versions],
                    current=latest._header() if latest and latest.fingerprint == fingerprint else None,
                    editable=editable, can_save=bool(quantity and job and editable and not values.get('pricing', {}).get('error')))
