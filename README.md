# bgeneral-mcp (Solo Consulta)

Servidor **MCP (`stdio`) de solo lectura** para Banca en Línea de Banco General (Panamá) (`zonasegura.bgeneral.com`).

Permite que asistentes de IA (Antigravity, Claude Desktop, Claude Code, Codex, Gemini CLI, etc.) respondan preguntas sobre tus cuentas, tarjetas, préstamos, pensión y transacciones programadas **sin poder realizar transferencias, pagos ni modificaciones**.

---

## Seguridad y modelo de solo lectura

- **Sin contraseñas guardadas:** `conectar_banco` abre Chrome para que inicies sesión manualmente (incluyendo 2FA o preguntas de seguridad).
- **Cookies solo en memoria:** Las cookies de sesión viven únicamente en memoria dentro de `httpx.AsyncClient`; nunca se escriben en disco ni se exponen al modelo.
- **Guard de 3 capas (`src/bgeneral_mcp/guard.py`):**
  1. Bloquea URLs absolutas, *path traversal* (`..`) y headers de mutación (`x-csrf-token`, `x-xsrf-token`, `p_auth`).
  2. Evalúa primero una *blocklist* de mutaciones (`/api/jsonws/invoke`, `/transfer`, `/pagos`, `/pay-card`, `/ach`, `/yappy/send`, etc.).
  3. Solo permite rutas exactas de consulta en `READ_ONLY_ENDPOINTS`.

---

## Requisitos previos

- [`uv`](https://docs.astral.sh/uv/) (gestiona automáticamente Python `>=3.15` y las dependencias).
- **Google Chrome** instalado (o ejecutar `uv run playwright install chromium` si prefieres usar el Chromium de Playwright).

---

## Instalación

Clona el repositorio (o descarga el `.zip` desde la sección **Releases**):

```bash
git clone https://github.com/NiLord/bgeneral-mcp.git
cd bgeneral-mcp
uv sync
```

*(Si no tienes Google Chrome instalado, ejecuta también `uv run playwright install chromium`).*

---

## Cómo conectarlo a tu agente / cliente MCP

Reemplaza `/ruta/a/bgeneral-mcp` por la ruta absoluta donde clonaste o descomprimiste el proyecto.

### 1. Antigravity

Agrega la entrada en `~/.gemini/config/mcp_config.json` dentro de `"mcpServers"`:

```json
{
  "mcpServers": {
    "bgeneral": {
      "command": "uv",
      "args": [
        "--directory",
        "/ruta/a/bgeneral-mcp",
        "run",
        "bgeneral-mcp"
      ]
    }
  }
}
```

*(También puedes apuntar `"command"` directamente a `/ruta/a/bgeneral-mcp/.venv/bin/bgeneral-mcp` sin `args` si quieres un arranque aún más rápido).*

### 2. Claude Desktop

Edita tu archivo de configuración:
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

Agrega dentro de `"mcpServers"`:

```json
{
  "mcpServers": {
    "bgeneral": {
      "command": "uv",
      "args": [
        "--directory",
        "/ruta/a/bgeneral-mcp",
        "run",
        "bgeneral-mcp"
      ]
    }
  }
}
```

Reinicia Claude Desktop para cargar el servidor.

### 3. Claude Code

Desde la carpeta del proyecto (o indicando la ruta):

```bash
claude mcp add bgeneral --scope user -- uv --directory /ruta/a/bgeneral-mcp run bgeneral-mcp
```

### 4. Codex / Gemini CLI / Otros clientes MCP (`stdio`)

Cualquier cliente compatible con MCP por `stdio` funciona con el mismo comando:

- **Command:** `uv`
- **Args:** `["--directory", "/ruta/a/bgeneral-mcp", "run", "bgeneral-mcp"]`

---

## Herramientas disponibles

### Sesión
- `conectar_banco`: Abre Chrome para iniciar sesión manualmente.
- `estado_sesion`: Verifica si la sesión en memoria sigue activa.
- `desconectar_banco`: Limpia la sesión de memoria inmediatamente.

### Cuentas, tarjetas, préstamos y pensión
- `obtener_productos`: Lista cuentas, tarjetas, préstamos y saldos.
- `obtener_proximas_transacciones`: Próximas transacciones del dashboard.
- `obtener_transacciones_programadas`, `obtener_historial_transaccion_programada`: Transacciones programadas a futuro e historial de ejecuciones.
- `obtener_ultimos_movimientos`: Últimos movimientos resumidos de una cuenta de ahorro.
- `obtener_estado_cuenta_ahorro`, `obtener_compras_en_transito`, `obtener_movimientos_ahorro`, `obtener_estado_mensual_ahorro`, `obtener_tarjetas_asociadas_ahorro`.
- `obtener_estado_tarjeta_credito`, `obtener_movimientos_tarjeta_credito`, `obtener_gastos_por_categoria_tarjeta`, `obtener_historial_cortes_tarjeta`.
- `obtener_estado_prestamo`, `obtener_pagos_prestamo`: Estado, saldos y desglose de pagos de préstamos/hipotecas.
- `obtener_estado_pension`, `obtener_estado_mensual_pension`: Fondo Pro-Futuro.

### Analítica multi-cuenta (hora de Panamá `UTC-5`)
- `buscar_transacciones`: Busca movimientos posteados en todas las cuentas y tarjetas (y compras en tránsito de cuentas de ahorro).
- `resumen_gastos_mensual`: Resumen consolidado de ingresos, gastos, neto, por cuenta y mayores egresos del mes.

---

## Limitaciones conocidas de la API web

- **Tarjetas de crédito — compras/pagos en tránsito:** La API web de Banco General expone los movimientos ya posteados del ciclo abierto actual (`obtener_movimientos_tarjeta_credito` con `month=0, year=0`), pero **no** expone el desglose individual por comercio de las transacciones que aún siguen en tránsito (solo sus montos totales en `obtener_estado_tarjeta_credito`).

---

## Pruebas

```bash
uv run python -m unittest discover -s tests -v
```
