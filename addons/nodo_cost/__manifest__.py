{
    'name': 'NODO 成本库',
    'version': '20.0.6.0.0',
    'author': 'NODO',
    'category': 'Manufacturing',
    'summary': '维护板料、辅料、附件、喷涂原料和包装的价格',
    'license': 'Other proprietary',
    'depends': ['nodo_base', 'bus'],
    'data': ['security/ir.access.csv', 'views/sheet_price.xml', 'views/auxiliary_price.xml',
             'views/auxiliary_library.xml', 'views/accessory_price.xml', 'views/coating_price.xml',
             'views/packaging_price.xml'],
    'application': True,
    'installable': True,
}
