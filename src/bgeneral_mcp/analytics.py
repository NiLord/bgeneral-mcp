"""Panama (UTC-5) date normalization and cross-account analytics helpers."""

from __future__ import annotations

from calendar import monthrange
from datetime import datetime, timedelta, timezone
from typing import Any

PANAMA_TZ = timezone(timedelta(hours=-5), name="America/Panama")


def epoch_ms_to_panama(epoch_ms: int | float | None) -> tuple[str | None, str | None]:
    """Convert epoch milliseconds (or seconds) to Panama local `(date_str, iso_str)`."""
    if epoch_ms is None:
        return None, None
    ts = float(epoch_ms)
    if ts > 1e12:
        ts /= 1000.0
    dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(PANAMA_TZ)
    return dt.strftime("%Y-%m-%d"), dt.isoformat()


def extract_accounts(dashboard_products: Any) -> list[dict[str, Any]]:
    """Flatten Banco General `/o/api/dashboard/product` groups into account records."""
    if not isinstance(dashboard_products, list):
        return []

    accounts: list[dict[str, Any]] = []
    for group in dashboard_products:
        if not isinstance(group, dict):
            continue
        group_type = group.get("type") or group.get("name") or ""
        for product in group.get("products") or []:
            if not isinstance(product, dict):
                continue
            for acc in product.get("accounts") or []:
                if not isinstance(acc, dict):
                    continue
                raw_pid = next(
                    (
                        val
                        for val in (
                            acc.get("portalId"),
                            acc.get("sequence"),
                            acc.get("productId"),
                            product.get("portalId"),
                            product.get("productId"),
                            acc.get("sortId"),
                            product.get("sortId"),
                            acc.get("id"),
                            product.get("id"),
                        )
                        if val is not None
                    ),
                    None,
                )
                accounts.append(
                    {
                        "portal_id": raw_pid,
                        "number": acc.get("number"),
                        "masked_number": acc.get("maskedNumber"),
                        "name": acc.get("name") or product.get("name") or "",
                        "product_type": acc.get("productType") or group_type,
                        "group_type": group_type,
                        "type_code": acc.get("type"),
                        "current_balance": acc.get("currentBalance"),
                        "available_balance": acc.get("availableBalance"),
                    }
                )
    return accounts


def is_saving_account(acc: dict[str, Any]) -> bool:
    ptype = f"{acc.get('product_type') or ''} {acc.get('group_type') or ''} {acc.get('name') or ''}".lower()
    if any(tok in ptype for tok in ("credit", "tarjeta")):
        return False
    type_code = acc.get("type_code")
    return (
        any(tok in ptype for tok in ("deposit", "saving", "ahorro", "checking", "corriente", "cta", "cuenta"))
        or type_code in {1, 2, 4}
    )


def is_credit_card(acc: dict[str, Any]) -> bool:
    ptype = f"{acc.get('product_type') or ''} {acc.get('group_type') or ''} {acc.get('name') or ''}".lower()
    type_code = acc.get("type_code")
    return (
        any(tok in ptype for tok in ("credit", "tarjeta", "visa", "mastercard"))
        or type_code in {43}
    )


