"""Public company details for the website templates (see settings: PUBLIC_CONTACT_EMAIL, COMPANY_*, FOUNDER_*)."""
from pathlib import Path

from django.conf import settings

_PHOTO = "landing/founder.jpg"


def site(request):
    photo = Path(settings.BASE_DIR) / "landing" / "static" / _PHOTO
    return {"site": {
        "email": settings.PUBLIC_CONTACT_EMAIL,
        "privacy_email": settings.PRIVACY_EMAIL,
        "company": settings.COMPANY_LEGAL_NAME,
        "reg_number": settings.COMPANY_REG_NUMBER,
        "address": settings.COMPANY_ADDRESS,
        "hosting": settings.HOSTING_PROVIDER,
        "founder_name": settings.FOUNDER_NAME,
        "founder_linkedin": settings.FOUNDER_LINKEDIN_URL,
        "founder_photo": _PHOTO if photo.exists() else "",
    }}
