from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db import models
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from django.db.models import Q, Sum  # Q си го имаше, добавих Sum

from .tenancy import TenantModel, normalize_host

User = get_user_model()


# ---------- ORGANIZATION (CLIENT) ----------

class Organization(models.Model):
    """
    One client company. Every portal record belongs to exactly one
    organization and is never visible to another (see portal.tenancy).
    """
    name = models.CharField(max_length=255, unique=True)
    slug = models.SlugField(max_length=80, unique=True)
    is_active = models.BooleanField(
        default=True,
        help_text="Inactive organizations cannot sign in to the portal.",
    )
    domain = models.CharField(
        max_length=253, unique=True, null=True, blank=True,
        help_text="Own portal address for this client, e.g. axpo.datanauthq.com (no https://). "
                  "On this address only this client's users can sign in. Leave empty to use the main portal address.",
    )
    require_2fa = models.BooleanField(
        "Require two-factor authentication", default=False,
        help_text="Users who sign in with a password must use an authenticator app. "
                  "Microsoft sign-in counts as two-factor (Microsoft applies the client's own policy).",
    )
    microsoft_tenant_id = models.CharField(
        "Microsoft tenant ID", max_length=36, blank=True, db_index=True,
        help_text="The client's Microsoft Entra ID (Azure AD) tenant ID, e.g. 72f988bf-86f1-41af-91ab-2d7cd011db47. "
                  "Users of this tenant can sign in with Microsoft. Leave empty to switch Microsoft sign-in off.",
    )
    sso_only = models.BooleanField(
        "Microsoft sign-in only", default=False,
        help_text="Refuse password sign-in for this client's users (superusers excepted).",
    )
    manager_approval = models.BooleanField(
        "Line manager approves first", default=True,
        help_text="Access requests go to the requester's line manager first, then to the approving team. "
                  "Requests from users without a line manager go straight to the team.",
    )
    idle_timeout_minutes = models.PositiveSmallIntegerField(
        "Sign out after inactivity (minutes)", default=30,
        help_text="Users are signed out after this many minutes without activity. 0 = only the 8-hour session limit.",
    )
    approvals_team_name = models.CharField(
        "Approving team", max_length=60, default="Market data team",
        help_text="Name shown for the second approval step, e.g. Market data team, IT team, Procurement.",
    )
    trading_features = models.BooleanField(
        "Exchange declarations", default=True,
        help_text="Show exchange declarations and exchange access (for trading firms). Switch off for other clients.",
    )
    approvals_email = models.EmailField(
        "Approving team mailbox", blank=True,
        help_text="Shared mailbox that is told about requests waiting for the team. "
                  "Leave empty to e-mail every Editor and Administrator of this client.",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        self.domain = normalize_host(self.domain) or None
        self.microsoft_tenant_id = (self.microsoft_tenant_id or "").strip().lower()
        super().save(*args, **kwargs)

    def portal_url(self) -> str:
        """Base address for links in e-mails to this client's users."""
        from django.conf import settings
        if self.domain:
            return f"https://{self.domain}"
        return getattr(settings, "SITE_URL", "").rstrip("/")

    def __str__(self) -> str:
        return self.name


# ---------- VENDOR ----------

class Vendor(TenantModel):
    MARKET_DATA = "market_data"
    REFERENCE_DATA = "reference_data"
    INDEXES = "indexes"
    CONNECTIVITY = "connectivity"
    SOFTWARE = "software"
    INFORMATION = "information"
    TELECOM = "telecom"
    CLOUD = "cloud"
    OTHER = "other"

    VENDOR_TYPE_CHOICES = [
        (MARKET_DATA, "Market data"),
        (REFERENCE_DATA, "Reference data"),
        (INDEXES, "Indexes"),
        (CONNECTIVITY, "Connectivity"),
        (SOFTWARE, "Software / SaaS"),
        (INFORMATION, "Information & research"),
        (TELECOM, "Telecom & mobile"),
        (CLOUD, "Cloud & hosting"),
        (OTHER, "Other"),
    ]

    name = models.CharField(max_length=255)

    # soft-close flag (True = Active, False = Closed)
    # Used by views/templates for "Show Closed" behaviour.
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Soft status flag. True = Active, False = Closed (hidden unless Show Closed is enabled).",
    )

    vendor_type = models.CharField(
        max_length=50,
        choices=VENDOR_TYPE_CHOICES,
        blank=True,
    )
    primary_contact_name = models.CharField(
        max_length=255,
        blank=True,
    )
    primary_contact_email = models.EmailField(
        blank=True,
    )
    website = models.URLField(
        blank=True,
    )
    notes = models.TextField(
        blank=True,
        help_text="Internal notes for this vendor",
    )
    tags = models.CharField(
        max_length=255,
        blank=True,
        help_text="Comma-separated tags (e.g. market data, EMEA, Tier1)",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def get_absolute_url(self) -> str:
        return reverse("portal:vendor_detail", kwargs={"pk": self.pk})


# ---------- COST CENTER ----------

class CostCenter(TenantModel):
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=255)

    business_unit = models.CharField(max_length=255, blank=True)
    region = models.CharField(max_length=255, blank=True)

    default_approver = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_cost_centers",
        help_text="Default approver for spend / licenses on this cost center.",
    )

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "code"], name="uniq_cost_center_code_per_org"),
        ]

    def __str__(self) -> str:
        return f"{self.code} – {self.name}"


