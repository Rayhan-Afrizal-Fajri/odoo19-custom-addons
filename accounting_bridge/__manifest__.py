{
    'name': 'Accounting Bridge (Integrasi API)',
    'version': '1.0',
    'category': 'General',
    'depends': ['account'],
    'summary': 'Integrasi dua arah account.move & account.payment dengan sistem luar',
    'description': """
        Accounting Bridge
        =================
        Modul jembatan integrasi API untuk dokumen akuntansi.

        Inbound  : menerima invoice/payment dari sistem luar (Project A).
        Outbound : mengirim event akuntansi ke sistem tujuan (Project C).

        Idempotensi dijamin oleh pasangan (external_system, external_ref)
        dengan unique index parsial di level PostgreSQL.
        """,
    'data': [],
    'installable': True,
    'author': 'Rayhan Afrizal Fajri',
    'license': 'LGPL-3',
}
