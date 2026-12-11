"""
HUMO O'quv markazi — Guruh, Dars vaqti (TimeSlot) va O'quvchilarni ko'chirish servisi (transfer_service.py)

Barcha o'zgarishlar `transaction.atomic()` ichida bajariladi:
1. O'quvchi(lar)ni boshqa guruh va aniq `TimeSlot` ga o'tkazish (to'lov/davomat tarixi saqlanadi, dublikat tekshiriladi).
2. O'quvchi(lar)ning dars soatini almashtirish hamda `TimeSlot` vaqtini tahrirlash / birlashtirish.
3. `TimeSlot` (barcha faol o'quvchilari bilan) yoki butun guruhni boshqa o'qituvchiga o'tkazish.

Qat'iy qoidalar:
- Arxivdagi (`is_deleted=True`, `is_active=False`, `left_date__isnull=False`) o'quvchilarga MUTLAQO tegilmaydi.
- Har bir harakat `AuditLog` (`action_type='system'`) ga batafsil yoziladi.
- O'qituvchi jadvalidagi vaqt to'qnashuvlari (`TimeSlot` va `TeacherSchedule`) oldindan tekshiriladi.
"""
import re
from datetime import datetime, time

from django.db import transaction
from django.db.models import Q

from .models import AuditLog, Group, Student, Teacher, TeacherSchedule, TimeSlot
from .schedule_helper import parse_schedule_weekdays
from .validators import contains_cyrillic

WEEKDAY_NAMES_UZ = {
    0: 'Dushanba',
    1: 'Seshanba',
    2: 'Chorshanba',
    3: 'Payshanba',
    4: 'Juma',
    5: 'Shanba',
    6: 'Yakshanba',
}


def _normalize_phone_digits(phone_str: str | None) -> str:
    if not phone_str:
        return ''
    digits = re.sub(r'\D', '', str(phone_str))
    return digits[-9:] if len(digits) >= 9 else digits


def _actor_display_name(actor) -> str:
    if not actor or not getattr(actor, 'is_authenticated', False):
        return 'Admin'
    if hasattr(actor, 'staff_full_name') and actor.staff_full_name:
        return str(actor.staff_full_name)
    full = f"{getattr(actor, 'first_name', '')} {getattr(actor, 'last_name', '')}".strip()
    return full or getattr(actor, 'username', 'Admin')


def _format_timeslot(ts: TimeSlot | None) -> str:
    if not ts:
        return "Biriktirilmagan"
    st = ts.start_time.strftime('%H:%M') if hasattr(ts.start_time, 'strftime') else str(ts.start_time)[:5]
    et = ts.end_time.strftime('%H:%M') if hasattr(ts.end_time, 'strftime') else str(ts.end_time)[:5]
    return f"{ts.days} ({st}–{et})"


def parse_time_value(val) -> time | None:
    if isinstance(val, time):
        return val
    if not val:
        return None
    raw = str(val).strip()
    for fmt in ('%H:%M', '%H:%M:%S'):
        try:
            return datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    return None


