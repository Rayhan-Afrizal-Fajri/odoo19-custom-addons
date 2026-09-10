"""Uji race condition pada endpoint upsert.

Kenapa ini tidak bisa diuji lewat unit test biasa: satu test Odoo berjalan
dalam SATU transaksi, jadi mustahil menghadirkan dua transaksi konkuren yang
saling tidak melihat. Race hanya muncul lewat HTTP sungguhan, paralel,
melawan server yang benar-benar jalan.

Pakai:
    venv/Scripts/python.exe custom_folder/internship_bridge/scripts/race_test.py <api_key>
"""
import concurrent.futures
import collections
import sys
import uuid

import requests

BASE = 'http://localhost:9019'
N = 20                      # jumlah request bersamaan
KEY = sys.argv[1]
REF = f'RACE-{uuid.uuid4().hex[:8]}'      # ref baru tiap run, tanpa sisa data

HEADERS = {'Content-Type': 'application/json', 'Authorization': f'Bearer {KEY}'}
BODY = {'external_ref': REF, 'name': 'Race Test', 'institution_name': 'PNC'}


def fire(_):
    try:
        r = requests.post(f'{BASE}/api/internship/participants',
                          json=BODY, headers=HEADERS, timeout=30)
        try:
            return r.status_code, r.json().get('created'), r.json().get('odoo_id')
        except ValueError:
            return r.status_code, None, r.text[:80]
    except requests.RequestException as exc:
        return 'EXC', None, str(exc)[:80]


def main():
    print(f'external_ref = {REF}')
    print(f'Menembak {N} request bersamaan...\n')

    # Semua thread dilepas serentak: barrier menahan sampai N thread siap,
    # supaya benar-benar bertabrakan alih-alih datang berurutan.
    barrier = __import__('threading').Barrier(N)

    def fire_together(i):
        barrier.wait()
        return fire(i)

    with concurrent.futures.ThreadPoolExecutor(max_workers=N) as ex:
        results = list(ex.map(fire_together, range(N)))

    tally = collections.Counter((code, created) for code, created, _ in results)
    for (code, created), count in sorted(tally.items(), key=lambda x: str(x)):
        print(f'  HTTP {code}, created={created}  -> {count} request')

    # Hati-hati: di Python bool adalah subclass int, jadi isinstance(False, int)
    # bernilai True. Tanpa cek eksplisit, response 'odoo_id: false' -- yang
    # berarti record tidak ketemu -- akan lolos sebagai id yang sah.
    ids = {oid for code, created, oid in results
           if code == 200 and oid is not False and isinstance(oid, int)}
    bad = [r for r in results if r[0] == 200 and (r[2] is False or not isinstance(r[2], int))]
    print()
    print(f'  odoo_id unik yang dikembalikan: {sorted(ids)}')
    if bad:
        print(f'  RESPONSE CACAT: {len(bad)} request balas 200 tanpa odoo_id sah')

    # Pertanyaan sesungguhnya: berapa baris yang benar-benar terbentuk?
    r = requests.post(f'{BASE}/json/2/internship.participant/search_read',
                      json={'domain': [['external_ref', '=', REF]],
                            'fields': ['name', 'external_ref']},
                      headers=HEADERS, timeout=30)
    rows = r.json()
    print(f'  Baris di database          : {len(rows)}')
    for row in rows:
        print(f'    id={row["id"]}  {row["external_ref"]}')

    print()
    ok = len(rows) == 1 and len(ids) == 1 and not bad
    if len(rows) != 1:
        print(f'  GAGAL: {len(rows)} record duplikat. Inilah race condition-nya.')
    elif bad or len(ids) != 1:
        print('  GAGAL: database bersih (1 record), tapi sebagian response')
        print('         tidak mengembalikan odoo_id yang sah.')
    else:
        print('  LULUS: tepat 1 record, dan semua response menunjuk id yang sama.')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
