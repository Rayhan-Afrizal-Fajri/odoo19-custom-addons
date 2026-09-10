import logging

import psycopg2
from werkzeug.exceptions import BadRequest, UnprocessableEntity

from odoo import http
from odoo.exceptions import ConcurrencyError
from odoo.http import request
from odoo.tools import mute_logger

_logger = logging.getLogger(__name__)

# Kontrak API -> field Odoo.
#
# Inilah alasan utama menulis controller sendiri alih-alih memakai
# /json/2/<model>/<method>: nama di sebelah KIRI milik Project A dan tidak
# ikut berubah kalau field Odoo di-refactor. Peta ini juga berfungsi sebagai
# whitelist -- field yang tidak terdaftar tidak akan pernah bisa ditulis
# lewat API, sekalipun ada di payload.
FIELD_MAP = {
    'name': 'name',
    'institution_name': 'institution_name',
    'major': 'major',
    'educational_status': 'educational_status',
    'state': 'state',
}

# Field yang wajib ada saat record dibuat pertama kali. Saat update, field
# ini boleh tidak dikirim -- yang lama dipertahankan.
REQUIRED_ON_CREATE = ('name', 'institution_name')


class InternshipApiController(http.Controller):

    # ------------------------------------------------------------------
    # Helper
    # ------------------------------------------------------------------
    def _validate_selection(self, model, odoo_field, value):
        """Tolak nilai Selection yang tidak sah dengan pesan yang menyebut
        pilihan yang benar.

        Tanpa ini ORM tetap menolak, tapi pesannya berbicara dalam istilah
        internal Odoo. Sistem lain yang mengonsumsi API kita butuh tahu
        persis nilai apa yang boleh dikirim.
        """
        valid = [code for code, _label in model._fields[odoo_field].selection]
        if value not in valid:
            raise UnprocessableEntity(
                f"Nilai '{value}' tidak sah untuk '{odoo_field}'. "
                f"Pilihan yang tersedia: {', '.join(valid)}."
            )

    def _build_values(self, model, payload):
        """Susun vals HANYA dari key yang benar-benar dikirim.

        Ini titik paling rawan di seluruh controller. Pola lama:

            values = {'name': payload.get('name'), ...}

        membuat setiap key yang TIDAK dikirim bernilai None, lalu menimpa
        data lama dengan NULL. Pada field required hasilnya NotNullViolation
        (HTTP 422); pada field biasa lebih buruk lagi -- datanya hilang diam
        diam dan Project A tetap menerima 200 OK.
        """
        
        values = {}
        for api_field, odoo_field in FIELD_MAP.items():
            if api_field not in payload:
                continue
            value = payload[api_field]
            if model._fields[odoo_field].type == 'selection' and value is not None:
                self._validate_selection(model, odoo_field, value)
            values[odoo_field] = value

        # Menerima NAMA program, bukan ID. Project A tidak semestinya perlu
        # tahu ID internal Odoo -- itu bocornya struktur database ke luar.
        if 'program_name' in payload:
            program_name = payload['program_name']
            if program_name:
                program = request.env['internship.program'].search(
                    [('name', '=', program_name)], limit=1)
                if not program:
                    raise UnprocessableEntity(
                        f"Program '{program_name}' tidak ditemukan di Odoo.")
                values['program_id'] = program.id
            else:
                values['program_id'] = False

        return values

    # ------------------------------------------------------------------
    # Inbound: Project A -> Odoo
    # ------------------------------------------------------------------
    @http.route(
        '/api/internship/participants',
        type='json2',
        auth='bearer',
        methods=['POST'],
    )
    def upsert_participant(self, **payload):
        # 1. external_ref adalah kunci idempotensi, tanpa itu tidak ada
        #    yang bisa dikerjakan.
        external_ref = (payload.get('external_ref') or '').strip()
        if not external_ref:
            raise BadRequest("Field 'external_ref' wajib diisi dari sistem HRIS!")

        Participant = request.env['internship.participant']

        # 2. Key yang tidak dikenal dilaporkan balik, bukan dibuang diam-diam.
        #    Salah ketik nama field di Project A jadi ketahuan sejak awal.
        known = set(FIELD_MAP) | {'external_ref', 'program_name'}
        ignored = sorted(set(payload) - known)
        if ignored:
            _logger.warning(
                "Payload untuk external_ref=%s memuat field tak dikenal: %s",
                external_ref, ', '.join(ignored),
            )

        values = self._build_values(Participant, payload)

        # 3. Upsert berdasarkan external_ref.
        existing = Participant.search([('external_ref', '=', external_ref)], limit=1)

        if not existing:
            missing = [f for f in REQUIRED_ON_CREATE if f not in payload]
            if missing:
                raise BadRequest(
                    "Peserta baru wajib menyertakan: " + ', '.join(missing) + "."
                )
            try:
                # savepoint() memakai flush=True (default), yang penting di
                # sini: ORM Odoo menunda INSERT sampai flush, jadi tanpa
                # savepoint exception-nya baru meledak jauh setelah blok ini
                # dan tidak bisa ditangkap. Savepoint juga memberi titik
                # rollback lokal -- tanpa itu, IntegrityError membuat cursor
                # PostgreSQL "aborted" dan seluruh request ikut mati.
                with mute_logger('odoo.sql_db'), request.env.cr.savepoint():
                    participant = Participant.create(
                        dict(values, external_ref=external_ref))
                return self._reply(participant, created=True, ignored=ignored)
            except psycopg2.errors.UniqueViolation as exc:
                # Request kembar menang balapan.
                #
                # Naluri pertama adalah "ya sudah, cari saja record milik
                # pemenang lalu pakai itu". Itu TIDAK bisa: Odoo menjalankan
                # transaksi di ISOLATION LEVEL REPEATABLE READ (lihat
                # odoo/sql_db.py, set_isolation_level), sehingga snapshot
                # transaksi ini dibekukan sejak statement pertama. Baris
                # pemenang -- meski sudah commit -- selamanya tak terlihat
                # di sini. search() akan balas kosong dan kita mengembalikan
                # odoo_id: false ke Project A.
                #
                # Jalan yang benar: menyerah, dan minta SELURUH request
                # diulang dalam transaksi baru. ConcurrencyError adalah sinyal
                # resmi Odoo untuk itu; service.model.retrying() akan
                # rollback, menunggu backoff acak, lalu memanggil ulang
                # endpoint ini hingga 5 kali. Pada percobaan berikutnya
                # snapshot-nya baru, record pemenang terlihat, dan Project A
                # menerima satu response 200 created=false -- tanpa pernah
                # tahu ada balapan.
                _logger.info(
                    "Race terdeteksi untuk external_ref=%s, meminta retry.",
                    external_ref,
                )
                raise ConcurrencyError(
                    f"Concurrent upsert on external_ref={external_ref}") from exc

        if values:
            existing.write(values)
        participant = existing
        created = False

        return self._reply(participant, created=created, ignored=ignored)

    def _reply(self, participant, created, ignored):
        return {
            'status': 'success',
            'created': created,
            'odoo_id': participant.id,
            'external_ref': participant.external_ref,
            'ignored_fields': ignored,
            'message': 'Data peserta berhasil disinkronkan ke Odoo',
        }
