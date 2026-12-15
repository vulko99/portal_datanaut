"""
Browser security headers for every page.

All scripts, styles and fonts are served from our own domain (portal/static/
vendor), so the Content-Security-Policy allows no third-party sources. The
only outside address is Microsoft's sign-in page, which the Microsoft
sign-in form redirects to.

'unsafe-inline' is still needed for the inline <script>/<style> blocks in the
templates; the policy still blocks scripts from other sites, plugins, framing
by other sites and form posts to other sites.
"""
from __future__ import annotations

from django.conf import settings

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self'",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "frame-ancestors 'none'",
    "form-action 'self' https://login.microsoftonline.com",
])

PERMISSIONS = ", ".join(
    f"{feature}=()" for feature in (
        "camera", "microphone", "geolocation", "payment", "usb", "serial", "bluetooth",
        "magnetometer", "gyroscope", "accelerometer", "interest-cohort",
    )
)


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.csp = getattr(settings, "CONTENT_SECURITY_POLICY", CSP)

    def __call__(self, request):
        response = self.get_response(request)
        # File downloads set their own, stricter policy (sandbox).
        if self.csp and "Content-Security-Policy" not in response:
            response["Content-Security-Policy"] = self.csp
        response.setdefault("Permissions-Policy", PERMISSIONS)
        response.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.setdefault("X-Content-Type-Options", "nosniff")
        response.setdefault("Referrer-Policy", "same-origin")
        if getattr(request, "user", None) is not None and request.user.is_authenticated:
            # Pages with client data are never stored by the browser or a proxy.
            response.setdefault("Cache-Control", "private, no-store")
        return response
