"""Read-only presentation of authorized sales records. All comparable amounts are gross CNY."""

from collections import defaultdict
from datetime import date
from functools import lru_cache

from dateutil.relativedelta import relativedelta


def month_key(day):
    return str(day)[:7]


def in_period(day, period, end, start=None):
    return bool(day and day <= str(end) and (not start or day >= str(start))
                and (period == 'all' or month_key(day) == period))


def total(values):
    values = list(values)
    return None if None in values else round(sum(values), 2)


def money(value):
    return '待核对' if value is None else f'¥{value:,.2f}'


def percent(num, den):
    return f'{100 * num / den:.1f}%' if num is not None and den else '—'


def evidence(label, value, doc=None):
    return {'label': label, 'value': str(value), 'doc': doc}


def metric(label, value, unit, caption, facts=()):
    return dict(label=label, value=value, unit=unit, caption=caption, facts=list(facts))


def reference(name, left, right, finding, basis, advice):
    return dict(name=name, left=left, right=right, finding=finding, basis=basis, advice=advice)


def record(key, title, sub, cells, status, values, refs, docs=(), **links):
    return dict(
        key=str(key),
        title=title,
        sub=sub,
        cells=cells,
        status=status,
        values=values,
        refs=refs,
        docs=list(docs),
        **links,
    )


def table(key, label, unit, heads, series, value_unit, hint, rows):
    return dict(
        key=key, label=label, unit=unit, heads=heads, series=series, value_unit=value_unit, hint=hint, rows=rows
    )


def identity(doc):
    return ' · '.join(filter(None, [doc['customer'], doc['ref']]))