# ---------- USER PROFILE ----------

class UserProfile(TenantModel):
    """
    Portal membership: which organization a user belongs to and their role.
    """
    ROLE_ADMIN = "admin"
    ROLE_EDITOR = "editor"
    ROLE_VIEWER = "viewer"
    ROLE_REQUESTER = "requester"
    ROLE_HEAD = "head"
    ROLE_CHOICES = [
        (ROLE_ADMIN, "Administrator"),
        (ROLE_EDITOR, "Editor"),
        (ROLE_VIEWER, "Viewer"),
        (ROLE_HEAD, "Department head"),
        (ROLE_REQUESTER, "Requester"),
    ]
    ROLE_HELP = {
        ROLE_ADMIN: "Everything, including users, roles and deleting records.",
        ROLE_EDITOR: "Manages vendors, services, contracts, invoices, imports and access approvals.",
        ROLE_VIEWER: "Sees all data and reports and can export; cannot change anything.",
        ROLE_HEAD: "Reports for their own departments only, plus the Provisioning Hub.",
        ROLE_REQUESTER: "Only the Provisioning Hub: requests access to services for themselves.",
    }

    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default=ROLE_REQUESTER,
        help_text="What this user may do in the portal.",
    )

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    full_name = models.CharField(
        max_length=255,
        blank=True,
        help_text="Override if different from first_name + last_name.",
    )
    cost_center = models.ForeignKey(
        CostCenter,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users",
    )
    manager = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="team_members",
        help_text="Direct manager of this user.",
    )
    report_departments = models.ManyToManyField(
        CostCenter, blank=True, related_name="report_heads",
        verbose_name="Departments in reports",
        help_text="Department heads see reports only for users and costs of these cost centers.",
    )
    location = models.CharField(
        max_length=255,
        blank=True,
        help_text="Office / city / region.",
    )
    legal_entity = models.CharField(
        max_length=255,
        blank=True,
        help_text="Legal entity this user belongs to.",
    )
    phone_number = models.CharField(
        max_length=50,
        blank=True,
        help_text="Work phone, extension or mobile.",
    )

    def __str__(self) -> str:
        return self.full_name or self.user.get_username()


# ---------- SERVICE ----------

