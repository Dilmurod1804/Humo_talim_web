from datetime import date, datetime, time, timedelta
from unittest import mock
from django.test import TestCase, override_settings
from django.urls import reverse
from decimal import Decimal
from django.utils import timezone

from .models import (
    AdvanceRequest, Attendance, CustomUser, DeletedStudent, FaceIDLog, Group, Manager, MonthlyPayment,
    StaffAbsenceExemption, Student, Teacher, TeacherSchedule, TimeSlot,
)
from core.face_service import process_face_check_in


class ManagerDashboardAndPermissionsTests(TestCase):
    def setUp(self):
        self.manager_user = CustomUser.objects.create_user(
            username='m_test_101',
            password='ManagerPass123',
            role='manager',
            first_name='Sardor',
            last_name='Menejerov',
        )
        self.manager = Manager.objects.create(
            user=self.manager_user,
            first_name='Sardor',
            last_name='Menejerov',
            phone='+998901234567',
            generated_login='m_test_101',
            generated_password='ManagerPass123',
            monthly_salary=4000000,
        )

        self.teacher_user = CustomUser.objects.create_user(
            username='t_test_202',
            password='TeacherPass123',
            role='teacher',
            first_name='Malika',
            last_name='Oqituvchi',
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Malika',
            last_name='Oqituvchi',
            generated_login='t_test_202',
            generated_password='TeacherPass123',
        )

        self.group = Group.objects.create(
            name='Ingliz tili A1',
            subject='Ingliz tili',
            teacher=self.teacher,
        )
        self.timeslot = TimeSlot.objects.create(
            group=self.group,
            days='Dushanba-Chorshanba-Juma',
            start_time='09:00',
            end_time='11:00',
        )
        self.student = Student.objects.create(
            first_name='Ali',
            last_name='Valiyev',
            phone_1='+998901112233',
            time_slot=self.group.time_slots.first(),
            payment_rate=500000,
        )

    def test_manager_login_clears_stale_admin_session_and_redirects_to_manager_dashboard(self):
        session = self.client.session
        session['admin_authenticated'] = True
        session.save()

        response = self.client.post(reverse('manager_login'), {
            'username': 'm_test_101',
            'password': 'ManagerPass123',
        })
        self.assertRedirects(response, reverse('manager_dashboard'))
        self.assertFalse(self.client.session.get('admin_authenticated', False))

    def test_manager_login_page_accessible_when_logged_in_as_other_role(self):
        parent_user = CustomUser.objects.create_user(
            username='p_test',
            password='ParentPass123',
            role='parent',
        )
        self.client.force_login(parent_user)
        response = self.client.get(reverse('manager_login'))
        self.assertEqual(response.status_code, 200)

    def test_manager_dashboard_and_all_linked_buttons_return_200(self):
        self.client.force_login(self.manager_user)

        urls_to_check = [
            reverse('manager_dashboard'),
            reverse('admin_dashboard'),
            reverse('admin_payments_all'),
            reverse('admin_group_payments', args=[self.group.id]),
            reverse('admin_group_create'),
            reverse('admin_group_detail', args=[self.group.id]),
            reverse('admin_student_create', args=[self.timeslot.id]),
            reverse('admin_student_edit', args=[self.student.id]),
            reverse('admin_temp_students'),
            reverse('admin_deleted_students'),
            reverse('admin_advance_list'),
            reverse('staff_my_face_logs'),
            reverse('face_id_check_in'),
        ]

        for url in urls_to_check:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(
                    resp.status_code,
                    200,
                    f"Expected 200 OK for manager on {url}, got {resp.status_code} (redirect to {getattr(resp, 'url', None)})",
                )

    def test_manager_can_save_and_delete_student_payment(self):
        self.client.force_login(self.manager_user)

        # Check Save button is rendered for Manager on payments page
        page_resp = self.client.get(reverse('admin_payments_all'))
        self.assertContains(page_resp, 'Saqlash')

        # Save payment via AJAX
        save_resp = self.client.post(
            reverse('admin_payment_save'),
            {
                'student_id': self.student.id,
                'month': '2026-11',
                'amount': '500000',
                'payment_type': 'cash',
                'ajax': '1',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(save_resp.status_code, 200)
        data = save_resp.json()
        self.assertEqual(data['status'], 'success')
        payment_id = data['payment_id']
        self.assertTrue(MonthlyPayment.objects.filter(id=payment_id).exists())

        # Delete payment via GET link (as used in template)
        del_resp = self.client.get(reverse('admin_payment_delete', args=[payment_id]))
        self.assertEqual(del_resp.status_code, 302)
        self.assertFalse(MonthlyPayment.objects.filter(id=payment_id).exists())

    def test_manager_can_request_and_review_advance(self):
        self.client.force_login(self.manager_user)

        req_resp = self.client.post(
            reverse('staff_advance_request'),
            {
                'amount': '250000',
                'month': '2026-11',
                'reason': 'Shaxsiy ehtiyoj',
            },
            HTTP_REFERER=reverse('manager_dashboard'),
        )
        self.assertEqual(req_resp.status_code, 302)
        adv = AdvanceRequest.objects.filter(user=self.manager_user).first()
        self.assertIsNotNone(adv)
        self.assertEqual(adv.status, 'pending')

        approve_resp = self.client.post(
            reverse('admin_advance_action', args=[adv.id]),
            {
                'action': 'approve',
                'admin_comment': 'Tasdiqlandi',
            },
        )
        self.assertRedirects(approve_resp, reverse('admin_advance_list'))
        adv.refresh_from_db()
        self.assertEqual(adv.status, 'approved')


class FaceIDCheckInCheckOutTests(TestCase):
    """Face ID API: action='checkin' -> check_in_time, action='checkout' -> check_out_time."""

    def setUp(self):
        from .models import FaceIDLog  # noqa: F401
        self.user = CustomUser.objects.create_user(username='m_face_1', password='Pass12345', role='manager')
        self.manager = Manager.objects.create(
            user=self.user, first_name='Face', last_name='Test',
            generated_login='m_face_1', generated_password='Pass12345', monthly_salary=3000000,
        )
        self.url = reverse('face_id_verify_api')
        self.descriptor = [0.01] * 128

    def _post(self, action=None):
        import json
        from unittest.mock import patch
        payload = {'descriptor': self.descriptor, 'is_kiosk': '1'}
        if action:
            payload['action'] = action
        with patch('core.face_id_views.match_staff_by_face', return_value=(None, self.manager, 97.0, None)):
            resp = self.client.post(self.url, data=json.dumps(payload), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def _today_log(self):
        from django.utils import timezone
        from .models import FaceIDLog
        return FaceIDLog.objects.filter(user=self.user, date=timezone.localdate()).first()

    def test_checkout_without_checkin_is_rejected(self):
        data = self._post('checkout')
        self.assertFalse(data['success'])
        self.assertEqual(data['error_type'], 'no_check_in')
        self.assertIsNone(self._today_log())

    def test_checkin_then_checkout_flow(self):
        data = self._post('checkin')
        self.assertTrue(data['success'])
        self.assertEqual(data['action_type'], 'kelish')
        log = self._today_log()
        self.assertIsNotNone(log.check_in_time)
        self.assertIsNone(log.check_out_time)

        # "Keldim" rejimida qayta skan — ketish deb yozilmasligi kerak
        data = self._post('checkin')
        self.assertTrue(data['success'])
        self.assertEqual(data['action_type'], 'already_checked_in')
        self.assertIsNone(self._today_log().check_out_time)

        # "Ketdim" — check_out_time yoziladi
        data = self._post('checkout')
        self.assertTrue(data['success'])
        self.assertEqual(data['action_type'], 'ketish')
        self.assertIsNotNone(data['check_out_time'])
        log = self._today_log()
        self.assertIsNotNone(log.check_out_time)

        # Darhol takroriy "Ketdim" — dublikat sifatida qaytadi
        data = self._post('checkout')
        self.assertEqual(data['action_type'], 'already_checked_out')

    def test_legacy_mode_without_action_still_records_check_in(self):
        data = self._post()
        self.assertTrue(data['success'])
        self.assertEqual(data['action_type'], 'kelish')
        self.assertIsNotNone(self._today_log().check_in_time)


class TeacherStudentDeletePermissionsTests(TestCase):
    """O'qituvchilar paneli va backend'da o'quvchini o'chirish taqiqlanganligini tekshirish."""

    def setUp(self):
        self.teacher_user = CustomUser.objects.create_user(
            username='t_math_teacher',
            password='TeacherPass123',
            role='teacher',
            first_name='Zuhra',
            last_name='Karimova',
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Zuhra',
            last_name='Karimova',
            generated_login='t_math_teacher',
            generated_password='TeacherPass123',
        )
        self.manager_user = CustomUser.objects.create_user(
            username='m_office_manager',
            password='ManagerPass123',
            role='manager',
            first_name='Jasur',
            last_name='Rahimov',
        )
        self.manager = Manager.objects.create(
            user=self.manager_user,
            first_name='Jasur',
            last_name='Rahimov',
            generated_login='m_office_manager',
            generated_password='ManagerPass123',
        )
        self.group = Group.objects.create(
            name='Matematika 5-sinf',
            subject='Matematika',
            teacher=self.teacher,
        )
        self.timeslot = TimeSlot.objects.create(
            group=self.group,
            days='Seshanba-Payshanba-Shanba',
            start_time='14:00',
            end_time='16:00',
        )
        self.student = Student.objects.create(
            first_name='Davron',
            last_name='Sobirov',
            phone_1='+998909876543',
            time_slot=self.timeslot,
        )

    def test_teacher_dashboard_does_not_contain_delete_button_or_modal(self):
        self.client.force_login(self.teacher_user)
        resp = self.client.get(reverse('teacher_dashboard'))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'btn-trigger-teacher-delete')
        self.assertNotContains(resp, 'teacherDeleteModal')
        self.assertNotContains(resp, "O'quvchini guruhdan chiqarish")

    def test_teacher_cannot_delete_student_via_url(self):
        self.client.force_login(self.teacher_user)
        resp = self.client.post(reverse('teacher_student_delete', args=[self.student.id]), {
            'reason': 'Darsga qatnashmadi',
        })
        self.assertEqual(resp.status_code, 403)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)
        self.assertIsNotNone(self.student.time_slot)

    def test_teacher_cannot_use_admin_delete_student(self):
        self.client.force_login(self.teacher_user)
        resp = self.client.post(reverse('admin_student_delete', args=[self.student.id]), {
            'reason': 'Admin orqali ochirishga urinish',
        })
        # @admin_required dekoratori o'qituvchini teacher_dashboard ga qaytaradi (302)
        self.assertIn(resp.status_code, (302, 403))
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)

    def test_manager_can_delete_student(self):
        self.client.force_login(self.manager_user)
        resp = self.client.post(reverse('admin_student_delete', args=[self.student.id]), {
            'reason': 'Manager tomonidan arxivlandi',
        })
        self.assertEqual(resp.status_code, 302)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertIsNone(self.student.time_slot)


