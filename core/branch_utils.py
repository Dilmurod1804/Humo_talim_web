"""
HUMO O'quv markazi — Multi-Branch (Ko'p filiallilik) yordamchi funksiyalari va izolatsiya middleware.

Qat'iy izolatsiya qoidalari:
1. Superadmin / Markaz Rahbari (`is_admin_user`) barcha filiallarni ko'rishi (`active_branch=None`)
   yoki istalgan filialga o'tishi (`?branch=<id>` yoki session `selected_branch_id`) mumkin.
2. Agar Menejer yoki O'qituvchi aniq bir filialga biriktirilgan bo'lsa (`user.branch` yoki `staff_profile.branch`),
   u FAQAT o'z filialini ko'ra oladi. URL orqali `?branch=<boshqa_id>` yoki `?branch=all` o'zgartirishga
   uringanda qat'iy 403 Forbidden qaytariladi.
3. Har qanday detal/tahrirlash/eksport view'ida `enforce_branch_access()` orqali ob'yekt filiali tekshiriladi.
"""
from django.db.models import Q

from .auth_views import is_admin_or_manager, is_admin_user, render_403
from .models import Branch


def get_user_locked_branch(request):
    """
    Agar joriy foydalanuvchi aniq bir filialga qat'iy biriktirilgan bo'lsa (Menejer yoki O'qituvchi),
    o'sha Branch ob'yektini qaytaradi.
    Superadmin / Markaz Rahbari uchun None qaytaradi (barcha filiallarga kirish huquqi).
    """
    if not request:
        return None
    if is_admin_user(request):
        return None
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return None

    if getattr(user, 'branch_id', None):
        return user.branch

    try:
        prof = user.staff_profile
        if prof and getattr(prof, 'branch_id', None):
            return prof.branch
    except Exception:
        pass

    return None


def get_default_branch():
    """Asosiy filial ('main') yoki birinchi faol filialni qaytaradi."""
    return (
        Branch.objects.filter(code='main').first()
        or Branch.objects.filter(is_active=True).order_by('id').first()
        or Branch.objects.order_by('id').first()
    )


def get_active_branch(request):
    """
    Joriy so'rov uchun faol filialni (Branch ob'yekti) yoki None ("Barcha filiallar") qaytaradi.
    - Filialga biriktirilgan Menejer/O'qituvchi uchun HAR DOIM o'z filialini qaytaradi.
    - Admin uchun `?branch=<id>` (yoki `?branch=all`) parametrini session ga saqlaydi va qaytaradi.
    """
    if not request:
        return None

    locked = get_user_locked_branch(request)
    if locked is not None:
        return locked

    if getattr(request, '_active_branch_resolved', False):
        return getattr(request, '_active_branch_cache', None)

    session = getattr(request, 'session', None)
    active = None

    if 'branch' in request.GET and is_admin_or_manager(request):
        raw = str(request.GET.get('branch', '')).strip().lower()
        if raw in ('', 'all', '0'):
            if session is not None:
                session['selected_branch_id'] = None
            active = None
        elif raw.isdigit():
            branch_obj = Branch.objects.filter(id=int(raw)).first()
            if branch_obj:
                if session is not None:
                    session['selected_branch_id'] = branch_obj.id
                active = branch_obj
            else:
                if session is not None:
                    session['selected_branch_id'] = None
                active = None
    elif session is not None:
        sid = session.get('selected_branch_id')
        if sid:
            branch_obj = Branch.objects.filter(id=sid).first()
            if branch_obj:
                active = branch_obj
            else:
                session['selected_branch_id'] = None
                active = None

    request._active_branch_resolved = True
    request._active_branch_cache = active
    return active


def resolve_branch_id(branch=None, branch_id=None) -> int | None:
    """Branch ob'yekti yoki ID dan toza int branch_id ajratib beradi."""
    if branch is not None:
        if hasattr(branch, 'id'):
            return branch.id
        if str(branch).isdigit():
            return int(branch)
    if branch_id is not None and str(branch_id).isdigit():
        return int(branch_id)
    return None


def apply_branch_filter(qs, branch=None, branch_id=None, field_name: str = 'branch_id', fallback_field: str | None = None):
    """
    Har qanday QuerySet ni filial bo'yicha qat'iy filtrlaydi.
    Agar branch/branch_id None bo'lsa, QuerySet o'zgarishsiz qaytariladi ("Barcha filiallar" rejimi).
    """
    b_id = resolve_branch_id(branch=branch, branch_id=branch_id)
    if b_id is None:
        return qs
    if fallback_field:
        base_field = field_name[:-3] if field_name.endswith('_id') else field_name
        return qs.filter(
            Q(**{field_name: b_id})
            | Q(**{f"{base_field}__isnull": True, fallback_field: b_id})
        )
    return qs.filter(**{field_name: b_id})


def enforce_branch_access(request, obj_branch_id) -> bool:
    """
    Filialga biriktirilgan foydalanuvchi boshqa filial ob'yektiga kirishga uringanda False qaytaradi.
    Admin (locked_branch=None) uchun har doim True qaytaradi.
    """
    locked = get_user_locked_branch(request)
    if locked is None:
        return True
    return obj_branch_id == locked.id


def resolve_target_branch_for_create(request, post_branch_id=None):
    """
    Yangi guruh, o'qituvchi, menejer yoki o'quvchi yaratishda filialni xavfsiz aniqlash:
    - Filialga biriktirilgan xodim bo'lsa: faqat uning o'z filiali.
    - Aks holda: POST dan tanlangan filial -> joriy faol filial -> asosiy filial.
    """
    locked = get_user_locked_branch(request)
    if locked is not None:
        return locked
    if post_branch_id and str(post_branch_id).isdigit():
        b_obj = Branch.objects.filter(id=int(post_branch_id)).first()
        if b_obj:
            return b_obj
    return get_active_branch(request) or get_default_branch()


class BranchContextMiddleware:
    """
    Har bir so'rovda:
    1. Filialga qat'iy biriktirilgan menejer/o'qituvchi URL orqali `?branch=<boshqa_id>` yoki `?branch=all`
       berishga urinsa, qat'iy 403 Forbidden qaytaradi.
    2. Admin uchun `?branch=` parametrini session ga saqlaydi.
    3. `request.locked_branch` va `request.active_branch` atributlarini o'rnatadi.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        locked = get_user_locked_branch(request)
        if locked is not None:
            if 'branch' in request.GET:
                raw = str(request.GET.get('branch', '')).strip().lower()
                if raw and raw != str(locked.id):
                    return render_403(
                        request,
                        f"Ruxsat berilmagan! Siz faqat '{locked.name}' filiali ma'lumotlariga kira olasiz."
                    )
            request.locked_branch = locked
            request.active_branch = locked
            request._active_branch_resolved = True
            request._active_branch_cache = locked
        else:
            request.locked_branch = None
            request.active_branch = get_active_branch(request)

        return self.get_response(request)
