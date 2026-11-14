# src/services/cloud_sync_service.py
"""Servicio de sincronización en la nube (Multi-Dispositivo) para Adia Mobile.

Permite que múltiples dispositivos (teléfono del Dueño y teléfonos de Empleados)
compartan en tiempo real los negocios registrados, códigos de vinculación,
operadores de caja y directivas de suspensión.

Soporte dual:
1. Supabase Cloud (24/7 en alta disponibilidad)
2. Servidor Remoto PC (Túnel Cloudflare FastAPI)
3. Cache local en SQLite para funcionamiento offline resiliente
"""

import time
from typing import Any
from urllib.parse import quote
import requests
from src.api.config_remoto import SUPABASE_URL, SUPABASE_ANON_KEY, obtener_url_servidor

_HEADERS_SUPABASE = {
    "apikey": SUPABASE_ANON_KEY,
    "Authorization": f"Bearer {SUPABASE_ANON_KEY}",
    "Content-Type": "application/json",
    "Prefer": "resolution=merge-duplicates",
}

_TIMEOUT_SYNC = 4.0


def esta_configurado() -> bool:
    """Indica si las credenciales de sincronización en la nube están configuradas."""
    return bool(SUPABASE_URL and SUPABASE_ANON_KEY)


def _sanitizar_param_postgrest(valor: str) -> str:
    """Elimina caracteres de control de operadores PostgREST y aplica URL-encoding seguro."""
    limpio = "".join(c for c in str(valor or "").strip() if c not in (",", "(", ")", "*", "%"))
    return quote(limpio, safe="")


def _obtener_base_url_tunel() -> str | None:
    """Obtiene la URL raíz del servidor FastAPI a través de Cloudflare."""
    url = obtener_url_servidor(forzar_refresco=False)
    if url:
        return url.replace("/api/escanear", "").rstrip("/")
    return None


# ==========================================
# GESTIÓN DE NEGOCIOS EN LA NUBE
# ==========================================

def sincronizar_negocio_cloud(negocio_data: dict[str, Any]) -> bool:
    """Publica o actualiza los datos del negocio en la nube para que otros dispositivos lo reconozcan."""
    codigo = str(negocio_data.get("codigo_vinculacion", "")).strip().upper()
    nombre = str(negocio_data.get("nombre_comercio", "")).strip()
    rif = str(negocio_data.get("rif", "")).strip()

    if not codigo or not nombre:
        return False

    payload = {
        "codigo_vinculacion": codigo,
        "nombre_comercio": nombre,
        "rif": rif,
        "direccion": negocio_data.get("direccion", ""),
        "telefono": negocio_data.get("telefono", ""),
    }

    # 1. Intentar en Supabase
    try:
        r = requests.post(
            f"{SUPABASE_URL}/rest/v1/negocios",
            headers=_HEADERS_SUPABASE,
            json=payload,
            timeout=_TIMEOUT_SYNC,
        )
        if r.status_code in (200, 201, 204):
            return True
    except Exception:
        pass

    # 2. Fallback a servidor PC por túnel Cloudflare
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.post(
                f"{tunel_url}/api/negocio/sincronizar",
                json=payload,
                timeout=_TIMEOUT_SYNC,
            )
            if r.status_code == 200:
                return True
        except Exception:
            pass

    return False


def buscar_negocio_cloud(codigo: str) -> dict[str, Any] | None:
    """Busca en la nube un negocio por su código único de vinculación (ej: ADIA-RLVW)."""
    cod = str(codigo).strip().upper()
    if not cod:
        return None
    cod_q = _sanitizar_param_postgrest(cod)

    # 1. Intentar en Supabase
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/negocios?codigo_vinculacion=ilike.{cod_q}&select=*",
            headers=_HEADERS_SUPABASE,
            timeout=_TIMEOUT_SYNC,
        )
        if r.status_code == 200:
            data = r.json()
            if data and len(data) > 0:
                return data[0]
    except Exception:
        pass

    # 2. Fallback a servidor PC por túnel Cloudflare
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.get(
                f"{tunel_url}/api/negocio/codigo/{cod_q}",
                timeout=_TIMEOUT_SYNC,
            )
            if r.status_code == 200:
                res = r.json()
                if res.get("exito"):
                    return res.get("negocio")
        except Exception:
            pass

    return None


# ==========================================
# GESTIÓN DE OPERADORES EN LA NUBE
# ==========================================

