"""Public company details for the website templates (see settings: PUBLIC_CONTACT_EMAIL, COMPANY_*, FOUNDER_*)."""
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings

_PHOTO = "landing/founder.jpg"


def _backup_provider() -> str:
    explicit = getattr(settings, "BACKUP_PROVIDER", "")
    if explicit:
        return explicit
    endpoint = getattr(settings, "BACKUP_S3_ENDPOINT", "")
    if not endpoint:
        return ""
    if "backblaze" in endpoint:
        return "Backblaze (EU Central, Amsterdam)" if "eu-central" in endpoint else "Backblaze"
    return urlparse(endpoint).netloc


def site(request):
    photo = Path(settings.BASE_DIR) / "landing" / "static" / _PHOTO
    return {"site": {
        "email": settings.PUBLIC_CONTACT_EMAIL,
        "privacy_email": settings.PRIVACY_EMAIL,
        "company": settings.COMPANY_LEGAL_NAME,
        "reg_number": settings.COMPANY_REG_NUMBER,
        "address": settings.COMPANY_ADDRESS,
        "hosting": settings.HOSTING_PROVIDER,
        "data_region": getattr(settings, "DATA_REGION", ""),
        "backup_provider": _backup_provider(),
        "founder_name": settings.FOUNDER_NAME,
        "founder_linkedin": settings.FOUNDER_LINKEDIN_URL,
        "founder_photo": _PHOTO if photo.exists() else "",
    }}
