import uuid
from datetime import date, time
from django.db import models
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.utils import timezone
from .validators import validate_latin_only

class Branch(models.Model):
    """O'quv markazi filiali (Multi-Branch tizimi)."""
    name = models.CharField(max_length=150, verbose_name="Filial nomi")
    code = models.SlugField(max_length=50, unique=True, verbose_name="Filial kodi")
    address = models.CharField(max_length=255, blank=True, default='', verbose_name="Manzil")
    phone = models.CharField(max_length=30, blank=True, default='', verbose_name="Telefon")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="Faol")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        verbose_name = "Filial"
        verbose_name_plural = "Filiallar"

    def __str__(self):
        return self.name


class CustomUser(AbstractUser):
    ROLE_CHOICES = (
        ('admin', 'Admin'),
        ('manager', 'Menejer'),
        ('teacher', 'Teacher'),
        ('parent', 'Parent'),
    )
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default='parent')
    has_custom_credentials = models.BooleanField(default=False, help_text="Admin o'zi alohida login-parol yaratganmi?")
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='users',
        verbose_name="Filial",
        help_text="Menejer yoki o'qituvchi biriktirilgan filial (bo'sh bo'lsa markaziy)",
    )

    @property
    def effective_branch(self):
        """Foydalanuvchi tegishli bo'lgan filial (user.branch yoki staff_profile.branch)."""
        if self.branch_id:
            return self.branch
        prof = self.staff_profile
        if prof and getattr(prof, 'branch_id', None):
            return prof.branch
        return None

    @property
    def staff_profile(self):
        if self.role == 'teacher':
            try:
                if hasattr(self, 'teacher_profile') and self.teacher_profile:
                    return self.teacher_profile
            except Exception:
                pass
        elif self.role == 'manager':
            try:
                if hasattr(self, 'manager_profile') and self.manager_profile:
                    return self.manager_profile
            except Exception:
                pass

        try:
            if hasattr(self, 'teacher_profile') and self.teacher_profile:
                return self.teacher_profile
        except Exception:
            pass
        try:
            if hasattr(self, 'manager_profile') and self.manager_profile:
                return self.manager_profile
        except Exception:
            pass

        if self.role == 'manager':
            from .models import Manager
            m, _ = Manager.objects.get_or_create(
                user=self,
                defaults={
                    'first_name': self.first_name or self.username,
                    'last_name': self.last_name or '',
                    'generated_login': self.username,
                    'generated_password': '***',
                }
            )
            return m
        return None

    @property
    def photo(self):
        """Foydalanuvchi rasmini to'g'ridan-to'g'ri teacher_profile yoki manager_profile orqali olish."""
        prof = self.staff_profile
        return getattr(prof, 'photo', None) if prof else None

    @property
    def face_embedding(self):
        """Foydalanuvchi yuz matritsasini teacher_profile yoki manager_profile orqali olish."""
        prof = self.staff_profile
        return getattr(prof, 'face_embedding', '') if prof else ''

    @face_embedding.setter
    def face_embedding(self, value):
        prof = self.staff_profile
        if prof is not None and hasattr(prof, 'face_embedding'):
            prof.face_embedding = value

    @property
    def has_face_embedding(self):
        prof = self.staff_profile
        return bool(prof and getattr(prof, 'has_face_embedding', False))

    @property
    def staff_full_name(self):
        sp = self.staff_profile
        if sp:
            return f"{sp.first_name} {sp.last_name}"
        return self.get_full_name() or self.username

    def __str__(self):
        return f"{self.username} ({self.get_role_display()})"


def format_phone_tel(phone_str: str | None) -> str:
    """
    Telefon raqamini tel: havolasi uchun tozalaydi va to'g'ri xalqaro formatga (+998...) keltiradi.
    Keraksiz bo'shliqlar, qavslar va defislarni olib tashlaydi.
    """
    if not phone_str:
        return ''
    cleaned = ''.join(c for c in str(phone_str).strip() if c.isdigit() or c == '+')
    if not cleaned:
        return ''
    if cleaned.startswith('+'):
        return cleaned
    if len(cleaned) == 9:
        return '+998' + cleaned
    if len(cleaned) == 12 and cleaned.startswith('998'):
        return '+' + cleaned
    return cleaned


