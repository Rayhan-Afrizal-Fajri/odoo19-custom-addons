# Odoo 19 — Custom Addons

Kumpulan modul Odoo 19 yang saya bangun selama magang di Erdigma.
Repo ini berisi **modul saja**, bukan source Odoo-nya. Source Odoo diambil
terpisah dari [odoo/odoo](https://github.com/odoo/odoo) branch `19.0`.

## Daftar modul

| Modul | Isi |
|---|---|
| [`internship_core`](internship_core/) | Master data program magang: program, kurikulum, tipe, mentor, peserta, evaluasi, sertifikat. |
| [`internship_bridge`](internship_bridge/) | Integrasi REST API dua arah dengan sistem luar. Lihat [README-nya](internship_bridge/README.md). |
| [`assetsy`](assetsy/) | Manajemen aset: kategori, data aset, dan pencatatan peminjaman. |

Dependensi: `internship_bridge` membutuhkan `internship_core`.

## Cara memakai

1. **Siapkan source Odoo 19** (kalau belum ada):

   ```bash
   git clone https://github.com/odoo/odoo.git --branch 19.0 --depth 1
   ```

2. **Clone repo ini** ke folder mana pun, misalnya di samping source Odoo:

   ```bash
   git clone https://github.com/<username>/<nama-repo>.git custom_addons
   ```

3. **Daftarkan foldernya** di `odoo.conf`:

   ```ini
   [options]
   addons_path = /path/ke/odoo/addons, /path/ke/custom_addons
   ```

4. **Install modulnya**:

   ```bash
   python odoo-bin -c odoo.conf -d <nama_db> -i internship_core,internship_bridge,assetsy --stop-after-init
   ```

## Catatan

`odoo.conf` sengaja masuk `.gitignore` karena berisi `admin_passwd` dan
kredensial database. Jangan pernah meng-commit file itu.

## Lisensi

LGPL-3.
