"""Read-only MCP server for Banco General (zonasegura.bgeneral.com).

Security model:
- Human-in-the-loop login: `conectar_banco` opens Chrome for the user to log in
  manually (including any 2FA/security questions). No credentials are stored.
- Token isolation: Session cookies live strictly in memory inside `httpx.AsyncClient`
  and are never returned to the LLM or written to disk.
- 3-layer read-only guard (`guard.py`): Rejects absolute URLs/traversal, enforces
  a mutation blocklist (including `/api/jsonws/invoke`), enforces an exact
  allowlist of read endpoints, and never sends `x-csrf-token`.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time
from typing import Any, Literal

import httpx
from mcp.server.mcpserver import MCPServer
from playwright.async_api import async_playwright

from bgeneral_mcp.analytics import (
    build_monthly_summary,
    deduplicate_transactions,
    extract_accounts,
    filter_transactions,
    is_credit_card,
    is_saving_account,
    month_bounds,
    months_in_range,
    normalize_credit_card_movements,
    normalize_pending_transit,
    normalize_saving_movements,
)
from bgeneral_mcp.guard import ReadOnlyViolationError, assert_read_only

BASE_URL = "https://zonasegura.bgeneral.com"
LOGIN_URL = f"{BASE_URL}/web/guest/home"
DASHBOARD_REFERER = f"{BASE_URL}/group/guest/dashboard"
KEEP_ALIVE_INTERVAL_SECONDS = 600  # 10 minutes

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class BankSessionManager:
    """Manages an in-memory authenticated HTTP client and keep-alive for BG."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._created_at: float | None = None
        self._last_activity: float | None = None
        self._keepalive_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        return self._client is not None

    def status_summary(self) -> dict[str, Any]:
        if not self._client or self._created_at is None or self._last_activity is None:
            return {"connected": False, "message": "Sin sesión activa. Usa conectar_banco para iniciar sesión."}
        now = time.time()
        return {
            "connected": True,
            "session_age_seconds": int(now - self._created_at),
            "idle_seconds": int(now - self._last_activity),
        }

    def _stop_keepalive(self) -> None:
        if self._keepalive_task is not None and not self._keepalive_task.done():
            self._keepalive_task.cancel()
        self._keepalive_task = None

    async def _keepalive_loop(self) -> None:
        try:
            while self._client is not None:
                await asyncio.sleep(KEEP_ALIVE_INTERVAL_SECONDS)
                if self._client is None:
                    break
                res = await self.call_readonly("GET", "/o/api/dashboard/services/visibility")
                if isinstance(res, dict) and res.get("error") == "SESSION_EXPIRED":
                    break
        except asyncio.CancelledError:
            pass

    async def disconnect(self) -> None:
        self._stop_keepalive()
        async with self._lock:
            if self._client is not None:
                await self._client.aclose()
                self._client = None
            self._created_at = None
            self._last_activity = None

    async def login_interactive(self, timeout_seconds: int = 180) -> dict[str, Any]:
        """Open Chrome for manual user login and capture session cookies in memory."""
        await self.disconnect()

        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(channel="chrome", headless=False)
            except Exception:
                browser = await p.chromium.launch(headless=False)

            context = await browser.new_context(user_agent=USER_AGENT)
            page = await context.new_page()
            login_event = asyncio.Event()

            def on_response(response: Any) -> None:
                if "/o/api/dashboard/product" in response.url and response.status == 200:
                    login_event.set()

            page.on("response", on_response)

            try:
                await page.goto(LOGIN_URL, wait_until="domcontentloaded")
                await asyncio.wait_for(login_event.wait(), timeout=timeout_seconds)
                await asyncio.sleep(1.0)
                cookies = await context.cookies(BASE_URL)
            except asyncio.TimeoutError:
                await browser.close()
                return {
                    "connected": False,
                    "error": f"Tiempo agotado ({timeout_seconds}s) esperando que completes el login.",
                }
            except Exception as exc:
                await browser.close()
                return {
                    "connected": False,
                    "error": f"No se pudo completar el login: {type(exc).__name__}",
                }

            await browser.close()

        jar = httpx.Cookies()
        for cookie in cookies:
            jar.set(
                name=cookie["name"],
                value=cookie["value"],
                domain=cookie.get("domain") or "zonasegura.bgeneral.com",
                path=cookie.get("path") or "/",
            )

        async with self._lock:
            self._client = httpx.AsyncClient(
                base_url=BASE_URL,
                cookies=jar,
                headers={
                    "Accept": "application/json, text/plain, */*",
                    "User-Agent": USER_AGENT,
                    "Referer": DASHBOARD_REFERER,
                },
                timeout=30.0,
                follow_redirects=False,
            )
            now = time.time()
            self._created_at = now
            self._last_activity = now

        self._keepalive_task = asyncio.create_task(self._keepalive_loop())

        return {
            "connected": True,
            "message": "Sesión iniciada en memoria (solo consulta). Ya puedes preguntar sobre tus cuentas y movimientos.",
        }

    async def call_readonly(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
    ) -> Any:
        """Invoke a guarded read-only endpoint using the in-memory session."""
        try:
            assert_read_only(method, path)
        except ReadOnlyViolationError as exc:
            return {"error": "READ_ONLY_BLOCKED", "message": str(exc)}

        if self._client is None:
            return {"error": "NO_SESSION", "message": "No hay sesión activa. Ejecuta conectar_banco primero."}

        try:
            if method.upper() == "GET":
                response = await self._client.get(path)
            else:
                response = await self._client.post(path, json=json_body)
        except httpx.HTTPError as exc:
            return {"error": "NETWORK_ERROR", "message": f"Error de conexión con el banco: {type(exc).__name__}"}

        if response.status_code in {401, 403, 302}:
            await self.disconnect()
            return {
                "error": "SESSION_EXPIRED",
                "message": "Tu sesión bancaria expiró. Vuelve a ejecutar conectar_banco para iniciar sesión.",
            }

        content_type = response.headers.get("content-type", "").lower()
        if "json" not in content_type:
            if "html" in content_type and "login" in response.text.lower():
                await self.disconnect()
                return {
                    "error": "SESSION_EXPIRED",
                    "message": "Tu sesión bancaria expiró. Vuelve a ejecutar conectar_banco para iniciar sesión.",
                }

        if response.status_code >= 400:
            return {
                "error": "API_ERROR",
                "status": response.status_code,
                "message": f"El banco respondió con estado {response.status_code}.",
            }

        self._last_activity = time.time()
        try:
            return response.json()
        except Exception:
            return {"raw_text": response.text[:1000]}