class Teacher(models.Model):
    user = models.OneToOneField(CustomUser, on_delete=models.CASCADE, related_name='teacher_profile')
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='teachers',
        verbose_name="Filial",
    )
    first_name = models.CharField(max_length=100, validators=[validate_latin_only])
    last_name = models.CharField(max_length=100, validators=[validate_latin_only])
    phone = models.CharField(max_length=20, blank=True, null=True)
    generated_login = models.CharField(max_length=50)
    generated_password = models.CharField(max_length=50)
    can_edit_students = models.BooleanField(default=False, help_text="O'qituvchiga o'quvchilarni tahrirlash ruxsati")
    photo = models.ImageField(upload_to='staff_photos/', blank=True, null=True, help_text="Face ID yuz rasmi")
    face_embedding = models.TextField(blank=True, default='', help_text="AI Yuz biometrik vektori (JSON)")
    monthly_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Oylik maosh stavkasi (so'm)")
    late_fine_rate = models.DecimalField(max_digits=5, decimal_places=2, default=2.0, help_text="Kechikish jarima foizi (%)")
    work_start_time = models.TimeField(default="08:00", help_text="Ish/Dars boshlanish vaqti")
    work_end_time = models.TimeField(default="18:00", help_text="Ish/Dars tugash vaqti")
    is_active = models.BooleanField(default=True)

    @property
    def phone_tel(self):
        """tel: protokoli uchun tozalangan telefon raqami."""
        return format_phone_tel(self.phone)

    @property
    def has_face_embedding(self):
        return bool(self.face_embedding and len(self.face_embedding) > 10)

    @property
    def can_edit(self):
        return bool(self.can_edit_students)

    @can_edit.setter
    def can_edit(self, value):
        self.can_edit_students = bool(value)

    @property
    def role_title(self):
        return "O'qituvchi"

    def get_schedule_for_weekday(self, weekday: int):
        """Hafta kuni (0=Du, ..., 6=Yak) bo'yicha jadval yozuvini oladi."""
        return self.schedules.filter(weekday=weekday).first()

    def get_schedule_for_date(self, target_date=None):
        """
        Berilgan sana (target_date, default: bugun) uchun o'qituvchining kunlik ish grafigini qaytaradi.
        Agar maxsus kiritilgan TeacherSchedule bo'lsa uni oladi, aks holda standart vaqtlar fallback bo'ladi.
        """
        if target_date is None:
            target_date = date.today()
        weekday = target_date.weekday()
        sched = self.schedules.filter(weekday=weekday).first()
        if sched:
            return {
                'work_start_time': sched.work_start_time,
                'work_end_time': sched.work_end_time,
                'is_working_day': sched.is_working_day,
                'is_custom': True,
                'schedule_obj': sched,
                'note': sched.note,
                'weekday': weekday,
                'weekday_name': sched.get_weekday_display(),
            }
        return {
            'work_start_time': self.work_start_time or time(8, 0),
            'work_end_time': self.work_end_time or time(18, 0),
            'is_working_day': True,
            'is_custom': False,
            'schedule_obj': None,
            'note': '',
            'weekday': weekday,
            'weekday_name': ['Dushanba', 'Seshanba', 'Chorshanba', 'Payshanba', 'Juma', 'Shanba', 'Yakshanba'][weekday],
        }

    @property
    def today_schedule(self):
        """Bugungi kunlik grafik ma'lumotlari."""
        return self.get_schedule_for_date(date.today())

    def get_full_weekly_schedule(self):
        """Haftaning 7 kuni (0..6) bo'yicha to'liq grafik holatini qaytaradi."""
        existing = {s.weekday: s for s in self.schedules.all()}
        weekly = []
        weekday_names = [
            (0, 'Dushanba'),
            (1, 'Seshanba'),
            (2, 'Chorshanba'),
            (3, 'Payshanba'),
            (4, 'Juma'),
            (5, 'Shanba'),
            (6, 'Yakshanba'),
        ]
        for w_idx, w_name in weekday_names:
            s_obj = existing.get(w_idx)
            weekly.append({
                'weekday': w_idx,
                'weekday_name': w_name,
                'is_working_day': s_obj.is_working_day if s_obj else (w_idx != 6),
                'work_start_time': s_obj.work_start_time if s_obj else (self.work_start_time or time(8, 0)),
                'work_end_time': s_obj.work_end_time if s_obj else (self.work_end_time or time(18, 0)),
                'note': s_obj.note if s_obj else '',
                'has_record': bool(s_obj),
                'schedule_id': s_obj.id if s_obj else None,
            })
        return weekly

    def get_monthly_attendance_summary(self, year: int, month: int) -> dict:
        """O'qituvchining barcha guruhlari bo'yicha oylik davomat statistikasini qaytaradi."""
        from core.attendance_service import calculate_teacher_monthly_attendance
        return calculate_teacher_monthly_attendance(self, year, month)

    def get_monthly_attendance_percentage(self, year: int, month: int) -> float:
        """O'qituvchining barcha guruhlari bo'yicha umumiy davomat foizini qaytaradi."""
        return self.get_monthly_attendance_summary(year, month)['overall_percentage']

    def get_monthly_attendance_kpi(self, year: int, month: int) -> dict:
        """O'qituvchining oylik davomat KPI ko'rsatkichlari va tavsiya etilgan bonusini qaytaradi."""
        from core.attendance_service import evaluate_teacher_attendance_kpi
        return evaluate_teacher_attendance_kpi(self, year, month)

    def save(self, *args, **kwargs):
        if not self.branch_id and self.pk is None and self.user_id and getattr(self.user, 'branch_id', None):
            self.branch_id = self.user.branch_id
        super().save(*args, **kwargs)
        if self.user_id and getattr(self.user, 'branch_id', None) != self.branch_id:
            CustomUser.objects.filter(pk=self.user_id).update(branch_id=self.branch_id)
            self.user.branch_id = self.branch_id

    def __str__(self):
        return f"{self.first_name} {self.last_name}"


class TeacherSchedule(models.Model):
    WEEKDAY_CHOICES = (
        (0, 'Dushanba'),
        (1, 'Seshanba'),
        (2, 'Chorshanba'),
        (3, 'Payshanba'),
        (4, 'Juma'),
        (5, 'Shanba'),
        (6, 'Yakshanba'),
    )

    teacher = models.ForeignKey(Teacher, on_delete=models.CASCADE, related_name='schedules', verbose_name="O'qituvchi")
    weekday = models.IntegerField(choices=WEEKDAY_CHOICES, verbose_name="Hafta kuni")
    work_start_time = models.TimeField(default="08:00", verbose_name="Ish boshlanishi (Kelish)")
    work_end_time = models.TimeField(default="18:00", verbose_name="Ish tugashi (Ketish)")
    is_working_day = models.BooleanField(default=True, verbose_name="Ish kuni (Faol)")
    note = models.CharField(max_length=200, blank=True, default='', verbose_name="Izoh (Guruhlar/Darslar)")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('teacher', 'weekday')
        ordering = ['weekday']
        verbose_name = "O'qituvchi ish grafigi"
        verbose_name_plural = "O'qituvchilar ish grafiklari"

    def __str__(self):
        status = f"{self.work_start_time.strftime('%H:%M')} - {self.work_end_time.strftime('%H:%M')}" if self.is_working_day else "Dam olish kuni"
        return f"{self.teacher.first_name} {self.teacher.last_name} | {self.get_weekday_display()}: {status}"

class Manager(models.Model):
    user = models.OneToOneField(CustomUser, on_delete=models.CASCADE, related_name='manager_profile')
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='managers',
        verbose_name="Filial",
    )
    first_name = models.CharField(max_length=100, validators=[validate_latin_only])
    last_name = models.CharField(max_length=100, validators=[validate_latin_only])
    phone = models.CharField(max_length=20, blank=True, null=True)
    generated_login = models.CharField(max_length=50)
    generated_password = models.CharField(max_length=50)
    photo = models.ImageField(upload_to='staff_photos/', blank=True, null=True, help_text="Face ID yuz rasmi")
    face_embedding = models.TextField(blank=True, default='', help_text="AI Yuz biometrik vektori (JSON)")
    monthly_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Oylik maosh stavkasi (so'm)")
    late_fine_rate = models.DecimalField(max_digits=5, decimal_places=2, default=2.0, help_text="Kechikish jarima foizi (%)")
    work_start_time = models.TimeField(default="08:00", help_text="Ish boshlanish vaqti")
    work_end_time = models.TimeField(default="18:00", help_text="Ish tugash vaqti")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def phone_tel(self):
        """tel: protokoli uchun tozalangan telefon raqami."""
        return format_phone_tel(self.phone)

    @property
    def has_face_embedding(self):
        return bool(self.face_embedding and len(self.face_embedding) > 10)

    @property
    def role_title(self):
        return "Menejer"

    def save(self, *args, **kwargs):
        if not self.branch_id and self.pk is None and self.user_id and getattr(self.user, 'branch_id', None):
            self.branch_id = self.user.branch_id
        super().save(*args, **kwargs)
        if self.user_id and getattr(self.user, 'branch_id', None) != self.branch_id:
            CustomUser.objects.filter(pk=self.user_id).update(branch_id=self.branch_id)
            self.user.branch_id = self.branch_id

    def __str__(self):
        return f"{self.first_name} {self.last_name} (Menejer)"

class FaceIDSettings(models.Model):
    center_name = models.CharField(max_length=150, default="HummoKids Bog'chasi")
    latitude = models.DecimalField(max_digits=12, decimal_places=8, default=41.31108100, help_text="Markaz binosi koordinatasi (Latitude)")
    longitude = models.DecimalField(max_digits=12, decimal_places=8, default=69.24056200, help_text="Markaz binosi koordinatasi (Longitude)")
    allowed_radius_meters = models.IntegerField(default=150, help_text="Ruxsat etilgan masofa chegarasi (metrda)")
    default_work_start_time = models.TimeField(default="08:00", help_text="Standart ish boshlanish vaqti")
    default_work_end_time = models.TimeField(default="18:00", help_text="Standart ish tugash vaqti")
    default_late_fine_rate = models.DecimalField(max_digits=5, decimal_places=2, default=2.0, help_text="Standart kechikish jarima foizi (%)")
    is_geofencing_enabled = models.BooleanField(default=True, help_text="Geolokatsiya chegarasi tekshiruvi yoqilganmi?")
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get_settings(cls):
        obj = cls.objects.first()
        if not obj:
            obj = cls.objects.create()
        return obj

    @property
    def geofence_radius(self):
        """Geofencing ruxsat etilgan masofa radiusi (metrda) alias."""
        return self.allowed_radius_meters

    @geofence_radius.setter
    def geofence_radius(self, value):
        self.allowed_radius_meters = int(value)

    def __str__(self):
        return f"{self.center_name} Face ID ({self.allowed_radius_meters}m)"

class FaceIDLog(models.Model):
    STATUS_CHOICES = (
        ('on_time', "O'z vaqtida"),
        ('late', "Kechikdi"),
        ('excused', "Sababli"),
    )
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='face_logs')
    date = models.DateField(default=date.today)
    check_in_time = models.DateTimeField(null=True, blank=True, help_text="Kelgan vaqti")
    check_out_time = models.DateTimeField(null=True, blank=True, help_text="Ketgan vaqti")
    is_late = models.BooleanField(default=False)
    late_minutes = models.IntegerField(default=0, help_text="Kechikish daqiqalari")
    fine_percent_applied = models.DecimalField(max_digits=5, decimal_places=2, default=0, help_text="Ushlab qolingan jarima foizi")
    fine_amount_deducted = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Ushlab qolingan jarima summasi (so'm)")
    verified_photo = models.ImageField(upload_to='face_scans/', blank=True, null=True, help_text="Scan qilingan rasm")
    latitude = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    longitude = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    distance_meters = models.FloatField(null=True, blank=True, help_text="Markazdan masofasi (metrda)")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='on_time')
    notes = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'date')
        ordering = ['-date', '-check_in_time']

    @property
    def staff_name(self):
        return self.user.staff_full_name

    @property
    def staff_role(self):
        sp = self.user.staff_profile
        if sp and hasattr(sp, 'role_title'):
            return sp.role_title
        if self.user.role == 'manager':
            return "Menejer"
        elif self.user.role == 'teacher':
            return "O'qituvchi"
        return self.user.get_role_display()

    def __str__(self):
        return f"{self.user.username} - {self.date} ({self.get_status_display()})"