def check_teacher_timeslot_conflict(
    teacher: Teacher | None,
    days_text: str,
    start_time_val,
    end_time_val,
    exclude_timeslot_id: int | None = None,
    exclude_group_id: int | None = None,
) -> list[dict]:
    """
    O'qituvchida berilgan hafta kunlari va vaqt oralig'ida:
      1. Boshqa `TimeSlot` bilan kesishuv (vaqt to'qnashuvi) bor-yo'qligini;
      2. `TeacherSchedule` da dam olish kuni yoki ish soatidan tashqari vaqtga tushmasligini
    tekshiradi va ogohlantirishlar ro'yxatini qaytaradi.
    """
    if not teacher:
        return []

    st = parse_time_value(start_time_val)
    et = parse_time_value(end_time_val)
    if not st or not et:
        return []

    target_weekdays = parse_schedule_weekdays(days_text)
    conflicts = []

    # 1. O'qituvchining boshqa TimeSlot lari bilan kesishuv
    other_qs = TimeSlot.objects.filter(group__teacher=teacher).select_related('group')
    if exclude_timeslot_id:
        other_qs = other_qs.exclude(id=exclude_timeslot_id)
    if exclude_group_id:
        other_qs = other_qs.exclude(group_id=exclude_group_id)

    for other in other_qs:
        other_days = parse_schedule_weekdays(other.days)
        overlap_days = sorted(target_weekdays & other_days)
        if not overlap_days:
            continue
        if st < other.end_time and other.start_time < et:
            day_names = ', '.join(WEEKDAY_NAMES_UZ.get(d, str(d)) for d in overlap_days)
            conflicts.append({
                'type': 'timeslot_overlap',
                'severity': 'danger',
                'group_id': other.group_id,
                'group_name': other.group.name,
                'timeslot_id': other.id,
                'timeslot_label': _format_timeslot(other),
                'overlap_days': day_names,
                'message': (
                    f"Vaqt to'qnashuvi! {teacher} da '{other.group.name}' guruhi "
                    f"[{_format_timeslot(other)}] bilan ({day_names}) kunlari vaqt kesishmoqda."
                ),
            })

    # 2. O'qituvchining shaxsiy haftalik grafigi (TeacherSchedule) bilan solishtirish
    schedules_map = {s.weekday: s for s in TeacherSchedule.objects.filter(teacher=teacher)}
    for w_idx in sorted(target_weekdays):
        sched = schedules_map.get(w_idx)
        if not sched:
            continue
        day_name = WEEKDAY_NAMES_UZ.get(w_idx, str(w_idx))
        if not sched.is_working_day:
            conflicts.append({
                'type': 'teacher_day_off',
                'severity': 'warning',
                'overlap_days': day_name,
                'message': f"Grafik ogohlantirishi: {teacher} uchun {day_name} kuni dam olish kuni sifatida belgilangan.",
            })
        elif (sched.work_start_time and st < sched.work_start_time) or (sched.work_end_time and et > sched.work_end_time):
            ws = sched.work_start_time.strftime('%H:%M')
            we = sched.work_end_time.strftime('%H:%M')
            conflicts.append({
                'type': 'teacher_outside_hours',
                'severity': 'warning',
                'overlap_days': day_name,
                'message': (
                    f"Grafik ogohlantirishi: {teacher} ning {day_name} ish vaqti ({ws}–{we}), "
                    f"tanlangan dars soati ({st.strftime('%H:%M')}–{et.strftime('%H:%M')}) ish vaqtidan tashqarida."
                ),
            })

    return conflicts


def find_duplicate_in_group(student: Student, target_group: Group) -> Student | None:
    """
    Maqsadli guruhda aynan shu ism-familiya va telefon raqamli faol o'quvchi
    allaqachon mavjudligini tekshiradi.
    """
    fn = (student.first_name or '').strip().lower()
    ln = (student.last_name or '').strip().lower()
    st_phones = {
        p for p in (_normalize_phone_digits(student.phone_1), _normalize_phone_digits(student.phone_2))
        if p
    }
    if not fn or not ln:
        return None

    candidates = Student.objects.filter(
        time_slot__group=target_group,
        is_active=True,
        is_deleted=False,
        left_date__isnull=True,
        first_name__iexact=fn,
        last_name__iexact=ln,
    ).exclude(id=student.id)

    for cand in candidates:
        cand_phones = {
            p for p in (_normalize_phone_digits(cand.phone_1), _normalize_phone_digits(cand.phone_2))
            if p
        }
        if (st_phones and cand_phones and (st_phones & cand_phones)) or (not st_phones and not cand_phones):
            return cand
    return None


def _active_students_for_ids(student_ids: list[int]):
    """Faqat faol, arxivlanmagan va ketmagan o'quvchilarni qulflab oladi."""
    return Student.objects.select_for_update().select_related(
        'time_slot', 'time_slot__group', 'time_slot__group__teacher', 'branch'
    ).filter(
        id__in=student_ids,
        is_active=True,
        is_deleted=False,
        left_date__isnull=True,
    )


