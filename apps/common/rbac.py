"""
Designation-based permissions (RBAC).

There are two designations (User.role): ``super_admin`` and ``staff``.

- super_admin always has every permission. Nothing is stored for it and it
  cannot be edited, so nobody can lock themselves out.
- staff gets exactly the permission codes stored in ``RolePermission`` rows
  for role="staff" (edited by the super admin on the Permissions page).
  Every staff user shares that one set; there are no per-user overrides.

Property scoping is a separate concern and is NOT changed here: staff are
still limited to the single property assigned to their account.

How enforcement works
---------------------
``ENDPOINT_RULES`` maps (view class name -> action or HTTP method -> code).
For a *staff* request on a mapped endpoint, the code must be granted, and the
view's own *role-only* permission classes (IsSuperAdmin and friends) are
skipped, because the granted code replaces them. Everything else on the view
(IsAuthenticated, ScopedToOwnProperty object checks, queryset scoping) still
applies. Endpoints/actions that are not mapped keep their existing behaviour.
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# Catalog: what the Permissions page shows. (page id, label, [(code, label)])
# The first action of every page is its "view" code.
# ---------------------------------------------------------------------------
CATALOG = [
    {"id": "dashboard", "label": "Dashboard", "actions": [("dashboard.view", "View")]},
    {
        "id": "properties",
        "label": "Properties",
        "actions": [
            ("properties.view", "View"),
            ("properties.create", "Add property"),
            ("properties.edit", "Edit property"),
        ],
    },
    {
        "id": "rooms",
        "label": "Rooms",
        "actions": [
            ("rooms.view", "View"),
            ("rooms.create", "Add room"),
            ("rooms.edit", "Edit room / change status"),
            ("rooms.delete", "Delete room"),
        ],
    },
    {
        "id": "tenants",
        "label": "Tenants",
        "actions": [
            ("tenants.view", "View"),
            ("tenants.create", "Add tenant"),
            ("tenants.edit", "Edit tenant"),
            ("tenants.checkout", "Check out"),
            ("tenants.shift_room", "Shift room"),
            ("tenants.blacklist", "Blacklist / unblacklist"),
        ],
    },
    {
        "id": "bookings",
        "label": "Bookings",
        "actions": [("bookings.view", "View"), ("bookings.create", "New booking")],
    },
    {"id": "vacating", "label": "To Be Vacated", "actions": [("vacating.view", "View")]},
    {"id": "history", "label": "History", "actions": [("history.view", "View")]},
    {
        "id": "receivables",
        "label": "Receivables",
        "actions": [
            ("receivables.view", "View"),
            ("receivables.record_payment", "Record payments"),
            ("receivables.create", "Create invoices / custom income"),
            ("receivables.delete", "Delete entries"),
        ],
    },
    {
        "id": "payment_history",
        "label": "Payment History",
        "actions": [("payment_history.view", "View"), ("payment_history.edit", "Edit paid records")],
    },
    {
        "id": "bad_debt",
        "label": "Bad Debt",
        "actions": [("bad_debt.view", "View"), ("bad_debt.decide", "Approve / reject bad debt")],
    },
    {
        "id": "expenses",
        "label": "Expenses",
        "actions": [
            ("expenses.view", "View"),
            ("expenses.create", "Add expense"),
            ("expenses.delete", "Delete expense"),
        ],
    },
    {
        "id": "reconciliation",
        "label": "Reconciliation",
        "actions": [("reconciliation.view", "View"), ("reconciliation.approve", "Approve / cancel")],
    },
    {"id": "reports", "label": "Reports", "actions": [("reports.view", "View")]},
    {
        "id": "brokers",
        "label": "Brokers",
        "actions": [
            ("brokers.view", "View"),
            ("brokers.edit", "Add / edit brokers & settings"),
            ("brokers.pay", "Record broker payments"),
        ],
    },
    {
        "id": "data",
        "label": "Sensitive data",
        "actions": [
            ("tenant_financials.view", "See tenant ID, advance, agreed rent & discounts"),
            ("revenue.view", "See room / property revenue figures"),
        ],
    },
]

ALL_CODES = [code for page in CATALOG for code, _ in page["actions"]]
VIEW_CODE_OF_PAGE = {page["id"]: page["actions"][0][0] for page in CATALOG}


def _page_of(code: str) -> str:
    return code.split(".", 1)[0]


# What staff could do before this feature existed. Used to seed the Staff
# designation so nothing changes until the super admin edits it.
DEFAULT_STAFF_CODES = [
    "dashboard.view",
    "properties.view",
    "rooms.view", "rooms.edit",
    "tenants.view", "tenants.create", "tenants.checkout", "tenants.shift_room",
    "bookings.view", "bookings.create",
    "vacating.view",
    "history.view",
    "receivables.view", "receivables.record_payment", "receivables.create",
    "payment_history.view",
    "bad_debt.view",
    "expenses.view", "expenses.create",
    "reports.view",
]


def normalize(codes) -> list[str]:
    """Drop unknown codes; any action on a page implies that page's View."""
    wanted = {c for c in codes if c in ALL_CODES}
    for code in list(wanted):
        page = _page_of(code)
        if page in VIEW_CODE_OF_PAGE and page != "data":
            wanted.add(VIEW_CODE_OF_PAGE[page])
    return [c for c in ALL_CODES if c in wanted]