session = BankSessionManager()

mcp = MCPServer(
    name="bgeneral-readonly",
    instructions=(
        "Servidor MCP de SOLO CONSULTA para Banca en Línea de Banco General (Panamá). "
        "Todas las fechas normalizadas están en hora de Panamá (UTC-5). "
        "Nunca solicita ni almacena contraseñas ni tokens en el contexto del modelo. "
        "Si no hay sesión activa o la sesión expiró, indica al usuario usar conectar_banco.\n\n"
        "LIMITACIONES CONOCIDAS DE LA API DE BANCO GENERAL:\n"
        "- Cuentas de ahorro/depósito: sí tienen desglose individual de compras en tránsito "
        "mediante `obtener_compras_en_transito`.\n"
        "- Tarjetas de crédito: `obtener_movimientos_tarjeta_credito` (por defecto `month=0, year=0`) "
        "y `buscar_transacciones` SÍ devuelven los movimientos ya posteados del ciclo abierto "
        "posterior al último corte. Lo único que la API web del banco NO expone en detalle son "
        "las compras y pagos que siguen **en tránsito / en proceso**; de esos solo expone los "
        "montos totales en `obtener_estado_tarjeta_credito` "
        "(`realtime_balance.transitDebitBalance` / `transitCreditBalance`). Cuando el usuario "
        "pregunte por compras en tránsito de una tarjeta, informa el monto total en tránsito y "
        "aclara que el detalle por comercio mientras siga en tránsito solo puede verse en la app móvil o banca en línea."
    ),
)


@mcp.tool()
async def conectar_banco(timeout_seconds: int = 180) -> dict[str, Any]:
    """Abre Chrome para que el usuario inicie sesión manualmente en Banco General.

    Las cookies de sesión se guardan únicamente en memoria (con keep-alive cada 10 min)
    y nunca se almacenan en disco ni se exponen al modelo.
    """
    return await session.login_interactive(timeout_seconds=timeout_seconds)


@mcp.tool()
async def desconectar_banco() -> dict[str, Any]:
    """Cierra y limpia inmediatamente la sesión bancaria en memoria."""
    await session.disconnect()
    return {"connected": False, "message": "Sesión cerrada y limpiada de memoria."}


