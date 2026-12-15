import os
from pathlib import Path

from django.core.management.utils import get_random_secret_key
from django.utils.translation import gettext_lazy as _

BASE_DIR = Path(__file__).resolve().parent.parent


# ---------- .env ----------
# Settings can be kept in a .env file next to manage.py (KEY=value per line).
# It is read by the website, by scheduled tasks and by manage.py alike, so a
# secret only has to be set in one place. Real environment variables win.
# .env is listed in .gitignore and must never be committed.
def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_env_file(BASE_DIR / ".env")

# ---------- SECURITY ----------
# Secrets and environment-specific values come from environment variables.
#   DJANGO_SECRET_KEY   – required in production (if missing, a key is generated
#                         once and kept in .secret_key, which is not committed)
#   DJANGO_DEBUG        – "1" only on a development machine
def _secret_key():
    key = os.environ.get("DJANGO_SECRET_KEY")
    if key:
        return key
    key_file = BASE_DIR / ".secret_key"
    if not key_file.exists():
        key_file.write_text(get_random_secret_key())
        key_file.chmod(0o600)
    return key_file.read_text().strip()


SECRET_KEY = _secret_key()

DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"

ALLOWED_HOSTS = [
    ".pythonanywhere.com",
    "datanaut.space",
    "www.datanaut.space",
    "portal.datanaut.space",
    ".datanaut.space",  # client portals: axpo.datanaut.space, …
    "127.0.0.1",
    "localhost",
]

# ако по-късно знаем точния адрес в pythonanywhere (примерно yourname.pythonanywhere.com),
# ще го сложим и в CSRF_TRUSTED_ORIGINS
CSRF_TRUSTED_ORIGINS = [
    "https://datanaut.space",
    "https://www.datanaut.space",
    "https://portal.datanaut.space",
    "https://*.datanaut.space",
]
# Extra client domains outside datanaut.space (e.g. portal.client.com), comma-separated in .env
for _h in filter(None, (h.strip().lower() for h in os.environ.get("EXTRA_CLIENT_DOMAINS", "").split(","))):
    ALLOWED_HOSTS.append(_h)
    CSRF_TRUSTED_ORIGINS.append(f"https://{_h}")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.humanize",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",          # нужно за allauth

    "landing",                      # маркетинг сайт
    "portal",                       # клиентски портал

    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "portal.sso_microsoft",         # "Sign in with Microsoft" (Entra ID), tenant-checked
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "portal.security_headers.SecurityHeadersMiddleware",  # CSP, Permissions-Policy, no-store
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",  # важно за allauth
    "django.contrib.messages.middleware.MessageMiddleware",
    "portal.middleware.OrganizationMiddleware",  # client separation + roles
    "portal.idle.IdleTimeoutMiddleware",  # sign out after inactivity
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "datanaut_site.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",  # нужно за allauth
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "portal.context_processors.acting_access_context",
                "portal.context_processors.portal_role_context",
                "portal.context_processors.provisioning_approvals_context",
                "landing.context_processors.site",
            ],
        },
    },
]

WSGI_APPLICATION = "datanaut_site.wsgi.application"

# SQLite by default (local development). In production set DATABASE_URL, e.g.
#   DATABASE_URL=postgres://user:password@host:5432/dbname
def _database_from_url(url: str) -> dict:
    from urllib.parse import unquote, urlparse, parse_qs

    u = urlparse(url)
    if u.scheme in ("postgres", "postgresql", "pgsql"):
        cfg = {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": unquote(u.path.lstrip("/")),
            "USER": unquote(u.username or ""),
            "PASSWORD": unquote(u.password or ""),
            "HOST": u.hostname or "",
            "PORT": str(u.port or ""),
            "CONN_MAX_AGE": 60,
            "CONN_HEALTH_CHECKS": True,
        }
        opts = {k: v[-1] for k, v in parse_qs(u.query).items()}
        if opts:
            cfg["OPTIONS"] = opts  # e.g. ?sslmode=require
        return cfg
    if u.scheme == "sqlite":
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": u.path or str(BASE_DIR / "db.sqlite3")}
    raise ValueError(f"Unsupported DATABASE_URL scheme: {u.scheme}")


DATABASES = {
    "default": (
        _database_from_url(os.environ["DATABASE_URL"])
        if os.environ.get("DATABASE_URL")
        else {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}
    )
}