def sincronizar_empleado_cloud(codigo_negocio: str, emp_data: dict[str, Any]) -> bool:
    """Publica o actualiza un operador en la nube con su PIN hasheado y estado activo."""
    cod = str(codigo_negocio).strip().upper()
    nombre = str(emp_data.get("nombre", "")).strip()
    pin_h = str(emp_data.get("pin_hash", "")).strip()
    activo = bool(emp_data.get("activo", True))

    if not cod or not nombre:
        return False

    payload = {
        "codigo_negocio": cod,
        "nombre": nombre,
        "pin_hash": pin_h,
        "rol": emp_data.get("rol", "EMPLEADO"),
        "activo": activo,
    }

    # 1. Intentar en Supabase
    try:
        r = requests.post(
            f"{SUPABASE_URL}/rest/v1/empleados",
            headers=_HEADERS_SUPABASE,
            json=payload,
            timeout=_TIMEOUT_SYNC,
        )
        if r.status_code in (200, 201, 204):
            return True
    except Exception:
        pass

    # 2. Fallback a servidor PC
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.post(
                f"{tunel_url}/api/empleado/sincronizar",
                json=payload,
                timeout=_TIMEOUT_SYNC,
            )
            if r.status_code == 200:
                return True
        except Exception:
            pass

    return False


def obtener_empleados_cloud(codigo_negocio: str) -> list[dict[str, Any]]:
    """Obtiene la lista de operadores registrados en la nube para el negocio dado."""
    cod = str(codigo_negocio).strip().upper()
    if not cod:
        return []
    cod_q = _sanitizar_param_postgrest(cod)

    # 1. Intentar en Supabase
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/empleados?codigo_negocio=ilike.{cod_q}&select=*",
            headers=_HEADERS_SUPABASE,
            timeout=_TIMEOUT_SYNC,
        )
        if r.status_code == 200:
            return r.json() or []
    except Exception:
        pass

    # 2. Fallback a servidor PC
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.get(
                f"{tunel_url}/api/empleados/listar/{cod_q}",
                timeout=_TIMEOUT_SYNC,
            )
            if r.status_code == 200:
                res = r.json()
                if res.get("exito"):
                    return res.get("empleados", [])
        except Exception:
            pass

    return []


def cambiar_estado_empleado_cloud(codigo_negocio: str, nombre_empleado: str, activo: bool) -> bool:
    """Suspende o reactiva un operador en la nube para replicar la acción en todos los teléfonos."""
    cod = str(codigo_negocio).strip().upper()
    nom = str(nombre_empleado).strip()
    cod_q = _sanitizar_param_postgrest(cod)
    nom_q = _sanitizar_param_postgrest(nom)

    # 1. Intentar en Supabase (case-insensitive con ilike)
    try:
        r = requests.patch(
            f"{SUPABASE_URL}/rest/v1/empleados?codigo_negocio=ilike.{cod_q}&nombre=ilike.{nom_q}",
            headers=_HEADERS_SUPABASE,
            json={"activo": activo},
            timeout=_TIMEOUT_SYNC,
        )
        if r.status_code in (200, 204):
            return True
    except Exception:
        pass

    # 2. Fallback a servidor PC
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.post(
                f"{tunel_url}/api/empleado/estado",
                json={"codigo_negocio": cod, "nombre": nom, "activo": activo},
                timeout=_TIMEOUT_SYNC,
            )
            if r.status_code == 200:
                return True
        except Exception:
            pass

    return False


def eliminar_empleado_cloud(codigo_negocio: str, nombre_empleado: str) -> bool:
    """Elimina permanentemente un operador en la nube."""
    cod = str(codigo_negocio).strip().upper()
    nom = str(nombre_empleado).strip()
    cod_q = _sanitizar_param_postgrest(cod)
    nom_q = _sanitizar_param_postgrest(nom)

    # 1. Intentar en Supabase (case-insensitive con ilike)
    try:
        r = requests.delete(
            f"{SUPABASE_URL}/rest/v1/empleados?codigo_negocio=ilike.{cod_q}&nombre=ilike.{nom_q}",
            headers=_HEADERS_SUPABASE,
            timeout=_TIMEOUT_SYNC,
        )
        if r.status_code in (200, 204):
            return True
    except Exception:
        pass

    # 2. Fallback a servidor PC
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.delete(
                f"{tunel_url}/api/empleado/eliminar/{cod_q}/{nom_q}",
                timeout=_TIMEOUT_SYNC,
            )
            if r.status_code == 200:
                return True
        except Exception:
            pass

    return False


