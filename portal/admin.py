# portal/admin.py
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import (
    LoginEvent,
    Organization,
    RecoveryCode,
    TwoFactorDevice,
    UserProfile,
    Vendor,
    Service,
    CostCenter,
    Contract,
    Invoice,
    InvoiceLine,
    InvoiceCheckDismissal,
    RenewalReminder,
)


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ("organization", "name", "vendor_type", "primary_contact_name", "primary_contact_email")
    search_fields = ("name", "vendor_type", "primary_contact_name", "primary_contact_email")
    list_filter = ("organization", "vendor_type",)


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ("organization", "name", "vendor", "category", "service_code", "default_currency", "default_billing_frequency")
    list_filter = ("organization", "vendor", "category", "default_billing_frequency")
    search_fields = ("name", "service_code", "vendor__name")


@admin.register(CostCenter)
class CostCenterAdmin(admin.ModelAdmin):
    list_display = ("organization", "code", "name", "business_unit", "region", "default_approver")
    search_fields = ("code", "name", "business_unit", "region")
    list_filter = ("organization", "business_unit", "region")


@admin.register(Contract)
class ContractAdmin(admin.ModelAdmin):
    # ВАЖНО: няма 'title' – вече е 'contract_name'
    list_display = (
        "organization",
        "contract_name",
        "vendor",
        "contract_id",
        "contract_type",
        "status",
        "annual_value",
        "currency",
        "start_date",
        "end_date",
        "renewal_date",
        "owning_cost_center",
        "owner",
    )
    list_filter = ("organization", "vendor", "status", "contract_type", "currency")
    search_fields = ("contract_name", "contract_id", "vendor__name", "entity")
    autocomplete_fields = ("vendor", "owning_cost_center", "owner", "uploaded_by", "related_services")
    readonly_fields = ("created_at", "updated_at")


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    # Тук също – използваме 'total_amount', не 'amount'
    list_display = (
        "organization",
        "invoice_number",
        "vendor",
        "contract",
        "invoice_date",
        "total_amount",
        "currency",
        "period_start",
        "period_end",
    )
    list_filter = ("organization", "vendor", "currency", "invoice_date")
    search_fields = ("invoice_number", "vendor__name", "contract__contract_name")
    autocomplete_fields = ("vendor", "contract")
    readonly_fields = ("created_at",)


@admin.register(InvoiceLine)
class InvoiceLineAdmin(admin.ModelAdmin):
    list_display = (
        "organization",
        "invoice",
        "service",
        "description",
        "quantity",
        "unit_price",
        "line_amount",
        "currency",
        "cost_center",
        "user",
    )
    list_filter = ("organization", "currency", "cost_center", "service")
    search_fields = ("description", "invoice__invoice_number", "service__name", "user__username")
    autocomplete_fields = ("invoice", "service", "cost_center", "user")


@admin.register(InvoiceCheckDismissal)
class InvoiceCheckDismissalAdmin(admin.ModelAdmin):
    list_display = ("organization", "invoice", "code", "note", "dismissed_by", "created_at")
    list_filter = ("organization", "code",)
    search_fields = ("invoice__invoice_number", "note")


@admin.register(RenewalReminder)
class RenewalReminderAdmin(admin.ModelAdmin):
    list_display = ("organization", "contract", "kind", "deadline", "days_before", "sent_to", "sent_at")
    list_filter = ("organization", "kind", "days_before")
    search_fields = ("contract__contract_name", "sent_to")


# ---------- Organizations, users and roles (DataNaut staff only) ----------
# Django admin is reserved for DataNaut superusers: it shows every client's
# data. Client administrators manage their own users in the portal.
admin.site.has_permission = lambda request: request.user.is_active and request.user.is_superuser
admin.site.site_header = "DataNaut administration"


class MemberInline(admin.TabularInline):
    model = UserProfile
    fields = ("user", "role", "full_name", "cost_center")
    extra = 0
    show_change_link = True
    autocomplete_fields = ("user",)

    def get_queryset(self, request):
        return UserProfile.all_objects.select_related("user")


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "domain", "is_active", "require_2fa", "microsoft_sign_in", "manager_approval", "trading_features", "member_count", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name", "slug", "domain")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [MemberInline]

    @admin.display(description="Microsoft sign-in", boolean=True)
    def microsoft_sign_in(self, obj):
        return bool(obj.microsoft_tenant_id)

    @admin.display(description="Users")
    def member_count(self, obj):
        return UserProfile.all_objects.filter(organization=obj).count()


class ProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    fields = ("organization", "role", "full_name", "cost_center", "manager", "report_departments")
    filter_horizontal = ("report_departments",)
    extra = 1
    max_num = 1
    fk_name = "user"
    verbose_name_plural = "DataNaut portal access"


User = get_user_model()
admin.site.unregister(User)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    inlines = [ProfileInline]
    list_display = ("username", "email", "organization_name", "role_name", "is_active", "is_superuser")
    list_filter = ("profile__organization", "profile__role", "is_active", "is_superuser")

    @admin.display(description="Organization", ordering="profile__organization__name")
    def organization_name(self, obj):
        p = UserProfile.all_objects.filter(user=obj).select_related("organization").first()
        return p.organization if p and p.organization else "—"

    @admin.display(description="Role", ordering="profile__role")
    def role_name(self, obj):
        p = UserProfile.all_objects.filter(user=obj).first()
        return p.get_role_display() if p else "—"


@admin.register(TwoFactorDevice)
class TwoFactorDeviceAdmin(admin.ModelAdmin):
    """Delete a user's entry to reset two-factor (lost phone)."""
    list_display = ("user", "created_at")
    search_fields = ("user__username", "user__email")
    fields = ("user", "created_at")
    readonly_fields = ("user", "created_at")

    def has_add_permission(self, request):
        return False

    def delete_model(self, request, obj):
        RecoveryCode.objects.filter(user=obj.user).delete()
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        RecoveryCode.objects.filter(user__in=queryset.values("user")).delete()
        super().delete_queryset(request, queryset)


@admin.register(LoginEvent)
class LoginEventAdmin(admin.ModelAdmin):
    list_display = ("occurred_at", "organization", "username", "kind", "method", "reason", "ip_address")
    list_filter = ("kind", "method", "organization")
    search_fields = ("username", "ip_address", "reason")
    date_hierarchy = "occurred_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
