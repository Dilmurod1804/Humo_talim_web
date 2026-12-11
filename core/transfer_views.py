"""
HUMO O'quv markazi — Guruh, Dars vaqti (TimeSlot) va O'quvchilarni ko'chirish view'lari (transfer_views.py)

Barcha endpointlar qat'iy `@admin_required` va `is_admin_or_manager` hamda Multi-Branch
(`enforce_branch_access`) himoyasiga ega.
"""
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect

from .auth_views import admin_required, is_admin_or_manager, render_403
from .branch_utils import apply_branch_filter, enforce_branch_access, get_active_branch
from .models import Group, Student, Teacher, TimeSlot
from .payment_views import _is_ajax
from .transfer_service import (
    change_students_timeslot,
    check_teacher_timeslot_conflict,
    transfer_students_to_group,
    transfer_timeslot_to_teacher,
    update_or_merge_timeslot,
)


def _extract_student_ids(request) -> list[int]:
    ids = []
    raw_list = request.POST.getlist('student_ids')
    if not raw_list and request.POST.get('student_id'):
        raw_list = [request.POST.get('student_id')]
    for item in raw_list:
        for part in str(item).split(','):
            part = part.strip()
            if part.isdigit():
                ids.append(int(part))
    # Tartibni saqlagan holda dublikat ID larni olib tashlash
    seen = set()
    unique_ids = []
    for sid in ids:
        if sid not in seen:
            seen.add(sid)
            unique_ids.append(sid)
    return unique_ids


def _deny_response(request, msg: str):
    if _is_ajax(request):
        return JsonResponse({'status': 'error', 'message': msg}, status=403)
    return render_403(request, msg)


@admin_required
def api_groups_timeslots(request):
    """
    Modallar uchun dinamik ma'lumotlar:
    Joriy filialdagi barcha guruhlar (va ularning TimeSlot lari) hamda faol o'qituvchilar ro'yxati.
    """
    if not is_admin_or_manager(request):
        return JsonResponse({'status': 'error', 'message': "Ruxsat berilmagan."}, status=403)

    active_branch = get_active_branch(request)
    groups_qs = apply_branch_filter(
        Group.objects.select_related('teacher', 'branch').prefetch_related('time_slots').order_by('name'),
        branch=active_branch,
    )
    teachers_qs = apply_branch_filter(
        Teacher.objects.filter(is_active=True).select_related('branch').prefetch_related('groups').order_by('first_name', 'last_name'),
        branch=active_branch,
    )

    groups_data = []
    for g in groups_qs:
        slots = [
            {
                'id': ts.id,
                'days': ts.days,
                'start_time': ts.start_time.strftime('%H:%M'),
                'end_time': ts.end_time.strftime('%H:%M'),
                'label': f"{ts.days} | {ts.start_time.strftime('%H:%M')}–{ts.end_time.strftime('%H:%M')}",
            }
            for ts in g.time_slots.all().order_by('start_time', 'id')
        ]
        groups_data.append({
            'id': g.id,
            'name': g.name,
            'subject': g.subject_name,
            'teacher_id': g.teacher_id,
            'teacher_name': str(g.teacher) if g.teacher else "O'qituvchisiz",
            'branch_name': g.branch.name if g.branch else '',
            'time_slots': slots,
        })

    teachers_data = []
    for t in teachers_qs:
        t_groups = [
            {
                'id': g.id,
                'name': g.name,
                'subject': g.subject_name,
            }
            for g in t.groups.all().order_by('name')
            if (active_branch is None or g.branch_id == active_branch.id)
        ]
        teachers_data.append({
            'id': t.id,
            'name': f"{t.first_name} {t.last_name}".strip(),
            'phone': t.phone or '',
            'groups': t_groups,
        })

    return JsonResponse({
        'status': 'success',
        'groups': groups_data,
        'teachers': teachers_data,
    })


