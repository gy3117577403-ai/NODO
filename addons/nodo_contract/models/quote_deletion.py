import json
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256

from psycopg2.errors import ForeignKeyViolation

from odoo import api, models
from odoo.exceptions import AccessError, UserError

from .workflow import ADMIN, require_role, workflow_change


_deleting_quote = ContextVar('nodo_deleting_quote', default=False)


def deleting_quote():
    return _deleting_quote.get()


@contextmanager
def quote_deletion():
    marker = _deleting_quote.set(True)
    try:
        yield
    finally:
        _deleting_quote.reset(marker)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_is_deletable_quote(self):
        self.ensure_one()
        return (self.state in ('draft', 'sent') or self.nodo_contract and self.state == 'cancel') and (
            not self.nodo_contract or self.nodo_quote_stage != 'sale'
        )

    @api.ondelete(at_uninstall=False)
    def _unlink_using_quote_management(self):
        if not deleting_quote() and self.filtered(lambda order: order._nodo_is_deletable_quote()):
            require_role(self.env, ADMIN)
            raise UserError('请在报价管理中确认永久删除。')

    def _nodo_quote_to_delete(self):
        require_role(self.env, ADMIN)
        self.ensure_one()
        order = self.exists()
        if not order:
            raise UserError('此报价已删除，请刷新报价列表。')
        order.check_access('read')
        if order.company_id != self.env.company:
            raise AccessError('请切换到报价所属公司后操作。')
        return order.sudo().with_context(active_test=False)

    def _nodo_quote_delete_blocker(self):
        if not self._nodo_is_deletable_quote():
            return '此单已是销售订单，请从订单流程处理。'
        if self.env['nodo.contract.agreement'].search_count([('order_id', '=', self.id)], limit=1):
            return '此报价已关联合同，请先核对合同。'
        if self.transaction_ids or self.invoice_ids or ('picking_ids' in self._fields and self.picking_ids):
            return '此报价已有支付、发票或出入库单，请先核对关联单据。'
        return ''

    def _nodo_quote_delete_records(self):
        return [
            ('流转记录', self.nodo_quote_event_ids),
            ('反馈草稿', self.env['nodo.contract.quote.followup'].search([('order_id', '=', self.id)])),
            ('选型图纸', self.nodo_quote_drawing_ids),
            ('历史图纸', self.env['nodo.contract.drawing.technical.archive'].search([('order_id', '=', self.id)])),
            ('报价版本', self.nodo_quote_versions),
            ('报价明细', self.order_line),
            ('报价单', self),
        ]

    def _nodo_quote_delete_impact(self, records, blocker):
        entries = [(label, group) for label, group in records if group and group._name != self._name]
        evidence = [self.id, self.company_id.id, self.name, self.state, self.nodo_quote_stage, str(self.write_date),
                    [(group._name, sorted(group.ids)) for _label, group in entries]]
        return dict(number=self.name, customer=self.partner_id.commercial_partner_id.name or '', blocker=blocker,
                    items=[dict(label=label, count=len(group)) for label, group in entries],
                    token=sha256(json.dumps(evidence, ensure_ascii=False).encode()).hexdigest())

    @api.readonly
    def get_nodo_quote_delete_impact(self):
        order = self._nodo_quote_to_delete()
        blocker = order._nodo_quote_delete_blocker()
        return order._nodo_quote_delete_impact(order._nodo_quote_delete_records() if not blocker else [], blocker)

    def _nodo_lock_quote_delete_resources(self):
        return ()

    def action_nodo_permanently_delete_quote(self, token):
        order = self._nodo_quote_to_delete()
        order._nodo_lock()
        if not order.exists():
            raise UserError('此报价已删除，请刷新报价列表。')
        if blocker := order._nodo_quote_delete_blocker():
            raise UserError(blocker)
        cleanups = order._nodo_lock_quote_delete_resources()
        if blocker := order._nodo_quote_delete_blocker():
            raise UserError(blocker)
        records = order._nodo_quote_delete_records()
        if token != order._nodo_quote_delete_impact(records, '')['token']:
            raise UserError('报价或关联资料已变化，请重新核对删除范围。')
        try:
            with self.env.cr.savepoint(), quote_deletion(), workflow_change():
                # The native sale deletion hook accepts draft and cancelled documents.
                if order.state == 'sent':
                    order.with_context(tracking_disable=True).write({'state': 'cancel'})
                for _label, group in records:
                    group.unlink()
        except ForeignKeyViolation:
            raise UserError('此报价的资料正在被其他单据引用，请先核对关联。') from None
        for cleanup in cleanups:
            self.env.cr.postcommit.add(cleanup)
        return True
