import re
from datetime import timedelta
from unittest.mock import MagicMock, patch

import requests
from psycopg2 import IntegrityError

from odoo import Command, fields
from odoo.tools import mute_logger
from odoo.modules import neutralize
from odoo.tests import TransactionCase, tagged

MODEL_PATH = 'odoo.addons.inventory_transfer_outbox.models.inventory_transfer_outbox'
POST = MODEL_PATH + '.requests.post'
P = 'inventory_transfer_outbox.'
TOKEN = 'super-secret-token'
ENDPOINT = 'https://receiver.example.com/hook'


def _response(code, text=''):
    return MagicMock(status_code=code, text=text)


class OutboxCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Outbox = cls.env['inventory.transfer.outbox']
        cls.params = cls.env['ir.config_parameter'].sudo()
        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.env.company.id)], limit=1)
        cls.int_type = cls.warehouse.int_type_id
        # int_type_id diarsipkan kalau Multi-Step Routes mati; aktifkan agar m2m di Settings terbaca
        cls.int_type.active = True
        cls.in_type = cls.warehouse.in_type_id
        cls.out_type = cls.warehouse.out_type_id
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.supplier_loc = cls.env.ref('stock.stock_location_suppliers')
        cls.customer_loc = cls.env.ref('stock.stock_location_customers')
        cls.sub_loc = cls.env['stock.location'].create({
            'name': 'Outbox Shelf', 'location_id': cls.stock_loc.id})
        cls.product = cls.env['product.product'].create({
            'name': 'Outbox Product', 'default_code': 'OB-001',
            'is_storable': True, 'type': 'consu',
        })
        cls.env['stock.quant']._update_available_quantity(cls.product, cls.stock_loc, 100)

    def setUp(self):
        super().setUp()
        # DB test bisa saja sudah punya outbox; mulai bersih (rollback otomatis).
        self.Outbox.search([]).unlink()

    # -- helpers ------------------------------------------------------
    def _make_picking(self, picking_type, src, dest, qty=10.0):
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'location_id': src.id,
            'location_dest_id': dest.id,
            'origin': 'ORIGIN-1',
            'move_ids': [Command.create({
                'product_id': self.product.id,
                'product_uom_qty': qty,
                'product_uom': self.product.uom_id.id,
                'location_id': src.id,
                'location_dest_id': dest.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _validate(self, picking):
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        picking.button_validate()
        return picking

    def _internal_done(self, qty=10.0):
        picking = self._make_picking(self.int_type, self.stock_loc, self.sub_loc, qty)
        return self._validate(picking)

    def _configure(self, **kwargs):
        values = {'active': 'True', 'endpoint_url': ENDPOINT, 'token': TOKEN}
        values.update(kwargs)
        for key, value in values.items():
            self.params.set_param(P + key, value)

    def _outbox(self, picking):
        return self.Outbox.search([('picking_id', '=', picking.id)])


@tagged('post_install', '-at_install')
class TestOutboxCapture(OutboxCommon):

    def test_internal_validate_creates_outbox(self):
        picking = self._internal_done()
        self.assertEqual(picking.state, 'done')
        outbox = self._outbox(picking)
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox.event_type, 'done')
        self.assertEqual(outbox.state, 'pending')
        self.assertEqual(outbox.company_id, picking.company_id)
        self.assertEqual(outbox.attempt_count, 0)
        self.assertTrue(re.fullmatch(
            r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}',
            outbox.event_uid))
        self.assertEqual(picking.outbox_count, 1)
        self.assertEqual(picking.outbox_state, 'pending')

    def test_payload_structure(self):
        picking = self._internal_done(qty=7.0)
        outbox = self._outbox(picking)
        payload = outbox.payload
        self.assertEqual(payload['event_uid'], outbox.event_uid)
        self.assertEqual(payload['event_type'], 'internal_transfer.done')
        self.assertRegex(payload['occurred_at'], r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')
        transfer = payload['transfer']
        self.assertEqual(transfer['id'], picking.id)
        self.assertEqual(transfer['reference'], picking.name)
        self.assertEqual(transfer['origin'], 'ORIGIN-1')
        self.assertEqual(transfer['company'], {
            'id': picking.company_id.id, 'name': picking.company_id.name})
        self.assertEqual(transfer['operation_type']['id'], self.int_type.id)
        self.assertEqual(transfer['operation_type']['warehouse'], self.warehouse.name)
        self.assertEqual(transfer['location_from']['id'], self.stock_loc.id)
        self.assertEqual(transfer['location_to']['id'], self.sub_loc.id)
        self.assertEqual(transfer['location_to']['name'], self.sub_loc.complete_name)
        self.assertRegex(transfer['scheduled_date'], r'Z$')
        self.assertRegex(transfer['date_done'], r'Z$')
        self.assertEqual(len(transfer['lines']), 1)
        line = transfer['lines'][0]
        self.assertEqual(line['move_id'], picking.move_ids.id)
        self.assertEqual(line['product_id'], self.product.id)
        self.assertEqual(line['default_code'], 'OB-001')
        self.assertEqual(line['product_name'], 'Outbox Product')
        self.assertEqual(line['uom'], self.product.uom_id.name)
        self.assertEqual(line['demand_qty'], 7.0)
        self.assertEqual(line['done_qty'], 7.0)
        self.assertEqual(line['location_from'], self.stock_loc.complete_name)
        self.assertEqual(line['location_to'], self.sub_loc.complete_name)
        # harus bisa di-JSON-kan
        import json
        json.dumps(payload)

    def test_no_outbox_for_receipt_and_delivery(self):
        receipt = self._validate(self._make_picking(
            self.in_type, self.supplier_loc, self.stock_loc))
        delivery = self._validate(self._make_picking(
            self.out_type, self.stock_loc, self.customer_loc))
        self.assertEqual(receipt.state, 'done')
        self.assertEqual(delivery.state, 'done')
        self.assertFalse(self.Outbox.search([]))

    def test_no_outbox_before_done(self):
        picking = self._make_picking(self.int_type, self.stock_loc, self.sub_loc)
        self.assertFalse(self._outbox(picking))

    def test_no_duplicate_when_action_done_called_again(self):
        picking = self._internal_done()
        picking._action_done()
        picking._action_done()
        self.assertEqual(len(self._outbox(picking)), 1)

    def test_outbox_rolls_back_with_validation(self):
        picking = self._make_picking(self.int_type, self.stock_loc, self.sub_loc)
        with self.assertRaises(RuntimeError), self.cr.savepoint():
            self._validate(picking)
            self.assertEqual(len(self._outbox(picking)), 1)
            raise RuntimeError('validasi dibatalkan')
        self.assertFalse(self._outbox(picking))

    def test_filter_selected_type_not_included(self):
        other_type = self.int_type.copy({'name': 'Other Internal', 'sequence_code': 'OINT', 'active': True})
        self.params.set_param(P + 'filter_mode', 'selected')
        self.params.set_param(P + 'picking_type_ids', str(other_type.id))
        picking = self._internal_done()
        self.assertFalse(self._outbox(picking))

    def test_filter_selected_type_included(self):
        self.params.set_param(P + 'filter_mode', 'selected')
        self.params.set_param(P + 'picking_type_ids', str(self.int_type.id))
        picking = self._internal_done()
        self.assertEqual(len(self._outbox(picking)), 1)

    def test_filter_selected_with_empty_list_records_nothing(self):
        self.params.set_param(P + 'filter_mode', 'selected')
        picking = self._internal_done()
        self.assertFalse(self._outbox(picking))

    def test_filter_all_mode_includes_every_internal_type(self):
        other_type = self.int_type.copy({'name': 'Other Internal', 'sequence_code': 'OINT', 'active': True})
        self.params.set_param(P + 'filter_mode', 'all')
        picking = self._validate(self._make_picking(other_type, self.stock_loc, self.sub_loc))
        self.assertEqual(len(self._outbox(picking)), 1)

    def test_unique_constraint(self):
        picking = self._internal_done()
        with self.assertRaises(IntegrityError), mute_logger('odoo.sql_db'), self.cr.savepoint():
            self.Outbox.create({
                'picking_id': picking.id, 'company_id': picking.company_id.id,
                'event_type': 'done', 'payload': {}})

    def test_stock_user_sees_status_without_access_error(self):
        picking = self._internal_done()
        user = self.env['res.users'].create({
            'name': 'Stock User', 'login': 'outbox_stock_user',
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('stock.group_stock_user').id])],
        })
        as_user = picking.with_user(user)
        self.assertEqual(as_user.outbox_count, 1)
        self.assertEqual(as_user.outbox_state, 'pending')
        with self.assertRaises(Exception):
            self.env['inventory.transfer.outbox'].with_user(user).search([])