@mcp.tool()
async def estado_sesion() -> dict[str, Any]:
    """Verifica si hay una sesión bancaria activa en memoria y si sigue vigente."""
    status = session.status_summary()
    if not status["connected"]:
        return status
    probe = await session.call_readonly("GET", "/o/api/dashboard/services/visibility")
    if isinstance(probe, dict) and probe.get("error") == "SESSION_EXPIRED":
        return {"connected": False, "message": probe["message"]}
    return {**session.status_summary(), "valid": True}


@mcp.tool()
async def obtener_productos() -> Any:
    """Obtiene el resumen de todos los productos del usuario (cuentas, tarjetas, préstamos, pensión) con saldos e IDs."""
    return await session.call_readonly("GET", "/o/api/dashboard/product")


@mcp.tool()
async def obtener_proximas_transacciones() -> Any:
    """Obtiene las próximas transacciones o pagos recurrentes programados."""
    return await session.call_readonly("GET", "/o/api/dashboard/next-transactions/init")


@mcp.tool()
async def obtener_ultimos_movimientos(product_id: int) -> Any:
    """Obtiene los últimos movimientos resumidos de una cuenta de ahorro/depósito por su product_id.

    Nota: Este endpoint del dashboard no soporta tarjetas de crédito (devuelve 400);
    para tarjetas usa `obtener_movimientos_tarjeta_credito`.
    """
    res = await session.call_readonly("POST", f"/o/api/dashboard/last-movements/{product_id}")
    if isinstance(res, dict) and res.get("status") == 400:
        return {
            "error": "UNSUPPORTED_PRODUCT",
            "status": 400,
            "message": (
                "El endpoint de últimos movimientos del dashboard no soporta este product_id "
                "(por ejemplo, tarjetas de crédito). Usa `obtener_movimientos_tarjeta_credito`."
            ),
        }
    return res


@mcp.tool()
async def obtener_estado_cuenta_ahorro(product_id: int) -> Any:
    """Obtiene el detalle de saldo (disponible, bloqueado, en tránsito, créditos/débitos) de una cuenta de ahorro."""
    return await session.call_readonly("GET", f"/o/api/product-info/saving-account/state/{product_id}")


@mcp.tool()
async def obtener_compras_en_transito(product_id: int) -> Any:
    """Obtiene las compras en proceso/tránsito de una cuenta de ahorro (ya descontadas del disponible pero aún no posteadas).

    Solo aplica a cuentas de ahorro/depósito. Si se llama con una tarjeta de crédito u otro producto,
    devuelve `UNSUPPORTED_PRODUCT` indicando que la API no expone el desglose por comercio para tarjetas.
    """
    raw_products = await session.call_readonly("GET", "/o/api/dashboard/product")
    if isinstance(raw_products, dict) and raw_products.get("error"):
        return raw_products

    accounts = extract_accounts(raw_products)
    matched = next((a for a in accounts if str(a.get("portal_id")) == str(product_id)), None)
    if matched is not None and not is_saving_account(matched):
        return {
            "error": "UNSUPPORTED_PRODUCT",
            "product_id": product_id,
            "product_type": matched.get("product_type"),
            "message": (
                "Las compras en tránsito detalladas solo están disponibles para cuentas de ahorro. "
                "Para tarjetas de crédito la API del banco no expone el desglose individual; "
                "consulta el monto total en tránsito con obtener_estado_tarjeta_credito."
            ),
        }

    return await session.call_readonly("GET", f"/o/api/product-info/saving-account/trx-transit/{product_id}")


@mcp.tool()
async def obtener_movimientos_ahorro(
    product_id: int,
    init_date: str | None = None,
    end_date: str | None = None,
    page: int = 1,
    order: str = "DESC",
) -> Any:
    """Obtiene los movimientos de una cuenta de ahorro (opcionalmente filtrados por init_date y end_date en YYYY-MM-DD)."""
    if init_date and end_date:
        return await session.call_readonly(
            "POST",
            "/o/api/product-info/saving-account/find",
            json_body={
                "productId": str(product_id),
                "seqNumber": 0,
                "productType": None,
                "initDate": init_date,
                "endDate": end_date,
                "page": page,
                "order": order,
                "countableBalance": 0,
            },
        )
    return await session.call_readonly("GET", f"/o/api/product-info/saving-account/movement/{product_id}")