class Group(models.Model):
    name = models.CharField(max_length=100, validators=[validate_latin_only]) # e.g., Ingliz tili
    subject = models.CharField(max_length=100, blank=True, default='', validators=[validate_latin_only], help_text="Fan nomi")
    teacher = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, related_name='groups')
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='groups',
        verbose_name="Filial",
    )

    def save(self, *args, **kwargs):
        if not self.branch_id and self.teacher_id and getattr(self.teacher, 'branch_id', None):
            self.branch_id = self.teacher.branch_id
        super().save(*args, **kwargs)

    @property
    def subject_name(self):
        return self.subject.strip() if self.subject and self.subject.strip() else self.name

    def get_monthly_attendance_summary(self, year: int, month: int) -> dict:
        """Guruhning berilgan oy bo'yicha umumiy davomat hisobotini qaytaradi."""
        from core.attendance_service import calculate_group_monthly_attendance
        return calculate_group_monthly_attendance(self, year, month)

    def get_monthly_attendance_percentage(self, year: int, month: int) -> float:
        """Guruhning berilgan oy bo'yicha umumiy davomat foizini (0.0 - 100.0) qaytaradi."""
        return self.get_monthly_attendance_summary(year, month)['percentage']

    def __str__(self):
        return self.name

class TimeSlot(models.Model):
    group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name='time_slots')
    days = models.CharField(max_length=100, default="Dushanba, Chorshanba, Juma", validators=[validate_latin_only])
    start_time = models.TimeField()
    end_time = models.TimeField()

    def __str__(self):
        return f"{self.group.name} | {self.days} | {self.start_time.strftime('%H:%M')} - {self.end_time.strftime('%H:%M')}"

