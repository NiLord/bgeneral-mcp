"""Unit tests for the 3-layer read-only guard and Panama UTC-5 analytics."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from bgeneral_mcp.analytics import (
    PANAMA_TZ,
    build_monthly_summary,
    deduplicate_transactions,
    epoch_ms_to_panama,
    extract_accounts,
    filter_transactions,
    is_credit_card,
    is_saving_account,
    months_in_range,
    normalize_pending_transit,
)
from bgeneral_mcp.guard import ReadOnlyViolationError, assert_read_only


class TestReadOnlyGuard(unittest.TestCase):
    def test_allows_known_read_routes(self) -> None:
        self.assertEqual(assert_read_only("GET", "/o/api/dashboard/product").name, "dashboard_products")
        self.assertEqual(
            assert_read_only("POST", "/o/api/product-info/saving-account/find").name,
            "saving_movements_find",
        )
        self.assertEqual(
            assert_read_only("GET", "/o/api/product-info/saving-account/trx-transit/2").name,
            "saving_transit",
        )
        self.assertEqual(
            assert_read_only("GET", "/o/api/product-info/profuture/state/1").name,
            "profuture_state",
        )

    def test_blocks_mutations_and_rpc(self) -> None:
        blocked = [
            ("POST", "/api/jsonws/invoke"),
            ("POST", "/o/api/transfer/execute"),
            ("POST", "/o/api/cuentas-propias/transfer"),
            ("POST", "/o/api/pagos/servicios"),
            ("POST", "/o/api/credit-card/pay-card/4"),
            ("POST", "/o/api/yappy/send"),
            ("POST", "/o/api/ach/send"),
            ("GET", "/o/api/unknown/endpoint"),
            ("POST", "/o/api/dashboard/product"),  # wrong verb
        ]
        for method, path in blocked:
            with self.subTest(method=method, path=path):
                with self.assertRaises(ReadOnlyViolationError):
                    assert_read_only(method, path)

    def test_blocks_absolute_urls_traversal_and_csrf(self) -> None:
        with self.assertRaises(ReadOnlyViolationError):
            assert_read_only("GET", "https://evil.example.com/o/api/dashboard/product")
        with self.assertRaises(ReadOnlyViolationError):
            assert_read_only("GET", "/o/api/dashboard/../transfer")
        with self.assertRaises(ReadOnlyViolationError):
            assert_read_only("GET", "/o/api/dashboard/product", headers={"x-csrf-token": "abc"})


class TestAnalyticsAndTimezone(unittest.TestCase):
    def test_epoch_converts_to_panama_utc_minus_5(self) -> None:
        # 2026-12-02T03:30:00Z is 2026-12-01T22:30:00-05:00 in Panama.
        epoch_ms = int(datetime(2026, 12, 2, 3, 30, 0, tzinfo=timezone.utc).timestamp() * 1000)
        date_str, iso_str = epoch_ms_to_panama(epoch_ms)
        self.assertEqual(date_str, "2026-12-01")
        self.assertIn("-05:00", iso_str or "")

    def test_dedup_and_monthly_summary_excludes_pending_from_totals(self) -> None:
        posted = deduplicate_transactions(
            [
                {
                    "id": "1",
                    "source": "credit_card",
                    "posted": True,
                    "account_name": "Visa",
                    "masked_number": "****1234",
                    "portal_id": 4,
                    "date": "2026-12-10",
                    "timestamp": "2026-12-10T12:00:00-05:00",
                    "direction": "debit",
                    "amount": 50.0,
                    "description": "SUPER 99",
                },
                {
                    "id": "1",
                    "source": "credit_card",
                    "posted": True,
                    "account_name": "Visa",
                    "masked_number": "****1234",
                    "portal_id": 4,
                    "date": "2026-12-10",
                    "timestamp": "2026-12-10T12:00:00-05:00",
                    "direction": "debit",
                    "amount": 50.0,
                    "description": "SUPER 99",
                },
                {
                    "id": "2",
                    "source": "savings",
                    "posted": True,
                    "account_name": "Ahorros",
                    "masked_number": "****5678",
                    "portal_id": 2,
                    "date": "2026-12-15",
                    "timestamp": "2026-12-15T09:00:00-05:00",
                    "direction": "credit",
                    "amount": 200.0,
                    "description": "PLANILLA",
                },
            ]
        )
        pending = normalize_pending_transit(
            [{"id": "p1", "amount": 25.0, "description": "UBER", "transactionDate": 1797792000000}],
            {"name": "Ahorros", "masked_number": "****5678", "portal_id": 2},
        )
        summary = build_monthly_summary(posted, pending, month=12, year=2026, errors=[])
        self.assertEqual(summary["total_spending"], 50.0)
        self.assertEqual(summary["total_income"], 200.0)
        self.assertEqual(summary["net"], 150.0)
        self.assertEqual(summary["pending_not_counted"]["total"], 25.0)
        self.assertEqual(len(filter_transactions(posted, query="super")), 1)

    def test_account_classification_and_months_clamp(self) -> None:
        deposit = {"name": "Cuenta de Ahorros", "product_type": "product-deposit-account", "type_code": 4}
        card = {"name": "VISA CONNECTMILES SIGNATURE", "product_type": "product-credit-card-account", "type_code": 43}
        self.assertTrue(is_saving_account(deposit))
        self.assertFalse(is_credit_card(deposit))
        self.assertTrue(is_credit_card(card))
        self.assertFalse(is_saving_account(card))

        now = datetime(2026, 12, 20, 14, 0, 0, tzinfo=PANAMA_TZ)
        self.assertEqual(months_in_range("2026-12-01", "2026-12-20", now=now), [(12, 2026)])

    def test_extract_accounts_reads_product_sort_id(self) -> None:
        raw = [
            {
                "name": "Cuentas",
                "type": "SAVINGS",
                "sortId": 1,
                "products": [
                    {
                        "name": "Ahorros",
                        "sortId": 2,
                        "accounts": [
                            {"name": "Cuenta Ahorro", "productType": "product-deposit-account", "type": 4}
                        ],
                    }
                ],
            },
            {
                "name": "Tarjetas",
                "type": "CREDIT_CARD",
                "sortId": 2,
                "products": [
                    {
                        "name": "VISA",
                        "sortId": 4,
                        "accounts": [
                            {"name": "VISA CONNECTMILES", "productType": "product-credit-card-account", "type": 43}
                        ],
                    }
                ],
            },
        ]
        accounts = extract_accounts(raw)
        self.assertEqual([a["portal_id"] for a in accounts], [2, 4])
        self.assertTrue(is_saving_account(accounts[0]))
        self.assertTrue(is_credit_card(accounts[1]))


if __name__ == "__main__":
    unittest.main()