@mcp.tool()
async def obtener_estado_mensual_ahorro(product_id: int, month: int, year: int) -> Any:
    """Obtiene el estado de cuenta mensual (totales y movimientos) de una cuenta de ahorro."""
    return await session.call_readonly(
        "POST",
        "/o/api/product-info/saving-account/statement-account",
        json_body={
            "productId": str(product_id),
            "productType": None,
            "month": month,
            "year": year,
        },
    )


@mcp.tool()
async def obtener_tarjetas_asociadas_ahorro(product_id: int) -> Any:
    """Obtiene las tarjetas de débito asociadas a una cuenta de ahorro."""
    return await session.call_readonly("GET", f"/o/api/product-info/saving-account/associated-account-card/{product_id}")


@mcp.tool()
async def obtener_estado_tarjeta_credito(product_id: int) -> dict[str, Any]:
    """Obtiene el estado del producto y el saldo en tiempo real de una tarjeta de crédito.

    Devuelve dos bloques distintos porque el banco los expone en endpoints separados:
    - `statement_state` (`credit-card/state`): estado sincronizado al último corte (`lastSyncDate` / `lastStatementBankDate`).
    - `realtime_balance` (`credit-card/card-balance`): saldo en tiempo real, incluyendo débitos/créditos en tránsito recientes.
    """
    state = await session.call_readonly("POST", "/o/api/product-info/credit-card/state", json_body=product_id)
    if isinstance(state, dict) and state.get("error"):
        return state
    balance = await session.call_readonly("POST", "/o/api/product-info/credit-card/card-balance", json_body=product_id)
    return {
        "statement_state": state,
        "realtime_balance": balance,
        "limitations": (
            "La API de Banco General solo expone los montos totales en tránsito "
            "(transitDebitBalance / transitCreditBalance), no el listado individual de comercios "
            "que aún siguen en tránsito. Para los movimientos ya posteados del ciclo abierto "
            "actual (posteriores al último corte), usa `obtener_movimientos_tarjeta_credito` con `month=0, year=0`."
        ),
        "note": (
            "`realtime_balance` refleja el saldo disponible y montos en tránsito en tiempo real; "
            "`statement_state` refleja la foto al último corte/sincronización."
        ),
    }


@mcp.tool()
async def obtener_movimientos_tarjeta_credito(product_id: int, month: int = 0, year: int = 0) -> Any:
    """Obtiene los movimientos ya posteados de una tarjeta de crédito.

    - Con `month=0, year=0` (por defecto): devuelve los movimientos posteados del **ciclo abierto actual**
      (posteriores al último corte).
    - Con `month` (1-12) y `year`: devuelve los movimientos del estado de cuenta cerrado de ese período.

    No incluye compras/pagos que aún sigan en tránsito (sin postear).
    """
    res = await session.call_readonly(
        "POST",
        "/o/api/product-info/credit-card/find",
        json_body={
            "productId": str(product_id),
            "month": month,
            "year": year,
        },
    )
    if isinstance(res, dict) and res.get("status") == 400:
        return {
            "error": "NO_STATEMENT_FOR_PERIOD",
            "status": 400,
            "message": (
                f"No hay estado de cuenta cerrado disponible para {year}-{month:02d}. "
                "Para el ciclo abierto actual (posterior al último corte), llama con `month=0, year=0`."
            ),
        }
    return res


@mcp.tool()
async def obtener_gastos_por_categoria_tarjeta(
    product_id: int,
    month: int,
    year: int,
    pos_number: int = 0,
) -> Any:
    """Obtiene el resumen de gastos agrupados por categoría de una tarjeta de crédito en un mes y año."""
    return await session.call_readonly(
        "POST",
        "/o/api/product-info/credit-card/credit-card-categories-totals",
        json_body={
            "productId": str(product_id),
            "posNumber": pos_number,
            "id": None,
            "month": month,
            "year": year,
        },
    )


@mcp.tool()
async def obtener_historial_cortes_tarjeta(product_id: int) -> Any:
    """Obtiene el historial de fechas de corte, pago y saldos de una tarjeta de crédito."""
    return await session.call_readonly("GET", f"/o/api/product-info/credit-card/credit-card-statement-history/{product_id}")


@mcp.tool()
async def obtener_estado_pension(product_id: int) -> Any:
    """Obtiene el saldo y estado general del fondo de pensión Pro-Futuro."""
    return await session.call_readonly("GET", f"/o/api/product-info/profuture/state/{product_id}")


