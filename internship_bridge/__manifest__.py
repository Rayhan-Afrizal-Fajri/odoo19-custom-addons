{
    'name': 'Internship Bridge (Integrasi API)',
    'version': '1.0',
    'category': 'General',
    'depends': ['internship_core'],
    'description': """
Jembatan integrasi Internship dengan sistem luar
================================================

Modul latihan yang menunjukkan dua arah komunikasi:

- INBOUND: Project A (Spring Boot) mengirim data peserta ke Odoo lewat REST
  controller. Lihat ``controllers/api.py``.
- OUTBOUND: Odoo mengirim data peserta ke Project C (Spring Boot) lewat
  ``requests`` dan Scheduled Action. Lihat ``models/internship_participant.py``.
""",
    'data': [
        'data/ir_cron.xml',
        'views/participant_views.xml',
    ],
    'installable': True,
    'author': 'Rayhan Afrizal Fajri',
    'license': 'LGPL-3',
}
