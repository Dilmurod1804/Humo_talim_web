"""
HUMO O'quv markazi — Filiallar Boshqaruvi va Filial Almashtirish (branch_views.py)
Faqat Markaz Rahbari (Superadmin / Admin) filiallarni yaratishi, tahrirlashi,
faol/nofaol qilishi va barcha filiallar kesimida tahlil qilishi mumkin.
"""
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify

from .auth_views import admin_only_required, admin_required, is_admin_user, render_403
from .branch_utils import get_user_locked_branch
from .models import AuditLog, Branch, Group, Manager, Teacher
from .payment_views import (
    _build_payments_data,
    _fmt_money,
    get_active_students_qs,
    get_payment_type_aggregates,
    normalize_month_str,
)


def _generate_unique_branch_code(name: str, raw_code: str = '', exclude_id: int | None = None) -> str:
    base = slugify(raw_code or name) or 'filial'
    base = base[:40]
    candidate = base
    idx = 2
    qs = Branch.objects.all()
    if exclude_id:
        qs = qs.exclude(id=exclude_id)
    while qs.filter(code=candidate).exists():
        candidate = f"{base}-{idx}"[:50]
        idx += 1
    return candidate


def build_branches_stats_summary(req_month: str | None = None, include_inactive: bool = False):
    """
    Har bir filial bo'yicha asosiy KPI ko'rsatkichlarini hisoblaydi:
    - Faol guruhlar soni
    - O'qituvchilar va menejerlar soni
    - Faol o'quvchilar soni
    - Joriy oy tushumi (so'm)
    - Joriy oy umumiy qarzdorligi (so'm)
    Shuningdek barcha filiallar yig'indisini (totals) qaytaradi.
    """
    norm_month, _, _ = normalize_month_str(req_month)
    branches_qs = Branch.objects.all().order_by('id')
    if not include_inactive:
        branches_qs = branches_qs.filter(is_active=True)

    branch_cards = []
    totals = {
        'branches_count': 0,
        'groups_count': 0,
        'teachers_count': 0,
        'managers_count': 0,
        'students_count': 0,
        'paid_count': 0,
        'unpaid_count': 0,
        'revenue': 0,
        'debt': 0,
    }

    for br in branches_qs:
        groups_cnt = Group.objects.filter(branch=br).count()
        teachers_cnt = Teacher.objects.filter(branch=br, is_active=True).count()
        managers_cnt = Manager.objects.filter(branch=br, is_active=True).count()

        students_qs = get_active_students_qs(branch=br)
        _, stats = _build_payments_data(students_qs, norm_month, status_filter='all', branch=br)
        pay_agg = get_payment_type_aggregates(month=norm_month, branch=br)

        active_students_cnt = stats.get('total_students', 0)
        revenue_val = pay_agg.get('total_all', 0)
        debt_val = stats.get('debt_sum', 0)
        paid_cnt = stats.get('paid_count', 0)
        unpaid_cnt = stats.get('unpaid_count', 0)

        branch_cards.append({
            'branch': br,
            'groups_count': groups_cnt,
            'teachers_count': teachers_cnt,
            'managers_count': managers_cnt,
            'students_count': active_students_cnt,
            'paid_count': paid_cnt,
            'unpaid_count': unpaid_cnt,
            'revenue': revenue_val,
            'revenue_formatted': _fmt_money(revenue_val),
            'debt': debt_val,
            'debt_formatted': _fmt_money(debt_val),
            'pay_agg': pay_agg,
        })

        totals['branches_count'] += 1
        totals['groups_count'] += groups_cnt
        totals['teachers_count'] += teachers_cnt
        totals['managers_count'] += managers_cnt
        totals['students_count'] += active_students_cnt
        totals['paid_count'] += paid_cnt
        totals['unpaid_count'] += unpaid_cnt
        totals['revenue'] += revenue_val
        totals['debt'] += debt_val

    totals['revenue_formatted'] = _fmt_money(totals['revenue'])
    totals['debt_formatted'] = _fmt_money(totals['debt'])
    return branch_cards, totals, norm_month


@admin_only_required
def admin_branches_list(request):
    """Filiallar boshqaruvi sahifasi (/admin/branches/) — Faqat Admin."""
    branch_cards, totals, norm_month = build_branches_stats_summary(
        req_month=request.GET.get('month'),
        include_inactive=True,
    )
    return render(request, 'admin_branches.html', {
        'branch_cards': branch_cards,
        'totals': totals,
        'current_month': norm_month,
    })


