"""REST controller untuk integrasi Internship.

Tiga hal yang perlu dipahami dari dekorator @http.route di bawah:

* type='json2'  -> gaya REST modern (Odoo 19). Body request JSON polos masuk
                   sebagai kwargs, nilai balik dict/list otomatis jadi JSON.
                   Ini yang paling cocok dipanggil dari Spring Boot.
                   Pendahulunya, type='jsonrpc', membungkus request/response
                   dalam amplop JSON-RPC {"jsonrpc":"2.0","params":{...}} yang
                   merepotkan untuk klien non-Odoo.
* type='http'   -> request HTTP biasa. Query string terbaca sebagai kwargs,
                   tapi kita harus menyusun response JSON sendiri.
* auth='bearer' -> autentikasi pakai API key Odoo lewat header
                   "Authorization: Bearer <api_key>". Request dieksekusi
                   sebagai pemilik key itu, jadi hak akses model tetap berlaku.

Catatan json2: body HARUS berupa objek JSON ({...}), bukan array, dan header
Content-Type: application/json wajib dikirim. Query string TIDAK dibaca pada
route json2, jadi filter dikirim lewat body dengan method POST.
"""

import logging

from werkzeug.exceptions import BadRequest

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)

# Field yang boleh diisi Project A. Whitelist seperti ini penting supaya
# pemanggil tidak bisa menulis ke field sembarangan.
ALLOWED_CREATE_FIELDS = {
    'name', 'institution_name', 'major', 'educational_status', 'external_ref',
}

# Field yang dikembalikan saat Project C menarik data.
PARTICIPANT_READ_FIELDS = [
    'id', 'name', 'external_ref', 'institution_name', 'major',
    'educational_status', 'state', 'program_id', 'mentor_id',
    'internship_type_id',
]


class InternshipApiController(http.Controller):
 
    # ==================================================================
    # INBOUND -- Project A (Spring Boot) mengirim data ke Odoo
    # ==================================================================
    @http.route(
        '/api/internship/participants',
        type='json2', auth='bearer', methods=['POST'],
    )
    def upsert_participant(self, **payload):
        """Terima satu peserta dari Project A.

        Body:
            {
              "external_ref": "REKRUT-2026-001",
              "name": "Budi Santoso",
              "institution_name": "Universitas Indonesia",
              "major": "Teknik Informatika",
              "educational_status": "student",
              "program_name": "Batch 1 - 2026",
              "internship_type_name": "Kampus Merdeka"
            }

        Bersifat idempoten: kalau external_ref sudah ada, record lama
        di-update. Ini penting karena Project A bisa saja mengirim ulang
        request yang sebenarnya sudah berhasil (misal karena timeout).
        """
        external_ref = (payload.get('external_ref') or '').strip()
        if not external_ref:
            raise BadRequest("Field 'external_ref' wajib diisi.")
        for required in ('name', 'institution_name'):
            if not (payload.get(required) or '').strip():
                raise BadRequest(f"Field '{required}' wajib diisi.")

        values = {
            key: value for key, value in payload.items()
            if key in ALLOWED_CREATE_FIELDS
        }
        values['external_ref'] = external_ref

        # Project A tidak tahu ID internal Odoo, jadi relasi dicari by name.
        program_name = payload.get('program_name')
        if program_name:
            values['program_id'] = self._resolve_by_name(
                'internship.program', program_name,
            )
        type_name = payload.get('internship_type_name')
        if type_name:
            values['internship_type_id'] = self._resolve_by_name(
                'internship.type', type_name,
            )

        Participant = request.env['internship.participant']
        existing = Participant.search([('external_ref', '=', external_ref)], limit=1)
        if existing:
            existing.write(values)
            participant, created = existing, False
        else:
            participant = Participant.create(values)
            created = True

        _logger.info(
            "Peserta %s dari Project A (ref=%s, odoo_id=%s).",
            "dibuat" if created else "diperbarui", external_ref, participant.id,
        )
        return {
            'id': participant.id,
            'external_ref': participant.external_ref,
            'created': created,
        }

    def _resolve_by_name(self, model_name, value):
        """Cari record berdasarkan nama, error yang jelas kalau tidak ketemu."""
        record = request.env[model_name].search([('name', '=', value)], limit=1)
        if not record:
            raise BadRequest(f"{model_name} dengan nama '{value}' tidak ditemukan.")
        return record.id

    # ==================================================================
    # OUTBOUND (pull) -- Project C menarik data dari Odoo
    # ==================================================================
    @http.route(
        '/api/internship/participants/search',
        type='json2', auth='bearer', methods=['POST'], readonly=True,
    )
    def search_participants(self, state=None, program_name=None, limit=80, offset=0):
        """Ambil daftar peserta dengan filter opsional.

        Memakai POST walaupun sifatnya membaca, karena route json2 hanya
        membaca body dan mengabaikan query string. Kalau lebih suka gaya
        GET + query string, lihat endpoint di bawah yang pakai type='http'.

        Body: {"state": "graduated", "limit": 50, "offset": 0}
        """
        domain = []
        if state:
            domain.append(('state', '=', state))
        if program_name:
            domain.append(('program_id.name', '=', program_name))

        Participant = request.env['internship.participant']
        records = Participant.search_read(
            domain, PARTICIPANT_READ_FIELDS,
            limit=min(int(limit), 500), offset=int(offset),
        )
        return {
            'count': Participant.search_count(domain),
            'results': [self._serialize(record) for record in records],
        }

    @http.route(
        '/api/internship/participants/<int:participant_id>',
        type='json2', auth='bearer', methods=['GET'], readonly=True,
    )
    def get_participant(self, participant_id):
        """Ambil satu peserta. GET tanpa body tetap cocok dengan json2."""
        participant = request.env['internship.participant'].browse(participant_id)
        if not participant.exists():
            raise request.not_found(f"Peserta id={participant_id} tidak ada.")
        record = participant.read(PARTICIPANT_READ_FIELDS)[0]
        return self._serialize(record)

    @http.route(
        '/api/internship/participants',
        type='http', auth='bearer', methods=['GET'], readonly=True,
    )
    def list_participants_http(self, state=None, limit='80', **kwargs):
        """Versi GET + query string, sebagai pembanding cara kerja json2.

        Bedanya dengan route json2 di atas:
        - query string terbaca (?state=graduated&limit=10),
        - nilai yang masuk selalu berupa string, jadi harus dikonversi sendiri,
        - response JSON harus dirakit manual lewat request.make_json_response().
        """
        domain = [('state', '=', state)] if state else []
        try:
            limit = min(int(limit), 500)
        except ValueError:
            raise BadRequest("Parameter 'limit' harus berupa angka.") from None

        records = request.env['internship.participant'].search_read(
            domain, PARTICIPANT_READ_FIELDS, limit=limit,
        )
        return request.make_json_response(
            [self._serialize(record) for record in records]
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _serialize(record):
        """Ratakan hasil read/search_read agar ramah untuk klien lain.

        Odoo mengembalikan Many2one sebagai [id, "nama tampilan"]. Bentuk
        itu merepotkan untuk di-mapping ke POJO Java, jadi dipecah menjadi
        dua key: <field>_id dan <field>_name.
        """
        result = {}
        for key, value in record.items():
            if isinstance(value, tuple) and len(value) == 2:
                result[f'{key}'] = value[0]
                result[f'{key[:-3] if key.endswith("_id") else key}_name'] = value[1]
            elif value is False and key != 'id':
                # Odoo memakai False untuk field kosong; null lebih wajar di JSON.
                result[key] = None
            else:
                result[key] = value
        return result
