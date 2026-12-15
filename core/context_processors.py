"""
HUMO O'quv markazi — Context Processors
Shablonlarda Global Admin, Filial Direktori (Menejer), O'qituvchi rollari,
filial izolyatsiyasi va SMS sozlamalarini aniqlash uchun global o'zgaruvchilar.
"""
from django.conf import settings
from .auth_views import is_admin_user, is_manager_user, is_teacher_user
from .branch_utils import get_active_branch, get_user_locked_branch, is_global_admin
from .models import Branch


def auth_roles(request):
    """
    Global shablon o'zgaruvchilari:
    - is_global_admin / is_admin: True faqat Bosh Direktor (Global Admin) bo'lsa
    - is_manager: True faqat Filial Direktori / Menejer bo'lsa
    - is_staff_manager_or_admin: True agar foydalanuvchi Admin yoki Menejer bo'lsa
    - active_branch / all_branches / locked_branch / can_switch_branch: Ko'p filiallilik holati
    - sms_include_payment_link: SMS ga to'lov havolasi qo'shilishi holati
    """
    sms_include_link = bool(getattr(settings, 'SMS_INCLUDE_PAYMENT_LINK', False))
    if not request:
        return {
            'is_admin': False,
            'is_global_admin': False,
            'is_manager': False,
            'is_staff_manager_or_admin': False,
            'is_assigned_teacher': False,
            'is_unassigned_staff': False,
            'assigned_group': None,
            'all_branches': [],
            'active_branch': None,
            'locked_branch': None,
            'can_switch_branch': False,
            'is_all_branches_mode': False,
            'test_sms_phone': getattr(settings, 'TEST_SMS_PHONE', '+998901234567'),
            'payment_base_url': getattr(settings, 'PAYMENT_BASE_URL', 'https://hummokids.uz'),
            'sms_include_payment_link': sms_include_link,
        }

    global_admin = is_global_admin(request)
    is_admin = is_admin_user(request)
    is_manager = is_manager_user(request)

    is_assigned_teacher = False
    is_unassigned_staff = False
    assigned_group = None

    if getattr(request, 'user', None) and request.user.is_authenticated:
        if is_teacher_user(request):
            tp = getattr(request.user, 'teacher_profile', None)
            if tp and tp.groups.exists():
                is_assigned_teacher = True
                assigned_group = tp.groups.first()
            else:
                is_unassigned_staff = True
        elif is_manager:
            is_unassigned_staff = False

    try:
        locked_branch = get_user_locked_branch(request)
        active_branch = get_active_branch(request)
        if global_admin:
            all_branches = list(Branch.objects.filter(is_active=True).order_by('id'))
        else:
            # Filial direktori va boshqa xodimlarga boshqa filiallar ro'yxati umuman uzatilmaydi
            all_branches = []
    except Exception:
        locked_branch = None
        active_branch = None
        all_branches = []

    can_switch_branch = bool(global_admin)

    return {
        'is_admin': is_admin,
        'is_global_admin': global_admin,
        'is_manager': is_manager,
        'is_staff_manager_or_admin': is_admin or is_manager,
        'is_assigned_teacher': is_assigned_teacher,
        'is_unassigned_staff': is_unassigned_staff,
        'assigned_group': assigned_group,
        'all_branches': all_branches,
        'active_branch': active_branch,
        'locked_branch': locked_branch,
        'can_switch_branch': can_switch_branch,
        'is_all_branches_mode': bool(global_admin and active_branch is None),
        'test_sms_phone': getattr(settings, 'TEST_SMS_PHONE', '+998901234567'),
        'payment_base_url': getattr(settings, 'PAYMENT_BASE_URL', 'https://hummokids.uz'),
        'sms_include_payment_link': sms_include_link,
    }
