{
    'name': 'Qing SEPA Credit Transfer',
    'summary': 'Export SEPA credit transfer files from recorded EUR payments',
    'version': '20.0.1.0.2',
    'category': 'Accounting/Accounting',
    'author': 'Qingdao Ohm Network Technology Co., Ltd.',
    'website': 'https://www.qingsolution.com/',
    'support': 'kevin@odoomommy.com',
    'license': 'LGPL-3',
    'depends': ['qing_account'],
    'data': [
        'security/ir.access.csv',
        'views/view_qing_sepa_batch.xml',
    ],
    'application': False,
    'installable': True,
}
