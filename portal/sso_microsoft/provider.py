from allauth.socialaccount.providers.microsoft.provider import MicrosoftGraphProvider

from .views import DataNautMicrosoftAdapter


class DataNautMicrosoftProvider(MicrosoftGraphProvider):
    oauth2_adapter_class = DataNautMicrosoftAdapter

    def get_default_scope(self):
        return ["openid", "profile", "email", "User.Read"]


provider_classes = [DataNautMicrosoftProvider]