@mcp.tool()
async def obtener_estado_mensual_pension(product_id: int, month: int, year: int) -> Any:
    """Obtiene el estado mensual del fondo de pensión Pro-Futuro."""
    return await session.call_readonly(
        "POST",
        "/o/api/product-info/profuture/statement/",
        json_body={"productId": str(product_id), "month": month, "year": year},
    )


@mcp.tool()
async def obtener_estado_prestamo(product_id: int) -> dict[str, Any]:
    """Obtiene el estado, saldos (capital, cuota actual, mora, total) y detalle de un préstamo o hipoteca."""
    state = await session.call_readonly("GET", f"/o/api/product-info/loan/state/{product_id}")
    if isinstance(state, dict) and state.get("error"):
        return state
    detail = await session.call_readonly("GET", f"/o/api/product-info/loan/{product_id}")
    return {"state": state, "detail": detail}


@mcp.tool()
async def obtener_pagos_prestamo(product_id: int, last_record: int = 0) -> Any:
    """Obtiene el historial de pagos realizados a un préstamo o hipoteca (capital, interés, FECI, seguro, mora).

    - Con `last_record=0` (por defecto): devuelve los primeros pagos (`initial-payments`).
    - Con `last_record > 0` (ej. `10`, `20`): pagina registros adicionales (`see-more`).
    """
    if last_record > 0:
        return await session.call_readonly("GET", f"/o/api/product-info/loan/see-more/{product_id}/{last_record}")
    return await session.call_readonly("GET", f"/o/api/product-info/loan/initial-payments/{product_id}")


@mcp.tool()
async def obtener_transacciones_programadas() -> Any:
    """Obtiene todas las transacciones programadas/recurrentes a futuro (monto, frecuencia, cuenta origen, destino y estado)."""
    return await session.call_readonly("GET", "/o/api/transaction/scheduled/state")


@mcp.tool()
async def obtener_historial_transaccion_programada(scheduled_id: int) -> Any:
    """Obtiene el historial de ejecuciones pasadas de una transacción programada por su `id`."""
    return await session.call_readonly("GET", f"/o/api/transaction/scheduled/{scheduled_id}/history")


