{
    'name': 'NODO 成本库',
    'version': '20.0.5.1.0',
    'author': 'NODO',
    'category': 'Manufacturing',
    'summary': '维护板料、辅料、附件和喷涂原料的价格',
    'license': 'Other proprietary',
    'depends': ['nodo_base', 'bus'],
    'data': ['security/ir.access.csv', 'views/sheet_price.xml', 'views/auxiliary_price.xml',
             'views/auxiliary_library.xml', 'views/accessory_price.xml', 'views/coating_price.xml'],
    'application': True,
    'installable': True,
}