@admin_only_required
def admin_branch_create(request):
    """Yangi filial yaratish (POST) — Faqat Admin."""
    if request.method != 'POST':
        return redirect('admin_branches_list')

    name = request.POST.get('name', '').strip()
    raw_code = request.POST.get('code', '').strip()
    address = request.POST.get('address', '').strip()
    phone = request.POST.get('phone', '').strip()

    if not name:
        messages.error(request, "Filial nomini kiritish majburiy!")
        return redirect('admin_branches_list')

    code = _generate_unique_branch_code(name, raw_code=raw_code)
    br = Branch.objects.create(
        name=name,
        code=code,
        address=address,
        phone=phone,
        is_active=True,
    )

    try:
        actor = request.user if getattr(request, 'user', None) and request.user.is_authenticated else None
        AuditLog.objects.create(
            action_type='system',
            branch=br,
            actor=actor,
            actor_name=actor.staff_full_name if actor else 'Admin',
            title=f"Yangi filial qo'shildi: {br.name}",
            details=f"Kod: {br.code}, Manzil: {br.address or '-'}, Telefon: {br.phone or '-'}",
        )
    except Exception:
        pass

    messages.success(request, f"'{br.name}' filiali muvaffaqiyatli yaratildi!")
    return redirect('admin_branches_list')


@admin_only_required
def admin_branch_edit(request, id):
    """Filial ma'lumotlarini tahrirlash (POST) — Faqat Admin."""
    br = get_object_or_404(Branch, id=id)
    if request.method != 'POST':
        return redirect('admin_branches_list')

    name = request.POST.get('name', '').strip()
    raw_code = request.POST.get('code', '').strip()
    address = request.POST.get('address', '').strip()
    phone = request.POST.get('phone', '').strip()
    is_active = request.POST.get('is_active') in ('1', 'on', 'true', True)

    if not name:
        messages.error(request, "Filial nomi bo'sh bo'lishi mumkin emas!")
        return redirect('admin_branches_list')

    br.name = name
    if raw_code:
        br.code = _generate_unique_branch_code(name, raw_code=raw_code, exclude_id=br.id)
    br.address = address
    br.phone = phone
    br.is_active = is_active
    br.save()

    messages.success(request, f"'{br.name}' filiali ma'lumotlari yangilandi.")
    return redirect('admin_branches_list')


@admin_only_required
def admin_branch_toggle_active(request, id):
    """Filialni faol/nofaol holatiga o'tkazish (POST) — Faqat Admin."""
    br = get_object_or_404(Branch, id=id)
    if request.method == 'POST':
        br.is_active = not bool(br.is_active)
        br.save(update_fields=['is_active'])
        if not br.is_active and request.session.get('selected_branch_id') == br.id:
            request.session['selected_branch_id'] = None
        state = "faollashtirildi ✅" if br.is_active else "nofaol qilindi ⏸️"
        messages.success(request, f"'{br.name}' filiali {state}.")
    return redirect('admin_branches_list')


@admin_required
def admin_branch_switch(request):
    """
    Navbar dropdown orqali joriy filialni session da almashtirish.
    - Admin: istalgan filialga yoki 'all' ("Barcha filiallar") rejimiga o'ta oladi.
    - Filialga biriktirilgan Menejer/O'qituvchi boshqa filialga o'tishga urinsa 403 qaytariladi.
    """
    locked = get_user_locked_branch(request)
    branch_param = (request.POST.get('branch') or request.GET.get('branch') or 'all').strip().lower()
    next_url = (request.POST.get('next') or request.GET.get('next') or '').strip()

    if locked is not None:
        if branch_param != str(locked.id):
            return render_403(
                request,
                f"Ruxsat berilmagan! Siz faqat '{locked.name}' filiali ma'lumotlariga kira olasiz.",
            )
        return redirect(next_url or 'admin_dashboard')

    if not is_admin_user(request):
        return render_403(request, "Filialni almashtirish huquqi faqat Markaz Rahbariga (Admin) berilgan.")

    if branch_param in ('all', '0', ''):
        request.session['selected_branch_id'] = None
    elif branch_param.isdigit():
        br = get_object_or_404(Branch, id=int(branch_param))
        request.session['selected_branch_id'] = br.id
    else:
        request.session['selected_branch_id'] = None

    # Agar oldingi URL ichida `?branch=...` yoki `?group_id=...` bo'lsa tozalaymiz,
    # aks holda eski guruh boshqa filialda bo'sh ro'yxat chiqarishi mumkin.
    if next_url and next_url.startswith('/'):
        parsed = urlparse(next_url)
        clean_params = [
            (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if k not in ('branch', 'group_id')
        ]
        # Agar alohida guruh sahifasida bo'lsa, admin_dashboard ga qaytish xavfsizroq
        if '/admin/group/' in parsed.path:
            return redirect('admin_dashboard')
        clean_next = urlunparse((
            '', '', parsed.path, parsed.params, urlencode(clean_params), parsed.fragment
        ))
        return redirect(clean_next or 'admin_dashboard')

    return redirect('admin_dashboard')
