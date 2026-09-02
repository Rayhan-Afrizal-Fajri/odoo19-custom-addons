# Internship Bridge — Integrasi API Odoo

Modul latihan untuk memahami dua arah komunikasi Odoo dengan sistem lain.

```
Project A (Spring Boot)  ──POST──►  Odoo (Project B)  ──POST──►  Project C (Spring Boot)
      pengirim data                  controllers/api.py           models/internship_participant.py
```

## Peta file

| File | Perannya |
|---|---|
| `controllers/api.py` | **Inbound + pull.** Endpoint REST yang dipanggil Project A dan C. |
| `models/internship_participant.py` | **Outbound.** Odoo menembak Project C pakai `requests`. |
| `data/ir_cron.xml` | Scheduled Action yang mengirim ulang data yang gagal. |
| `views/participant_views.xml` | Tombol "Kirim ke Project C" + kolom status sinkronisasi. |

## Setup

1. **Install modul**

   ```bash
   venv/Scripts/python.exe odoo-bin -c odoo.conf -d <nama_db> -i internship_bridge --stop-after-init
   ```

2. **Buat API key.** Aktifkan Developer Mode, lalu:
   *foto profil kanan atas → My Profile → tab Account Security → New API Key*.
   Salin key-nya, hanya ditampilkan sekali.

3. **Set tujuan Project C.** *Settings → Technical → Parameters → System Parameters*:

   | Key | Contoh nilai |
   |---|---|
   | `internship_bridge.project_c_url` | `http://localhost:8081` |
   | `internship_bridge.project_c_token` | token yang diminta Project C |

4. **Aktifkan cron** di *Settings → Technical → Automation → Scheduled Actions* →
   "Internship: Kirim Peserta ke Project C". Sengaja dimatikan setelah install
   supaya tidak menembak URL yang belum ada.

## Endpoint

Semua endpoint butuh header `Authorization: Bearer <api_key>`.
Yang bertipe `json2` juga wajib `Content-Type: application/json`.

| Method | Path | Guna |
|---|---|---|
| POST | `/api/internship/participants` | Project A menyimpan peserta (idempoten by `external_ref`) |
| POST | `/api/internship/participants/search` | Project C menarik daftar peserta |
| GET | `/api/internship/participants/<id>` | Ambil satu peserta |
| GET | `/api/internship/participants?state=active` | Versi query string (`type='http'`) |

### Contoh

```bash
KEY=<api_key_anda>
BASE=http://localhost:9019

# Project A mengirim peserta
curl -X POST "$BASE/api/internship/participants" \
  -H "Content-Type: application/json" -H "Authorization: Bearer $KEY" \
  -d '{"external_ref":"REKRUT-2026-001","name":"Budi Santoso",
       "institution_name":"Universitas Indonesia","major":"Teknik Informatika",
       "educational_status":"student","program_name":"Batch 1 - 2026"}'
# -> {"id": 1, "external_ref": "REKRUT-2026-001", "created": true}

# Project C menarik peserta yang sudah lulus
curl -X POST "$BASE/api/internship/participants/search" \
  -H "Content-Type: application/json" -H "Authorization: Bearer $KEY" \
  -d '{"state":"graduated","limit":50}'
```

## Alternatif: API generik bawaan Odoo 19

Untuk operasi CRUD biasa, **tidak perlu menulis controller sama sekali**.
Odoo 19 menyediakan `POST /json/2/<model>/<method>`:

```bash
curl -X POST "$BASE/json/2/internship.program/search_read" \
  -H "Content-Type: application/json" -H "Authorization: Bearer $KEY" \
  -d '{"domain":[["state","=","open"]],"fields":["name","start_date","quota"]}'
```

Controller custom tetap berguna kalau ingin mengunci kontrak API, memvalidasi
payload, menyembunyikan struktur model, atau menerima nama alih-alih ID.

## Catatan yang sering jadi jebakan

- **Jangan panggil HTTP di dalam `create()`/`write()`.** Keduanya jalan dalam
  transaksi database. Kalau transaksinya rollback, sistem tujuan terlanjur
  menerima data yang batal tersimpan. Pola di modul ini: tandai dulu
  (`sync_state = 'pending'`), kirim belakangan lewat cron.
- **Jangan `raise` di method tombol setelah menulis status.** Exception
  me-rollback transaksi, sehingga `sync_state` dan `sync_error` yang baru
  dicatat ikut terhapus. Kembalikan `display_notification` seperti
  `action_push_to_project_c`.
- **Selalu pasang `timeout=` pada `requests`.** Tanpa itu, sistem tujuan yang
  menggantung ikut menahan worker Odoo.
- **Field Date/Datetime harus dikonversi** dengan `fields.Date.to_string()`
  sebelum masuk JSON.
- **Route `json2` mengabaikan query string.** Filter dikirim lewat body JSON.
  Kalau butuh query string, pakai `type='http'` + `request.make_json_response()`.
