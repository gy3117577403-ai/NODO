from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # Earlier releases saved timestamps on the version. Rebuild only events with a recorded time.
    env = api.Environment(cr, SUPERUSER_ID, {})
    versions = env['nodo.contract.quote.version'].search([('order_id.nodo_contract', '=', True)])
    events = []
    for record in versions:
        for kind, date, actor, note in (
            ('calculate', record.create_date, record.calculated_by, False),
            ('approve', record.approved_at, record.approved_by, False),
            ('send', record.sent_at, record.sent_by, False),
            ('accepted', record.accepted_at, record.accepted_by, record.acceptance_note),
        ):
            if date:
                events.append(dict(order_id=record.order_id.id, version_id=record.id, kind=kind,
                                   occurred_at=date, actor_id=actor.id, note=note))
    if events:
        env['nodo.contract.quote.event'].create(events)
