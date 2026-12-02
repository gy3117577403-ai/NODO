from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from ..models.customer import CUSTOMER_SUBJECT
from ..models.workflow import workflow_change


@tagged('nodo', 'post_install', '-at_install')
class TestCustomerQuoteLink(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.seller = new_test_user(cls.env, login='customer-quote@nodo.test', groups='nodo_base.group_role_sales')
        cls.colleague = new_test_user(cls.env, login='other-quote@nodo.test', groups='nodo_base.group_role_sales')
        cls.technician = new_test_user(cls.env, login='customer-engineering@nodo.test', groups='nodo_base.group_role_engineering')
        cls.partners = cls.env['res.partner']
        cls.customer, cls.homonym = cls.partners.create([
            {'name': '澄屿成套设备', 'is_company': True, 'ref': 'CY-0212', 'city': '砚湾',
             'nodo_customer_alias': '澄屿机柜', 'user_id': cls.colleague.id},
            {'name': '澄屿成套设备', 'is_company': True, 'ref': 'CY-0213', 'city': '杉汀'},
        ])
        cls.primary, cls.secondary, cls.invoice, cls.first_delivery, cls.second_delivery = cls.partners.create([
            {'name': name, 'type': kind, 'parent_id': cls.customer.id, 'street': street, 'phone': phone}
            for name, kind, street, phone in (
                ('顾航', 'contact', False, '0571-00000021'), ('沈遥', 'contact', False, '0571-00000022'),
                ('开票处', 'invoice', '砚湾路 6 号', False),
                ('一号收货点', 'delivery', '砚湾路 12 号', False),
                ('二号收货点', 'delivery', '砚湾路 18 号', False),
            )
        ])
        cls.customer.write({'nodo_primary_contact_id': cls.primary.id, 'nodo_default_delivery_id': cls.first_delivery.id})
        cls.foreign_contact, cls.foreign_delivery = cls.partners.create([
            {'name': '姚衡', 'type': 'contact', 'parent_id': cls.homonym.id},
            {'name': '杉汀收货点', 'type': 'delivery', 'parent_id': cls.homonym.id},
        ])
        cls.orders = cls.env['sale.order'].with_user(cls.seller).with_context(nodo_quote_entry=True)

    def _quote(self, **values):
        return self.orders.create({'partner_id': self.customer.id, **values})

    def test_contact_and_addresses_remain_local_to_quote(self):
        quote = self._quote()
        self.assertEqual(quote.user_id, self.seller)
        self.assertEqual(quote.nodo_quote_contact_id, self.primary)
        self.assertEqual(quote.nodo_quote_contact_phone, self.primary.phone)
        self.assertEqual(quote.partner_invoice_id, self.invoice)
        self.assertEqual(quote.partner_shipping_id, self.first_delivery)
        quote.write({'nodo_quote_contact_id': self.secondary.id, 'partner_shipping_id': self.second_delivery.id})
        quote.invalidate_recordset()
        self.assertEqual(quote.nodo_quote_contact_id, self.secondary)
        self.assertEqual(quote.partner_shipping_id, self.second_delivery)
        self.assertEqual(self.customer.nodo_primary_contact_id, self.primary)
        self.assertEqual(self.customer.nodo_default_delivery_id, self.first_delivery)
        quote.partner_id = self.homonym
        self.assertEqual(quote.nodo_quote_contact_id, self.foreign_contact)
        self.assertEqual(quote.partner_invoice_id, self.homonym)
        self.assertEqual(quote.partner_shipping_id, self.foreign_delivery)

    def test_ambiguous_defaults_and_unrelated_records(self):
        self.customer.write({'nodo_primary_contact_id': False, 'nodo_default_delivery_id': False})
        quote = self._quote()
        self.assertFalse(quote.nodo_quote_contact_id)
        self.assertEqual(quote.partner_shipping_id, self.customer)
        self.assertIn('报价联系人、送货地址', quote.nodo_quote_customer_prompt)
        for values in ({'nodo_quote_contact_id': self.foreign_contact.id}, {'partner_shipping_id': self.foreign_delivery.id}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                quote.write(values)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.customer.nodo_default_delivery_id = self.foreign_delivery
        quote.write({'nodo_quote_contact_id': self.secondary.id, 'partner_shipping_id': self.second_delivery.id})
        self.assertFalse(quote.nodo_quote_customer_prompt)

    def test_customer_search_and_same_name(self):
        customers = self.partners.with_user(self.seller).with_context(nodo_customer_search=True)

        def choices(term):
            return customers.web_name_search(term, {'display_name': {}}, domain=list(CUSTOMER_SUBJECT))

        rows = {row['id']: row['__formatted_display_name'] for row in choices(self.customer.name)}
        self.assertEqual(set(rows), {self.customer.id, self.homonym.id})
        self.assertIn('CY-0212 · 砚湾', rows[self.customer.id])
        self.assertIn('CY-0213 · 杉汀', rows[self.homonym.id])
        for term in ('CY-0212', '澄屿机柜', '沈遥'):
            self.assertEqual([row['id'] for row in choices(term)], self.customer.ids)
        self.assertEqual(self.customer.nodo_same_customer_id, self.homonym)

    def test_customer_action_and_company_access(self):
        self.assertFalse(self.env.ref('crm.res_partner_menu_customer').active)
        menu = self.env.ref('nodo_contract.menu_nodo_customer_management')
        self.assertEqual(menu.parent_id, self.env.ref('crm.crm_menu_root'))
        self.assertEqual(menu.action, self.env.ref('nodo_contract.action_nodo_customer_management'))
        self.assertEqual(menu.with_context(lang='zh_CN').name, '客户管理')
        self.assertIn(menu.id, menu.with_user(self.seller)._visible_menu_ids())
        archive = self.customer.with_user(self.seller).action_nodo_open_customer_archive()
        self.assertEqual((archive['id'], archive['res_id']), (menu.action.id, self.customer.id))
        self.assertEqual(archive['views'], [(self.env.ref('nodo_contract.nodo_customer_form').id, 'form')])
        action = self.customer.with_user(self.seller).action_nodo_new_customer_quote()
        self.assertEqual(action['context']['default_partner_id'], self.customer.id)
        defaults = self.orders.with_context(**action['context']).default_get(['partner_id', 'nodo_contract', 'user_id'])
        self.assertTrue(defaults['nodo_contract'])
        self.assertEqual(defaults['partner_id'], self.customer.id)
        self.assertEqual(defaults['user_id'], self.seller.id)
        with self.assertRaises(AccessError):
            self.customer.with_user(self.technician).action_nodo_new_customer_quote()
        with self.assertRaises(UserError):
            self.env.company.partner_id.with_user(self.seller).action_nodo_new_customer_quote()
        company = self.env['res.company'].create({'name': '杉汀分公司'})
        private_customer = self.partners.create({'name': '杉汀成套设备', 'is_company': True, 'company_id': company.id})
        self.assertNotIn(private_customer, self.partners.with_user(self.seller).search([('id', '=', private_customer.id)]))
        with self.assertRaises(AccessError):
            private_customer.with_user(self.seller).action_nodo_new_customer_quote()
        with self.assertRaises(AccessError):
            private_customer.with_user(self.seller).action_nodo_open_customer_archive()
        self.homonym.active = False
        with self.assertRaises(UserError):
            self.homonym.with_user(self.seller).action_nodo_new_customer_quote()

    def test_customer_documents_remain_frozen_and_followup_is_reused(self):
        quote = self._quote()
        snapshot = quote._nodo_document(1)
        version = self.env['nodo.contract.quote.version'].create({
            'order_id': quote.id, 'number': 1, 'name': 'V1', 'fingerprint': 'customer-audit-fixture',
            'calculated_by': self.env.uid, 'customer_document': snapshot, 'pricing_data': {'lines': []},
            'sent_at': fields.Datetime.now(),
        })
        with workflow_change():
            quote.sudo().write({'nodo_quote_stage': 'sent', 'nodo_active_version_id': version.id})
        when = fields.Datetime.add(fields.Datetime.now(), days=2)
        feedback = quote._nodo_log_quote_event('drawing_change', version, note='确认送货点。', followup_at=when)
        inaccessible = self.orders.with_user(self.colleague).create({'partner_id': self.customer.id})
        customer = self.customer.with_user(self.seller)
        self.assertEqual(customer.nodo_customer_recent_id, quote)
        self.assertEqual(customer.nodo_customer_next_order_id, quote)
        self.assertEqual(customer.nodo_customer_next_at, when)
        self.assertEqual(customer.nodo_customer_feedback_ids.ids, feedback.ids)
        self.assertEqual(customer.nodo_customer_order_ids, quote)
        self.assertNotIn(inaccessible, customer.nodo_customer_order_ids)
        self.assertEqual(self.partners.with_user(self.seller).search([
            ('id', 'in', (self.customer | self.homonym).ids), ('nodo_customer_pending', '=', True),
        ]), customer)
        self.primary.write({'name': '顾航（已变更）', 'phone': '0571-00000099'})
        self.first_delivery.street = '杉汀路 99 号'
        self.assertIn('顾航 · 0571-00000021', quote.nodo_quote_frozen_customer)
        self.assertIn('砚湾路 12 号', quote.nodo_quote_frozen_customer)
        self.assertNotIn('杉汀路 99 号', quote.nodo_quote_frozen_customer)
        with self.assertRaises(UserError):
            quote.write({'nodo_quote_contact_id': self.secondary.id})
