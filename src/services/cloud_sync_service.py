# src/services/cloud_sync_service.py
"""Servicio de sincronización en la nube (Multi-Dispositivo) para Adia Mobile.

Todas las operaciones de negocio, operadores de caja y transacciones se ejecutan
exclusivamente contra el backend FastAPI autenticado mediante JWT firmado
(`/api/v1/equipo/*` y `/api/transaccion*`), sin accesos directos a tablas
sensibles de Supabase vía ANON_KEY (RLS restrictivo default-deny).
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote
import requests

from src.api.config_remoto import obtener_url_servidor

_TIMEOUT_SYNC = 6.0


def _headers_tunel() -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    try:
        from src.core.session import SessionManager

        jwt_tok = SessionManager.obtener_access_token()
        if jwt_tok:
            headers["Authorization"] = f"Bearer {jwt_tok}"
        cod_neg = SessionManager.obtener_codigo_negocio()
        if cod_neg:
            headers["X-Codigo-Negocio"] = cod_neg
    except Exception:
        pass
    tok = os.getenv("ADIA_SYNC_TOKEN", os.getenv("SYNC_SECRET_TOKEN", "")).strip()
    if tok:
        headers["X-Sync-Token"] = tok
    return headers


def _obtener_base_url_tunel(forzar_refresco: bool = False) -> str | None:
    """Obtiene la URL raíz del servidor FastAPI a través de Cloudflare (o ADIA_BACKEND_URL)."""
    url = obtener_url_servidor(forzar_refresco=forzar_refresco)
    if url:
        return url.replace("/api/escanear", "").rstrip("/")
    return None


def _request_backend_jwt(
    method: str,
    path: str,
    json_body: dict[str, Any] | None = None,
    timeout: float = _TIMEOUT_SYNC,
) -> requests.Response | None:
    """Ejecuta una petición HTTP autenticada contra el backend FastAPI con reintento
    automático de URL de túnel (502/503/504/530) y renovación de JWT ante 401."""
    refreshed_jwt = False
    for intento in range(2):
        base = _obtener_base_url_tunel(forzar_refresco=(intento == 1))
        if not base:
            return None
        try:
            r = requests.request(
                method=method,
                url=f"{base}{path}",
                headers=_headers_tunel(),
                json=json_body,
                timeout=timeout,
            )
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            if intento == 0:
                continue
            return None
        except Exception:
            return None

        if r.status_code in (502, 503, 504, 530) and intento == 0:
            continue

        if r.status_code == 401 and not refreshed_jwt:
            refreshed_jwt = True
            try:
                from src.api import auth_client

                if auth_client.refrescar_token_remoto():
                    r = requests.request(
                        method=method,
                        url=f"{base}{path}",
                        headers=_headers_tunel(),
                        json=json_body,
                        timeout=timeout,
                    )
            except Exception:
                pass
        return r
    return None


def esta_configurado() -> bool:
    """Indica si el enlace con el backend remoto está disponible."""
    return bool(_obtener_base_url_tunel(forzar_refresco=False))


def _sanitizar_param_url(valor: str) -> str:
    """Limpia y codifica parámetros de ruta de forma segura."""
    limpio = "".join(c for c in str(valor or "").strip() if c not in (",", "(", ")", "*", "%"))
    return quote(limpio, safe="")


# ==========================================
# GESTIÓN DE NEGOCIOS EN LA NUBE (JWT)
# ==========================================

def sincronizar_negocio_cloud(negocio_data: dict[str, Any]) -> bool:
    """Actualiza el perfil del negocio autenticado en PostgreSQL/Supabase vía JWT ADMIN."""
    nombre = str(negocio_data.get("nombre_comercio", "")).strip()
    if not nombre:
        return False

    payload = {
        "nombre_comercio": nombre,
        "rif": str(negocio_data.get("rif", "")).strip(),
        "direccion": str(negocio_data.get("direccion", "")).strip(),
        "telefono": str(negocio_data.get("telefono", "")).strip(),
    }
    r = _request_backend_jwt("PUT", "/api/v1/equipo/negocio", json_body=payload)
    return bool(r is not None and r.status_code == 200)


def buscar_negocio_cloud(codigo: str) -> dict[str, Any] | None:
    """Obtiene los datos del negocio propio cuando hay una sesión JWT activa."""
    cod = str(codigo).strip().upper()
    if not cod:
        return None

    r = _request_backend_jwt("GET", "/api/v1/equipo/negocio")
    if r is not None and r.status_code == 200:
        try:
            data = r.json()
            neg = data.get("negocio") if isinstance(data, dict) else None
            if isinstance(neg, dict):
                cod_rem = str(neg.get("codigo_vinculacion") or "").strip().upper()
                if not cod_rem or cod_rem == cod:
                    return neg
        except Exception:
            pass
    return None


# ==========================================
# GESTIÓN DE OPERADORES EN LA NUBE (JWT)
# ==========================================

def sincronizar_empleado_cloud(codigo_negocio: str, emp_data: dict[str, Any]) -> bool:
    """Crea o actualiza un operador en PostgreSQL/Supabase vía JWT ADMIN."""
    nombre = str(emp_data.get("nombre", "")).strip()
    if not nombre:
        return False

    payload = {
        "nombre": nombre,
        "pin": str(emp_data.get("pin", "")).strip(),
        "pin_hash": str(emp_data.get("pin_hash", "")).strip(),
        "rol": str(emp_data.get("rol", "EMPLEADO")).strip() or "EMPLEADO",
        "activo": bool(emp_data.get("activo", True)),
    }
    r = _request_backend_jwt("POST", "/api/v1/equipo/empleados", json_body=payload)
    return bool(r is not None and r.status_code in (200, 201))


def obtener_empleados_cloud(codigo_negocio: str) -> list[dict[str, Any]]:
    """Lista los operadores del negocio autenticado desde PostgreSQL/Supabase (JWT ADMIN)."""
    if not str(codigo_negocio or "").strip():
        return []

    r = _request_backend_jwt("GET", "/api/v1/equipo/empleados")
    if r is not None and r.status_code == 200:
        try:
            res = r.json()
            if isinstance(res, dict) and res.get("exito"):
                return list(res.get("empleados") or [])
        except Exception:
            pass
    return []


def cambiar_estado_empleado_cloud(codigo_negocio: str, nombre_empleado: str, activo: bool) -> bool:
    """Suspende o reactiva un operador en PostgreSQL/Supabase y revoca sus JWT al instante."""
    nom = str(nombre_empleado).strip()
    if not nom:
        return False

    r = _request_backend_jwt(
        "PATCH",
        "/api/v1/equipo/empleados/estado",
        json_body={"nombre": nom, "activo": bool(activo)},
    )
    return bool(r is not None and r.status_code == 200)


def eliminar_empleado_cloud(codigo_negocio: str, nombre_empleado: str) -> bool:
    """Elimina permanentemente un operador del negocio autenticado (JWT ADMIN)."""
    nom = str(nombre_empleado).strip()
    if not nom:
        return False
    nom_q = _sanitizar_param_url(nom)
    r = _request_backend_jwt("DELETE", f"/api/v1/equipo/empleados/{nom_q}")
    return bool(r is not None and r.status_code == 200)


def verificar_estado_empleado_cloud(codigo_negocio: str, nombre_empleado: str) -> bool | None:
    """Consulta en tiempo real si el operador autenticado sigue activo en PostgreSQL.

    Retorna:
    - True: Activo
    - False: Suspendido o sesión revocada en el servidor
    - None: Sin conexión / No determinado (modo offline resiliente)
    """
    if not str(codigo_negocio or "").strip() or not str(nombre_empleado or "").strip():
        return None

    r = _request_backend_jwt("GET", "/api/v1/equipo/mi-estado", timeout=3.0)
    if r is None:
        return None
    if r.status_code == 200:
        try:
            res = r.json()
            if isinstance(res, dict) and res.get("exito"):
                if not res.get("existe", True):
                    return False
                return bool(res.get("activo", False))
        except Exception:
            return None
    if r.status_code in (401, 403):
        return False
    return None


def cambiar_pin_empleado_cloud(pin_actual: str, nuevo_pin: str) -> dict[str, Any]:
    """Actualiza el PIN del operador autenticado en el servidor y rota su par de tokens JWT."""
    r = _request_backend_jwt(
        "POST",
        "/api/v1/equipo/mi-pin",
        json_body={"pin_actual": str(pin_actual).strip(), "nuevo_pin": str(nuevo_pin).strip()},
    )
    if r is None:
        return {"ok": False, "status_code": 0, "error": "Sin conexión con el servidor."}
    try:
        data = r.json()
    except Exception:
        data = {}
    if r.status_code == 200 and isinstance(data, dict) and data.get("exito"):
        try:
            from src.core.session import SessionManager

            if data.get("access_token"):
                SessionManager.actualizar_tokens(
                    access_token=str(data.get("access_token") or ""),
                    refresh_token=str(data.get("refresh_token") or ""),
                )
        except Exception:
            pass
        return {"ok": True, "status_code": 200, "data": data}
    err = data.get("detail") if isinstance(data, dict) else None
    if isinstance(err, dict):
        err = err.get("error") or err.get("detail")
    return {"ok": False, "status_code": r.status_code, "error": str(err or f"Error HTTP {r.status_code}")}


# ==========================================
# GESTIÓN Y SINCRONIZACIÓN DE TRANSACCIONES
# ==========================================

def sincronizar_transaccion_cloud(trans_data: dict[str, Any]) -> bool:
    """Sincroniza una transacción o comprobante con el servidor FastAPI autenticado."""
    cod = str(trans_data.get("codigo_negocio", "")).strip().upper()
    ref = str(trans_data.get("referencia", "")).strip()
    banco = str(trans_data.get("banco", "Banco de Venezuela")).strip()

    if not cod or not ref:
        return False

    payload = {
        "codigo_negocio": cod,
        "fecha": str(trans_data.get("fecha", "")),
        "referencia": ref,
        "referencia_sufijo": str(trans_data.get("referencia_sufijo", "")),
        "origen": str(trans_data.get("origen", "No especificado")),
        "monto_bs": float(trans_data.get("monto_bs", 0.0)),
        "monto_usd": float(trans_data.get("monto_usd", 0.0)),
        "moneda": str(trans_data.get("moneda", "USD")),
        "banco": banco,
        "tipo": str(trans_data.get("tipo", "Ingreso")),
        "categoria": str(trans_data.get("categoria", "General")),
        "descripcion": str(trans_data.get("descripcion", "")),
        "estado_conciliacion": str(trans_data.get("estado_conciliacion", "PENDIENTE")),
        "creado_por_nombre": str(trans_data.get("creado_por_nombre", "")),
        "creado_por_rol": str(trans_data.get("creado_por_rol", "EMPLEADO")),
    }
    if trans_data.get("wallet_id"):
        payload["wallet_id"] = str(trans_data.get("wallet_id"))
    if trans_data.get("tipo_cobro"):
        payload["tipo_cobro"] = str(trans_data.get("tipo_cobro"))

    r = _request_backend_jwt("POST", "/api/transaccion/sincronizar", json_body=payload)
    return bool(r is not None and r.status_code in (200, 201))


def obtener_transacciones_cloud(codigo_negocio: str, limite: int = 300) -> list[dict[str, Any]]:
    """Descarga las transacciones sincronizadas del negocio desde el servidor FastAPI."""
    cod = str(codigo_negocio).strip().upper()
    if not cod:
        return []
    cod_q = _sanitizar_param_url(cod)
    lim_seguro = max(1, min(1000, int(limite)))

    r = _request_backend_jwt(
        "GET",
        f"/api/transacciones/listar/{cod_q}?limit={lim_seguro}",
        timeout=6.0,
    )
    if r is not None and r.status_code == 200:
        try:
            res = r.json()
            if isinstance(res, dict) and res.get("exito"):
                return list(res.get("transacciones") or [])
        except Exception:
            pass
    return []