@admin_required
def api_teacher_conflict_check(request):
    """Real-vaqtda o'qituvchi jadvali to'qnashuvini tekshirish (GET/AJAX)."""
    if not is_admin_or_manager(request):
        return JsonResponse({'status': 'error', 'message': "Ruxsat berilmagan."}, status=403)

    teacher_id = request.GET.get('teacher_id', '').strip()
    days = request.GET.get('days', '').strip()
    start_time = request.GET.get('start_time', '').strip()
    end_time = request.GET.get('end_time', '').strip()
    exclude_ts = request.GET.get('exclude_timeslot_id', '').strip()
    exclude_grp = request.GET.get('exclude_group_id', '').strip()

    if not teacher_id.isdigit():
        return JsonResponse({'status': 'success', 'has_conflicts': False, 'conflicts': []})

    teacher = Teacher.objects.filter(id=int(teacher_id)).first()
    if not teacher:
        return JsonResponse({'status': 'success', 'has_conflicts': False, 'conflicts': []})
    if not enforce_branch_access(request, teacher.branch_id):
        return JsonResponse({'status': 'error', 'message': "Ruxsat berilmagan."}, status=403)

    conflicts = check_teacher_timeslot_conflict(
        teacher=teacher,
        days_text=days,
        start_time_val=start_time,
        end_time_val=end_time,
        exclude_timeslot_id=int(exclude_ts) if exclude_ts.isdigit() else None,
        exclude_group_id=int(exclude_grp) if exclude_grp.isdigit() else None,
    )
    return JsonResponse({
        'status': 'success',
        'has_conflicts': bool(conflicts),
        'conflicts': conflicts,
    })


@admin_required
def admin_transfer_students(request):
    """1. Bitta yoki bir nechta faol o'quvchini boshqa guruh va TimeSlot ga o'tkazish."""
    if not is_admin_or_manager(request):
        return _deny_response(request, "O'quvchini boshqa guruhga o'tkazish faqat Admin va Menejer uchun ruxsat etilgan!")

    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': "Faqat POST so'rovi qabul qilinadi."}, status=405)

    student_ids = _extract_student_ids(request)
    target_timeslot_id = request.POST.get('target_timeslot_id', '').strip()
    reason = request.POST.get('reason', '').strip()

    if not target_timeslot_id.isdigit():
        err = "Maqsadli dars soati (TimeSlot) tanlanmadi."
        if _is_ajax(request):
            return JsonResponse({'status': 'error', 'message': err}, status=400)
        messages.error(request, err)
        return redirect(request.POST.get('next') or request.META.get('HTTP_REFERER') or 'admin_dashboard')

    target_ts = get_object_or_404(TimeSlot.objects.select_related('group__branch'), id=int(target_timeslot_id))
    if not enforce_branch_access(request, target_ts.group.branch_id):
        return _deny_response(request, "Boshqa filial guruhiga o'quvchi o'tkazish taqiqlangan!")

    # Har bir tanlangan o'quvchining filial ruxsatini tekshirish
    for st in Student.objects.filter(id__in=student_ids):
        if not enforce_branch_access(request, st.branch_id):
            return _deny_response(request, "Boshqa filial o'quvchisini ko'chirish taqiqlangan!")

    result = transfer_students_to_group(
        student_ids=student_ids,
        target_timeslot=target_ts,
        actor=request.user,
        reason=reason,
    )

    if _is_ajax(request):
        http_status = 200 if result['status'] == 'success' else 400
        return JsonResponse(result, status=http_status)

    if result['status'] == 'success':
        messages.success(request, result['message'])
    else:
        messages.error(request, result['message'])
    return redirect(request.POST.get('next') or request.META.get('HTTP_REFERER') or 'admin_dashboard')


