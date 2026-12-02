"""Customer history and management summary of the existing sales reports."""

from collections import defaultdict
from datetime import date
from statistics import median

from dateutil.relativedelta import relativedelta

from .crm_reports import SalesReports, in_period, month_key


PENDING_CONTRACTS = {'checking': '待校对', 'review': '待评审', 'to_sign': '待签订'}
FOLLOWUP_HINTS = {
    '待回复': '核对客户需求和报价有效期后跟进。',
    '跟进中': '查看最后一次反馈，确认下一步。',
    '客户要求改图': '核对客户图版和修改范围。',
    '客户要求改价': '核对规格、数量和上一版价格。',
}


def _reports(data, today):
    return {mode: SalesReports(data, 'all', today, today, mode) for mode in ('quote', 'sign', 'order')}


def _metrics(reports, start, end):
    return {mode: report._metrics('all', end, start) for mode, report in reports.items()}


def _opportunities(data, quote_report, start, end, today):
    current = {ag['doc']['id']: ag for ag in data['agreements'] if ag['current']}
    records = []
    for oid, versions in data['quotes'].items():
        doc = data['docs'][oid]
        if doc['state'] in ('sale', 'cancel') or oid in quote_report.signed or oid in data['unknown_contracts']:
            continue
        version = next((v for v in reversed(versions) if v['day'] <= str(today)), None)
        if not version:
            continue
        agreement = current.get(oid)
        pending = PENDING_CONTRACTS.get(agreement['state']) if agreement else None
        stages = [day for day, _stage in agreement['steps'] if day <= str(today)] if pending else []
        feedback = data['feedback'].get((oid, version['label']), ())
        feedback_day = next((day for day, _kind in reversed(feedback) if day <= str(today)), '')
        if not any(in_period(v['day'], 'all', end, start) for v in versions) and not any(
            in_period(day, 'all', end, start) for day in [*stages, feedback_day]
        ):
            continue
        status = pending or quote_report._feedback(oid, version, today)
        if not pending and status not in FOLLOWUP_HINTS:
            continue
        since = stages[-1] if stages else feedback_day or version['day']
        records.append({
            'doc': doc, 'status': status, 'version': agreement['version'] if pending else version['label'],
            'since': since, 'days': (today - date.fromisoformat(since)).days,
            'next': doc['next_followup'], 'pending_contract': bool(pending),
            'hint': '核对合同当前环节和对应报价版本。' if pending else FOLLOWUP_HINTS[status],
        })
    return sorted(records, key=lambda row: (
        not (row['next'] and row['next'] <= str(today)), not row['pending_contract'], -row['days'], row['doc']['id'],
    ))


def _products(data, deals):
    products = defaultdict(list)
    for deal in sorted(deals, key=lambda row: (row['day'], row['doc']['id']), reverse=True):
        for line in data['lines'].get(deal['doc']['id'], ()):
            products[line['product']].append((deal, line))
    rows = []
    for pid, items in products.items():
        deal, line = items[0]
        rows.append({
            'id': pid, 'name': line['name'], 'spec': line['spec'], 'orders': len({d['doc']['id'] for d, _line in items}),
            'last_date': deal['day'], 'doc': deal['doc'], 'version': deal['version'],
        })
    return sorted(rows, key=lambda row: (-row['orders'], row['name'], row['id']))[:8]


def _point(metrics):
    quote, sign, order = (metrics[name] for name in ('quote', 'sign', 'order'))
    return {
        'quote': quote[0]['value'], 'revision': quote[1]['value'], 'sign': sign[1]['value'],
        'order': order[0]['value'], 'order_count': order[1]['value'],
    }


