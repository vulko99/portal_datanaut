"""
Microsoft (Entra ID) sign-in for the portal.

allauth's Microsoft provider only reads the Graph profile, which does not say
which company (tenant) the account belongs to. E-mail addresses in Entra are
not verified, so matching on e-mail alone would let any tenant sign in as
anyone. This provider also asks for an OpenID id_token and records its
tenant ID ("tid"); portal.adapters only accepts a login whose tenant matches
the organization's configured tenant.
"""
