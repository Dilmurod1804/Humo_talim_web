"""
HUMO O'quv markazi — Multi-Branch (Ko'p filiallilik) yordamchi funksiyalari va qat'iy izolyatsiya middleware.

Qat'iy izolyatsiya qoidalari:
1. Global Admin / Bosh Direktor (`is_global_admin`: `is_superuser=True` yoki `role=='admin'` va `branch=None`)
   barcha filiallarni ko'rishi (`active_branch=None`) yoki istalgan filialga o'tishi (`?branch=<id>` / `switch_branch`) mumkin.
2. Filial Direktori / Menejer (`role == 'manager'` yoki `branch` biriktirilgan foydalanuvchi) va O'qituvchi:
   - `request.session['active_branch_id']` va `request.session['selected_branch_id']` majburiy ravishda
     `user.branch_id` (yoki profil `branch_id`) ga qulflanadi.
   - URL parametrida (`?branch=...` yoki `?branch_id=...`), POST ma'lumotida boshqa filial ID si yuborsa
     yoki global admin sahifalariga (`/admin/branches/...`) kirishga urinsa — qat'iy 403 Forbidden qaytariladi.
3. Har qanday detal/tahrirlash/o'chirish/eksport view'ida `enforce_branch_access()` va
   `get_object_or_404_in_branch()` orqali IDOR himoyasi qo'llanadi.
"""
from django.db.models import Q
from django.shortcuts import get_object_or_404

from .auth_views import is_admin_or_manager, is_admin_user, render_403
from .models import Branch


def is_global_admin(request) -> bool:
    """
    Foydalanuvchi Global Admin / Bosh Direktor ekanligini aniqlaydi:
    - `is_superuser=True`
    - yoki `role == 'admin'` va aniq bir filialga bog'lanmagan (`branch_id is None`)
    - yoki legacy session `admin_authenticated` (boshqa rol bilan kirilmagan bo'lsa).
    """
    if not request:
        return False
    user = getattr(request, 'user', None)
    if user and user.is_authenticated:
        if user.is_superuser:
            return True
        if getattr(user, 'role', '') == 'admin':
            return not bool(getattr(user, 'branch_id', None))
        if getattr(user, 'role', '') in ('manager', 'teacher'):
            return False
    session = getattr(request, 'session', None)
    return bool(session and session.get('admin_authenticated'))


def get_user_locked_branch(request):
    """
    Agar joriy foydalanuvchi aniq bir filialga qat'iy biriktirilgan bo'lsa
    (Filial Direktori / Menejer, O'qituvchi yoki filialga bog'langan admin),
    o'sha Branch ob'yektini qaytaradi.
    Global Admin uchun None qaytaradi (barcha filiallarga kirish huquqi).
    """
    if not request:
        return None
    if is_global_admin(request):
        return None

    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return None

    if getattr(user, 'branch_id', None):
        return user.branch

    # Manager yoki Teacher profilidagi branch ni tekshirish
    for attr in ('manager_profile', 'teacher_profile', 'staff_profile'):
        try:
            prof = getattr(user, attr, None)
            if prof and getattr(prof, 'branch_id', None):
                return prof.branch
        except Exception:
            continue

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
    - Filialga biriktirilgan Direktor/Menejer/O'qituvchi uchun HAR DOIM o'z filialini qaytaradi.
    - Global Admin uchun `?branch=<id>` / `?branch_id=<id>` (yoki `?branch=all`) parametrini session ga saqlaydi.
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

    raw_param = None
    if is_global_admin(request):
        if 'branch' in request.GET:
            raw_param = str(request.GET.get('branch', '')).strip().lower()
        elif 'branch_id' in request.GET:
            raw_param = str(request.GET.get('branch_id', '')).strip().lower()

    if raw_param is not None:
        if raw_param in ('', 'all', '0'):
            if session is not None:
                session['selected_branch_id'] = None
                session['active_branch_id'] = None
            active = None
        elif raw_param.isdigit():
            branch_obj = Branch.objects.filter(id=int(raw_param)).first()
            if branch_obj:
                if session is not None:
                    session['selected_branch_id'] = branch_obj.id
                    session['active_branch_id'] = branch_obj.id
                active = branch_obj
            else:
                if session is not None:
                    session['selected_branch_id'] = None
                    session['active_branch_id'] = None
                active = None
    elif session is not None:
        sid = session.get('active_branch_id')
        if sid is None:
            sid = session.get('selected_branch_id')
        if sid:
            branch_obj = Branch.objects.filter(id=sid).first()
            if branch_obj:
                active = branch_obj
                if session.get('active_branch_id') != branch_obj.id:
                    session['active_branch_id'] = branch_obj.id
                if session.get('selected_branch_id') != branch_obj.id:
                    session['selected_branch_id'] = branch_obj.id
            else:
                session['selected_branch_id'] = None
                session['active_branch_id'] = None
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