def verificar_estado_empleado_cloud(codigo_negocio: str, nombre_empleado: str) -> bool | None:
    """Consulta en tiempo real el estado activo/suspendido de un operador en la nube.

    Retorna:
    - True: Activo
    - False: Suspendido
    - None: Sin conexión / No determinado
    """
    cod = str(codigo_negocio).strip().upper()
    nom = str(nombre_empleado).strip()

    if not cod or not nom:
        return None
    cod_q = _sanitizar_param_postgrest(cod)
    nom_q = _sanitizar_param_postgrest(nom)

    # 1. Intentar en Supabase (case-insensitive con ilike para evitar fallos por mayúsculas/minúsculas)
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/empleados?codigo_negocio=ilike.{cod_q}&nombre=ilike.{nom_q}&select=activo",
            headers=_HEADERS_SUPABASE,
            timeout=2.5,
        )
        if r.status_code == 200:
            data = r.json()
            if data and len(data) > 0:
                return bool(data[0].get("activo", True))
    except Exception:
        pass

    # 2. Fallback a servidor PC
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.get(
                f"{tunel_url}/api/empleado/verificar/{cod_q}/{nom_q}",
                timeout=2.5,
            )
            if r.status_code == 200:
                res = r.json()
                if res.get("exito") and res.get("existe"):
                    return bool(res.get("activo"))
        except Exception:
            pass

    return None


# ==========================================
# GESTIÓN Y SINCRONIZACIÓN DE TRANSACCIONES
# ==========================================

def sincronizar_transaccion_cloud(trans_data: dict[str, Any]) -> bool:
    """Sincroniza una transacción o comprobante registrado a la nube para que el Dueño lo vea en su teléfono."""
    cod = str(trans_data.get("codigo_negocio", "")).strip().upper()
    ref = str(trans_data.get("referencia", "")).strip()
    banco = str(trans_data.get("banco", "Banco de Venezuela")).strip()

    if not cod or not ref:
        return False

    payload_base = {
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
    payload_ext = dict(payload_base)
    if trans_data.get("wallet_id"):
        payload_ext["wallet_id"] = str(trans_data.get("wallet_id"))
    if trans_data.get("tipo_cobro"):
        payload_ext["tipo_cobro"] = str(trans_data.get("tipo_cobro"))

    # 1. Intentar en Supabase (con fallback si el esquema remoto no tiene wallet_id/tipo_cobro)
    try:
        r = requests.post(
            f"{SUPABASE_URL}/rest/v1/transacciones",
            headers=_HEADERS_SUPABASE,
            json=payload_ext,
            timeout=_TIMEOUT_SYNC,
        )
        if r.status_code in (200, 201, 204):
            return True
        if r.status_code == 400 and payload_ext != payload_base:
            r2 = requests.post(
                f"{SUPABASE_URL}/rest/v1/transacciones",
                headers=_HEADERS_SUPABASE,
                json=payload_base,
                timeout=_TIMEOUT_SYNC,
            )
            if r2.status_code in (200, 201, 204):
                return True
    except Exception:
        pass

    # 2. Fallback a servidor PC
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.post(
                f"{tunel_url}/api/transaccion/sincronizar",
                json=payload_ext,
                timeout=_TIMEOUT_SYNC,
            )
            if r.status_code in (200, 201):
                return True
        except Exception:
            pass

    return False


def obtener_transacciones_cloud(codigo_negocio: str, limite: int = 300) -> list[dict[str, Any]]:
    """Descarga las transacciones registradas en la nube para el negocio (operadores + dueño)."""
    cod = str(codigo_negocio).strip().upper()
    if not cod:
        return []
    cod_q = _sanitizar_param_postgrest(cod)
    lim_seguro = max(1, min(1000, int(limite)))

    # 1. Intentar en Supabase
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/transacciones?codigo_negocio=ilike.{cod_q}&order=id.desc&limit={lim_seguro}",
            headers=_HEADERS_SUPABASE,
            timeout=5.0,
        )
        if r.status_code == 200:
            return r.json() or []
    except Exception:
        pass

    # 2. Fallback a servidor PC
    tunel_url = _obtener_base_url_tunel()
    if tunel_url:
        try:
            r = requests.get(
                f"{tunel_url}/api/transacciones/listar/{cod_q}?limit={lim_seguro}",
                timeout=5.0,
            )
            if r.status_code == 200:
                res = r.json()
                if res.get("exito"):
                    return res.get("transacciones", [])
        except Exception:
            pass

    return []