class StaffAbsenceExemptionTests(TestCase):
    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser(
            username='admin_boss',
            password='AdminPass123',
            role='admin',
            first_name='Admin',
            last_name='Boshliq',
        )
        self.manager_user = CustomUser.objects.create_user(
            username='manager_alisher',
            password='ManagerPass123',
            role='manager',
            first_name='Alisher',
            last_name='Menejerov',
        )
        self.manager = Manager.objects.create(
            user=self.manager_user,
            first_name='Alisher',
            last_name='Menejerov',
            generated_login='manager_alisher',
            generated_password='ManagerPass123',
            monthly_salary=5000000,
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='teacher_dilnoza',
            password='TeacherPass123',
            role='teacher',
            first_name='Dilnoza',
            last_name='Ustozova',
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Dilnoza',
            last_name='Ustozova',
            generated_login='teacher_dilnoza',
            generated_password='TeacherPass123',
            monthly_salary=3000000,
            late_fine_rate=2.0,
        )
        self.today = date.today()

    def test_absence_exemption_mandatory_reason_validation(self):
        """Kelmaslik sababi majburiy kiritilishi shart (bo'sh yoki 3 belgidan kam bo'lsa rad etiladi)."""
        self.client.force_login(self.manager_user)

        # 1. Bo'sh sabab bilan yuborish
        resp1 = self.client.post(reverse('admin_absence_exemption_create'), {
            'user_id': self.teacher_user.id,
            'date': self.today.strftime('%Y-%m-%d'),
            'reason': '   ',
        })
        self.assertEqual(resp1.status_code, 302)
        self.assertFalse(StaffAbsenceExemption.objects.filter(user=self.teacher_user, date=self.today).exists())

        # 2. Juda qisqa sabab (<3 belgi) bilan yuborish
        resp2 = self.client.post(reverse('admin_absence_exemption_create'), {
            'user_id': self.teacher_user.id,
            'date': self.today.strftime('%Y-%m-%d'),
            'reason': 'ok',
        })
        self.assertEqual(resp2.status_code, 302)
        self.assertFalse(StaffAbsenceExemption.objects.filter(user=self.teacher_user, date=self.today).exists())

    def test_absence_exemption_creation_success(self):
        """Menejer yoki Admin sabab kiritganda istisno saqlanadi va FaceIDLog excused holatga o'tadi."""
        self.client.force_login(self.manager_user)
        reason_text = "Kasallik varaqasi asosida ruxsat berildi"

        resp = self.client.post(reverse('admin_absence_exemption_create'), {
            'user_id': self.teacher_user.id,
            'date': self.today.strftime('%Y-%m-%d'),
            'reason': reason_text,
        })
        self.assertEqual(resp.status_code, 302)

        # StaffAbsenceExemption tekshirish
        exemption = StaffAbsenceExemption.objects.filter(user=self.teacher_user, date=self.today).first()
        self.assertIsNotNone(exemption)
        self.assertEqual(exemption.reason, reason_text)
        self.assertEqual(exemption.created_by, self.manager_user)

        # FaceIDLog holati tekshirish (jarima 0 bo'lishi shart)
        face_log = FaceIDLog.objects.filter(user=self.teacher_user, date=self.today).first()
        self.assertIsNotNone(face_log)
        self.assertEqual(face_log.status, 'excused')
        self.assertFalse(face_log.is_late)
        self.assertEqual(face_log.late_minutes, 0)
        self.assertEqual(face_log.fine_percent_applied, 0)
        self.assertEqual(face_log.fine_amount_deducted, 0)

    def test_face_check_in_with_active_exemption_protects_staff(self):
        """Istisno qilingan kuni Face ID skaner qilinsa ham xodimga jarima yozilmaydi, excused qaytadi."""
        StaffAbsenceExemption.objects.create(
            user=self.teacher_user,
            date=self.today,
            reason="Xizmat safari (Seminar)",
            created_by=self.admin_user,
        )

        from datetime import time
        # Belgilangan ish vaqti 09:00, xodim 11:30 da kech qolib skan qilsa ham:
        result = process_face_check_in(self.teacher_user, self.today, time(11, 30))

        self.assertTrue(result['success'])
        self.assertTrue(result.get('is_excused'))
        self.assertEqual(result.get('exemption_reason'), "Xizmat safari (Seminar)")
        self.assertFalse(result.get('is_late', False))
        self.assertEqual(result.get('fine_amount', 0), 0)

        log = FaceIDLog.objects.filter(user=self.teacher_user, date=self.today).first()
        self.assertEqual(log.status, 'excused')
        self.assertFalse(log.is_late)
        self.assertEqual(log.fine_amount_deducted, 0)

    def test_delete_absence_exemption(self):
        """Istisnoni bekor qilish muvaffaqiyatli ishlaydi."""
        exemption = StaffAbsenceExemption.objects.create(
            user=self.teacher_user,
            date=self.today,
            reason="Vaqtincha ruxsat",
            created_by=self.manager_user,
        )
        self.client.force_login(self.manager_user)

        resp = self.client.post(reverse('admin_absence_exemption_delete', args=[exemption.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(StaffAbsenceExemption.objects.filter(id=exemption.id).exists())

    def test_teacher_cannot_create_exemption(self):
        """O'qituvchi o'ziga yoki boshqalarga istisno yarata olmaydi."""
        self.client.force_login(self.teacher_user)
        resp = self.client.post(reverse('admin_absence_exemption_create'), {
            'user_id': self.teacher_user.id,
            'date': self.today.strftime('%Y-%m-%d'),
            'reason': "O'zimga o'zim ruxsat berdim",
        })
        self.assertIn(resp.status_code, (302, 403))
        self.assertFalse(StaffAbsenceExemption.objects.filter(user=self.teacher_user, date=self.today).exists())


class StudentJoinedDateScopingTests(TestCase):
    def setUp(self):
        self.manager_user = CustomUser.objects.create_user(
            username='mgr_test',
            password='ManagerPass123',
            role='manager',
            first_name='Menejer',
            last_name='Sinovchi',
        )
        self.manager = Manager.objects.create(
            user=self.manager_user,
            first_name='Menejer',
            last_name='Sinovchi',
            phone='+998901234500',
            generated_login='mgr_test',
            generated_password='ManagerPass123',
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='tch_test',
            password='TeacherPass123',
            role='teacher',
            first_name='Ustoz',
            last_name='Sinovchi',
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Ustoz',
            last_name='Sinovchi',
            generated_login='tch_test',
            generated_password='TeacherPass123',
        )
        self.group = Group.objects.create(
            name='Matematika 1',
            subject='Matematika',
            teacher=self.teacher,
        )
        self.timeslot = TimeSlot.objects.create(
            group=self.group,
            days='Du-Chor-Ju',
            start_time='14:00',
            end_time='16:00',
        )
        # 2026-11-01 da qo'shilgan yangi o'quvchi
        self.new_student = Student.objects.create(
            first_name='Yangi',
            last_name='Oquvchi',
            phone_1='+998909998877',
            time_slot=self.timeslot,
            payment_rate=400000,
            joined_date=date(2026, 11, 1),
        )
        # 2026-09-01 da qo'shilgan eski o'quvchi
        self.old_student = Student.objects.create(
            first_name='Eski',
            last_name='Oquvchi',
            phone_1='+998901110000',
            time_slot=self.timeslot,
            payment_rate=300000,
            joined_date=date(2026, 9, 1),
        )

    def test_new_student_not_visible_in_past_month_payments(self):
        """2026-11 da qo'shilgan o'quvchi 2026-10 (o'tgan oy) to'lovlar jadvaliga kirmasligi lozim."""
        from core.payment_views import _build_payments_data, get_active_students_qs, filter_students_by_payment_status

        qs = get_active_students_qs(group=self.group)
        rows, stats = _build_payments_data(qs, req_month='2026-10')
        student_ids_in_rows = [r['student_id'] for r in rows]

        self.assertIn(self.old_student.id, student_ids_in_rows)
        self.assertNotIn(self.new_student.id, student_ids_in_rows)
        # Statistika faqat eski o'quvchi bo'yicha hisoblanadi (300 000, 400 000 qo'shilmasligi kerak)
        self.assertEqual(stats['total_rate'], 300000)
        self.assertEqual(stats['total_students'], 1)

        # filter_students_by_payment_status ham o'tgan oyni to'g'ri filtrlashi kerak
        unpaid_qs = filter_students_by_payment_status(qs, req_month='2026-10', status_filter='unpaid')
        unpaid_ids = list(unpaid_qs.values_list('id', flat=True))
        self.assertIn(self.old_student.id, unpaid_ids)
        self.assertNotIn(self.new_student.id, unpaid_ids)

    def test_new_student_visible_in_current_and_future_month_payments(self):
        """2026-11 da qo'shilgan o'quvchi 2026-11 (joriy oy) to'lovlar jadvalida ko'rinishi lozim."""
        from core.payment_views import _build_payments_data, get_active_students_qs

        qs = get_active_students_qs(group=self.group)
        rows, stats = _build_payments_data(qs, req_month='2026-11')
        student_ids_in_rows = [r['student_id'] for r in rows]

        self.assertIn(self.old_student.id, student_ids_in_rows)
        self.assertIn(self.new_student.id, student_ids_in_rows)
        self.assertEqual(stats['total_rate'], 700000)
        self.assertEqual(stats['total_students'], 2)

    def test_new_student_not_visible_in_past_month_attendance(self):
        """2026-11 da qo'shilgan o'quvchi 2026-10 davomat jurnali (_student_visible_in_month) da ko'rinmasligi lozim."""
        from core.teacher_views import _student_visible_in_month

        self.assertFalse(_student_visible_in_month(self.new_student, year=2026, month=10))
        self.assertTrue(_student_visible_in_month(self.new_student, year=2026, month=11))
        self.assertTrue(_student_visible_in_month(self.old_student, year=2026, month=10))

    def test_prevent_payment_creation_for_past_months_before_student_joined(self):
        """O'quvchi qo'shilishidan oldingi oylar uchun to'lov kiritishga yo'l qo'yilmaydi."""
        self.client.force_login(self.manager_user)

        resp = self.client.post(
            reverse('admin_payment_save'),
            {
                'student_id': self.new_student.id,
                'month': '2026-10',  # O'quvchi 2026-11 da kelgan
                'amount': '400000',
                'payment_type': 'cash',
                'ajax': '1',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp.status_code, 400)
        data = resp.json()
        self.assertEqual(data['status'], 'error')
        self.assertIn("oldingi oy", data['msg'])
        self.assertFalse(MonthlyPayment.objects.filter(student=self.new_student, month='2026-10').exists())





class GroupArchiveAndStudentIsolationTests(TestCase):
    def setUp(self):
        self.manager_user = CustomUser.objects.create_user(
            username='mgr_arch',
            password='ManagerPass123',
            role='manager',
            first_name='Menejer',
            last_name='Arxiv',
        )
        self.manager = Manager.objects.create(
            user=self.manager_user,
            first_name='Menejer',
            last_name='Arxiv',
            phone='+998901112299',
            generated_login='mgr_arch',
            generated_password='ManagerPass123',
        )

        self.teacher_user = CustomUser.objects.create_user(
            username='tch_arch',
            password='TeacherPass123',
            role='teacher',
            first_name='Zarif',
            last_name='Ustoz',
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Zarif',
            last_name='Ustoz',
            generated_login='tch_arch',
            generated_password='TeacherPass123',
        )

        self.group1 = Group.objects.create(
            name='Fizika Guruh A',
            subject='Fizika',
            teacher=self.teacher,
        )
        self.group2 = Group.objects.create(
            name='Kimyo Guruh B',
            subject='Kimyo',
            teacher=self.teacher,
        )

        self.slot1 = TimeSlot.objects.create(
            group=self.group1,
            days='Du-Chor-Ju',
            start_time='10:00',
            end_time='12:00',
        )
        self.slot2 = TimeSlot.objects.create(
            group=self.group2,
            days='Se-Pay-Sha',
            start_time='14:00',
            end_time='16:00',
        )

        self.student1 = Student.objects.create(
            first_name='Davron',
            last_name='Kimsanov',
            phone_1='+998901234561',
            time_slot=self.slot1,
            payment_rate=450000,
            joined_date=date(2026, 9, 1),
            is_active=True,
        )
        self.student2 = Student.objects.create(
            first_name='Jasur',
            last_name='Rahimov',
            phone_1='+998901234562',
            time_slot=self.slot2,
            payment_rate=500000,
            joined_date=date(2026, 9, 1),
            is_active=True,
        )

    def test_archive_student_stores_group_and_reason_properly(self):
        """O'quvchini arxivlaganda qaysi guruhdan va nima sababdan o'chirilgani aniq saqlanadi."""
        self.client.force_login(self.manager_user)
        resp = self.client.post(
            reverse('admin_student_delete', args=[self.student1.id]),
            {'reason': 'Boshqa shaharga kochib ketdi'},
        )
        self.assertEqual(resp.status_code, 302)

        # Student holati
        self.student1.refresh_from_db()
        self.assertFalse(self.student1.is_active)
        self.assertIsNotNone(self.student1.left_date)
        self.assertIsNone(self.student1.time_slot)

        # DeletedStudent yozuvi
        ds = DeletedStudent.objects.filter(student_id=self.student1.id).first()
        self.assertIsNotNone(ds)
        self.assertEqual(ds.group_id, self.group1.id)
        self.assertEqual(ds.group_name, self.group1.name)
        self.assertEqual(ds.reason, "Boshqa shaharga kochib ketdi")

    def test_archived_student_completely_isolated_from_payments_and_reports(self):
        """Arxivlangan o'quvchi to'lovlar, qarzdorlar va hisobotlarda MUTLAQO ko'rinmaydi."""
        from core.payment_views import get_active_students_qs, _build_payments_data, filter_students_by_payment_status

        # 1-o'quvchini arxivlaymiz
        from core.student_views import _archive_student_record
        _archive_student_record(self.student1, reason="Kursni tugatdi")

        # get_active_students_qs
        active_ids = list(get_active_students_qs().values_list('id', flat=True))
        self.assertNotIn(self.student1.id, active_ids)
        self.assertIn(self.student2.id, active_ids)

        # To'lovlar ro'yxatida ko'rinmaydi
        rows, stats = _build_payments_data(get_active_students_qs(), req_month='2026-11')
        row_student_ids = [r['student_id'] for r in rows]
        self.assertNotIn(self.student1.id, row_student_ids)
        self.assertIn(self.student2.id, row_student_ids)

        # Qarzdorlar ro'yxatiga kirmaydi
        unpaid_qs = filter_students_by_payment_status(get_active_students_qs(), req_month='2026-11', status_filter='unpaid')
        unpaid_ids = list(unpaid_qs.values_list('id', flat=True))
        self.assertNotIn(self.student1.id, unpaid_ids)

    def test_group_archive_pages_for_admin_and_teacher(self):
        """Admin, Menejer va O'qituvchi guruh arxivi sahifasi to'g'ri ishlaydi."""
        from core.student_views import _archive_student_record
        _archive_student_record(self.student1, reason="Vaxti togri kelmadi")
        _archive_student_record(self.student2, reason="Moddiy qiyinchilik")

        # 1. Admin/Menejer guruh arxivi
        self.client.force_login(self.manager_user)
        resp1 = self.client.get(reverse('admin_group_archive', args=[self.group1.id]))
        self.assertEqual(resp1.status_code, 200)
        self.assertContains(resp1, self.student1.first_name)
        self.assertContains(resp1, "Vaxti togri kelmadi")
        # group2 dagi o'quvchi group1 arxivida ko'rinmasligi kerak
        self.assertNotContains(resp1, self.student2.first_name)

        # 2. O'qituvchi guruh arxivi
        self.client.force_login(self.teacher_user)
        t_resp = self.client.get(reverse('teacher_group_archive', args=[self.group1.id]))
        self.assertEqual(t_resp.status_code, 200)
        self.assertContains(t_resp, self.student1.first_name)
        self.assertContains(t_resp, "Vaxti togri kelmadi")
        self.assertNotContains(t_resp, self.student2.first_name)

        # 3. Admin group detail sahifasida inline collapse arxiv mavjudligi
        self.client.force_login(self.manager_user)
        resp_detail = self.client.get(reverse('admin_group_detail', args=[self.group1.id]))
        self.assertEqual(resp_detail.status_code, 200)
        self.assertContains(resp_detail, 'id="groupArchiveCollapse"')
        self.assertContains(resp_detail, self.student1.first_name)
        self.assertContains(resp_detail, "Vaxti togri kelmadi")

        # 4. Teacher dashboardda inline collapse arxiv mavjudligi
        self.client.force_login(self.teacher_user)
        resp_tdash = self.client.get(reverse('teacher_dashboard'))
        self.assertEqual(resp_tdash.status_code, 200)
        self.assertContains(resp_tdash, f'id="teacherGroupArchive{self.group1.id}"')
        self.assertContains(resp_tdash, self.student1.first_name)
        self.assertContains(resp_tdash, "Vaxti togri kelmadi")

    def test_general_archive_filtering_by_group(self):
        """Umumiy arxiv sahifasida guruh bo'yicha filtrlash to'g'ri ishlaydi."""
        from core.student_views import _archive_student_record
        _archive_student_record(self.student1, reason="Sabab 1")
        _archive_student_record(self.student2, reason="Sabab 2")

        self.client.force_login(self.manager_user)
        # Barcha arxiv
        resp_all = self.client.get(reverse('admin_deleted_students'))
        self.assertEqual(resp_all.status_code, 200)
        self.assertContains(resp_all, self.student1.first_name)
        self.assertContains(resp_all, self.student2.first_name)

        # Faqat group1 bo'yicha filter
        resp_g1 = self.client.get(reverse('admin_deleted_students') + f'?group_id={self.group1.id}')
        self.assertEqual(resp_g1.status_code, 200)
        self.assertContains(resp_g1, self.student1.first_name)
        self.assertNotContains(resp_g1, self.student2.first_name)


class TeacherScheduleAndFaceIDTests(TestCase):
    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser(
            username='admin_boss', password='BossPass123', email='boss@humo.uz', role='admin'
        )
        self.manager_user = CustomUser.objects.create_user(
            username='manager_sardor', password='ManagerPass123', role='manager',
            first_name='Sardor', last_name='Menejerov'
        )
        self.manager = Manager.objects.create(
            user=self.manager_user,
            first_name='Sardor',
            last_name='Menejerov',
            generated_login='manager_sardor',
            generated_password='ManagerPass123',
        )

        self.teacher_user = CustomUser.objects.create_user(
            username='teacher_dilshod', password='TeacherPass123', role='teacher',
            first_name='Dilshod', last_name='Karimov'
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Dilshod',
            last_name='Karimov',
            phone='+998901112233',
            generated_login='teacher_dilshod',
            generated_password='TeacherPass123',
            work_start_time=time(8, 0),
            work_end_time=time(17, 0),
            monthly_salary=Decimal('5000000.00'),
            late_fine_rate=Decimal('2.0'),
        )
        self.today = date.today()
        self.weekday = self.today.weekday()

    def test_teacher_schedule_fallback_and_custom(self):
        """Maxsus jadval bo'lmaganda standart vaqt fallback qiladi, kiritilganda esa maxsus jadval ishlaydi."""
        # Fallback holat
        sched_fallback = self.teacher.get_schedule_for_date(self.today)
        self.assertEqual(sched_fallback['work_start_time'], time(8, 0))
        self.assertEqual(sched_fallback['work_end_time'], time(17, 0))
        self.assertTrue(sched_fallback['is_working_day'])
        self.assertFalse(sched_fallback['is_custom'])

        # Maxsus bugungi kun jadvali kiritilganda
        TeacherSchedule.objects.create(
            teacher=self.teacher,
            weekday=self.weekday,
            work_start_time=time(13, 30),
            work_end_time=time(19, 0),
            is_working_day=True,
            note="Kechki smena"
        )
        sched_custom = self.teacher.get_schedule_for_date(self.today)
        self.assertEqual(sched_custom['work_start_time'], time(13, 30))
        self.assertEqual(sched_custom['work_end_time'], time(19, 0))
        self.assertTrue(sched_custom['is_custom'])
        self.assertEqual(sched_custom['note'], "Kechki smena")

    def test_face_id_check_in_uses_weekday_schedule_instead_of_default(self):
        """Standart vaqt 08:00 bo'lsa-da, bugungi grafik 14:00 bo'lsa, 13:50 da kelgan o'qituvchiga jarima yozilmaydi."""
        TeacherSchedule.objects.create(
            teacher=self.teacher,
            weekday=self.weekday,
            work_start_time=time(14, 0),
            work_end_time=time(20, 0),
            is_working_day=True,
        )

        from unittest.mock import patch
        checkin_dt = timezone.make_aware(datetime.combine(self.today, time(13, 50)))

        with patch('django.utils.timezone.localtime', return_value=checkin_dt):
            res = process_face_check_in(
                user=self.teacher_user,
                action='checkin',
                bypass_geo=True,
                pre_verified=True,
            )

        self.assertTrue(res['success'])
        self.assertFalse(res['is_late'])
        self.assertEqual(res['late_minutes'], 0)
        self.assertEqual(res['fine_amount'], 0.0)

        log = FaceIDLog.objects.filter(user=self.teacher_user, date=self.today).first()
        self.assertIsNotNone(log)
        self.assertFalse(log.is_late)
        self.assertEqual(log.late_minutes, 0)
        self.assertEqual(log.status, 'on_time')

    def test_face_id_check_in_within_30_minutes_grace_period_no_penalty(self):
        """O'qituvchi 30 daqiqagacha kechikib kelsa (Grace Period), unga hech qanday jarima hisoblanmaydi (0 jarima)."""
        TeacherSchedule.objects.create(
            teacher=self.teacher,
            weekday=self.weekday,
            work_start_time=time(11, 0),
            work_end_time=time(18, 0),
            is_working_day=True,
        )

        from unittest.mock import patch
        # 11:00 darsga 11:25 da keldi (25 daqiqa kechikish <= 30 daqiqa imtiyoz)
        checkin_dt = timezone.make_aware(datetime.combine(self.today, time(11, 25)))

        with patch('django.utils.timezone.localtime', return_value=checkin_dt):
            res = process_face_check_in(
                user=self.teacher_user,
                action='checkin',
                bypass_geo=True,
                pre_verified=True,
            )

        self.assertTrue(res['success'])
        self.assertFalse(res['is_late'])
        self.assertEqual(res['fine_percent'], 0.0)
        self.assertEqual(res['fine_amount'], 0.0)
        self.assertEqual(res['late_minutes'], 25)

        log = FaceIDLog.objects.filter(user=self.teacher_user, date=self.today).first()
        self.assertFalse(log.is_late)
        self.assertEqual(log.late_minutes, 25)
        self.assertEqual(log.fine_percent_applied, Decimal('0.00'))
        self.assertEqual(log.fine_amount_deducted, Decimal('0.00'))
        self.assertEqual(log.status, 'on_time')
        self.assertIn("imtiyoz doirasida", log.notes)

    def test_face_id_check_in_over_30_minutes_penalty_calculation(self):
        """30 daqiqadan oshgan har bir minut uchun oylikdan 1% jarima ushlab qolinadi (masalan 45 daqiqa = 15%)."""
        from core.face_service import calculate_teacher_penalty
        TeacherSchedule.objects.create(
            teacher=self.teacher,
            weekday=self.weekday,
            work_start_time=time(11, 0),
            work_end_time=time(18, 0),
            is_working_day=True,
        )

        from unittest.mock import patch
        # 11:00 darsga 11:45 da keldi (45 daqiqa kechikish: 45 - 30 = 15 daqiqa x 1% = 15% jarima)
        checkin_dt = timezone.make_aware(datetime.combine(self.today, time(11, 45)))

        with patch('django.utils.timezone.localtime', return_value=checkin_dt):
            res = process_face_check_in(
                user=self.teacher_user,
                action='checkin',
                bypass_geo=True,
                pre_verified=True,
            )

        self.assertTrue(res['success'])
        self.assertTrue(res['is_late'])
        self.assertEqual(res['late_minutes'], 45)
        # 15% jarima: 5,000,000 * 15% = 750,000 so'm
        self.assertEqual(res['fine_percent'], 15.0)
        self.assertEqual(res['fine_amount'], 750000.0)

        log = FaceIDLog.objects.filter(user=self.teacher_user, date=self.today).first()
        self.assertTrue(log.is_late)
        self.assertEqual(log.late_minutes, 45)
        self.assertEqual(log.fine_percent_applied, Decimal('15.00'))
        self.assertEqual(log.fine_amount_deducted, Decimal('750000.00'))
        self.assertEqual(log.status, 'late')

        # Helper funksiyani ham bevosita tekshirish:
        pct, amt, applied = calculate_teacher_penalty(Decimal('5000000'), 30)
        self.assertEqual(pct, Decimal('0.00'))
        self.assertEqual(amt, Decimal('0.00'))
        self.assertFalse(applied)

        pct35, amt35, applied35 = calculate_teacher_penalty(Decimal('5000000'), 35)
        self.assertEqual(pct35, Decimal('5.00'))
        self.assertEqual(amt35, Decimal('250000.00'))
        self.assertTrue(applied35)

    def test_face_id_check_out_early_leave_detection_with_schedule(self):
        """Ketdim bosganda o'sha kungi ketish grafigidan erta ketayotgan bo'lsa ogohlantiriladi."""
        TeacherSchedule.objects.create(
            teacher=self.teacher,
            weekday=self.weekday,
            work_start_time=time(9, 0),
            work_end_time=time(16, 0),
            is_working_day=True,
        )

        from unittest.mock import patch
        # 1. Avval kelishni qayd qilamiz (09:00)
        in_dt = timezone.make_aware(datetime.combine(self.today, time(9, 0)))
        with patch('django.utils.timezone.localtime', return_value=in_dt):
            process_face_check_in(user=self.teacher_user, action='checkin', bypass_geo=True)

        # 2. Ketish vaqti 16:00, lekin u 15:30 da Face ID "Ketdim" bosadi (30 daqiqa erta)
        out_dt = timezone.make_aware(datetime.combine(self.today, time(15, 30)))
        with patch('django.utils.timezone.localtime', return_value=out_dt):
            res_out = process_face_check_in(user=self.teacher_user, action='checkout', bypass_geo=True)

        self.assertTrue(res_out['success'])
        self.assertTrue(res_out.get('is_early_checkout'))
        self.assertEqual(res_out.get('early_minutes'), 30)

        log = FaceIDLog.objects.filter(user=self.teacher_user, date=self.today).first()
        self.assertIsNotNone(log.check_out_time)
        self.assertIn("Erta ketish: 30 daq", log.notes)

    def test_manager_and_admin_can_save_teacher_weekly_schedule(self):
        """Menejer va Admin ikkalasi ham o'qituvchining haftalik grafigini osonlik bilan saqlay oladi."""
        self.client.force_login(self.manager_user)

        # 1. API orqali haftalik grafikni olish
        api_resp = self.client.get(reverse('admin_teacher_schedule_api', args=[self.teacher.id]))
        self.assertEqual(api_resp.status_code, 200)
        api_data = api_resp.json()
        self.assertTrue(api_data['success'])
        self.assertEqual(len(api_data['weekly_schedule']), 7)

        # 2. Yangi grafikni AJAX orqali saqlash (Menejer tomonidan)
        save_payload = {
            'schedules': [
                {'weekday': 0, 'is_working_day': True, 'work_start_time': '10:00', 'work_end_time': '17:00', 'note': 'Du darsi'},
                {'weekday': 1, 'is_working_day': False, 'work_start_time': '09:00', 'work_end_time': '18:00', 'note': 'Dam olish'},
                {'weekday': 2, 'is_working_day': True, 'work_start_time': '10:00', 'work_end_time': '17:00', 'note': 'Chor darsi'},
                {'weekday': 3, 'is_working_day': False, 'work_start_time': '09:00', 'work_end_time': '18:00', 'note': ''},
                {'weekday': 4, 'is_working_day': True, 'work_start_time': '10:00', 'work_end_time': '17:00', 'note': 'Ju darsi'},
                {'weekday': 5, 'is_working_day': False, 'work_start_time': '09:00', 'work_end_time': '18:00', 'note': ''},
                {'weekday': 6, 'is_working_day': False, 'work_start_time': '09:00', 'work_end_time': '18:00', 'note': ''},
            ]
        }
        import json
        save_resp = self.client.post(
            reverse('admin_teacher_schedule_save', args=[self.teacher.id]),
            data=json.dumps(save_payload),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(save_resp.status_code, 200)
        save_data = save_resp.json()
        self.assertTrue(save_data['success'])

        # Bazada tekshirish: Dushanba va Chorshanba kunlari yangilangan
        mon_sched = TeacherSchedule.objects.get(teacher=self.teacher, weekday=0)
        self.assertTrue(mon_sched.is_working_day)
        self.assertEqual(mon_sched.work_start_time, time(10, 0))
        self.assertEqual(mon_sched.note, 'Du darsi')

        tue_sched = TeacherSchedule.objects.get(teacher=self.teacher, weekday=1)
        self.assertFalse(tue_sched.is_working_day)


class FacePhotoValidationTests(TestCase):
    """Face ID uchun rasm formati, tiniqligi (sharpness/blur) va to'g'ri qarash (yaw, pitch, roll) validatsiyasi testlari."""

    def _create_sharp_image_bytes(self, fmt='JPEG', size=(320, 320)):
        """Tiniq (yuqori kontrastli qirralarga ega) test rasmini yaratadi."""
        from PIL import Image, ImageDraw
        import io
        img = Image.new('RGB', size, color=(140, 140, 140))
        draw = ImageDraw.Draw(img)
        # Shaxmat doskasi va yuz silueti chizish (yuqori Laplacian variance hosil qiladi)
        for y in range(20, size[1] - 20, 16):
            for x in range(20, size[0] - 20, 16):
                if ((x // 16) + (y // 16)) % 2 == 0:
                    draw.rectangle([x, y, x + 15, y + 15], fill=(220, 220, 220))
                else:
                    draw.rectangle([x, y, x + 15, y + 15], fill=(50, 50, 50))
        buf = io.BytesIO()
        img.save(buf, format=fmt)
        buf.seek(0)
        return buf

    def _create_blurry_image_bytes(self, fmt='JPEG', size=(320, 320)):
        """Xira (bir xil rangli / detalsiz) test rasmini yaratadi."""
        from PIL import Image
        import io
        img = Image.new('RGB', size, color=(128, 128, 128))
        buf = io.BytesIO()
        img.save(buf, format=fmt)
        buf.seek(0)
        return buf

    def _generate_68_landmarks(self, yaw_shift=0.0, pitch_shift=0.0, roll_deg=0.0):
        """
        68-nuqtali standart frontal yuz nuqtalarini yaratadi.
        yaw_shift: burun uchini chap/o'ngga siljitish (yaw burchagini o'zgartirish)
        pitch_shift: burun uchini tepa/pastga siljitish (pitch burchagini o'zgartirish)
        roll_deg: ko'zlarni qiyshaytirish (roll burchagini o'zgartirish)
        """
        import math
        pts = [{'x': 160.0, 'y': 160.0} for _ in range(68)]
        # Jawline: 0 (chap jag') .. 8 (iyak) .. 16 (o'ng jag')
        pts[0] = {'x': 100.0, 'y': 160.0}
        pts[8] = {'x': 160.0, 'y': 230.0}
        pts[16] = {'x': 220.0, 'y': 160.0}

        # Ko'zlar markazi: chap ko'z (36..41) ~ (130, 140), o'ng ko'z (42..47) ~ (190, 140)
        rad = math.radians(roll_deg)
        dy_roll = 30.0 * math.sin(rad)
        for i in range(36, 42):
            pts[i] = {'x': 130.0, 'y': 140.0 - dy_roll}
        for i in range(42, 48):
            pts[i] = {'x': 190.0, 'y': 140.0 + dy_roll}

        # Burun uchi (30)
        pts[30] = {'x': 160.0 + yaw_shift, 'y': 170.0 + pitch_shift}

        # Og'iz burchaklari (48..54)
        for i in range(48, 55):
            pts[i] = {'x': 160.0, 'y': 200.0}
        return pts

    def test_invalid_format_rejected(self):
        """Ruxsat etilmagan formatdagi (.gif, .bmp) rasmlar rad etilishi kerak."""
        from core.face_service import validate_face_photo
        from django.core.files.uploadedfile import SimpleUploadedFile

        gif_buf = self._create_sharp_image_bytes(fmt='GIF')
        gif_file = SimpleUploadedFile('avatar.gif', gif_buf.read(), content_type='image/gif')
        res = validate_face_photo(gif_file, filename='avatar.gif')
        self.assertFalse(res['valid'])
        self.assertEqual(res['error_type'], 'invalid_format')
        self.assertIn('.jpg', res['message'])

    def test_blurry_photo_rejected(self):
        """Xira (sharpness past) rasm rad etilishi va tushunarli xabar qaytarishi kerak."""
        from core.face_service import validate_face_photo
        from django.core.files.uploadedfile import SimpleUploadedFile

        blur_buf = self._create_blurry_image_bytes(fmt='JPEG')
        blur_file = SimpleUploadedFile('blur.jpg', blur_buf.read(), content_type='image/jpeg')
        frontal_lm = self._generate_68_landmarks()

        res = validate_face_photo(blur_file, filename='blur.jpg', landmarks=frontal_lm)
        self.assertFalse(res['valid'])
        self.assertEqual(res['error_type'], 'blurry_image')
        self.assertIn('xira', res['message'].lower())

    def test_head_pose_yaw_pitch_roll_validation(self):
        """Bosh yon tomonga burilgan (yaw), egilgan (pitch) yoki qiyshaygan (roll) bo'lsa rad etilishi kerak."""
        from core.face_service import validate_face_photo
        from django.core.files.uploadedfile import SimpleUploadedFile

        # 1. Bosh o'ngga burilgan (Yaw > 20°)
        sharp_buf1 = self._create_sharp_image_bytes(fmt='JPEG')
        file1 = SimpleUploadedFile('yaw.jpg', sharp_buf1.read(), content_type='image/jpeg')
        yaw_lm = self._generate_68_landmarks(yaw_shift=25.0)
        res_yaw = validate_face_photo(file1, filename='yaw.jpg', landmarks=yaw_lm)
        self.assertFalse(res_yaw['valid'])
        self.assertEqual(res_yaw['error_type'], 'bad_pose_yaw')
        self.assertIn("kamera obyektiviga", res_yaw['message'])

        # 2. Bosh pastga egilgan (Pitch > 20°)
        sharp_buf2 = self._create_sharp_image_bytes(fmt='JPEG')
        file2 = SimpleUploadedFile('pitch.jpg', sharp_buf2.read(), content_type='image/jpeg')
        pitch_lm = self._generate_68_landmarks(pitch_shift=22.0)
        res_pitch = validate_face_photo(file2, filename='pitch.jpg', landmarks=pitch_lm)
        self.assertFalse(res_pitch['valid'])
        self.assertEqual(res_pitch['error_type'], 'bad_pose_pitch')

        # 3. Bosh yonboshga qiyshaygan (Roll > 18°)
        sharp_buf3 = self._create_sharp_image_bytes(fmt='JPEG')
        file3 = SimpleUploadedFile('roll.jpg', sharp_buf3.read(), content_type='image/jpeg')
        roll_lm = self._generate_68_landmarks(roll_deg=25.0)
        res_roll = validate_face_photo(file3, filename='roll.jpg', landmarks=roll_lm)
        self.assertFalse(res_roll['valid'])
        self.assertEqual(res_roll['error_type'], 'bad_pose_roll')

    def test_valid_sharp_frontal_photo_accepted(self):
        """Format to'g'ri (.jpg/.png), tiniqligi yuqori va kameraga to'g'ri qaragan rasm muvaffaqiyatli o'tadi."""
        from core.face_service import validate_face_photo
        from django.core.files.uploadedfile import SimpleUploadedFile

        sharp_buf = self._create_sharp_image_bytes(fmt='PNG')
        valid_file = SimpleUploadedFile('good.png', sharp_buf.read(), content_type='image/png')
        frontal_lm = self._generate_68_landmarks(yaw_shift=0.0, pitch_shift=0.0, roll_deg=0.0)

        res = validate_face_photo(valid_file, filename='good.png', landmarks=frontal_lm)
        self.assertTrue(res['valid'])
        self.assertIsNone(res['error_type'])
        self.assertGreaterEqual(res['sharpness'], 45.0)
        self.assertAlmostEqual(res['pose']['yaw'], 0.0, places=1)
        self.assertAlmostEqual(res['pose']['roll'], 0.0, places=1)


class FaceMatchingStrictnessAndMultiFaceTests(TestCase):
    """
    Qat'iy threshold (<= 0.45), minimal o'xshashlik foizi (>= 72%),
    ikkilanuvchanlik himoyasi (ambiguity guard) va ko'p yuzlik holatlarni tekshirish testlari.
    """

    def setUp(self):
        self.user1 = CustomUser.objects.create_user(username='t_face_ali', password='Pass12345', role='teacher')
        self.teacher1 = Teacher.objects.create(
            user=self.user1, first_name='Ali', last_name='Valiyev',
            generated_login='t_face_ali', generated_password='Pass12345',
            # Ali uchun standart 128-o'lchamli descriptor
            face_embedding='[0.10]' + ', [0.10]' * 127
        )
        import json
        self.teacher1.face_embedding = json.dumps([0.10] * 128)
        self.teacher1.save()

        self.user2 = CustomUser.objects.create_user(username='t_face_vali', password='Pass12345', role='teacher')
        self.teacher2 = Teacher.objects.create(
            user=self.user2, first_name='Vali', last_name='Aliyev',
            generated_login='t_face_vali', generated_password='Pass12345',
            face_embedding=json.dumps([0.50] * 128)
        )

    def test_strict_threshold_rejects_distant_face(self):
        """Masofa 0.45 dan katta bo'lsa (masalan 0.48 yoki 0.55), boshqa xodimga bog'lanmasligi kerak."""
        from core.face_service import compare_embeddings, match_staff_by_face

        # Skaner qilingan deskriptor: Ali'dan masofasi ~0.50 bo'lgan yuz
        # dist = sqrt(128 * (0.04419)^2) = sqrt(128 * 0.00195) ~ 0.50
        distant_desc = [0.10 + 0.0442] * 128
        score, is_match, dist = compare_embeddings([0.10] * 128, distant_desc)
        self.assertFalse(is_match)
        self.assertGreater(dist, 0.45)

        # match_staff_by_face begona/noaniq yuzni Aliga yoki Valiga bog'lab yubormasligi kerak
        match = match_staff_by_face(scan_descriptor=distant_desc)
        self.assertIsNone(match)

    def test_high_confidence_match_accepted(self):
        """Masofa juda yaqin bo'lganda (masalan dist <= 0.20), yuqori foiz bilan to'g'ri xodim aniqlanadi."""
        from core.face_service import compare_embeddings, match_staff_by_face

        # Skaner qilingan deskriptor: Ali'ga juda yaqin (masofa ~0.11)
        close_desc = [0.10 + 0.01] * 128
        score, is_match, dist = compare_embeddings([0.10] * 128, close_desc)
        self.assertTrue(is_match)
        self.assertLess(dist, 0.25)
        self.assertGreaterEqual(score, 90.0)

        match = match_staff_by_face(scan_descriptor=close_desc)
        self.assertIsNotNone(match)
        role, staff, match_score, match_dist = match
        self.assertEqual(staff.id, self.teacher1.id)
        self.assertGreaterEqual(match_score, 90.0)

    def test_ambiguity_guard_prevents_misidentification(self):
        """
        Agar ikki xodimning deskriptorlari deyarli bir xil masofada mos kelsa (farq juda kichik),
        tizim adashib xato xodimga yozib yubormaslik uchun rad etadi.
        """
        import json
        from core.face_service import match_staff_by_face

        # Ikki xodimni deyarli bir xil qilib qo'yamiz
        self.teacher1.face_embedding = json.dumps([0.10] * 128)
        self.teacher1.save()
        self.teacher2.face_embedding = json.dumps([0.102] * 128)
        self.teacher2.save()

        # Skan deskriptori: oraliqda (~0.40 masofada) joylashgan, farq < 0.02
        scan_desc = [0.10 + 0.035] * 128
        match = match_staff_by_face(scan_descriptor=scan_desc)
        # Ambiguity guard noaniq holatda xato xodimga yozmasligi kerak
        self.assertIsNone(match)

    def test_verify_api_rejects_conflicting_multiple_faces(self):
        """Kadrda bir nechta yuz aniqlanganda yoki raqobat bo'lganda API xatolik qaytaradi."""
        import json
        url = reverse('face_id_verify_api')
        payload = {
            'descriptor': [0.10] * 128,
            'is_kiosk': '1',
            'faces_count': 2,
            'face_conflict': True,
        }
        resp = self.client.post(url, data=json.dumps(payload), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data['success'])
        self.assertEqual(data['error_type'], 'multiple_faces')
        self.assertIn("bir nechta", data['message'].lower())


class StudentPhotoPreviewAndMediaSettingsTests(TestCase):
    """O'quvchi rasmini ochuvchi modal, placeholder va MEDIA_URL sozlamalarini tekshirish."""

    def setUp(self):
        self.manager_user = CustomUser.objects.create_user(
            username='mgr_photo_test', password='Password123', role='manager'
        )
        self.manager = Manager.objects.create(
            user=self.manager_user, first_name='Menejer', last_name='Testov',
            generated_login='mgr_photo_test', generated_password='Password123'
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='tch_photo_test', password='Password123', role='teacher'
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user, first_name='Ustoz', last_name='Testova',
            generated_login='tch_photo_test', generated_password='Password123'
        )
        self.group = Group.objects.create(
            name='Fizika Guruh', subject='Fizika', teacher=self.teacher
        )
        self.timeslot = TimeSlot.objects.create(
            group=self.group, days='Dushanba-Chorshanba', start_time='10:00', end_time='12:00'
        )
        # 1. Rasmi bor o'quvchi
        from django.core.files.uploadedfile import SimpleUploadedFile
        test_photo = SimpleUploadedFile('student1.jpg', b'dummy_image_data', content_type='image/jpeg')
        self.student_with_photo = Student.objects.create(
            first_name='Anvar', last_name='Zokirov', phone_1='+998901112233',
            time_slot=self.timeslot, photo=test_photo
        )
        # 2. Rasmi yo'q o'quvchi
        self.student_without_photo = Student.objects.create(
            first_name='Botir', last_name='Komilov', phone_1='+998904445566',
            time_slot=self.timeslot, photo=None
        )

    def test_student_photo_url_property(self):
        """photo_url property rasmi bo'lsa URL qaytaradi, bo'lmasa xavfsiz bo'sh satr qaytaradi."""
        self.assertTrue(self.student_with_photo.photo_url.startswith('/media/'))
        self.assertEqual(self.student_without_photo.photo_url, '')

    def test_group_detail_renders_photo_and_placeholder_correctly(self):
        """Guruh sahifasida rasmi bor o'quvchiga <img>, rasmi yo'qqa esa placeholder chiqadi."""
        self.client.force_login(self.manager_user)
        resp = self.client.get(reverse('admin_group_detail', args=[self.group.id]))
        self.assertEqual(resp.status_code, 200)

        # 1. Rasmi bor o'quvchi uchun <img> va openImgPreview chaqiruvi bo'lishi kerak
        self.assertContains(resp, self.student_with_photo.photo.url)
        self.assertContains(resp, 'openImgPreview')

        # 2. Rasmi yo'q o'quvchi uchun placeholder class bo'lishi kerak
        self.assertContains(resp, 'student-avatar-thumb no-photo')

        # 3. imgPreviewModal da preview va placeholder elementlari mavjud bo'lishi kerak
        self.assertContains(resp, 'id="imgPreviewModal"')
        self.assertContains(resp, 'id="imgPreviewSrc"')
        self.assertContains(resp, 'id="imgPreviewPlaceholder"')

    def test_media_context_processor_in_templates(self):
        """django.template.context_processors.media sababli MEDIA_URL shablonda mavjud bo'ladi."""
        from django.template import Template, Context
        from django.test import RequestFactory

        rf = RequestFactory()
        request = rf.get('/')
        t = Template("MEDIA:{{ MEDIA_URL }}")
        c = Context({'request': request})
        rendered = t.render(c)
        self.assertIn('/media/', rendered)


class ChangeGroupTeacherTests(TestCase):
    """Guruh o'qituvchisini to'g'ridan-to'g'ri kartochkadan o'zgartirish funksiyasi testlari."""

    def setUp(self):
        self.manager_user = CustomUser.objects.create_user(
            username='mgr_grp_tch', password='Password123', role='manager'
        )
        self.manager = Manager.objects.create(
            user=self.manager_user, first_name='Aziz', last_name='Menejerov',
            generated_login='mgr_grp_tch', generated_password='Password123'
        )
        self.teacher_user1 = CustomUser.objects.create_user(
            username='tch_zamira', password='Password123', role='teacher'
        )
        self.teacher1 = Teacher.objects.create(
            user=self.teacher_user1, first_name='Zamira', last_name='Zakirova',
            generated_login='tch_zamira', generated_password='Password123'
        )
        self.teacher_user2 = CustomUser.objects.create_user(
            username='tch_bobur', password='Password123', role='teacher'
        )
        self.teacher2 = Teacher.objects.create(
            user=self.teacher_user2, first_name='Bobur', last_name='Rahimov',
            generated_login='tch_bobur', generated_password='Password123'
        )
        self.group = Group.objects.create(
            name='Ingliz tili B2', subject='Ingliz tili', teacher=self.teacher1
        )
        self.url = reverse('admin_group_change_teacher', args=[self.group.id])

    def test_manager_can_change_teacher_via_standard_post(self):
        """Menejer standart POST so'rovi orqali o'qituvchini o'zgartira oladi."""
        self.client.force_login(self.manager_user)
        response = self.client.post(self.url, {'teacher_id': str(self.teacher2.id)})
        self.assertEqual(response.status_code, 302)
        self.group.refresh_from_db()
        self.assertEqual(self.group.teacher, self.teacher2)

    def test_manager_can_change_teacher_via_ajax(self):
        """AJAX orqali so'rov yuborilganda JSON javob qaytadi va baza yangilanadi."""
        self.client.force_login(self.manager_user)
        response = self.client.post(
            self.url,
            {'teacher_id': str(self.teacher2.id), 'is_ajax': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['teacher_name'], f"{self.teacher2.first_name} {self.teacher2.last_name}")
        self.assertEqual(data['teacher_id'], self.teacher2.id)

        self.group.refresh_from_db()
        self.assertEqual(self.group.teacher, self.teacher2)

    def test_unassign_teacher_to_none(self):
        """Bo'sh teacher_id yuborilganda o'qituvchi None (O'qituvchisiz) bo'ladi."""
        self.client.force_login(self.manager_user)
        response = self.client.post(
            self.url,
            {'teacher_id': '', 'is_ajax': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')
        self.assertIsNone(data['teacher_id'])
        self.assertEqual(data['teacher_name'], "O'qituvchisiz")

        self.group.refresh_from_db()
        self.assertIsNone(self.group.teacher)

    def test_teacher_user_cannot_change_group_teacher(self):
        """Oddiy o'qituvchi guruh o'qituvchisini o'zgartira olmaydi (huquq cheklangan)."""
        self.client.force_login(self.teacher_user1)
        response = self.client.post(self.url, {'teacher_id': str(self.teacher2.id)})
        # @admin_required redirects teacher to teacher_dashboard
        self.assertRedirects(response, reverse('teacher_dashboard'))
        self.group.refresh_from_db()
        self.assertEqual(self.group.teacher, self.teacher1)

    def test_get_request_returns_active_teachers_list(self):
        """GET so'rovi guruh ma'lumotlari va faol o'qituvchilar ro'yxatini qaytaradi."""
        self.client.force_login(self.manager_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['group_name'], self.group.name)
        self.assertEqual(data['current_teacher_id'], self.teacher1.id)
        self.assertGreaterEqual(len(data['teachers']), 2)

    def test_admin_dashboard_renders_change_teacher_button_and_modal(self):
        """admin_dashboard sahifasida guruh kartochkasida o'qituvchini o'zgartirish tugmasi va modali mavjud."""
        self.client.force_login(self.manager_user)
        resp = self.client.get(reverse('admin_dashboard'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'id="groupTeacherName{self.group.id}"')
        self.assertContains(resp, 'openChangeTeacherModal')
        self.assertContains(resp, 'id="changeGroupTeacherModal"')


class ClickablePhoneLinkTests(TestCase):
    """
    O'quvchi va o'qituvchilarning telefon raqamlari tel: havolalari (clickable anchor tags)
    sifatida to'g'ri shakllanishi va shablonlarda aks etishini tekshirish.
    """
    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser(
            username='admin_phone_test', password='AdminPassword123', role='admin'
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='teacher_phone_test', password='TeacherPassword123', role='teacher'
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Zafar',
            last_name='Aliyev',
            phone='+998 90 123 45 67',
            generated_login='teacher_phone_test',
            generated_password='TeacherPassword123',
        )
        self.manager_user = CustomUser.objects.create_user(
            username='manager_phone_test', password='ManagerPassword123', role='manager'
        )
        self.manager = Manager.objects.create(
            user=self.manager_user,
            first_name='Anvar',
            last_name='Hakimov',
            phone='90 987 65 43',
            generated_login='manager_phone_test',
            generated_password='ManagerPassword123',
        )
        self.group = Group.objects.create(
            name='Matematika 1', subject='Matematika', teacher=self.teacher
        )
        self.timeslot = TimeSlot.objects.create(
            group=self.group, start_time='09:00', end_time='10:30', days='Dushanba, Chorshanba, Juma'
        )
        self.student = Student.objects.create(
            first_name='Jasur',
            last_name='Nematov',
            phone_1='+998 (91) 555-44-33',
            phone_2='93 111 22 33',
            time_slot=self.timeslot,
        )

    def test_format_phone_tel_helper(self):
        """format_phone_tel funksiyasi turli ko'rinishdagi telefonlarni xalqaro +998... formatga keltiradi."""
        from core.models import format_phone_tel
        self.assertEqual(format_phone_tel('+998901234567'), '+998901234567')
        self.assertEqual(format_phone_tel('+998 90 123 45 67'), '+998901234567')
        self.assertEqual(format_phone_tel('90 123 45 67'), '+998901234567')
        self.assertEqual(format_phone_tel('998901234567'), '+998901234567')
        self.assertEqual(format_phone_tel(''), '')
        self.assertEqual(format_phone_tel(None), '')

    def test_model_phone_properties(self):
        """Student, Teacher va Manager modellaridagi phone_tel propertylari to'g'ri tel: formatini qaytaradi."""
        self.assertEqual(self.student.phone_1_tel, '+998915554433')
        self.assertEqual(self.student.phone_2_tel, '+998931112233')
        self.assertEqual(self.teacher.phone_tel, '+998901234567')
        self.assertEqual(self.manager.phone_tel, '+998909876543')

    def test_phone_filters_templatetags(self):
        """phone_filters template teglari to'g'ri ishlaydi."""
        from core.templatetags.phone_filters import format_tel, phone_display
        self.assertEqual(format_tel('90 123 45 67'), '+998901234567')
        self.assertEqual(phone_display('901234567'), '+998 90 123 45 67')

    def test_admin_dashboard_renders_clickable_tel_links(self):
        """admin_dashboard sahifasida o'qituvchi va menejer telefonlari tel: havolasi bilan chiqadi."""
        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse('admin_dashboard'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'href="tel:{self.teacher.phone_tel}"')
        self.assertContains(resp, f'href="tel:{self.manager.phone_tel}"')

    def test_admin_group_detail_renders_student_tel_link_and_quick_edit_call(self):
        """admin_group_detail sahifasida o'quvchi kartochkasida tel: havolasi va tez tahrirlashda qo'ng'iroq tugmasi bor."""
        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse('admin_group_detail', args=[self.group.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'href="tel:{self.student.phone_1_tel}"')
        self.assertContains(resp, 'id="ie_call_phone1"')
        self.assertContains(resp, 'id="ie_call_phone2"')


@override_settings(SMS_ENABLED=False, ESKIZ_API_TOKEN='', CENTER_NAME="Humo Ta'lim")
class SMSTuitionReminderTests(TestCase):
    """Oylik to'lov eslatmalari SMS xizmati, boshqaruv buyrug'i va admin view testlari.
    Testlarda haqiqiy SMS yuborilmasligi uchun SMS_ENABLED=False majburiy o'rnatiladi."""

    def setUp(self):
        from core.models import CustomUser, Teacher, Group, TimeSlot, Student, MonthlyPayment, SMSLog
        self.admin_user = CustomUser.objects.create_superuser(
            username='sms_admin', password='Password123'
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='sms_teacher', password='Password123', role='teacher'
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user, first_name='Nargiza', last_name='Alimova',
            generated_login='sms_teacher', generated_password='Password123'
        )
        self.group = Group.objects.create(
            name='Matematika A1', subject='Matematika', teacher=self.teacher
        )
        self.timeslot = TimeSlot.objects.create(
            group=self.group, start_time='14:00', end_time='15:30', days='Seshanba, Payshanba, Shanba'
        )
        # 1-o'quvchi: To'lov qilmagan (Qarzdor)
        self.student_unpaid = Student.objects.create(
            first_name='Anvar',
            last_name='Qodirov',
            phone_1='+998 (90) 111-22-33',
            time_slot=self.timeslot,
            payment_rate=400000,
        )
        # 2-o'quvchi: To'lov qilgan
        self.student_paid = Student.objects.create(
            first_name='Dilnoza',
            last_name='Karimova',
            phone_1='998909998877',
            time_slot=self.timeslot,
            payment_rate=400000,
        )
        self.current_month = timezone.now().strftime('%Y-%m')
        MonthlyPayment.objects.create(
            student=self.student_paid,
            month=self.current_month,
            amount_paid='400000',
            status='paid',
        )

    def test_clean_phone_number(self):
        """Telefon raqamini 12 xonali xalqaro (998XXXXXXXXX) formatga keltirish tekshiruvi."""
        from core.sms_service import clean_phone_number
        self.assertEqual(clean_phone_number('+998 (90) 123-45-67'), '998901234567')
        self.assertEqual(clean_phone_number('90 123 45 67'), '998901234567')
        self.assertEqual(clean_phone_number('998901234567'), '998901234567')
        self.assertEqual(clean_phone_number(''), '')
        self.assertEqual(clean_phone_number(None), '')

    def test_build_tuition_reminder_text(self):
        """O'zbekcha (lotin) professional to'lov eslatmasi matni to'g'ri shakllanadi."""
        from core.sms_service import build_tuition_reminder_text
        text = build_tuition_reminder_text(self.student_unpaid, month_str=self.current_month)
        self.assertIn("Hurmatli ota-ona!", text)
        self.assertIn("Anvar Qodirov", text)
        self.assertIn("Matematika", text)
        self.assertIn("400 000", text)
        self.assertIn("Humo Ta'lim", text)

    def test_send_sms_mock_simulation(self):
        """SMS_ENABLED=False bo'lganda SMS simulyatsiya (mock) rejimida muvaffaqiyatli ishlaydi."""
        from core.sms_service import send_sms
        res = send_sms('998901112233', 'Sinov xabari')
        self.assertTrue(res['success'])
        self.assertEqual(res['status'], 'mock')
        self.assertTrue(res['message_id'].startswith('mock_'))

    def test_send_tuition_reminder_creates_log_and_prevents_duplicate(self):
        """To'lov eslatmasi SMSLog ga yoziladi va bitta oyda qayta takror yuborilishi oldi olinadi."""
        from core.sms_service import send_tuition_reminder
        from core.models import SMSLog

        # 1-marta yuborish
        res1 = send_tuition_reminder(self.student_unpaid, month_str=self.current_month, sent_by=self.admin_user)
        self.assertTrue(res1['success'])
        self.assertEqual(res1['status'], 'mock')
        self.assertEqual(SMSLog.objects.filter(student=self.student_unpaid, month=self.current_month).count(), 1)

        # 2-marta yuborish (force=False) -> o'tkazib yuborilishi kerak
        res2 = send_tuition_reminder(self.student_unpaid, month_str=self.current_month, sent_by=self.admin_user, force=False)
        self.assertTrue(res2['success'])
        self.assertEqual(res2['status'], 'skipped')
        # Yangi log yaratilmasligi kerak
        self.assertEqual(SMSLog.objects.filter(student=self.student_unpaid, month=self.current_month).count(), 1)

        # 3-marta yuborish (force=True) -> qayta yuboriladi
        res3 = send_tuition_reminder(self.student_unpaid, month_str=self.current_month, sent_by=self.admin_user, force=True)
        self.assertTrue(res3['success'])
        self.assertEqual(SMSLog.objects.filter(student=self.student_unpaid, month=self.current_month).count(), 2)

    def test_send_tuition_reminders_batch_filters_unpaid_only(self):
        """Ommaviy eslatma faqat to'lov qilmagan (qarzdor) o'quvchilarga yuboriladi."""
        from core.sms_service import send_tuition_reminders_batch
        from core.models import SMSLog

        summary = send_tuition_reminders_batch(month_str=self.current_month, sent_by=self.admin_user)
        # self.student_paid to'lagan, faqat self.student_unpaid ga yuboriladi
        self.assertGreaterEqual(summary['total_unpaid'], 1)
        self.assertEqual(summary['sent'], 1)
        self.assertTrue(SMSLog.objects.filter(student=self.student_unpaid, month=self.current_month).exists())
        self.assertFalse(SMSLog.objects.filter(student=self.student_paid, month=self.current_month).exists())

    def test_management_command_send_tuition_reminders(self):
        """python manage.py send_tuition_reminders komandasi parametrlar bilan ishlaydi."""
        from django.core.management import call_command
        from io import StringIO

        out = StringIO()
        call_command(
            'send_tuition_reminders',
            month=self.current_month,
            group=str(self.group.id),
            dry_run=True,
            stdout=out
        )
        output = out.getvalue()
        self.assertIn("DRY-RUN", output)
        self.assertIn("Matematika", output)

    def test_admin_send_payment_reminders_view_standard_post(self):
        """Admin view orqali standart POST so'rovda eslatmalar yuboriladi va sahifaga yo'naltiriladi."""
        self.client.force_login(self.admin_user)
        url = reverse('admin_send_payment_reminders')
        resp = self.client.post(url, {
            'month': self.current_month,
            'group_id': str(self.group.id),
        })
        self.assertEqual(resp.status_code, 302)

    def test_admin_send_payment_reminders_view_ajax(self):
        """Admin view AJAX so'rovida JSON formatda summary qaytaradi."""
        self.client.force_login(self.admin_user)
        url = reverse('admin_send_payment_reminders')
        resp = self.client.post(
            url,
            {'month': self.current_month, 'group_id': str(self.group.id)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertIn('summary', data)
        self.assertIn('sent', data['summary'])

    def _fake_response(self, status_code, payload):
        from unittest.mock import MagicMock
        resp = MagicMock()
        resp.status_code = status_code
        resp.json.return_value = payload
        resp.text = str(payload)
        return resp

    def test_send_sms_eskiz_uses_bearer_token_from_settings(self):
        """SMS_ENABLED=True bo'lganda settings.ESKIZ_API_TOKEN bilan Eskiz API ga to'g'ri POST yuboriladi."""
        from unittest.mock import patch
        from django.core.cache import cache
        from core import sms_service
        cache.delete(sms_service.ESKIZ_CACHE_KEY)

        with override_settings(SMS_ENABLED=True, SMS_PROVIDER='eskiz', ESKIZ_API_TOKEN='TEST_TOKEN', ESKIZ_FROM='4546'):
            with patch.object(sms_service.requests, 'post') as mock_post:
                mock_post.return_value = self._fake_response(200, {'id': 'abc-123', 'status': 'waiting', 'message': 'Waiting for SMS provider'})
                res = sms_service.send_sms('+998 90 111 22 33', 'Salom')

        self.assertTrue(res['success'])
        self.assertEqual(res['status'], 'sent')
        self.assertEqual(res['message_id'], 'abc-123')
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], 'https://notify.eskiz.uz/api/message/sms/send')
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer TEST_TOKEN')
        self.assertEqual(kwargs['data'], {'mobile_phone': '998901112233', 'message': 'Salom', 'from': '4546'})

    def test_send_sms_eskiz_401_without_credentials_returns_clear_error(self):
        """Token yaroqsiz (401) bo'lsa va login ma'lumotlari bo'lmasa, tushunarli xato qaytadi."""
        from unittest.mock import patch
        from django.core.cache import cache
        from core import sms_service
        cache.delete(sms_service.ESKIZ_CACHE_KEY)

        with override_settings(SMS_ENABLED=True, SMS_PROVIDER='eskiz', ESKIZ_API_TOKEN='EXPIRED', ESKIZ_EMAIL='', ESKIZ_PASSWORD=''):
            with patch.object(sms_service.requests, 'post') as mock_post:
                mock_post.return_value = self._fake_response(401, {'message': 'Expired'})
                res = sms_service.send_sms('901112233', 'Salom')

        self.assertFalse(res['success'])
        self.assertEqual(res['status'], 'failed')
        self.assertIn('401', res['error'])
        self.assertEqual(mock_post.call_count, 1)

    def test_get_token_expiry_decodes_jwt(self):
        """JWT tokendagi exp maydoni to'g'ri o'qiladi."""
        import base64, json as _json
        from core.sms_service import get_token_expiry
        payload = base64.urlsafe_b64encode(_json.dumps({'exp': 1796630005}).encode()).decode().rstrip('=')
        expiry = get_token_expiry(f"xxx.{payload}.yyy")
        self.assertIsNotNone(expiry)
        self.assertEqual(int(expiry.timestamp()), 1796630005)
        self.assertIsNone(get_token_expiry('not-a-jwt'))


class MonthlyAttendanceCalculationTests(TestCase):
    """O'quvchi, Guruh va O'qituvchi oylik davomat foizlari hamda maosh integratsiyasi testlari."""

    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser(
            username='admin_att_test', password='Password123'
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='teacher_att_test', password='Password123', role='teacher'
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Malika',
            last_name='Nazarova',
            generated_login='teacher_att_test',
            generated_password='Password123',
            monthly_salary=Decimal('4000000.00'),
        )
        # Guruh 1
        self.group1 = Group.objects.create(
            name='Matematika 1',
            subject='Matematika',
            teacher=self.teacher,
        )
        self.ts1 = TimeSlot.objects.create(
            group=self.group1,
            days='Dushanba, Chorshanba, Juma',
            start_time='09:00',
            end_time='10:30',
        )
        # Guruh 2
        self.group2 = Group.objects.create(
            name='Matematika 2',
            subject='Matematika',
            teacher=self.teacher,
        )
        self.ts2 = TimeSlot.objects.create(
            group=self.group2,
            days='Seshanba, Payshanba, Shanba',
            start_time='11:00',
            end_time='12:30',
        )

        # Guruh 1 dagi o'quvchilar
        self.student1 = Student.objects.create(
            first_name='Anvar',
            last_name='Sobirov',
            phone_1='998901111111',
            time_slot=self.ts1,
            joined_date=date(2026, 10, 1),
        )
        self.student2 = Student.objects.create(
            first_name='Feruza',
            last_name='Kamalova',
            phone_1='998902222222',
            time_slot=self.ts1,
            joined_date=date(2026, 10, 1),
        )
        # Guruh 2 dagi o'quvchi
        self.student3 = Student.objects.create(
            first_name='Bobur',
            last_name='Alimov',
            phone_1='998903333333',
            time_slot=self.ts2,
            joined_date=date(2026, 10, 1),
        )

        # 2026-yil Oktyabr oyi uchun test ma'lumotlari:
        # student1: 8 ta present, 2 ta absent => 8/10 = 80.0%
        # student2: 10 ta present, 0 ta absent => 10/10 = 100.0%
        # group1 jami: 18 ta present, 2 ta absent => 18/20 = 90.0%
        # student3: 5 ta present, 5 ta absent => 5/10 = 50.0% (group2)
        # teacher jami: (18 + 5) / (20 + 10) = 23 / 30 = 76.67%
        records = []
        # student1 records
        for day in range(1, 9):  # 8 present
            records.append(Attendance(student=self.student1, date=date(2026, 10, day), status='present'))
        for day in range(9, 11):  # 2 absent
            records.append(Attendance(student=self.student1, date=date(2026, 10, day), status='absent'))

        # student2 records
        for day in range(1, 11):  # 10 present
            records.append(Attendance(student=self.student2, date=date(2026, 10, day), status='present'))

        # student3 records (Group 2)
        for day in range(1, 6):  # 5 present
            records.append(Attendance(student=self.student3, date=date(2026, 10, day), status='present'))
        for day in range(6, 11):  # 5 absent
            records.append(Attendance(student=self.student3, date=date(2026, 10, day), status='absent'))

        Attendance.objects.bulk_create(records)

    def test_student_monthly_attendance_calculation(self):
        """Yakka o'quvchining oylik davomati foizi jadval bo'yicha oylik darslar soniga nisbatan hisoblanadi."""
        from core.attendance_service import calculate_student_monthly_attendance

        # 2026-10 da Dushanba/Chorshanba/Juma bo'yicha 13 ta rejalashtirilgan dars bor
        # student1: 8 present / 13 scheduled => 61.54%
        res1 = calculate_student_monthly_attendance(self.student1, year=2026, month=10)
        self.assertEqual(res1['present_classes'], 8)
        self.assertEqual(res1['absent_classes'], 5)
        self.assertEqual(res1['total_classes'], 13)
        self.assertEqual(res1['percentage'], 61.54)

        # Model metodi orqali ham to'g'ri natija qaytadi
        self.assertEqual(self.student1.get_monthly_attendance_percentage(2026, 10), 61.54)

        # student2: 10 present / 13 scheduled => 76.92%
        res2 = calculate_student_monthly_attendance(self.student2, year=2026, month=10)
        self.assertEqual(res2['present_classes'], 10)
        self.assertEqual(res2['total_classes'], 13)
        self.assertEqual(res2['percentage'], 76.92)

    def test_student_monthly_attendance_zero_classes_edge_case(self):
        """Yo'qlama qilinmagan oy uchun ZeroDivisionError bermasdan 0.0% qaytadi."""
        from core.attendance_service import calculate_student_monthly_attendance

        # 2026-yil Noyabr oyida hali davomat qilinmagan (13 ta rejalashtirilgan dars bor, 0/13 = 0.0%)
        res = calculate_student_monthly_attendance(self.student1, year=2026, month=11)
        self.assertEqual(res['present_classes'], 0)
        self.assertEqual(res['total_classes'], 13)
        self.assertEqual(res['percentage'], 0.0)
        self.assertTrue(res['has_records'])

    def test_group_monthly_attendance_calculation(self):
        """Guruhning oylik umumiy davomat foizi to'g'ri hisoblanadi."""
        from core.attendance_service import calculate_group_monthly_attendance

        # Group 1: 18 present / 20 total = 90.0%
        grp1_res = calculate_group_monthly_attendance(self.group1, year=2026, month=10)
        self.assertEqual(grp1_res['present_records'], 18)
        self.assertEqual(grp1_res['absent_records'], 2)
        self.assertEqual(grp1_res['total_records'], 20)
        self.assertEqual(grp1_res['percentage'], 90.0)
        self.assertEqual(grp1_res['students_count'], 2)
        self.assertEqual(grp1_res['lesson_days_count'], 10)

        # Model metodi
        self.assertEqual(self.group1.get_monthly_attendance_percentage(2026, 10), 90.0)

        # Group 2: 5 present / 10 total = 50.0%
        grp2_res = calculate_group_monthly_attendance(self.group2, year=2026, month=10)
        self.assertEqual(grp2_res['percentage'], 50.0)
        self.assertEqual(self.group2.get_monthly_attendance_percentage(2026, 10), 50.0)

    def test_group_monthly_attendance_zero_records_edge_case(self):
        """Yo'qlama yo'q oy uchun guruh davomati 0.0% qaytadi."""
        from core.attendance_service import calculate_group_monthly_attendance

        res = calculate_group_monthly_attendance(self.group1, year=2026, month=11)
        self.assertEqual(res['total_records'], 0)
        self.assertEqual(res['percentage'], 0.0)
        self.assertFalse(res['has_records'])

    def test_teacher_monthly_attendance_calculation(self):
        """O'qituvchining barcha guruhlari bo'yicha umumiy davomat ko'rsatkichi hisoblanadi."""
        from core.attendance_service import calculate_teacher_monthly_attendance

        # Jami: (18 + 5) / (20 + 10) = 23 / 30 = 76.67%
        res = calculate_teacher_monthly_attendance(self.teacher, year=2026, month=10)
        self.assertEqual(res['groups_count'], 2)
        self.assertEqual(res['total_records'], 30)
        self.assertEqual(res['present_records'], 23)
        self.assertEqual(res['absent_records'], 7)
        self.assertEqual(res['overall_percentage'], 76.67)

        # Model metodi
        self.assertEqual(self.teacher.get_monthly_attendance_percentage(2026, 10), 76.67)

    def test_teacher_attendance_kpi_evaluation_and_bonus(self):
        """O'qituvchi davomat KPI bahosi va bonus huquqi to'g'ri aniqlanadi."""
        from core.attendance_service import evaluate_teacher_attendance_kpi, apply_teacher_attendance_bonus
        from core.models import StaffBonus

        # 76.67% bo'lgani uchun AVERAGE daraja (70% - 79.9%)
        kpi = evaluate_teacher_attendance_kpi(self.teacher, year=2026, month=10)
        self.assertEqual(kpi['kpi_status'], 'AVERAGE')
        self.assertFalse(kpi['is_bonus_eligible'])

        # Faqat Group 1 ni hisobga olsak (90.0% => EXCELLENT)
        # Guruh 2 ni o'chirib yoki 90%+ davomatli o'qituvchi bilan sinab ko'ramiz
        teacher2_user = CustomUser.objects.create_user(username='t_exc', password='Password123', role='teacher')
        teacher2 = Teacher.objects.create(
            user=teacher2_user, first_name='Zilola', last_name='Ahmedova',
            monthly_salary=Decimal('5000000.00'),
        )
        self.group1.teacher = teacher2
        self.group1.save()

        kpi2 = evaluate_teacher_attendance_kpi(teacher2, year=2026, month=10)
        self.assertEqual(kpi2['kpi_status'], 'EXCELLENT')
        self.assertTrue(kpi2['is_bonus_eligible'])
        # 5% of 5,000,000 = 250,000
        self.assertEqual(kpi2['suggested_bonus'], Decimal('250000.00'))

        # Bonusni bazaga biriktirish (apply_teacher_attendance_bonus)
        bonus_obj, created, msg = apply_teacher_attendance_bonus(teacher2, year=2026, month=10, created_by=self.admin_user)
        self.assertTrue(created)
        self.assertIsNotNone(bonus_obj)
        self.assertEqual(bonus_obj.amount, Decimal('250000.00'))
        self.assertEqual(StaffBonus.objects.filter(user=teacher2_user, month='2026-10').count(), 1)

        # Takroriy qo'shish urinishi (spam protection) -> created=False
        bonus_obj2, created2, msg2 = apply_teacher_attendance_bonus(teacher2, year=2026, month=10)
        self.assertFalse(created2)
        self.assertEqual(StaffBonus.objects.filter(user=teacher2_user, month='2026-10').count(), 1)

    def test_admin_salary_report_view_includes_attendance_kpi(self):
        """admin_salary_report sahifasida o'qituvchilarning davomat ma'lumotlari to'g'ri ko'rinadi."""
        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse('admin_salary_report') + '?month=2026-10')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Davomat:")

    def test_admin_group_detail_displays_attendance_percentages(self):
        """admin_group_detail sahifasida guruh va har bir o'quvchi davomat foizlari to'g'ri hisoblanadi va ko'rsatiladi."""
        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse('admin_group_detail', args=[self.group1.id]) + '?month=2026-10')
        self.assertEqual(resp.status_code, 200)

        # Context tekshiruvi: Guruh umumiy davomati
        group_att = resp.context['group_attendance']
        self.assertEqual(group_att['total_records'], 20)
        self.assertEqual(group_att['present_records'], 18)
        self.assertEqual(group_att['absent_records'], 2)
        self.assertEqual(group_att['percentage'], 90.0)
        self.assertEqual(resp.context['group_attendance_percentage'], 90.0)

        # O'quvchilar alohida foizlari (2026-10 da MWF bo'yicha 13 ta rejalashtirilgan dars)
        active_students = resp.context['timeslots'][0].active_students
        st_map = {s.id: s for s in active_students}
        # student1: 8/13 = 61.5% -> 62% (8/13)
        self.assertEqual(st_map[self.student1.id].attendance_percentage, 61.5)
        self.assertEqual(st_map[self.student1.id].attendance_present_count, 8)
        self.assertEqual(st_map[self.student1.id].attendance_total_count, 13)
        # student2: 10/13 = 76.9% -> 77% (10/13)
        self.assertEqual(st_map[self.student2.id].attendance_percentage, 76.9)
        self.assertEqual(st_map[self.student2.id].attendance_present_count, 10)
        self.assertEqual(st_map[self.student2.id].attendance_total_count, 13)

        # HTML sahifasida guruh va o'quvchilar foizlari aks etganligi (aniq raqamli ko'rsatkich formatida)
        self.assertContains(resp, "Guruh davomati:")
        self.assertContains(resp, "62% (8/13)")
        self.assertContains(resp, "77% (10/13)")
        self.assertContains(resp, "(18/20)")

    def test_admin_group_detail_zero_records_edge_case(self):
        """Yo'qlama yo'q oyda guruh va o'quvchilar davomati xatosiz 0% ko'rsatiladi."""
        self.client.force_login(self.admin_user)
        # 2026-11 oyida davomat qaydlari yo'q (13 ta rejalashtirilgan dars bor -> 0% (0/13))
        resp = self.client.get(reverse('admin_group_detail', args=[self.group1.id]) + '?month=2026-11')
        self.assertEqual(resp.status_code, 200)

        group_att = resp.context['group_attendance']
        self.assertEqual(group_att['total_records'], 0)
        self.assertEqual(group_att['percentage'], 0.0)

        active_students = resp.context['timeslots'][0].active_students
        for s in active_students:
            self.assertEqual(s.attendance_percentage, 0.0)
            self.assertEqual(s.attendance_total_count, 13)

        self.assertContains(resp, "0% (0/13)")
        self.assertNotContains(resp, "100% (")

    def test_teacher_dashboard_displays_attendance_percentages(self):
        """teacher_dashboard sahifasida ham guruh va o'quvchilar davomat foizlari to'g'ri chiqadi."""
        self.client.force_login(self.teacher_user)
        resp = self.client.get(reverse('teacher_dashboard') + f'?group_id={self.group1.id}&month=2026-10')
        self.assertEqual(resp.status_code, 200)

        self.assertEqual(resp.context['group_attendance_percentage'], 90.0)
        self.assertContains(resp, "Davomat:")
        self.assertContains(resp, "62% (8/13)")
        self.assertContains(resp, "77% (10/13)")
        self.assertContains(resp, "(18/20)")

    def test_teacher_dashboard_zero_records_not_100_percent(self):
        """Yo'qlama bo'lmagan oyda teacher_dashboard da 0% (0/13) chiqadi, 100% emas."""
        self.client.force_login(self.teacher_user)
        resp = self.client.get(reverse('teacher_dashboard') + f'?group_id={self.group1.id}&month=2026-11')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['group_attendance_percentage'], 0.0)
        self.assertContains(resp, "0% (0/13)")
        self.assertNotContains(resp, "100% (")

    def test_compute_student_attendance_stats_empty_and_invalid(self):
        """Bo'sh yoki noto'g'ri statusli davomat uchun foiz 0.0 qaytariladi (100% emas)."""
        from core.attendance_service import compute_student_attendance_stats

        empty_stats = compute_student_attendance_stats({})
        self.assertEqual(empty_stats['percentage'], 0.0)
        self.assertEqual(empty_stats['total_count'], 0)
        self.assertFalse(empty_stats['has_records'])

        invalid_stats = compute_student_attendance_stats({1: '', 2: 'unknown'})
        self.assertEqual(invalid_stats['percentage'], 0.0)
        self.assertEqual(invalid_stats['total_count'], 0)
        self.assertFalse(invalid_stats['has_records'])

    def test_attendance_mark_api_returns_0_percent_when_cleared(self):
        """AJAX orqali davomat belgilanganda jadvaldagi jami oylik darslarga nisbatan hisoblaydi."""
        from core.schedule_helper import count_scheduled_classes_in_month
        today = date.today()
        today_str = today.strftime('%Y-%m-%d')
        expected_total = count_scheduled_classes_in_month(self.ts1.days, today.year, today.month)
        expected_pct = round((1 / expected_total) * 100, 2)
        expected_display = f"{int(round(expected_pct))}% (1/{expected_total})"
        self.client.force_login(self.admin_user)

        # 1. Present deb belgilash -> jadvaldagi oylik jami darslar soniga nisbatan (1/13 = 8% emas, 1/1 = 100% emas!)
        resp1 = self.client.post(reverse('admin_attendance_mark'), {
            'student_id': self.student1.id,
            'date': today_str,
            'status': 'present',
        })
        self.assertEqual(resp1.status_code, 200)
        data1 = resp1.json()
        self.assertEqual(data1['student_attendance']['percentage'], expected_pct)
        self.assertEqual(data1['student_attendance']['total_count'], expected_total)
        self.assertEqual(data1['student_attendance']['display'], expected_display)

        # 2. Belgini tozalash (status='') -> 0% qaytishi kerak (100% emas!)
        resp2 = self.client.post(reverse('admin_attendance_mark'), {
            'student_id': self.student1.id,
            'date': today_str,
            'status': '',
        })
        self.assertEqual(resp2.status_code, 200)
        data2 = resp2.json()
        self.assertEqual(data2['student_attendance']['percentage'], 0.0)
        self.assertEqual(data2['student_attendance']['total_count'], expected_total)
        self.assertEqual(data2['student_attendance']['display'], f'0% (0/{expected_total})')

    def test_single_present_mark_uses_monthly_scheduled_classes_denominator(self):
        """
        Guruhda oy davomida 12 ta rejalashtirilgan dars (Seshanba/Payshanba/Shanba, 2026-11)
        bo'lsa va hozircha faqat 1 ta darsga '+' (masalan 11.11) qo'yilgan bo'lsa,
        foiz 1/1 = 100% EMAS, balki 1/12 = 8% (1/12) ko'rinishida chiqishi kerak.
        """
        nov_student = Student.objects.create(
            first_name='Sardor',
            last_name='Bekzodov',
            phone_1='998909998877',
            time_slot=self.ts2,
            joined_date=date(2026, 11, 1),
        )
        Attendance.objects.bulk_create([
            Attendance(student=nov_student, date=date(2026, 11, 11), status='present'),
        ])

        # 1. Backend calculate_student_monthly_attendance funksiyasi (1 / 12 = 8.33%)
        from core.attendance_service import calculate_student_monthly_attendance
        stats = calculate_student_monthly_attendance(nov_student, 2026, 11)
        self.assertEqual(stats['present_classes'], 1)
        self.assertEqual(stats['total_classes'], 12)
        self.assertEqual(stats['absent_classes'], 11)
        self.assertEqual(stats['percentage'], 8.33)

        # 2. admin_group_detail sahifasi: talaba ustunida 8% (1/12) ko'rsatilishi, 100% (1/1) emas
        self.client.force_login(self.admin_user)
        resp_admin = self.client.get(reverse('admin_group_detail', args=[self.group2.id]) + '?month=2026-11')
        self.assertEqual(resp_admin.status_code, 200)
        admin_students = {s.id: s for s in resp_admin.context['timeslots'][0].active_students}
        self.assertEqual(admin_students[nov_student.id].attendance_present_count, 1)
        self.assertEqual(admin_students[nov_student.id].attendance_total_count, 12)
        self.assertEqual(admin_students[nov_student.id].attendance_percentage, 8.3)
        self.assertContains(resp_admin, '8% (1/12)')

        # 3. teacher_dashboard sahifasi
        self.client.force_login(self.teacher_user)
        resp_teacher = self.client.get(reverse('teacher_dashboard') + f'?group_id={self.group2.id}&month=2026-11')
        self.assertEqual(resp_teacher.status_code, 200)
        self.assertContains(resp_teacher, '8% (1/12)')

        # 4. Excel eksport funksiyasi
        self.client.force_login(self.admin_user)
        resp_excel = self.client.get(reverse('admin_group_export_excel', args=[self.group2.id]) + '?month=2026-11')
        self.assertEqual(resp_excel.status_code, 200)
        import io
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(resp_excel.content))
        ws = wb.active
        row_values = []
        for row in ws.iter_rows(min_row=4, values_only=True):
            if row and row[1] and 'Sardor' in str(row[1]):
                row_values = list(row)
                break
        self.assertTrue(row_values, "O'quvchi Excel jadvalida topilmadi")
        self.assertEqual(row_values[5], '8%')
        self.assertEqual(row_values[6], '1/12')


class GroupAttendanceExcelExportTests(TestCase):
    """Guruh oylik davomatini Excel eksport qilish funksiyasi testlari."""

    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser(
            username='admin_excel_test', password='Password123'
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='teacher_excel_test', password='Password123', role='teacher'
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Shahnoza',
            last_name='Karimova',
            generated_login='teacher_excel_test',
            generated_password='Password123',
        )
        self.group = Group.objects.create(
            name='Fizika 101',
            subject='Fizika',
            teacher=self.teacher,
        )
        self.ts = TimeSlot.objects.create(
            group=self.group,
            days='Dushanba, Chorshanba, Juma',
            start_time='14:00',
            end_time='15:30',
        )
        self.student1 = Student.objects.create(
            first_name='Jasur',
            last_name='Toshmatov',
            phone_1='+998901234567',
            payment_rate=450000,
            time_slot=self.ts,
            joined_date=date(2026, 10, 1),
            is_active=True,
        )
        self.student2 = Student.objects.create(
            first_name='Dilnoza',
            last_name='Ergasheva',
            phone_1='+998939876543',
            payment_rate=450000,
            time_slot=self.ts,
            joined_date=date(2026, 10, 1),
            is_active=True,
        )
        # 2026 yil oktyabr (31 kun) uchun davomat:
        # student1: 8 kelgan (+), 2 kelmagan (-) -> 80% (8/10)
        records = []
        oct_days = [1, 2, 5, 7, 9, 12, 14, 16, 19, 21]
        for idx, day in enumerate(oct_days):
            st1_status = 'absent' if idx in (8, 9) else 'present'
            records.append(Attendance(
                student=self.student1,
                date=date(2026, 10, day),
                status=st1_status,
            ))
            # student2: barchasiga kelgan (+) -> 100% (10/10)
            records.append(Attendance(
                student=self.student2,
                date=date(2026, 10, day),
                status='present',
            ))
        Attendance.objects.bulk_create(records)

    def test_admin_group_export_excel_success(self):
        """Admin guruh sahifasidagi Excel eksport dinamik sana ustunlari va ko'rsatkichlarni to'g'ri shakllantiradi."""
        import openpyxl
        from io import BytesIO

        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse('admin_group_export_excel', args=[self.group.id]) + '?month=2026-10')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        self.assertIn('Davomat_Fizika_101_2026-10.xlsx', resp['Content-Disposition'])

        # Excel faylni o'qish
        wb = openpyxl.load_workbook(BytesIO(resp.content))
        ws = wb.active

        # Sarlavha satrlari
        self.assertIn("FIZIKA 101 GURUHI DAVOMAT JURNALI", str(ws['A1'].value))
        self.assertIn("2026-10", str(ws['A2'].value))

        # Jadval ustun sarlavhalari (Row 3)
        headers = [ws.cell(row=3, column=c).value for c in range(1, 39)]
        self.assertEqual(headers[0], "№")
        self.assertEqual(headers[1], "F.I.O")
        self.assertEqual(headers[2], "Telefon raqami")
        self.assertEqual(headers[3], "Kelgan sana")
        self.assertEqual(headers[4], "To'lov tarifi")
        self.assertEqual(headers[5], "Davomat foizi")
        self.assertEqual(headers[6], "Keldi / Jami")

        # Oktyabr oyining barcha 31 kuni dinamik ustun sifatida mavjudligi
        self.assertEqual(headers[7], "01.10")
        self.assertEqual(headers[8], "02.10")
        self.assertEqual(headers[37], "31.10")
        self.assertEqual(len(headers), 7 + 31)

        # O'quvchilar qatorlari (Row 4 va Row 5)
        # O'quvchilar ism-familiyasi bo'yicha saralangan: Dilnoza, Jasur
        row4_name = ws.cell(row=4, column=2).value
        row5_name = ws.cell(row=5, column=2).value

        if "Dilnoza" in row4_name:
            dilnoza_row, jasur_row = 4, 5
        else:
            dilnoza_row, jasur_row = 5, 4

        # Dilnoza: 10 present / 13 scheduled classes in Oct 2026 -> 77% va 10/13
        self.assertEqual(ws.cell(row=dilnoza_row, column=6).value, "77%")
        self.assertEqual(ws.cell(row=dilnoza_row, column=7).value, "10/13")

        # Jasur: 8 present / 13 scheduled classes in Oct 2026 -> 62% va 8/13
        self.assertEqual(ws.cell(row=jasur_row, column=6).value, "62%")
        self.assertEqual(ws.cell(row=jasur_row, column=7).value, "8/13")

        # Jasurning kunlik belgilari tekshiruvi:
        # 1-oktyabr (ustun 8) -> '+'
        self.assertEqual(ws.cell(row=jasur_row, column=8).value, "+")
        # 21-oktyabr (ustun 7 + 21 = 28) -> '-' (absent)
        self.assertEqual(ws.cell(row=jasur_row, column=28).value, "-")
        # Dars o'tkazilmagan kun, masalan 3-oktyabr (ustun 10) -> bo'sh katak (None yoki "")
        self.assertIn(ws.cell(row=jasur_row, column=10).value, (None, ""))

        # Jami / Xulosa qatori (Row 6)
        self.assertEqual(ws.cell(row=6, column=2).value, "JAMI / GURUH DAVOMATI:")
        self.assertEqual(ws.cell(row=6, column=6).value, "90%")
        self.assertEqual(ws.cell(row=6, column=7).value, "18/20")

    def test_teacher_export_excel_with_group_attendance(self):
        """O'qituvchi o'z kabinetidan guruh bo'yicha Excel eksport qilganda ham yo'qlama jurnali chiqadi."""
        import openpyxl
        from io import BytesIO

        self.client.force_login(self.teacher_user)
        resp = self.client.get(reverse('teacher_export_excel') + f'?group_id={self.group.id}&month=2026-10')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Davomat_Fizika_101_2026-10.xlsx', resp['Content-Disposition'])

        wb = openpyxl.load_workbook(BytesIO(resp.content))
        ws = wb.active
        self.assertIn("FIZIKA 101 GURUHI DAVOMAT JURNALI", str(ws['A1'].value))

    def test_admin_group_export_excel_zero_records_edge_case(self):
        """Davomat qilinmagan oy uchun Excel xatoliksiz 0% va bo'sh kataklar bilan yuklanadi."""
        import openpyxl
        from io import BytesIO

        self.client.force_login(self.admin_user)
        # 2026-11 oyi uchun davomat mavjud emas
        resp = self.client.get(reverse('admin_group_export_excel', args=[self.group.id]) + '?month=2026-11')
        self.assertEqual(resp.status_code, 200)

        wb = openpyxl.load_workbook(BytesIO(resp.content))
        ws = wb.active
        # Noyabr (30 kun): 7 + 30 = 37 ustun
        self.assertEqual(ws.cell(row=3, column=37).value, "30.11")
        # O'quvchi davomati 0% va 0/13 (Noyabrda 13 ta rejalashtirilgan dars bor), guruh jami 0/0
        self.assertEqual(ws.cell(row=4, column=6).value, "0%")
        self.assertEqual(ws.cell(row=4, column=7).value, "0/13")
        self.assertEqual(ws.cell(row=6, column=6).value, "0%")
        self.assertEqual(ws.cell(row=6, column=7).value, "0/0")

    def test_admin_group_export_excel_permission_denied(self):
        """Tizimga kirmagan foydalanuvchi Excelni yuklay olmaydi."""
        resp = self.client.get(reverse('admin_group_export_excel', args=[self.group.id]))
        # admin_required login yoki home sahifasiga yo'naltiradi
        self.assertEqual(resp.status_code, 302)


class StudentSoftDeleteTests(TestCase):
    """O'quvchilar uchun Soft Delete va kaskad o'chirishdan himoya testlari."""

    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser(
            username='admin_soft_del', password='Password123'
        )
        self.group = Group.objects.create(name='Ingliz tili A1', subject='Ingliz tili')
        self.ts = TimeSlot.objects.create(
            group=self.group,
            days='Dushanba, Chorshanba, Juma',
            start_time='10:00',
            end_time='11:30',
        )
        self.student = Student.objects.create(
            first_name='Aziz',
            last_name='Karimov',
            phone_1='+998901112233',
            payment_rate=400000,
            time_slot=self.ts,
            joined_date=date(2026, 11, 1),
        )
        self.att = Attendance.objects.create(
            student=self.student,
            date=date.today(),
            status='present',
        )
        self.payment = MonthlyPayment.objects.create(
            student=self.student,
            month='2026-11',
            amount_paid=400000,
            status='paid',
        )

    def test_model_and_queryset_delete_perform_soft_delete(self):
        """student.delete() va QuerySet.delete() bazadan jismonan o'chirmaydi va kaskadni oldini oladi."""
        self.student.delete()

        # Default managerda ko'rinmaydi
        self.assertFalse(Student.objects.filter(id=self.student.id).exists())
        self.assertEqual(self.ts.students.count(), 0)

        # Bazada (all_objects) saqlanib qoladi, is_deleted=True, is_active=False
        saved = Student.all_objects.get(id=self.student.id)
        self.assertTrue(saved.is_deleted)
        self.assertFalse(saved.is_active)
        self.assertIsNotNone(saved.deleted_at)

        # Attendance va MonthlyPayment yozuvlari CASCADE bilan o'chib ketmaydi
        self.assertTrue(Attendance.objects.filter(id=self.att.id).exists())
        self.assertTrue(MonthlyPayment.objects.filter(id=self.payment.id).exists())
        self.assertEqual(self.att.student.id, self.student.id)

        # Qayta tiklash (restore)
        saved.restore()
        self.assertTrue(Student.objects.filter(id=self.student.id).exists())
        self.assertFalse(saved.is_deleted)
        self.assertTrue(saved.is_active)

        # QuerySet.delete() ham soft-delete bajaradi
        Student.objects.filter(id=self.student.id).delete()
        self.assertFalse(Student.objects.filter(id=self.student.id).exists())
        saved_after_qs = Student.all_objects.get(id=self.student.id)
        self.assertTrue(saved_after_qs.is_deleted)
        self.assertTrue(Attendance.objects.filter(id=self.att.id).exists())

    def test_admin_deleted_student_delete_permanent_uses_soft_delete(self):
        """Arxivdan o'chirish tugmasi ham o'quvchi va to'lov/davomat tarixini bazadan yo'q qilmaydi."""
        self.client.force_login(self.admin_user)
        # Avval arxivga o'tkazamiz
        self.client.post(reverse('admin_student_delete', args=[self.student.id]), {
            'reason': 'Test arxivlash',
        })
        ds = DeletedStudent.objects.get(student_id=self.student.id)

        # Arxivdan o'chirish so'rovi
        resp = self.client.post(reverse('admin_deleted_student_delete_permanent', args=[ds.id]))
        self.assertEqual(resp.status_code, 302)

        # DeletedStudent yozuvi arxivdan ketadi, lekin Student bazada soft-deleted bo'lib qoladi
        self.assertFalse(DeletedStudent.objects.filter(id=ds.id).exists())
        self.assertFalse(Student.objects.filter(id=self.student.id).exists())
        saved = Student.all_objects.get(id=self.student.id)
        self.assertTrue(saved.is_deleted)
        self.assertFalse(saved.is_active)
        self.assertTrue(Attendance.objects.filter(id=self.att.id).exists())
        self.assertTrue(MonthlyPayment.objects.filter(id=self.payment.id).exists())

    def test_deleting_last_timeslot_archives_students_instead_of_orphaning(self):
        """Guruhdagi oxirgi TimeSlot o'chirilganda o'quvchilar yetim qolmasdan arxivlanadi."""
        self.client.force_login(self.admin_user)
        resp = self.client.post(reverse('admin_timeslot_delete', args=[self.ts.id]))
        self.assertEqual(resp.status_code, 302)

        self.assertTrue(Student.all_objects.filter(id=self.student.id).exists())
        saved = Student.all_objects.get(id=self.student.id)
        self.assertFalse(saved.is_active)
        self.assertFalse(saved.is_deleted)
        self.assertTrue(DeletedStudent.objects.filter(student_id=self.student.id).exists())


class SmsPaymentReminderAndPublicPaymentTests(TestCase):
    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser(
            username='sms_admin',
            password='AdminPass123',
            role='admin',
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='sms_teacher',
            password='TeacherPass123',
            role='teacher',
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Anvar',
            last_name='Ustoz',
            generated_login='sms_teacher',
            generated_password='TeacherPass123',
        )
        self.group = Group.objects.create(
            name='Matematika Test',
            subject='Matematika',
            teacher=self.teacher,
        )
        self.ts = TimeSlot.objects.create(
            group=self.group,
            days='Dushanba-Chorshanba-Juma',
            start_time='10:00',
            end_time='12:00',
        )
        self.paid_student = Student.objects.create(
            first_name='Jasur',
            last_name='Toshev',
            phone_1='+998909876543',
            time_slot=self.ts,
            payment_rate=450000,
            student_type='paid',
        )
        self.mahalla_student = Student.objects.create(
            first_name='Shokir',
            last_name='Imtiyozov',
            phone_1='+998911112233',
            time_slot=self.ts,
            payment_rate=450000,
            student_type='mahalla',
            is_local=True,
        )

    def test_student_uuid_and_payment_url(self):
        """Student UUID generatsiya qilingan bo'lishi va payment_url to'g'ri shakllanishi kerak."""
        self.assertIsNotNone(self.paid_student.uuid)
        self.assertIn(str(self.paid_student.uuid), self.paid_student.payment_url)
        self.assertTrue(self.paid_student.payment_url.startswith('https://hummokids.uz/pay/'))

    def test_public_payment_view_unpaid_student(self):
        """To'lanmagan o'quvchi uchun public to'lov sahifasi 200 qaytaradi va tahrirlanadigan summa maydoni ko'rsatiladi."""
        url = reverse('public_student_payment', args=[self.paid_student.uuid])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Jasur Toshev')
        self.assertContains(resp, 'Matematika Test')
        self.assertContains(resp, '450 000')
        self.assertContains(resp, 'id="paymentAmountInput"')
        self.assertContains(resp, 'name="amount"')

    def test_public_payment_view_paid_student(self):
        """To'lagan o'quvchi uchun to'lov qabul qilinganligi va Telegram chek havolasi ko'rsatiladi."""
        curr_month = timezone.now().strftime('%Y-%m')
        MonthlyPayment.objects.create(
            student=self.paid_student,
            month=curr_month,
            amount_paid='450000',
            status='paid',
        )
        url = reverse('public_student_payment', args=[self.paid_student.uuid])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "To'lov muvaffaqiyatli qabul qilindi")
        self.assertContains(resp, "Chekni Telegram'ga yuborish")
        self.assertContains(resp, 'target="_blank"')
        self.assertContains(resp, 'rel="noopener noreferrer"')
        self.assertIn('telegram_receipt_url', resp.context)

    def test_public_payment_post_submission_and_telegram_link(self):
        """To'lov sahifasida ota-ona to'lovni yuborganda MonthlyPayment saqlanadi va Telegram chek havolasi beriladi."""
        url = reverse('public_student_payment', args=[self.paid_student.uuid])
        resp = self.client.post(url, {
            'amount': '350000',
            'payment_type': 'click',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], 'submitted')
        self.assertEqual(data['amount'], 350000)
        self.assertIn('telegram_receipt_url', data)
        self.assertIn('t.me', data['telegram_receipt_url'])

        # Bazada MonthlyPayment yaratilganini tekshirish
        curr_month = timezone.now().strftime('%Y-%m')
        mp = MonthlyPayment.objects.get(student=self.paid_student, month=curr_month)
        self.assertEqual(mp.amount_paid, '350000')
        self.assertEqual(mp.payment_type, 'click')

    def test_public_payment_view_mahalla_student(self):
        """Mahalla o'quvchisi uchun imtiyozli ekanligi va to'lov talab etilmasligi ko'rsatiladi."""
        url = reverse('public_student_payment', args=[self.mahalla_student.uuid])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Imtiyozli (Mahalla)")

    @override_settings(TEST_SMS_PHONE='+998901234567', SMS_ENABLED=False, SMS_INCLUDE_PAYMENT_LINK=True)
    def test_send_test_payment_reminder_strictly_to_test_phone(self):
        """Sinov SMS faqat TEST_SMS_PHONE ga yuboriladi va to'lov havolasini o'z ichiga oladi."""
        from core.eskiz_service import send_test_payment_reminder
        from core.models import SMSLog

        curr_month = timezone.now().strftime('%Y-%m')
        res = send_test_payment_reminder(
            student_id=self.paid_student.id,
            month_str=curr_month,
        )
        self.assertTrue(res['success'])
        self.assertEqual(res['test_phone'], '998901234567')
        self.assertIn(str(self.paid_student.uuid), res['message'])
        self.assertIn(self.paid_student.payment_url, res['message'])

        # O'quvchining shaxsiy raqamiga (998909876543) emas, faqat test raqamiga yozilgan
        log = SMSLog.objects.filter(student=self.paid_student, month=curr_month).last()
        self.assertIsNotNone(log)
        self.assertEqual(log.phone, '998901234567')

    @override_settings(SMS_ENABLED=False)
    def test_bulk_sms_skips_mahalla_students(self):
        """Ommaviy SMS yuborishda faqat to'lovli o'quvchilar olinadi, mahalla o'quvchisi mutlaqo o'tkazib yuboriladi."""
        from core.eskiz_service import send_payment_reminders_to_paid_students
        from core.models import SMSLog

        curr_month = timezone.now().strftime('%Y-%m')
        summary = send_payment_reminders_to_paid_students(
            month_str=curr_month,
            group_id=self.group.id,
            force=True,
        )
        self.assertGreaterEqual(summary['sent'], 1)
        self.assertTrue(SMSLog.objects.filter(student=self.paid_student).exists())
        self.assertFalse(SMSLog.objects.filter(student=self.mahalla_student).exists())

    @override_settings(TEST_SMS_PHONE='+998901234567', SMS_ENABLED=False)
    def test_admin_send_test_sms_view(self):
        """Admin paneldan sinov SMS yuborish POST so'rovi to'g'ri ishlaydi."""
        self.client.force_login(self.admin_user)
        resp = self.client.post(reverse('admin_send_test_sms'), {
            'student_id': self.paid_student.id,
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertIn('998901234567', data['message'])

    @override_settings(SMS_ENABLED=False)
    def test_admin_send_payment_reminders_view_action_test_and_bulk(self):
        """admin_send_payment_reminders endpointi action='test' va action='bulk' ni to'g'ri boshqaradi."""
        self.client.force_login(self.admin_user)

        # 1. Action = 'test'
        resp_test = self.client.post(reverse('admin_send_payment_reminders'), {
            'action': 'test',
            'student_id': self.paid_student.id,
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp_test.status_code, 200)
        self.assertTrue(resp_test.json()['success'])

        # 2. Action = 'bulk'
        resp_bulk = self.client.post(reverse('admin_send_payment_reminders'), {
            'action': 'bulk',
            'group_id': self.group.id,
            'force': '1',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp_bulk.status_code, 200)
        data_bulk = resp_bulk.json()
        self.assertTrue(data_bulk['success'])
        self.assertIn('summary', data_bulk)

    @override_settings(SMS_INCLUDE_PAYMENT_LINK=True)
    def test_custom_template_placeholders_and_auto_payment_link(self):
        """Maxsus shablon dinamik placeholderlarni almashtirishi va to'lov havolasini avtomatik qo'shishi kerak."""
        from core.sms_service import build_tuition_reminder_text

        tpl = "Salom, {student_name}! {course_name} kursingiz uchun {month} oyi to'lovi: {amount} so'm."
        result = build_tuition_reminder_text(
            self.paid_student,
            month_str='2026-11',
            custom_template=tpl,
        )
        self.assertIn('Jasur Toshev', result)
        self.assertIn('Matematika', result)
        self.assertIn('450 000', result)
        self.assertIn('Noyabr', result)
        # To'lov havolasi avtomatik tarzda oxiriga qo'shilgan bo'lishi kerak
        self.assertIn(self.paid_student.payment_url, result)
        self.assertIn("To'lov havolasi:", result)

    @override_settings(TEST_SMS_PHONE='+998901234567', SMS_ENABLED=False, SMS_INCLUDE_PAYMENT_LINK=True)
    def test_custom_message_sent_to_test_sms(self):
        """Admin tahrirlagan custom_message sinov SMS rejimiga to'liq yetib borishi kerak."""
        from core.models import SMSLog

        self.client.force_login(self.admin_user)
        custom_txt = "Maxsus eslatma: {student_name} uchun to'lov summasi {amount} so'm."
        resp = self.client.post(reverse('admin_send_payment_reminders'), {
            'action': 'test',
            'student_id': self.paid_student.id,
            'custom_message': custom_txt,
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)

        log = SMSLog.objects.filter(phone='998901234567').last()
        self.assertIsNotNone(log)
        self.assertIn('Jasur Toshev', log.message)
        self.assertIn('450 000', log.message)
        self.assertIn(self.paid_student.payment_url, log.message)

    @override_settings(SMS_ENABLED=False, SMS_INCLUDE_PAYMENT_LINK=True)
    def test_custom_message_sent_to_bulk_sms(self):
        """Admin tahrirlagan custom_message ommaviy SMS rejimida har bir o'quvchiga o'z ma'lumotlari bilan borishi kerak."""
        from core.models import SMSLog

        self.client.force_login(self.admin_user)
        custom_txt = "Eslatma: {student_name} - {amount} so'm."
        resp = self.client.post(reverse('admin_send_payment_reminders'), {
            'action': 'bulk',
            'group_id': self.group.id,
            'force': '1',
            'custom_message': custom_txt,
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)

        log = SMSLog.objects.filter(student=self.paid_student).last()
        self.assertIsNotNone(log)
        self.assertIn('Jasur Toshev', log.message)
        self.assertIn('450 000', log.message)
        self.assertIn(self.paid_student.payment_url, log.message)

    @override_settings(SMS_ENABLED=False, SMS_INCLUDE_PAYMENT_LINK=True)
    def test_per_group_sms_strictly_targets_unpaid_debtors_in_group(self):
        """Guruh bo'yicha SMS yuborilganda faqat shu guruhdagi to'lamagan qarzdorlar olinadi;
        to'laganlar, mahalla o'quvchilari va boshqa guruh o'quvchilari mutlaqo kiritilmaydi."""
        from core.eskiz_service import send_payment_reminders_to_paid_students
        from core.models import SMSLog, MonthlyPayment, Group, TimeSlot, Student

        curr_month = timezone.now().strftime('%Y-%m')

        # 1. Shu guruhdagi to'lovni to'liq to'lagan o'quvchi
        paid_up_student = Student.objects.create(
            first_name='Alisher',
            last_name='To\'laganov',
            phone_1='+998931234567',
            time_slot=self.ts,
            payment_rate=450000,
            student_type='paid',
        )
        MonthlyPayment.objects.create(
            student=paid_up_student,
            month=curr_month,
            amount_paid='450000',
            status='paid',
        )

        # 2. Boshqa (2-chi) guruhdagi qarzdor o'quvchi
        group2 = Group.objects.create(name='Fizika Test', subject='Fizika', teacher=self.teacher)
        ts2 = TimeSlot.objects.create(group=group2, days='Seshanba-Payshanba', start_time='14:00', end_time='16:00')
        other_group_debtor = Student.objects.create(
            first_name='Bobur',
            last_name='Boshqayev',
            phone_1='+998949876543',
            time_slot=ts2,
            payment_rate=400000,
            student_type='paid',
        )

        # self.paid_student hali to'lamagan (qarzdor)
        # self.mahalla_student - mahalla
        # paid_up_student - to'lagan
        # other_group_debtor - boshqa guruhda

        summary = send_payment_reminders_to_paid_students(
            month_str=curr_month,
            group_id=self.group.id,
            force=True,
        )

        # Faqat self.paid_student ga SMS borgan bo'lishi kerak
        self.assertEqual(summary['sent'], 1)

        # Qarzdor o'quvchiga SMS ketgan
        self.assertTrue(SMSLog.objects.filter(student=self.paid_student).exists())
        debtor_log = SMSLog.objects.filter(student=self.paid_student).last()
        self.assertIn(self.paid_student.payment_url, debtor_log.message)

        # To'lagan o'quvchiga SMS ketmagan
        self.assertFalse(SMSLog.objects.filter(student=paid_up_student).exists())

        # Mahalla o'quvchisiga SMS ketmagan
        self.assertFalse(SMSLog.objects.filter(student=self.mahalla_student).exists())

        # Boshqa guruh qarzdoriga SMS ketmagan
        self.assertFalse(SMSLog.objects.filter(student=other_group_debtor).exists())

    @override_settings(SMS_ENABLED=False)
    def test_per_group_sms_via_admin_view(self):
        """admin_send_payment_reminders view orqali group_id berilganda guruh qarzdorlariga yuborish."""
        self.client.force_login(self.admin_user)
        curr_month = timezone.now().strftime('%Y-%m')

        resp = self.client.post(reverse('admin_send_payment_reminders'), {
            'action': 'bulk',
            'group_id': self.group.id,
            'month': curr_month,
            'force': '1',
            'custom_message': "Hurmatli ota-ona! {student_name}ning to'lovi {amount} so'm.",
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertIn('summary', data)
        self.assertEqual(data['summary']['sent'], 1)

    @override_settings(SMS_ENABLED=True)
    def test_admin_send_payment_reminders_catches_exception_and_returns_json(self):
        """Kutilmagan xatolik yuz berganda HTML 500 o'rniga toza JSON status='error' qaytishi kerak."""
        self.client.force_login(self.admin_user)
        with mock.patch('core.eskiz_service.send_payment_reminders_to_paid_students', side_effect=RuntimeError("Eskiz API ulanish uzildi")):
            resp = self.client.post(reverse('admin_send_payment_reminders'), {
                'action': 'bulk',
                'group_id': self.group.id,
                'ajax': '1',
            }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertFalse(data['success'])
            self.assertEqual(data['status'], 'error')
            self.assertIn('Eskiz API ulanish uzildi', data['message'])

    @override_settings(SMS_ENABLED=True)
    def test_admin_send_test_sms_catches_exception_and_returns_json(self):
        """Sinov SMS da xatolik bo'lsa, toza JSON status='error' qaytadi."""
        self.client.force_login(self.admin_user)
        with mock.patch('core.eskiz_service.send_test_payment_reminder', return_value={'success': False, 'error': 'Eskiz token muddati tugagan'}):
            resp = self.client.post(reverse('admin_send_payment_reminders'), {
                'action': 'test',
                'group_id': self.group.id,
                'ajax': '1',
            }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertFalse(data['success'])
            self.assertEqual(data['status'], 'error')
            self.assertIn('Eskiz token muddati tugagan', data['message'])

    @override_settings(SMS_ENABLED=True, ESKIZ_API_TOKEN='test_token')
    def test_send_eskiz_sms_timeout_handling(self):
        """Eskiz API ulanish vaqti tugaganda (ConnectTimeout) tizim qulamasligi va xatoni xavfsiz qaytarishi kerak."""
        from core.eskiz_service import send_eskiz_sms
        import requests

        with mock.patch('requests.post', side_effect=requests.exceptions.ConnectTimeout("Ulanish vaqti tugadi")):
            res = send_eskiz_sms('+998901234567', 'Test xabar')
            self.assertFalse(res['success'])
            self.assertEqual(res['status'], 'failed')
            self.assertIn('Timeout', res['error'])

    @override_settings(SMS_ENABLED=True, ESKIZ_API_TOKEN='test_token')
    def test_send_eskiz_sms_uses_session_and_timeout_tuple(self):
        """send_eskiz_sms session ni qayta ishlatishi va timeout=(5, 10) uzatishi kerak."""
        from core.eskiz_service import send_eskiz_sms, create_eskiz_session

        session = create_eskiz_session(pool_size=5)
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {'id': '12345', 'message': 'Waiting'}

        with mock.patch.object(session, 'post', return_value=mock_resp) as mock_post:
            res = send_eskiz_sms('+998901234567', 'Test xabar', session=session, timeout=(5, 10))
            self.assertTrue(res['success'])
            self.assertEqual(res['status'], 'sent')
            mock_post.assert_called_once()
            _, kwargs = mock_post.call_args
            self.assertEqual(kwargs.get('timeout'), (5, 10))
        session.close()

    @override_settings(SMS_ENABLED=True, ESKIZ_API_TOKEN='test_token')
    def test_bulk_reminders_parallel_execution_and_bulk_create(self):
        """Ko'p sonli qarzdorlar uchun ThreadPool va Session orqali tezkor jo'natilishi va SMSLog bulk yozilishi kerak."""
        from core.eskiz_service import send_payment_reminders_to_paid_students
        from core.models import SMSLog

        # Yana 10 ta to'lovli o'quvchi yaratamiz
        for i in range(10):
            Student.objects.create(
                first_name=f'Talaba_{i}',
                last_name='Sinovchi',
                phone_1=f'+9989000000{i:02d}',
                time_slot=self.ts,
                payment_rate=400000,
                student_type='paid',
            )

        with mock.patch('core.eskiz_service.send_eskiz_sms', return_value={'success': True, 'status': 'sent', 'message_id': 'bulk_test'}):
            summary = send_payment_reminders_to_paid_students(
                month_str='2026-11',
                group_id=self.group.id,
                force=True,
                debtors_only=False,
            )
            self.assertGreaterEqual(summary['sent'], 10)
            self.assertEqual(summary['failed'], 0)
            log_count = SMSLog.objects.filter(month='2026-11', status='sent').count()
            self.assertGreaterEqual(log_count, 10)

    @override_settings(SMS_ENABLED=False)
    def test_all_variants_of_mahalla_and_privileged_students_excluded_strictly(self):
        """Mahalla va imtiyozli o'quvchilar barcha variantlarda (is_local, student_type, to'lovdagi mahalla/imtiyoz)
        qarzdorlar va SMS yuborishdan (hatto force=True bo'lsa ham) mutlaqo chiqarib tashlanishi shart."""
        from core.eskiz_service import send_payment_reminders_to_paid_students
        from core.payment_views import _build_payments_data, filter_students_by_payment_status, get_active_students_qs
        from core.sms_service import send_tuition_reminders_batch
        from core.models import SMSLog, MonthlyPayment, Student

        curr_month = '2026-11'

        # 1. is_local=True lekin student_type='paid'
        st_local = Student.objects.create(
            first_name='Local',
            last_name='Mahallayev',
            phone_1='+998901110001',
            time_slot=self.ts,
            payment_rate=450000,
            student_type='paid',
            is_local=True,
        )

        # 2. student_type='mahalla' lekin is_local=False
        st_type_mahalla = Student.objects.create(
            first_name='Type',
            last_name='Imtiyozov',
            phone_1='+998901110002',
            time_slot=self.ts,
            payment_rate=450000,
            student_type='mahalla',
            is_local=False,
        )

        # 3. MonthlyPayment izohida yoki summasida 'mahalla' yozilgan
        st_pay_mahalla = Student.objects.create(
            first_name='Pay',
            last_name='Mahallayevich',
            phone_1='+998901110003',
            time_slot=self.ts,
            payment_rate=450000,
            student_type='paid',
            is_local=False,
        )
        MonthlyPayment.objects.create(
            student=st_pay_mahalla,
            month=curr_month,
            amount_paid='mahalla',
            notes="Mahalla komissiyasi qarori",
        )

        # 4. MonthlyPayment izohida 'imtiyoz' yozilgan
        st_pay_imtiyoz = Student.objects.create(
            first_name='Imtiyoz',
            last_name='Hakimov',
            phone_1='+998901110004',
            time_slot=self.ts,
            payment_rate=450000,
            student_type='paid',
            is_local=False,
        )
        MonthlyPayment.objects.create(
            student=st_pay_imtiyoz,
            month=curr_month,
            amount_paid='0',
            notes="Imtiyozli ro'yxatda",
        )

        # A) _build_payments_data da qarzdorlar (unpaid) ro'yxatiga kirmasligini tekshirish
        rows, stats = _build_payments_data(get_active_students_qs(group=self.group), curr_month, status_filter='unpaid')
        unpaid_ids = [r['student_id'] for r in rows]
        for st in (st_local, st_type_mahalla, st_pay_mahalla, st_pay_imtiyoz):
            self.assertNotIn(st.id, unpaid_ids, f"{st.first_name} qarzdorlar ro'yxatida bo'lmasligi kerak!")

        # B) filter_students_by_payment_status da ham kirmasligi
        unpaid_qs = filter_students_by_payment_status(get_active_students_qs(group=self.group), curr_month, status_filter='unpaid')
        unpaid_qs_ids = list(unpaid_qs.values_list('id', flat=True))
        for st in (st_local, st_type_mahalla, st_pay_mahalla, st_pay_imtiyoz):
            self.assertNotIn(st.id, unpaid_qs_ids, f"{st.first_name} filter_students_by_payment_status(unpaid) ga kirmasligi kerak!")

        # C) send_payment_reminders_to_paid_students da (force=True bo'lsa ham) SMS yuborilmasligi
        summary = send_payment_reminders_to_paid_students(
            month_str=curr_month,
            group_id=self.group.id,
            force=True,
            debtors_only=True,
        )
        for st in (st_local, st_type_mahalla, st_pay_mahalla, st_pay_imtiyoz):
            self.assertFalse(SMSLog.objects.filter(student=st).exists(), f"{st.first_name} ga SMSLog yozilmasligi kerak!")

        # D) send_tuition_reminders_batch orqali ham SMS bormasligi
        summary_batch = send_tuition_reminders_batch(month_str=curr_month, group_id=self.group.id, force=True)
        for st in (st_local, st_type_mahalla, st_pay_mahalla, st_pay_imtiyoz):
            self.assertFalse(SMSLog.objects.filter(student=st).exists())


class CallCenterDebtorsModuleTests(TestCase):
    def setUp(self):
        self.manager_user = CustomUser.objects.create_user(
            username='cc_manager',
            password='ManagerPass123',
            role='manager',
            first_name='Dilnoza',
            last_name='Menejerova',
        )
        self.manager = Manager.objects.create(
            user=self.manager_user,
            first_name='Dilnoza',
            last_name='Menejerova',
            phone='+998901112233',
            generated_login='cc_manager',
            generated_password='ManagerPass123',
            monthly_salary=3500000,
        )

        self.teacher_user = CustomUser.objects.create_user(
            username='cc_teacher',
            password='TeacherPass123',
            role='teacher',
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Nodir',
            last_name='Ustoz',
            generated_login='cc_teacher',
            generated_password='TeacherPass123',
        )

        self.group = Group.objects.create(
            name='Fizika Guruh 1',
            subject='Fizika',
            teacher=self.teacher,
        )
        self.ts = TimeSlot.objects.create(
            group=self.group,
            days='Seshanba-Payshanba-Shanba',
            start_time='14:00',
            end_time='16:00',
        )

        # 1. Qarzdor to'lovli o'quvchi
        self.unpaid_student = Student.objects.create(
            first_name='Temur',
            last_name='Bekov',
            phone_1='+998 90 555 44 33',
            time_slot=self.ts,
            payment_rate=400000,
            student_type='paid',
        )

        # 2. To'lovini to'liq qilgan o'quvchi
        self.paid_student = Student.objects.create(
            first_name='Sarvar',
            last_name='To\'laganov',
            phone_1='+998 90 777 88 99',
            time_slot=self.ts,
            payment_rate=400000,
            student_type='paid',
        )
        self.curr_month = timezone.now().strftime('%Y-%m')
        MonthlyPayment.objects.create(
            student=self.paid_student,
            month=self.curr_month,
            amount_paid='400000',
            status='paid',
        )

        # 3. Mahalla (imtiyozli) o'quvchi (qarzdorlar ro'yxatiga kirmasligi kerak)
        self.mahalla_student = Student.objects.create(
            first_name='Akbar',
            last_name='Imtiyozov',
            phone_1='+998 90 123 99 88',
            time_slot=self.ts,
            payment_rate=400000,
            student_type='mahalla',
            is_local=True,
        )

    def test_manager_can_access_debtors_call_center_page(self):
        """Menejer /call-center/debtors/ sahifasiga 200 OK bilan kira olishi kerak."""
        self.client.force_login(self.manager_user)
        resp = self.client.get(reverse('call_center_debtors'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Call Center')
        self.assertContains(resp, "Qarzdor O'quvchilarga Qo'ng'iroq Qilish")

    def test_unauthenticated_and_teacher_access_restricted(self):
        """Tizimga kirmagan foydalanuvchi va oddiy o'qituvchi kira olmasligi kerak."""
        # Anonim foydalanuvchi
        resp = self.client.get(reverse('call_center_debtors'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('admin-login', resp.url)

        # O'qituvchi teacher_dashboard ga yo'naltirilishi kerak
        self.client.force_login(self.teacher_user)
        resp_teacher = self.client.get(reverse('call_center_debtors'))
        self.assertRedirects(resp_teacher, reverse('teacher_dashboard'))

    def test_debtor_table_shows_unpaid_student_details_and_excludes_paid_and_mahalla(self):
        """Qarzdorlar jadvalida faqat to'lamagan o'quvchi ma'lumotlari (ism, guruh, tel, qarz summasi) ko'rinishi kerak."""
        self.client.force_login(self.manager_user)
        resp = self.client.get(reverse('call_center_debtors'), {'month': self.curr_month})
        self.assertEqual(resp.status_code, 200)

        # Qarzdor o'quvchi ko'rinishi kerak
        self.assertContains(resp, 'Temur Bekov')
        self.assertContains(resp, 'Fizika Guruh 1')
        self.assertContains(resp, '400 000')

        # To'lagan va mahalla o'quvchisi chiqmasligi kerak
        self.assertNotContains(resp, 'Sarvar To\'laganov')
        self.assertNotContains(resp, 'Akbar Imtiyozov')

    def test_click_to_call_tel_link_is_rendered(self):
        """Telefon raqami HTML tel: havolasi sifatida to'g'ri render bo'lishi kerak."""
        self.client.force_login(self.manager_user)
        resp = self.client.get(reverse('call_center_debtors'), {'month': self.curr_month})
        self.assertEqual(resp.status_code, 200)

        # tel:+998905554433 formatidagi havola mavjud bo'lishi kerak
        self.assertContains(resp, 'href="tel:+998905554433"')

    def test_update_debtor_call_status_to_notified(self):
        """'Xabar qilindi' bosilganda DebtorCallLog notified ga yangilanishi kerak."""
        from core.models import DebtorCallLog

        self.client.force_login(self.manager_user)
        resp = self.client.post(reverse('update_debtor_call_status'), {
            'student_id': self.unpaid_student.id,
            'month': self.curr_month,
            'status': 'notified',
            'note': 'Ertaga to\'laydi',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], 'notified')
        self.assertEqual(data['status_display'], 'Xabar qilindi')
        self.assertIn('counts', data)
        self.assertEqual(data['counts']['notified'], 1)
        self.assertEqual(data['counts']['pending'], 0)

        log = DebtorCallLog.objects.filter(student=self.unpaid_student, month=self.curr_month).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.status, 'notified')
        self.assertEqual(log.called_by, self.manager_user)
        self.assertEqual(log.note, 'Ertaga to\'laydi')

    def test_update_debtor_call_status_to_no_answer(self):
        """'Qayta chaqiruv' bosilganda DebtorCallLog no_answer ga yangilanishi kerak."""
        from core.models import DebtorCallLog

        self.client.force_login(self.manager_user)
        resp = self.client.post(reverse('update_debtor_call_status'), {
            'student_id': self.unpaid_student.id,
            'month': self.curr_month,
            'status': 'no_answer',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], 'no_answer')
        self.assertEqual(data['status_display'], 'Qayta chaqiruv')

        log = DebtorCallLog.objects.filter(student=self.unpaid_student, month=self.curr_month).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.status, 'no_answer')

    def test_isolation_no_payment_records_altered(self):
        """Qo'ng'iroq holati yangilanganda MonthlyPayment yoki Student stavkasiga mutlaqo tegilmasligi kerak."""
        from core.models import MonthlyPayment

        self.client.force_login(self.manager_user)
        initial_payments_count = MonthlyPayment.objects.count()

        resp = self.client.post(reverse('update_debtor_call_status'), {
            'student_id': self.unpaid_student.id,
            'month': self.curr_month,
            'status': 'notified',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)

        # MonthlyPayment soni o'zgarmagan (yangi to'lov qo'shilmagan)
        self.assertEqual(MonthlyPayment.objects.count(), initial_payments_count)
        self.assertFalse(MonthlyPayment.objects.filter(student=self.unpaid_student, month=self.curr_month).exists())

        # O'quvchining to'lov stavkasi o'zgarmagan
        self.unpaid_student.refresh_from_db()
        self.assertEqual(self.unpaid_student.payment_rate, 400000)

    def test_debtor_with_zero_rate_is_included_in_debtors_list(self):
        """To'lov stavkasi 0 bo'lgan lekin to'lamagan o'quvchi ham qarzdorlar ro'yxatida ko'rinishi kerak."""
        zero_rate_student = Student.objects.create(
            first_name='Zero',
            last_name='Stavkov',
            phone_1='+998 90 999 00 11',
            time_slot=self.ts,
            payment_rate=0,
            student_type='paid',
        )
        self.client.force_login(self.manager_user)
        resp = self.client.get(reverse('call_center_debtors'), {'month': self.curr_month})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Zero Stavkov')


class PaymentRequestAndMonitoringTests(TestCase):
    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser(
            username='pay_admin',
            password='AdminPass123',
            role='admin',
        )
        self.manager_user = CustomUser.objects.create_user(
            username='pay_manager',
            password='ManagerPass123',
            role='manager',
        )
        self.teacher_user = CustomUser.objects.create_user(
            username='pay_teacher',
            password='TeacherPass123',
            role='teacher',
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name='Dilshod',
            last_name='Muallim',
            generated_login='pay_teacher',
            generated_password='TeacherPass123',
        )
        self.group = Group.objects.create(
            name='Ingliz tili B2',
            subject='Ingliz tili',
            teacher=self.teacher,
        )
        self.ts = TimeSlot.objects.create(
            group=self.group,
            days='Seshanba-Payshanba-Shanba',
            start_time='14:00',
            end_time='16:00',
        )
        self.student = Student.objects.create(
            first_name='Alisher',
            last_name='Navoiy',
            phone_1='+998901234567',
            time_slot=self.ts,
            payment_rate=500000,
            student_type='paid',
        )
        self.curr_month = timezone.now().strftime('%Y-%m')

    def test_payment_request_model_unique_uuid(self):
        """PaymentRequest modeli unikal UUIDField ga ega va shaxsiy havola to'g'ri shakllanadi."""
        from core.models import PaymentRequest
        pr1 = PaymentRequest.objects.create(
            student=self.student,
            month=self.curr_month,
            amount=500000,
        )
        pr2 = PaymentRequest.objects.create(
            student=self.student,
            month='2026-10',
            amount=500000,
        )
        self.assertIsNotNone(pr1.uuid)
        self.assertIsNotNone(pr2.uuid)
        self.assertNotEqual(pr1.uuid, pr2.uuid)
        self.assertTrue(pr1.payment_url.startswith('https://hummokids.uz/pay/'))
        self.assertIn(str(pr1.uuid), pr1.payment_url)

    def test_public_payment_via_payment_request_uuid(self):
        """Unikal PaymentRequest.uuid orqali ochilgan sahifada o'quvchi ma'lumotlari va tahrirlanadigan summa chiqishi kerak."""
        from core.models import PaymentRequest
        pr = PaymentRequest.objects.create(
            student=self.student,
            month=self.curr_month,
            amount=500000,
        )
        url = reverse('public_student_payment', args=[pr.uuid])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Alisher Navoiy')
        self.assertContains(resp, 'Ingliz tili B2')
        self.assertContains(resp, 'id="paymentAmountInput"')
        self.assertContains(resp, '500 000')

    def test_payment_submission_updates_status_and_telegram_link(self):
        """Ota-ona to'lov summasini kiritib submit qilganda status submitted bo'ladi, submitted_amount saqlanadi va Telegram havolasi beriladi."""
        from core.models import PaymentRequest
        pr = PaymentRequest.objects.create(
            student=self.student,
            group=self.group,
            month=self.curr_month,
            amount=500000,
            status='pending',
        )
        url = reverse('public_student_payment', args=[pr.uuid])
        resp = self.client.post(url, {
            'amount': '350000',
            'payment_type': 'payme',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], 'submitted')
        self.assertEqual(data['amount'], 350000)
        self.assertIn('telegram_url', data)

        # PaymentRequest yangilanganini tekshirish
        pr.refresh_from_db()
        self.assertEqual(pr.submitted_amount, 350000)
        self.assertEqual(pr.amount_paid, 350000)
        self.assertEqual(pr.payment_type, 'payme')
        self.assertEqual(pr.status, 'submitted')
        self.assertIsNotNone(pr.submitted_at)
        self.assertEqual(pr.group, self.group)

        # MonthlyPayment ham yaratilgan/yangilangan
        mp = MonthlyPayment.objects.get(student=self.student, month=self.curr_month)
        self.assertEqual(mp.amount_paid, '350000')
        self.assertEqual(mp.payment_type, 'payme')

    def test_admin_monitoring_page_access_and_filters(self):
        """Admin va Menejer monitoring sahifasiga kirishi, qidiruv va filtrlardan foydalanishi mumkin."""
        from core.models import PaymentRequest
        pr = PaymentRequest.objects.create(
            student=self.student,
            group=self.group,
            month=self.curr_month,
            amount=500000,
            submitted_amount=500000,
            status='submitted',
            submitted_at=timezone.now(),
        )

        # Menejer kabineti orqali kirish
        self.client.force_login(self.manager_user)
        url = reverse('admin_payment_requests_monitoring')
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Alisher Navoiy')
        self.assertContains(resp, 'Topshirildi')
        self.assertContains(resp, '500 000')

        # Status bo'yicha filter
        resp_filter = self.client.get(url, {'status': 'submitted'})
        self.assertEqual(resp_filter.status_code, 200)
        self.assertContains(resp_filter, 'Alisher Navoiy')

        # Qidiruv
        resp_search = self.client.get(url, {'q': 'Alisher'})
        self.assertEqual(resp_search.status_code, 200)
        self.assertContains(resp_search, 'Alisher Navoiy')

    def test_admin_confirm_payment_request(self):
        """Menejer yoki Admin chekni tasdiqlaganda PaymentRequest.status='confirmed' va MonthlyPayment.status='paid' bo'ladi."""
        from core.models import PaymentRequest
        pr = PaymentRequest.objects.create(
            student=self.student,
            group=self.group,
            month=self.curr_month,
            amount=500000,
            submitted_amount=500000,
            status='submitted',
            submitted_at=timezone.now(),
        )
        self.client.force_login(self.admin_user)
        confirm_url = reverse('admin_confirm_payment_request', args=[pr.id])
        resp = self.client.post(confirm_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['status'], 'success')

        pr.refresh_from_db()
        self.assertEqual(pr.status, 'confirmed')
        self.assertIsNotNone(pr.confirmed_at)
        self.assertEqual(pr.confirmed_by, self.admin_user)

        mp = MonthlyPayment.objects.get(student=self.student, month=self.curr_month)
        self.assertEqual(mp.status, 'paid')

    def test_admin_reject_payment_request(self):
        """Menejer yoki Admin to'lov chekini rad etganda status='rejected' bo'ladi."""
        from core.models import PaymentRequest
        pr = PaymentRequest.objects.create(
            student=self.student,
            group=self.group,
            month=self.curr_month,
            amount=500000,
            submitted_amount=500000,
            status='submitted',
            submitted_at=timezone.now(),
        )
        self.client.force_login(self.admin_user)
        reject_url = reverse('admin_reject_payment_request', args=[pr.id])
        resp = self.client.post(reject_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['status'], 'success')

        pr.refresh_from_db()
        self.assertEqual(pr.status, 'rejected')

    @override_settings(SMS_INCLUDE_PAYMENT_LINK=True)
    def test_sms_custom_template_does_not_duplicate_payment_url(self):
        """Shablonda {payment_url} yoki havola bo'lganda ortiqcha takroriy havola qo'shilmasligi kerak."""
        from core.sms_service import build_tuition_reminder_text
        tpl = "Hurmatli ota-ona! {student_name} to'lovi: {payment_url} orqali to'lang."
        msg = build_tuition_reminder_text(self.student, month_str=self.curr_month, custom_template=tpl)
        # Faqat 1 marta payment_url chiqishi kerak
        self.assertEqual(msg.count(self.student.payment_url), 1)
        self.assertNotIn("To'lov havolasi: To'lov havolasi:", msg)


class StudentMahallaToggleTests(TestCase):
    """O'quvchini mahalla/imtiyozli ro'yxatiga olish va undan chiqarish testlari."""

    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser('admin_toggle', 'admin@humo.uz', 'pass123')
        self.teacher_user = CustomUser.objects.create_user(
            username='teacher_toggle', password='pass123', role='teacher'
        )
        self.teacher = Teacher.objects.create(
            user=self.teacher_user,
            first_name="Test",
            last_name="Teacher",
            generated_login='teacher_toggle',
            generated_password='pass123',
            can_edit_students=True,
        )
        self.group = Group.objects.create(name="Toggle-Group", subject="Mental Arifmetika", teacher=self.teacher)
        self.timeslot = TimeSlot.objects.create(
            group=self.group,
            days="Dush-Chor-Jum",
            start_time="10:00",
            end_time="11:30"
        )
        self.student = Student.objects.create(
            first_name="Ali",
            last_name="Valiyev",
            phone_1="+998901234567",
            time_slot=self.timeslot,
            is_local=True,
            student_type=Student.STUDENT_TYPE_MAHALLA,
        )

    def test_student_model_save_unsetting_is_local(self):
        """Student.save(): is_local=False bo'lganda student_type avtomatik 'paid' bo'lishi kerak."""
        self.assertTrue(self.student.is_local)
        self.assertEqual(self.student.student_type, Student.STUDENT_TYPE_MAHALLA)
        self.assertTrue(self.student.is_mahalla)

        # is_local = False qilib saqlaymiz
        self.student.is_local = False
        self.student.save()
        self.student.refresh_from_db()

        self.assertFalse(self.student.is_local)
        self.assertEqual(self.student.student_type, Student.STUDENT_TYPE_PAID)
        self.assertFalse(self.student.is_mahalla)

    def test_teacher_edit_student_uncheck_is_local(self):
        """O'qituvchi o'quvchini tahrirlab, is_local checkboxini olib tashlaganda to'lovli holatga o'tishi kerak."""
        self.client.force_login(self.teacher_user)
        url = reverse('teacher_student_edit', args=[self.student.id])

        # POST so'rovida is_local umuman yuborilmaydi (chunki brauzerda unchecked checkbox POST ga kirmaydi)
        post_data = {
            'first_name': 'Ali',
            'last_name': 'Valiyev',
            'phone_1': '+998901234567',
            'phone_2': '',
            'age': '12',
            # 'is_local' omitted!
        }
        resp = self.client.post(url, post_data)
        self.assertEqual(resp.status_code, 302)

        self.student.refresh_from_db()
        self.assertFalse(self.student.is_local)
        self.assertEqual(self.student.student_type, Student.STUDENT_TYPE_PAID)
        self.assertFalse(self.student.is_mahalla)

    def test_admin_edit_student_uncheck_is_local(self):
        """Admin o'quvchini tahrirlab, is_local checkboxini olib tashlaganda to'lovli holatga o'tishi kerak."""
        self.client.force_login(self.admin_user)
        url = reverse('admin_student_edit', args=[self.student.id])

        post_data = {
            'form_type': 'full_edit',
            'first_name': 'Ali',
            'last_name': 'Valiyev',
            'phone_1': '+998901234567',
            'phone_2': '',
            'age': '12',
            'payment_rate': '400000',
            'time_slot_id': str(self.timeslot.id),
            'is_active': '1',
            # 'is_local' omitted!
        }
        resp = self.client.post(url, post_data)
        self.assertEqual(resp.status_code, 302)

        self.student.refresh_from_db()
        self.assertFalse(self.student.is_local)
        self.assertEqual(self.student.student_type, Student.STUDENT_TYPE_PAID)
        self.assertFalse(self.student.is_mahalla)

    def test_re_checking_is_local_makes_student_mahalla(self):
        """Checkbox qayta yoqilganda student yana mahalla holatiga o'tishi kerak."""
        self.student.is_local = False
        self.student.student_type = Student.STUDENT_TYPE_PAID
        self.student.save()

        self.client.force_login(self.admin_user)
        url = reverse('admin_student_edit', args=[self.student.id])
        post_data = {
            'form_type': 'full_edit',
            'first_name': 'Ali',
            'last_name': 'Valiyev',
            'phone_1': '+998901234567',
            'time_slot_id': str(self.timeslot.id),
            'is_active': '1',
            'is_local': '1',
        }
        resp = self.client.post(url, post_data)
        self.assertEqual(resp.status_code, 302)

        self.student.refresh_from_db()
        self.assertTrue(self.student.is_local)
        self.assertEqual(self.student.student_type, Student.STUDENT_TYPE_MAHALLA)
        self.assertTrue(self.student.is_mahalla)


class MultiBranchIsolationTests(TestCase):
    """Ko'p filiallilik (Multi-Branch) tizimi izolatsiya, sinxronizatsiya va ruxsat testlari."""

    def setUp(self):
        from core.models import Branch, PaymentRequest
        self.Branch = Branch
        self.PaymentRequest = PaymentRequest

        self.curr_month = date.today().strftime('%Y-%m')
        self.branch_a = Branch.objects.create(
            name="Chilonzor filiali",
            code="chilonzor",
            address="Chilonzor 7-kvartal",
            phone="+998901112233",
            is_active=True,
        )
        self.branch_b = Branch.objects.create(
            name="Yunusobod filiali",
            code="yunusobod",
            address="Yunusobod 11-kvartal",
            phone="+998904445566",
            is_active=True,
        )

        # Superadmin (barcha filiallarga kiradi)
        self.admin_user = CustomUser.objects.create_superuser(
            'super_branch_admin', 'admin@humo.uz', 'AdminPass123'
        )
        self.admin_user.role = 'admin'
        self.admin_user.save(update_fields=['role'])

        # Branch A menejeri (qat'iy Branch A ga biriktirilgan)
        self.mgr_a_user = CustomUser.objects.create_user(
            username='mgr_branch_a', password='MgrPass123', role='manager', branch=self.branch_a
        )
        self.mgr_a = Manager.objects.create(
            user=self.mgr_a_user,
            branch=self.branch_a,
            first_name='Sardor',
            last_name='Chilonzorov',
            generated_login='mgr_branch_a',
            generated_password='MgrPass123',
        )

        # O'qituvchilar
        self.teacher_a_user = CustomUser.objects.create_user(
            username='t_branch_a', password='TPass123', role='teacher', branch=self.branch_a
        )
        self.teacher_a = Teacher.objects.create(
            user=self.teacher_a_user,
            branch=self.branch_a,
            first_name='Aziza',
            last_name='Karimova',
            generated_login='t_branch_a',
            generated_password='TPass123',
        )
        self.teacher_b_user = CustomUser.objects.create_user(
            username='t_branch_b', password='TPass123', role='teacher', branch=self.branch_b
        )
        self.teacher_b = Teacher.objects.create(
            user=self.teacher_b_user,
            branch=self.branch_b,
            first_name='Dilshod',
            last_name='Tursunov',
            generated_login='t_branch_b',
            generated_password='TPass123',
        )

        # Guruhlar va TimeSlotlar
        self.group_a = Group.objects.create(
            name='English Chilonzor', subject='Ingliz tili', teacher=self.teacher_a, branch=self.branch_a
        )
        self.ts_a = TimeSlot.objects.create(
            group=self.group_a, days='Dushanba, Chorshanba, Juma', start_time='09:00', end_time='11:00'
        )
        self.group_b = Group.objects.create(
            name='Math Yunusobod', subject='Matematika', teacher=self.teacher_b, branch=self.branch_b
        )
        self.ts_b = TimeSlot.objects.create(
            group=self.group_b, days='Seshanba, Payshanba, Shanba', start_time='14:00', end_time='16:00'
        )

        # O'quvchilar (branch bermasdan yaratamiz -> save() avtomatik guruh filialini oladi!)
        self.student_a_paid = Student.objects.create(
            first_name='Alisher',
            last_name='Olimov',
            phone_1='+998901001001',
            time_slot=self.ts_a,
            payment_rate=500000,
        )
        self.student_a_debtor = Student.objects.create(
            first_name='Bobur',
            last_name='Qodirov',
            phone_1='+998901001002',
            time_slot=self.ts_a,
            payment_rate=400000,
        )
        self.student_b_paid = Student.objects.create(
            first_name='Madina',
            last_name='Sobirova',
            phone_1='+998902002001',
            time_slot=self.ts_b,
            payment_rate=600000,
        )
        self.student_b_debtor = Student.objects.create(
            first_name='Jasur',
            last_name='Rakhimov',
            phone_1='+998902002002',
            time_slot=self.ts_b,
            payment_rate=350000,
        )

        # To'lovlar (branch bermasdan yaratamiz -> save() avtomatik o'quvchi filialini oladi!)
        self.pay_a = MonthlyPayment.objects.create(
            student=self.student_a_paid,
            month=self.curr_month,
            amount_paid='500000',
            payment_type='cash',
            payment_date=date.today(),
            status='paid',
        )
        self.pay_b = MonthlyPayment.objects.create(
            student=self.student_b_paid,
            month=self.curr_month,
            amount_paid='600000',
            payment_type='click',
            payment_date=date.today(),
            status='paid',
        )

        # Onlayn to'lov so'rovlari
        self.pr_a = self.PaymentRequest.objects.create(
            student=self.student_a_debtor,
            month=self.curr_month,
            amount=400000,
            submitted_amount=400000,
            status='submitted',
        )
        self.pr_b = self.PaymentRequest.objects.create(
            student=self.student_b_debtor,
            month=self.curr_month,
            amount=350000,
            submitted_amount=350000,
            status='submitted',
        )

    def test_default_main_branch_created_by_data_migration(self):
        """0035 data migratsiyasi 'Asosiy filial (Olmazor)' (code='main') filialini yaratgan bo'lishi kerak."""
        main_br = self.Branch.objects.filter(code='main').first()
        self.assertIsNotNone(main_br)
        self.assertEqual(main_br.name, "Asosiy filial (Olmazor)")
        self.assertTrue(main_br.is_active)

    def test_model_branch_auto_synchronization(self):
        """Student, MonthlyPayment va PaymentRequest saqlanganda filial avtomatik sinxronlashishi kerak."""
        self.assertEqual(self.student_a_paid.branch_id, self.branch_a.id)
        self.assertEqual(self.student_b_paid.branch_id, self.branch_b.id)
        self.assertEqual(self.pay_a.branch_id, self.branch_a.id)
        self.assertEqual(self.pay_b.branch_id, self.branch_b.id)
        self.assertEqual(self.pr_a.branch_id, self.branch_a.id)
        self.assertEqual(self.pr_b.branch_id, self.branch_b.id)

        # O'quvchini B filial guruhiga ko'chirganda branch avtomatik B ga o'zgarishi kerak
        self.student_a_debtor.time_slot = self.ts_b
        self.student_a_debtor.save()
        self.student_a_debtor.refresh_from_db()
        self.assertEqual(self.student_a_debtor.branch_id, self.branch_b.id)

    def test_payment_helpers_strict_branch_isolation(self):
        """payment_views yordamchi funksiyalari filial bo'yicha 100% izolyatsiya va umumiy jamlashni bajarishi kerak."""
        from core.payment_views import (
            _build_payments_data,
            filter_students_by_payment_status,
            get_active_students_qs,
            get_payment_type_aggregates,
        )

        # 1. Branch A
        qs_a = get_active_students_qs(branch=self.branch_a)
        ids_a = set(qs_a.values_list('id', flat=True))
        self.assertEqual(ids_a, {self.student_a_paid.id, self.student_a_debtor.id})
        self.assertNotIn(self.student_b_paid.id, ids_a)

        rows_a, stats_a = _build_payments_data(qs_a, self.curr_month, branch=self.branch_a)
        self.assertEqual(stats_a['total_students'], 2)
        self.assertEqual(stats_a['paid_count'], 1)
        self.assertEqual(stats_a['unpaid_count'], 1)
        self.assertEqual(stats_a['debt_sum'], 400000)

        unpaid_a = set(
            filter_students_by_payment_status(
                get_active_students_qs(), self.curr_month, status_filter='unpaid', branch=self.branch_a
            ).values_list('id', flat=True)
        )
        self.assertEqual(unpaid_a, {self.student_a_debtor.id})

        agg_a = get_payment_type_aggregates(month=self.curr_month, branch=self.branch_a)
        self.assertEqual(agg_a['total_all'], 500000)
        self.assertEqual(agg_a['total_cash'], 500000)
        self.assertEqual(agg_a['total_click'], 0)

        # 2. Branch B
        agg_b = get_payment_type_aggregates(month=self.curr_month, branch=self.branch_b)
        self.assertEqual(agg_b['total_all'], 600000)
        self.assertEqual(agg_b['total_click'], 600000)
        self.assertEqual(agg_b['total_cash'], 0)

        # 3. Umumiy (branch=None) — ikkala filial to'g'ri jamlanishi kerak
        agg_all = get_payment_type_aggregates(month=self.curr_month, branch=None)
        self.assertEqual(agg_all['total_all'], 1100000)
        self.assertEqual(agg_all['total_cash'], 500000)
        self.assertEqual(agg_all['total_click'], 600000)

        rows_all, stats_all = _build_payments_data(get_active_students_qs(), self.curr_month, branch=None)
        self.assertEqual(stats_all['total_students'], 4)
        self.assertEqual(stats_all['debt_sum'], 750000)

    def test_admin_branch_switcher_and_excel_isolation(self):
        """Superadmin filial tanlaganda barcha sahifalar va Excel eksport faqat tanlangan filialni ko'rsatishi kerak."""
        import io
        import openpyxl

        self.client.force_login(self.admin_user)

        # 1. Barcha filiallar rejimi (default)
        resp_all = self.client.get(reverse('admin_dashboard') + '?branch=all')
        self.assertEqual(resp_all.status_code, 200)
        self.assertContains(resp_all, 'English Chilonzor')
        self.assertContains(resp_all, 'Math Yunusobod')
        self.assertIn('branch_comparison', resp_all.context)

        # 2. Faqat Branch A ga o'tish
        resp_sw = self.client.get(reverse('admin_branch_switch') + f'?branch={self.branch_a.id}&next=/admin/dashboard/')
        self.assertEqual(resp_sw.status_code, 302)

        resp_dash_a = self.client.get(reverse('admin_dashboard'))
        self.assertEqual(resp_dash_a.status_code, 200)
        self.assertContains(resp_dash_a, 'English Chilonzor')
        self.assertNotContains(resp_dash_a, 'Math Yunusobod')

        # To'lovlar sahifasida faqat Branch A
        resp_pay_a = self.client.get(reverse('admin_payments_all'))
        self.assertEqual(resp_pay_a.status_code, 200)
        self.assertContains(resp_pay_a, 'Alisher')
        self.assertNotContains(resp_pay_a, 'Madina')

        # Onlayn to'lovlar monitoringida faqat Branch A
        resp_mon_a = self.client.get(reverse('admin_payment_requests_monitoring'))
        self.assertEqual(resp_mon_a.status_code, 200)
        self.assertContains(resp_mon_a, 'Bobur')
        self.assertNotContains(resp_mon_a, 'Jasur')

        # Call center qarzdorlarida faqat Branch A
        resp_cc_a = self.client.get(reverse('call_center_debtors'))
        self.assertEqual(resp_cc_a.status_code, 200)
        self.assertContains(resp_cc_a, 'Bobur')
        self.assertNotContains(resp_cc_a, 'Jasur')

        # Excel eksportda faqat Branch A o'quvchilari bo'lishi shart
        resp_xls = self.client.get(reverse('export_payments_excel') + f'?month={self.curr_month}')
        self.assertEqual(resp_xls.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp_xls.content))
        ws = wb.active
        all_text = " ".join(str(cell.value or '') for row in ws.iter_rows() for cell in row)
        self.assertIn('Alisher', all_text)
        self.assertIn('Bobur', all_text)
        self.assertNotIn('Madina', all_text)
        self.assertNotIn('Jasur', all_text)

    def test_branch_locked_manager_isolation_and_url_tampering_blocked(self):
        """Filialga biriktirilgan menejer faqat o'z filialini ko'radi va boshqa filial URL lariga 403 oladi."""
        self.client.force_login(self.mgr_a_user)

        # O'z filiali sahifalarini ko'ra oladi
        resp_dash = self.client.get(reverse('admin_dashboard'))
        self.assertEqual(resp_dash.status_code, 200)
        self.assertContains(resp_dash, 'English Chilonzor')
        self.assertNotContains(resp_dash, 'Math Yunusobod')

        resp_pay = self.client.get(reverse('admin_payments_all'))
        self.assertEqual(resp_pay.status_code, 200)
        self.assertContains(resp_pay, 'Alisher')
        self.assertNotContains(resp_pay, 'Madina')

        # URL orqali ?branch=<B> yoki ?branch=all berishga urinsa -> 403 Forbidden!
        self.assertEqual(self.client.get(reverse('admin_dashboard') + f'?branch={self.branch_b.id}').status_code, 403)
        self.assertEqual(self.client.get(reverse('admin_dashboard') + '?branch=all').status_code, 403)
        self.assertEqual(self.client.get(reverse('admin_branch_switch') + f'?branch={self.branch_b.id}').status_code, 403)

        # Boshqa filial guruhi, to'lovi, o'quvchisi va eksportiga to'g'ridan-to'g'ri ID bilan kirish -> 403!
        self.assertEqual(self.client.get(reverse('admin_group_detail', args=[self.group_b.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin_group_payments', args=[self.group_b.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin_group_export_excel', args=[self.group_b.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin_student_edit', args=[self.student_b_paid.id])).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse('admin_payment_save'),
                {'student_id': self.student_b_debtor.id, 'month': self.curr_month, 'amount': '350000'},
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            ).status_code,
            403,
        )
        # Filiallar boshqaruvi faqat Superadmin uchun -> Menejer uchun 403!
        self.assertEqual(self.client.get(reverse('admin_branches_list')).status_code, 403)

    def test_admin_branches_crud_page(self):
        """Admin /admin/branches/ sahifasida filial yaratishi, tahrirlashi va faolligini o'zgartirishi mumkin."""
        self.client.force_login(self.admin_user)

        resp_list = self.client.get(reverse('admin_branches_list'))
        self.assertEqual(resp_list.status_code, 200)
        self.assertContains(resp_list, 'Chilonzor filiali')
        self.assertContains(resp_list, 'Yunusobod filiali')
        cards_by_id = {c['branch'].id: c for c in resp_list.context['branch_cards']}
        self.assertEqual(cards_by_id[self.branch_a.id]['students_count'], 2)
        self.assertEqual(cards_by_id[self.branch_a.id]['revenue'], 500000)
        self.assertEqual(cards_by_id[self.branch_a.id]['debt'], 400000)
        self.assertEqual(cards_by_id[self.branch_b.id]['students_count'], 2)
        self.assertEqual(cards_by_id[self.branch_b.id]['revenue'], 600000)
        self.assertEqual(cards_by_id[self.branch_b.id]['debt'], 350000)
        self.assertEqual(resp_list.context['totals']['revenue'], 1100000)
        self.assertEqual(resp_list.context['totals']['debt'], 750000)

        # Yangi filial yaratish
        resp_create = self.client.post(reverse('admin_branch_create'), {
            'name': 'Sergeli filiali',
            'address': 'Sergeli 4-bekat',
            'phone': '+998907778899',
        })
        self.assertEqual(resp_create.status_code, 302)
        new_br = self.Branch.objects.filter(name='Sergeli filiali').first()
        self.assertIsNotNone(new_br)
        self.assertEqual(new_br.code, 'sergeli-filiali')

        # Nofaol qilish
        resp_toggle = self.client.post(reverse('admin_branch_toggle_active', args=[new_br.id]))
        self.assertEqual(resp_toggle.status_code, 302)
        new_br.refresh_from_db()
        self.assertFalse(new_br.is_active)


class GroupTimeslotAndStudentTransferTests(TestCase):
    """
    1. O'quvchini boshqa guruh/TimeSlot ga o'tkazish
    2. O'quvchi(lar) dars soatini almashtirish hamda TimeSlot tahrirlash/birlashtirish
    3. TimeSlot yoki butun guruhni boshqa o'qituvchiga o'tkazish
    testlari (tranzaksiya, to'lov/davomat saqlanishi, dublikat va jadval to'qnashuvi tekshiruvi, AuditLog).
    """

    def setUp(self):
        from core.models import AuditLog, Branch
        self.AuditLog = AuditLog
        self.Branch = Branch
        self.today = date.today()
        self.curr_month = self.today.strftime('%Y-%m')

        self.branch_a = Branch.objects.create(name="Filial A", code="filial-a", is_active=True)
        self.branch_b = Branch.objects.create(name="Filial B", code="filial-b", is_active=True)

        self.admin_user = CustomUser.objects.create_superuser('tr_admin', 'tr@humo.uz', 'AdminPass123')
        self.admin_user.role = 'admin'
        self.admin_user.save(update_fields=['role'])

        self.t1_user = CustomUser.objects.create_user(username='tr_t1', password='Pass123', role='teacher')
        self.teacher_1 = Teacher.objects.create(
            user=self.t1_user, branch=self.branch_a, first_name='Kamol', last_name='Ustozov',
            generated_login='tr_t1', generated_password='Pass123',
        )
        self.t2_user = CustomUser.objects.create_user(username='tr_t2', password='Pass123', role='teacher')
        self.teacher_2 = Teacher.objects.create(
            user=self.t2_user, branch=self.branch_b, first_name='Nargiza', last_name='Aliyeva',
            generated_login='tr_t2', generated_password='Pass123',
        )

        self.group_a = Group.objects.create(name='English A1', subject='English', teacher=self.teacher_1, branch=self.branch_a)
        self.ts_a1 = TimeSlot.objects.create(group=self.group_a, days='Dushanba, Chorshanba, Juma', start_time='09:00', end_time='11:00')
        self.ts_a2 = TimeSlot.objects.create(group=self.group_a, days='Seshanba, Payshanba, Shanba', start_time='14:00', end_time='16:00')

        self.group_b = Group.objects.create(name='English B1', subject='English', teacher=self.teacher_2, branch=self.branch_b)
        self.ts_b1 = TimeSlot.objects.create(group=self.group_b, days='Seshanba, Payshanba, Shanba', start_time='10:00', end_time='12:00')

        self.joined_past = self.today - timedelta(days=20)
        self.st1 = Student.objects.create(
            first_name='Sardor', last_name='Bekov', phone_1='+998901231111',
            time_slot=self.ts_a1, payment_rate=450000, joined_date=self.joined_past,
        )
        self.st2 = Student.objects.create(
            first_name='Malika', last_name='Nazarova', phone_1='+998901232222',
            time_slot=self.ts_a1, payment_rate=450000, joined_date=self.joined_past,
        )
        # Arxivlangan / nofaol o'quvchi (ko'chirilmasligi shart!)
        self.st_archived = Student.objects.create(
            first_name='Arxiv', last_name='Oquvchi', phone_1='+998901239999',
            time_slot=self.ts_a1, is_active=False, left_date=self.today - timedelta(days=5),
        )

        # To'lov va davomat tarixi
        self.pay_st1 = MonthlyPayment.objects.create(
            student=self.st1, month=self.curr_month, amount_paid='450000',
            payment_type='cash', payment_date=self.today, status='paid',
        )
        self.att_st1 = Attendance.objects.create(
            student=self.st1, date=self.today, status='present',
        )

    def test_transfer_student_preserves_history_syncs_branch_and_blocks_duplicates(self):
        """1. O'quvchini boshqa guruhga o'tkazish: to'lov/davomat/tarif saqlanadi, dublikat va arxiv bloklanadi."""
        self.client.force_login(self.admin_user)

        # Arxiv o'quvchi ID si ham birga yuborilsa faqat faol o'quvchi ko'chiriladi
        resp = self.client.post(
            reverse('admin_transfer_students'),
            {
                'student_ids': f'{self.st1.id},{self.st_archived.id}',
                'target_timeslot_id': str(self.ts_b1.id),
                'reason': 'Darajasi oshdi',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['moved_count'], 1)

        self.st1.refresh_from_db()
        self.st_archived.refresh_from_db()
        self.assertEqual(self.st1.time_slot_id, self.ts_b1.id)
        self.assertEqual(self.st1.branch_id, self.branch_b.id)
        self.assertEqual(self.st1.joined_date, self.joined_past)
        self.assertEqual(self.st1.payment_rate, 450000)

        # Arxivlangan o'quvchiga tegilmagan
        self.assertEqual(self.st_archived.time_slot_id, self.ts_a1.id)

        # Oldingi to'lov va davomat to'liq saqlangan
        self.assertTrue(MonthlyPayment.objects.filter(id=self.pay_st1.id, student=self.st1, amount_paid='450000').exists())
        self.assertTrue(Attendance.objects.filter(id=self.att_st1.id, student=self.st1, status='present').exists())

        # AuditLog yozilgan
        log = self.AuditLog.objects.filter(action_type='system', title__icontains='Sardor Bekov').first()
        self.assertIsNotNone(log)
        self.assertIn('English A1', log.details)
        self.assertIn('English B1', log.details)
        self.assertIn('Darajasi oshdi', log.details)

        # Dublikat himoyasi: Group A da aynan Sardor Bekov (+998901231111) yaratib Group B ga o'tkazishga urinish
        dup_candidate = Student.objects.create(
            first_name='Sardor', last_name='Bekov', phone_1='901231111',
            time_slot=self.ts_a1, payment_rate=450000,
        )
        resp_dup = self.client.post(
            reverse('admin_transfer_students'),
            {'student_id': str(dup_candidate.id), 'target_timeslot_id': str(self.ts_b1.id)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_dup.status_code, 400)
        self.assertEqual(resp_dup.json()['status'], 'error')
        dup_candidate.refresh_from_db()
        self.assertEqual(dup_candidate.time_slot_id, self.ts_a1.id)

    def test_change_students_timeslot_bulk_and_conflict_warning(self):
        """2A. O'quvchilar dars soatini ommaviy almashtirish va yangi soat yaratishda to'qnashuv tekshiruvi."""
        self.client.force_login(self.admin_user)

        # Mavjud soatga (ts_a2) ommaviy o'tkazish
        resp = self.client.post(
            reverse('admin_change_students_timeslot', args=[self.group_a.id]),
            {
                'slot_mode': 'existing',
                'student_ids': f'{self.st1.id},{self.st2.id}',
                'target_timeslot_id': str(self.ts_a2.id),
                'reason': 'Juft kunlarga otdi',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['status'], 'success')
        self.assertEqual(resp.json()['moved_count'], 2)
        self.st1.refresh_from_db()
        self.st2.refresh_from_db()
        self.assertEqual(self.st1.time_slot_id, self.ts_a2.id)
        self.assertEqual(self.st2.time_slot_id, self.ts_a2.id)

        # Yangi soat yaratib o'tkazish — teacher_1 ning ts_a1 (Dush 09:00-11:00) bilan to'qnashuvchi vaqt (10:00-12:00)
        resp_conflict = self.client.post(
            reverse('admin_change_students_timeslot', args=[self.group_a.id]),
            {
                'slot_mode': 'new',
                'student_ids': str(self.st1.id),
                'new_days': 'Dushanba, Chorshanba, Juma',
                'new_start_time': '10:00',
                'new_end_time': '12:00',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_conflict.status_code, 200)
        self.assertEqual(resp_conflict.json()['status'], 'conflict')
        self.assertTrue(resp_conflict.json()['conflicts'])

        # To'qnashuvsiz yangi soat (Dush-Chor-Jum 16:00-18:00)
        resp_new = self.client.post(
            reverse('admin_change_students_timeslot', args=[self.group_a.id]),
            {
                'slot_mode': 'new',
                'student_ids': str(self.st1.id),
                'new_days': 'Dushanba, Chorshanba, Juma',
                'new_start_time': '16:00',
                'new_end_time': '18:00',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_new.status_code, 200)
        self.assertEqual(resp_new.json()['status'], 'success')
        self.st1.refresh_from_db()
        self.assertEqual(self.st1.time_slot.start_time.strftime('%H:%M'), '16:00')

    def test_timeslot_edit_and_merge_safely(self):
        """2B. TimeSlot vaqtini tahrirlash va ikkita TimeSlot ni birlashtirish (yo'qotishsiz)."""
        self.client.force_login(self.admin_user)

        # 1. Edit: ts_a2 vaqtini 15:30-17:30 ga o'zgartirish
        resp_edit = self.client.post(
            reverse('admin_timeslot_update_or_merge', args=[self.ts_a2.id]),
            {
                'mode': 'edit',
                'days': 'Seshanba, Payshanba, Shanba',
                'start_time': '15:30',
                'end_time': '17:30',
                'reason': 'Jadval surildi',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_edit.status_code, 200)
        self.assertEqual(resp_edit.json()['status'], 'success')
        self.ts_a2.refresh_from_db()
        self.assertEqual(self.ts_a2.start_time.strftime('%H:%M'), '15:30')

        # 2. Merge: ts_a1 ni ts_a2 ga birlashtirish (ts_a1 da st_archived borligi sababli ts_a1 o'chmasdan st_archived saqlanishi kerak!)
        resp_merge = self.client.post(
            reverse('admin_timeslot_update_or_merge', args=[self.ts_a1.id]),
            {
                'mode': 'merge',
                'merge_target_timeslot_id': str(self.ts_a2.id),
                'delete_source': '1',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_merge.status_code, 200)
        self.assertEqual(resp_merge.json()['status'], 'success')
        self.assertEqual(resp_merge.json()['moved_count'], 2)

        self.st1.refresh_from_db()
        self.st2.refresh_from_db()
        self.st_archived.refresh_from_db()
        self.assertEqual(self.st1.time_slot_id, self.ts_a2.id)
        self.assertEqual(self.st2.time_slot_id, self.ts_a2.id)
        self.assertEqual(self.st_archived.time_slot_id, self.ts_a1.id)  # Arxivga tegilmadi!

    def test_transfer_timeslot_to_another_teacher_existing_and_new_group(self):
        """3. TimeSlot ni barcha faol o'quvchilari bilan boshqa o'qituvchiga o'tkazish + to'qnashuv tekshiruvi."""
        self.client.force_login(self.admin_user)

        # teacher_2 da ts_b1 (Sesh-Pay-Sha 10:00-12:00) bor.
        # Shu vaqt bilan to'qnashuvchi ts_conflict yaratamiz va teacher_2 ga o'tkazishga urinamiz
        ts_conflict = TimeSlot.objects.create(
            group=self.group_a, days='Seshanba, Payshanba, Shanba', start_time='11:00', end_time='13:00'
        )
        resp_c = self.client.post(
            reverse('admin_timeslot_transfer_teacher', args=[ts_conflict.id]),
            {
                'target_teacher_id': str(self.teacher_2.id),
                'mode': 'existing_group',
                'target_group_id': str(self.group_b.id),
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_c.status_code, 200)
        self.assertEqual(resp_c.json()['status'], 'conflict')

        # To'qnashuvsiz ts_a1 (Dush-Chor-Jum 09:00-11:00) ni teacher_2 ning YANGI guruhiga o'tkazish
        resp_ok = self.client.post(
            reverse('admin_timeslot_transfer_teacher', args=[self.ts_a1.id]),
            {
                'target_teacher_id': str(self.teacher_2.id),
                'mode': 'new_group',
                'new_group_name': 'English Morning Nargiza',
                'new_group_subject': 'English',
                'reason': 'Yuklama taqsimoti',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_ok.status_code, 200)
        data_ok = resp_ok.json()
        self.assertEqual(data_ok['status'], 'success')
        self.assertEqual(data_ok['moved_count'], 2)

        new_grp = Group.objects.get(id=data_ok['target_group_id'])
        self.assertEqual(new_grp.teacher_id, self.teacher_2.id)
        self.assertEqual(new_grp.name, 'English Morning Nargiza')

        self.st1.refresh_from_db()
        self.st2.refresh_from_db()
        self.st_archived.refresh_from_db()
        self.assertEqual(self.st1.time_slot.group_id, new_grp.id)
        self.assertEqual(self.st2.time_slot.group_id, new_grp.id)
        # Arxivlangan o'quvchi eski guruh/soatda qoldi!
        self.assertEqual(self.st_archived.time_slot_id, self.ts_a1.id)
        self.assertEqual(self.st_archived.time_slot.group_id, self.group_a.id)

        # To'lov va davomat saqlangan
        self.assertTrue(MonthlyPayment.objects.filter(id=self.pay_st1.id, student=self.st1).exists())
        self.assertTrue(Attendance.objects.filter(id=self.att_st1.id, student=self.st1).exists())

        # AuditLog yozilgan
        log = self.AuditLog.objects.filter(
            action_type='system', title__icontains="boshqa o'qituvchiga o'tkazildi"
        ).first()
        self.assertIsNotNone(log)
        self.assertIn('Kamol Ustozov', log.details)
        self.assertIn('Nargiza Aliyeva', log.details)
        self.assertIn('2 ta', log.details)

    def test_teacher_cannot_access_transfer_endpoints(self):
        """Oddiy o'qituvchi o'tkazish endpointlariga ruxsatsiz kira olmasligi shart."""
        self.client.force_login(self.t1_user)

        resp1 = self.client.post(
            reverse('admin_transfer_students'),
            {'student_id': str(self.st1.id), 'target_timeslot_id': str(self.ts_b1.id)},
        )
        self.assertIn(resp1.status_code, (302, 403))

        resp2 = self.client.post(
            reverse('admin_timeslot_transfer_teacher', args=[self.ts_a1.id]),
            {'target_teacher_id': str(self.teacher_2.id), 'mode': 'existing_group', 'target_group_id': str(self.group_b.id)},
        )
        self.assertIn(resp2.status_code, (302, 403))

        self.st1.refresh_from_db()
        self.assertEqual(self.st1.time_slot_id, self.ts_a1.id)


class BranchDirectorAndIsolationSecurityTests(TestCase):
    """
    1. Global Admin tomonidan Filial Direktori yaratish, tahrirlash, parol reset qilish va bloklash.
    2. Filial Direktori login qilganda faqat o'z filial paneliga yo'naltirilishi, session qulflanishi.
    3. Middleware (`BranchIsolationMiddleware`) va IDOR himoyasi (403 Forbidden).
    """

    def setUp(self):
        from core.models import AdvanceRequest, Branch, FaceIDLog, TemporaryStudent

        self.Branch = Branch
        self.FaceIDLog = FaceIDLog
        self.TemporaryStudent = TemporaryStudent
        self.AdvanceRequest = AdvanceRequest

        self.branch_a = Branch.objects.create(name="Chilonzor Filiali", code="sec-chilonzor", is_active=True)
        self.branch_b = Branch.objects.create(name="Yunusobod Filiali", code="sec-yunusobod", is_active=True)

        self.global_admin = CustomUser.objects.create_superuser(
            username='sec_global_boss', email='boss@humotalim.uz', password='BossPassword123'
        )
        self.global_admin.role = 'admin'
        self.global_admin.branch = None
        self.global_admin.save(update_fields=['role', 'branch'])

        # Branch B xodimlari va ma'lumotlari (IDOR testi uchun)
        self.teacher_b_user = CustomUser.objects.create_user(
            username='sec_teacher_b', password='TPass123', role='teacher', branch=self.branch_b
        )
        self.teacher_b = Teacher.objects.create(
            user=self.teacher_b_user,
            branch=self.branch_b,
            first_name='Bekzod',
            last_name='Yunusov',
            generated_login='sec_teacher_b',
            generated_password='TPass123',
        )
        self.temp_b = TemporaryStudent.objects.create(
            first_name='Temur', last_name='Boshqafilial', phone_1='+998901119988', branch=self.branch_b
        )
        self.advance_b = AdvanceRequest.objects.create(
            user=self.teacher_b_user, amount=Decimal('200000'), month=date.today().strftime('%Y-%m'), status='pending'
        )
        self.face_log_b = FaceIDLog.objects.create(
            user=self.teacher_b_user, date=date.today(), status='on_time', is_late=False
        )

    def test_global_admin_director_crud_password_reset_and_block(self):
        """Global Admin filial direktorini yaratishi, parolini reset qilishi va bloklashi mumkin."""
        self.client.force_login(self.global_admin)

        # 1. Yaratish
        resp_create = self.client.post(reverse('admin_branch_director_create'), {
            'first_name': 'Akmal',
            'last_name': 'Chilonzorov',
            'phone': '+998901234500',
            'username': 'dir_chilonzor',
            'password': 'InitPass123',
            'branch_id': str(self.branch_a.id),
            'is_active': '1',
        })
        self.assertEqual(resp_create.status_code, 302)

        dir_user = CustomUser.objects.filter(username='dir_chilonzor').first()
        self.assertIsNotNone(dir_user)
        self.assertEqual(dir_user.role, 'manager')
        self.assertEqual(dir_user.branch_id, self.branch_a.id)
        self.assertTrue(dir_user.check_password('InitPass123'))
        self.assertTrue(dir_user.is_active)

        mgr_prof = Manager.objects.filter(user=dir_user).first()
        self.assertIsNotNone(mgr_prof)
        self.assertEqual(mgr_prof.branch_id, self.branch_a.id)

        # 2. Tahrirlash va parolni reset qilish
        resp_edit = self.client.post(reverse('admin_branch_director_edit', args=[mgr_prof.id]), {
            'first_name': 'Akmalbek',
            'last_name': 'Chilonzorov',
            'phone': '+998909998877',
            'username': 'dir_chilonzor',
            'branch_id': str(self.branch_a.id),
            'new_password': 'NewStrongPass999',
            'is_active': '1',
        })
        self.assertEqual(resp_edit.status_code, 302)
        dir_user.refresh_from_db()
        self.assertFalse(dir_user.check_password('InitPass123'))
        self.assertTrue(dir_user.check_password('NewStrongPass999'))

        # 3. Bloklash (toggle) -> login qila olmasligi kerak
        resp_toggle = self.client.post(reverse('admin_branch_director_toggle', args=[mgr_prof.id]))
        self.assertEqual(resp_toggle.status_code, 302)
        dir_user.refresh_from_db()
        self.assertFalse(dir_user.is_active)

        self.client.logout()
        resp_blocked = self.client.post(reverse('manager_login'), {
            'login': 'dir_chilonzor',
            'password': 'NewStrongPass999',
        })
        self.assertEqual(resp_blocked.status_code, 200)
        self.assertContains(resp_blocked, "bloklangan")

    def test_branch_director_login_lock_middleware_and_idor_blocks(self):
        """Filial direktori login qilganda o'z filialiga qulflanadi va boshqa filial/global URL larda 403 oladi."""
        dir_user = CustomUser.objects.create_user(
            username='dir_locked_a', password='DirPass123', role='manager', branch=self.branch_a,
            first_name='Dilnoza', last_name='Karimova',
        )
        Manager.objects.create(
            user=dir_user, branch=self.branch_a, first_name='Dilnoza', last_name='Karimova',
            generated_login='dir_locked_a', generated_password='***',
        )

        # 1. Login (/admin-login/ orqali ham kirsa faqat manager_dashboard ga yo'naltiriladi!)
        resp_login = self.client.post(reverse('admin_login'), {
            'login': 'dir_locked_a',
            'password': 'DirPass123',
        })
        self.assertRedirects(resp_login, reverse('manager_dashboard'))
        self.assertEqual(self.client.session.get('active_branch_id'), self.branch_a.id)
        self.assertEqual(self.client.session.get('selected_branch_id'), self.branch_a.id)

        # 2. Navbar da branch switcher va "Filiallar" menyusi mutlaqo ko'rinmasligi kerak
        resp_mgr = self.client.get(reverse('manager_dashboard'))
        self.assertEqual(resp_mgr.status_code, 200)
        self.assertNotContains(resp_mgr, 'id="branchSwitcherDropdown"')
        self.assertNotContains(resp_mgr, reverse('admin_branches_list'))
        self.assertContains(resp_mgr, 'Chilonzor Filiali')

        # 3. Middleware: ?branch_id=B, ?branch=B, ?branch=all, POST branch_id=B, /admin/branches/, switch_branch -> 403!
        self.assertEqual(self.client.get(reverse('manager_dashboard') + f'?branch_id={self.branch_b.id}').status_code, 403)
        self.assertEqual(self.client.get(reverse('manager_dashboard') + f'?branch={self.branch_b.id}').status_code, 403)
        self.assertEqual(self.client.get(reverse('manager_dashboard') + '?branch=all').status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_group_create'), {'name': 'Hack Group', 'branch_id': str(self.branch_b.id)}).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin_branches_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin_branch_switch') + f'?branch={self.branch_b.id}').status_code, 403)

        # 4. IDOR himoyasi: Branch B dagi FaceIDLog, Teacher schedule, TempStudent, Chat, AdvanceRequest -> 403 / ko'rinmaydi!
        resp_face = self.client.get(reverse('admin_face_id_logs'))
        self.assertEqual(resp_face.status_code, 200)
        self.assertNotContains(resp_face, 'Bekzod Yunusov')

        self.assertEqual(self.client.get(reverse('admin_teacher_schedule_api', args=[self.teacher_b.id])).status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_temp_student_delete', args=[self.temp_b.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin_chat_detail', args=[self.teacher_b.id])).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('admin_advance_action', args=[self.advance_b.id]), {'action': 'approve'}).status_code,
            403,
        )
        self.assertTrue(self.TemporaryStudent.objects.filter(id=self.temp_b.id).exists())


class SmsNoPaymentLinkAndErrorReportingTests(TestCase):
    """
    1. SMS_INCLUDE_PAYMENT_LINK=False bo'lganda SMS matnida havola ham, "To'lov havolasi:" ham bo'lmasligi.
    2. GSM-7 diakritik tozalash (ŏ, ç, ş, ʼ -> o', ch, sh, ').
    3. Bulk SMS xulosa xabarida skipped / skipped_no_phone emas, faqat haqiqiy status=='failed' Eskiz API xatoligi chiqishi.
    """

    def setUp(self):
        self.admin_user = CustomUser.objects.create_superuser('sms_cfg_admin', 'sms@humo.uz', 'AdminPass123')
        self.admin_user.role = 'admin'
        self.admin_user.save(update_fields=['role'])

        self.t_user = CustomUser.objects.create_user(username='sms_cfg_t', password='Pass123', role='teacher')
        self.teacher = Teacher.objects.create(
            user=self.t_user, first_name='Umar', last_name='Aliyev',
            generated_login='sms_cfg_t', generated_password='Pass123',
        )
        self.group = Group.objects.create(name='Ingliz tili', subject='Ingliz tili', teacher=self.teacher)
        self.ts = TimeSlot.objects.create(group=self.group, days='Dush-Chor-Jum', start_time='09:00', end_time='11:00')
        self.student = Student.objects.create(
            first_name='Sardor', last_name='Tolibov', phone_1='+998901234455',
            time_slot=self.ts, payment_rate=400000, student_type='paid', is_local=False,
        )

    @override_settings(SMS_INCLUDE_PAYMENT_LINK=False)
    def test_sms_text_excludes_payment_link_and_sanitizes_gsm7(self):
        """SMS_INCLUDE_PAYMENT_LINK=False bo'lganda URL ham, 'To'lov havolasi:' ham qo'shilmaydi; diakritiklar tozalanadi."""
        from core.sms_service import build_tuition_reminder_text

        default_msg = build_tuition_reminder_text(self.student, month_str='2026-12')
        self.assertNotIn('/pay/', default_msg)
        self.assertNotIn('http://', default_msg)
        self.assertNotIn('https://', default_msg)
        self.assertNotIn("To'lov havolasi", default_msg)
        self.assertIn('Sardor Tolibov', default_msg)

        # Maxsus shablonda {payment_url} va diakritik belgilar (ŏ, ç, ş, ʼ) bo'lsa ham tozalanishi shart
        custom_tpl = "Hurmatli ota-ona! {student_name} uҫun tŏlov ʼ {month} oyi: {amount} sŏm. şunday: {payment_url}"
        custom_msg = build_tuition_reminder_text(self.student, month_str='2026-12', custom_template=custom_tpl)
        self.assertNotIn('/pay/', custom_msg)
        self.assertNotIn('ŏ', custom_msg)
        self.assertNotIn('ş', custom_msg)
        self.assertNotIn('ʼ', custom_msg)
        self.assertIn("to'lov", custom_msg)
        self.assertIn("shunday", custom_msg)

    @override_settings(SMS_INCLUDE_PAYMENT_LINK=True)
    def test_sms_text_includes_payment_link_when_enabled(self):
        """SMS_INCLUDE_PAYMENT_LINK=True qilinganda to'lov havolasi qayta ulanadi."""
        from core.sms_service import build_tuition_reminder_text

        msg = build_tuition_reminder_text(self.student, month_str='2026-12')
        self.assertIn(self.student.payment_url, msg)
        self.assertIn("To'lov havolasi:", msg)

    @override_settings(SMS_INCLUDE_PAYMENT_LINK=False)
    def test_bulk_sms_summary_reports_real_eskiz_failed_reason_not_skipped(self):
        """Bulk SMS xulosasida skipped_no_phone emas, aynan status=='failed' dagi eng ko'p Eskiz API xatosi chiqishi shart."""
        from unittest import mock

        fake_summary = {
            'month': '2026-12',
            'total_paid_students': 5,
            'sent': 0,
            'failed': 3,
            'skipped': 2,
            'skipped_mahalla': 0,
            'skipped_no_phone': 1,
            'dry_run': False,
            'details': [
                {'student_id': 1, 'status': 'skipped_no_phone', 'error': "Telefon raqami bo'sh yoki noto'g'ri formatda"},
                {'student_id': 2, 'status': 'skipped', 'error': "2026-12 oyida allaqachon eslatma yuborilgan"},
                {'student_id': 3, 'status': 'failed', 'error': "Eskiz moderatsiya rad etdi: shablon tasdiqlanmagan", 'response_data': {'message': 'Template not approved'}},
                {'student_id': 4, 'status': 'failed', 'error': "Eskiz moderatsiya rad etdi: shablon tasdiqlanmagan", 'response_data': {'message': 'Template not approved'}},
                {'student_id': 5, 'status': 'failed', 'error': "HTTP 502 Bad Gateway", 'response_data': {}},
            ],
        }

        self.client.force_login(self.admin_user)
        with mock.patch('core.eskiz_service.send_payment_reminders_to_paid_students', return_value=fake_summary):
            resp = self.client.post(
                reverse('admin_send_payment_reminders'),
                {'action': 'bulk', 'month': '2026-12'},
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['error'], "Eskiz moderatsiya rad etdi: shablon tasdiqlanmagan")
        self.assertIn("Eskiz moderatsiya rad etdi: shablon tasdiqlanmagan", data['message'])
        self.assertNotIn("Xatolik sababi: Telefon raqami", data['message'])
        self.assertNotIn("shaxsiy to'lov havolasi bilan", data['message'])


class AvatarFallbackTemplateTests(TestCase):
    """Avatar 404 onerror fallback funksiyasi va shablon integratsiyasi testi."""

    def test_avatar_fallback_present_in_key_templates(self):
        import os
        from django.conf import settings as dj_settings

        tpl_root = os.path.join(dj_settings.BASE_DIR, 'templates')
        with open(os.path.join(tpl_root, 'base.html'), encoding='utf-8') as f:
            self.assertIn('function humoAvatarFallback(', f.read())

        for fname in ('admin_face_id_logs.html', 'manager_dashboard.html', 'admin_dashboard.html'):
            with open(os.path.join(tpl_root, fname), encoding='utf-8') as f:
                content = f.read()
                self.assertIn('humoAvatarFallback(', content, f"{fname} da humoAvatarFallback topilmadi")

        with open(os.path.join(tpl_root, 'teacher_dashboard.html'), encoding='utf-8') as f:
            content = f.read()
            self.assertIn('onerror=', content)
            self.assertIn('#eff6ff', content)















