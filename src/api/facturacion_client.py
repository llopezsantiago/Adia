# src/api/facturacion_client.py
"""Cliente HTTP delgado para conectar Adia Mobile con los endpoints /api/v1 del Backend Ubuntu.

Características clave:
- Reutiliza el pool Keep-Alive de `config_remoto._session` (sin dependencias extra en el APK).
- Inyecta automáticamente los headers de contexto RBAC desde `SessionManager`.
- Preserva `idempotency_key` (UUID) en reintentos ante cortes del túnel Cloudflare para evitar duplicados.
- Nunca almacena históricos pesados localmente en SQLite (arquitectura cliente delgado).
"""

from __future__ import annotations

import os
from typing import Any
import uuid
import requests

from src.api.config_remoto import _cache_url, _session, obtener_base_url_backend
from src.core.session import SessionManager

SYNC_TOKEN = os.getenv("ADIA_SYNC_TOKEN", os.getenv("SYNC_SECRET_TOKEN", "")).strip()
_TIMEOUT_API = (4.0, 15.0)
_CODIGOS_REINTENTO_TUNEL = {502, 503, 504, 530}


def _construir_headers(idempotency_key: str | None = None) -> dict[str, str]:
    sesion = SessionManager.obtener_sesion() or {}
    negocio_id = int(sesion.get("negocio_id") or 1)
    codigo_negocio = str(sesion.get("codigo_negocio") or "ADIA-LOCAL").strip().upper()
    usuario_id = int(sesion.get("usuario_id") or 0)
    usuario_nombre = str(sesion.get("nombre_usuario") or "Usuario").strip() or "Usuario"
    rol_raw = str(sesion.get("rol") or sesion.get("tipo_usuario") or "ADMIN").strip().upper()
    usuario_rol = "EMPLEADO" if rol_raw == "EMPLEADO" else "ADMIN"

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Negocio-Id": str(negocio_id),
        "X-Codigo-Negocio": codigo_negocio,
        "X-Usuario-Id": str(usuario_id),
        "X-Usuario-Nombre": usuario_nombre,
        "X-Usuario-Rol": usuario_rol,
    }
    jwt_tok = SessionManager.obtener_access_token()
    if jwt_tok:
        headers["Authorization"] = f"Bearer {jwt_tok}"
    token = os.getenv("ADIA_SYNC_TOKEN", os.getenv("SYNC_SECRET_TOKEN", SYNC_TOKEN)).strip()
    if token:
        headers["X-Sync-Token"] = token
    if idempotency_key:
        headers["Idempotency-Key"] = str(idempotency_key)
    return headers


def _extraer_error_respuesta(resp: requests.Response) -> tuple[str, str]:
    """Extrae `(mensaje_legible, error_code)` desde respuestas FastAPI o AdiaDomainError."""
    try:
        body = resp.json()
        if isinstance(body, dict):
            if "error" in body:
                return str(body["error"]), str(body.get("error_code", f"HTTP_{resp.status_code}"))
            if "detail" in body:
                det = body["detail"]
                if isinstance(det, dict):
                    return str(det.get("error") or det), str(det.get("error_code") or f"HTTP_{resp.status_code}")
                if isinstance(det, list) and det:
                    primer = det[0]
                    campo = ".".join(str(x) for x in primer.get("loc", []) if x != "body")
                    msg = primer.get("msg", str(primer))
                    return (f"{campo}: {msg}" if campo else msg), "VALIDATION_ERROR"
                return str(det), f"HTTP_{resp.status_code}"
    except Exception:
        pass
    texto = (resp.text or "").strip()[:160]
    return (f"Error del servidor (HTTP {resp.status_code}){': ' + texto if texto else ''}"), f"HTTP_{resp.status_code}"