class Service(TenantModel):
    DATA_FEED = "data_feed"
    TERMINAL = "terminal"
    ANALYTICS = "analytics"
    INDEX_LICENSE = "index_license"
    CONNECTIVITY = "connectivity"
    SOFTWARE_LICENSE = "software_license"
    MOBILE = "mobile"
    SUBSCRIPTION = "subscription"
    CLOUD = "cloud"
    OTHER = "other"

    CATEGORY_CHOICES = [
        (DATA_FEED, "Data feed"),
        (TERMINAL, "Terminal"),
        (ANALYTICS, "Analytics"),
        (INDEX_LICENSE, "Index license"),
        (CONNECTIVITY, "Connectivity"),
        (SOFTWARE_LICENSE, "Software licence (per user)"),
        (MOBILE, "Mobile plan (per user)"),
        (SUBSCRIPTION, "Subscription (company-wide)"),
        (CLOUD, "Cloud / hosting"),
        (OTHER, "Other"),
    ]

    BILLING_MONTHLY = "monthly"
    BILLING_QUARTERLY = "quarterly"
    BILLING_YEARLY = "yearly"

    BILLING_FREQUENCY_CHOICES = [
        (BILLING_MONTHLY, "Monthly"),
        (BILLING_QUARTERLY, "Quarterly"),
        (BILLING_YEARLY, "Yearly"),
    ]

    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.CASCADE,
        related_name="services",
    )
    name = models.CharField(max_length=255)

    # NEW: service soft-close flag (True = Active, False = Closed)
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Soft status flag. True = Active, False = Closed (hidden unless Show Closed is enabled).",
    )

    category = models.CharField(
        max_length=50,
        choices=CATEGORY_CHOICES,
        blank=True,
    )
    service_code = models.CharField(
        max_length=100,
        blank=True,
        help_text="Vendor SKU / product code, if available.",
    )
    default_currency = models.CharField(
        max_length=3,
        blank=True,
        help_text="ISO currency code, e.g. USD, EUR, GBP.",
    )
    default_billing_frequency = models.CharField(
        max_length=20,
        choices=BILLING_FREQUENCY_CHOICES,
        blank=True,
    )

    owner_display = models.CharField(
        max_length=255,
        blank=True,
        help_text="Business owner / accountable person for this service.",
    )
    list_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Indicative annual price or unit price for this service.",
    )
    allocation_split = models.CharField(
        max_length=255,
        blank=True,
        help_text="High-level split, e.g. 60% Trading / 40% Research.",
    )
    primary_contract = models.ForeignKey(
        "Contract",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="primary_services",
        help_text="Primary contract under which this service is provided.",
    )

    class Meta:
        ordering = ["vendor__name", "name"]
        unique_together = [("vendor", "name")]

        indexes = [
            models.Index(fields=["vendor", "is_active", "name"]),
            models.Index(fields=["is_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.vendor.name} – {self.name}"


# ---------- PERMISSIONS / ASSIGNMENTS (NEW) ----------

class ServiceAssignment(TenantModel):
    """
    Assign portal users to services (license/entitlement style).
    This is intentionally simple for UAT; later we can scope by Portal/Tenant.
    """
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="service_assignments",
    )
    service = models.ForeignKey(
        Service,
        on_delete=models.CASCADE,
        related_name="user_assignments",
    )
    assigned_at = models.DateTimeField(default=timezone.now, db_index=True)

    assigned_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="service_assignments_made",
        help_text="Actor who made the assignment (optional).",
    )

    class Meta:
        unique_together = [("user", "service")]
        indexes = [
            models.Index(fields=["service", "user"]),
            models.Index(fields=["user", "service"]),
            models.Index(fields=["assigned_at"]),
        ]
        ordering = ["-assigned_at", "-id"]

    def __str__(self) -> str:
        return f"{self.user} → {self.service}"


# ---------- PROVISIONING REQUEST (NEW) ----------

class ProvisioningRequest(TenantModel):
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    requester = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="provisioning_requests",
    )
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="provisioning_requests",
    )

    reason = models.TextField(blank=True, default="")

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    decided_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="provisioning_decisions",
    )
    decision_note = models.TextField(blank=True, default="")

    # Two-step approval: line manager first, then the market data team.
    STAGE_MANAGER = "manager"
    STAGE_TEAM = "team"
    STAGE_CHOICES = [
        (STAGE_MANAGER, "Line manager"),
        (STAGE_TEAM, "Approving team"),
    ]
    stage = models.CharField(
        max_length=16, choices=STAGE_CHOICES, default=STAGE_TEAM, db_index=True,
        help_text="Who has to decide next while the request is pending.",
    )
    manager_approver = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="provisioning_manager_queue",
        help_text="Line manager of the requester when the request was made.",
    )
    manager_decided_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="provisioning_manager_decisions",
    )
    manager_decided_at = models.DateTimeField(null=True, blank=True)

    @property
    def waiting_for(self) -> str:
        if self.status != self.STATUS_PENDING:
            return ""
        if self.stage == self.STAGE_MANAGER:
            return "line manager"
        return getattr(self.organization, "approvals_team_name", "") or "Market data team"

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # Only 1 pending request per (requester, service)
            models.UniqueConstraint(
                fields=["requester", "service"],
                condition=Q(status="pending"),
                name="uniq_pending_provisioning_request_per_service",
            )
        ]

    def __str__(self) -> str:
        svc = getattr(self.service, "name", "Service")
        return f"{self.requester} → {svc} ({self.status})"


