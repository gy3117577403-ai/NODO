from odoo import models
from odoo.exceptions import UserError

from ..services.quote_price import checked_number
from .customer_archive_history import _drawing_comparison


class QuoteVersion(models.Model):
    _inherit = 'nodo.contract.quote.version'

    def _nodo_order_archive_cabinets(self, lines):
        self.ensure_one()
        return [dict(key=f'line-{index}', line_id=line['line_id'], name=line['name'],
                     specification=line['specification'], quantity=line['quantity'], unit=line['unit'])
                for index, line in enumerate(lines)]

    def _nodo_order_archive_costs(self, lines):
        self.ensure_one()
        if not self.has_field_access(self._fields['pricing_data'], 'read'):
            return False
        pricing = self.pricing_data or {}
        result = []
        for line in lines:
            data = pricing.get(str(line['line_id']), {})
            values = data.get('item', {}).get('quote_cost_display', {}).get('values', {})
            entries = [dict(label=key, value=value) for key, value in values.items()
                       if value is None or isinstance(value, str) or checked_number(value)]
            if entries:
                result.append(dict(name=line['name'], entries=entries))
        return result


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def get_nodo_order_quote_version_detail(self, order_id, version_id):
        if type(order_id) is not int or type(version_id) is not int:
            raise UserError('请选择销售订单及其已发报价版本。')
        order = self._nodo_archive_order(order_id)
        version = self._nodo_archive_versions(order, [version_id])
        if order.state != 'sale' or not version:
            raise UserError('此销售订单找不到所选的已发报价版本。')
        previous = self._nodo_archive_versions(order).filtered_domain([('number', '<', version.number)])[:1]
        document = version._nodo_archive_snapshot()
        lines = (document['quote'] or {}).get('lines', [])
        changes = []
        if previous:
            drawings = [drawing for drawing, _file in previous._nodo_archive_drawing_entries()]
            changes = _drawing_comparison(drawings, document['drawings'])
        return dict(
            cabinets=version._nodo_order_archive_cabinets(lines), costs=version._nodo_order_archive_costs(lines),
            previous=previous._nodo_archive_summary() if previous else False, changes=changes,
        )
