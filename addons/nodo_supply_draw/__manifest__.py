{
    'name': 'NODO 工程采购交接',
    'summary': '订单工程放行、长周期物料跟进和采购来源追溯',
    'version': '20.0.1.0.0',
    'author': 'NODO',
    'license': 'Other proprietary',
    'category': 'Inventory/Purchase',
    'depends': ['nodo_contract_draw', 'nodo_supply'],
    'data': ['security/ir.access.csv', 'views/engineering.xml', 'views/integration.xml'],
    'installable': True,
}
