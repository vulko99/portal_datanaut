from allauth.account.adapter import DefaultAccountAdapter


class ClosedSignupAccountAdapter(DefaultAccountAdapter):
    """Public sign-up is closed; password reset and sign-in still work."""

    def is_open_for_signup(self, request):
        return False
