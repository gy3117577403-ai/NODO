from odoo import models

from .workflow import APPROVAL, COSTING, SALES, has_role


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    def _prepare_opportunity_quotation_context(self):
        context = super()._prepare_opportunity_quotation_context()
        if not has_role(self.env, SALES):
            return context
        self.check_access('read')
        # The managed quote retains the source and customer. Its owner is set
        # by the quote workflow to the salesperson creating it.
        return {
            'nodo_quote_entry': True,
            **{key: value for key, value in context.items() if key in (
                'active_test', 'default_opportunity_id', 'default_partner_id',
                'default_company_id', 'default_team_id',
            )},
        }

    def action_view_sale_quotation(self):
        action = super().action_view_sale_quotation()
        if has_role(self.env, SALES, COSTING, APPROVAL) and not action.get('res_id'):
            # The sales dashboard has its own filters. Use the record list here
            # so the standard opportunity domain limits which quotes are shown.
            quote_list = self.env.ref('sale.view_quotation_tree').id
            action['views'] = [(quote_list if mode == 'list' else view, mode) for view, mode in action['views']]
            action['context'].pop('search_default_draft', None)
        return action