# ---------------------------------------------------------------------------
# Endpoint rules. Key = view class name. Inner key = DRF action (viewsets) or
# HTTP method (APIViews); "*" is the fallback. A value may be a tuple meaning
# "any one of these codes". An action/method with no rule and no "*" is left
# alone (existing behaviour, e.g. read-only dropdown lookups stay open).
# ---------------------------------------------------------------------------
# Marker: staff may never do this, even though the view has no role class for it.
ADMIN_ONLY = "__admin_only__"

_TENANT_FORM = ("tenants.create", "bookings.create", "tenants.edit")

ENDPOINT_RULES = {
    # Properties (reads stay open: every page needs the property list)
    "PropertyViewSet": {
        "create": "properties.create", "update": "properties.edit",
        "partial_update": "properties.edit",
    },
    # Rooms
    "RoomViewSet": {
        "create": "rooms.create", "update": "rooms.edit", "partial_update": "rooms.edit",
        "set_status": "rooms.edit", "destroy": "rooms.delete",
    },
    # Tenants / bookings / vacating / history
    "TenantViewSet": {
        "list": ("tenants.view", "bookings.view"),
        "retrieve": ("tenants.view", "bookings.view", "vacating.view", "history.view"),
        "search_profiles": _TENANT_FORM,
        "rent_plan_preview": _TENANT_FORM,
        "create": ("tenants.create", "bookings.create"),
        "update": "tenants.edit", "partial_update": "tenants.edit",
        "blacklist": "tenants.blacklist", "unblacklist": "tenants.blacklist",
        "check_out": "tenants.checkout",
        "shift_options": "tenants.shift_room", "shift_room": "tenants.shift_room",
        "shift_preview": "tenants.shift_room", "cancel_shift": "tenants.shift_room",
        "to_be_vacated": "vacating.view",
        "history": "history.view", "history_detail": "history.view",
    },
    # Receivables
    "PaymentViewSet": {
        "list": "receivables.view", "retrieve": "receivables.view",
        "outstanding_by_room": "receivables.view",
        "create": "receivables.create",
        "update": ADMIN_ONLY, "partial_update": ADMIN_ONLY,
        "destroy": "receivables.delete",
        "record_payment": "receivables.record_payment", "record_by_room": "receivables.record_payment",
    },
    "CustomIncomeViewSet": {
        "list": "receivables.view", "retrieve": "receivables.view",
        "create": "receivables.create",
        "update": ADMIN_ONLY, "partial_update": ADMIN_ONLY,
        "destroy": "receivables.delete",
    },
    "ReceivablesSummaryView": {"GET": "receivables.view"},
    "PaymentHistoryViewSet": {"*": "payment_history.view", "edit_payment": "payment_history.edit"},
    "BadDebtListView": {"GET": "bad_debt.view"},
    "BadDebtApproveView": {"POST": "bad_debt.decide"},
    "BadDebtRejectView": {"POST": "bad_debt.decide"},
    "ReconciliationView": {"GET": "reconciliation.view"},
    "ReconciliationApproveView": {"POST": "reconciliation.approve"},
    "ReconciliationCancelView": {"POST": "reconciliation.approve"},
    # Expenses
    "ExpenseViewSet": {
        "list": "expenses.view", "retrieve": "expenses.view", "pending_advance_returns": "expenses.view",
        "create": "expenses.create",
        "update": ADMIN_ONLY, "partial_update": ADMIN_ONLY,
        "destroy": "expenses.delete",
    },
    "ExpenseSummaryView": {"GET": "expenses.view"},
    "PendingAdvanceReturnsView": {"GET": "expenses.view"},
    # Brokers
    "BrokerViewSet": {"list": "brokers.view", "retrieve": "brokers.view", "*": "brokers.edit"},
    "BrokerSettingsView": {"GET": "brokers.view", "*": "brokers.edit"},
    "BrokersSummaryView": {"GET": "brokers.view"},
    "BrokerPaymentViewSet": {"list": "brokers.view", "retrieve": "brokers.view", "*": "brokers.pay"},
    # Dashboard / reports
    "DashboardSummaryView": {"GET": "dashboard.view"},
    "ReportRangeView": {"GET": "reports.view"},
    "ReportMonthlySummaryView": {"GET": "reports.view"},
}