# ─────────────────────────────────────────────────────────────
# 1. O'QUVCHI(LAR)NI BOSHQA GURUH VA DARS SOATIGA O'TKAZISH
# ─────────────────────────────────────────────────────────────

def transfer_students_to_group(
    student_ids: list[int],
    target_timeslot: TimeSlot,
    actor=None,
    reason: str = '',
) -> dict:
    """
    Bitta yoki bir nechta faol o'quvchini boshqa guruh va uning aniq TimeSlot iga o'tkazadi.
    - MonthlyPayment, Attendance, joined_date va payment_rate to'liq saqlanadi.
    - student.branch yangi guruh filialidan avtomatik sinxronlanadi.
    - Yangi guruhda xuddi shu ism-familiya va telefon raqamli faol o'quvchi bo'lsa dublikatning oldi olinadi.
    - Arxivdagi / nofaol o'quvchilarga tegilmaydi.
    """
    clean_ids = [int(sid) for sid in student_ids if str(sid).isdigit()]
    if not clean_ids:
        return {'status': 'error', 'message': "O'tkazish uchun birorta ham o'quvchi tanlanmadi."}

    target_group = target_timeslot.group
    target_slot_label = _format_timeslot(target_timeslot)
    actor_name = _actor_display_name(actor)
    reason_clean = (reason or '').strip()

    moved = []
    duplicates = []
    skipped_same = []

    with transaction.atomic():
        active_students = list(_active_students_for_ids(clean_ids))
        active_ids_found = {s.id for s in active_students}
        skipped_inactive_count = len(set(clean_ids) - active_ids_found)

        if not active_students:
            return {
                'status': 'error',
                'message': "Tanlangan o'quvchilar orasida faol o'quvchi topilmadi (arxivdagi o'quvchilar ko'chirilmaydi).",
            }

        for student in active_students:
            old_ts = student.time_slot
            old_group = old_ts.group if old_ts else None
            old_group_name = old_group.name if old_group else "Biriktirilmagan"
            old_slot_label = _format_timeslot(old_ts)

            if old_ts and old_ts.id == target_timeslot.id:
                skipped_same.append(f"{student.first_name} {student.last_name}")
                continue

            # Yangi guruhda dublikat borligini tekshirish (faqat boshqa guruhga o'tayotganda)
            if not old_group or old_group.id != target_group.id:
                dup = find_duplicate_in_group(student, target_group)
                if dup:
                    duplicates.append({
                        'student_id': student.id,
                        'student_name': f"{student.first_name} {student.last_name}",
                        'existing_id': dup.id,
                        'message': (
                            f"'{student.first_name} {student.last_name}' ({student.phone_1}) "
                            f"'{target_group.name}' guruhida allaqachon mavjud!"
                        ),
                    })
                    continue

            student.time_slot = target_timeslot
            if target_group.branch_id:
                student.branch_id = target_group.branch_id
            student.save(update_fields=['time_slot', 'branch'])

            AuditLog.objects.create(
                action_type='system',
                branch=target_group.branch or student.branch,
                actor=actor if getattr(actor, 'is_authenticated', False) else None,
                actor_name=actor_name,
                title=f"O'quvchi boshqa guruhga o'tkazildi: {student.first_name} {student.last_name}",
                details=(
                    f"Kim o'tkazdi: {actor_name}. O'quvchi: {student.first_name} {student.last_name} (ID: {student.id}). "
                    f"Eski: '{old_group_name}' [{old_slot_label}] -> "
                    f"Yangi: '{target_group.name}' [{target_slot_label}]. "
                    f"Sabab: {reason_clean or 'Koʻrsatilmagan'}."
                ),
            )
            moved.append({
                'id': student.id,
                'name': f"{student.first_name} {student.last_name}",
            })

    if not moved and duplicates:
        return {
            'status': 'error',
            'message': duplicates[0]['message'],
            'duplicates': duplicates,
            'moved_count': 0,
        }
    if not moved and skipped_same:
        return {
            'status': 'error',
            'message': "Tanlangan o'quvchi(lar) allaqachon aynan shu dars soatida.",
            'moved_count': 0,
        }

    msg = f"{len(moved)} ta o'quvchi '{target_group.name}' [{target_slot_label}] ga muvaffaqiyatli o'tkazildi."
    if duplicates:
        msg += f" ({len(duplicates)} ta dublikat sababli o'tkazib yuborildi)."
    if skipped_inactive_count:
        msg += f" ({skipped_inactive_count} ta arxiv/nofaol o'quvchiga tegilmadi)."

    return {
        'status': 'success',
        'message': msg,
        'moved': moved,
        'moved_count': len(moved),
        'duplicates': duplicates,
        'skipped_same': skipped_same,
        'skipped_inactive': skipped_inactive_count,
        'target_group_id': target_group.id,
        'target_group_name': target_group.name,
        'target_timeslot_id': target_timeslot.id,
    }