def get_user_branch_id(user_obj) -> int | None:
    """CustomUser ob'yektidan uning biriktirilgan branch_id sini xavfsiz oladi."""
    if not user_obj:
        return None
    if getattr(user_obj, 'branch_id', None):
        return user_obj.branch_id
    for attr in ('manager_profile', 'teacher_profile'):
        try:
            prof = getattr(user_obj, attr, None)
            if prof and getattr(prof, 'branch_id', None):
                return prof.branch_id
        except Exception:
            continue
    return None


def enforce_branch_access(request, obj_branch_id) -> bool:
    """
    Filialga biriktirilgan foydalanuvchi boshqa filial ob'yektiga kirishga uringanda False qaytaradi.
    Global Admin (locked_branch=None) uchun har doim True qaytaradi.
    """
    locked = get_user_locked_branch(request)
    if locked is None:
        return True
    return obj_branch_id == locked.id


def get_object_or_404_in_branch(request, klass, branch_field: str = 'branch_id', **kwargs):
    """
    IDOR himoyasi bilan get_object_or_404:
    Agar foydalanuvchi filialga qulflangan bo'lsa, faqat o'z filialidagi ob'yektni qaytaradi.
    """
    locked = get_user_locked_branch(request)
    if locked is not None:
        qs = klass._default_manager.all() if hasattr(klass, '_default_manager') else klass
        qs = qs.filter(**{branch_field: locked.id})
        return get_object_or_404(qs, **kwargs)
    return get_object_or_404(klass, **kwargs)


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


class BranchIsolationMiddleware:
    """
    QAT'IY FILIALLAR IZOLYATSIYASI MIDDLEWARE:
    1. Filial Direktori / Menejer / O'qituvchi (`locked_branch != None`) uchun:
       - `request.session['active_branch_id']` va `request.session['selected_branch_id']`
         majburiy ravishda `locked.id` ga qulflanadi.
       - URL parametrida (`?branch=...` yoki `?branch_id=...`) boshqa filial ID yoki `all`
         yuborilsa -> qat'iy **403 Forbidden** qaytariladi.
       - Global Admin sahifalariga (`/admin/branches/...`) kirishga urinsa -> **403 Forbidden**.
    2. Global Admin (`is_global_admin == True`) uchun:
       - Filiallar orasida erkin almashish (`?branch=`, `?branch_id=`, `switch_branch`) qo'llab-quvvatlanadi.
    3. Har bir so'rovga `request.is_global_admin`, `request.locked_branch`, `request.active_branch` biriktiriladi.
    """

    GLOBAL_ONLY_PATH_PREFIXES = (
        '/admin/branches/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        global_admin = is_global_admin(request)
        locked = get_user_locked_branch(request)
        request.is_global_admin = global_admin

        if locked is not None:
            # 1. Global Admin ga xos filial boshqaruv/almashtirish URL larini qat'iy bloklash
            path = request.path or ''
            for prefix in self.GLOBAL_ONLY_PATH_PREFIXES:
                if path.startswith(prefix):
                    return render_403(
                        request,
                        f"Ruxsat berilmagan! Filiallar boshqaruvi faqat Bosh Direktor (Global Admin) uchun ochiq. "
                        f"Siz faqat '{locked.name}' filiali doirasida ishlay olasiz."
                    )

            # 2. URL query va POST parametrlari (?branch=... yoki ?branch_id=...) orqali boshqa filialga o'tishni bloklash
            for param_key in ('branch', 'branch_id'):
                if param_key in request.GET:
                    raw = str(request.GET.get(param_key, '')).strip().lower()
                    if raw and raw != str(locked.id):
                        return render_403(
                            request,
                            f"Ruxsat berilmagan! Siz faqat '{locked.name}' filiali ma'lumotlariga kira olasiz."
                        )
                if request.method == 'POST' and param_key in request.POST:
                    raw_post = str(request.POST.get(param_key, '')).strip().lower()
                    if raw_post and raw_post != str(locked.id):
                        return render_403(
                            request,
                            f"Ruxsat berilmagan! Siz faqat '{locked.name}' filiali ma'lumotlarini o'zgartira olasiz."
                        )

            # 3. Session ni majburiy ravishda foydalanuvchi filialiga qulflash
            session = getattr(request, 'session', None)
            if session is not None:
                if session.get('active_branch_id') != locked.id:
                    session['active_branch_id'] = locked.id
                if session.get('selected_branch_id') != locked.id:
                    session['selected_branch_id'] = locked.id

            request.locked_branch = locked
            request.active_branch = locked
            request._active_branch_resolved = True
            request._active_branch_cache = locked
        else:
            request.locked_branch = None
            request.active_branch = get_active_branch(request)

        return self.get_response(request)


# Backward compatibility alias
BranchContextMiddleware = BranchIsolationMiddleware
