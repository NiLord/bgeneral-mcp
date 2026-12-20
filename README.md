# bgeneral-mcp (Solo Consulta)

Servidor MCP local de **solo consulta** para Banca en Línea de Banco General (`zonasegura.bgeneral.com`).

## Seguridad

- **Sin contraseñas guardadas:** `conectar_banco` abre Chrome para que inicies sesión manualmente.
- **Cookies solo en memoria:** Las cookies de sesión se guardan únicamente en memoria dentro de `httpx.AsyncClient` y nunca se exponen al modelo ni se escriben en disco.
- **Allowlist de solo lectura:** Solo se permiten endpoints `GET`/`POST` de consulta bajo `/o/api/`. No existe ninguna herramienta ni ruta para transferencias, pagos o cambios.

## Registro en MCP (`~/.gemini/config/mcp_config.json`)

Agrega esta entrada dentro de `"mcpServers"`:

```json
"bgeneral": {
  "command": "uv",
  "args": [
    "--directory",
    "/Users/nilord/Developer/mcps/bgeneral-mcp",
    "run",
    "bgeneral-mcp"
  ]
}
```

## Herramientas disponibles

- `conectar_banco`: Abre Chrome para iniciar sesión manualmente.
- `estado_sesion`: Verifica si la sesión en memoria sigue activa.
- `desconectar_banco`: Limpia la sesión de memoria inmediatamente.
- `obtener_productos`: Lista cuentas, tarjetas, préstamos y saldos.
- `obtener_proximas_transacciones`: Próximas transacciones del dashboard.
- `obtener_transacciones_programadas`, `obtener_historial_transaccion_programada`: Transacciones programadas a futuro e historial de ejecuciones.
- `obtener_ultimos_movimientos`: Últimos movimientos resumidos de una cuenta de ahorro.
- `obtener_estado_cuenta_ahorro`, `obtener_compras_en_transito`, `obtener_movimientos_ahorro`, `obtener_estado_mensual_ahorro`, `obtener_tarjetas_asociadas_ahorro`.
- `obtener_estado_tarjeta_credito`, `obtener_movimientos_tarjeta_credito`, `obtener_gastos_por_categoria_tarjeta`, `obtener_historial_cortes_tarjeta`.
- `obtener_estado_prestamo`, `obtener_pagos_prestamo`: Estado, saldos y desglose de pagos de préstamos/hipotecas.
- `obtener_estado_pension`, `obtener_estado_mensual_pension`: Fondo Pro-Futuro.
- `buscar_transacciones`, `resumen_gastos_mensual`: Búsqueda y resumen consolidado multi-cuenta.