created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="provisioning_requests_created",
        help_text="Who submitted the request (could be manager acting on behalf).",
    )


# ---------- CONTRACT ----------

class Contract(TenantModel):
    TYPE_MASTER = "master"
    TYPE_ORDER_FORM = "order_form"
    TYPE_AMENDMENT = "amendment"
    TYPE_OTHER = "other"

    CONTRACT_TYPE_CHOICES = [
        (TYPE_MASTER, "Master"),
        (TYPE_ORDER_FORM, "Order form"),
        (TYPE_AMENDMENT, "Amendment"),
        (TYPE_OTHER, "Other"),
    ]

    STATUS_ACTIVE = "active"
    STATUS_EXPIRED = "expired"
    STATUS_PENDING = "pending"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_PENDING, "Pending"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    NOTICE_30 = 30
    NOTICE_60 = 60
    NOTICE_90 = 90
    NOTICE_120 = 120

    NOTICE_PERIOD_CHOICES = [
        (NOTICE_30, "30 days"),
        (NOTICE_60, "60 days"),
        (NOTICE_90, "90 days"),
        (NOTICE_120, "120 days"),
    ]

    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.PROTECT,
        related_name="contracts",
    )
    contract_name = models.CharField(
        max_length=255,
        help_text="Contract name or internal reference.",
    )
    contract_id = models.CharField(
        max_length=100,
        blank=True,
        help_text="Vendor contract ID / number, if applicable.",
    )
    contract_type = models.CharField(
        max_length=50,
        choices=CONTRACT_TYPE_CHOICES,
        blank=True,
    )

    entity = models.CharField(
        max_length=255,
        blank=True,
        help_text="Legal entity / desk / cost centre.",
    )

    annual_value = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Total annual contract value in contract currency.",
    )
    currency = models.CharField(
        max_length=3,
        blank=True,
        help_text="Currency of the annual contract value, e.g. USD, EUR.",
    )

    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    renewal_date = models.DateField(null=True, blank=True)

    notice_period_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        choices=NOTICE_PERIOD_CHOICES,
        help_text="Notice period in days (e.g. 30/60/90/120). Used to calculate notice date.",
    )
    notice_date = models.DateField(
        null=True,
        blank=True,
        help_text="Date by which notice must be given. If blank, it can be derived from end_date - notice_period_days.",
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_ACTIVE,
    )

    related_services = models.ManyToManyField(
        Service,
        blank=True,
        related_name="contracts",
    )

    owning_cost_center = models.ForeignKey(
        CostCenter,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contracts",
        help_text="Which cost center owns this contract overall.",
    )

    file = models.FileField(
        upload_to="contracts/",
        help_text="Signed contract document",
        blank=True,
        null=True,
    )

    notes = models.TextField(
        blank=True,
        help_text="Internal notes / scope / renewal terms.",
    )

    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_contracts",
    )

    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="contracts",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.contract_name

    def get_absolute_url(self) -> str:
        return reverse("portal:contract_detail", kwargs={"pk": self.pk})

    @property
    def effective_notice_date(self):
        if self.notice_date:
            return self.notice_date
        if self.end_date and self.notice_period_days:
            return self.end_date - timedelta(days=int(self.notice_period_days))
        return None