# ─────────────────────────────────────────────────────────────
# 2A. O'QUVCHI(LAR)NING DARS SOATINI ALMASHTIRISH (MAVJUD YOKI YANGI SOATGA)
# ─────────────────────────────────────────────────────────────

def change_students_timeslot(
    student_ids: list[int],
    group: Group,
    target_timeslot: TimeSlot | None = None,
    new_days: str = '',
    new_start_time=None,
    new_end_time=None,
    actor=None,
    reason: str = '',
    force_conflict: bool = False,
) -> dict:
    """
    Guruh ichida bir yoki bir nechta faol o'quvchining dars soatini mavjud TimeSlot ga
    yoki yangi yaratiladigan TimeSlot ga almashtiradi.
    """
    clean_ids = [int(sid) for sid in student_ids if str(sid).isdigit()]
    if not clean_ids:
        return {'status': 'error', 'message': "Birorta ham o'quvchi tanlanmadi."}

    actor_name = _actor_display_name(actor)
    reason_clean = (reason or '').strip()

    with transaction.atomic():
        if target_timeslot is None:
            days_clean = (new_days or '').strip()
            st = parse_time_value(new_start_time)
            et = parse_time_value(new_end_time)
            if not days_clean or not st or not et:
                return {'status': 'error', 'message': "Yangi dars kunlari, boshlanish va tugash vaqtini to'liq kiriting."}
            if contains_cyrillic(days_clean):
                return {'status': 'error', 'message': "Dars kunlarida faqat lotin alifbosidan foydalaning!"}
            if st >= et:
                return {'status': 'error', 'message': "Dars tugash vaqti boshlanish vaqtidan katta bo'lishi kerak!"}

            conflicts = check_teacher_timeslot_conflict(group.teacher, days_clean, st, et)
            if conflicts and not force_conflict:
                return {
                    'status': 'conflict',
                    'message': conflicts[0]['message'],
                    'conflicts': conflicts,
                }
            target_timeslot = TimeSlot.objects.create(
                group=group,
                days=days_clean,
                start_time=st,
                end_time=et,
            )
            created_new_slot = True
        else:
            created_new_slot = False

        active_students = list(_active_students_for_ids(clean_ids))
        if not active_students:
            if created_new_slot:
                raise ValueError("NO_ACTIVE_STUDENTS")
            return {'status': 'error', 'message': "Faol o'quvchilar topilmadi (arxivdagilar ko'chirilmaydi)."}

        moved_names = []
        duplicates = []
        target_group = target_timeslot.group
        target_slot_label = _format_timeslot(target_timeslot)

        for student in active_students:
            old_ts = student.time_slot
            old_group = old_ts.group if old_ts else None
            if old_ts and old_ts.id == target_timeslot.id:
                continue

            if not old_group or old_group.id != target_group.id:
                dup = find_duplicate_in_group(student, target_group)
                if dup:
                    duplicates.append(f"{student.first_name} {student.last_name}")
                    continue

            student.time_slot = target_timeslot
            if target_group.branch_id:
                student.branch_id = target_group.branch_id
            student.save(update_fields=['time_slot', 'branch'])
            moved_names.append(f"{student.first_name} {student.last_name}")

        if not moved_names:
            return {'status': 'error', 'message': "Tanlangan o'quvchilar allaqachon shu dars soatida yoki dublikat."}

        AuditLog.objects.create(
            action_type='system',
            branch=target_group.branch,
            actor=actor if getattr(actor, 'is_authenticated', False) else None,
            actor_name=actor_name,
            title=f"O'quvchilar dars soati almashtirildi ({len(moved_names)} ta) — {target_group.name}",
            details=(
                f"Kim bajarildi: {actor_name}. Guruh: '{target_group.name}'. "
                f"Yangi dars soati: [{target_slot_label}]. "
                f"O'quvchilar ({len(moved_names)} ta): {', '.join(moved_names[:15])}. "
                f"Sabab: {reason_clean or 'Koʻrsatilmagan'}."
            ),
        )

    return {
        'status': 'success',
        'message': f"{len(moved_names)} ta o'quvchining dars soati [{target_slot_label}] ga muvaffaqiyatli almashtirildi.",
        'moved_count': len(moved_names),
        'target_timeslot_id': target_timeslot.id,
        'created_new_slot': created_new_slot,
    }


