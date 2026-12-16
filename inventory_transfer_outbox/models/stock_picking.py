from odoo import api, fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    outbox_count = fields.Integer(
        string='Outbox Events', compute='_compute_outbox_info', compute_sudo=True)
    outbox_state = fields.Selection(
        [('pending', 'Pending'), ('sent', 'Sent'),
         ('failed', 'Failed'), ('dead', 'Dead')],
        string='Outbox Status', compute='_compute_outbox_info', compute_sudo=True)

    @api.depends('state')
    def _compute_outbox_info(self):
        # compute_sudo=True: user stock biasa tidak punya akses ke model outbox,
        # tetapi tetap boleh melihat status kirim dan jumlahnya.
        outboxes = self.env['inventory.transfer.outbox'].sudo().search(
            [('picking_id', 'in', self.ids)], order='id')
        by_picking = {}
        for outbox in outboxes:
            by_picking.setdefault(outbox.picking_id.id, []).append(outbox)
        for picking in self:
            records = by_picking.get(picking.id, [])
            picking.outbox_count = len(records)
            done_event = next((r for r in records if r.event_type == 'done'), None)
            picking.outbox_state = done_event.state if done_event else False

    def action_view_outbox(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'inventory_transfer_outbox.action_inventory_transfer_outbox')
        action['domain'] = [('picking_id', '=', self.id)]
        action['context'] = {'default_picking_id': self.id}
        return action

    def _action_done(self):
        res = super()._action_done()
        # Setelah super(): state sudah 'done'. Outbox dibuat di transaksi yang
        # sama, jadi rollback validasi ikut membatalkan outbox.
        self.env['inventory.transfer.outbox']._register_pickings_done(self)
        return res
