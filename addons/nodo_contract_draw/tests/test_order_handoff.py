from base64 import b64encode
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from reportlab.pdfgen import canvas

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


def pdf_file(label):
    stream = BytesIO()
    drawing = canvas.Canvas(stream, invariant=True)
    drawing.drawString(40, 720, label)
    drawing.save()
    return b64encode(stream.getvalue()).decode()


@tagged('nodo', 'post_install', '-at_install')
class TestOrderHandoff(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.roles = {role: new_test_user(cls.env, login=f'handoff-{role}@nodo.test', groups=f'nodo_base.group_role_{role}')
                     for role in ('sales', 'costing', 'approval', 'engineering')}
        cls.customer = cls.env['res.partner'].create(dict(name='榆衡设备'))
        cls.pricelist = cls.env['product.pricelist'].create(dict(name='人民币', currency_id=cls.env.ref('base.CNY').id))
        cls.product = cls.env['product.product'].create(dict(
            name='AE-202 双门柜', company_id=cls.env.company.id, nodo_cabinet_series='JE', nodo_draw_profile='ae_202',
        ))
        for name, code in (('A3 资料盒', 'JN-ATT-010'), ('A4 资料盒', 'JN-ATT-011')):
            rate = cls.env['nodo.cost.accessory.price'].create(dict(code=code, name=name, specification='碳钢',
                                                                  unit='piece', price_per_unit=10))
            cls.env['product.product'].create(dict(name=name, company_id=cls.env.company.id, nodo_quote_accessory_name=name,
                                                  nodo_draw_accessory_price_id=rate.id))
        cls.env['nodo.draw.design'].handoff_bom(dict(source='AE-202', source_version='1', title='双门基础柜', quantity=1,
                                                   kind='double', width=1000, depth=300, height=700, lines=[]))

    def _order(self):
        order = self.env['sale.order'].with_user(self.roles['sales']).with_context(nodo_quote_entry=True).create(dict(
            partner_id=self.customer.id, pricelist_id=self.pricelist.id,
        ))
        order.save_selection_line(dict(product_id=self.product.id, width_mm=1000, depth_mm=300, height_mm=801, quantity=1,
                                       material='SECC', display_color='RAL7035', accessory_selection_data=dict(
                                           choices={'A3 资料盒': True, 'A4 资料盒': True},
                                           allocations=[dict(name='A3 资料盒', quantity=1), dict(name='A4 资料盒', quantity=2)],
                                       )))
        return order

    def _archive_form(self, order, revision, proof, handoff=None, note=''):
        values = dict(order_id=order.id, line_id=order.order_line.id, drawing_number='AE-202-GA', drawing_revision=revision,
                      filename=f'AE-202-{revision}.pdf', file_data=proof, supplement_note=note)
        if handoff:
            values['handoff_id'] = handoff.id
        return self.env['nodo.contract.handoff.upload'].with_user(self.roles['sales']).create(values)

    def _issue(self, order):
        order.action_nodo_submit_costing()
        stub = {order.order_line.id: dict(price_unit=1000, response={'quote_line_id': 1},
                                         item={'quote_cost_display': {'values': {}}})}
        with patch.object(type(order), '_nodo_calculate', return_value=stub):
            order.with_user(self.roles['costing']).action_nodo_calculate()
        order.action_nodo_submit_approval()
        order.with_user(self.roles['approval']).action_nodo_approve()
        order.action_nodo_mark_sent()
        return order.sudo().nodo_active_version_id

    def _confirm(self, order):
        order.write({'nodo_acceptance_note': '客户确认当前报价及标注版次。'})
        order.action_nodo_accept()
        agreement = order.nodo_agreement_id
        agreement.write({'delivery_method': 'delivery'})
        agreement.action_submit_review()
        agreement.with_user(self.roles['approval']).action_approve_review()
        self.env['nodo.contract.agreement.sign'].with_user(self.roles['sales']).create(dict(
            agreement_id=agreement.id, review_number=agreement.review_number, signing_date=fields.Date.today(),
            filename='签订件.pdf', file=pdf_file('Signed agreement'),
        )).action_sign()
        order.with_user(self.roles['approval']).action_confirm()
        return self.env['nodo.contract.handoff'].search([('order_id', '=', order.id)])

    def test_frozen_v2_handoff_rejects_wrong_drawing_and_recovers(self):
        order = self._order().with_context(tz='Asia/Shanghai')
        commitment = fields.Datetime.now().replace(hour=17, minute=0, second=0) + timedelta(days=4)
        order.commitment_date = commitment
        old, latest = pdf_file('AE-202 A0'), pdf_file('AE-202 B1 nameplate revised')
        self._archive_form(order, 'A0', old).action_submit()
        first = self._issue(order)
        order.with_user(self.roles['approval']).action_nodo_return_selection()
        self._archive_form(order, 'B1', latest).action_submit()
        second = self._issue(order)
        handoff = self._confirm(order)
        self.assertEqual((handoff.state, handoff.version_id, handoff.drawing_revision), ('pending', second, 'B1'))
        workbench = order.env['sale.order']
        waiting = workbench.get_nodo_sales_workbench(group='handoff')
        self.assertEqual(waiting['counts']['handoff'], 1)
        self.assertEqual(waiting['alerts']['supplement'], 0)
        self.assertFalse(waiting['tasks'][0]['needs_supplement'])
        self.assertFalse(waiting['tasks'][0]['show_reason'])
        row_key = str(handoff.line_id.id)
        v1 = first.nodo_handoff_snapshot[row_key]['drawing']
        v2 = second.nodo_handoff_snapshot[row_key]['drawing']
        self.assertNotEqual(v1['digest'], v2['digest'])
        self.assertEqual(handoff.file_id.id, v2['id'])
        self.assertEqual([(row['code'], row['quantity']) for row in handoff.packet['items'][:2]],
                         [('JN-ATT-010', 1), ('JN-ATT-011', 2)])
        self.assertIn('MS821', handoff.items)
        self.assertNotIn('price', handoff.packet)

        engineering = handoff.with_user(self.roles['engineering'])
        with self.assertRaises(AccessError):
            handoff.with_user(self.roles['sales']).action_receive()
        with self.assertRaises(AccessError):
            engineering.write({'state': 'accepted'})
        # Simulate a delivery pointing at the prior archive inside this isolated test.
        handoff.file_id = v1['id']
        with self.assertRaisesRegex(UserError, '与客户确认版本不一致'):
            engineering.action_receive()
        self.env['nodo.contract.handoff.return'].with_user(self.roles['engineering']).create(dict(
            handoff_id=handoff.id, reason='revision', note='原图误挂 A0，请补交 B1。',
        )).action_return()
        ordinary_quote = self._order()
        board = workbench.get_nodo_sales_workbench()
        task_order = [row['id'] for row in board['tasks']]
        self.assertLess(task_order.index(order.id), task_order.index(ordinary_quote.id))
        self.assertEqual(board['alerts'], {'overdue': 0, 'supplement': 1})
        self.assertEqual(board['counts']['all'], len(task_order))
        (task,) = [item for item in board['tasks'] if item['id'] == order.id]
        self.assertEqual((task['status'], task['version'], task['deadline']), ('技术退回补件', 'V2', 'none'))
        self.assertTrue(task['needs_supplement'])
        self.assertEqual((task['status_tone'], task['show_reason']), ('supplement', True))
        self.assertEqual(task['reason'], '原图误挂 A0，请补交 B1。')
        supplements = workbench.get_nodo_sales_workbench(group='handoff', page=9, supplement_only=True)
        self.assertEqual((supplements['page'], supplements['total'], supplements['tasks']), (0, 1, [task]))
        self.assertEqual(workbench.get_nodo_sales_workbench(deadline='overdue', supplement_only=True)['total'], 0)
        promised = (commitment.date() + timedelta(days=1)).isoformat()
        self.assertEqual(task['commitment'], promised)
        self.assertEqual(next(r for r in board['orders'] if r['id'] == order.id)['commitment'], promised)
        self.assertEqual(order.action_nodo_sales_workbench_open('handoff')['res_id'], handoff.id)
        self.assertFalse(handoff.file_id)
        with self.assertRaisesRegex(UserError, '缺少客户确认原图'):
            engineering.action_receive()
        with self.assertRaisesRegex(ValidationError, '文件内容与客户确认版本'):
            self._archive_form(order, 'B1', old, handoff, '误传 A0').action_submit()
        self._archive_form(order, 'B1', latest, handoff, '补交客户确认的同版 B1 原图。').action_submit()
        with patch('odoo.addons.nodo_draw.models.workbench.online', return_value=False):
            engineering.action_receive()
        self.assertEqual(handoff.state, 'accepted')
        self.assertEqual(workbench.get_nodo_sales_workbench(group='handoff')['total'], 0)
        self.assertEqual(workbench.get_nodo_sales_workbench(supplement_only=True)['alerts']['supplement'], 0)
        self.assertEqual(handoff.received_by, self.roles['engineering'])
        self.assertEqual(handoff.file_id.digest, v2['digest'])
        self.assertEqual(handoff.design_id.settings['height'], 801)
        self.assertEqual(handoff.design_id.order_handoff_id, handoff)
        self.assertNotEqual(handoff.design_id, handoff.line_id.nodo_draw_design_id)
        self.assertEqual([entry['action'] for entry in handoff.events], ['销售订单确认', '技术退回', '销售补件重提', '技术接收'])
        self.assertIn(f'design={handoff.design_id.id}', engineering.action_open_design()['url'])
        company = self.env['res.company'].create(dict(name='栎方设备'))
        self.roles['engineering'].company_ids += company
        with self.assertRaisesRegex(UserError, '切换到订单所属公司'):
            engineering.with_company(company).action_open_design()
        with self.assertRaisesRegex(UserError, '正式出图尚未开放'):
            handoff.design_id.with_user(self.roles['engineering']).apply_design(handoff.design_id.edit_number, {}, 'generate')
        order.with_user(self.roles['approval']).action_confirm()
        self.assertEqual(self.env['nodo.contract.handoff'].search_count([('order_id', '=', order.id)]), 1)
        self.assertEqual(self.env['nodo.draw.job'].search_count([('design_id', '=', handoff.design_id.id)]), 1)

    def test_legacy_missing_archive_requires_independent_verification(self):
        order = self._order()
        self._issue(order)
        handoff = self._confirm(order)
        engineering = handoff.with_user(self.roles['engineering'])
        self.assertEqual(handoff.state, 'missing')
        with self.assertRaisesRegex(UserError, '缺少客户确认原图'):
            engineering.action_receive()
        self._archive_form(order, 'B1', pdf_file('AE-202 historical confirmed B1'), handoff, '客户确认邮件归档编号 H-01').action_submit()
        self.assertEqual(handoff.state, 'review')
        with self.assertRaisesRegex(UserError, '待批准人'):
            engineering.action_receive()
        with self.assertRaises(AccessError):
            handoff.with_user(self.roles['sales']).action_verify_supplement()
        handoff.with_user(self.roles['approval']).action_verify_supplement()
        self.assertEqual(handoff.state, 'pending')
        self.assertEqual(handoff.expected_digest, handoff.file_id.digest)
        other = self.env['res.company'].create(dict(name='苍泠设备'))
        other_engineer = new_test_user(self.env, login='foreign-handoff@nodo.test', groups='nodo_base.group_role_engineering',
                                       company_id=other.id, company_ids=[(6, 0, other.ids)])
        with self.assertRaises(AccessError):
            handoff.with_user(other_engineer).read(['drawing_pdf'])

    def test_order_ledger_counts_handoff_blockers_and_keeps_archive_source(self):
        blocked = self._order()
        blocked.commitment_date = fields.Datetime.now() - timedelta(days=3)
        self._archive_form(blocked, 'A0', pdf_file('Old A0')).action_submit()
        first = self._issue(blocked)
        blocked.with_user(self.roles['approval']).action_nodo_return_selection()
        self._archive_form(blocked, 'B1', pdf_file('Confirmed B1')).action_submit()
        second = self._issue(blocked)
        returned = self._confirm(blocked)
        self.env['nodo.contract.handoff.return'].with_user(self.roles['engineering']).create(dict(
            handoff_id=returned.id, reason='revision', note='请补交客户确认 B1 原图。',
        )).action_return()
        pending = self._order()
        self._archive_form(pending, 'B1', pdf_file('Other order B1')).action_submit()
        self._issue(pending)
        self._confirm(pending)

        ledger = blocked.env['sale.order']
        options = {'query': self.customer.name}
        board = ledger.get_nodo_order_ledger(options)
        self.assertEqual({item['key']: item['count'] for item in board['categories']},
                         {'all': 2, 'pending': 1, 'supplement': 1, 'risk': 2, 'invoice': 2})
        self.assertEqual([row['id'] for row in board['rows']], [blocked.id, pending.id])
        fine, waiting = board['rows']
        self.assertEqual((fine['version'], fine['status'], fine['deadline']), ('V2', '技术退回补件', '已过承诺日'))
        self.assertEqual((waiting['status'], waiting['deadline']), ('待技术接收', '待补交期'))
        self.assertEqual(ledger.get_nodo_order_ledger(dict(options, stage='supplement'))['rows'], [fine])
        self.assertEqual(ledger.get_nodo_order_ledger(dict(options, stage='pending'))['rows'], [waiting])

        details = blocked.get_nodo_order_ledger_details()
        self.assertEqual(details['parts'][0]['drawing'], 'AE-202-GA／B1')
        self.assertIn('技术退回', [event['label'] for event in details['activity']])
        data = self.customer.with_user(self.roles['sales']).get_nodo_customer_archive_history(blocked.id, [first.id, second.id])
        self.assertEqual([version['drawings'][0]['revision'] for version in data['versions']], ['A0', 'B1'])
        agreement = self.customer.with_user(self.roles['sales']).get_nodo_customer_archive_document(blocked.id)['agreements'][0]
        self.assertEqual((agreement['reference'], agreement['converted'], agreement['filename']), (second.name, True, '签订件.pdf'))

    def _engineering_draft(self):
        order = self._order()
        self._archive_form(order, 'B1', pdf_file('AE-202 V2 / B1')).action_submit()
        self._issue(order)
        handoff = self._confirm(order).with_user(self.roles['engineering'])
        handoff.action_receive()
        action = handoff.action_open_engineering_release()
        self.assertEqual(action['res_id'], handoff.action_open_engineering_release()['res_id'])
        return handoff.env['nodo.draw.order.release'].browse(action['res_id'])

    def test_engineering_a4_and_ms821_independently_block_submission(self):
        release = self._engineering_draft()
        for check in release.check_ids - release.check_ids.filtered(lambda line: line.code == 'a4'):
            check.write(dict(verdict='passed', evidence='隔离样本校核依据', filename='核对依据.pdf', evidence_pdf=pdf_file(check.code)))
        with self.assertRaisesRegex(UserError, 'A4 资料盒 · 待核对'):
            release.action_submit_release()
        a4 = release.check_ids.filtered(lambda line: line.code == 'a4')
        with self.assertRaisesRegex(ValidationError, '须附对应安装图'):
            a4.write(dict(verdict='passed', evidence='缺安装图'))
        a4.write(dict(verdict='passed', evidence='两件定位已核对', filename='A4.pdf', evidence_pdf=pdf_file('Two A4 positions')))
        release.check_ids.filtered(lambda line: line.code == 'ms821').write(dict(verdict='pending'))
        with self.assertRaisesRegex(UserError, 'MS821 锁具 · 待核对'):
            release.action_submit_release()
        self.assertFalse(release.job_id)
        self.assertEqual(release.state, 'draft')

    def test_engineering_approval_role_and_frozen_checks(self):
        release = self._engineering_draft()
        leader = new_test_user(self.env, login='release-lead@nodo.test',
                               groups='nodo_contract_draw.group_role_drawing_release')
        with self.assertRaises(AccessError):
            release.action_approve_release()
        release._change(state='review', submitted_by=leader.id)
        with self.assertRaisesRegex(AccessError, '另一位'):
            release.with_user(leader).action_approve_release()
        with self.assertRaises(UserError):
            release.check_ids[0].write({'evidence': '尝试修改复核中的记录'})
        with self.assertRaises(AccessError):
            release.write({'state': 'released'})
        with self.assertRaises(AccessError):
            release.with_user(self.roles['sales']).read(['state'])

    def test_engineering_changes_invalidate_prior_checks(self):
        release = self._engineering_draft()
        check = release.check_ids.filtered(lambda line: line.code == 'source')
        check.write(dict(verdict='passed', evidence='结构位置与来源一致。'))
        self.assertNotIn('客户原图与改图', release.blockers)
        design = release.design_id
        settings = {**design.settings, 'holes': [dict(id='H1', type='circle', face='mount', diameter=5, u=80, v=82)]}
        design.sudo().write(dict(settings=settings, edit_number=design.edit_number + 1))
        self.assertIn('客户原图与改图 · 设计已变化，需复核', release.blockers)
