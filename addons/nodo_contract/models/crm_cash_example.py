"""A fixed, explicitly opened illustration. No customer, order or receipt records are read or written."""

from datetime import date

from dateutil.relativedelta import relativedelta

from .crm_reports import evidence, metric, money, month_key, record, reference, table


EXAMPLE_MONTH = '2026-11'
NODES = {
    'A1': ('甲合同 · 预付款', 300, '2026-11-20'),
    'A2': ('甲合同 · 验收尾款', 700, ''),
    'B1': ('乙合同 · 首期款', 2700, '2026-11-15'),
    'B2': ('乙合同 · 尾款', 2700, '2026-12-20'),
    'C1': ('丙合同 · 合同款', 3200, '2026-10-31'),
}
# Allocations carry their own signed amount; a customer receipt may cover multiple nodes.
FLOWS = [
    ('演算-1022', '2026-10-22', 3200, [('C1', 3200)], ''),
    ('演算-1112', '2026-11-12', 1700, [('B1', 1500)], ''),
    ('演算-1120', '2026-11-20', 300, [('A1', 300)], ''),
    ('演算-1126', '2026-11-26', -100, [], '演算-1112'),
    ('演算-1128', '2026-11-28', 500, [], ''),
]


def cash_report(demo, period):
    # Sample references and amounts stay in their own fixed period even if a real customer is selected.
    end = date(2026, 11, 30)
    receipts, nodes, overdue = [], [], []
    for key, day, amount, allocations, original in FLOWS if demo else ():
        if month_key(day) != EXAMPLE_MONTH:
            continue
        used = sum(n for _, n in allocations)
        status = '退款' if amount < 0 else '已分配' if amount == used else '部分分配' if used else '待分配'
        rows = [(NODES[k][0], money(n)) for k, n in allocations]
        if original:
            rows.append(('原到账流水', original))
        refs = [
            reference(
                '分配依据',
                ('实际收付', money(amount)),
                ('分配至合同', money(used)),
                status,
                key,
                '先核实客户和分配节点，再核对月末余额。',
            ),
            reference(
                '到账日期',
                ('实际收付日', day),
                ('待分配款变动', money(amount - used)),
                status,
                original or key,
                '退款按实际退款日归期，并反查原到账流水。',
            ),
        ]
        receipts.append(record(key, key, day, [day, status, money(amount)], status, [amount], refs, history=rows))
    for key, (name, amount, due) in NODES.items() if demo else ():
        rows = [(flow[0], n) for flow in FLOWS for k, n in flow[3] if k == key]
        paid = sum(n for _, n in rows)
        left = amount - paid
        late = max((end - date.fromisoformat(due)).days, 0) if due and left > 0 else 0
        status = '已逾期' if late else '已收齐' if left == 0 else '到期日待确认' if not due else '待收'
        refs = [
            reference(
                '到期约定',
                ('核实到期日', due or '待确认'),
                ('尚余', money(left)),
                f'逾期 {late} 天' if late else status,
                name,
                '先核对该客户有无尚待分配的到账，再确认余款。'
                if late
                else '核对验收日期及约定期限，再判断到期日。'
                if not due
                else '按实际付款节点核对余额。',
            ),
            reference(
                '到账分配',
                ('节点应收', money(amount)),
                ('已分配', money(paid)),
                status,
                name,
                '逐笔核实分配到本节点的流水。',
            ),
        ]
        history = [(flow, money(n)) for flow, n in rows] + [('节点尚余', money(left))]
        nodes.append(
            record(
                key,
                name,
                status,
                [money(amount), money(paid), money(left)],
                status,
                [amount, paid],
                refs,
                history=history,
            )
        )
        if late:
            overdue.append(
                record(
                    key,
                    name,
                    '部分已收' if paid else '待收',
                    [due, f'{late} 天', money(left)],
                    status,
                    [left],
                    refs,
                    history=history,
                )
            )
    tables = [
        table(
            'receipts',
            '到账流水',
            '笔',
            ['流水', '实际日期', '分配状态', '收付金额'],
            ['实际收付'],
            '元',
            '退款以负数列示',
            receipts,
        ),
        table(
            'schedule',
            '合同收款进度',
            '期',
            ['合同 / 节点', '节点应收', '已分配', '尚余'],
            ['应收', '已分配'],
            '元',
            '按合同分期逐行核对',
            nodes,
        ),
        table(
            'overdue',
            '逾期清单',
            '期',
            ['合同 / 节点', '到期日', '逾期天数', '逾期余额'],
            ['逾期余额'],
            '元',
            '仅含已核实到期日及未回余额',
            overdue,
        ),
    ]
    names = ['本期净回款', '期末逾期未回', '期末待分配款']
    metrics = [metric(name, None, '元', '到账数据待接入') for name in names]
    monthly, comparators = [], {}
    if demo:
        unallocated = [(k, n - sum(x for _, x in al)) for k, _, n, al, _ in FLOWS if n != sum(x for _, x in al)]
        metrics = [
            metric(
                names[0],
                sum(r['values'][0] for r in receipts),
                '元',
                '实际到账扣除当期退款',
                [evidence(r['title'], r['cells'][-1]) for r in receipts],
            ),
            metric(
                names[1],
                sum(r['values'][0] for r in overdue),
                '元',
                '以演算期末为准',
                [evidence(r['title'], r['cells'][-1]) for r in overdue],
            ),
            metric(
                names[2],
                sum(n for _, n in unallocated),
                '元',
                '含未分配退款冲减',
                [evidence(k, money(n)) for k, n in unallocated],
            ),
        ]
        for offset in (1, 0):
            m = month_key(end - relativedelta(months=offset))
            flows = [f for f in FLOWS if month_key(f[1]) == m]
            net = sum(f[2] for f in flows)
            facts = [(f[0], money(f[2])) for f in flows]
            refs = [
                reference(
                    '净回款',
                    ('到账', money(sum(f[2] for f in flows if f[2] > 0))),
                    ('退款', money(-sum(f[2] for f in flows if f[2] < 0))),
                    money(net),
                    m + ' · 演算流水',
                    '按实际发生月核对每笔到账和退款。',
                )
            ]
            monthly.append(record(m, m, '演算', [], '', [net], refs, history=facts))
        comparators['previous'] = {'period': monthly[0]['key'], 'value': monthly[0]['values'][0], 'has_records': True}
    return dict(
        mode='cash',
        period=EXAMPLE_MONTH if demo else period,
        metrics=metrics,
        tables=tables,
        trend=table('trend', '月度趋势', '月', [], ['净回款'], '元', '按实际收付月归集', monthly),
        comparators=comparators,
        demo=demo,
        unavailable=not demo,
    )
