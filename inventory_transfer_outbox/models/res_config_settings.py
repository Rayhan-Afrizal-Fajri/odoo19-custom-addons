from odoo import api, fields, models, Command, _
from odoo.exceptions import ValidationError

PARAM_PREFIX = 'inventory_transfer_outbox.'


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    outbox_active = fields.Boolean(
        string='Aktifkan Transfer Outbox',
        config_parameter='inventory_transfer_outbox.active',
        help="Default nonaktif. Selama nonaktif cron tidak mengirim apa pun "
             "(event tetap dicatat).")
    outbox_endpoint_url = fields.Char(
        string='Endpoint URL',
        config_parameter='inventory_transfer_outbox.endpoint_url')
    outbox_token = fields.Char(
        string='Bearer Token',
        config_parameter='inventory_transfer_outbox.token')
    outbox_batch_size = fields.Integer(
        string='Batch Size', default=50,
        config_parameter='inventory_transfer_outbox.batch_size')
    outbox_max_attempts = fields.Integer(
        string='Max Attempts', default=6,
        config_parameter='inventory_transfer_outbox.max_attempts')
    outbox_filter_mode = fields.Selection(
        [('all', 'Semua Internal Transfer'),
         ('selected', 'Hanya Operation Type terpilih')],
        string='Filter Operation Type', default='all',
        config_parameter='inventory_transfer_outbox.filter_mode')
    # Many2many TIDAK didukung config_parameter oleh res.config.settings, jadi
    # disimpan manual sebagai "1,2,3" di get_values()/set_values().
    outbox_picking_type_ids = fields.Many2many(
        'stock.picking.type', 'outbox_settings_picking_type_rel',
        'settings_id', 'picking_type_id',
        string='Operation Types', domain=[('code', '=', 'internal')])

    @api.model
    def get_values(self):
        res = super().get_values()
        raw = self.env['ir.config_parameter'].sudo().get_param(
            PARAM_PREFIX + 'picking_type_ids') or ''
        ids = [int(x) for x in raw.split(',') if x.strip().isdigit()]
        # exists(): abaikan operation type yang sudah dihapus
        # exists(): abaikan yang sudah dihapus; _filtered_access('read'): buang
        # yang tidak boleh dibaca user (record rule company) agar form tidak AccessError
        ids = self.env['stock.picking.type'].browse(ids).exists()._filtered_access('read').ids
        res['outbox_picking_type_ids'] = [Command.set(ids)]
        return res

    def set_values(self):
        super().set_values()
        params = self.env['ir.config_parameter'].sudo()
        raw = params.get_param(PARAM_PREFIX + 'picking_type_ids') or ''
        stored = {int(x) for x in raw.split(',') if x.strip().isdigit()}
        # ID tersimpan yang tidak terlihat user ini (company tidak aktif di
        # switcher / tanpa akses) tidak boleh ikut terhapus. Arsip tetap
        # dianggap terlihat (active_test=False) sehingga bisa dihapus user.
        PickingType = self.env['stock.picking.type']
        visible = set(PickingType.with_context(active_test=False).search(
            [('id', 'in', list(stored))]).ids)
        hidden = PickingType.sudo().browse(sorted(stored - visible)).exists().ids
        ids = sorted(set(self.outbox_picking_type_ids.ids) | set(hidden))
        self.env['ir.config_parameter'].sudo().set_param(
            PARAM_PREFIX + 'picking_type_ids', ','.join(map(str, ids)) or False)

    @api.constrains('outbox_endpoint_url', 'outbox_batch_size', 'outbox_max_attempts')
    def _check_outbox_settings(self):
        for rec in self:
            url = (rec.outbox_endpoint_url or '').strip()
            if url and not url.startswith(('http://', 'https://')):
                raise ValidationError(_("Endpoint URL harus diawali http:// atau https://."))
            if rec.outbox_batch_size < 1 or rec.outbox_max_attempts < 1:
                raise ValidationError(_("Batch size dan max attempts minimal 1."))
