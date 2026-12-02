from odoo import api, models
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.nodo_contract.models.workflow import APPROVAL, COSTING, has_role, require_role
from odoo.addons.nodo_contract.services.quote_price import checked_number

from .cost_trial import PRICING_RATES
from .sale_order import AE_LOCAL_SOURCE


TRIAL_STAGES = ('selection', 'costing')


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_check_quote_cost_read(self):
        self.ensure_one()
        require_role(self.env, COSTING, APPROVAL)
        self.check_access('read')
        if not self.nodo_contract or self.company_id != self.env.company:
            raise AccessError('请在报价所属公司查看核算清单。')

    @api.readonly
    def get_nodo_sales_quote_cost_lines(self):
        self._nodo_check_quote_cost_read()
        version = self.sudo().nodo_active_version_id
        document = version.customer_document or {}
        results = version.pricing_data or {}
        issued_rows = {row.get('line_id'): row for row in document.get('lines', [])}
        rows = []
        for line in self.order_line.sudo().sorted(lambda item: (item.sequence, item.id)).filtered(lambda item: not item.display_type):
            result = results.get(str(line.id), {})
            single_trial = (not result and self.nodo_quote_stage == 'costing'
                            and line.nodo_draw_design_id and line._nodo_sale_assembly_kind() == 'single')
            is_ae = single_trial or line._nodo_uses_local_ae_price() or result.get('source') == AE_LOCAL_SOURCE
            kind = 'ae' if is_ae else 'original' if line.nodo_specification else 'selection'
            issued = issued_rows.get(line.id, {})
            row = dict(
                id=line.id, name=line.product_id.name or line.name, spec=line.nodo_specification or '',
                quantity=line.product_uom_qty, kind=kind, unit=issued.get('unit_price'), amount=issued.get('total'),
                cost=result.get('cost_snapshot', {}).get('trial', {}).get('line'),
            )
            if kind == 'original':
                values = result.get('item', {}).get('quote_cost_display', {}).get('values', {})
                row.update(
                    coefficient=line.nodo_coefficient,
                    cost_freight=line.nodo_freight if line.nodo_freight_mode == 'MANUAL' else None,
                    customer_freight=line.nodo_quote_freight if line.nodo_quote_freight_mode == 'MANUAL' else None,
                    freight_mode=line.nodo_quote_freight_mode,
                    original_costs=[dict(name=key, value=value) for key, value in values.items()
                                    if value is None or isinstance(value, str) or checked_number(value)],
                )
            rows.append(row)
        formal_totals = None
        if document:
            included = document.get('tax_included')
            quoted = document.get('total')
            matching = (included == (self.document_tax_mode == 'tax_included') and quoted is not None
                        and not self.currency_id.compare_amounts(quoted, self.amount_total if included else self.amount_untaxed))
            formal_totals = dict(
                version=version.name, total=quoted, tax_included=included,
                untaxed=self.amount_untaxed if matching else quoted if not included else None,
                tax=self.amount_tax if matching else None,
                included=self.amount_total if matching else quoted if included else None,
                cost=self.currency_id.round(sum(row['cost'] for row in rows))
                if rows and all(row['cost'] is not None for row in rows) else None,
            )
        return dict(rows=rows, formal=formal_totals,
                    tax_included=self.document_tax_mode == 'tax_included')

    def _nodo_sales_trial_customer_totals(self, line, values):
        price, quantity = values['options'].get('quote'), values['quantity']
        if price is None or not quantity:
            return None
        line = line.sudo().with_company(self.company_id)
        currency = line.currency_id
        gross = currency.round(price * quantity)
        totals = dict(total=gross, untaxed=None, tax=None)
        if not line.tax_ids:
            return dict(totals, status='待确认对客税种')
        tax = self.env['account.tax'].sudo().with_company(self.company_id)
        base = line._prepare_base_line_for_taxes_computation(
            price_unit=price, quantity=quantity, discount=0, document_tax_mode='tax_included',
        )
        tax._add_tax_details_in_base_lines([base], self.company_id)
        tax._round_base_lines_tax_details([base], self.company_id)
        amounts = tax._get_tax_totals_summary([base], currency, self.company_id)
        if currency.compare_amounts(amounts['total_amount_currency'], gross):
            return dict(totals, status='对客税额待核对')
        return dict(totals, untaxed=amounts['base_amount_currency'], tax=amounts['tax_amount_currency'])

    @api.readonly
    def preview_nodo_sales_quote_cost(self, line_id, draft=None, quantity=None):
        self._nodo_check_quote_cost_read()
        line = self._nodo_draw_assembly_line(line_id)
        can_preview = has_role(self.env, COSTING) and self.nodo_quote_stage in TRIAL_STAGES
        if (draft is not None or quantity is not None) and not can_preview:
            raise AccessError('当前报价阶段或岗位只能查看核算。')
        if quantity is not None and (not checked_number(quantity) or quantity < 1 or quantity != int(quantity)):
            raise ValidationError('试算台数须为正整数。')
        public = self.sudo()
        sale = dict(id=self.id, name=self.name, stage=self.nodo_quote_stage, quantity=line.product_uom_qty)
        active = public.nodo_active_version_id
        result = (active.pricing_data or {}).get(str(line.id), {})
        if self.nodo_quote_stage not in TRIAL_STAGES and result.get('source') == AE_LOCAL_SOURCE:
            saved = self.env['nodo.contract.cost.trial'].search([
                ('id', '=', result.get('cost_version_id')), ('line_id', '=', line.id),
            ], limit=1)
            if saved:
                versions = self.env['nodo.contract.cost.trial'].search([('line_id', '=', line.id)])
                return dict(allowed=True, values=saved.payload, basis=saved.basis_snapshot, rates=PRICING_RATES,
                            sale=sale, can_preview=False, editable=False, can_save=False, current=saved._header(),
                            versions=[record._header() for record in versions], frozen=active.name)
        if not (line.sudo()._nodo_uses_local_ae_price() or line.sudo()._nodo_sale_assembly_kind()):
            return dict(allowed=True, unavailable='当前规格沿用原计价。')
        report = line._nodo_draw_assembly_status(draft, quantity)
        if not report['trial']:
            return dict(allowed=True, unavailable=report['status'])
        design = line.sudo()._nodo_current_draw_design()
        basis = design._quote_basis_snapshot(report['costs'], report['rows'], design.sale_sheet_usage_id)
        latest = line.sudo().nodo_draw_cost_version_id
        payload = design._quote_summary_view(report['trial'], basis, latest, sale=sale)
        payload.update(
            can_preview=can_preview, customer_totals=self._nodo_sales_trial_customer_totals(line, payload['values']),
            editable=payload['editable'] and can_preview, can_save=payload['can_save'] and can_preview,
        )
        if not report['local_pricing']:
            payload['return_issue'] = '先在技术工作台生成报价图与核算，再将完整核算回填原报价。'
        return payload
