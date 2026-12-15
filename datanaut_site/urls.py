from django.conf import settings
from django.conf.urls.i18n import i18n_patterns
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from landing import views as landing_views
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import urlencode
from django.views.generic import RedirectView

from portal.auth_forms import AdminLoginForm
from portal.auth_views import PortalLoginView, two_factor_verify

admin.site.login_form = AdminLoginForm


def _admin_login(request, extra_context=None):
    """Admin sign-in goes through the portal sign-in, so two-factor applies there too."""
    next_url = request.GET.get("next") or reverse("admin:index")
    return redirect(f"{reverse('portal_login')}?{urlencode({'next': next_url})}")


admin.site.login = _admin_login

urlpatterns = [
    path("i18n/", include("django.conf.urls.i18n")),
    path(".well-known/security.txt", landing_views.security_txt, name="security_txt"),
    # Outside i18n_patterns: the Microsoft redirect URI must never change with the language.
    # allauth's own sign-in/sign-up pages are not used: everyone signs in on the portal page.
    path("accounts/login/", RedirectView.as_view(pattern_name="portal_login", query_string=True)),
    path("accounts/signup/", RedirectView.as_view(pattern_name="portal_login")),
    path("accounts/", include("allauth.urls")),
]

urlpatterns += i18n_patterns(
    path("admin/", admin.site.urls),

    # ----- PORTAL LOGIN / LOGOUT -----
    path(
        "portal/login/",
        PortalLoginView.as_view(),
        name="portal_login",
    ),
    path("portal/login/verify/", two_factor_verify, name="portal_login_2fa"),
    path(
        "portal/logout/",
        auth_views.LogoutView.as_view(),
        name="portal_logout",
    ),

    # ----- Portal app -----
    path("portal/", include(("portal.urls", "portal"), namespace="portal")),


    # ----- Marketing site -----
    path("", landing_views.home, name="home"),
    path("demo/", landing_views.demo, name="demo"),
    path("pricing/", landing_views.pricing, name="pricing"),
    path("contact/", landing_views.contact, name="contact"),
    path("about/", landing_views.about, name="about"),
    path("how-it-works/", landing_views.how_it_works, name="how_it_works"),
    path("who/industries/", landing_views.industries, name="industries"),
    path("privacy/", landing_views.privacy, name="privacy"),
    path("terms/", landing_views.terms, name="terms"),
    path("data-processing/", landing_views.dpa, name="dpa"),
    path("security/", landing_views.security_overview, name="security_overview"),
    path("who/trading-desks/", landing_views.for_trading_desks, name="for_trading_desks"),
    path("who/cfo-finance/", landing_views.for_cfo, name="for_cfo"),
    path("who/investors-board/", landing_views.for_investors, name="for_investors"),
    path("roi-calculator/", landing_views.roi_calculator, name="roi_calculator"),
    path("roi-calculator/export-pdf/", landing_views.export_report_pdf, name="export_report_pdf"),
    path("roi-calculator/export-xlsx/", landing_views.export_report_xlsx, name="export_report_xlsx"),
)

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)