# While moving to PostgreSQL, the old SQLite file stays readable as a second
# database so that "python manage.py copy_from_sqlite" can copy it across.
if os.environ.get("DATABASE_URL") and (BASE_DIR / "db.sqlite3").exists():
    DATABASES["sqlite_legacy"] = {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# ---------- I18N / ЕЗИЦИ ----------

LANGUAGE_CODE = "en"

LANGUAGES = [
    ("en", _("English")),
    ("bg", _("Bulgarian")),
    ("de", _("German")),
]

LOCALE_PATHS = [
    BASE_DIR / "locale",
]

TIME_ZONE = "UTC"

USE_I18N = True
USE_TZ = True

# ---------- STATIC ----------

STATIC_URL = "/static/"
# тук ще отидат всички събрани статични файлове при collectstatic
STATIC_ROOT = BASE_DIR / "staticfiles"

# --- FILES / MEDIA (за качените договори) ---
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# Uploaded files are encrypted on disk (portal/storage.py, portal/crypto.py).
STORAGES = {
    "default": {"BACKEND": "portal.storage.EncryptedFileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
DATA_ENCRYPTION_KEYS = os.environ.get("DATA_ENCRYPTION_KEYS", "")
BACKUP_ENCRYPTION_KEY = os.environ.get("BACKUP_ENCRYPTION_KEY", "")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------- EMAIL / CONTACT ----------

# SMTP is used when EMAIL_HOST is set (e.g. smtp.office365.com, smtp.gmail.com);
# otherwise emails are printed to the console (development).
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1") == "1"
EMAIL_TIMEOUT = 10
EMAIL_BACKEND = (
    "django.core.mail.backends.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend"
)
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER or "no-reply@datanaut.space")

# Public address of the site, used for links in emails.
SITE_URL = os.environ.get("SITE_URL", "https://datanaut.space")

# Extra recipients for contract renewal reminders (comma-separated).
RENEWAL_REMINDER_CC = [e for e in os.environ.get("RENEWAL_REMINDER_CC", "").split(",") if e.strip()]

# Where backups are written (python manage.py backup_data).
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", BASE_DIR / "backups"))
BACKUP_KEEP = int(os.environ.get("BACKUP_KEEP", "14"))
# Off-site copy of each backup (S3-compatible storage, portal/offsite.py)
BACKUP_S3_ENDPOINT = os.environ.get("BACKUP_S3_ENDPOINT", "")
BACKUP_S3_REGION = os.environ.get("BACKUP_S3_REGION", "")
BACKUP_S3_BUCKET = os.environ.get("BACKUP_S3_BUCKET", "")
BACKUP_S3_ACCESS_KEY = os.environ.get("BACKUP_S3_ACCESS_KEY", "")
BACKUP_S3_SECRET_KEY = os.environ.get("BACKUP_S3_SECRET_KEY", "")

# Where new website leads are sent. Every lead is also stored in the database
# (Django admin → Landing → Contact requests), so nothing is lost if email fails.
CONTACT_NOTIFY_EMAIL = os.environ.get("CONTACT_NOTIFY_EMAIL", "clients.datanaut@outlook.com")

# Public details shown on the website, in the legal pages and in exported reports (.env overrides).
PUBLIC_CONTACT_EMAIL = os.environ.get("PUBLIC_CONTACT_EMAIL", "hello@datanaut.space")
PRIVACY_EMAIL = os.environ.get("PRIVACY_EMAIL", PUBLIC_CONTACT_EMAIL)
COMPANY_LEGAL_NAME = os.environ.get("COMPANY_LEGAL_NAME", "DataNaut")
COMPANY_REG_NUMBER = os.environ.get("COMPANY_REG_NUMBER", "")  # ЕИК
COMPANY_ADDRESS = os.environ.get("COMPANY_ADDRESS", "Sofia, Bulgaria")
HOSTING_PROVIDER = os.environ.get("HOSTING_PROVIDER", "PythonAnywhere")
DATA_REGION = os.environ.get("DATA_REGION", "")          # e.g. "EU – Frankfurt, Germany"
BACKUP_PROVIDER = os.environ.get("BACKUP_PROVIDER", "")  # default: worked out from BACKUP_S3_ENDPOINT
FOUNDER_NAME = os.environ.get("FOUNDER_NAME", "")
FOUNDER_LINKEDIN_URL = os.environ.get("FOUNDER_LINKEDIN_URL", "")

# ---------- STATIC MARKETING SITE (Cloudflare Pages) ----------
# `python manage.py export_static` writes the public website to ./static_site.
# Sign-in links on that site point here, where the portal keeps running.
PORTAL_BASE_URL = os.environ.get("PORTAL_BASE_URL", "https://vulko99.pythonanywhere.com").rstrip("/")
# Public address of the static site (used in /.well-known/security.txt).
STATIC_SITE_URL = os.environ.get("STATIC_SITE_URL", "https://datanaut.space").rstrip("/")
# Set to True only while export_static renders the pages.
STATIC_EXPORT = False

# ---------- REPORTING CURRENCY ----------
# EUR per 1 unit of each currency, used to show totals in EUR on the dashboard.
# Override without a code change: FX_RATES_TO_EUR="USD=0.86,GBP=1.15"
FX_RATES_TO_EUR = {"USD": "0.86", "GBP": "1.15", "CHF": "1.07", "JPY": "0.0057"}
FX_RATES_AS_OF = os.environ.get("FX_RATES_AS_OF", "")
if os.environ.get("FX_RATES_TO_EUR"):
    for _pair in os.environ["FX_RATES_TO_EUR"].split(","):
        if "=" in _pair:
            _code, _rate = _pair.split("=", 1)
            FX_RATES_TO_EUR[_code.strip().upper()] = _rate.strip()

# ---------- SIGN-IN PROTECTION ----------
LOGIN_MAX_FAILURES = 5            # wrong passwords per username …
LOGIN_MAX_FAILURES_PER_IP = 20    # … or per IP address …
LOGIN_LOCKOUT_SECONDS = 15 * 60   # … within this window, then paused for it

# Sessions end after 8 hours, and when the browser is closed.
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_IDLE_TIMEOUT_MINUTES = int(os.environ.get("SESSION_IDLE_TIMEOUT_MINUTES", "30"))
LOGIN_EVENT_RETENTION_DAYS = int(os.environ.get("LOGIN_EVENT_RETENTION_DAYS", "90"))
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

# Failed-login counters must be shared by all web workers, so they live in the
# database (created by: python manage.py createcachetable).
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
    }
}