class StudentQuerySet(models.QuerySet):
    """O'quvchilar uchun QuerySet: o'chirishda bazadan butunlay o'chirmasdan Soft Delete bajaradi."""

    def delete(self):
        return self.update(
            is_deleted=True,
            is_active=False,
            deleted_at=timezone.now(),
        )

    def hard_delete(self):
        return super().delete()


class StudentManager(models.Manager):
    """Odatiy so'rovlarda Soft Delete qilinmagan (is_deleted=False) o'quvchilarni qaytaradi."""

    def get_queryset(self):
        return StudentQuerySet(self.model, using=self._db).filter(is_deleted=False)


class Student(models.Model):
    STUDENT_TYPE_PAID = 'paid'
    STUDENT_TYPE_MAHALLA = 'mahalla'
    STUDENT_TYPE_CHOICES = (
        ('paid', "To'lovli"),
        ('mahalla', "Mahalla / Imtiyozli"),
    )

    first_name = models.CharField(max_length=100, validators=[validate_latin_only])
    last_name = models.CharField(max_length=100, validators=[validate_latin_only])
    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    age = models.IntegerField(blank=True, null=True)
    phone_1 = models.CharField(max_length=20)
    phone_2 = models.CharField(max_length=20, blank=True, null=True)
    payment_rate = models.IntegerField(default=0, help_text="Oylik to'lov summasi")
    student_type = models.CharField(
        max_length=20,
        choices=STUDENT_TYPE_CHOICES,
        default='paid',
        verbose_name="O'quvchi turi",
        help_text="To'lovli yoki Mahalla / Imtiyozli",
    )
    time_slot = models.ForeignKey(TimeSlot, on_delete=models.SET_NULL, null=True, related_name='students')
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='students',
        verbose_name="Filial",
    )
    joined_date = models.DateField(default=date.today, help_text="Guruhga qo'shilgan sana")
    is_active = models.BooleanField(default=True)
    is_deleted = models.BooleanField(default=False, db_index=True, help_text="Soft delete holati")
    deleted_at = models.DateTimeField(null=True, blank=True, help_text="Soft delete qilingan vaqt")
    left_date = models.DateField(null=True, blank=True, help_text="Guruhdan o'chirilgan/chiqqan sana")
    is_local = models.BooleanField(default=False, verbose_name="Mahalladan keladigan o'quvchi")
    photo = models.ImageField(upload_to='students/photos/', blank=True, null=True, help_text="O'quvchi rasmi (ixtiyoriy)")

    objects = StudentManager()
    all_objects = StudentQuerySet.as_manager()

    class Meta:
        base_manager_name = 'all_objects'

    def delete(self, using=None, keep_parents=False):
        """O'quvchini bazadan jismonan o'chirmasdan Soft Delete (is_deleted=True, is_active=False) qiladi."""
        self.is_deleted = True
        self.is_active = False
        self.deleted_at = timezone.now()
        update_fields = ['is_deleted', 'is_active', 'deleted_at']
        if not self.left_date:
            self.left_date = date.today()
            update_fields.append('left_date')
        self.save(using=using, update_fields=update_fields)

    def restore(self):
        """Soft Delete qilingan o'quvchini qayta tiklaydi."""
        self.is_deleted = False
        self.is_active = True
        self.deleted_at = None
        self.left_date = None
        self.save(update_fields=['is_deleted', 'is_active', 'deleted_at', 'left_date'])

    @property
    def phone_1_tel(self):
        """tel: protokoli uchun tozalangan 1-telefon raqami."""
        return format_phone_tel(self.phone_1)

    @property
    def phone_2_tel(self):
        """tel: protokoli uchun tozalangan 2-telefon raqami."""
        return format_phone_tel(self.phone_2)

    @property
    def photo_url(self):
        """Xavfsiz photo URL olish (agar rasm yo'q bo'lsa xatolik bermasdan bo'sh satr qaytaradi)."""
        if self.photo:
            try:
                return self.photo.url
            except Exception:
                return ''
        return ''

    @property
    def is_archived(self):
        """Arxivlanganlik holati (is_active=False bo'lsa True)."""
        return not self.is_active

    @is_archived.setter
    def is_archived(self, value):
        self.is_active = not bool(value)

    def get_monthly_attendance_summary(self, year: int, month: int) -> dict:
        """O'quvchining berilgan oy bo'yicha davomat hisobotini qaytaradi."""
        from core.attendance_service import calculate_student_monthly_attendance
        return calculate_student_monthly_attendance(self, year, month)

    def get_monthly_attendance_percentage(self, year: int, month: int) -> float:
        """O'quvchining berilgan oy bo'yicha davomat foizini (0.0 - 100.0) qaytaradi."""
        return self.get_monthly_attendance_summary(year, month)['percentage']

    @property
    def is_mahalla(self):
        """Mahalladan keladigan / imtiyozli o'quvchi belgisi."""
        return self.student_type == self.STUDENT_TYPE_MAHALLA or bool(self.is_local)

    @is_mahalla.setter
    def is_mahalla(self, value):
        self.is_local = bool(value)
        if value:
            self.student_type = self.STUDENT_TYPE_MAHALLA
        elif self.student_type == self.STUDENT_TYPE_MAHALLA:
            self.student_type = self.STUDENT_TYPE_PAID

    @property
    def is_privileged(self):
        """Imtiyozli o'quvchi belgisi (is_mahalla uchun alias)."""
        return self.is_mahalla

    @property
    def is_free(self):
        """Bepul / imtiyozli o'quvchi belgisi."""
        return self.is_mahalla

    @property
    def payment_url(self) -> str:
        """O'quvchining shaxsiy to'lov havolasi."""
        from django.conf import settings
        if not getattr(self, 'uuid', None):
            import uuid
            self.uuid = uuid.uuid4()
            try:
                self.save(update_fields=['uuid'])
            except Exception:
                pass
        base_url = getattr(settings, 'PAYMENT_BASE_URL', 'https://hummokids.uz').rstrip('/')
        return f"{base_url}/pay/{self.uuid}/"

    def save(self, *args, **kwargs):
        # Always synchronize student_type and is_local
        # Agar yangi yaratilayotganda student_type='mahalla' berilgan bo'lsa, is_local ham True bo'lsin.
        # Agar mavjud o'quvchida is_local=False ga o'zgartirilgan bo'lsa (yoki is_local=False bo'lsa-yu student_type hali o'zgarmagan bo'lsa),
        # student_type='paid' ga tushsin.
        if self.pk is None:
            # Yangi ob'yekt yaratilishida
            if self.student_type == self.STUDENT_TYPE_MAHALLA:
                self.is_local = True
            elif self.is_local:
                self.student_type = self.STUDENT_TYPE_MAHALLA
            elif not self.student_type:
                self.student_type = self.STUDENT_TYPE_PAID
        else:
            # Mavjud ob'yekt saqlanayotganda
            if not self.is_local and self.student_type == self.STUDENT_TYPE_MAHALLA:
                self.student_type = self.STUDENT_TYPE_PAID
            elif self.is_local:
                self.student_type = self.STUDENT_TYPE_MAHALLA
            elif self.student_type == self.STUDENT_TYPE_MAHALLA:
                self.is_local = True
            elif not self.student_type:
                self.student_type = self.STUDENT_TYPE_PAID

        # Filialni guruhdan (time_slot.group.branch) avtomatik sinxronizatsiya qilish
        if self.time_slot_id:
            ts = getattr(self, 'time_slot', None)
            grp = getattr(ts, 'group', None) if ts else None
            if grp and grp.branch_id:
                self.branch_id = grp.branch_id

        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            update_fields_set = set(update_fields)
            if 'is_local' in update_fields_set or 'student_type' in update_fields_set:
                update_fields_set.add('is_local')
                update_fields_set.add('student_type')
            if 'time_slot' in update_fields_set or 'time_slot_id' in update_fields_set:
                update_fields_set.add('branch')
            kwargs['update_fields'] = list(update_fields_set)

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.first_name} {self.last_name}"

