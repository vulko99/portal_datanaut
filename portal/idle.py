"""
Sign out after inactivity.

Each organization sets its own limit (Organization.idle_timeout_minutes,
default 30; 0 switches it off). Users without an organization (DataNaut
staff) use SESSION_IDLE_TIMEOUT_MINUTES. The absolute 8-hour session limit
(SESSION_COOKIE_AGE) still applies on top.

The portal pages also reload themselves when the limit has passed without
mouse or keyboard activity, so data does not stay on an unattended screen.
"""
from __future__ import annotations

import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

LAST_SEEN_KEY = "dn_last_seen"
WRITE_EVERY = 60  # seconds; avoid a session write on every request


def idle_limit_seconds(request) -> int:
    org = getattr(request, "organization", None)
    minutes = getattr(org, "idle_timeout_minutes", None) if org is not None else None
    if minutes is None:
        minutes = int(getattr(settings, "SESSION_IDLE_TIMEOUT_MINUTES", 30))
    return max(0, int(minutes)) * 60


class IdleTimeoutMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not request.path.startswith(settings.STATIC_URL):
            limit = idle_limit_seconds(request)
            request.idle_timeout_seconds = limit
            now = int(time.time())
            last = request.session.get(LAST_SEEN_KEY)
            if limit and last and now - int(last) > limit:
                from . import security_log
                from .models import LoginEvent
                security_log.record(request, LoginEvent.TIMEOUT, user=user,
                                    reason=f"No activity for {limit // 60} minutes")
                request._dn_idle_logout = True
                logout(request)
                messages.info(request, "You were signed out after a period of inactivity. Please sign in again.")
                login_url = settings.LOGIN_URL
                if "/admin" in request.path:
                    return redirect(f"/admin/login/?next={request.path}")
                resp = redirect(login_url)
                if request.method == "GET":
                    resp["Location"] += f"?next={request.get_full_path()}"
                return resp
            if not last or now - int(last) >= WRITE_EVERY:
                request.session[LAST_SEEN_KEY] = now
        return self.get_response(request)
