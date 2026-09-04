from odoo import http
from odoo.http import request
from werkzeug.exceptions import BadRequest

class InternshipApiController(http.Controller):

    @http.route(
        '/api/internship/participants',
        type='json2',
        auth='bearer',
        methods=['POST']
    )
    def upsert_participant(self, **payload):

        # 1. Tangkap dan validasi external_ref
        external_ref = (payload.get('external_ref') or '').strip()
        if not external_ref:
            raise BadRequest("Field 'external_ref' wajib diisi dari sistem HRIS!")

        # 2. Siapkan data yang boleh masuk (Whitelist sederhana)

        values = {
            'name': payload.get('name'),
            'institution_name': payload.get('institution_name'),
            'external_ref': external_ref,
        }

        # 3. Akses lemari arsip odoo (Model internship.participant)
        Participant = request.env['internship.participant']
        existing = Participant.search([('external_ref', '=', external_ref)], limit=1)

        if existing:
            #update data lama jika sudah ada
            existing.write(values)
            participant = existing
            created = False
        else:
            #buat record baru jika tidaka da
            participant = Participant.create(values)
            created = True

        return {
            'status': 'success',
            'created': created,
            'odoo_id': participant.id,
            'external_ref': participant.external_ref,
            'message': 'Data peserta berhasil disinkronkan ke Odoo'
        }