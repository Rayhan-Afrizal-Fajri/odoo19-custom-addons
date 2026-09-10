from odoo import _, fields, models

class AccountMove(models.Model):
    _inherit = 'account.move'

    # ---------------------------------------------
    #Field tambahan untuk keperluan integrasi
    # ---------------------------------------------
    external_system = fields.Char(
        string="Nama Sistem Pengirim",
        copy=False,
        readonly=True,
        help="Nama sistem pengirim misal: HRIS, SALES_APP.",
    )

    external_ref = fields.Char(
        string="Ref Sistem Luar",
        copy=False,
        readonly=True,
        help="ID unik dokumen dari sistem luar untuk penanda idempotensi",
    )

    payload_hash = fields.Char(
        string="Payload Hash",
        copy=False,
        readonly=True,
        help="Fingerprint payload JSON yang eerakhir diterima. Dipakai "
             "Untuk membedakan retry (payload lama) dari update "
             "(payload berbeda). Ini arsip dari apa yang dikirim, bukan "
             "cerminan isi record, karena record bisa diubah user."
    )

    _unique_external_document = models.UniqueIndex(
        "(external_ref, external_system)    "
        "WHERE external_ref IS NOT NULL AND external_system IS NOT NULL"
    )   