# ---------- INVOICE ----------

class Invoice(TenantModel):
    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    contract = models.ForeignKey(
        Contract,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoices",
        help_text="If this invoice relates to a specific contract.",
    )

    invoice_number = models.CharField(max_length=100)
    invoice_date = models.DateField()

    currency = models.CharField(
        max_length=3,
        help_text="Invoice currency, e.g. USD, EUR.",
    )
    total_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        help_text="Total amount as received on the invoice.",
    )
    tax_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Tax / VAT amount (optional).",
    )

    period_start = models.DateField(
        null=True,
        blank=True,
        help_text="Start date of the billed period, if applicable.",
    )
    period_end = models.DateField(
        null=True,
        blank=True,
        help_text="End date of the billed period, if applicable.",
    )

    file = models.FileField(
        upload_to="invoices/",
        null=True,
        blank=True,
        help_text="Uploaded PDF of the invoice.",
    )

    notes = models.TextField(
        blank=True,
        help_text="Additional notes to Finance / GL / tax.",
    )

    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="invoices",
        help_text="Which portal user this invoice belongs to.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-invoice_date", "-id"]
        unique_together = [("vendor", "invoice_number")]

    def __str__(self) -> str:
        return f"{self.vendor.name} – {self.invoice_number}"

    def get_absolute_url(self) -> str:
        return reverse("portal:invoice_detail", kwargs={"pk": self.pk})

    @property
    def period_label(self) -> str:
        if self.period_start and self.period_end:
            return f"{self.period_start} → {self.period_end}"
        if self.period_start and not self.period_end:
            return f"From {self.period_start}"
        if self.period_end and not self.period_start:
            return f"Until {self.period_end}"
        return "—"

    @property
    def tax_label(self) -> str:
        return str(self.tax_amount) if self.tax_amount is not None else "—"

    @property
    def net_amount(self):
        """
        Net = total_amount - tax_amount (ако имаме и двете).
        """
        if self.total_amount is None:
            return None
        if self.tax_amount is None:
            return self.total_amount
        return self.total_amount - self.tax_amount

    @property
    def lines_total(self):
        """
        Sum of all InvoiceLine.line_amount values for this invoice.
        Ползва се в UI за да сравниш header vs lines.
        """
        agg = self.lines.aggregate(total=Sum("line_amount"))
        return agg["total"] or Decimal("0")

    def auto_create_lines_from_assignments(
        self,
        service,
        amount=None,
        use_net=False,
        clear_existing=False,
        description_template=None,
    ):
        """
        Create InvoiceLine rows for this invoice based on ServiceAssignment.

        - service: Service instance, за която се отнася фактурата.
        - amount: Decimal – ако None, взимаме total_amount (или net, ако use_net=True).
        - use_net: ако True, ползваме total_amount - tax_amount.
        - clear_existing: ако True, чистим self.lines преди да създадем новите.
        - description_template: optional string шаблон, напр. "{service_name} – {username}".

        Split-ът е равен по брой assigned users за този service.
        cost_center идва от user.profile.cost_center.
        Връщаме list от създадените InvoiceLine.
        """
        # assignments на този service
        assignments = (
            ServiceAssignment.objects
            .filter(service=service)
            .select_related("user__profile__cost_center")
            .order_by("user__username", "id")
        )

        count = assignments.count()
        if count == 0:
            return []

        # base amount за алокация
        base_amount = amount
        if base_amount is None:
            base_amount = self.total_amount
            if base_amount is None:
                return []
            if use_net and self.tax_amount is not None:
                base_amount = base_amount - self.tax_amount

        if base_amount is None or base_amount <= 0:
            return []

        # по желание чистим старите lines
        if clear_existing:
            self.lines.all().delete()

        per_share = (base_amount / count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        created_lines = []
        allocated_so_far = Decimal("0.00")

        for idx, assignment in enumerate(assignments, start=1):
            # последният получава остатъка, за да няма rounding drift
            if idx == count:
                share = base_amount - allocated_so_far
            else:
                share = per_share
                allocated_so_far += share

            user = assignment.user
            profile = getattr(user, "profile", None)
            cost_center = getattr(profile, "cost_center", None) if profile else None

            if description_template:
                desc = description_template.format(
                    service_name=getattr(service, "name", ""),
                    vendor_name=getattr(service.vendor, "name", "") if getattr(service, "vendor", None) else "",
                    username=user.get_username(),
                    full_name=getattr(profile, "full_name", "") if profile else "",
                )
            else:
                desc = f"{service.name} – {user.get_username()}"

            line = InvoiceLine.objects.create(
                invoice=self,
                service=service,
                description=desc,
                quantity=Decimal("1.00"),
                unit_price=share,
                line_amount=share,
                currency=self.currency or "",
                cost_center=cost_center,
                user=user,
            )
            created_lines.append(line)

        return created_lines


# ---------- INVOICE LINE ----------

class InvoiceLine(TenantModel):
    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    service = models.ForeignKey(
        Service,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoice_lines",
    )

    description = models.CharField(
        max_length=255,
        help_text="Description as it appears on the invoice.",
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=1,
    )
    unit_price = models.DecimalField(
        max_digits=14,
        decimal_places=4,
        null=True,
        blank=True,
        help_text="Price per unit in line currency.",
    )
    line_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        help_text="Total amount for this line.",
    )

    currency = models.CharField(
        max_length=3,
        blank=True,
        help_text="Line currency if different from invoice currency.",
    )

    cost_center = models.ForeignKey(
        CostCenter,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoice_lines",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="license_invoice_lines",
        help_text="End user for personal licenses, if applicable.",
    )

    class Meta:
        ordering = ["invoice_id", "id"]

    def __str__(self) -> str:
        return f"Line {self.id} – {self.description}"


