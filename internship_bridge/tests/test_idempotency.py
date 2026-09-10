import psycopg2

from odoo.tests import TransactionCase, mute_logger


class TestIdempotency(TransactionCase):
    """Jaminan idempotensi di level database.

    Test di sini sengaja memeriksa constraint SQL-nya langsung, bukan lewat
    controller. Alasannya: satu test Odoo berjalan dalam SATU transaksi,
    jadi race yang sesungguhnya mustahil dihadirkan di sini. Yang bisa
    dijamin adalah bahwa PERANGKAT pencegahnya benar-benar terpasang.
    Uji race yang sebenarnya ada di scripts/race_test.py.
    """

    def _create(self, ref, name='Peserta'):
        return self.env['internship.participant'].create({
            'name': name, 'institution_name': 'PNC', 'external_ref': ref,
        })

    def test_unique_index_exists_in_database(self):
        self.env.cr.execute("""
            SELECT indexdef FROM pg_indexes
             WHERE tablename = 'internship_participant'
               AND indexname = 'internship_participant_unique_external_ref'
        """)
        row = self.env.cr.fetchone()
        self.assertTrue(row, "Unique index pada external_ref tidak terpasang.")
        self.assertIn('UNIQUE', row[0])
        # Harus parsial: record tanpa external_ref tidak boleh ikut terkunci.
        self.assertIn('external_ref IS NOT NULL', row[0])

    def test_duplicate_external_ref_is_rejected_by_database(self):
        self._create('ZZIDEM-001')
        with self.assertRaises(psycopg2.errors.UniqueViolation):
            # savepoint() wajib: ORM menunda INSERT sampai flush, dan tanpa
            # titik rollback lokal, IntegrityError membuat cursor "aborted"
            # sehingga sisa test ikut gagal.
            with mute_logger('odoo.sql_db'), self.env.cr.savepoint():
                self._create('ZZIDEM-001', name='Peserta Kembar')

    def test_records_without_external_ref_are_not_constrained(self):
        # Peserta yang diinput manual lewat UI tidak punya external_ref.
        # Index parsial harus membiarkan mereka sebanyak apa pun.
        a = self._create(False, name='Manual A')
        b = self._create(False, name='Manual B')
        self.env.flush_all()
        self.assertNotEqual(a.id, b.id)