@tagged('post_install', '-at_install')
class TestOutboxSender(OutboxCommon):

    def setUp(self):
        super().setUp()
        self._configure()
        self.picking = self._internal_done()
        self.outbox = self._outbox(self.picking)

    def _run(self, **post_kwargs):
        with patch(POST, **post_kwargs) as mocked:
            self.Outbox._cron_send_outbox()
        self.outbox.invalidate_recordset()
        return mocked

    def test_2xx_marks_sent(self):
        mocked = self._run(return_value=_response(200, 'ok'))
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(self.outbox.state, 'sent')
        self.assertEqual(self.outbox.attempt_count, 1)
        self.assertEqual(self.outbox.last_response_code, 200)
        self.assertTrue(self.outbox.sent_at)
        self.assertFalse(self.outbox.last_error)
        # sudah sent -> tidak dikirim lagi
        mocked = self._run(return_value=_response(200))
        self.assertEqual(mocked.call_count, 0)

    def test_201_and_204_are_sent(self):
        for code in (201, 204):
            self.outbox.write({'state': 'pending', 'attempt_count': 0})
            self._run(return_value=_response(code))
            self.assertEqual(self.outbox.state, 'sent', code)

    def test_request_headers_and_body(self):
        mocked = self._run(return_value=_response(200))
        args, kwargs = mocked.call_args
        self.assertEqual(args[0], ENDPOINT)
        headers = kwargs['headers']
        self.assertEqual(headers['Authorization'], 'Bearer %s' % TOKEN)
        self.assertEqual(headers['Idempotency-Key'], self.outbox.event_uid)
        self.assertEqual(headers['Content-Type'], 'application/json')
        self.assertEqual(kwargs['timeout'], 10)
        self.assertEqual(kwargs['json'], self.outbox.payload)
        self.assertEqual(kwargs['json']['event_uid'], self.outbox.event_uid)

    def test_500_marks_failed_with_backoff_then_dead(self):
        self.params.set_param(P + 'max_attempts', '6')
        expected = [1, 5, 15, 60, 240]
        for attempt, minutes in enumerate(expected, start=1):
            self.outbox.write({'next_attempt_at': fields.Datetime.now() - timedelta(seconds=5)})
            before = fields.Datetime.now()
            self._run(return_value=_response(500, 'boom'))
            after = fields.Datetime.now()
            self.assertEqual(self.outbox.state, 'failed', attempt)
            self.assertEqual(self.outbox.attempt_count, attempt)
            self.assertEqual(self.outbox.last_response_code, 500)
            self.assertIn('HTTP 500', self.outbox.last_error)
            self.assertGreaterEqual(
                self.outbox.next_attempt_at, before + timedelta(minutes=minutes))
            self.assertLessEqual(
                self.outbox.next_attempt_at, after + timedelta(minutes=minutes))
        # percobaan ke-6 = max_attempts -> dead
        self.outbox.write({'next_attempt_at': fields.Datetime.now() - timedelta(seconds=5)})
        self._run(return_value=_response(500))
        self.assertEqual(self.outbox.state, 'dead')
        self.assertEqual(self.outbox.attempt_count, 6)

    def test_failed_not_sent_before_next_attempt(self):
        self._run(return_value=_response(503))
        self.assertEqual(self.outbox.state, 'failed')
        mocked = self._run(return_value=_response(200))
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(self.outbox.state, 'failed')

    def test_400_marks_dead_without_retry(self):
        for code in (400, 401, 404, 422):
            self.outbox.write({'state': 'pending', 'attempt_count': 0,
                               'next_attempt_at': fields.Datetime.now()})
            self._run(return_value=_response(code, 'bad'))
            self.assertEqual(self.outbox.state, 'dead', code)
            self.assertEqual(self.outbox.attempt_count, 1)
            self.assertEqual(self.outbox.last_response_code, code)
        mocked = self._run(return_value=_response(200))
        self.assertEqual(mocked.call_count, 0)

    def test_429_and_408_are_retried(self):
        for code in (429, 408):
            self.outbox.write({'state': 'pending', 'attempt_count': 0,
                               'next_attempt_at': fields.Datetime.now()})
            before = fields.Datetime.now()
            self._run(return_value=_response(code))
            self.assertEqual(self.outbox.state, 'failed', code)
            self.assertGreaterEqual(self.outbox.next_attempt_at, before + timedelta(minutes=1))

    def test_timeout_marks_failed(self):
        before = fields.Datetime.now()
        self._run(side_effect=requests.Timeout('timed out'))
        self.assertEqual(self.outbox.state, 'failed')
        self.assertEqual(self.outbox.attempt_count, 1)
        self.assertEqual(self.outbox.last_response_code, 0)
        self.assertIn('Timeout', self.outbox.last_error)
        self.assertGreaterEqual(self.outbox.next_attempt_at, before + timedelta(minutes=1))

    def test_connection_error_marks_failed(self):
        self._run(side_effect=requests.ConnectionError('refused'))
        self.assertEqual(self.outbox.state, 'failed')

    def test_max_attempts_marks_dead(self):
        self.params.set_param(P + 'max_attempts', '3')
        self.outbox.write({'attempt_count': 2})
        self._run(return_value=_response(500))
        self.assertEqual(self.outbox.state, 'dead')
        self.assertEqual(self.outbox.attempt_count, 3)

    def test_token_never_stored_in_error(self):
        self._run(side_effect=requests.ConnectionError('failed with %s' % TOKEN))
        self.assertNotIn(TOKEN, self.outbox.last_error)
        self.assertIn('***', self.outbox.last_error)
        self.outbox.write({'state': 'pending', 'next_attempt_at': fields.Datetime.now()})
        self._run(return_value=_response(500, 'echo %s' % TOKEN))
        self.assertNotIn(TOKEN, self.outbox.last_error)

    def test_inactive_is_noop(self):
        self.params.set_param(P + 'active', 'False')
        mocked = self._run(return_value=_response(200))
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(self.outbox.state, 'pending')

    def test_empty_endpoint_is_noop(self):
        self.params.set_param(P + 'endpoint_url', '')
        mocked = self._run(return_value=_response(200))
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(self.outbox.state, 'pending')

    def test_batch_size_limits_per_run(self):
        self.params.set_param(P + 'batch_size', '2')
        for _i in range(3):
            self._internal_done()
        self.assertEqual(self.Outbox.search_count([('state', '=', 'pending')]), 4)
        mocked = self._run(return_value=_response(200))
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(self.Outbox.search_count([('state', '=', 'pending')]), 2)

    def test_actions_resend_and_mark_dead(self):
        self._run(return_value=_response(500))
        self.assertEqual(self.outbox.state, 'failed')
        self.outbox.action_mark_dead()
        self.assertEqual(self.outbox.state, 'dead')
        self.outbox.action_resend()
        self.assertEqual(self.outbox.state, 'pending')
        self.assertEqual(self.outbox.attempt_count, 0)
        self.assertLessEqual(self.outbox.next_attempt_at, fields.Datetime.now())
        mocked = self._run(return_value=_response(200))
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(self.outbox.state, 'sent')
        with self.assertRaises(Exception):
            self.outbox.action_resend()  # sent tidak bisa dikirim ulang
        with self.assertRaises(Exception):
            self.outbox.action_mark_dead()


