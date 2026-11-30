from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from .. import auxiliary_rules


@tagged('nodo', 'post_install', '-at_install')
class TestAccessoryQuote(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.designs = cls.env['nodo.draw.design']
        cls.catalog = cls.env['nodo.draw.accessory']
        cls.prices = cls.env['nodo.cost.accessory.price']
        cls.engineer = new_test_user(cls.env, login='accessory.quote.eng@nodo.test', groups='nodo_base.group_role_engineering')
        cls.costing = new_test_user(cls.env, login='accessory.quote.cost@nodo.test', groups='nodo_base.group_role_costing')
        cls.sample = dict(source='AE-202-ATT', title='双开门基础柜', kind='double', width=1000, height=700, depth=300,
                          quantity=2, lines=[])
        cls.a3, cls.a4, cls.wall = cls.catalog.create([
            cls.model_values('A3-BOX', 'A3 资料盒'), cls.model_values('A4-BOX', 'A4 资料盒'), cls.model_values('WALL', '壁挂件'),
        ])
        cls.a3_price, cls.a4_price = cls.prices.create([
            dict(code=cls.a3.code, name=cls.a3.name, specification='A3 · 碳钢', unit='piece', price_per_unit=17.25),
            dict(code=cls.a4.code, name=cls.a4.name, specification='A4 · 碳钢', unit='piece', price_per_unit=11),
        ])
        cls.design = cls.designs.with_user(cls.engineer).browse(cls.designs.handoff_bom(cls.sample)['design_id'])

    @classmethod
    def model_values(cls, code, name, company=None):
        return dict(company_id=(company or cls.env.company).id, code=code, name=name, version=1,
                    category='柜内安装', state='pending', definition={'kind': 'step', 'face': 'door'},
                    preview_key=f'{code.lower()}-v1')

    def pick(self, model, quantity=1, specification='标准规格', source_index=None, unit='piece'):
        return dict(model_id=model.id, code=model.code, specification=specification, unit=unit,
                    quantity=quantity, source_index=source_index)

    def test_exact_cost_missing_price_and_saved_assembly(self):
        draft = [self.pick(self.a3, specification=self.a3_price.specification),
                 self.pick(self.a4, 2, self.a4_price.specification)]
        payload = self.design.accessory_quote(draft)
        self.assertEqual(payload['total'], 39.25)
        self.assertEqual([row['amount'] for row in payload['rows']], [17.25, 22])
        self.assertTrue(payload['reference'])
        self.assertFalse(self.design.workspace()['assembly_lines'])
        draft.append(self.pick(self.wall))
        payload = self.design.accessory_quote(draft)
        self.assertIsNone(payload['total'])
        self.assertEqual((payload['subtotal'], payload['missing']), (39.25, 1))
        self.assertEqual(payload['rows'][-1]['issue'], '待补价')
        self.assertIsNone(payload['rows'][-1]['amount'])
        before = self.design.edit_number
        after = self.design.save_accessory_quote(before, draft)
        self.assertGreater(after, before)
        self.assertEqual(self.design.save_accessory_quote(after, draft), after)
        reread = self.design.accessory_quote()
        self.assertEqual(reread['saved'], draft)
        workspace = self.design.workspace()
        self.assertEqual(workspace['bom']['lines'], [])
        self.assertEqual([(row['code'], row['quantity'], row['model_version'], row['assembly_issue'])
                          for row in workspace['assembly_lines']], [
            (self.a3.code, 1, 1, '待工程核对'), (self.a4.code, 2, 1, '待工程核对'), (self.wall.code, 1, 1, '待工程核对'),
        ])
        with self.assertRaisesRegex(UserError, '待工程核对'):
            self.design.preview_assembly(after, workspace['settings'])
        with self.assertRaisesRegex(UserError, '报价选用'):
            self.a3_price.unlink()
        self.a3_price.price_per_unit = 18.25
        self.assertEqual(self.design.accessory_quote()['subtotal'], 40.25)
        self.assertEqual(self.design.edit_number, after)

    def test_handoff_is_priced_and_assembled_once(self):
        design_id = self.designs.handoff_bom(dict(self.sample, source='AE-202-HANDOFF', lines=[
            dict(code=self.a3.code, quantity=2), dict(code=auxiliary_rules.HINGE, quantity=6),
        ]))['design_id']
        design = self.designs.with_user(self.engineer).browse(design_id)
        self.assertEqual([(row['code'], row['issue']) for row in design.accessory_quote()['rows']], [
            (self.a3.code, '待选采购规格'),
        ])
        with self.assertRaisesRegex(UserError, '对应交接行'):
            design.save_accessory_quote(design.edit_number, [self.pick(self.a3, specification=self.a3_price.specification)])
        draft = [self.pick(self.a3, quantity=2, specification=self.a3_price.specification, source_index=0)]
        design.save_accessory_quote(design.edit_number, draft)
        self.assertEqual(design.accessory_quote()['total'], 34.50)
        self.assertEqual(len(design.workspace()['assembly_lines']), 2)
        self.assertEqual(design.workspace()['assembly_lines'][0]['quote_specification'], self.a3_price.specification)
        self.assertFalse(any(row['code'] == self.a3.code for row in design.preview_auxiliary_costs()['optional']))

    def test_available_model_uses_design_snapshot_and_unit_is_validated(self):
        cover = self.catalog.search([('code', '=', 'EX-COVER'), ('company_id', '=', self.env.company.id)], limit=1)
        draft = [self.pick(cover)]
        self.design.save_accessory_quote(self.design.edit_number, draft)
        data = self.design.workspace()
        self.assertFalse(data['assembly_lines'][0]['assembly_issue'])
        settings = self.design._prepared_assembly(data['settings'])
        self.assertEqual([item['code'] for item in settings['instances']], [cover.code])
        with self.assertRaisesRegex(UserError, '正整数'):
            self.design.save_accessory_quote(self.design.edit_number, [self.pick(cover, 1.5)])
        with self.assertRaisesRegex(UserError, '采购单位|计价单位'):
            self.design.save_accessory_quote(self.design.edit_number, [self.pick(self.a3, unit='set', specification=self.a3_price.specification)])

    def test_company_permissions_and_stale_design_are_checked(self):
        company = self.env['res.company'].create({'name': '附件报价隔离乙'})
        self.engineer.company_ids = [Command.link(company.id)]
        foreign = self.catalog.create(self.model_values('FOREIGN-MODEL', '外部安装件', company))
        design = self.design.with_context(allowed_company_ids=[self.env.company.id, company.id])
        with self.assertRaises(AccessError):
            design.with_company(company).accessory_quote()
        with self.assertRaises(AccessError):
            design.with_user(self.costing).accessory_quote()
        with self.assertRaisesRegex(UserError, '当前公司'):
            design.save_accessory_quote(design.edit_number, [self.pick(foreign)])
        with self.assertRaisesRegex(UserError, '另一窗口'):
            self.design.save_accessory_quote(self.design.edit_number - 1, [self.pick(self.wall)])