# ---------- PRODUCTION HARDENING ----------
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"
    # Browsers only use HTTPS for this site for a year once they have seen it.
    SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_SSL_REDIRECT = os.environ.get("SECURE_SSL_REDIRECT", "0") == "1"  # PythonAnywhere: use "Force HTTPS" in the Web tab instead

# Server errors (HTTP 500) and failed backups are e-mailed to ERROR_EMAILS
# (comma-separated; default: CONTACT_NOTIFY_EMAIL). Needs EMAIL_HOST.
ADMINS = [
    ("DataNaut", e.strip())
    for e in os.environ.get("ERROR_EMAILS", CONTACT_NOTIFY_EMAIL).split(",")
    if e.strip()
]
SERVER_EMAIL = os.environ.get("SERVER_EMAIL", DEFAULT_FROM_EMAIL)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"require_debug_false": {"()": "django.utils.log.RequireDebugFalse"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
        "mail_admins": {
            "class": "django.utils.log.AdminEmailHandler",
            "level": "ERROR",
            "filters": ["require_debug_false"],
            "include_html": False,  # never e-mail request data (may contain client data)
        },
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "django.request": {"handlers": ["console", "mail_admins"], "level": "ERROR", "propagate": False},
        "portal": {"handlers": ["console", "mail_admins"], "level": "WARNING", "propagate": False},
    },
}

# ---------- AUTH / PORTАЛ / SSO ----------

# django.contrib.sites
SITE_ID = 1

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

# ВАЖНО: ползваме името "login" (без namespace)
LOGIN_REDIRECT_URL = 'portal:dashboard'
LOGIN_URL = 'portal_login'          # име на view-то, което ползваш за login
LOGOUT_REDIRECT_URL = 'portal_login'

# Настройки на allauth (development-friendly)
ACCOUNT_LOGIN_METHODS = {"email", "username"}

ACCOUNT_SIGNUP_FIELDS = [
    "email*",
    "username*",
    "password1*",
    "password2*",
]

ACCOUNT_EMAIL_VERIFICATION = "none"   # за dev; в production ще го направим "mandatory"
ACCOUNT_LOGOUT_ON_GET = False

# Nobody can create their own account: users are added by their organization's
# Administrator (Users → Add) or by DataNaut in Django admin.
ACCOUNT_ADAPTER = "portal.adapters.ClosedSignupAccountAdapter"

# ----- Sign in with Microsoft (Entra ID) -----
# One multi-tenant app registration owned by DataNaut (see DEPLOY_BG.md, section 11).
# Each client is switched on by entering its tenant ID on the Organization in admin.
MICROSOFT_CLIENT_ID = os.environ.get("MICROSOFT_CLIENT_ID", "").strip()
MICROSOFT_CLIENT_SECRET = os.environ.get("MICROSOFT_CLIENT_SECRET", "").strip()
MICROSOFT_SSO_ENABLED = bool(MICROSOFT_CLIENT_ID and MICROSOFT_CLIENT_SECRET)
SOCIALACCOUNT_PROVIDERS = {}
if MICROSOFT_SSO_ENABLED:
    SOCIALACCOUNT_PROVIDERS["microsoft"] = {
        "APPS": [{
            "client_id": MICROSOFT_CLIENT_ID,
            "secret": MICROSOFT_CLIENT_SECRET,
            "settings": {"tenant": "organizations"},
        }],
    }
SOCIALACCOUNT_ADAPTER = "portal.adapters.PortalSocialAccountAdapter"
SOCIALACCOUNT_AUTO_SIGNUP = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False   # linking is done by portal.adapters, tenant-checked
SOCIALACCOUNT_LOGIN_ON_GET = False

# Superusers see every client: Django admin needs two-factor (or Microsoft sign-in).
ADMIN_REQUIRE_2FA = os.environ.get("ADMIN_REQUIRE_2FA", "1") == "1"

# ----- Licence usage review (portal.usage) -----
USAGE_UNUSED_DAYS = int(os.environ.get("USAGE_UNUSED_DAYS", "90"))
USAGE_LOW_LOGINS = int(os.environ.get("USAGE_LOW_LOGINS", "2"))
USAGE_LOW_MINUTES = int(os.environ.get("USAGE_LOW_MINUTES", "60"))