# ─────────────────────────────────────────────────────────────
# 2B. GURUH TIMESLOT VAQTINI TAHRIRLASH YOKI IKKITA TIMESLOT NI BIRLASHTIRISH
# ─────────────────────────────────────────────────────────────

def update_or_merge_timeslot(
    source_timeslot: TimeSlot,
    mode: str = 'edit',
    days: str = '',
    start_time=None,
    end_time=None,
    merge_target_timeslot: TimeSlot | None = None,
    delete_source_after_merge: bool = True,
    actor=None,
    reason: str = '',
    force_conflict: bool = False,
) -> dict:
    """
    1. mode='edit': Mavjud TimeSlot ning kunlari va soatini o'zgartiradi (o'qituvchi jadvali bilan to'qnashuv tekshiriladi).
       Barcha faol o'quvchilar birorta ham yo'qotishsiz yangi vaqtga o'tadi.
    2. mode='merge': source_timeslot dagi barcha faol o'quvchilarni merge_target_timeslot ga birlashtiradi
       (dublikatsiz, arxivdagi o'quvchilarga tegmasdan).
    """
    actor_name = _actor_display_name(actor)
    reason_clean = (reason or '').strip()
    old_label = _format_timeslot(source_timeslot)
    grp = source_timeslot.group

    if mode == 'edit':
        days_clean = (days or '').strip()
        st = parse_time_value(start_time)
        et = parse_time_value(end_time)
        if not days_clean or not st or not et:
            return {'status': 'error', 'message': "Dars kunlari, boshlanish va tugash vaqtini to'liq kiriting."}
        if contains_cyrillic(days_clean):
            return {'status': 'error', 'message': "Dars kunlarida faqat lotin alifbosidan foydalaning!"}
        if st >= et:
            return {'status': 'error', 'message': "Tugash vaqti boshlanish vaqtidan katta bo'lishi kerak!"}

        conflicts = check_teacher_timeslot_conflict(
            grp.teacher, days_clean, st, et, exclude_timeslot_id=source_timeslot.id
        )
        if conflicts and not force_conflict:
            return {
                'status': 'conflict',
                'message': conflicts[0]['message'],
                'conflicts': conflicts,
            }

        with transaction.atomic():
            active_count = Student.objects.filter(
                time_slot=source_timeslot, is_active=True, is_deleted=False, left_date__isnull=True
            ).count()
            source_timeslot.days = days_clean
            source_timeslot.start_time = st
            source_timeslot.end_time = et
            source_timeslot.save(update_fields=['days', 'start_time', 'end_time'])

            new_label = _format_timeslot(source_timeslot)
            AuditLog.objects.create(
                action_type='system',
                branch=grp.branch,
                actor=actor if getattr(actor, 'is_authenticated', False) else None,
                actor_name=actor_name,
                title=f"Dars vaqti o'zgartirildi: {grp.name}",
                details=(
                    f"Kim o'zgartirdi: {actor_name}. Guruh: '{grp.name}'. "
                    f"Eski vaqt: [{old_label}] -> Yangi vaqt: [{new_label}]. "
                    f"Faol o'quvchilar: {active_count} ta. Sabab: {reason_clean or 'Koʻrsatilmagan'}."
                ),
            )

        return {
            'status': 'success',
            'message': f"Dars vaqti [{old_label}] -> [{new_label}] ga muvaffaqiyatli yangilandi ({active_count} ta faol o'quvchi).",
            'timeslot_id': source_timeslot.id,
            'active_count': active_count,
        }

    if mode == 'merge':
        if not merge_target_timeslot:
            return {'status': 'error', 'message': "Birlashtirish uchun maqsadli dars soatini tanlang."}
        if merge_target_timeslot.id == source_timeslot.id:
            return {'status': 'error', 'message': "Bir xil dars soatini o'ziga birlashtirib bo'lmaydi."}

        target_group = merge_target_timeslot.group
        target_label = _format_timeslot(merge_target_timeslot)

        with transaction.atomic():
            active_students = list(
                Student.objects.select_for_update().filter(
                    time_slot=source_timeslot,
                    is_active=True,
                    is_deleted=False,
                    left_date__isnull=True,
                )
            )
            moved_count = 0
            duplicates = []

            for st in active_students:
                if target_group.id != grp.id:
                    dup = find_duplicate_in_group(st, target_group)
                    if dup:
                        duplicates.append(f"{st.first_name} {st.last_name}")
                        continue
                st.time_slot = merge_target_timeslot
                if target_group.branch_id:
                    st.branch_id = target_group.branch_id
                st.save(update_fields=['time_slot', 'branch'])
                moved_count += 1

            source_deleted = False
            if delete_source_after_merge and not duplicates:
                has_inactive = Student.all_objects.filter(time_slot=source_timeslot).filter(
                    Q(is_active=False) | Q(is_deleted=True) | Q(left_date__isnull=False)
                ).exists()
                if not has_inactive:
                    source_timeslot.delete()
                    source_deleted = True

            AuditLog.objects.create(
                action_type='system',
                branch=target_group.branch or grp.branch,
                actor=actor if getattr(actor, 'is_authenticated', False) else None,
                actor_name=actor_name,
                title=f"Dars soatlari birlashtirildi: {grp.name} -> {target_group.name}",
                details=(
                    f"Kim bajardi: {actor_name}. Manba: '{grp.name}' [{old_label}] -> "
                    f"Maqsad: '{target_group.name}' [{target_label}]. "
                    f"Ko'chirilgan faol o'quvchilar: {moved_count} ta. "
                    f"Dublikatlar (o'tkazib yuborildi): {len(duplicates)} ta. "
                    f"Eski soat o'chirildi: {'Ha' if source_deleted else 'Yoʻq'}. "
                    f"Sabab: {reason_clean or 'Koʻrsatilmagan'}."
                ),
            )

        msg = f"[{old_label}] soatidagi {moved_count} ta faol o'quvchi [{target_label}] ga muvaffaqiyatli birlashtirildi."
        if duplicates:
            msg += f" ({len(duplicates)} ta dublikat sababli o'tkazib yuborildi)."
        return {
            'status': 'success',
            'message': msg,
            'moved_count': moved_count,
            'duplicates': duplicates,
            'source_deleted': source_deleted,
        }

    return {'status': 'error', 'message': "Noto'g'ri amal turi."}


