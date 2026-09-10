from datetime import datetime, timedelta

from odoo.tests import HttpCase, new_test_user, tagged

CT_JSON = {'Content-Type': 'application/json'}


@tagged('post_install', '-at_install')
class TestInboundApi(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # API key TIDAK boleh dibuat untuk uid 1 (__system__): user itu
        # active=False, dan _check_apikey_credentials mensyaratkan u.active,
        # sehingga bearer auth selalu balas 401. Pakai user test sungguhan.
        cls.api_user = new_test_user(cls.env, 'bridge_tester')
        key = cls.api_user.with_user(cls.api_user).env['res.users.apikeys']._generate(
            scope='rpc',
            name='test-bridge',
            expiration_date=datetime.now() + timedelta(days=0.5),
        )
        cls.auth_headers = CT_JSON | {'Authorization': f'Bearer {key}'}

    def setUp(self):
        super().setUp()
        # Test integrasi tidak boleh mengandaikan database kosong: data sisa
        # dari uji coba Postman bisa membuat POST pertama balas created=False.
        self.env['internship.participant'].search(
            [('external_ref', '=like', 'ZZTEST-%')]).unlink()
        self.env['internship.program'].search(
            [('name', '=like', 'ZZTEST %')]).unlink()

    def _post(self, body, path='/api/internship/participants'):
        return self.url_open(path, json=body, headers=self.auth_headers)

    def _participants(self, ref):
        self.env.invalidate_all()   # request HTTP menulis di luar cache env test
        return self.env['internship.participant'].search([('external_ref', '=', ref)])

    def test_unauthenticated_is_rejected(self):
        r = self.url_open('/api/internship/participants',
                          json={'external_ref': 'X'}, headers=CT_JSON)
        self.assertEqual(r.status_code, 401)

    def test_create_then_retry_is_idempotent(self):
        body = {'external_ref': 'ZZTEST-001', 'name': 'Budi',
                'institution_name': 'PNC'}

        r1 = self._post(body)
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertTrue(r1.json()['created'])

        r2 = self._post(body)   # retry dari Project A
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertFalse(r2.json()['created'])
        self.assertEqual(r1.json()['odoo_id'], r2.json()['odoo_id'])

        self.assertEqual(len(self._participants('ZZTEST-001')), 1)

    def test_missing_external_ref_returns_400(self):
        r = self._post({'name': 'Budi', 'institution_name': 'PNC'})
        self.assertEqual(r.status_code, 400, r.text)   # bukan 500

    def test_partial_update_does_not_wipe_name(self):
        self._post({'external_ref': 'ZZTEST-002', 'name': 'Budi',
                    'institution_name': 'PNC'})
        # Payload hanya berisi major. name & institution_name tidak dikirim,
        # jadi keduanya TIDAK boleh berubah.
        r = self._post({'external_ref': 'ZZTEST-002', 'major': 'Informatika'})
        self.assertEqual(r.status_code, 200, r.text)

        p = self._participants('ZZTEST-002')
        self.assertEqual(p.name, 'Budi')
        self.assertEqual(p.institution_name, 'PNC')

    def test_whitelist_covers_documented_fields(self):
        # README menjanjikan field-field ini diterima; pastikan tidak hilang diam-diam.
        self._post({'external_ref': 'ZZTEST-003', 'name': 'Siti',
                    'institution_name': 'PNC', 'major': 'Sistem Informasi',
                    'educational_status': 'fresh_grad'})
        p = self._participants('ZZTEST-003')
        self.assertEqual(p.major, 'Sistem Informasi')
        self.assertEqual(p.educational_status, 'fresh_grad')

    def test_invalid_selection_returns_4xx_not_500(self):
        r = self._post({'external_ref': 'ZZTEST-004', 'name': 'Andi',
                        'institution_name': 'PNC',
                        'educational_status': 'kuliah'})   # bukan nilai yang sah
        self.assertLess(r.status_code, 500, r.text)

    def test_program_resolved_by_name_not_id(self):
        # Project A mengirim NAMA program; ID internal Odoo tidak bocor keluar.
        program = self.env['internship.program'].create({
            'name': 'ZZTEST Batch 1', 'start_date': '2026-01-01',
            'end_date': '2026-06-30', 'quota': 10,
        })
        self._post({'external_ref': 'ZZTEST-005', 'name': 'Dewi',
                    'institution_name': 'PNC', 'program_name': 'ZZTEST Batch 1'})
        self.assertEqual(self._participants('ZZTEST-005').program_id, program)

    def test_unknown_program_name_returns_422(self):
        r = self._post({'external_ref': 'ZZTEST-006', 'name': 'Eko',
                        'institution_name': 'PNC',
                        'program_name': 'Batch Yang Tidak Ada'})
        self.assertEqual(r.status_code, 422, r.text)

    def test_unknown_fields_are_reported_not_silently_dropped(self):
        r = self._post({'external_ref': 'ZZTEST-007', 'name': 'Fajar',
                        'institution_name': 'PNC', 'nammaa': 'salah ketik'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['ignored_fields'], ['nammaa'])

    def test_create_without_required_field_returns_400(self):
        r = self._post({'external_ref': 'ZZTEST-008', 'name': 'Gita'})
        self.assertEqual(r.status_code, 400, r.text)   # institution_name hilang
        self.assertFalse(self._participants('ZZTEST-008'))

    def test_update_does_not_require_create_only_fields(self):
        self._post({'external_ref': 'ZZTEST-009', 'name': 'Hadi',
                    'institution_name': 'PNC'})
        # Update cukup kirim yang berubah saja, tanpa field wajib.
        r = self._post({'external_ref': 'ZZTEST-009', 'state': 'graduated'})
        self.assertEqual(r.status_code, 200, r.text)
        p = self._participants('ZZTEST-009')
        self.assertEqual(p.state, 'graduated')
        self.assertEqual(p.name, 'Hadi')
