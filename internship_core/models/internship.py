from odoo import api, fields, models, _



class InternshipProgram(models.Model):
    _name = 'internship.program'
    _description = 'Master Data: Program Internship'

    name = fields.Char(string='Nama Program', required=True)
    start_date = fields.Date(string='Tanggal Dimulai', required=True)
    end_date = fields.Date(string='Tanggal Berakhir', required=True)
    quota = fields.Integer(string='Kuota Program', required=True)
    state = fields.Selection([
        ('draft', 'Draf'),
        ('open', 'Dibuka'),
        ('ongoing', 'Sedang Berjalan'),
        ('completed', 'Selesai'),
    ], string='Status Program', required=True, default='draft')

    curriculum_ids = fields.One2many('internship.curriculum', 'program_id', string='Daftar Kurikulum')


class InternshipCurriculum(models.Model):
    _name = 'internship.curriculum'
    _description = 'Master Data: Kurikulum Internship'

    name = fields.Char(string='Topik Kurikulum', required=True)
    program_id = fields.Many2one('internship.program', string='Program', required=True)
    week_number = fields.Integer(string='Target Minggu', required=True)
    expected_outcome = fields.Text(string='Target yang Diharapkan')




class InternshipType(models.Model):
    _name = 'internship.type'
    _description = 'Master Data: Tipe Internship'

    name = fields.Char(string='Jalur Magang', required=True, help="Misal: Kampus Merdeka, Magang Mandiri, Fresh Graduate Trainee")
    description = fields.Text(string='Deskripsi')


class InternshipMentor(models.Model):
    _name = 'internship.mentor'
    _description = 'Master Data: Mentor Internship'

    name = fields.Char(string='Nama Mentor', required=True)
    # Relasi ke user Odoo agar mentor bisa login ke sistem
    user_id = fields.Many2one('res.users', string='Akun Sistem (User)')
    department = fields.Char(string='Departemen / Divisi')
    job_title = fields.Char(string='Jabatan')
    
    # Melihat siapa saja anak asuhnya
    participant_ids = fields.One2many('internship.participant', 'mentor_id', string='Daftar Mentee (Anak Asuh)')


class InternshipParticipant(models.Model):
    _name = 'internship.participant'
    _description = 'Master Data: Peserta Internship'

    name = fields.Char(string='Nama Peserta', required=True)
    
    # Klasifikasi Peserta
    internship_type_id = fields.Many2one('internship.type', string='Jalur Magang')
    educational_status = fields.Selection([
        ('student', 'Mahasiswa Aktif'),
        ('fresh_grad', 'Fresh Graduate'),
        ('vocational', 'Siswa SMK/Sederajat')
    ], string='Status Pendidikan', required=True, default='student')
    
    # Data Akademik
    institution_name = fields.Char(string='Asal Institusi / Universitas', required=True)
    major = fields.Char(string='Jurusan / Program Studi')
    
    # Penempatan Magang
    program_id = fields.Many2one('internship.program', string='Batch Program Magang')
    mentor_id = fields.Many2one('internship.mentor', string='Mentor Pembimbing')
    
    state = fields.Selection([
        ('active', 'Aktif'),
        ('resigned', 'Mengundurkan Diri'),
        ('graduated', 'Lulus')
    ], string='Status Peserta', default='active')



class InternshipEvaluation(models.Model):
    _name = 'internship.evaluation'
    _description = 'Evaluasi Internship'

    participant_id = fields.Many2one('internship.participant', string='Peserta', required=True)
    mentor_id = fields.Many2one('internship.mentor', string='Mentor', required=True)
    evaluation_date = fields.Date(string='Tanggal Evaluasi', required=True, default=fields.Date.context_today)
    evaluation_type = fields.Selection([
        ('monthly_review', 'Penilaian Bulanan'),
        ('final_evaluation', 'Penilaian Final'),
    ], string='Jenis Penilaian', required=True)
    
    hard_skill_score = fields.Float(string='Nilai Hard Skill', required=True, help='Rentang nilai 0 - 100')
    soft_skill_score = fields.Float(string='Nilai Soft Skill', required=True, help='Rentang nilai 0 - 100')
    mentor_feedback = fields.Text(string='Feedback Mentor', required=True)


class InternshipCertificate(models.Model):
    _name = 'internship.certificate'
    _description = 'Sertifikat Internship'

    participant_id = fields.Many2one('internship.participant', string='Peserta', required=True)
    certificate_number = fields.Char(string='Nomor Sertifikat', required=True, copy=False)
    issue_date = fields.Date(string='Tanggal Terbit', required=True, default=fields.Date.context_today)