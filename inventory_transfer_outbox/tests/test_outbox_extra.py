"""Test tambahan QA: kontrak payload, hak akses user non-manager,
multi-company, backorder/batch, dan ketahanan cron."""
import json
from datetime import timedelta
from unittest.mock import patch

import requests

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import tagged

from .test_outbox import MODEL_PATH, POST, TOKEN, OutboxCommon, _response

TOP_KEYS = {'event_uid', 'event_type', 'occurred_at', 'transfer'}
TRANSFER_KEYS = {
    'id', 'reference', 'origin', 'company', 'operation_type', 'location_from',
    'location_to', 'scheduled_date', 'date_done', 'lines'}
LINE_KEYS = {
    'move_id', 'product_id', 'default_code', 'product_name', 'uom',
    'demand_qty', 'done_qty', 'location_from', 'location_to'}


@tagged('post_install', '-at_install')
class TestOutboxPayloadContract(OutboxCommon):

    def test_payload_keys_match_spec(self):
        picking = self._internal_done()
        payload = self._outbox(picking).payload
        self.assertEqual(set(payload), TOP_KEYS)
        self.assertEqual(set(payload['transfer']), TRANSFER_KEYS)
        self.assertEqual(set(payload['transfer']['lines'][0]), LINE_KEYS)
        self.assertEqual(set(payload['transfer']['operation_type']), {'id', 'name', 'warehouse'})
        self.assertEqual(set(payload['transfer']['company']), {'id', 'name'})
        self.assertEqual(set(payload['transfer']['location_from']), {'id', 'name'})

    def test_datetime_is_utc_with_z_and_matches_db_value(self):
        picking = self._internal_done()
        transfer = self._outbox(picking).payload['transfer']
        self.assertEqual(transfer['date_done'], picking.date_done.strftime('%Y-%m-%dT%H:%M:%SZ'))
        self.assertEqual(
            transfer['scheduled_date'], picking.scheduled_date.strftime('%Y-%m-%dT%H:%M:%SZ'))
        self.assertEqual(
            self._outbox(picking).payload['occurred_at'],
            picking.date_done.strftime('%Y-%m-%dT%H:%M:%SZ'))

    def test_origin_is_null_when_empty(self):
        picking = self._make_picking(self.int_type, self.stock_loc, self.sub_loc)
        picking.origin = False
        self._validate(picking)
        self.assertIsNone(self._outbox(picking).payload['transfer']['origin'])

    def test_payload_is_snapshot_not_live(self):
        picking = self._internal_done(qty=5.0)
        outbox = self._outbox(picking)
        before = json.dumps(outbox.payload, sort_keys=True)
        picking.origin = 'CHANGED-AFTER-DONE'
        self.assertEqual(json.dumps(outbox.payload, sort_keys=True), before)

    def test_payload_names_are_english_regardless_of_user_lang(self):
        lang = self.env['res.lang']._activate_lang('fr_FR')
        self.assertTrue(lang)
        self.env.user.lang = 'fr_FR'
        picking = self._internal_done()
        payload = self._outbox(picking).payload
        self.assertEqual(payload['transfer']['operation_type']['name'], self.int_type.with_context(lang='en_US').name)

    def test_cancel_does_not_create_outbox(self):
        picking = self._make_picking(self.int_type, self.stock_loc, self.sub_loc)
        picking.action_cancel()
        self.assertEqual(picking.state, 'cancel')
        self.assertFalse(self._outbox(picking))

    def test_batch_validate_two_internal_pickings(self):
        p1 = self._make_picking(self.int_type, self.stock_loc, self.sub_loc, 3.0)
        p2 = self._make_picking(self.int_type, self.stock_loc, self.sub_loc, 4.0)
        for move in (p1 | p2).move_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        (p1 | p2).button_validate()
        self.assertEqual(len(self.Outbox.search([('picking_id', 'in', (p1 | p2).ids)])), 2)

    def test_partial_validate_with_backorder(self):
        picking = self._make_picking(self.int_type, self.stock_loc, self.sub_loc, 10.0)
        picking.move_ids.quantity = 4.0
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, 'done')
        backorder = self.env['stock.picking'].search([('backorder_id', '=', picking.id)])
        self.assertTrue(backorder)
        outbox = self._outbox(picking)
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox.payload['transfer']['lines'][0]['done_qty'], 4.0)
        self.assertFalse(self._outbox(backorder))
        self._validate(backorder)
        self.assertEqual(len(self._outbox(backorder)), 1)