def normalize_saving_movements(raw: Any, account: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize saving-account movements (from `movement/{id}` or `find`)."""
    items = raw.get("productMovements") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []

    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        date_str, iso_str = epoch_ms_to_panama(item.get("dateMovement"))
        nature = str(item.get("natureMovement") or "").upper()
        # 'D' = debit (outflow), 'C' = credit (inflow)
        direction = "debit" if nature.startswith("D") else "credit" if nature.startswith("C") else "unknown"
        amount = float(item.get("amountMovement") or 0.0)
        normalized.append(
            {
                "id": str(item.get("id") or ""),
                "source": "savings",
                "posted": True,
                "account_name": account.get("name"),
                "masked_number": account.get("masked_number"),
                "portal_id": account.get("portal_id"),
                "date": date_str,
                "timestamp": iso_str,
                "direction": direction,
                "amount": abs(amount),
                "description": (item.get("description") or "").strip(),
                "category": (item.get("typeMovement") or {}).get("description")
                if isinstance(item.get("typeMovement"), dict)
                else None,
            }
        )
    return normalized


def normalize_pending_transit(raw: Any, account: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize `trx-transit` pending purchases without mixing them into posted totals."""
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        items = raw.get("transactions") or raw.get("trxTransit") or raw.get("movements") or []
    else:
        return []

    if not isinstance(items, list):
        return []

    pending: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_date = item.get("transactionDate") or item.get("dateMovement") or item.get("date")
        date_str, iso_str = epoch_ms_to_panama(raw_date)
        amount = float(item.get("amount") or item.get("amountMovement") or 0.0)
        pending.append(
            {
                "id": str(item.get("id") or item.get("reference") or ""),
                "source": "pending",
                "posted": False,
                "account_name": account.get("name"),
                "masked_number": account.get("masked_number"),
                "portal_id": account.get("portal_id"),
                "date": date_str,
                "timestamp": iso_str,
                "direction": "debit",
                "amount": abs(amount),
                "description": (item.get("description") or item.get("merchant") or "").strip(),
                "category": None,
            }
        )
    return pending


def normalize_credit_card_movements(raw: Any, account: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize `/o/api/product-info/credit-card/find` response."""
    if not isinstance(raw, dict):
        return []

    groups = raw.get("associatedCreditCardMovement") or []
    if not isinstance(groups, list):
        return []

    normalized: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        card_info = group.get("card") or {}
        id_card = card_info.get("idCard") or {}
        card_mask = id_card.get("maskCardNumber") or account.get("masked_number")

        # BG credit card movements may be under `movements`, `creditCardMovements`, etc.
        movements = (
            group.get("movements")
            or group.get("creditCardMovements")
            or group.get("movement")
            or []
        )
        if not isinstance(movements, list):
            continue

        for item in movements:
            if not isinstance(item, dict):
                continue
            raw_date = item.get("transactionDate") or item.get("dateMovement") or item.get("date")
            date_str, iso_str = epoch_ms_to_panama(raw_date)
            nature = str(item.get("natureMovement") or item.get("movementSign") or "").upper()
            raw_amount = float(item.get("amount") or item.get("amountMovement") or 0.0)
            if nature.startswith("C") or nature == "+":
                direction = "credit"
            elif nature.startswith("D") or nature == "-":
                direction = "debit"
            else:
                direction = "credit" if raw_amount < 0 else "debit"

            normalized.append(
                {
                    "id": str(item.get("id") or item.get("referenceNumber") or ""),
                    "source": "credit_card",
                    "posted": True,
                    "account_name": account.get("name"),
                    "masked_number": card_mask,
                    "portal_id": account.get("portal_id"),
                    "date": date_str,
                    "timestamp": iso_str,
                    "direction": direction,
                    "amount": abs(raw_amount),
                    "description": (item.get("description") or item.get("commerce") or "").strip(),
                    "category": item.get("category")
                    if isinstance(item.get("category"), str)
                    else (item.get("category") or {}).get("description")
                    if isinstance(item.get("category"), dict)
                    else None,
                }
            )
    return normalized


def deduplicate_transactions(transactions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove duplicate transactions caused by overlapping credit card statement periods."""
    seen: set[tuple[Any, ...]] = set()
    deduped: list[dict[str, Any]] = []
    for tx in transactions:
        key = (
            tx.get("source"),
            tx.get("portal_id"),
            tx.get("id"),
            tx.get("date"),
            tx.get("amount"),
            tx.get("description"),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(tx)
    return deduped


def filter_transactions(
    transactions: list[dict[str, Any]],
    *,
    init_date: str | None = None,
    end_date: str | None = None,
    query: str | None = None,
    min_amount: float | None = None,
    max_amount: float | None = None,
    direction: str | None = None,
) -> list[dict[str, Any]]:
    """Filter normalized transactions by Panama date, text, amount, and direction."""
    q_lower = query.lower().strip() if query else None
    results: list[dict[str, Any]] = []
    for tx in transactions:
        tx_date = tx.get("date")
        if init_date and tx_date and tx_date < init_date:
            continue
        if end_date and tx_date and tx_date > end_date:
            continue
        amount = float(tx.get("amount") or 0.0)
        if min_amount is not None and amount < min_amount:
            continue
        if max_amount is not None and amount > max_amount:
            continue
        if direction and tx.get("direction") != direction:
            continue
        if q_lower:
            haystack = f"{tx.get('description') or ''} {tx.get('category') or ''} {tx.get('account_name') or ''}".lower()
            if q_lower not in haystack:
                continue
        results.append(tx)

    results.sort(key=lambda item: item.get("timestamp") or item.get("date") or "", reverse=True)
    return results


def month_bounds(month: int, year: int) -> tuple[str, str]:
    """Return `(YYYY-MM-01, YYYY-MM-DD)` for the given month and year."""
    last_day = monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last_day:02d}"


def months_in_range(
    init_date: str,
    end_date: str,
    *,
    now: datetime | None = None,
) -> list[tuple[int, int]]:
    """Return `(month, year)` pairs covering `init_date..end_date`, clamped to current Panama month."""
    fy, fm = map(int, init_date.split("-")[:2])
    ty, tm = map(int, end_date.split("-")[:2])

    current_pa = (now or datetime.now(PANAMA_TZ)).astimezone(PANAMA_TZ)
    max_ym = current_pa.year * 12 + current_pa.month

    # Include one extra statement period only if it does not exceed the current month
    # (Banco General returns HTTP 400 for future statement periods).
    end_ym = min((ty * 12 + tm) + 1, max_ym)

    pairs: list[tuple[int, int]] = []
    y, m = fy, fm
    while (y * 12 + m) <= end_ym:
        pairs.append((m, y))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return pairs


def build_monthly_summary(
    posted: list[dict[str, Any]],
    pending: list[dict[str, Any]],
    *,
    month: int,
    year: int,
    errors: list[str],
) -> dict[str, Any]:
    """Compute monthly income, spending, net, per-account totals, and pending charges."""
    total_income = 0.0
    total_spending = 0.0
    by_account: dict[str, dict[str, Any]] = {}
    debits: list[dict[str, Any]] = []

    for tx in posted:
        amt = float(tx.get("amount") or 0.0)
        acc_key = f"{tx.get('account_name') or 'Cuenta'} ({tx.get('masked_number') or ''})".strip()
        bucket = by_account.setdefault(acc_key, {"income": 0.0, "spending": 0.0, "count": 0})
        bucket["count"] += 1
        if tx.get("direction") == "credit":
            total_income += amt
            bucket["income"] = round(bucket["income"] + amt, 2)
        elif tx.get("direction") == "debit":
            total_spending += amt
            bucket["spending"] = round(bucket["spending"] + amt, 2)
            debits.append(tx)

    debits.sort(key=lambda item: float(item.get("amount") or 0.0), reverse=True)
    pending_total = round(sum(float(p.get("amount") or 0.0) for p in pending), 2)

    return {
        "period": f"{year:04d}-{month:02d}",
        "timezone": "America/Panama (UTC-5)",
        "total_income": round(total_income, 2),
        "total_spending": round(total_spending, 2),
        "net": round(total_income - total_spending, 2),
        "posted_count": len(posted),
        "by_account": by_account,
        "top_expenses": debits[:10],
        "pending_not_counted": {
            "count": len(pending),
            "total": pending_total,
            "items": pending,
            "note": "Las compras en tránsito ya salieron del saldo disponible pero aún no postean; no se suman a total_spending para evitar doble conteo.",
        },
        "errors": errors,
    }