@admin_required
def admin_change_students_timeslot(request, group_id):
    """2A. O'quvchi(lar)ning dars soatini guruh ichida mavjud yoki yangi TimeSlot ga almashtirish."""
    if not is_admin_or_manager(request):
        return _deny_response(request, "Dars soatini almashtirish faqat Admin va Menejer uchun ruxsat etilgan!")

    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': "Faqat POST so'rovi qabul qilinadi."}, status=405)

    group = get_object_or_404(Group.objects.select_related('teacher', 'branch'), id=group_id)
    if not enforce_branch_access(request, group.branch_id):
        return _deny_response(request, "Boshqa filial guruhida dars soatini almashtirish taqiqlangan!")

    student_ids = _extract_student_ids(request)
    for st in Student.objects.filter(id__in=student_ids):
        if not enforce_branch_access(request, st.branch_id):
            return _deny_response(request, "Boshqa filial o'quvchisini ko'chirish taqiqlangan!")

    slot_mode = request.POST.get('slot_mode', 'existing').strip().lower()
    reason = request.POST.get('reason', '').strip()
    force_conflict = request.POST.get('force_conflict') in ('1', 'true', 'True', 'on')

    target_ts = None
    if slot_mode == 'existing':
        ts_id = request.POST.get('target_timeslot_id', '').strip()
        if not ts_id.isdigit():
            err = "Maqsadli dars soati tanlanmadi."
            if _is_ajax(request):
                return JsonResponse({'status': 'error', 'message': err}, status=400)
            messages.error(request, err)
            return redirect('admin_group_detail', id=group.id)
        target_ts = get_object_or_404(TimeSlot.objects.select_related('group__branch'), id=int(ts_id))
        if not enforce_branch_access(request, target_ts.group.branch_id):
            return _deny_response(request, "Boshqa filial dars soatiga o'tkazish taqiqlangan!")

    try:
        result = change_students_timeslot(
            student_ids=student_ids,
            group=group,
            target_timeslot=target_ts,
            new_days=request.POST.get('new_days', ''),
            new_start_time=request.POST.get('new_start_time', ''),
            new_end_time=request.POST.get('new_end_time', ''),
            actor=request.user,
            reason=reason,
            force_conflict=force_conflict,
        )
    except ValueError as ve:
        if str(ve) == 'NO_ACTIVE_STUDENTS':
            result = {'status': 'error', 'message': "Faol o'quvchilar topilmadi (arxivdagilar ko'chirilmaydi)."}
        else:
            raise

    if _is_ajax(request):
        http_status = 200 if result['status'] in ('success', 'conflict') else 400
        return JsonResponse(result, status=http_status)

    if result['status'] == 'success':
        messages.success(request, result['message'])
    elif result['status'] == 'conflict':
        messages.warning(request, result['message'])
    else:
        messages.error(request, result['message'])
    return redirect(request.POST.get('next') or 'admin_group_detail', id=group.id)


@admin_required
def admin_timeslot_update_or_merge(request, timeslot_id):
    """2B. Mavjud TimeSlot vaqtini tahrirlash yoki boshqa TimeSlot ga birlashtirish."""
    if not is_admin_or_manager(request):
        return _deny_response(request, "Dars soatini o'zgartirish faqat Admin va Menejer uchun ruxsat etilgan!")

    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': "Faqat POST so'rovi qabul qilinadi."}, status=405)

    source_ts = get_object_or_404(TimeSlot.objects.select_related('group__teacher', 'group__branch'), id=timeslot_id)
    if not enforce_branch_access(request, source_ts.group.branch_id):
        return _deny_response(request, "Boshqa filial dars soatini o'zgartirish taqiqlangan!")

    mode = request.POST.get('mode', 'edit').strip().lower()
    reason = request.POST.get('reason', '').strip()
    force_conflict = request.POST.get('force_conflict') in ('1', 'true', 'True', 'on')

    merge_target = None
    if mode == 'merge':
        target_id = request.POST.get('merge_target_timeslot_id', '').strip()
        if not target_id.isdigit():
            err = "Birlashtirish uchun maqsadli dars soatini tanlang."
            if _is_ajax(request):
                return JsonResponse({'status': 'error', 'message': err}, status=400)
            messages.error(request, err)
            return redirect('admin_group_detail', id=source_ts.group_id)
        merge_target = get_object_or_404(TimeSlot.objects.select_related('group__branch'), id=int(target_id))
        if not enforce_branch_access(request, merge_target.group.branch_id):
            return _deny_response(request, "Boshqa filial dars soati bilan birlashtirish taqiqlangan!")

    delete_source = request.POST.get('delete_source', '1') in ('1', 'true', 'True', 'on')
    group_id_for_redirect = source_ts.group_id

    result = update_or_merge_timeslot(
        source_timeslot=source_ts,
        mode=mode,
        days=request.POST.get('days', ''),
        start_time=request.POST.get('start_time', ''),
        end_time=request.POST.get('end_time', ''),
        merge_target_timeslot=merge_target,
        delete_source_after_merge=delete_source,
        actor=request.user,
        reason=reason,
        force_conflict=force_conflict,
    )

    if _is_ajax(request):
        http_status = 200 if result['status'] in ('success', 'conflict') else 400
        return JsonResponse(result, status=http_status)

    if result['status'] == 'success':
        messages.success(request, result['message'])
    elif result['status'] == 'conflict':
        messages.warning(request, result['message'])
    else:
        messages.error(request, result['message'])
    return redirect(request.POST.get('next') or 'admin_group_detail', id=group_id_for_redirect)