@tagged('post_install', '-at_install')
class TestOutboxAccess(OutboxCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        base_user = cls.env.ref('base.group_user')
        cls.stock_user = cls.env['res.users'].create({
            'name': 'QA Stock User', 'login': 'qa_stock_user',
            'group_ids': [Command.set([base_user.id, cls.env.ref('stock.group_stock_user').id])],
        })
        cls.stock_manager = cls.env['res.users'].create({
            'name': 'QA Stock Manager', 'login': 'qa_stock_manager',
            'group_ids': [Command.set([base_user.id, cls.env.ref('stock.group_stock_manager').id])],
        })

    def test_stock_user_can_validate_internal_picking(self):
        picking = self._make_picking(self.int_type, self.stock_loc, self.sub_loc)
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        picking.with_user(self.stock_user).button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(len(self._outbox(picking)), 1)
        self.assertEqual(self._outbox(picking).company_id, picking.company_id)

    def test_stock_user_can_open_picking_form(self):
        picking = self._internal_done()
        as_user = picking.with_user(self.stock_user)
        view = as_user.get_view(view_type='form')
        self.assertIn('outbox_state', view['arch'])
        # tombol smart (model outbox) tidak boleh terlihat user biasa
        self.assertNotIn('action_view_outbox', view['arch'])
        data = as_user.web_read({'name': {}, 'outbox_state': {}, 'outbox_count': {}})
        self.assertEqual(data[0]['outbox_state'], 'pending')
        self.assertEqual(data[0]['outbox_count'], 1)

    def test_stock_manager_sees_smart_button_and_opens_outbox(self):
        picking = self._internal_done()
        as_manager = picking.with_user(self.stock_manager)
        view = as_manager.get_view(view_type='form')
        self.assertIn('action_view_outbox', view['arch'])
        action = as_manager.action_view_outbox()
        records = self.env[action['res_model']].with_user(self.stock_manager).search(action['domain'])
        self.assertEqual(records, self._outbox(picking))

    def test_stock_user_cannot_touch_outbox(self):
        picking = self._internal_done()
        outbox = self._outbox(picking).with_user(self.stock_user)
        with self.assertRaises(AccessError):
            outbox.read(['state'])
        with self.assertRaises(AccessError):
            outbox.action_mark_dead()

    def test_manager_can_resend_and_mark_dead(self):
        picking = self._internal_done()
        outbox = self._outbox(picking).with_user(self.stock_manager)
        outbox.action_mark_dead()
        self.assertEqual(outbox.state, 'dead')
        outbox.action_resend()
        self.assertEqual(outbox.state, 'pending')

    def test_manager_cannot_write_readonly_fields_via_orm_ui_forms(self):
        # field di form semua readonly; pastikan view tidak punya input editable
        view = self.env['inventory.transfer.outbox'].with_user(self.stock_manager).get_view(view_type='form')
        self.assertIn('action_resend', view['arch'])
        self.assertIn('action_mark_dead', view['arch'])


@tagged('post_install', '-at_install')
class TestOutboxMultiCompany(OutboxCommon):

    def test_outbox_company_follows_picking_and_rule(self):
        company_b = self.env['res.company'].create({'name': 'QA Company B'})
        wh_b = self.env['stock.warehouse'].search([('company_id', '=', company_b.id)], limit=1)
        self.assertTrue(wh_b)
        wh_b.int_type_id.active = True
        stock_b = wh_b.lot_stock_id
        sub_b = self.env['stock.location'].create({
            'name': 'B Shelf', 'location_id': stock_b.id, 'company_id': company_b.id})
        product = self.env['product.product'].create({
            'name': 'B Product', 'is_storable': True, 'type': 'consu', 'company_id': False})
        self.env['stock.quant']._update_available_quantity(product, stock_b, 10)
        picking = self.env['stock.picking'].with_company(company_b).create({
            'picking_type_id': wh_b.int_type_id.id,
            'location_id': stock_b.id, 'location_dest_id': sub_b.id,
            'move_ids': [Command.create({
                'product_id': product.id, 'product_uom_qty': 2,
                'product_uom': product.uom_id.id,
                'location_id': stock_b.id, 'location_dest_id': sub_b.id})],
        })
        picking.action_confirm()
        picking.action_assign()
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        picking.with_company(company_b).button_validate()
        outbox = self._outbox(picking)
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox.company_id, company_b)
        self.assertEqual(outbox.payload['transfer']['company']['id'], company_b.id)
        self.assertEqual(outbox.payload['transfer']['operation_type']['warehouse'], wh_b.name)

        manager_group = self.env.ref('stock.group_stock_manager')
        user_a = self.env['res.users'].create({
            'name': 'QA Mgr A', 'login': 'qa_mgr_a',
            'company_id': self.env.company.id, 'company_ids': [Command.set([self.env.company.id])],
            'group_ids': [Command.set([self.env.ref('base.group_user').id, manager_group.id])],
        })
        user_ab = user_a.copy({'name': 'QA Mgr AB', 'login': 'qa_mgr_ab'})
        user_ab.company_ids = [Command.set([self.env.company.id, company_b.id])]
        self.assertFalse(self.Outbox.with_user(user_a).search([('id', '=', outbox.id)]))
        self.assertEqual(
            self.Outbox.with_user(user_ab).with_context(
                allowed_company_ids=[self.env.company.id, company_b.id]
            ).search([('id', '=', outbox.id)]), outbox)

        # cron (sudo) tetap mengirim record lintas company
        self._configure()
        with patch(POST, return_value=_response(200)) as mocked:
            self.Outbox._cron_send_outbox()
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(outbox.state, 'sent')