class Attendance(models.Model):
    STATUS_CHOICES = (
        ('present', 'Keldi (+)'),
        ('absent', 'Kelmadi (-)'),
    )
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='attendances')
    date = models.DateField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES)

    class Meta:
        unique_together = ('student', 'date')

    def clean(self):
        super().clean()
        if self.date:
            today = timezone.now().date()
            if self.date != today:
                raise ValidationError("Yo'qlama faqat joriy kun (bugun) uchun kiritilishi mumkin!")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.student} - {self.date} - {self.status}"

class DeletedStudent(models.Model):
    # Old text fields (kept for backwards compatibility or simple display)
    student_name = models.CharField(max_length=200)
    phones = models.CharField(max_length=100)
    group = models.ForeignKey('Group', on_delete=models.SET_NULL, null=True, blank=True, related_name='deleted_students', verbose_name="Guruh")
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='deleted_students',
        verbose_name="Filial",
    )
    group_name = models.CharField(max_length=100)
    reason = models.TextField(blank=True, default='')
    deleted_at = models.DateTimeField(auto_now_add=True)

    # New fields to allow restoration
    first_name = models.CharField(max_length=100, blank=True, null=True)
    last_name = models.CharField(max_length=100, blank=True, null=True)
    age = models.IntegerField(blank=True, null=True)
    phone_1 = models.CharField(max_length=20, blank=True, null=True)
    phone_2 = models.CharField(max_length=20, blank=True, null=True)
    time_slot_id = models.IntegerField(blank=True, null=True)
    student_id = models.IntegerField(blank=True, null=True, help_text="Asosiy Student ID si")

    @property
    def phone_1_tel(self):
        """tel: havolasi uchun tozalangan 1-telefon raqami."""
        return format_phone_tel(self.phone_1 or self.phones)

    @property
    def phone_2_tel(self):
        """tel: havolasi uchun tozalangan 2-telefon raqami."""
        return format_phone_tel(self.phone_2)

    def save(self, *args, **kwargs):
        if not self.branch_id and self.group_id and getattr(self.group, 'branch_id', None):
            self.branch_id = self.group.branch_id
        super().save(*args, **kwargs)

    def __str__(self):
        return self.student_name


