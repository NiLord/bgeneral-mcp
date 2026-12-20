"""Three-layer read-only guard for Banco General API requests.

Layers:
1. Reject absolute URLs or path traversal so base_url cannot be bypassed.
2. Check MUTATION_BLOCKLIST first so careless allowlist edits cannot expose
   transfers, payments, or Liferay's generic `/api/jsonws/invoke` RPC.
3. Match exact anchored `(method, path)` against READ_ONLY_ENDPOINTS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ReadOnlyEndpoint:
    method: str
    pattern: re.Pattern[str]
    name: str


READ_ONLY_ENDPOINTS: tuple[ReadOnlyEndpoint, ...] = (
    # Dashboard
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/dashboard/product$"), "dashboard_products"),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/dashboard/services/visibility$"), "dashboard_visibility"),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/dashboard/next-transactions/init$"), "dashboard_next_transactions"),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/dashboard/credit-card/balance/\d+$"), "dashboard_cc_balance"),
    ReadOnlyEndpoint("POST", re.compile(r"^/o/api/dashboard/last-movements/\d+$"), "dashboard_last_movements"),
    # Savings accounts
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/product-info/saving-account/state/\d+$"), "saving_state"),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/product-info/saving-account/movement/\d+$"), "saving_movements"),
    ReadOnlyEndpoint(
        "GET",
        re.compile(r"^/o/api/product-info/saving-account/associated-account-card/\d+$"),
        "saving_cards",
    ),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/product-info/saving-account/trx-transit/\d+$"), "saving_transit"),
    ReadOnlyEndpoint("POST", re.compile(r"^/o/api/product-info/saving-account/find$"), "saving_movements_find"),
    ReadOnlyEndpoint("POST", re.compile(r"^/o/api/product-info/saving-account/statement-account$"), "saving_statement"),
    # Credit cards
    ReadOnlyEndpoint(
        "GET",
        re.compile(r"^/o/api/product-info/credit-card/associated-credit-card/\d+$"),
        "cc_associated",
    ),
    ReadOnlyEndpoint(
        "GET",
        re.compile(r"^/o/api/product-info/credit-card/credit-card-statement-history/\d+$"),
        "cc_statement_history",
    ),
    ReadOnlyEndpoint("POST", re.compile(r"^/o/api/product-info/credit-card/state$"), "cc_state"),
    ReadOnlyEndpoint("POST", re.compile(r"^/o/api/product-info/credit-card/state-card$"), "cc_state_card"),
    ReadOnlyEndpoint("POST", re.compile(r"^/o/api/product-info/credit-card/card-balance$"), "cc_balance"),
    ReadOnlyEndpoint("POST", re.compile(r"^/o/api/product-info/credit-card/find$"), "cc_find"),
    ReadOnlyEndpoint(
        "POST",
        re.compile(r"^/o/api/product-info/credit-card/credit-card-categories-totals$"),
        "cc_categories",
    ),
    # Pro-Futuro pension
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/product-info/profuture/state/\d+$"), "profuture_state"),
    ReadOnlyEndpoint("POST", re.compile(r"^/o/api/product-info/profuture/statement/$"), "profuture_statement"),
    # Loans / Mortgages
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/product-info/loan/state/\d+$"), "loan_state"),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/product-info/loan/\d+$"), "loan_detail"),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/product-info/loan/initial-payments/\d+$"), "loan_initial_payments"),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/product-info/loan/see-more/\d+/\d+$"), "loan_see_more"),
    # Scheduled / recurring transactions (read-only)
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/transaction/scheduled/state$"), "scheduled_state"),
    ReadOnlyEndpoint("GET", re.compile(r"^/o/api/transaction/scheduled/\d+/history$"), "scheduled_history"),
)

MUTATION_BLOCKLIST: tuple[re.Pattern[str], ...] = (
    re.compile(r"/api/jsonws/invoke", re.IGNORECASE),
    re.compile(r"/transfer", re.IGNORECASE),
    re.compile(r"/cuentas-propias", re.IGNORECASE),
    re.compile(r"/terceros", re.IGNORECASE),
    re.compile(r"/internacionales", re.IGNORECASE),
    re.compile(r"/pagos?\b", re.IGNORECASE),
    re.compile(r"/pagar-", re.IGNORECASE),
    re.compile(r"/pay-card", re.IGNORECASE),
    re.compile(r"/reportar-", re.IGNORECASE),
    re.compile(r"/solicitar-pin", re.IGNORECASE),
    re.compile(r"/editar-cuenta", re.IGNORECASE),
    re.compile(r"/toggle-account", re.IGNORECASE),
    re.compile(r"/watch-later", re.IGNORECASE),
    re.compile(r"/favoritos", re.IGNORECASE),
    re.compile(r"/ach\b", re.IGNORECASE),
    re.compile(r"/yappy/send", re.IGNORECASE),
)

FORBIDDEN_HEADER_NAMES = frozenset({"x-csrf-token", "x-xsrf-token", "p_auth"})


class ReadOnlyViolationError(ValueError):
    """Raised when a request violates the read-only policy."""


def _normalize_path(raw_path: str) -> str:
    path = raw_path.split("?", 1)[0].split("#", 1)[0]
    return path if path.startswith("/") else f"/{path}"


def assert_read_only(
    method: str,
    raw_path: str,
    headers: dict[str, str] | None = None,
) -> ReadOnlyEndpoint:
    """Validate that `(method, raw_path)` is strictly read-only."""
    if re.match(r"^(?:https?:)?//", raw_path.strip(), re.IGNORECASE):
        raise ReadOnlyViolationError(f"Absolute URL blocked: {raw_path}")

    if ".." in raw_path:
        raise ReadOnlyViolationError(f"Path traversal blocked: {raw_path}")

    if headers:
        for key in headers:
            if key.lower() in FORBIDDEN_HEADER_NAMES:
                raise ReadOnlyViolationError(f"Forbidden state-changing header: {key}")

    upper_method = method.upper()
    path = _normalize_path(raw_path)

    for blocked in MUTATION_BLOCKLIST:
        if blocked.search(path):
            raise ReadOnlyViolationError(f"Blocked by mutation blocklist: {upper_method} {path}")

    for endpoint in READ_ONLY_ENDPOINTS:
        if endpoint.method == upper_method and endpoint.pattern.match(path):
            return endpoint

    raise ReadOnlyViolationError(f"Endpoint not in read-only allowlist: {upper_method} {path}")