async def _collect_all_transactions(
    init_date: str,
    end_date: str,
    *,
    include_pending: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Gather and normalize transactions across all savings accounts and credit cards."""
    raw_products = await session.call_readonly("GET", "/o/api/dashboard/product")
    if isinstance(raw_products, dict) and raw_products.get("error"):
        return [], [], [raw_products.get("message") or str(raw_products.get("error"))]

    accounts = extract_accounts(raw_products)
    posted: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    errors: list[str] = []
    classified_count = 0

    for acc in accounts:
        pid = acc.get("portal_id")
        if pid is None:
            continue

        if is_saving_account(acc):
            classified_count += 1
            raw_sav = await session.call_readonly(
                "POST",
                "/o/api/product-info/saving-account/find",
                json_body={
                    "productId": str(pid),
                    "seqNumber": 0,
                    "productType": None,
                    "initDate": init_date,
                    "endDate": end_date,
                    "page": 1,
                    "order": "DESC",
                    "countableBalance": 0,
                },
            )
            if isinstance(raw_sav, dict) and raw_sav.get("error"):
                errors.append(f"{acc.get('name')}: {raw_sav.get('message')}")
            else:
                posted.extend(normalize_saving_movements(raw_sav, acc))

            if include_pending:
                raw_transit = await session.call_readonly(
                    "GET",
                    f"/o/api/product-info/saving-account/trx-transit/{pid}",
                )
                if not (isinstance(raw_transit, dict) and raw_transit.get("error")):
                    pending.extend(normalize_pending_transit(raw_transit, acc))

        elif is_credit_card(acc):
            classified_count += 1
            periods: list[tuple[int, int]] = [(0, 0), *months_in_range(init_date, end_date)]
            for month, year in periods:
                raw_cc = await session.call_readonly(
                    "POST",
                    "/o/api/product-info/credit-card/find",
                    json_body={"productId": str(pid), "month": month, "year": year},
                )
                if isinstance(raw_cc, dict) and raw_cc.get("error"):
                    # Closed-statement queries for an open/future month return 400;
                    # ignore that when we also query the open cycle (0, 0).
                    if month != 0 and raw_cc.get("status") == 400:
                        continue
                    errors.append(f"{acc.get('name')} (pid={pid}) {year}-{month:02d}: {raw_cc.get('message')}")
                else:
                    posted.extend(normalize_credit_card_movements(raw_cc, acc))

    if accounts and classified_count == 0:
        sample = [
            {"name": a.get("name"), "product_type": a.get("product_type"), "type_code": a.get("type_code")}
            for a in accounts
        ]
        errors.append(f"No se pudo clasificar ningún producto en ahorros o tarjetas: {sample}")

    return deduplicate_transactions(posted), pending, errors


@mcp.tool()
async def buscar_transacciones(
    init_date: str,
    end_date: str,
    query: str | None = None,
    min_amount: float | None = None,
    max_amount: float | None = None,
    direction: str | None = None,
    include_pending: bool = True,
) -> dict[str, Any]:
    """Busca transacciones en TODAS las cuentas de ahorro y tarjetas de crédito a la vez.

    - `init_date` y `end_date`: formato `YYYY-MM-DD` (hora de Panamá UTC-5).
    - `query`: texto a buscar en descripción, categoría o nombre de cuenta.
    - `direction`: `'debit'` (gastos/salidas) o `'credit'` (ingresos/abonos).
    - `include_pending`: incluye compras en tránsito **únicamente de cuentas de ahorro** en `pending`
      (las tarjetas de crédito no exponen su desglose en tránsito vía API, solo su monto total en `obtener_estado_tarjeta_credito`).
    """
    posted, pending, errors = await _collect_all_transactions(
        init_date,
        end_date,
        include_pending=include_pending,
    )
    matched_posted = filter_transactions(
        posted,
        init_date=init_date,
        end_date=end_date,
        query=query,
        min_amount=min_amount,
        max_amount=max_amount,
        direction=direction,
    )
    matched_pending = filter_transactions(
        pending,
        query=query,
        min_amount=min_amount,
        max_amount=max_amount,
        direction=direction,
    )
    result: dict[str, Any] = {
        "timezone": "America/Panama (UTC-5)",
        "range": {"init_date": init_date, "end_date": end_date},
        "posted_count": len(matched_posted),
        "posted": matched_posted,
        "pending_count": len(matched_pending),
        "pending": matched_pending,
        "errors": errors,
    }
    if include_pending:
        result["scope_note"] = (
            "`pending` solo incluye compras en tránsito de cuentas de ahorro; las tarjetas de crédito "
            "no exponen su desglose individual en tránsito vía API (solo su monto total en `obtener_estado_tarjeta_credito`)."
        )
    return result


@mcp.tool()
async def resumen_gastos_mensual(month: int, year: int) -> dict[str, Any]:
    """Genera un resumen mensual consolidado (ingresos, gastos, neto, por cuenta, top gastos y compras en tránsito).

    Convierte fechas a hora de Panamá (UTC-5) y separa las compras en tránsito para evitar doble conteo.
    """
    init_date, end_date = month_bounds(month, year)
    posted, pending, errors = await _collect_all_transactions(
        init_date,
        end_date,
        include_pending=True,
    )
    posted_in_month = filter_transactions(posted, init_date=init_date, end_date=end_date)
    return build_monthly_summary(
        posted_in_month,
        pending,
        month=month,
        year=year,
        errors=errors,
    )


ALLOWED_HTTP_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="bgeneral-mcp",
        description="Servidor MCP de solo consulta para Banco General (Panamá).",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default=os.environ.get("BGENERAL_TRANSPORT", "stdio"),
        help="Transporte MCP (default: stdio o env BGENERAL_TRANSPORT).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("BGENERAL_HOST", "127.0.0.1"),
        help="Host para streamable-http (solo loopback: 127.0.0.1, localhost, ::1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("BGENERAL_PORT", "8765")),
        help="Puerto TCP para streamable-http (default: 8765).",
    )
    parser.add_argument(
        "--path",
        default=os.environ.get("BGENERAL_HTTP_PATH", "/mcp"),
        help="Ruta HTTP para streamable-http (default: /mcp).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_cli_args(argv)
    transport: Literal["stdio", "streamable-http"] = args.transport
    if transport == "streamable-http":
        if args.host not in ALLOWED_HTTP_HOSTS:
            raise ValueError(
                f"Host no permitido '{args.host}'. Por seguridad, streamable-http solo permite loopback "
                f"({', '.join(sorted(ALLOWED_HTTP_HOSTS))})."
            )
        mcp.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            streamable_http_path=args.path,
        )
        return
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