class TemporaryStudent(models.Model):
    """Vaqtinchalik ro'yxatga olingan o'quvchilar — hali guruhga biriktirilmagan."""
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='temp_students',
        verbose_name="Filial",
    )
    first_name = models.CharField(max_length=100, validators=[validate_latin_only])
    last_name = models.CharField(max_length=100, validators=[validate_latin_only])
    phone_1 = models.CharField(max_length=20)
    phone_2 = models.CharField(max_length=20, blank=True, default='')
    subject = models.CharField(max_length=100, help_text="Qaysi fan / kurs", validators=[validate_latin_only])
    preferred_time = models.CharField(max_length=100, blank=True, default='', help_text="Qaysi soatga kelgan", validators=[validate_latin_only])
    notes = models.TextField(blank=True, default='', validators=[validate_latin_only])
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def phone_1_tel(self):
        """tel: havolasi uchun tozalangan 1-telefon raqami."""
        return format_phone_tel(self.phone_1)

    @property
    def phone_2_tel(self):
        """tel: havolasi uchun tozalangan 2-telefon raqami."""
        return format_phone_tel(self.phone_2)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.first_name} {self.last_name} — {self.subject}"


class MonthlyPayment(models.Model):
    """O'quvchining ma'lum bir oy uchun to'lov ma'lumoti"""
    STATUS_CHOICES = (
        ('paid', "To'langan"),
        ('partial', "Qisman to'langan"),
        ('unpaid', "To'lanmagan"),
    )
    PAYMENT_TYPE_CHOICES = (
        ('cash', 'Naqd pul (Cash)'),
        ('payme', 'Payme'),
        ('click', 'Click'),
        ('terminal', 'Terminal / Plastik karta'),
    )
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='monthly_payments')
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='monthly_payments',
        verbose_name="Filial",
    )
    month = models.CharField(max_length=7, help_text="Yil va Oy. Masalan: 2026-09")
    amount_paid = models.CharField(max_length=100, default='', help_text="To'lov summasi yoki izoh")
    payment_type = models.CharField(
        max_length=20,
        choices=PAYMENT_TYPE_CHOICES,
        default='cash',
        verbose_name="To'lov turi",
        help_text="To'lov usuli (Naqd, Payme, Click, Terminal)"
    )
    payment_date = models.DateField(null=True, blank=True, help_text="To'lov qilingan sana")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='paid')
    notes = models.CharField(max_length=255, blank=True, default='', help_text="Izoh yoki to'lov turi")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('student', 'month')

    def save(self, *args, **kwargs):
        # Filialni o'quvchidan (yoki guruhidan) avtomatik sinxronizatsiya qilish
        if self.student_id:
            st = getattr(self, 'student', None)
            if st:
                target_branch_id = st.branch_id
                if not target_branch_id and st.time_slot_id and getattr(st.time_slot, 'group', None):
                    target_branch_id = st.time_slot.group.branch_id
                if target_branch_id:
                    self.branch_id = target_branch_id
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and self.branch_id:
            uf = set(update_fields)
            if 'student' in uf or 'student_id' in uf:
                uf.add('branch')
                kwargs['update_fields'] = list(uf)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.student} - {self.month} ({self.amount_paid})"