def required_codes(view, request) -> tuple[str, ...]:
    rules = ENDPOINT_RULES.get(type(view).__name__)
    if not rules:
        return ()
    action = getattr(view, "action", None)
    rule = rules.get(action) if action else None
    if rule is None:
        rule = rules.get(request.method)
    if rule is None:
        rule = rules.get("*")
    if rule is None:
        return ()
    return (rule,) if isinstance(rule, str) else tuple(rule)


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------
def role_codes(role: str) -> set[str]:
    from apps.accounts.models import RolePermission

    return set(RolePermission.objects.filter(role=role).values_list("code", flat=True))


def user_codes(user) -> set[str]:
    """Permission codes for a user. Cached on the user object for the request."""
    if user is None or not getattr(user, "is_authenticated", False):
        return set()
    if user.is_super_admin:
        return set(ALL_CODES)
    cached = getattr(user, "_rbac_codes", None)
    if cached is None:
        cached = role_codes(user.role)
        user._rbac_codes = cached
    return cached


def has_perm(user, code: str) -> bool:
    return code in user_codes(user)


def has_any_perm(user, codes) -> bool:
    granted = user_codes(user)
    return any(c in granted for c in codes)


def can_see_tenant_financials(user) -> bool:
    return has_perm(user, "tenant_financials.view")


# ---------------------------------------------------------------------------
# Enforcement hook (installed from AccountsConfig.ready)
# ---------------------------------------------------------------------------
def install():
    from rest_framework.views import APIView

    from .permissions import IsSuperAdmin, IsSuperAdminOrOwnPropertyStaff, IsSuperAdminOrReadOnly

    if getattr(APIView.check_permissions, "_rbac_installed", False):
        return

    role_only = (IsSuperAdmin, IsSuperAdminOrReadOnly, IsSuperAdminOrOwnPropertyStaff)
    original = APIView.check_permissions

    def check_permissions(self, request):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or user.is_super_admin:
            return original(self, request)
        codes = required_codes(self, request)
        if not codes:
            return original(self, request)
        if codes == (ADMIN_ONLY,):
            self.permission_denied(
                request, message="This action is restricted to super administrators.", code="rbac_denied"
            )
        if not has_any_perm(user, codes):
            self.permission_denied(
                request, message="You do not have permission to perform this action.", code="rbac_denied"
            )
        # Granted: the code replaces the role-only classes; keep the rest.
        for permission in self.get_permissions():
            if isinstance(permission, role_only):
                continue
            if not permission.has_permission(request, self):
                self.permission_denied(
                    request,
                    message=getattr(permission, "message", None),
                    code=getattr(permission, "code", None),
                )

    check_permissions._rbac_installed = True
    APIView.check_permissions = check_permissions