# ---------- AUDIT EVENT ----------

class AuditEvent(TenantModel):
    """
    Audit log model aligned with:
      - current views.py (_audit_log_event uses object_type/object_id + actor + actor_display + occurred_at + description)
      - current vendor_detail.html (optionally renders ev.action)
    """

    ACTION_CREATE = "create"
    ACTION_UPDATE = "update"
    ACTION_DELETE = "delete"

    ACTION_CHOICES = [
        (ACTION_CREATE, "Create"),
        (ACTION_UPDATE, "Update"),
        (ACTION_DELETE, "Delete"),
    ]

    object_type = models.CharField(max_length=50, db_index=True)     # e.g. "Vendor"
    object_id = models.PositiveIntegerField(db_index=True)          # pk of the object
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)

    action = models.CharField(
        max_length=20,
        choices=ACTION_CHOICES,
        null=True,
        blank=True,
        db_index=True,
        help_text="Optional structured action for UI filtering (create/update/delete).",
    )

    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    actor_display = models.CharField(
        max_length=255,
        blank=True,
        help_text="Snapshot of actor name/email at the time of change.",
    )

    description = models.TextField()

    class Meta:
        ordering = ["-occurred_at", "-id"]
        indexes = [
            models.Index(fields=["object_type", "object_id", "occurred_at"]),
            models.Index(fields=["object_type", "object_id"]),
            models.Index(fields=["occurred_at"]),
        ]

    def __str__(self) -> str:
        who = self.actor_display or (self.actor.username if self.actor else "system")
        return f"{self.object_type}#{self.object_id} · {self.occurred_at:%Y-%m-%d %H:%M} · {who}"


