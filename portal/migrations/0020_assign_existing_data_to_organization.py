"""
Put all existing data into one organization, so nothing is lost or hidden
after organizations are introduced:

  * organization "DataNaut Demo" (slug "demo") is created if there is data;
  * every portal record without an organization is assigned to it;
  * every user gets a profile in it. Superusers and staff become
    Administrators, everyone else Editor (they keep what they could do).

More clients are added later in Django admin → Organizations.
"""
from django.db import migrations

TENANT_MODELS = [
    "Vendor", "CostCenter", "Service", "ServiceAssignment", "ProvisioningRequest",
    "Contract", "Invoice", "InvoiceLine", "AuditEvent", "InvoiceCheckDismissal",
    "RenewalReminder", "UserProfile",
]


def forwards(apps, schema_editor):
    Organization = apps.get_model("portal", "Organization")
    UserProfile = apps.get_model("portal", "UserProfile")
    User = apps.get_model("auth", "User")

    has_data = User.objects.exists() or any(
        apps.get_model("portal", m).objects.exists() for m in TENANT_MODELS
    )
    if not has_data:
        return

    org, _ = Organization.objects.get_or_create(slug="demo", defaults={"name": "DataNaut Demo"})

    for name in TENANT_MODELS:
        apps.get_model("portal", name).objects.filter(organization__isnull=True).update(organization=org)

    for user in User.objects.all():
        role = "admin" if (user.is_superuser or user.is_staff) else "editor"
        profile = UserProfile.objects.filter(user=user).first()
        if profile is None:
            UserProfile.objects.create(user=user, organization=org, role=role)
        else:
            profile.role = role
            if profile.organization_id is None:
                profile.organization = org
            profile.save(update_fields=["role", "organization"])


class Migration(migrations.Migration):
    dependencies = [
        ("portal", "0019_organizations_and_roles"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
