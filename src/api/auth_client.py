# src/api/auth_client.py
"""Cliente HTTP de Autenticación JWT (`/auth/*`) contra el Backend Ubuntu — Fase A."""

from __future__ import annotations

import os
from typing import Any

import requests

from src.api.config_remoto import _cache_url, _session, obtener_base_url_backend
from src.core.session import SessionManager

_TIMEOUT_AUTH = (4.0, 10.0)
_CODIGOS_REINTENTO_TUNEL = {502, 503, 504, 530}


def _sync_token_env() -> str:
    return os.getenv("ADIA_SYNC_TOKEN", os.getenv("SYNC_SECRET_TOKEN", "")).strip()


def _extraer_detalle(resp: requests.Response) -> tuple[str, str]:
    try:
        body = resp.json()
        if isinstance(body, dict):
            det = body.get("detail")
            if isinstance(det, dict):
                return str(det.get("error") or det), str(det.get("error_code") or f"HTTP_{resp.status_code}")
            if "error" in body:
                return str(body["error"]), str(body.get("error_code") or f"HTTP_{resp.status_code}")
            if det is not None:
                return str(det), f"HTTP_{resp.status_code}"
    except Exception:
        pass
    return f"Error de autenticación (HTTP {resp.status_code})", f"HTTP_{resp.status_code}"


def _post_auth(
    path: str,
    payload: dict[str, Any],
    *,
    include_sync_token: bool = False,
    include_bearer: bool = False,
) -> dict[str, Any]:
    base_url = obtener_base_url_backend(forzar_refresco=False)
    if not base_url:
        return {"ok": False, "error": "Backend no disponible", "error_code": "BACKEND_UNREACHABLE", "status_code": 0}

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if include_bearer:
        jwt_tok = SessionManager.obtener_access_token()
        if jwt_tok:
            headers["Authorization"] = f"Bearer {jwt_tok}"
        else:
            # Fallback Fase A cuando el admin aún tiene sesión anterior a JWT
            from src.api.facturacion_client import _construir_headers
            headers.update(_construir_headers())
    if include_sync_token:
        st = _sync_token_env()
        if st:
            headers["X-Sync-Token"] = st

    for intento in range(2):
        try:
            resp = _session.post(
                f"{base_url}/auth{path}",
                headers=headers,
                json=payload,
                timeout=_TIMEOUT_AUTH,
            )
            if 200 <= resp.status_code < 300:
                return {"ok": True, "data": resp.json(), "status_code": resp.status_code}
            if resp.status_code in _CODIGOS_REINTENTO_TUNEL and intento == 0:
                _cache_url["url"] = None
                nueva_base = obtener_base_url_backend(forzar_refresco=True)
                if nueva_base and nueva_base != base_url:
                    base_url = nueva_base
                    continue
            msg, code = _extraer_detalle(resp)
            return {"ok": False, "error": msg, "error_code": code, "status_code": resp.status_code}
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            _cache_url["url"] = None
            if intento == 0:
                nueva_base = obtener_base_url_backend(forzar_refresco=True)
                if nueva_base and nueva_base != base_url:
                    base_url = nueva_base
                    continue
            return {"ok": False, "error": str(exc), "error_code": "CONNECTION_ERROR", "status_code": 0}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "error_code": "CONNECTION_ERROR", "status_code": 0}

    return {"ok": False, "error": "Backend no disponible", "error_code": "BACKEND_UNREACHABLE", "status_code": 0}


def registrar_dueno_remoto(
    *,
    nombre_comercio: str,
    rif: str,
    codigo_vinculacion: str,
    direccion: str,
    telefono: str,
    nombre_dueno: str,
    email: str,
    password: str,
) -> dict[str, Any]:
    return _post_auth(
        "/register-owner",
        {
            "nombre_comercio": nombre_comercio,
            "rif": rif,
            "codigo_vinculacion": codigo_vinculacion,
            "direccion": direccion,
            "telefono": telefono,
            "nombre_dueno": nombre_dueno,
            "email": email,
            "password": password,
        },
    )


def login_dueno_remoto(*, email: str, password: str) -> dict[str, Any]:
    return _post_auth("/login-owner", {"email": email, "password": password})


def migrar_dueno_legacy_remoto(
    *,
    codigo_vinculacion: str,
    nombre_comercio: str,
    rif: str,
    direccion: str,
    telefono: str,
    nombre_dueno: str,
    email: str,
    password: str,
) -> dict[str, Any]:
    return _post_auth(
        "/sync-owner",
        {
            "codigo_vinculacion": codigo_vinculacion,
            "nombre_comercio": nombre_comercio,
            "rif": rif,
            "direccion": direccion,
            "telefono": telefono,
            "nombre_dueno": nombre_dueno,
            "email": email,
            "password": password,
        },
        include_sync_token=True,
    )


def login_empleado_remoto(*, codigo_negocio: str, nombre: str, pin: str) -> dict[str, Any]:
    return _post_auth(
        "/login-employee",
        {"codigo_negocio": codigo_negocio, "nombre": nombre, "pin": pin},
    )


def refrescar_tokens_remoto() -> bool:
    """Renueva el access_token usando el refresh_token activo. Retorna True si tuvo éxito."""
    rt = SessionManager.obtener_refresh_token()
    if not rt:
        return False
    res = _post_auth("/refresh", {"refresh_token": rt})
    if res.get("ok") and isinstance(res.get("data"), dict):
        d = res["data"]
        at = str(d.get("access_token") or "").strip()
        new_rt = str(d.get("refresh_token") or "").strip()
        if at:
            SessionManager.actualizar_tokens(at, new_rt)
            return True
    elif res.get("error_code") in ("ACCOUNT_SUSPENDED", "SESSION_REVOKED"):
        SessionManager.cerrar_sesion()
    return False


def logout_remoto() -> None:
    """Notifica al servidor para revocar los JWT de la sesión actual (best-effort)."""
    if SessionManager.obtener_access_token():
        _post_auth("/logout", {}, include_bearer=True)


def cambiar_estado_empleado_remoto(*, nombre: str, activo: bool) -> dict[str, Any]:
    """Suspende/reactiva un empleado en el servidor y revoca sus JWT inmediatamente."""
    return _post_auth(
        "/employee/status",
        {"nombre": nombre, "activo": bool(activo)},
        include_bearer=True,
    )


def cambiar_password_dueno_remoto(*, password_actual: str, nueva_password: str) -> dict[str, Any]:
    res = _post_auth(
        "/owner/password",
        {"password_actual": password_actual, "nueva_password": nueva_password},
        include_bearer=True,
    )
    if res.get("ok") and isinstance(res.get("data"), dict):
        at = str(res["data"].get("access_token") or "").strip()
        rt = str(res["data"].get("refresh_token") or "").strip()
        if at:
            SessionManager.actualizar_tokens(at, rt)
    return res
