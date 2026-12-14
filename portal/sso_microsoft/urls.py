from allauth.socialaccount.providers.oauth2.urls import default_urlpatterns

from .provider import DataNautMicrosoftProvider

urlpatterns = default_urlpatterns(DataNautMicrosoftProvider)