class PaymentRequest(models.Model):
    """
    Onlayn to'lov so'rovi va unikal to'lov havolasi modeli:
    Har bir havola (/pay/<uuid>/) unikal UUIDField ga ega, taxmin qilib bo'lmaydi (guess-resistant),
    va faqat o'sha o'quvchi/oy bo'yicha ma'lumotlarni ko'rsatadi.
    Ota-ona kiritgan summa, to'lov usuli va Telegram chek yuborish bosqichlari monitoring qilinadi.
    """
    STATUS_CHOICES = (
        ('pending', "Kutilmoqda"),
        ('awaiting_receipt', "Chek kutilmoqda"),
        ('submitted', "To'lov topshirildi"),
        ('confirmed', "Tasdiqlandi"),
        ('rejected', "Rad etildi"),
    )
    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='payment_requests')
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='payment_requests',
        verbose_name="Filial",
    )
    group = models.ForeignKey(
        Group,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payment_requests',
        verbose_name="Guruh / Kurs",
    )
    month = models.CharField(max_length=7, help_text="Yil va Oy (YYYY-MM). Masalan: 2026-11")
    amount = models.IntegerField(default=0, help_text="Kutilayotgan yoki kurs oylik to'lovi (so'm)")
    submitted_amount = models.IntegerField(
        default=0,
        verbose_name="Kiritilgan to'lov summasi (so'm)",
        help_text="Ota-ona tomonidan kiritilgan summa",
    )
    amount_paid = models.IntegerField(default=0, help_text="Ota-ona tomonidan kiritilgan/to'langan summa (so'm)")
    payment_type = models.CharField(
        max_length=20,
        choices=MonthlyPayment.PAYMENT_TYPE_CHOICES,
        default='click',
        verbose_name="To'lov turi",
    )
    status = models.CharField(
        max_length=25,
        choices=STATUS_CHOICES,
        default='pending',
        db_index=True,
        verbose_name="Holati",
    )
    parent_phone = models.CharField(max_length=25, blank=True, default='', verbose_name="Ota-ona telefoni")
    receipt_note = models.CharField(max_length=255, blank=True, default='', help_text="To'lov yoki chek bo'yicha izoh")
    submitted_at = models.DateTimeField(null=True, blank=True, help_text="To'lov topshirilgan vaqt")
    confirmed_at = models.DateTimeField(null=True, blank=True, help_text="Tasdiqlangan vaqt")
    confirmed_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='confirmed_payment_requests',
        verbose_name="Tasdiqlovchi xodim",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "To'lov so'rovi (Onlayn)"
        verbose_name_plural = "To'lov so'rovlari (Onlayn)"

    def __str__(self):
        paid_val = self.submitted_amount or self.amount_paid or self.amount
        return f"{self.student} — {self.month} ({paid_val} so'm) [{self.get_status_display()}]"

    def save(self, *args, **kwargs):
        # Guruhni o'quvchi ma'lumotlaridan avtomatik to'ldirish
        if not self.group and self.student and self.student.time_slot and self.student.time_slot.group:
            self.group = self.student.time_slot.group

        # Filialni o'quvchi yoki guruhdan avtomatik sinxronizatsiya qilish
        target_branch_id = None
        if self.student_id and getattr(self, 'student', None):
            target_branch_id = self.student.branch_id
            if not target_branch_id and self.student.time_slot_id and getattr(self.student.time_slot, 'group', None):
                target_branch_id = self.student.time_slot.group.branch_id
        if not target_branch_id and self.group_id and getattr(self, 'group', None):
            target_branch_id = self.group.branch_id
        if target_branch_id:
            self.branch_id = target_branch_id

        # submitted_amount va amount_paid ni sinxronlashtirish
        if self.submitted_amount and not self.amount_paid:
            self.amount_paid = self.submitted_amount
        elif self.amount_paid and not self.submitted_amount:
            self.submitted_amount = self.amount_paid

        super().save(*args, **kwargs)

    @property
    def payment_url(self) -> str:
        """Ushbu so'rov uchun unikal shaxsiy to'lov havolasi."""
        from django.conf import settings
        base_url = getattr(settings, 'PAYMENT_BASE_URL', 'https://hummokids.uz').rstrip('/')
        return f"{base_url}/pay/{self.uuid}/"

    @classmethod
    def get_or_create_for_student(cls, student, month_str=None, amount=None):
        """O'quvchi va oy bo'yicha PaymentRequest oladi yoki yangi yaratadi."""
        if not month_str:
            month_str = timezone.now().strftime('%Y-%m')
        rate = amount if amount is not None else (student.payment_rate or 0)
        phone = student.phone_1 or student.phone_2 or ''
        grp = student.time_slot.group if (student.time_slot and student.time_slot.group) else None

        obj = cls.objects.filter(student=student, month=month_str).first()
        br = student.branch or (grp.branch if grp else None)
        if not obj:
            obj = cls.objects.create(
                student=student,
                branch=br,
                group=grp,
                month=month_str,
                amount=rate,
                parent_phone=phone,
                status='pending',
            )
        else:
            changed_fields = []
            if not obj.group and grp:
                obj.group = grp
                changed_fields.append('group')
            if not obj.branch_id and br:
                obj.branch = br
                changed_fields.append('branch')
            if changed_fields:
                obj.save(update_fields=changed_fields)
        return obj

class Message(models.Model):
    sender = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='sent_messages')
    receiver = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='received_messages')
    content = models.TextField()
    timestamp = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)

    class Meta:
        ordering = ['timestamp']

    def __str__(self):
        return f"From {self.sender} to {self.receiver} at {self.timestamp.strftime('%Y-%m-%d %H:%M')}"


class StaffBonus(models.Model):
    """Direktor / Admin tomonidan xodimga berilgan qo'shimcha bonuslar (erta kelganlik yoki faollik uchun)."""
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='bonuses')
    month = models.CharField(max_length=7, help_text="Yil va Oy (YYYY-MM)")
    date = models.DateField(default=date.today)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Bonus summasi (so'm)")
    reason = models.CharField(max_length=255, default="Erta kelganlik / Faollik uchun bonus")
    created_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='given_bonuses')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f"{self.user.username} - {self.month}: +{self.amount} so'm ({self.reason})"


class AdvanceRequest(models.Model):
    """Xodimlar tomonidan oylikdan avans so'rash moduli."""
    STATUS_CHOICES = (
        ('pending', "Kutilmoqda"),
        ('approved', "Tasdiqlandi"),
        ('rejected', "Rad etildi"),
    )
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='advance_requests')
    amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="So'ralgan avans summasi (so'm)")
    reason = models.TextField(blank=True, default='', help_text="Avans so'rash sababi")
    month = models.CharField(max_length=7, help_text="Qaysi oy maoshidan ushlab qolinadi (YYYY-MM)")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    admin_comment = models.TextField(blank=True, default='', help_text="Direktor yoki Menejer izohi")
    reviewed_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_advances')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.user.username} - {self.month}: {self.amount:,.0f} so'm ({self.get_status_display()})"