# ---------- INVOICE CHECKS / RENEWAL REMINDERS ----------

class InvoiceCheckDismissal(TenantModel):
    """
    A reconciliation finding (portal.reconcile) that a user reviewed and
    marked as accepted, e.g. an agreed price increase.
    """
    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.CASCADE,
        related_name="check_dismissals",
    )
    code = models.CharField(max_length=40)
    note = models.CharField(max_length=500, blank=True)
    dismissed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("invoice", "code")]

    def __str__(self) -> str:
        return f"{self.invoice} · {self.code}"


class RenewalReminder(TenantModel):
    """
    One reminder email sent for a contract deadline. Used so that each
    reminder (e.g. "notice deadline in 30 days") is only sent once.
    """
    KIND_NOTICE = "notice"
    KIND_RENEWAL = "renewal"
    KIND_CHOICES = [
        (KIND_NOTICE, "Notice deadline"),
        (KIND_RENEWAL, "Renewal / end date"),
    ]

    contract = models.ForeignKey(
        Contract,
        on_delete=models.CASCADE,
        related_name="renewal_reminders",
    )
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    deadline = models.DateField()
    days_before = models.PositiveSmallIntegerField()
    sent_to = models.CharField(max_length=500, blank=True)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-sent_at"]
        unique_together = [("contract", "kind", "deadline", "days_before")]

    def __str__(self) -> str:
        return f"{self.contract} · {self.kind} {self.deadline} · {self.days_before}d"


class LoginEvent(models.Model):
    """
    Sign-in history: every successful and failed sign-in, lock-out, sign-out
    and inactivity time-out, with IP address and browser. Kept 90 days
    (python manage.py purge_old_logs).
    """
    SUCCESS = "success"
    FAILED = "failed"
    LOCKED = "locked"
    LOGOUT = "logout"
    TIMEOUT = "timeout"
    KIND_CHOICES = [
        (SUCCESS, "Signed in"),
        (FAILED, "Failed sign-in"),
        (LOCKED, "Blocked (too many attempts)"),
        (LOGOUT, "Signed out"),
        (TIMEOUT, "Signed out after inactivity"),
    ]

    organization = models.ForeignKey(
        "Organization", on_delete=models.CASCADE, null=True, blank=True, related_name="login_events",
    )
    user = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True, related_name="login_events",
    )
    username = models.CharField(max_length=150, blank=True)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, db_index=True)
    method = models.CharField(max_length=20, blank=True, help_text="password, microsoft, 2fa, admin")
    reason = models.CharField(max_length=120, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-occurred_at"]

    def __str__(self):
        return f"{self.occurred_at:%Y-%m-%d %H:%M} {self.username} {self.kind}"


class TwoFactorDevice(models.Model):
    """A user's authenticator app (one per user)."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="two_factor")
    secret = models.CharField(max_length=64)
    last_used_step = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"2FA for {self.user}"


class RecoveryCode(models.Model):
    """One-time backup codes for when the phone is not at hand. Only hashes are stored."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="recovery_codes")
    code_hash = models.CharField(max_length=64, db_index=True)
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Recovery code for {self.user}"


# ---------- VENDOR USAGE REPORTS ----------

class UsageUpload(TenantModel):
    """One vendor usage report (Bloomberg, LSEG, FactSet, ... export) uploaded to the portal."""
    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name="usage_uploads")
    default_service = models.ForeignKey(
        Service, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        help_text="Used for rows without a product column.",
    )
    file_name = models.CharField(max_length=255, blank=True)
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    rows_read = models.PositiveIntegerField(default=0)
    rows_matched = models.PositiveIntegerField(default=0)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at", "-id"]

    def __str__(self):
        return f"{self.vendor.name} usage {self.period_end or self.uploaded_at:%Y-%m-%d}"