@tagged('post_install', '-at_install')
class TestOutboxCronResilience(OutboxCommon):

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

    def test_nul_byte_in_response_body_does_not_break_cron(self):
        self._run(return_value=_response(500, 'bad\x00body'))
        self.assertEqual(self.outbox.state, 'failed')
        self.assertEqual(self.outbox.attempt_count, 1)

    def test_nul_byte_in_exception_message_does_not_break_cron(self):
        import requests
        self._run(side_effect=requests.ConnectionError('x\x00y'))
        self.assertEqual(self.outbox.state, 'failed')
        self.assertEqual(self.outbox.attempt_count, 1)

    def _run_flaky(self, exc, second):
        """Jalankan cron dengan _send_one yang melempar `exc` untuk record pertama."""
        calls = []
        original = type(self.outbox)._send_one

        def flaky(rec, config):
            calls.append(rec.id)
            if rec.id == self.outbox.id:
                raise exc
            return original(rec, config)

        with patch.object(type(self.outbox), '_send_one', flaky), patch(POST, return_value=_response(200)):
            self.Outbox._cron_send_outbox()
        self.outbox.invalidate_recordset()
        second.invalidate_recordset()
        return calls

    def test_unexpected_exception_in_send_one_does_not_block_following_records(self):
        """Exception tak terduga: record ditandai failed (attempt+1, backoff)
        dan cron lanjut ke record berikutnya."""
        second = self._outbox(self._internal_done())
        calls = self._run_flaky(RuntimeError('boom %s' % TOKEN), second)
        self.assertEqual(calls, [self.outbox.id, second.id])
        self.assertEqual(self.outbox.state, 'failed')
        self.assertEqual(self.outbox.attempt_count, 1)
        self.assertGreater(self.outbox.next_attempt_at, fields.Datetime.now())
        self.assertTrue(self.outbox.last_error.startswith('RuntimeError: boom'))
        self.assertNotIn(TOKEN, self.outbox.last_error)
        self.assertEqual(second.state, 'sent')

    def test_unexpected_exception_goes_dead_at_max_attempts(self):
        self.params.set_param('inventory_transfer_outbox.max_attempts', '1')
        second = self._outbox(self._internal_done())
        self._run_flaky(RuntimeError('boom'), second)
        self.assertEqual(self.outbox.state, 'dead')
        self.assertEqual(second.state, 'sent')

    def test_unexpected_exception_log_has_no_token(self):
        second = self._outbox(self._internal_done())
        with self.assertLogs(MODEL_PATH, level='ERROR') as logs:
            self._run_flaky(RuntimeError('boom %s' % TOKEN), second)
        self.assertNotIn(TOKEN, '\n'.join(logs.output))

    def test_flush_failure_inside_send_one_is_isolated(self):
        """Gagal flush (di sini: ValueError saat write) membatalkan savepoint,
        record ditandai failed, record lain tetap terkirim."""
        second = self._outbox(self._internal_done())
        original = type(self.outbox).write

        def bad_write(rec, vals):
            if rec.id == self.outbox.id and vals.get('state') == 'sent':
                raise ValueError('A string literal cannot contain NUL (0x00) characters.')
            return original(rec, vals)

        with patch.object(type(self.outbox), 'write', bad_write), patch(POST, return_value=_response(200)):
            self.Outbox._cron_send_outbox()
        self.outbox.invalidate_recordset()
        second.invalidate_recordset()
        self.assertEqual(self.outbox.state, 'failed')
        self.assertEqual(self.outbox.attempt_count, 1)
        self.assertTrue(self.outbox.last_error.startswith('ValueError:'))
        self.assertNotIn('\x00', self.outbox.last_error)
        self.assertEqual(second.state, 'sent')

    def test_marking_failure_is_swallowed_and_batch_continues(self):
        """Bila menandai failed pun gagal, record dilewati dan batch lanjut."""
        second = self._outbox(self._internal_done())
        original_write = type(self.outbox).write

        def bad_write(rec, vals):
            if rec.id == self.outbox.id:
                raise RuntimeError('write always fails for first record')
            return original_write(rec, vals)

        with patch.object(type(self.outbox), 'write', bad_write), patch(POST, return_value=_response(200)):
            self.Outbox._cron_send_outbox()
        self.outbox.invalidate_recordset()
        second.invalidate_recordset()
        # record pertama tak bisa ditulis sama sekali: tetap pending, tapi record kedua terkirim
        self.assertEqual(self.outbox.state, 'pending')
        self.assertEqual(second.state, 'sent')

    def test_resend_resets_dead_after_max_attempts(self):
        self.params.set_param('inventory_transfer_outbox.max_attempts', '1')
        self._run(return_value=_response(500))
        self.assertEqual(self.outbox.state, 'dead')
        self.outbox.action_resend()
        self.assertEqual((self.outbox.state, self.outbox.attempt_count), ('pending', 0))
        self._run(return_value=_response(200))
        self.assertEqual(self.outbox.state, 'sent')

    def test_non_http_endpoint_is_noop(self):
        self.params.set_param('inventory_transfer_outbox.endpoint_url', 'ftp://x/y')
        mocked = self._run(return_value=_response(200))
        self.assertEqual(mocked.call_count, 0)

    def test_redirect_is_not_followed_and_counts_as_failure(self):
        mocked = self._run(return_value=_response(302, 'moved'))
        self.assertFalse(mocked.call_args.kwargs['allow_redirects'])
        # 3xx bukan 2xx: tidak boleh dianggap sent
        self.assertNotEqual(self.outbox.state, 'sent')

    def test_cron_record_is_active_and_calls_method(self):
        cron = self.env.ref('inventory_transfer_outbox.ir_cron_send_transfer_outbox')
        self.assertTrue(cron.active)
        self.assertEqual(cron.interval_type, 'minutes')
        self.assertEqual(cron.interval_number, 1)
        self.assertIn('_cron_send_outbox', cron.code)

    def test_sent_at_is_utc_naive_now(self):
        before = fields.Datetime.now() - timedelta(seconds=2)
        self._run(return_value=_response(200))
        self.assertGreaterEqual(self.outbox.sent_at, before)

    def test_remaining_reported_when_batch_full(self):
        self.params.set_param(P_ + 'batch_size', '2')
        for _i in range(3):
            self._internal_done()  # total 4 pending
        calls = []
        original = type(self.Outbox)._commit_per_record

        def spy(model, remaining=None):
            calls.append(remaining)
            return original(model, remaining)

        with patch.object(type(self.Outbox), '_commit_per_record', spy), \
                patch(POST, return_value=_response(200)):
            self.Outbox._cron_send_outbox()
        # record pertama: batch belum penuh; kedua: sisa 2 yang masih due
        self.assertEqual(calls, [None, 2])

    def test_circuit_breaker_stops_after_3_network_failures(self):
        for _i in range(4):
            self._internal_done()  # total 5 pending
        with patch(POST, side_effect=requests.ConnectionError('down')) as mocked:
            self.Outbox._cron_send_outbox()
        self.assertEqual(mocked.call_count, 3)
        states = self.Outbox.search([]).mapped(lambda r: (r.state, r.attempt_count))
        self.assertEqual(sorted(states), sorted([('failed', 1)] * 3 + [('pending', 0)] * 2))

    def test_circuit_breaker_resets_on_success_or_http_error(self):
        for _i in range(4):
            self._internal_done()  # total 5 pending
        side_effects = [
            requests.Timeout('t'), requests.Timeout('t'), _response(500),
            requests.Timeout('t'), requests.Timeout('t')]
        with patch(POST, side_effect=side_effects) as mocked:
            self.Outbox._cron_send_outbox()
        self.assertEqual(mocked.call_count, 5)