def _request_v1(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    timeout: tuple[float, float] = _TIMEOUT_API,
) -> dict[str, Any]:
    """Ejecuta una petición HTTP hacia `/api/v1{path}` con reconexión automática del túnel."""
    base_url = obtener_base_url_backend(forzar_refresco=False)
    if not base_url:
        return {
            "ok": False,
            "error": "No se detectó la URL del servidor Ubuntu. Verifica que el backend y el túnel estén activos.",
            "error_code": "BACKEND_UNREACHABLE",
            "status_code": 0,
        }

    ruta = path if path.startswith("/") else f"/{path}"
    headers = _construir_headers(idempotency_key=idempotency_key)
    params_limpios = {k: v for k, v in (params or {}).items() if v is not None and v != ""}

    for intento in range(2):
        url = f"{base_url}/api/v1{ruta}"
        try:
            resp = _session.request(
                method=method.upper(),
                url=url,
                headers=headers,
                json=json_body,
                params=params_limpios or None,
                timeout=timeout,
            )

            if 200 <= resp.status_code < 300:
                try:
                    data = resp.json()
                except Exception:
                    data = None
                return {"ok": True, "data": data, "status_code": resp.status_code}

            if resp.status_code in _CODIGOS_REINTENTO_TUNEL and intento == 0:
                _cache_url["url"] = None
                nueva_base = obtener_base_url_backend(forzar_refresco=True)
                if nueva_base and nueva_base != base_url:
                    base_url = nueva_base
                    continue

            msg, code = _extraer_error_respuesta(resp)
            if code == "TOKEN_EXPIRED" and intento == 0:
                from src.api import auth_client
                if auth_client.refrescar_tokens_remoto():
                    headers = _construir_headers(idempotency_key=idempotency_key)
                    continue
            if code in ("ACCOUNT_SUSPENDED", "SESSION_REVOKED"):
                SessionManager.cerrar_sesion()
            return {
                "ok": False,
                "error": msg,
                "error_code": code,
                "status_code": resp.status_code,
            }
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            _cache_url["url"] = None
            if intento == 0:
                nueva_base = obtener_base_url_backend(forzar_refresco=True)
                if nueva_base and nueva_base != base_url:
                    base_url = nueva_base
                    continue
            if isinstance(exc, requests.exceptions.Timeout):
                return {
                    "ok": False,
                    "error": "Tiempo de espera agotado al contactar el servidor de facturación.",
                    "error_code": "TIMEOUT",
                    "status_code": 0,
                }
            return {
                "ok": False,
                "error": "Sin conexión con el servidor Ubuntu (túnel inactivo o sin internet).",
                "error_code": "CONNECTION_ERROR",
                "status_code": 0,
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Error inesperado de red: {exc}",
                "error_code": "CLIENT_ERROR",
                "status_code": 0,
            }

    return {
        "ok": False,
        "error": "No se pudo completar la operación con el servidor.",
        "error_code": "BACKEND_UNREACHABLE",
        "status_code": 0,
    }


def generar_idempotency_key() -> str:
    """Genera un UUIDv4 único para proteger una operación contra duplicados de red."""
    return str(uuid.uuid4())


# =====================================================================
# DIAGNÓSTICO, NEGOCIO Y CONFIGURACIÓN FISCAL
# =====================================================================

def verificar_salud_v1() -> dict[str, Any]:
    return _request_v1("GET", "/health", timeout=(3.0, 5.0))


def asegurar_negocio_remoto(
    nombre_comercio: str, rif: str, direccion: str = "", telefono: str = ""
) -> dict[str, Any]:
    return _request_v1(
        "POST",
        "/negocios/asegurar",
        json_body={
            "nombre_comercio": nombre_comercio,
            "rif": rif,
            "direccion": direccion,
            "telefono": telefono,
        },
    )


def obtener_config_fiscal() -> dict[str, Any]:
    return _request_v1("GET", "/config-fiscal")


def actualizar_config_fiscal(payload: dict[str, Any]) -> dict[str, Any]:
    return _request_v1("PUT", "/config-fiscal", json_body=payload)


# =====================================================================
# CLIENTES
# =====================================================================

def listar_clientes(
    buscar: str = "", solo_activos: bool = True, limit: int = 100, offset: int = 0
) -> dict[str, Any]:
    return _request_v1(
        "GET",
        "/clientes",
        params={"buscar": buscar, "solo_activos": solo_activos, "limit": limit, "offset": offset},
    )


def crear_cliente(payload: dict[str, Any]) -> dict[str, Any]:
    return _request_v1("POST", "/clientes", json_body=payload)


