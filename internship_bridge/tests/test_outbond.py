from unittest.mock import patch
import requests
from odoo.tests import TransactionCase

class TestOutbond(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env['ir.config_parameter'].sudo().set_param(
            'internship_bridge.project_c_url', 'https://fake-c:8001')
        self.p = self.env['internship.participant'].create({
            'name': 'Budi', 'institution_name': 'PNC', 'external_ref': 'R-1'})

    def test_failure_is_recorded_not_raised(self):
        with patch.object(requests.Session, 'post',
                          side_effect=requests.ConnectionError('unreachable')):
            self.p._push_to_project_c()
        self.assertEqual(self.p.sync_state, 'failed')
        self.assertIn('unreachable', self.p.sync_error)

    def test_edit_marks_pending_again(self):
        self.p.sync_state = 'done'
        self.p.write({'external_ref': 'R-1-REVISI'})  # bukan field tersinkron
        self.assertEqual(self.p.sync_state, 'done')
        self.p.write({'name': 'Budi Santoso'}) #field tersinkron
        self.assertEqual(self.p.sync_state, 'pending')

    def test_payload_is_json_serializable(self):
        import json
        json.dumps(self.p._to_external_payload()) #gagal kalau date lolos mentah