# ─────────────────────────────────────────────────────────────
# 3. TIMESLOT YOKI BUTUN GURUHNI BOSHQA O'QITUVCHIGA O'TKAZISH
# ─────────────────────────────────────────────────────────────

def transfer_timeslot_to_teacher(
    source_timeslot: TimeSlot,
    target_teacher: Teacher,
    mode: str = 'existing_group',
    target_group: Group | None = None,
    new_group_name: str = '',
    new_group_subject: str = '',
    actor=None,
    reason: str = '',
    force_conflict: bool = False,
) -> dict:
    """
    Tanlangan TimeSlot (va undagi barcha faol o'quvchilar) ni yoki butun guruhni boshqa o'qituvchiga o'tkazadi:
    - mode='existing_group': target_teacher ning mavjud guruhiga o'tkazadi.
    - mode='new_group': target_teacher nomiga yangi guruh yaratib, TimeSlot va faol o'quvchilarni unga o'tkazadi.
    - mode='whole_group': butun guruhni (barcha TimeSlot lari bilan) target_teacher ga o'tkazadi.
    Arxivdagi / nofaol o'quvchilarga tegilmaydi; barcha to'lovlar va davomatlar saqlanib qoladi.
    """
    actor_name = _actor_display_name(actor)
    reason_clean = (reason or '').strip()
    old_group = source_timeslot.group
    old_teacher = old_group.teacher
    old_teacher_name = str(old_teacher) if old_teacher else "O'qituvchisiz"
    new_teacher_name = str(target_teacher)
    slot_label = _format_timeslot(source_timeslot)

    # 1. Butun guruhni o'tkazish rejimi
    if mode == 'whole_group':
        all_slots = list(old_group.time_slots.all())
        all_conflicts = []
        for ts in all_slots:
            all_conflicts.extend(
                check_teacher_timeslot_conflict(
                    target_teacher, ts.days, ts.start_time, ts.end_time, exclude_group_id=old_group.id
                )
            )
        if all_conflicts and not force_conflict:
            return {
                'status': 'conflict',
                'message': all_conflicts[0]['message'],
                'conflicts': all_conflicts,
            }

        with transaction.atomic():
            active_count = Student.objects.filter(
                time_slot__group=old_group, is_active=True, is_deleted=False, left_date__isnull=True
            ).count()
            old_group.teacher = target_teacher
            old_group.save(update_fields=['teacher'])

            AuditLog.objects.create(
                action_type='system',
                branch=old_group.branch,
                actor=actor if getattr(actor, 'is_authenticated', False) else None,
                actor_name=actor_name,
                title=f"Butun guruh boshqa o'qituvchiga o'tkazildi: {old_group.name}",
                details=(
                    f"Kim o'tkazdi: {actor_name}. Guruh: '{old_group.name}'. "
                    f"Eski o'qituvchi: '{old_teacher_name}' -> Yangi o'qituvchi: '{new_teacher_name}'. "
                    f"Dars soatlari: {len(all_slots)} ta, Faol o'quvchilar: {active_count} ta. "
                    f"Sabab: {reason_clean or 'Koʻrsatilmagan'}."
                ),
            )

        return {
            'status': 'success',
            'message': f"'{old_group.name}' guruhi ({active_count} ta faol o'quvchi) '{new_teacher_name}' ga muvaffaqiyatli o'tkazildi.",
            'target_group_id': old_group.id,
            'moved_count': active_count,
        }

    # 2. Alohida TimeSlot ni boshqa o'qituvchining mavjud yoki yangi guruhiga o'tkazish
    conflicts = check_teacher_timeslot_conflict(
        target_teacher,
        source_timeslot.days,
        source_timeslot.start_time,
        source_timeslot.end_time,
        exclude_timeslot_id=source_timeslot.id,
    )
    if conflicts and not force_conflict:
        return {
            'status': 'conflict',
            'message': conflicts[0]['message'],
            'conflicts': conflicts,
        }

    if mode == 'existing_group':
        if not target_group:
            return {'status': 'error', 'message': "Maqsadli guruh tanlanmadi."}
        if target_group.teacher_id != target_teacher.id:
            return {'status': 'error', 'message': "Tanlangan guruh ko'rsatilgan o'qituvchiga tegishli emas."}
        if target_group.id == old_group.id:
            return {'status': 'error', 'message': "Dars soati allaqachon aynan shu guruhda."}
    elif mode == 'new_group':
        g_name = (new_group_name or '').strip() or old_group.name
        g_subj = (new_group_subject or '').strip() or old_group.subject_name
        if contains_cyrillic(g_name) or contains_cyrillic(g_subj):
            return {'status': 'error', 'message': "Yangi guruh va fan nomida faqat lotin alifbosidan foydalaning!"}
    else:
        return {'status': 'error', 'message': "Noto'g'ri o'tkazish rejimi."}

    with transaction.atomic():
        if mode == 'new_group':
            dest_group = Group.objects.create(
                name=g_name,
                subject=g_subj,
                teacher=target_teacher,
                branch=target_teacher.branch or old_group.branch,
            )
        else:
            dest_group = target_group

        active_students = list(
            Student.objects.select_for_update().filter(
                time_slot=source_timeslot,
                is_active=True,
                is_deleted=False,
                left_date__isnull=True,
            )
        )
        has_inactive = Student.all_objects.filter(time_slot=source_timeslot).filter(
            Q(is_active=False) | Q(is_deleted=True) | Q(left_date__isnull=False)
        ).exists()

        duplicates = []
        eligible_students = []
        for st in active_students:
            dup = find_duplicate_in_group(st, dest_group)
            if dup:
                duplicates.append(f"{st.first_name} {st.last_name}")
            else:
                eligible_students.append(st)

        if not has_inactive and not duplicates:
            # TimeSlot ning o'zini to'liq yangi guruhga ko'chiramiz
            source_timeslot.group = dest_group
            source_timeslot.save(update_fields=['group'])
            final_ts = source_timeslot
            for st in eligible_students:
                if dest_group.branch_id and st.branch_id != dest_group.branch_id:
                    st.branch_id = dest_group.branch_id
                    st.save(update_fields=['branch'])
        else:
            # Arxivdagi / nofaol o'quvchilarga (yoki dublikatga) tegmaslik uchun yangi guruhda xuddi shu TimeSlot ochamiz
            final_ts = TimeSlot.objects.create(
                group=dest_group,
                days=source_timeslot.days,
                start_time=source_timeslot.start_time,
                end_time=source_timeslot.end_time,
            )
            for st in eligible_students:
                st.time_slot = final_ts
                if dest_group.branch_id:
                    st.branch_id = dest_group.branch_id
                st.save(update_fields=['time_slot', 'branch'])

        AuditLog.objects.create(
            action_type='system',
            branch=dest_group.branch or old_group.branch,
            actor=actor if getattr(actor, 'is_authenticated', False) else None,
            actor_name=actor_name,
            title=f"Dars soati boshqa o'qituvchiga o'tkazildi: [{slot_label}] -> {new_teacher_name}",
            details=(
                f"Kim o'tkazdi: {actor_name}. "
                f"Eski o'qituvchi: '{old_teacher_name}' (Guruh: '{old_group.name}') -> "
                f"Yangi o'qituvchi: '{new_teacher_name}' (Guruh: '{dest_group.name}'). "
                f"Dars soati: [{slot_label}]. O'tkazilgan faol o'quvchilar: {len(eligible_students)} ta. "
                f"Dublikat sababli qoldirildi: {len(duplicates)} ta. "
                f"Sabab: {reason_clean or 'Koʻrsatilmagan'}."
            ),
        )

    msg = (
        f"[{slot_label}] dars soati va undagi {len(eligible_students)} ta faol o'quvchi "
        f"'{new_teacher_name}' ({dest_group.name}) ga muvaffaqiyatli o'tkazildi."
    )
    if duplicates:
        msg += f" ({len(duplicates)} ta dublikat sababli o'tkazib yuborildi)."

    return {
        'status': 'success',
        'message': msg,
        'moved_count': len(eligible_students),
        'duplicates': duplicates,
        'target_group_id': dest_group.id,
        'target_group_name': dest_group.name,
        'target_timeslot_id': final_ts.id,
    }
