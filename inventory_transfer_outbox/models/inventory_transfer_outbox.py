import json
import logging
import traceback
import uuid
from datetime import timedelta

import requests

from odoo import _, api, fields, models, modules
from odoo.exceptions import UserError
from odoo.tools import SQL
from odoo.tools.misc import str2bool

_logger = logging.getLogger(__name__)

# Selalu pasang timeout; tanpa ini endpoint yang menggantung menahan worker cron.
REQUEST_TIMEOUT = 10

# Menit tunggu setelah kegagalan ke-1, ke-2, dst. Kegagalan di luar panjang
# list memakai nilai terakhir.
BACKOFF_MINUTES = [1, 5, 15, 60, 240]

# Kode HTTP 4xx yang masih layak di-retry (selain itu dianggap kesalahan permanen).
RETRYABLE_4XX = (408, 429)

PARAM_PREFIX = 'inventory_transfer_outbox.'
DEFAULT_BATCH_SIZE = 50
DEFAULT_MAX_ATTEMPTS = 6
MAX_ERROR_LENGTH = 1000
# Pemutus: hentikan run setelah sekian kegagalan jaringan berturut-turut.
MAX_CONSECUTIVE_NETWORK_FAILURES = 3


def to_iso_utc(value):
    """Datetime naive UTC milik Odoo -> ISO 8601 dengan akhiran Z."""
    if not value:
        return None
    return value.strftime('%Y-%m-%dT%H:%M:%SZ')


