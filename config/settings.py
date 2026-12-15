"""
Django settings for HUMO O'quv markazi.
"""
from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')


def env_bool(name: str, default: bool = False) -> bool:
    """Muhit o'zgaruvchisini xavfsiz boolean qiymatga o'giradi."""
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == '':
        return default
    return str(raw).strip().lower() in ('true', '1', 't', 'yes', 'on')

SECRET_KEY = os.getenv('SECRET_KEY', 'django-insecure-humo-change-in-prod')
DEBUG = os.getenv('DEBUG', 'True') == 'True'
ALLOWED_HOSTS = ['*']

# ── SSL & HTTPS Proxy Sozlamalari ─────────────────────────────────────────────
# Nginx / Cloudflare / Caddy yoki tunnel orqali HTTPS kelganda Django request.is_secure() ni to'g'ri bilishi uchun:
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = True
USE_X_FORWARDED_PORT = True

# ── CSRF Sozlamalari ───────────────────────────────────────────────────────────
CSRF_TRUSTED_ORIGINS = [
    'https://humotalim.uz',
    'https://www.humotalim.uz',
    'http://humotalim.uz',
    'http://localhost:8000',
    'http://127.0.0.1:8000',
    'http://0.0.0.0:8000',
    'https://localhost:8000',
    'https://127.0.0.1:8000',
    'http://192.168.1.65:8000',
    'https://192.168.1.65:8000',
    'http://192.168.56.1:8000',
    'https://192.168.56.1:8000',
    'http://192.168.1.1:8000',
    'https://192.168.1.1:8000',
    'http://10.0.0.1:8000',
    'https://10.0.0.1:8000',
]

# Agar muhitda domen berilgan bo'lsa (masalan https://humo.uz)
_env_origins = os.getenv('CSRF_TRUSTED_ORIGINS', '')
if _env_origins:
    CSRF_TRUSTED_ORIGINS.extend([x.strip() for x in _env_origins.split(',') if x.strip()])

# CSRF cookie - barcha so'rovlarda uzatiladigan qiling
CSRF_COOKIE_HTTPONLY = False   # JS dan o'qish uchun False bo'lishi shart
CSRF_COOKIE_SAMESITE = 'Lax'  # Cross-site POST uchun Lax eng muvozanatli
CSRF_USE_SESSIONS = False      # Cookie asosida ishlash (standart)
CSRF_COOKIE_AGE = 31449600     # 1 yil (sekund)

# Session cookie sozlamalari
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_AGE = 86400 * 30  # 30 kun (sekund)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'core.branch_utils.BranchIsolationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.template.context_processors.media',
                'django.template.context_processors.static',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.auth_roles',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# ── Database ──────────────────────────────────────────────────────────────────
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

if os.getenv('DB_NAME'):
    DATABASES['default'] = {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DB_NAME'),
        'USER': os.getenv('DB_USER'),
        'PASSWORD': os.getenv('DB_PASSWORD', ''),
        'HOST': os.getenv('DB_HOST', 'localhost'),
        'PORT': os.getenv('DB_PORT', '5432'),
    }

# ── Auth ──────────────────────────────────────────────────────────────────────
AUTH_USER_MODEL = 'core.CustomUser'
AUTHENTICATION_BACKENDS = ['django.contrib.auth.backends.ModelBackend']

LOGIN_URL = '/admin-login/'
LOGIN_REDIRECT_URL = '/admin/dashboard/'
LOGOUT_REDIRECT_URL = '/'

# ── Password validation ───────────────────────────────────────────────────────
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# ── Internationalisation ──────────────────────────────────────────────────────
LANGUAGE_CODE = 'uz'
TIME_ZONE = 'Asia/Tashkent'
USE_I18N = True
USE_TZ = True

# ── Static ────────────────────────────────────────────────────────────────────
STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

# ── Media (foydalanuvchi yuklagan fayllar) ────────────────────────────────────
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Mobil qurilmalardan yuqori sifatli fotosuratlar yuklash uchun limitlar (25MB)
DATA_UPLOAD_MAX_MEMORY_SIZE = 25 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 25 * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 2000

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ── Email ─────────────────────────────────────────────────────────────────────
if os.getenv('EMAIL_HOST_USER') and os.getenv('EMAIL_HOST_USER') != 'your_gmail@gmail.com':
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = 'smtp.gmail.com'
    EMAIL_PORT = 587
    EMAIL_USE_TLS = True
    EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER')
    EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD')
else:
    # Dev mode: OTP codes are printed in the terminal (not sent via email)
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
    EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', 'noreply@humo.uz')

# ── Custom Google OAuth2 (no social-auth-app-django needed) ──────────────────
# Get these from https://console.cloud.google.com/apis/credentials
# Redirect URI to register: http://127.0.0.1:8000/admin-login/callback/
GOOGLE_OAUTH_CLIENT_ID = os.getenv('GOOGLE_OAUTH_CLIENT_ID', '')
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv('GOOGLE_OAUTH_CLIENT_SECRET', '')

# ── SMS Gateway Sozlamalari (Eskiz.uz / Generic) ──────────────────────────────
SMS_ENABLED = env_bool('SMS_ENABLED', False)
SMS_INCLUDE_PAYMENT_LINK = env_bool('SMS_INCLUDE_PAYMENT_LINK', False)
SMS_PROVIDER = os.getenv('SMS_PROVIDER', 'eskiz')  # 'eskiz', 'generic', yoki 'console'
# Tayyor Bearer token (.env faylida saqlanadi, kodga yozilmaydi!).
# Agar token muddati tugasa va ESKIZ_EMAIL/ESKIZ_PASSWORD berilgan bo'lsa — avtomatik yangilanadi.
ESKIZ_API_TOKEN = os.getenv('ESKIZ_API_TOKEN', '').strip()
ESKIZ_EMAIL = os.getenv('ESKIZ_EMAIL', '')
ESKIZ_PASSWORD = os.getenv('ESKIZ_PASSWORD', '')
ESKIZ_FROM = os.getenv('ESKIZ_FROM', '4546')  # Eskiz tasdiqlangan sender nomi
CENTER_NAME = os.getenv('CENTER_NAME', "Humo Ta'lim o'quv markazi")
CENTER_PHONE = os.getenv('CENTER_PHONE', '+998901234567')
TEST_SMS_PHONE = os.getenv('TEST_SMS_PHONE', '+998901234567').strip()
PAYMENT_BASE_URL = os.getenv('PAYMENT_BASE_URL', 'https://hummokids.uz').rstrip('/')
TELEGRAM_RECEIPT_URL = os.getenv('TELEGRAM_RECEIPT_URL', 'https://t.me/humo_admin').strip()