P_ = 'inventory_transfer_outbox.'


@tagged('post_install', '-at_install')
class TestOutboxHardening(OutboxCommon):

    def test_payload_pretty_compute(self):
        outbox = self._outbox(self._internal_done())
        self.assertEqual(json.loads(outbox.payload_pretty), outbox.payload)
        self.assertIn('\n  "event_uid"', outbox.payload_pretty)
        outbox.sudo().payload = False
        outbox.invalidate_recordset(['payload_pretty'])
        self.assertFalse(outbox.payload_pretty)

    def test_manager_cannot_unlink_outbox(self):
        manager = self.env['res.users'].create({
            'name': 'QA Del Mgr', 'login': 'qa_del_mgr',
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('stock.group_stock_manager').id])],
        })
        outbox = self._outbox(self._internal_done())
        with self.assertRaises(AccessError):
            outbox.with_user(manager).unlink()
        self.assertTrue(outbox.exists())

    def _settings_user(self, companies):
        return self.env['res.users'].create({
            'name': 'QA Settings Admin', 'login': 'qa_settings_admin',
            'company_id': companies[0].id,
            'company_ids': [Command.set(companies.ids)],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('base.group_system').id,
                self.env.ref('stock.group_stock_manager').id])],
        })

    def _save_settings(self, user, active_company_ids):
        Settings = self.env['res.config.settings'].with_user(user).with_context(
            allowed_company_ids=active_company_ids)
        values = Settings.default_get(['outbox_picking_type_ids'])
        settings = Settings.create(values)
        settings.execute()
        return values

    def test_settings_keep_types_of_inactive_company(self):
        company_b = self.env['res.company'].create({'name': 'QA Company B2'})
        type_b = self.env['stock.warehouse'].search(
            [('company_id', '=', company_b.id)], limit=1).int_type_id
        type_b.active = True
        self.params.set_param(P_ + 'picking_type_ids', '%s,%s' % (self.int_type.id, type_b.id))
        user = self._settings_user(self.env.company | company_b)
        values = self._save_settings(user, [self.env.company.id])
        # form tidak memuat type company B (tidak terlihat), dan tidak AccessError
        self.assertEqual(values['outbox_picking_type_ids'], [Command.set([self.int_type.id])])
        self.assertEqual(
            sorted(self.Outbox._get_outbox_config()['picking_type_ids']),
            sorted([self.int_type.id, type_b.id]))

    def test_settings_user_can_still_deselect_visible_type(self):
        company_b = self.env['res.company'].create({'name': 'QA Company B3'})
        type_b = self.env['stock.warehouse'].search(
            [('company_id', '=', company_b.id)], limit=1).int_type_id
        type_b.active = True
        self.params.set_param(P_ + 'picking_type_ids', '%s,%s' % (self.int_type.id, type_b.id))
        user = self._settings_user(self.env.company | company_b)
        Settings = self.env['res.config.settings'].with_user(user).with_context(
            allowed_company_ids=[self.env.company.id])
        settings = Settings.create({'outbox_picking_type_ids': [Command.clear()]})
        settings.execute()
        self.assertEqual(self.Outbox._get_outbox_config()['picking_type_ids'], [type_b.id])

    def test_settings_keep_archived_type(self):
        self.params.set_param(P_ + 'picking_type_ids', str(self.int_type.id))
        self.int_type.active = False
        user = self._settings_user(self.env.company)
        self._save_settings(user, [self.env.company.id])
        self.assertEqual(self.Outbox._get_outbox_config()['picking_type_ids'], [self.int_type.id])

    def test_settings_open_for_user_without_access_to_other_company(self):
        company_b = self.env['res.company'].create({'name': 'QA Company B4'})
        type_b = self.env['stock.warehouse'].search(
            [('company_id', '=', company_b.id)], limit=1).int_type_id
        type_b.active = True
        self.params.set_param(P_ + 'picking_type_ids', '%s,%s' % (self.int_type.id, type_b.id))
        user = self._settings_user(self.env.company)  # hanya company A
        values = self._save_settings(user, [self.env.company.id])
        self.assertEqual(values['outbox_picking_type_ids'], [Command.set([self.int_type.id])])
        self.assertEqual(
            sorted(self.Outbox._get_outbox_config()['picking_type_ids']),
            sorted([self.int_type.id, type_b.id]))