class InventoryTransferOutbox(models.Model):
    _name = 'inventory.transfer.outbox'
    _description = 'Inventory Transfer Outbox'
    _order = 'id desc'

    picking_id = fields.Many2one(
        'stock.picking', string='Transfer', required=True, index=True,
        ondelete='cascade', readonly=True)
    company_id = fields.Many2one(
        'res.company', string='Company', required=True, index=True, readonly=True)
    event_type = fields.Selection(
        [('done', 'Done'), ('cancel', 'Cancel')],
        string='Event', required=True, default='done', readonly=True)
    event_uid = fields.Char(
        string='Event UID', required=True, copy=False, readonly=True, index=True,
        default=lambda self: str(uuid.uuid4()),
        help="UUID4. Dikirim sebagai header Idempotency-Key.")
    payload = fields.Json(
        string='Payload', readonly=True, copy=False,
        help="Snapshot saat event terjadi, bukan saat dikirim.")
    state = fields.Selection(
        [('pending', 'Pending'), ('sent', 'Sent'),
         ('failed', 'Failed'), ('dead', 'Dead')],
        string='Status', required=True, default='pending', index=True,
        copy=False, readonly=True)
    attempt_count = fields.Integer(string='Attempts', default=0, copy=False, readonly=True)
    next_attempt_at = fields.Datetime(
        string='Next Attempt', default=fields.Datetime.now, copy=False, readonly=True)
    last_attempt_at = fields.Datetime(string='Last Attempt', copy=False, readonly=True)
    sent_at = fields.Datetime(string='Sent At', copy=False, readonly=True)
    last_response_code = fields.Integer(string='Last HTTP Code', copy=False, readonly=True)
    last_error = fields.Text(string='Last Error', copy=False, readonly=True)
    payload_pretty = fields.Text(
        string='Payload (JSON)', compute='_compute_payload_pretty')

    _picking_event_uniq = models.Constraint(
        'UNIQUE (picking_id, event_type)',
        'Event ini sudah dicatat untuk transfer tersebut.',
    )
    _event_uid_uniq = models.Constraint(
        'UNIQUE (event_uid)',
        'Event UID harus unik.',
    )
    _state_due_idx = models.Index('(state, next_attempt_at)')

    @api.depends('payload')
    def _compute_payload_pretty(self):
        for rec in self:
            rec.payload_pretty = (
                json.dumps(rec.payload, indent=2, ensure_ascii=False)
                if rec.payload else False)

    @api.depends('picking_id.name', 'event_type')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s [%s]' % (rec.picking_id.name or '', rec.event_type or '')

    # ------------------------------------------------------------------
    # Konfigurasi (ir.config_parameter)
    # ------------------------------------------------------------------
    @api.model
    def _get_outbox_config(self):
        """Baca konfigurasi dari ir.config_parameter. Token hanya lewat sini,
        jangan pernah di-log."""
        params = self.env['ir.config_parameter'].sudo()

        def _int(key, default):
            try:
                value = int(params.get_param(PARAM_PREFIX + key) or default)
            except (TypeError, ValueError):
                value = default
            return value if value >= 1 else default

        raw_ids = params.get_param(PARAM_PREFIX + 'picking_type_ids') or ''
        type_ids = [int(x) for x in raw_ids.split(',') if x.strip().isdigit()]
        return {
            'active': str2bool(params.get_param(PARAM_PREFIX + 'active'), False),
            'endpoint': (params.get_param(PARAM_PREFIX + 'endpoint_url') or '').strip(),
            'token': (params.get_param(PARAM_PREFIX + 'token') or '').strip(),
            'batch_size': _int('batch_size', DEFAULT_BATCH_SIZE),
            'max_attempts': _int('max_attempts', DEFAULT_MAX_ATTEMPTS),
            'filter_mode': params.get_param(PARAM_PREFIX + 'filter_mode') or 'all',
            'picking_type_ids': type_ids,
        }

    # ------------------------------------------------------------------
    # Pencatatan event (dipanggil dari hook stock.picking._action_done)
    # ------------------------------------------------------------------
    @api.model
    def _register_pickings_done(self, pickings):
        """Buat outbox event 'done' untuk internal transfer yang sudah done.

        Berjalan di transaksi yang sama dengan validasi: kalau validasi
        rollback, outbox ikut rollback. Idempoten: picking yang sudah punya
        event 'done' dilewati (mencegah IntegrityError kalau _action_done
        terpanggil lagi).
        """
        config = self._get_outbox_config()
        pickings = pickings.filtered(
            lambda p: p.state == 'done' and p.picking_type_id.code == 'internal')
        if config['filter_mode'] == 'selected':
            allowed = set(config['picking_type_ids'])
            pickings = pickings.filtered(lambda p: p.picking_type_id.id in allowed)
        if not pickings:
            return self.browse()
        outbox = self.sudo()
        existing = outbox.search([
            ('picking_id', 'in', pickings.ids), ('event_type', '=', 'done')]).picking_id
        pickings -= existing
        vals_list = []
        for picking in pickings:
            event_uid = str(uuid.uuid4())
            occurred_at = picking.date_done or fields.Datetime.now()
            vals_list.append({
                'picking_id': picking.id,
                'company_id': picking.company_id.id,
                'event_type': 'done',
                'event_uid': event_uid,
                'payload': outbox._build_payload(picking, 'done', event_uid, occurred_at),
                'state': 'pending',
                'next_attempt_at': fields.Datetime.now(),
            })
        created = outbox.create(vals_list)
        # status kirim di form picking adalah computed non-stored
        created.picking_id.invalidate_recordset(['outbox_count', 'outbox_state'])
        return created

    @api.model
    def _build_payload(self, picking, event_type, event_uid, occurred_at):
        """Snapshot picking menjadi dict JSON-serializable (nama dalam en_US
        supaya tidak bergantung bahasa user yang memvalidasi)."""
        picking = picking.sudo().with_context(lang='en_US')
        ptype = picking.picking_type_id
        lines = []
        for move in picking.move_ids.filtered(lambda m: m.state != 'cancel'):
            product = move.product_id
            lines.append({
                'move_id': move.id,
                'product_id': product.id,
                'default_code': product.default_code or None,
                'product_name': product.name,
                'uom': move.product_uom.name,
                'demand_qty': move.product_uom_qty,
                'done_qty': move.quantity,
                'location_from': move.location_id.complete_name,
                'location_to': move.location_dest_id.complete_name,
            })
        return {
            'event_uid': event_uid,
            'event_type': 'internal_transfer.%s' % event_type,
            'occurred_at': to_iso_utc(occurred_at),
            'transfer': {
                'id': picking.id,
                'reference': picking.name,
                'origin': picking.origin or None,
                'company': {'id': picking.company_id.id, 'name': picking.company_id.name},
                'operation_type': {
                    'id': ptype.id,
                    'name': ptype.name,
                    'warehouse': ptype.warehouse_id.name or None,
                },
                'location_from': {
                    'id': picking.location_id.id,
                    'name': picking.location_id.complete_name,
                },
                'location_to': {
                    'id': picking.location_dest_id.id,
                    'name': picking.location_dest_id.complete_name,
                },
                'scheduled_date': to_iso_utc(picking.scheduled_date),
                'date_done': to_iso_utc(picking.date_done),
                'lines': lines,
            },
        }

    # ------------------------------------------------------------------
    # Pengiriman (cron)
    # ------------------------------------------------------------------
    @api.model
    def _commit_per_record(self, remaining=None):
        """Commit satu record selesai.

        Di test (TransactionCase) cr.commit() sengaja dilarang Odoo, jadi
        cukup flush. Di luar test, _commit_progress() meng-commit sekaligus
        melaporkan progress ke ir.cron (`remaining` = sisa antrean bila
        diketahui); mengembalikan sisa waktu cron (detik).
        """
        if modules.module.current_test:
            self.env.flush_all()
            return float('inf')
        return self.env['ir.cron']._commit_progress(1, remaining=remaining)

    @api.model
    def _lock_next_due(self, exclude_ids):
        """Kunci TEPAT SATU record yang jatuh tempo dan lewati yang sedang
        dikunci proses lain (SKIP LOCKED).

        Satu per satu, bukan satu batch: commit pertama akan melepas SEMUA
        lock di transaksi itu, sehingga record batch yang belum diproses
        tidak lagi terlindungi dari cron paralel. Dengan lock -> kirim ->
        commit per record, record yang sedang dikirim selalu terkunci.
        """
        self.env.flush_all()
        rows = self.env.execute_query(SQL(
            """
            SELECT id
              FROM %s
             WHERE state IN ('pending', 'failed')
               AND next_attempt_at <= %s
               AND id NOT IN %s
             ORDER BY next_attempt_at, id
             LIMIT 1
               FOR UPDATE SKIP LOCKED
            """,
            SQL.identifier(self._table),
            fields.Datetime.now(),
            tuple(exclude_ids) or (0,),
        ))
        if not rows:
            return self.browse()
        record = self.browse(rows[0][0])
        record.invalidate_recordset()
        return record

    @api.model
    def _cron_send_outbox(self):
        """Entry point ir.cron. No-op bila nonaktif atau endpoint kosong."""
        self = self.sudo()
        config = self._get_outbox_config()
        if not config['active']:
            _logger.debug("Transfer outbox nonaktif; cron dilewati.")
            return
        if not config['endpoint']:
            _logger.warning("Transfer outbox aktif tetapi endpoint kosong; cron dilewati.")
            return
        if not config['endpoint'].startswith(('http://', 'https://')):
            _logger.warning("Endpoint transfer outbox bukan URL http(s); cron dilewati.")
            return

        processed_ids = []
        network_failures = 0
        while len(processed_ids) < config['batch_size']:
            record = self._lock_next_due(processed_ids)
            if not record:
                break
            processed_ids.append(record.id)
            if record._send_one_isolated(config):
                network_failures += 1
            else:
                network_failures = 0
            remaining = None
            if len(processed_ids) >= config['batch_size']:
                # batch penuh: laporkan sisa antrean yang jatuh tempo ke ir.cron
                remaining = self.search_count([
                    ('state', 'in', ('pending', 'failed')),
                    ('next_attempt_at', '<=', fields.Datetime.now()),
                    ('id', 'not in', processed_ids),
                ])
            if self._commit_per_record(remaining) <= 0:
                _logger.info("Waktu cron habis; sisa record diproses di run berikutnya.")
                break
            if network_failures >= MAX_CONSECUTIVE_NETWORK_FAILURES:
                _logger.warning(
                    "Transfer outbox: %d kegagalan jaringan berturut-turut; "
                    "run dihentikan, sisa record diproses di run berikutnya.",
                    network_failures)
                break
        if processed_ids:
            _logger.info("Transfer outbox: %d record diproses.", len(processed_ids))

    @staticmethod
    def _scrub(text, token, limit=MAX_ERROR_LENGTH):
        """Bersihkan teks sebelum disimpan/di-log: buang NUL (PostgreSQL menolak
        \\x00 di kolom text), ganti karakter yang tidak bisa di-encode UTF-8
        (mis. surrogate sendirian), tutup token, lalu potong panjang."""
        try:
            text = str(text)
        except Exception:  # noqa: BLE001 - __str__ buatan yang melempar
            text = '<tidak bisa ditampilkan>'
        # NUL dibuang dulu agar tidak menyelipkan karakter di tengah token
        text = text.replace('\x00', '')
        text = text.encode('utf-8', 'replace').decode('utf-8')
        if token:
            text = text.replace(token, '***')
        return text if limit is None else text[:limit]

    def _failure_vals(self, attempt, now, config, retryable=True):
        """State, jadwal retry (backoff) atau dead untuk attempt gagal ke-`attempt`."""
        if not retryable or attempt >= config['max_attempts']:
            return {'state': 'dead'}
        delay = BACKOFF_MINUTES[min(attempt, len(BACKOFF_MINUTES)) - 1]
        return {'state': 'failed', 'next_attempt_at': now + timedelta(minutes=delay)}

    def _send_one_isolated(self, config):
        """Jalankan _send_one dalam savepoint supaya satu record bermasalah
        tidak menghentikan batch.

        Exception apa pun (termasuk gagal flush ke PostgreSQL) membatalkan
        savepoint. Row lock FOR UPDATE dari _lock_next_due diambil sebelum
        savepoint sehingga tetap dipegang setelah ROLLBACK TO SAVEPOINT
        (lock yang dilepas hanyalah yang diambil sesudah savepoint). Setelah
        itu record ditandai failed/dead agar tidak diambil pertama terus-menerus.
        """
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                return self._send_one(config) is True
        except Exception as exc:  # noqa: BLE001 - isolasi per record
            self._mark_unexpected_failure(config, exc)
            return False

    def _mark_unexpected_failure(self, config, exc):
        token = config['token']
        # traceback bisa memuat token (mis. pesan header tidak valid): scrub dulu
        trace = self._scrub(traceback.format_exc(), token, limit=None)
        _logger.error("Outbox %s: exception tak terduga saat kirim/simpan hasil:\n%s", self.id, trace)
        try:
            with self.env.cr.savepoint():
                self.invalidate_recordset()
                now = fields.Datetime.now()
                attempt = self.attempt_count + 1
                vals = {
                    'attempt_count': attempt,
                    'last_attempt_at': now,
                    'last_response_code': 0,
                    'last_error': self._scrub(
                        '%s: %s' % (type(exc).__name__, self._scrub(exc, token, limit=None)), token),
                }
                vals.update(self._failure_vals(attempt, now, config))
                self.write(vals)
        except Exception:  # noqa: BLE001 - jangan hentikan batch
            _logger.error(
                "Outbox %s: gagal menandai record failed; dilewati di run ini:\n%s",
                self.id, self._scrub(traceback.format_exc(), token, limit=None))

    def _send_one(self, config):
        """Kirim satu record dan catat hasilnya. Tidak pernah melempar
        exception pengiriman: hasilnya disimpan di record. Mengembalikan True
        bila gagal karena jaringan (timeout/ConnectionError), untuk pemutus."""
        self.ensure_one()
        now = fields.Datetime.now()
        token = config['token']
        headers = {
            'Content-Type': 'application/json',
            'Idempotency-Key': self.event_uid,
        }
        if token:
            headers['Authorization'] = 'Bearer %s' % token
        vals = {
            'attempt_count': self.attempt_count + 1,
            'last_attempt_at': now,
            'last_response_code': 0,
            'last_error': False,
        }
        retryable = True
        network_failure = False
        try:
            # allow_redirects=False: jangan teruskan header Authorization ke host lain.
            response = requests.post(
                config['endpoint'], json=self.payload, headers=headers,
                timeout=REQUEST_TIMEOUT, allow_redirects=False)
        except Exception as exc:  # noqa: BLE001 - timeout, koneksi, URL/header tidak valid
            network_failure = isinstance(exc, (requests.Timeout, requests.ConnectionError))
            vals['last_error'] = self._scrub('%s: %s' % (type(exc).__name__, exc), token)
            _logger.warning(
                "Outbox %s (attempt %s) gagal kirim: %s",
                self.id, vals['attempt_count'], type(exc).__name__)
        else:
            code = response.status_code
            vals['last_response_code'] = code
            if 200 <= code < 300:
                vals.update(state='sent', sent_at=now, last_error=False)
                self.write(vals)
                return False
            body = self._scrub(response.text or '', token, limit=500)
            vals['last_error'] = 'HTTP %s: %s' % (code, body)
            # 3xx (redirect tidak diikuti, lihat allow_redirects=False) sengaja
            # diperlakukan sebagai gagal + retry sampai dead, bukan sukses.
            if 400 <= code < 500 and code not in RETRYABLE_4XX:
                retryable = False
            _logger.warning("Outbox %s (attempt %s) ditolak: HTTP %s", self.id, vals['attempt_count'], code)

        vals.update(self._failure_vals(vals['attempt_count'], now, config, retryable))
        self.write(vals)
        return network_failure

    # ------------------------------------------------------------------
    # Aksi manual (tombol)
    # ------------------------------------------------------------------
    def action_resend(self):
        records = self.filtered(lambda r: r.state in ('failed', 'dead'))
        if len(records) != len(self):
            raise UserError(_("Hanya record berstatus Failed atau Dead yang bisa dikirim ulang."))
        records.lock_for_update()
        records.write({
            'state': 'pending',
            'attempt_count': 0,
            'next_attempt_at': fields.Datetime.now(),
        })
        return True

    def action_mark_dead(self):
        records = self.filtered(lambda r: r.state in ('pending', 'failed'))
        if len(records) != len(self):
            raise UserError(_("Hanya record berstatus Pending atau Failed yang bisa ditandai Dead."))
        records.lock_for_update()
        records.write({'state': 'dead'})
        return True