class AuditLog(models.Model):
    """
    Tizim Tarixi (Audit Log):
    - Face ID keldi-ketdi
    - Bolalar davomati
    - Ushlab qolingan shtraflar
    - Berilgan bonuslar
    - Xodim avanslari
    - Qilingan to'lovlar
    - Tizim boshqaruvi harakatlari
    """
    ACTION_CHOICES = (
        ('face_id', 'Face ID Keldi-Ketdi'),
        ('attendance', 'Bolalar Davomati'),
        ('fine', 'Ushlab qolingan Shtraf'),
        ('bonus', 'Berilgan Bonus'),
        ('advance', 'Xodim Avansi'),
        ('payment', "Qilingan To'lov"),
        ('exemption', 'Sababli Kelmaslik / Istisno'),
        ('system', 'Tizim Boshqaruvi'),
    )
    action_type = models.CharField(max_length=30, choices=ACTION_CHOICES)
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='audit_logs',
        verbose_name="Filial",
    )
    actor = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='audit_actions')
    actor_name = models.CharField(max_length=150, blank=True, default='')
    title = models.CharField(max_length=255)
    details = models.TextField(blank=True, default='')
    ip_address = models.CharField(max_length=50, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.branch_id and self.actor_id and getattr(self, 'actor', None):
            eff_b = self.actor.effective_branch
            if eff_b:
                self.branch_id = eff_b.id
        super().save(*args, **kwargs)

    def __str__(self):
        return f"[{self.get_action_type_display()}] {self.title} ({self.created_at.strftime('%Y-%m-%d %H:%M')})"


class StaffAbsenceExemption(models.Model):
    """
    Xodimlar uchun sababli kelmaslik (Face ID ni vaqtincha o'chirish / Istisno qilish) modeli.
    Xodim ma'lum bir sana sababli kelmaganda Face ID tekshiruvi istisno qilinadi,
    jarima hisoblanmaydi va FaceIDLog statusi 'excused' qilib belgilanadi.
    """
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='absence_exemptions', verbose_name="Xodim")
    date = models.DateField(default=date.today, verbose_name="Kelmagan sana")
    reason = models.TextField(verbose_name="Kelmaslik sababi", help_text="Masalan: Kasallik, xizmat safari, ruxsat")
    created_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_exemptions', verbose_name="Kiritgan foydalanuvchi")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'date')
        ordering = ['-date', '-created_at']

    def __str__(self):
        staff_name = self.user.staff_full_name if hasattr(self.user, 'staff_full_name') else self.user.username
        return f"{staff_name} - {self.date} ({self.reason[:30]})"


class SMSLog(models.Model):
    """
    Ota-onalarga va o'quvchilarga yuborilgan SMS bildirishnomalar va to'lov eslatmalari jurnali.
    """
    STATUS_CHOICES = (
        ('sent', 'Yuborildi'),
        ('failed', 'Xatolik'),
        ('mock', 'Test (Simulyatsiya)'),
    )
    student = models.ForeignKey(Student, on_delete=models.SET_NULL, null=True, blank=True, related_name='sms_logs')
    phone = models.CharField(max_length=20)
    message = models.TextField()
    month = models.CharField(max_length=7, blank=True, default='', help_text="To'lov oyi (YYYY-MM)")
    provider = models.CharField(max_length=50, default='eskiz')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='sent')
    response_data = models.TextField(blank=True, default='')
    sent_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"SMS to {self.phone} [{self.status}] on {self.created_at.strftime('%Y-%m-%d %H:%M')}"


class SystemSettings(models.Model):
    allow_past_attendance = models.BooleanField(
        default=True,
        verbose_name="O'tgan sanalar davomatini kiritish/tahrirlashga ruxsat",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Tizim sozlamasi"
        verbose_name_plural = "Tizim sozlamalari"

    def __str__(self):
        return f"Tizim sozlamalari (O'tgan davomat: {'Ruxsat' if self.allow_past_attendance else 'Taqiqlangan'})"

    @classmethod
    def get_settings(cls):
        obj, _ = cls.objects.get_or_create(id=1, defaults={'allow_past_attendance': True})
        return obj


class DebtorCallLog(models.Model):
    """
    Call Center / Qarzdorlar bilan ishlash moduli:
    Har bir qarzdor o'quvchining joriy oy bo'yicha qo'ng'iroq holatini saqlash.
    Moliya va to'lov hisob-kitoblariga mutlaqo daxl qilmaydi.
    """
    STATUS_CHOICES = (
        ('pending', "Kutilmoqda"),
        ('notified', "Xabar qilindi"),
        ('no_answer', "Qayta chaqiruv"),
    )

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='debtor_call_logs', verbose_name="O'quvchi")
    month = models.CharField(max_length=7, help_text="Yil va Oy (YYYY-MM)", db_index=True, verbose_name="Hisob oyi")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name="Qo'ng'iroq holati")
    called_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='debtor_calls', verbose_name="Qo'ng'iroq qilgan xodim")
    called_at = models.DateTimeField(auto_now=True, verbose_name="Oxirgi qo'ng'iroq vaqti")
    note = models.CharField(max_length=255, blank=True, default='', verbose_name="Izoh")

    class Meta:
        unique_together = ('student', 'month')
        ordering = ['-called_at']
        verbose_name = "Qarzdor qo'ng'iroq qaydi"
        verbose_name_plural = "Qarzdorlar qo'ng'iroq qaydlari"

    def __str__(self):
        return f"{self.student} - {self.month} ({self.get_status_display()})"