class UsageRecord(TenantModel):
    """Usage of one vendor account for one service in one report."""
    upload = models.ForeignKey(UsageUpload, on_delete=models.CASCADE, related_name="records")
    service = models.ForeignKey(Service, on_delete=models.CASCADE, null=True, blank=True, related_name="usage_records")
    product_label = models.CharField(max_length=255, blank=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="usage_records")
    account_id = models.CharField(max_length=255, blank=True, help_text="Login, UUID or e-mail as shown in the report.")
    account_name = models.CharField(max_length=255, blank=True)
    period_end = models.DateField(null=True, blank=True)
    last_active = models.DateField(null=True, blank=True)
    logins = models.PositiveIntegerField(null=True, blank=True)
    minutes = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-period_end", "-id"]
        indexes = [models.Index(fields=["service", "user"])]

    def __str__(self):
        return f"{self.account_name or self.account_id} – {self.service or self.product_label}"


# ---------- EXCHANGE DECLARATIONS ----------

class Exchange(TenantModel):
    """A trading venue whose market data must be declared monthly (e.g. LSE, Eurex, Nasdaq)."""
    name = models.CharField(max_length=255)
    code = models.CharField(max_length=30, help_text="Short code used in imports, e.g. LSE, XETRA, NASDAQ.")
    notes = models.TextField(blank=True, help_text="Reporting rules, contact, deadline (e.g. 15th of the following month).")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "code"], name="uniq_exchange_code_per_org"),
        ]

    def __str__(self):
        return f"{self.name} ({self.code})"


class ExchangeEntitlement(TenantModel):
    """One user's access to one exchange's data through one vendor platform."""
    PROFESSIONAL = "professional"
    NON_PROFESSIONAL = "non_professional"
    SUBSCRIBER_CHOICES = [(PROFESSIONAL, "Professional"), (NON_PROFESSIONAL, "Non-professional")]
    DISPLAY = "display"
    NON_DISPLAY = "non_display"
    USE_CHOICES = [(DISPLAY, "Display"), (NON_DISPLAY, "Non-display")]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="exchange_entitlements")
    exchange = models.ForeignKey(Exchange, on_delete=models.CASCADE, related_name="entitlements")
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="exchange_entitlements",
                               help_text="Platform delivering the data, e.g. Bloomberg, LSEG.")
    subscriber_type = models.CharField(max_length=20, choices=SUBSCRIBER_CHOICES, default=PROFESSIONAL)
    use_type = models.CharField(max_length=20, choices=USE_CHOICES, default=DISPLAY)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["exchange__name", "user__username", "-start_date"]
        indexes = [models.Index(fields=["exchange", "start_date", "end_date"])]

    def __str__(self):
        return f"{self.user} – {self.exchange.code} via {self.vendor.name}"


class ExchangeDeclaration(TenantModel):
    """A submitted monthly declaration: the counts and user list as they were sent to the exchange."""
    exchange = models.ForeignKey(Exchange, on_delete=models.CASCADE, related_name="declarations")
    month = models.DateField(help_text="First day of the declared month.")
    total_users = models.PositiveIntegerField(default=0)
    data = models.JSONField(default=dict)
    submitted_at = models.DateTimeField(auto_now_add=True)
    submitted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    reference = models.CharField(max_length=255, blank=True, help_text="Exchange portal reference / ticket, if any.")

    class Meta:
        ordering = ["-month", "exchange__name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "exchange", "month"], name="uniq_declaration_per_month"),
        ]

    def __str__(self):
        return f"{self.exchange.code} {self.month:%Y-%m}"
