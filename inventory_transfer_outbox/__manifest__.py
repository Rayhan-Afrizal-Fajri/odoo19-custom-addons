{
    'name': 'Inventory Transfer Outbox',
    'version': '19.0.1.0.0',
    'category': 'Inventory/Inventory',
    'summary': 'Kirim Internal Transfer yang selesai ke sistem luar (transactional outbox)',
    'depends': ['stock'],
    'description': """
Inventory Transfer Outbox
=========================

Setiap Internal Transfer (stock.picking) yang menjadi ``done`` dicatat sebagai
satu record outbox di transaksi database yang SAMA dengan validasinya. Cron
kemudian mengirim payload JSON ke endpoint luar dengan retry + backoff.

* Hook: ``stock.picking._action_done()``.
* Pengiriman: ir.cron + ``SELECT ... FOR UPDATE SKIP LOCKED``.
* Konfigurasi: Inventory > Configuration > Settings > Transfer Outbox.
* Default NONAKTIF, dan dimatikan otomatis saat database di-neutralize.
""",
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron.xml',
        'views/outbox_views.xml',
        'views/stock_picking_views.xml',
        'views/res_config_settings_views.xml',
    ],
    'installable': True,
    'application': False,
    'author': 'Rayhan Afrizal Fajri',
    'license': 'LGPL-3',
}
