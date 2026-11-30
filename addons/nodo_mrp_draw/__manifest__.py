{
    'name': 'NODO 订单生产交接',
    'summary': '订单工程放行、实料齐套和车间工单版次控制',
    'version': '20.0.1.0.0',
    'author': 'NODO',
    'license': 'Other proprietary',
    'category': 'Manufacturing/Manufacturing',
    'depends': ['mrp', 'nodo_supply_draw'],
    'data': ['security/production_roles.xml', 'security/ir.access.csv', 'views/handoff.xml', 'views/integration.xml'],
    'assets': {'web.assets_backend': ['nodo_mrp_draw/static/src/production.scss']},
    'installable': True,
}
