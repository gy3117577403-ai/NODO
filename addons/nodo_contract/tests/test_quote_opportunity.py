from lxml import etree

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('nodo', 'post_install', '-at_install')
class TestQuoteOpportunity(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        groups = 'nodo_base.group_role_sales,sales_team.group_sale_salesman'
        cls.seller = new_test_user(cls.env, login='opportunity-sales@nodo.test', groups=groups)
        cls.other = new_test_user(cls.env, login='other-opportunity-sales@nodo.test', groups=groups)
        cls.costing = new_test_user(cls.env, login='opportunity-costing@nodo.test', groups='nodo_base.group_role_costing')
        cls.customer = cls.env['res.partner'].create({'name': '溪岬钣配有限公司', 'is_company': True})
        cls.lead = cls.env['crm.lead'].create({
            'name': 'AE-202 询价', 'type': 'opportunity', 'partner_id': cls.customer.id,
            'user_id': cls.seller.id, 'company_id': cls.env.company.id,
        }).with_user(cls.seller)

    def _create_quote_from(self, lead):
        action = lead.action_sale_quotations_new()
        return self.env['sale.order'].with_user(self.seller).with_context(**action['context']).create({
            'partner_id': action['context']['default_partner_id'],
        })

    def test_activity_entry_creates_managed_quote_with_source_and_backlinks(self):
        self.lead.activity_schedule('mail.mail_activity_data_todo', summary='核对柜体规格和客户原图')
        view_id = self.env.ref('crm.crm_lead_view_list_activities').id
        listing = etree.fromstring(self.lead.get_view(view_id, 'list')['arch'])
        self.assertEqual(listing.get('sample'), '0')
        self.assertTrue(listing.xpath("//button[@name='action_sale_quotations_new']"))
        action = self.lead.action_sale_quotations_new()
        self.assertTrue(action['context']['nodo_quote_entry'])
        self.assertEqual(action['context']['default_partner_id'], self.customer.id)
        quote = self._create_quote_from(self.lead)
        self.assertEqual((quote.nodo_contract, quote.nodo_quote_stage), (True, 'selection'))
        self.assertEqual((quote.partner_id, quote.opportunity_id, quote.user_id),
                         (self.customer, self.lead, self.seller))
        self.assertEqual(self.lead.action_view_sale_quotation()['res_id'], quote.id)
        self.assertEqual(quote.action_nodo_open_opportunity()['res_id'], self.lead.id)
        self.assertTrue(quote.nodo_can_open_opportunity)
        self.assertFalse(quote.with_user(self.costing).nodo_can_open_opportunity)
        with self.assertRaises(AccessError):
            quote.with_user(self.costing).action_nodo_open_opportunity()
        with self.assertRaises(AccessError):
            quote.write({'opportunity_id': False})

    def test_related_quotes_list_keeps_opportunity_domain(self):
        expected = self._create_quote_from(self.lead) | self._create_quote_from(self.lead)
        unrelated = self.env['sale.order'].with_user(self.seller).with_context(nodo_quote_entry=True).create({
            'partner_id': self.customer.id,
        })
        action = self.lead.action_view_sale_quotation()
        self.assertIn((self.env.ref('sale.view_quotation_tree').id, 'list'), action['views'])
        rows = self.env['sale.order'].with_user(self.seller).search(action['domain'])
        self.assertEqual(set(rows.ids), set(expected.ids))
        self.assertNotIn(unrelated, rows)

    def test_only_accessible_active_opportunities_can_be_linked(self):
        create_quote = self.env['sale.order'].with_user(self.seller).with_context(nodo_quote_entry=True).create
        hidden = self.lead.sudo().copy({'user_id': self.other.id})
        self.assertFalse(hidden.with_user(self.seller).has_access('read'))
        with self.assertRaises(AccessError):
            create_quote({'partner_id': self.customer.id, 'opportunity_id': hidden.id})
        self.lead.sudo().active = False
        with self.assertRaisesRegex(ValidationError, '有效商机'):
            create_quote({'partner_id': self.customer.id, 'opportunity_id': self.lead.id})
