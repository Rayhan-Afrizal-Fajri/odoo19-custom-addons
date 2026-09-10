import logging

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Selalu pasang timeout. Tanpa ini, Project C yang menggantung akan
# ikut menahan transaksi database Odoo sampai worker-nya habis.
REQUEST_TIMEOUT = 10


class InternshipParticipant(models.Model):
    _inherit = 'internship.participant'

    # ------------------------------------------------------------------
    # Field tambahan untuk keperluan integrasi
    # ------------------------------------------------------------------
    external_ref = fields.Char(
        string='Referensi Sistem Luar',
        index=True,
        copy=False,
        help="ID peserta di Project A. Dipakai sebagai kunci idempoten: "
             "kalau Project A mengirim ulang data yang sama, Odoo meng-update "
             "record lama alih-alih membuat duplikat.",
    )

    # Satu-satunya jaminan idempotensi yang sesungguhnya.
    #
    # search() lalu create() di controller TIDAK cukup: PostgreSQL berjalan
    # di isolasi READ COMMITTED, jadi dua request bersamaan sama-sama melihat
    # "belum ada" dan sama-sama meng-INSERT. Hanya constraint di level
    # database yang bisa menengahi, karena dia satu-satunya pihak yang
    # melihat kedua transaksi sekaligus.
    #
    # Index parsial: record tanpa external_ref (dibuat manual lewat UI)
    # tidak ikut terkena, dan boleh sebanyak apa pun.
    _unique_external_ref = models.UniqueIndex(
        "(external_ref) WHERE external_ref IS NOT NULL",
        "Peserta dengan referensi sistem luar ini sudah ada.",
    )

    sync_state = fields.Selection(
        [
            ('pending', 'Menunggu Dikirim'),
            ('done', 'Terkirim'),
            ('failed', 'Gagal'),
        ],
        string='Status Kirim ke Project C',
        default='pending',
        index=True,
        copy=False,
    )
    sync_date = fields.Datetime(string='Terakhir Terkirim', readonly=True, copy=False)
    sync_error = fields.Text(string='Pesan Error Terakhir', readonly=True, copy=False)

    # Kalau salah satu field ini berubah, data di Project C jadi basi,
    # jadi peserta ditandai perlu dikirim ulang.
    _SYNCED_FIELDS = {
        'name', 'state', 'institution_name', 'major',
        'educational_status', 'program_id', 'mentor_id', 'internship_type_id',
    }

    def write(self, vals):
        res = super().write(vals)
        # Catatan penting: JANGAN panggil HTTP di dalam write().
        # write() jalan di dalam transaksi database; kalau kita menembak
        # Project C di sini lalu transaksinya rollback, Project C terlanjur
        # menerima data yang batal disimpan di Odoo. Jadi di sini kita cuma
        # menandai, pengiriman sesungguhnya dikerjakan cron.
        if self._SYNCED_FIELDS & vals.keys():
            # super() dipakai supaya tidak memicu ulang write() ini.
            super().write({'sync_state': 'pending'})
        return res

    # ------------------------------------------------------------------
    # Konfigurasi tujuan (Project C)
    # ------------------------------------------------------------------
    @api.model
    def _get_project_c_config(self):
        """Ambil URL & token Project C dari Parameter Sistem.

        Set lewat: Settings > Technical > Parameters > System Parameters
          internship_bridge.project_c_url    -> http://localhost:8081
          internship_bridge.project_c_token  -> token yang diminta Project C
        """
        params = self.env['ir.config_parameter'].sudo()
        base_url = params.get_param('internship_bridge.project_c_url')
        if not base_url:
            raise UserError(_(
                "URL Project C belum diisi. Buat System Parameter "
                "'internship_bridge.project_c_url' terlebih dahulu."
            ))
        return base_url.rstrip('/'), params.get_param('internship_bridge.project_c_token')

    # ------------------------------------------------------------------
    # Payload yang dikirim keluar
    # ------------------------------------------------------------------
    def _to_external_payload(self):
        """Ubah record Odoo jadi dict yang siap di-JSON-kan.

        Dua hal yang sering bikin error di tahap ini:
        1. Field Date/Datetime berisi objek Python, bukan string, sehingga
           json.dumps akan gagal. Makanya dipakai fields.Date.to_string().
        2. Field Many2one berisi recordset. Jangan kirim record mentah,
           ambil .id / .name secukupnya sesuai kebutuhan Project C.
        """
        self.ensure_one()
        return {
            'odooId': self.id,
            'externalRef': self.external_ref or None,
            'name': self.name,
            'institutionName': self.institution_name,
            'major': self.major or None,
            'educationalStatus': self.educational_status,
            'status': self.state,
            'programName': self.program_id.name or None,
            'programStartDate': fields.Date.to_string(self.program_id.start_date) or None,
            'programEndDate': fields.Date.to_string(self.program_id.end_date) or None,
            'mentorName': self.mentor_id.name or None,
            'internshipType': self.internship_type_id.name or None,
        }

    # ------------------------------------------------------------------
    # Pengiriman ke Project C
    # ------------------------------------------------------------------
    def _push_to_project_c(self):
        """Kirim tiap peserta di recordset ini ke Project C.

        Hasil per record disimpan di sync_state supaya kegagalan satu
        peserta tidak menjatuhkan yang lain.
        """
        base_url, token = self._get_project_c_config()
        endpoint = f'{base_url}/api/interns'

        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = f'Bearer {token}'

        with requests.Session() as session:
            for participant in self:
                payload = participant._to_external_payload()
                try:
                    response = session.post(
                        endpoint, json=payload, headers=headers, timeout=REQUEST_TIMEOUT,
                    )
                    response.raise_for_status()
                except requests.RequestException as exc:
                    # Jangan biarkan exception naik ke atas: kalau naik, seluruh
                    # transaksi rollback dan catatan error pun ikut terhapus.
                    participant.write({
                        'sync_state': 'failed',
                        'sync_error': str(exc)[:2000],
                    })
                    _logger.warning(
                        "Gagal mengirim peserta %s (id=%s) ke Project C: %s",
                        participant.name, participant.id, exc,
                    )
                else:
                    participant.write({
                        'sync_state': 'done',
                        'sync_date': fields.Datetime.now(),
                        'sync_error': False,
                    })
                    _logger.info(
                        "Peserta %s (id=%s) terkirim ke Project C.",
                        participant.name, participant.id,
                    )

    def action_push_to_project_c(self):
        """Tombol manual di form view, berguna waktu testing.

        Perhatikan bahwa kegagalan di sini TIDAK dilaporkan dengan
        `raise UserError`. Exception apa pun yang lolos keluar dari method
        button akan me-rollback seluruh transaksi, sehingga sync_state dan
        sync_error yang baru saja dicatat ikut terhapus, dan jejak
        kegagalannya hilang. Jadi hasilnya dikembalikan sebagai notifikasi.
        """
        self._push_to_project_c()
        failed = self.filtered(lambda p: p.sync_state == 'failed')
        if failed:
            message = _(
                "Gagal mengirim %(count)s peserta. Error terakhir: %(error)s",
                count=len(failed),
                error=failed[0].sync_error,
            )
        else:
            message = _(
                "%(count)s peserta berhasil dikirim ke Project C.", count=len(self),
            )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'danger' if failed else 'success',
                'message': message,
                'sticky': bool(failed),
            },
        }

    @api.model
    def _cron_push_pending(self, limit=50):
        """Dipanggil Scheduled Action. Kirim yang belum berhasil terkirim."""
        participants = self.search(
            [('sync_state', 'in', ['pending', 'failed'])], limit=limit,
        )
        if not participants:
            return

        _logger.info("Cron: mengirim %s peserta ke Project C.", len(participants))
        for participant in participants:
            participant._push_to_project_c()
            # Commit per record supaya progres tidak hilang kalau cron
            # dihentikan di tengah jalan. Ini salah satu dari sedikit tempat
            # di mana commit manual dianggap wajar di Odoo.
            self.env.cr.commit()