@admin_required
def admin_timeslot_transfer_teacher(request, timeslot_id):
    """3. TimeSlot (barcha faol o'quvchilari bilan) yoki butun guruhni boshqa o'qituvchiga o'tkazish."""
    if not is_admin_or_manager(request):
        return _deny_response(request, "Dars soatini boshqa o'qituvchiga o'tkazish faqat Admin va Menejer uchun ruxsat etilgan!")

    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': "Faqat POST so'rovi qabul qilinadi."}, status=405)

    source_ts = get_object_or_404(TimeSlot.objects.select_related('group__teacher', 'group__branch'), id=timeslot_id)
    if not enforce_branch_access(request, source_ts.group.branch_id):
        return _deny_response(request, "Boshqa filial dars soatini ko'chirish taqiqlangan!")

    teacher_id = request.POST.get('target_teacher_id', '').strip()
    if not teacher_id.isdigit():
        err = "Yangi o'qituvchini tanlang."
        if _is_ajax(request):
            return JsonResponse({'status': 'error', 'message': err}, status=400)
        messages.error(request, err)
        return redirect('admin_group_detail', id=source_ts.group_id)

    target_teacher = get_object_or_404(Teacher.objects.select_related('branch'), id=int(teacher_id))
    if not enforce_branch_access(request, target_teacher.branch_id):
        return _deny_response(request, "Boshqa filial o'qituvchisiga o'tkazish taqiqlangan!")

    mode = request.POST.get('mode', 'existing_group').strip().lower()
    target_group = None
    if mode == 'existing_group':
        tg_id = request.POST.get('target_group_id', '').strip()
        if tg_id.isdigit():
            target_group = get_object_or_404(Group.objects.select_related('branch'), id=int(tg_id))
            if not enforce_branch_access(request, target_group.branch_id):
                return _deny_response(request, "Boshqa filial guruhiga o'tkazish taqiqlangan!")

    force_conflict = request.POST.get('force_conflict') in ('1', 'true', 'True', 'on')
    old_group_id = source_ts.group_id

    result = transfer_timeslot_to_teacher(
        source_timeslot=source_ts,
        target_teacher=target_teacher,
        mode=mode,
        target_group=target_group,
        new_group_name=request.POST.get('new_group_name', ''),
        new_group_subject=request.POST.get('new_group_subject', ''),
        actor=request.user,
        reason=request.POST.get('reason', ''),
        force_conflict=force_conflict,
    )

    if _is_ajax(request):
        http_status = 200 if result['status'] in ('success', 'conflict') else 400
        return JsonResponse(result, status=http_status)

    if result['status'] == 'success':
        messages.success(request, result['message'])
    elif result['status'] == 'conflict':
        messages.warning(request, result['message'])
    else:
        messages.error(request, result['message'])
    return redirect(request.POST.get('next') or 'admin_group_detail', id=old_group_id)