def group_by(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    return groups


class SalesReports:
    def __init__(self, data, period, end, today, mode):
        self.data, self.period, self.end, self.today, self.mode = data, period, end, today, mode
        self.quotes = data['quotes']
        self.agreements = data['agreements']
        self.signed = {a['doc']['id']: a for a in self.agreements if a['effective']}

    def _quote_groups(self, period, end, start=None):
        first, active, revised = [], [], []
        for oid, versions in self.quotes.items():
            sent = [i for i, v in enumerate(versions) if in_period(v['day'], period, end, start)]
            if not sent:
                continue
            if sent[0] == 0:
                first.append(oid)
            active.append((oid, sent[-1]))
            revised.extend((oid, i) for i in sent if i)
        return first, active, revised

    def _feedback(self, oid, version, end):
        if version['accepted'] and version['accepted'] <= str(end):
            return '客户已确认'
        changes = self.data['feedback'].get((oid, version['label']), ())
        labels = {
            'contact': '跟进中',
            'drawing_change': '客户要求改图',
            'price_change': '客户要求改价',
            'lost': '失标',
            'accepted': '客户已确认',
        }
        last = next((kind for day, kind in reversed(changes) if day <= str(end)), None)
        return labels.get(last, '待回复')

    def _metrics(self, period, end, start=None):
        docs = self.data['docs']
        if self.mode == 'order':
            valid = [o for o in self.data['orders'] if o['active'] and in_period(o['day'], period, end, start)]
            customers = {o['doc']['customer_id']: o['doc'] for o in valid}
            facts = [evidence(o['doc']['number'], money(o['amount']), o['doc']) for o in valid]
            return [
                metric('确认订单含税额', total(o['amount'] for o in valid), '元', '按确认日 · 当前有效订单', facts),
                metric('有效订单', len(valid), '单', '撤销订单移出成交合计', facts),
                metric(
                    '成交客户',
                    len(customers),
                    '家',
                    '按客户主体编号归集',
                    [evidence(identity(d), d['number'], d) for d in customers.values()],
                ),
            ]
        first, active, revised = self._quote_groups(period, end, start)
        if self.mode == 'sign':
            signed = [a for a in self.signed.values() if in_period(a['signed'], period, end, start)]
            facts = [dict(evidence(a['number'], money(a['amount']), a['doc']), agreement_id=a['id']) for a in signed]
            wins = sum(oid in self.signed for oid in first)
            unknown = bool(set(first) & self.data['unknown_contracts'])
            rate = 100 * wins / len(first) if first and not unknown else None
            caption = '合同状态待核对' if unknown else f'{wins} 份已签 / {len(first)} 份已发 · 截至 {self.today}'
            return [
                metric('新签合同含税额', total(a['amount'] for a in signed), '元', '按签订日 · 有效签订件', facts),
                metric('已签合同', len(signed), '份', '已签订及已转单', facts),
                metric(
                    '首发报价签约率',
                    rate,
                    '%',
                    caption,
                    [evidence(docs[i]['number'], self._sign_result(i), docs[i]) for i in first],
                ),
            ]
        pending = [oid for oid, i in active if self._feedback(oid, self.quotes[oid][i], end) == '待回复']
        return [
            metric(
                '首发原报价',
                len(first),
                '份',
                '每笔原报价按首次发出日统计',
                [evidence(docs[i]['number'], self.quotes[i][0]['day'], docs[i]) for i in first],
            ),
            metric(
                '发出修订版',
                len(revised),
                '版',
                '含跨期改版',
                [evidence(docs[oid]['number'], self.quotes[oid][i]['label'], docs[oid]) for oid, i in revised],
            ),
            metric(
                '已发出 · 待回复',
                len(pending),
                '份',
                '按期末最后已发版的反馈状态',
                [evidence(docs[i]['number'], identity(docs[i]), docs[i]) for i in pending],
            ),
        ]

    def _sign_result(self, oid):
        if oid in self.data['unknown_contracts']:
            return '待核对'
        return '已签订' if oid in self.signed else '未签订'

    def _version_refs(self, oid, i):
        current = self.quotes[oid][i]
        prev = self.quotes[oid][i - 1] if i else None
        basis = self.data['docs'][oid]['number'] + ' · 已发报价快照'
        finding, delta = '首次发出', None
        if prev:
            if None in (current['amount'], prev['amount']):
                finding = '含税口径或汇率待核对'
            else:
                delta = round(current['amount'] - prev['amount'], 2)
                finding = ('上调 ' if delta > 0 else '下调 ') + money(abs(delta)) if delta else '两版含税价一致'
                if delta and prev['amount']:
                    finding += '（' + percent(abs(delta), prev['amount']) + '）'
        label = prev['label'] if prev else '上一版'
        return delta, [
            reference(
                '版本价格',
                (label + ' 含税价', money(prev['amount']) if prev else '—'),
                (current['label'] + ' 含税价', money(current['amount'])),
                finding,
                basis,
                '先核对两版图纸、数量和计价明细，再解释差额。' if prev else '核对首次发出的规格、数量和含税金额。',
            ),
            reference(
                '图纸变更',
                (label, '查看原图' if prev else '—'),
                (current['label'], '查看原图'),
                '按所选版本核对归档图纸',
                basis,
                '查看图号、图版和归档说明，按客户确认的版本交接。',
            ),
        ]

    def _quote_tables(self):
        first, active, revisions = self._quote_groups(self.period, self.end)
        overview, comparisons, groups = [], [], defaultdict(list)
        for oid, i in active:
            d, v = self.data['docs'][oid], self.quotes[oid][i]
            status = self._feedback(oid, v, self.end)
            _, refs = self._version_refs(oid, i)
            ids = [one['id'] for one in self.quotes[oid][max(i - 1, 0) : i + 1]]
            overview.append(
                record(
                    oid,
                    d['number'],
                    identity(d),
                    [v['label'], status, money(v['amount'])],
                    status,
                    [v['amount']],
                    refs,
                    [d],
                    version_ids=ids,
                )
            )
            groups[d['customer_id']].append((d, status))
        for oid, i in revisions:
            d, versions = self.data['docs'][oid], self.quotes[oid]
            old, new = versions[i - 1 : i + 1]
            delta, refs = self._version_refs(oid, i)
            status = '待核对' if delta is None else '价格上调' if delta > 0 else '价格下调' if delta < 0 else '价格持平'
            comparisons.append(
                record(
                    new['id'],
                    d['number'],
                    f'{old["label"]} → {new["label"]} · {identity(d)}',
                    [money(old['amount']), money(new['amount']), ('+' if delta and delta > 0 else '') + money(delta)],
                    status,
                    [old['amount'], new['amount']],
                    refs,
                    [d],
                    version_ids=[old['id'], new['id']],
                )
            )
        customers = []
        first_count = group_by(first, lambda oid: self.data['docs'][oid]['customer_id'])
        revision_count = group_by(revisions, lambda pair: self.data['docs'][pair[0]]['customer_id'])
        for cid, rows in groups.items():
            d = rows[0][0]
            count, changed, pending = (
                len(first_count[cid]),
                len(revision_count[cid]),
                sum(s == '待回复' for _, s in rows),
            )
            refs = [
                reference(
                    '发出与改版',
                    ('首发原报价', f'{count} 份'),
                    ('已发修订', f'{changed} 版'),
                    f'本期有 {len(rows)} 笔原报价发出',
                    identity(d),
                    '从原业务编号查看改图或改价的反馈记录。',
                ),
                reference(
                    '客户反馈',
                    ('本期发出过', f'{len(rows)} 笔'),
                    ('期末待回复', f'{pending} 笔'),
                    '按客户主体归集',
                    identity(d),
                    '先核实客户收到哪一版，再查看该版反馈。',
                ),
            ]
            customers.append(
                record(
                    cid,
                    d['customer'],
                    d['ref'],
                    [count, changed, pending],
                    '',
                    [count, changed],
                    refs,
                    [doc for doc, _ in rows],
                )
            )
        return [
            table(
                'quotes',
                '原报价清单',
                '笔',
                ['原报价 / 客户', '已发版本', '期末反馈', '含税价'],
                ['已发含税价'],
                '元',
                '本期有发出记录的原报价',
                overview,
            ),
            table(
                'versions',
                '版本对照',
                '次',
                ['原报价 / 版本', '上一版含税价', '本版含税价', '差额'],
                ['上一版', '本版'],
                '元',
                '每次已发修订一行',
                comparisons,
            ),
            table(
                'customers',
                '客户汇总',
                '家',
                ['客户 / 编号', '首发份数', '修订版数', '待回复'],
                ['首发份数', '修订版数'],
                '份／版',
                '按客户编号归集',
                customers,
            ),
        ]

    def _sign_tables(self):
        agreements, pending, cohorts = [], [], []
        for a in self.agreements:
            d = a['doc']
            steps = [(day, stage) for day, stage in a['steps'] if day <= str(self.end)]
            if not steps:
                continue
            entered, stage = steps[-1]
            elapsed = (self.end - date.fromisoformat(entered)).days
            open_stage = stage in ('待校对', '待评审', '待签订')
            refs = [
                reference(
                    '流转依据',
                    ('合同节点', stage),
                    ('本节点停留' if open_stage else '签订日期', f'{elapsed} 天' if open_stage else a['signed'] or '—'),
                    f'最后流转于 {entered}',
                    a['number'],
                    {
                        '待校对': '核对客户已确认的版本、金额和交期。',
                        '待评审': '查看最后的评审或退回记录，核实缺少的图纸或条款。',
                        '待签订': '核对双方签章、签订日期和对应版本。',
                    }.get(stage, '按客户确认版核对签订件及转单记录。'),
                ),
                reference(
                    '签约版本',
                    ('签约来源', a['version']),
                    ('合同含税额', money(a['amount'])),
                    a['number'],
                    d['number'],
                    '打开合同和对应的已发报价，核对型号、金额及税运口径。',
                ),
            ]
            common = dict(agreement_id=a['id'], version_ids=[a['version_id']], history=steps)
            if any(in_period(day, self.period, self.end) for day, _ in steps) or in_period(
                a['signed'], self.period, self.end
            ):
                agreements.append(
                    record(
                        a['id'],
                        a['number'],
                        identity(d),
                        [a['version'], stage, money(a['amount'])],
                        stage,
                        [a['amount']],
                        refs,
                        [d],
                        **common,
                    )
                )
            if open_stage:
                pending.append(
                    record(
                        a['id'],
                        a['number'],
                        identity(d),
                        [stage, entered, f'{elapsed} 天'],
                        stage,
                        [elapsed],
                        refs,
                        [d],
                        **common,
                    )
                )
        for oid in self._quote_groups(self.period, self.end)[0]:
            d, versions = self.data['docs'][oid], self.quotes[oid]
            result = self._sign_result(oid)
            signed = self.signed.get(oid)
            refs = [
                reference(
                    '签约依据',
                    ('首次发出', versions[0]['day']),
                    ('签订日期', signed['signed'] if signed else '—'),
                    result,
                    d['number'],
                    '查看对应有效签订件，客户接受报价后还须完成签订。',
                ),
                reference(
                    '报价版本',
                    ('首发版本', versions[0]['label']),
                    ('最近已发', versions[-1]['label']),
                    '同一原报价计一份',
                    d['number'],
                    '从版本记录核对客户接受的那一版。',
                ),
            ]
            cohorts.append(
                record(
                    oid,
                    d['number'],
                    identity(d),
                    [versions[0]['day'], versions[-1]['label'], result],
                    result,
                    [1, None if result == '待核对' else int(bool(signed))],
                    refs,
                    [d],
                    agreement_id=signed['id'] if signed else False,
                )
            )
        return [
            table(
                'agreements',
                '合同明细',
                '份',
                ['合同 / 客户', '报价版本', '期末状态', '合同含税额'],
                ['合同含税额'],
                '元',
                '本期签订或有流转的合同',
                agreements,
            ),
            table(
                'pending',
                '待签阶段',
                '份',
                ['合同 / 客户', '所处阶段', '进入日期', '停留天数'],
                ['阶段停留'],
                '天',
                '截至期末仍待签',
                sorted(pending, key=lambda r: -r['values'][0]),
            ),
            table(
                'cohort',
                '报价转签约',
                '份',
                ['原报价 / 客户', '首次发出', '最近已发', '签约结果'],
                ['首发', '已签'],
                '份',
                f'本期首发报价 · 签订件核至 {self.today}',
                cohorts,
            ),
        ]

    def _order_tables(self):
        deals = [o for o in self.data['orders'] if in_period(o['day'], self.period, self.end)]
        rows, customers, models = [], defaultdict(list), defaultdict(list)
        for o in deals:
            d, amount = o['doc'], o['amount']
            effective = o['active']
            signed = self.signed.get(d['id'])
            stage = '已确认' if effective else '已撤销'
            refs = [
                reference(
                    '合同对照',
                    ('签订合同', money(signed['amount']) if signed else '待核对'),
                    ('订单含税额', money(amount)),
                    stage,
                    d['number'],
                    '沿订单查看签订件和对应报价，核对税运口径及金额。',
                ),
                reference(
                    '成交归属',
                    ('订单确认日', o['day']),
                    ('计入成交', money(amount if effective else 0)),
                    identity(d),
                    d['number'],
                    '检查订单的当前有效状态及客户编号，再核对相应期间。',
                ),
            ]
            rows.append(
                record(
                    d['id'],
                    d['number'],
                    identity(d),
                    [o['day'], stage, money(amount)],
                    stage,
                    [amount if effective else 0],
                    refs,
                    [d],
                    agreement_id=signed['id'] if signed else False,
                )
            )
            if effective:
                customers[d['customer_id']].append((d, amount))
                for name, value, key in o['parts']:
                    models[key, name].append((d, value))
        overall = total(o['amount'] for o in deals if o['active'])

        def grouped(groups, by_customer):
            result = []
            for key, entries in groups.items():
                doc = entries[0][0]
                name, sub = (doc['customer'], doc['ref']) if by_customer else (key[1], '按订单行归集')
                amount = total(v for _, v in entries)
                refs = [
                    reference(
                        '成交占比',
                        ('本组含税额', money(amount)),
                        ('本期有效成交', money(overall)),
                        '占比 ' + percent(amount, overall),
                        name,
                        '展开构成订单，核对金额主要来自哪些项目。',
                    ),
                    reference(
                        '订单构成',
                        ('本组有效订单', f'{len(entries)} 单'),
                        ('本组含税额', money(amount)),
                        '按有效订单确认日统计',
                        name,
                        '逐单核对柜型及数量，同一订单的不同柜型按行分摊。',
                    ),
                ]
                result.append(
                    record(
                        key if by_customer else key[0],
                        name,
                        sub,
                        [len(entries), money(amount), percent(amount, overall)],
                        '',
                        [amount],
                        refs,
                        [d for d, _ in entries],
                    )
                )
            return sorted(result, key=lambda r: (r['values'][0] is None, -(r['values'][0] or 0), r['title']))

        return [
            table(
                'orders',
                '订单明细',
                '单',
                ['订单 / 客户', '确认日期', '当前状态', '含税金额'],
                ['计入成交'],
                '元',
                '有确认依据的订单 · 撤销保留原金额',
                rows,
            ),
            table(
                'clients',
                '客户贡献',
                '家',
                ['客户 / 编号', '有效订单', '含税成交', '本期占比'],
                ['含税成交'],
                '元',
                '按客户编号汇总有效订单',
                grouped(customers, True),
            ),
            table(
                'models',
                '柜型构成',
                '种',
                ['柜型 / 产品', '涉及订单', '含税成交', '本期占比'],
                ['含税成交'],
                '元',
                '按柜体产品归类，其他项目单列',
                grouped(models, False),
            ),
        ]

    def report(self):
        tables = {'quote': self._quote_tables, 'sign': self._sign_tables, 'order': self._order_tables}[self.mode]()
        metrics = self._metrics(self.period, self.end)
        anchor = self.end.replace(day=1)
        if self.period == 'all':
            dates = (
                [v['day'] for versions in self.quotes.values() for v in versions]
                if self.mode == 'quote'
                else [a['signed'] for a in self.signed.values()]
                if self.mode == 'sign'
                else [o['day'] for o in self.data['orders']]
            )
            if dates:
                anchor = date.fromisoformat(max(dates)).replace(day=1)

        @lru_cache(maxsize=None)
        def primary(month):
            return self._metrics(month_key(month), min(self.today, month + relativedelta(months=1, days=-1)))[0]

        trend = []
        for offset in range(5, -1, -1):
            start = anchor - relativedelta(months=offset)
            m = primary(start)
            refs = []
            for title, prev in [
                ('上月实际', start - relativedelta(months=1)),
                ('去年同期', start - relativedelta(years=1)),
            ]:
                prior = primary(prev)
                refs.append(
                    reference(
                        title,
                        (month_key(start), self._value(m) if m['facts'] else '无业务记录'),
                        (month_key(prev), self._value(prior) if prior['facts'] else '无业务记录'),
                        m['label'],
                        m['caption'],
                        '转到当月明细，按同一客户范围核对构成原单。',
                    )
                )
            trend.append(
                record(
                    month_key(start),
                    month_key(start),
                    '',
                    [],
                    '',
                    [m['value']],
                    refs,
                    [f['doc'] for f in m['facts'] if f['doc']],
                    month=month_key(start),
                )
            )
        comparators = {}
        if self.period != 'all':
            for key, last in [
                ('previous', anchor - relativedelta(months=1)),
                ('year', anchor - relativedelta(years=1)),
            ]:
                prior = primary(last)
                comparators[key] = {
                    'period': month_key(last),
                    'value': prior['value'],
                    'has_records': bool(prior['facts']),
                }
        return dict(
            mode=self.mode,
            period=self.period,
            metrics=metrics,
            tables=tables,
            comparators=comparators,
            trend=table(
                'trend', '月度趋势', '月', [], [metrics[0]['label']], metrics[0]['unit'], '按本视图业务日期归月', trend
            ),
            demo=False,
            unavailable=False,
        )

    @staticmethod
    def _value(m):
        return money(m['value']) if m['unit'] == '元' else str(m['value']) + ' ' + m['unit']