def actualizar_cliente(cliente_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    return _request_v1("PATCH", f"/clientes/{cliente_id}", json_body=payload)


# =====================================================================
# DOCUMENTOS (FACTURAS, NOTAS DE ENTREGA, NC/ND, CONTINGENCIA)
# =====================================================================

def listar_documentos(
    *,
    tipo_documento: str | None = None,
    estado_fiscal: str | None = None,
    estado_cobro: str | None = None,
    cliente_id: int | None = None,
    solo_pendientes_facturar: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "tipo_documento": tipo_documento,
        "estado_fiscal": estado_fiscal,
        "estado_cobro": estado_cobro,
        "cliente_id": cliente_id,
        "limit": limit,
        "offset": offset,
    }
    if solo_pendientes_facturar:
        params["solo_pendientes_facturar"] = "true"
    return _request_v1("GET", "/documentos", params=params)


def obtener_documento(documento_id: str) -> dict[str, Any]:
    return _request_v1("GET", f"/documentos/{documento_id}")


def crear_o_emitir_documento(
    payload: dict[str, Any], *, idempotency_key: str | None = None
) -> dict[str, Any]:
    ikey = idempotency_key or str(payload.get("idempotency_key") or generar_idempotency_key())
    cuerpo = dict(payload)
    cuerpo["idempotency_key"] = ikey
    return _request_v1("POST", "/documentos", json_body=cuerpo, idempotency_key=ikey)


def convertir_notas_entrega_a_factura(
    *,
    notas_entrega_ids: list[str],
    tasa_cambio: float | str,
    serie: str = "A",
    moneda_base: str | None = None,
    fuente_tasa: str = "BCV_USD",
    monto_pagado_divisa_bs: float | str = 0.0,
    transferir_pagos_conciliados: bool = True,
    observaciones: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    ikey = idempotency_key or generar_idempotency_key()
    cuerpo: dict[str, Any] = {
        "idempotency_key": ikey,
        "notas_entrega_ids": notas_entrega_ids,
        "serie": serie,
        "tasa_cambio": str(tasa_cambio),
        "fuente_tasa": fuente_tasa,
        "monto_pagado_divisa_bs": str(monto_pagado_divisa_bs),
        "transferir_pagos_conciliados": transferir_pagos_conciliados,
        "observaciones": observaciones,
    }
    if moneda_base:
        cuerpo["moneda_base"] = moneda_base
    return _request_v1(
        "POST", "/notas-entrega/convertir-a-factura", json_body=cuerpo, idempotency_key=ikey
    )


def emitir_nota_ajuste(
    *,
    tipo_documento: str,
    documento_origen_id: str,
    motivo_ajuste: str,
    serie: str = "A",
    items: list[dict[str, Any]] | None = None,
    observaciones: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    ikey = idempotency_key or generar_idempotency_key()
    cuerpo: dict[str, Any] = {
        "idempotency_key": ikey,
        "tipo_documento": tipo_documento,
        "documento_origen_id": documento_origen_id,
        "motivo_ajuste": motivo_ajuste,
        "serie": serie,
        "observaciones": observaciones,
    }
    if items is not None:
        cuerpo["items"] = items
    return _request_v1(
        "POST", "/documentos/notas-ajuste", json_body=cuerpo, idempotency_key=ikey
    )


def reintentar_contingencia(documento_id: str) -> dict[str, Any]:
    return _request_v1("POST", f"/documentos/{documento_id}/reintentar-contingencia")


# =====================================================================
# CONCILIACIÓN DE PAGOS Y AUDITORÍA
# =====================================================================

def conciliar_pago(
    *,
    documento_id: str,
    monto_pago: float | str,
    moneda_pago: str,
    tasa_cambio_aplicada: float | str,
    tipo_cobro: str = "pago_movil",
    referencia_pago: str = "",
    banco_o_canal: str = "",
    transaccion_id: int | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    ikey = idempotency_key or generar_idempotency_key()
    cuerpo: dict[str, Any] = {
        "idempotency_key": ikey,
        "documento_id": documento_id,
        "referencia_pago": referencia_pago,
        "banco_o_canal": banco_o_canal,
        "tipo_cobro": tipo_cobro,
        "moneda_pago": moneda_pago,
        "tasa_cambio_aplicada": str(tasa_cambio_aplicada),
        "monto_pago": str(monto_pago),
    }
    if transaccion_id is not None:
        cuerpo["transaccion_id"] = transaccion_id
    return _request_v1("POST", "/conciliacion/pagos", json_body=cuerpo, idempotency_key=ikey)


def reversar_pago(pago_id: str, motivo_reverso: str) -> dict[str, Any]:
    return _request_v1(
        "POST",
        f"/conciliacion/pagos/{pago_id}/reversar",
        json_body={"motivo_reverso": motivo_reverso},
    )


def listar_pagos_documento(documento_id: str) -> dict[str, Any]:
    return _request_v1("GET", f"/conciliacion/documentos/{documento_id}/pagos")


def listar_auditoria(
    *, entidad: str | None = None, limit: int = 100, offset: int = 0
) -> dict[str, Any]:
    return _request_v1(
        "GET",
        "/auditoria",
        params={"entidad": entidad, "limit": limit, "offset": offset},
    )


# =============================================================================
# TESORERÍA MULTI-DISPOSITIVO (/api/v1/tesoreria/*)
# =============================================================================

def obtener_resumen_tesoreria_remoto(limit_fx: int = 50) -> dict[str, Any]:
    return _request_v1("GET", "/tesoreria/resumen", params={"limit_fx": int(limit_fx)})


def registrar_fx_remoto(
    *,
    operation_type: str,
    usd_amount: float | str,
    exchange_rate: float | str,
    source_wallet_type: str,
    target_wallet_type: str,
    notes: str = "",
    reference_pago_movil: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    ikey = idempotency_key or generar_idempotency_key()
    return _request_v1(
        "POST",
        "/tesoreria/fx",
        json_body={
            "idempotency_key": ikey,
            "operation_type": operation_type,
            "usd_amount": str(usd_amount),
            "exchange_rate": str(exchange_rate),
            "source_wallet_type": source_wallet_type,
            "target_wallet_type": target_wallet_type,
            "notes": (notes or "").strip(),
            "reference_pago_movil": (reference_pago_movil or "").strip(),
        },
        idempotency_key=ikey,
    )


def registrar_movimiento_billetera_remoto(
    *,
    wallet_type: str,
    tipo_movimiento: str,
    monto: float | str,
    notas: str = "",
    permitir_negativo: bool = False,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    ikey = idempotency_key or generar_idempotency_key()
    return _request_v1(
        "POST",
        "/tesoreria/movimiento",
        json_body={
            "idempotency_key": ikey,
            "wallet_type": wallet_type,
            "tipo_movimiento": tipo_movimiento,
            "monto": str(monto),
            "notas": (notas or "").strip(),
            "permitir_negativo": bool(permitir_negativo),
        },
        idempotency_key=ikey,
    )