@tagged('post_install', '-at_install')
class TestOutboxSettings(OutboxCommon):

    def test_defaults_are_inactive(self):
        self.params.search([('key', '=like', P + '%')]).unlink()
        config = self.Outbox._get_outbox_config()
        self.assertFalse(config['active'])
        self.assertEqual(config['endpoint'], '')
        self.assertEqual(config['filter_mode'], 'all')
        settings = self.env['res.config.settings'].create({})
        self.assertFalse(settings.outbox_active)

    def test_settings_roundtrip_including_many2many(self):
        other_type = self.int_type.copy({'name': 'Other Internal', 'sequence_code': 'OINT', 'active': True})
        settings = self.env['res.config.settings'].create({
            'outbox_active': True,
            'outbox_endpoint_url': ENDPOINT,
            'outbox_token': TOKEN,
            'outbox_batch_size': 20,
            'outbox_max_attempts': 4,
            'outbox_filter_mode': 'selected',
            'outbox_picking_type_ids': [Command.set([self.int_type.id, other_type.id])],
        })
        settings.execute()
        config = self.Outbox._get_outbox_config()
        self.assertTrue(config['active'])
        self.assertEqual(config['endpoint'], ENDPOINT)
        self.assertEqual(config['token'], TOKEN)
        self.assertEqual(config['batch_size'], 20)
        self.assertEqual(config['max_attempts'], 4)
        self.assertEqual(config['filter_mode'], 'selected')
        self.assertEqual(
            sorted(config['picking_type_ids']), sorted([self.int_type.id, other_type.id]))
        # buka ulang Settings: nilai many2many kembali
        values = self.env['res.config.settings'].default_get(
            ['outbox_picking_type_ids', 'outbox_active', 'outbox_filter_mode'])
        self.assertEqual(values['outbox_filter_mode'], 'selected')
        reopened = self.env['res.config.settings'].create(values)
        self.assertEqual(
            sorted(reopened.outbox_picking_type_ids.ids),
            sorted([self.int_type.id, other_type.id]))
        # kosongkan
        reopened.outbox_picking_type_ids = [Command.clear()]
        reopened.execute()
        self.assertEqual(self.Outbox._get_outbox_config()['picking_type_ids'], [])

    def test_invalid_settings_rejected(self):
        with self.assertRaises(Exception):
            self.env['res.config.settings'].create({'outbox_endpoint_url': 'ftp://x'})
        with self.assertRaises(Exception):
            self.env['res.config.settings'].create({'outbox_batch_size': 0})

    def test_neutralize_disables_and_clears(self):
        self._configure()
        queries = list(neutralize.get_neutralization_queries(['inventory_transfer_outbox']))
        self.assertEqual(len(queries), 1)
        for query in queries:
            self.env.cr.execute(query)
        self.env.invalidate_all()
        config = self.Outbox._get_outbox_config()
        self.assertFalse(config['active'])
        self.assertEqual(config['endpoint'], '')
        self.assertEqual(config['token'], '')
        # cron menjadi no-op setelah neutralize
        picking = self._internal_done()
        with patch(POST) as mocked:
            self.Outbox._cron_send_outbox()
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(self._outbox(picking).state, 'pending')
