from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.fields import Domain

from .customer import CUSTOMER_SUBJECT


class ResPartner(models.Model):
    _inherit = 'res.partner'

    nodo_customer_followup_period = fields.Selection([
        ('overdue', '已逾期'), ('today', '今天到期'), ('next_week', '未来 7 天'),
        ('later', '七天以后'), ('unscheduled', '未安排'),
    ], string='下次跟进时段', compute='_compute_nodo_customer_followup_period', search='_search_nodo_customer_followup_period')
    nodo_customer_sales_filters = fields.Json(
        string='报价与成交条件', compute='_compute_nodo_customer_sales_filters', search='_search_nodo_customer_sales_filters',
    )

    @api.model
    def _nodo_customer_followup_bounds(self):
        now = fields.Datetime.now()
        zone = ZoneInfo(self.env.company.tz or 'UTC')
        today = now.replace(tzinfo=timezone.utc).astimezone(zone).date()
        ends = [datetime.combine(today + timedelta(days=days), time.min, zone)
                .astimezone(timezone.utc).replace(tzinfo=None) for days in (1, 8)]
        return now, *ends

    @staticmethod
    def _nodo_customer_followup_period(next_at, bounds):
        now, tomorrow, end_of_week = bounds
        if not next_at:
            return 'unscheduled'
        if next_at < now:
            return 'overdue'
        if next_at < tomorrow:
            return 'today'
        return 'next_week' if next_at < end_of_week else 'later'

    @api.depends('nodo_customer_next_at')
    @api.depends_context('uid', 'company')
    def _compute_nodo_customer_followup_period(self):
        bounds = self._nodo_customer_followup_bounds()
        for customer in self:
            customer.nodo_customer_followup_period = self._nodo_customer_followup_period(customer.nodo_customer_next_at, bounds)

    @api.model
    def _search_nodo_customer_followup_period(self, operator, values):
        if operator not in ('in', 'not in'):
            return NotImplemented
        orders = self.env['sale.order']
        earliest = {}
        if orders.has_access('read'):
            scheduled = orders.search_fetch(
                self._nodo_customer_orders_domain() & Domain('nodo_next_followup_at', '!=', False),
                ['partner_id', 'nodo_next_followup_at'], order='nodo_next_followup_at, id',
            )
            for order in scheduled:
                earliest.setdefault(order.partner_id.commercial_partner_id.id, order.nodo_next_followup_at)
        bounds = self._nodo_customer_followup_bounds()
        matches = [customer_id for customer_id, next_at in earliest.items()
                   if self._nodo_customer_followup_period(next_at, bounds) in values]
        domain = Domain('id', 'in', matches)
        if 'unscheduled' in values:
            domain |= Domain('id', 'not in', list(earliest))
        return domain if operator == 'in' else ~domain

    @staticmethod
    def _nodo_customer_sales_filter_values(rows, today):
        dates = [fields.Date.to_date(row['date']) for row in rows if row['date']]
        flags = ['issued' if any(row['version'] for row in rows) else 'unissued']
        if any(row['pending_signing'] for row in rows):
            flags.append('pending_agreement')
        if any(row['signed'] for row in rows):
            flags.append('signed_agreement')
        if any(day.year == today.year and day <= today for day in dates):
            flags.append('deal_this_year')
        if any(today - timedelta(days=89) <= day <= today for day in dates):
            flags.append('deal_recent')
        return flags

    @api.depends_context('uid', 'company')
    def _compute_nodo_customer_sales_filters(self):
        for customer_id, filters in self._nodo_customer_sales_filter_map().items():
            self.browse(customer_id).nodo_customer_sales_filters = filters

    def _nodo_customer_sales_filter_map(self):
        today = fields.Date.context_today(self.with_context(tz=self.env.company.tz or 'UTC'))
        rows = self._nodo_customer_sales_rows(include_amount=False)
        return {customer.id: self._nodo_customer_sales_filter_values(rows[customer.id], today) for customer in self}

    @api.model
    def _search_nodo_customer_sales_filters(self, operator, values):
        if operator not in ('in', 'not in'):
            return NotImplemented
        customers = self.with_context(active_test=False).search(CUSTOMER_SUBJECT)
        choices = set(values)
        targets = [customer_id for customer_id, filters in customers._nodo_customer_sales_filter_map().items()
                   if choices.intersection(filters)]
        return Domain('id', operator, targets)

    def _nodo_customer_filter_counts(self, scope):
        directory = self.env['res.partner']
        status_customers = (directory.search(CUSTOMER_SUBJECT & Domain(scope['without_status']))
                            if scope.get('without_status') is not None else self)
        statuses = status_customers.mapped('nodo_customer_status')
        return {
            'all': len(status_customers),
            'cooperating': statuses.count('cooperating'),
            'following': statuses.count('following'),
            'key_customers': len(self.filtered('nodo_key_customer')),
            'my_customers': len(self.filtered(lambda customer: customer.user_id.id == self.env.uid)),
            'pending_followup': len(self.filtered('nodo_customer_pending')),
            'matched': len(self),
            'total': directory.search_count(CUSTOMER_SUBJECT & Domain(scope['base'])) if scope.get('filtered') else len(self),
            'filtered': bool(scope.get('filtered')),
        }

    @api.model
    @api.readonly
    def get_nodo_customer_filter_options(self, domain):
        groups = self._read_group(CUSTOMER_SUBJECT & Domain(domain), ['user_id', 'state_id', 'city'], ['__count'])
        owners = {owner.id: owner.name for owner, _state, _city, _count in groups if owner}
        states = {state.id: state.name for _owner, state, _city, _count in groups if state}
        cities = {city for _owner, _state, city, _count in groups if city}
        return {
            'owners': sorted(owners.items(), key=lambda item: item[1]),
            'states': sorted(states.items(), key=lambda item: item[1]),
            'cities': sorted(cities),
        }