def customer_insights(data, start, end, today, through_month, compact=False):
    reports = _reports(data, today)
    deals = [d for d in data['orders'] if d['active'] and in_period(d['day'], 'all', end, start)]
    opportunities = _opportunities(data, reports['quote'], start, end, today)
    signatures = [ag for ag in reports['sign'].signed.values() if in_period(ag['signed'], 'all', end, start)]
    result = {
        'products': _products(data, deals),
        'opportunity': opportunities[0] if opportunities else None,
        'latest_signature': max(signatures, key=lambda ag: (ag['signed'], ag['id']), default=None),
    }
    if compact:
        return result
    metrics = _metrics(reports, start, end)
    prior = _metrics(reports, start - relativedelta(years=1), end - relativedelta(years=1))
    months = []
    cursor = start.replace(day=1)
    while cursor <= through_month:
        if cursor > today:
            months.append({'month': month_key(cursor), 'future': True})
        else:
            limit = min(cursor + relativedelta(months=1, days=-1), end)
            actual = _metrics(reports, cursor, limit)
            old = _metrics(reports, cursor - relativedelta(years=1), limit - relativedelta(years=1))
            months.append({
                'month': month_key(cursor), 'current': _point(actual), 'previous': _point(old),
                'facts': {mode: actual[mode][0]['facts'] for mode in reports},
                'partial': limit < cursor + relativedelta(months=1, days=-1),
            })
        cursor += relativedelta(months=1)

    first, _active, _revised = reports['quote']._quote_groups('all', end, start)
    signed = reports['sign'].signed
    signing_days = [
        (date.fromisoformat(signed[oid]['signed']) - date.fromisoformat(data['quotes'][oid][0]['day'])).days
        for oid in first if oid in signed and signed[oid]['signed'] >= data['quotes'][oid][0]['day']
    ]
    dates = sorted(date.fromisoformat(d['day']) for d in deals)
    gaps = [(after - before).days for before, after in zip(dates, dates[1:])]
    return {**result,
        'metrics': [metrics['quote'][0], metrics['sign'][2], metrics['order'][0]],
        'totals': _point(metrics), 'previous_totals': _point(prior),
        'months': months,
        'signed_days': median(signing_days) if signing_days else None, 'signed_samples': len(signing_days),
        'latest_order': str(dates[-1]) if dates else '',
        'repeat_gap': median(gaps) if gaps else None,
        'drawing_changes': sum(
            kind == 'drawing_change' and in_period(day, 'all', end, start)
            for items in data['feedback'].values() for day, kind in items
        ),
    }


def management_summary(data, start, end, today, owner_id):
    choices = {doc['owner_id']: doc['owner'] for doc in data['docs'].values() if doc['owner_id']}
    ids = {oid for oid, doc in data['docs'].items() if not owner_id
           or doc['owner_id'] == (0 if owner_id == -1 else owner_id)}
    scoped = {
        'docs': {oid: data['docs'][oid] for oid in ids},
        'quotes': {oid: rows for oid, rows in data['quotes'].items() if oid in ids},
        'agreements': [row for row in data['agreements'] if row['doc']['id'] in ids],
        'orders': [row for row in data['orders'] if row['doc']['id'] in ids],
        'feedback': {key: rows for key, rows in data['feedback'].items() if key[0] in ids},
        'unknown_contracts': data['unknown_contracts'] & ids,
    }
    reports = _reports(scoped, today)
    metrics = _metrics(reports, start, end)
    opportunities = _opportunities(scoped, reports['quote'], start, end, today)
    return {
        'metrics': [metrics['order'][0], metrics['sign'][2]],
        'activity': [metrics['quote'][0], metrics['quote'][1], metrics['sign'][1], metrics['order'][1]],
        'previous': _point(_metrics(reports, start - relativedelta(years=1), end - relativedelta(years=1))) if start else None,
        'opportunities': opportunities[:12], 'opportunity_count': len(opportunities),
        'owners': [{'id': uid, 'name': name} for uid, name in sorted(choices.items(), key=lambda pair: (pair[1], pair[0]))],
        'has_unassigned': any(not doc['owner_id'] for doc in data['docs'].values()),
        'pending_amounts': sum(row['amount'] is None and row['active'] and in_period(row['day'], 'all', end, start)
                               for row in scoped['orders']),
    }
