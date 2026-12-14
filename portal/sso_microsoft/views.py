import jwt
from allauth.socialaccount.providers.microsoft.views import MicrosoftGraphOAuth2Adapter
from allauth.socialaccount.providers.oauth2.views import OAuth2CallbackView, OAuth2LoginView

ISSUER_PREFIX = "https://login.microsoftonline.com/"


def tenant_from_id_token(id_token, client_id):
    """
    Tenant ID from the id_token returned by Microsoft's token endpoint.

    The token comes straight from Microsoft over TLS in exchange for our
    client secret, so (as OpenID Connect Core 3.1.3.7 allows) its signature
    is not re-checked; audience and issuer are.
    """
    if not id_token:
        return None
    try:
        claims = jwt.decode(id_token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return None
    tid = str(claims.get("tid") or "").lower()
    if not tid or claims.get("aud") != client_id:
        return None
    if not str(claims.get("iss") or "").lower().startswith(f"{ISSUER_PREFIX}{tid}/"):
        return None
    return tid


class DataNautMicrosoftAdapter(MicrosoftGraphOAuth2Adapter):
    def complete_login(self, request, app, token, response=None, **kwargs):
        login = super().complete_login(request, app, token, **kwargs)
        id_token = (response or {}).get("id_token") if isinstance(response, dict) else None
        login.account.extra_data["tid"] = tenant_from_id_token(id_token, app.client_id)
        return login


oauth2_login = OAuth2LoginView.adapter_view(DataNautMicrosoftAdapter)
oauth2_callback = OAuth2CallbackView.adapter_view(DataNautMicrosoftAdapter)
