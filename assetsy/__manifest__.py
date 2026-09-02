{
    'name' : 'Assetsy',
    'version': '1.0',
    'category': 'General',
    'depends' : ['base'],
    'description': """
        Module for asset management.
    """,
    'data': [
        'security/ir.model.access.csv',
        'views/menu.xml',
        'views/asset_views.xml',
    ],
    'installable': True,
    'author': 'Rayhan Afrizal Fajri',
    'license': 'LGPL-3',
}
