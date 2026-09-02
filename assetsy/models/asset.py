from odoo import api, fields, models, _

class AssetCategory(models.Model):
    _name = 'asset.category'
    _description = 'Master Data: Asset Category'

    name = fields.Char(string='Nama Kategori', required=True)
    code = fields.Char(string='Kode Kategori', required=True, help="Misal: LPT untuk Laptop")
    description = fields.Text(string='Deskripsi')
    
    asset_ids = fields.One2many('asset.equipment', 'category_id', string='Daftar Aset')

class AssetEquipment(models.Model):
    _name = 'asset.equipment'
    _description = 'Data Asset/Equipment'

    name = fields.Char(string='Nama Aset', required=True, help="Misal: Macbook Pro M1 2020")
    asset_number = fields.Char(string='Nomor Registrasi Aset', required=True, copy=False, default='New')
    serial_number = fields.Char(string='Serial Number')
    purchase_date = fields.Date(string='Tanggal Pembelian')
    purchase_value = fields.Float(string='Harga Beli')
    
    category_id = fields.Many2one('asset.category', string='Kategori', required=True)
    
    state = fields.Selection([
        ('available', 'Tersedia'),
        ('allocated', 'Sedang Dipinjam'),
        ('maintenance', 'Perbaikan'),
        ('broken', 'Rusak'),
        ('retired', 'Dihapuskan')
    ], string='Status', default='available')
    
    current_assignee_id = fields.Many2one('res.users', string='Dipinjam Oleh Saat Ini', readonly=True)

class AssetAllocation(models.Model):
    _name = 'asset.allocation'
    _description = 'Catatan Peminjaman Aset'

    name = fields.Char(string='Nomor Referensi', required=True, copy=False, default='New')
    
    asset_id = fields.Many2one('asset.equipment', string='Aset', required=True)
    
    employee_id = fields.Many2one('res.users', string='Nama Peminjam', required=True)
    
    checkout_date = fields.Date(string='Tanggal Pinjam', default=fields.Date.context_today)
    expected_return_date = fields.Date(string='Batas Waktu Pengembalian')
    actual_return_date = fields.Date(string='Tanggal Dikembalikan', readonly=True)
    
    state = fields.Selection([
        ('draft', 'Draft Pengajuan'),
        ('approved', 'Disetujui / Aktif'),
        ('returned', 'Sudah Dikembalikan')
    ], string='Status Peminjaman', default='draft')
    
    notes = fields.Text(string='Catatan Tambahan')