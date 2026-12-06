# src/services/fiscal_service.py
"""Cliente de Facturación Digital (The Factory HKA) para Adia Mobile.

Principios de seguridad e invariantes:
- Adia NUNCA almacena contraseñas ni tokens JWT de TFHKA ni llama directo a TFHKA.
- Reutiliza `obtener_base_url_backend()` (túnel Cloudflare vía Supabase) y los headers
  RBAC + `X-Sync-Token` de `facturacion_client._construir_headers()`.
- Aritmética de previsualización 100% en `decimal.Decimal` (`ROUND_HALF_UP`, cero `float`).
- NUNCA reintenta automáticamente `POST /fiscal/emit` ante timeout o caída de red;
  ante estado indeterminado (`doubtful`), exige verificación vía `/verify-status`.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Any
import uuid

import requests

from src.api.config_remoto import _cache_url, _session, obtener_base_url_backend
from src.api.facturacion_client import _construir_headers, _extraer_error_respuesta

_Q2 = Decimal("0.01")
_CIEN = Decimal("100")
_CERO = Decimal("0.00")

_TIMEOUT_GENERAL = (5.0, 20.0)
_TIMEOUT_EMISION = (5.0, 35.0)
_CODIGOS_REINTENTO_LECTURA = {502, 503, 504, 530}

TFHKA_DEMO_URL = "https://demoemisionv2.thefactoryhka.com.ve/api"
TFHKA_PROD_URL = "https://emisionv2.thefactoryhka.com.ve/api"

TAX_RATES_TFHKA: dict[str, Decimal] = {
    "G": Decimal("16.00"),
    "R": Decimal("8.00"),
    "A": Decimal("31.00"),
    "E": Decimal("0.00"),
    "P": Decimal("0.00"),
}

TAX_LABELS_TFHKA: dict[str, str] = {
    "G": "G (16%)",
    "R": "R (8%)",
    "A": "A (31%)",
    "E": "E (Exento)",
    "P": "P (Percibido)",
}

IGTF_RATE = Decimal("3.00")

_RIF_RE = re.compile(r"^([VEJGP])[-\s]?(\d{6,10})(?:[-\s]?(\d))?$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def q2(valor: Decimal | str | int) -> Decimal:
    return Decimal(str(valor)).quantize(_Q2, rounding=ROUND_HALF_UP)


def validar_ficha_comprador(cliente: dict[str, Any] | None) -> tuple[bool, list[str]]:
    """Valida visual y localmente la ficha fiscal del comprador antes de habilitar 'Emitir'."""
    if not cliente or not isinstance(cliente, dict):
        return False, ["Seleccione un cliente fiscal."]

    faltantes: list[str] = []
    rif = str(cliente.get("rif") or "").strip().upper()
    if not _RIF_RE.fullmatch(rif):
        faltantes.append("RIF válido con prefijo V, J, G, E o P")

    razon = str(cliente.get("razon_social") or "").strip()
    if len(razon) < 2:
        faltantes.append("Razón social / Nombre")

    direccion = str(cliente.get("direccion_fiscal") or "").strip()
    if len(direccion) < 4:
        faltantes.append("Dirección fiscal")

    email = str(cliente.get("email") or "").strip().lower()
    if not _EMAIL_RE.fullmatch(email):
        faltantes.append("Correo electrónico válido (obligatorio en facturación digital)")

    return (len(faltantes) == 0), faltantes


def calcular_preview_tfhka(
    items: list[dict[str, Any]],
    *,
    bcv_rate: Decimal,
    currency: str = "VES",
    is_spe: bool = False,
    doc_type: str = "01",
    payments: list[dict[str, Any]] | None = None,
) -> dict[str, Decimal]:
    """Calcula en vivo con `Decimal` exacto el desglose fiscal TFHKA (IVA por alícuota + IGTF)."""
    tasa = Decimal(str(bcv_rate)) if Decimal(str(bcv_rate)) > _CERO else Decimal("1")
    en_divisa = str(currency or "VES").upper() in ("USD", "EUR")

    exempt = _CERO
    perceived = _CERO
    base_g = _CERO
    base_r = _CERO
    base_a = _CERO
    iva_g = _CERO
    iva_r = _CERO
    iva_a = _CERO

    for it in items:
        cant = Decimal(str(it.get("quantity") or "0"))
        pu = Decimal(str(it.get("unit_price") or "0"))
        disc = Decimal(str(it.get("discount") or "0"))
        tax_code = str(it.get("tax_code") or "G").upper()
        rate = TAX_RATES_TFHKA.get(tax_code, TAX_RATES_TFHKA["G"])

        if en_divisa:
            pu_ves = (pu * tasa).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            disc_ves = q2(disc * tasa)
        else:
            pu_ves = pu
            disc_ves = q2(disc)

        bruto = q2(cant * pu_ves)
        neto = max(_CERO, q2(bruto - disc_ves))
        iva = q2(neto * rate / _CIEN) if rate > _CERO else _CERO

        if tax_code == "E":
            exempt += neto
        elif tax_code == "P":
            perceived += neto
        elif tax_code == "R":
            base_r += neto
            iva_r += iva
        elif tax_code == "A":
            base_a += neto
            iva_a += iva
        else:
            base_g += neto
            iva_g += iva

    exempt = q2(exempt)
    perceived = q2(perceived)
    base_g = q2(base_g)
    base_r = q2(base_r)
    base_a = q2(base_a)
    subtotal = q2(exempt + perceived + base_g + base_r + base_a)

    iva_g = q2(iva_g)
    iva_r = q2(iva_r)
    iva_a = q2(iva_a)
    iva_total = q2(iva_g + iva_r + iva_a)
    total_con_iva = q2(subtotal + iva_total)

    foreign_paid_ves = _CERO
    for p in (payments or []):
        p_curr = str(p.get("currency") or "VES").upper()
        p_code = str(p.get("method_code") or "02").zfill(2)
        p_amt = Decimal(str(p.get("amount") or "0"))
        if p_amt <= _CERO:
            continue
        es_div = p_curr in ("USD", "EUR") or p_code in ("09", "10", "11")
        if es_div:
            p_rate = Decimal(str(p.get("exchange_rate") or tasa))
            if p_rate <= _CERO:
                p_rate = tasa
            foreign_paid_ves += q2(p_amt * p_rate)

    foreign_paid_ves = q2(foreign_paid_ves)
    if is_spe and doc_type in ("01", "03") and foreign_paid_ves > _CERO:
        igtf_base = min(foreign_paid_ves, total_con_iva)
        igtf_total = q2(igtf_base * IGTF_RATE / _CIEN)
    else:
        igtf_base = _CERO
        igtf_total = _CERO

    grand_total = q2(total_con_iva + igtf_total)
    grand_total_usd = q2(grand_total / tasa) if tasa > _CERO else _CERO

    return {
        "exempt_total": exempt,
        "perceived_total": perceived,
        "taxable_base_g": base_g,
        "taxable_base_r": base_r,
        "taxable_base_a": base_a,
        "subtotal": subtotal,
        "iva_g": iva_g,
        "iva_r": iva_r,
        "iva_a": iva_a,
        "iva_total": iva_total,
        "total_con_iva": total_con_iva,
        "igtf_base": igtf_base,
        "igtf_total": igtf_total,
        "grand_total": grand_total,
        "grand_total_usd": grand_total_usd,
    }


def _request_fiscal(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    allow_tunnel_retry: bool = True,
    timeout: tuple[float, float] = _TIMEOUT_GENERAL,
) -> dict[str, Any]:
    """Envía peticiones hacia `/fiscal{path}` en `Procesador-OCR-remoto`.

    Cuando `allow_tunnel_retry=False` (ej. `/fiscal/emit`), jamás reintenta
    automáticamente para eliminar cualquier riesgo de duplicidad fiscal.
    """
    base_url = obtener_base_url_backend(forzar_refresco=False)
    if not base_url:
        return {
            "ok": False,
            "error": "No se encontró la URL del Gateway Fiscal. Verifique el servidor y el túnel.",
            "error_code": "BACKEND_UNREACHABLE",
            "status_code": 0,
        }

    ruta = path if path.startswith("/") else f"/{path}"
    headers = _construir_headers()
    params_limpios = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    max_attempts = 2 if allow_tunnel_retry else 1

    for intento in range(max_attempts):
        url = f"{base_url}/fiscal{ruta}"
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

            # Respuesta especial de estado dudoso (504 desde Gateway Fiscal tras timeout en TFHKA)
            if resp.status_code == 504:
                try:
                    body_504 = resp.json()
                except Exception:
                    body_504 = {}
                if isinstance(body_504, dict) and body_504.get("status") == "doubtful":
                    return {
                        "ok": False,
                        "doubtful": True,
                        "document_id": body_504.get("document_id"),
                        "error": body_504.get("error")
                        or "Emisión en estado DUDOSO. Use 'Verificar estado en TFHKA'.",
                        "error_code": body_504.get("error_code", "FISCAL_DOUBTFUL_STATE"),
                        "status_code": 504,
                    }

            if allow_tunnel_retry and resp.status_code in _CODIGOS_REINTENTO_LECTURA and intento == 0:
                _cache_url["url"] = None
                nueva_base = obtener_base_url_backend(forzar_refresco=True)
                if nueva_base and nueva_base != base_url:
                    base_url = nueva_base
                    continue

            msg, code = _extraer_error_respuesta(resp)
            if code == "TOKEN_EXPIRED" and intento == 0:
                from src.api import auth_client
                if auth_client.refrescar_tokens_remoto():
                    headers = _construir_headers()
                    resp_retry = _session.request(
                        method=method.upper(),
                        url=url,
                        headers=headers,
                        json=json_body,
                        params=params_limpios or None,
                        timeout=timeout,
                    )
                    if 200 <= resp_retry.status_code < 300:
                        try:
                            data_r = resp_retry.json()
                        except Exception:
                            data_r = None
                        return {"ok": True, "data": data_r, "status_code": resp_retry.status_code}
                    msg, code = _extraer_error_respuesta(resp_retry)
                    resp = resp_retry
            if code in ("ACCOUNT_SUSPENDED", "SESSION_REVOKED"):
                from src.core.session import SessionManager
                SessionManager.cerrar_sesion()
            return {
                "ok": False,
                "error": msg,
                "error_code": code,
                "status_code": resp.status_code,
            }
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            if allow_tunnel_retry and intento == 0:
                _cache_url["url"] = None
                nueva_base = obtener_base_url_backend(forzar_refresco=True)
                if nueva_base and nueva_base != base_url:
                    base_url = nueva_base
                    continue
            if not allow_tunnel_retry:
                return {
                    "ok": False,
                    "doubtful": True,
                    "error": (
                        "Tiempo de espera o corte de red durante la emisión fiscal. "
                        "NO reintente emitir; actualice el historial y use 'Verificar estado en TFHKA'."
                    ),
                    "error_code": "FISCAL_DOUBTFUL_STATE",
                    "status_code": 504 if isinstance(exc, requests.exceptions.Timeout) else 0,
                }
            return {
                "ok": False,
                "error": (
                    "Tiempo de espera agotado al contactar el Gateway Fiscal."
                    if isinstance(exc, requests.exceptions.Timeout)
                    else "Sin conexión con el Gateway Fiscal (túnel inactivo o sin internet)."
                ),
                "error_code": "TIMEOUT" if isinstance(exc, requests.exceptions.Timeout) else "CONNECTION_ERROR",
                "status_code": 0,
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Error inesperado de comunicación fiscal: {exc}",
                "error_code": "CLIENT_ERROR",
                "status_code": 0,
            }

    return {
        "ok": False,
        "error": "No se pudo completar la operación con el Gateway Fiscal.",
        "error_code": "BACKEND_UNREACHABLE",
        "status_code": 0,
    }


# =============================================================================
# OPERACIONES DEL GATEWAY FISCAL TFHKA
# =============================================================================

def obtener_config_tfhka() -> dict[str, Any]:
    return _request_fiscal("GET", "/config", allow_tunnel_retry=True)


def probar_y_guardar_config_tfhka(
    *,
    environment: str,
    username: str,
    password: str,
    default_series: str = "",
    is_spe: bool = False,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Envía credenciales al Gateway Fiscal para probar `/api/Autenticacion` y cifrarlas en BD."""
    payload: dict[str, Any] = {
        "environment": environment,
        "username": username.strip(),
        "password": password,
        "default_series": default_series.strip().upper(),
        "is_spe": bool(is_spe),
    }
    if base_url and base_url.strip():
        payload["base_url"] = base_url.strip().rstrip("/")
    return _request_fiscal(
        "POST",
        "/config/test",
        json_body=payload,
        allow_tunnel_retry=False,
        timeout=(5.0, 25.0),
    )


def asignar_numeraciones_tfhka(
    *,
    doc_type: str,
    series: str,
    start_number: int,
    end_number: int,
) -> dict[str, Any]:
    return _request_fiscal(
        "POST",
        "/numeraciones/assign",
        json_body={
            "doc_type": doc_type,
            "series": series.strip().upper(),
            "start_number": int(start_number),
            "end_number": int(end_number),
        },
        allow_tunnel_retry=False,
    )


def emitir_documento_tfhka(payload: dict[str, Any]) -> dict[str, Any]:
    """Emite un documento fiscal vía Gateway. NUNCA reintenta automáticamente."""
    return _request_fiscal(
        "POST",
        "/emit",
        json_body=payload,
        allow_tunnel_retry=False,
        timeout=_TIMEOUT_EMISION,
    )


def listar_documentos_tfhka(
    *,
    status: str | None = None,
    doc_type: str | None = None,
    payment_status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    return _request_fiscal(
        "GET",
        "/documents",
        params={
            "status": status,
            "doc_type": doc_type,
            "payment_status": payment_status,
            "limit": limit,
            "offset": offset,
        },
        allow_tunnel_retry=True,
    )


def listar_notas_entrega_pendientes_tfhka(limit: int = 50) -> dict[str, Any]:
    """Lista Notas de Entrega EMITIDAS que aún no han sido facturadas ni en v1 ni en TFHKA."""
    return _request_fiscal(
        "GET",
        "/delivery-notes/pending",
        params={"limit": int(limit)},
        allow_tunnel_retry=True,
    )


def convertir_ne_a_factura_tfhka(
    *,
    delivery_note_ids: list[str],
    bcv_rate: str | Decimal | float,
    series: str | None = None,
    payment_condition: str = "Inmediato",
    payments: list[dict[str, Any]] | None = None,
    transfer_conciliated_payments: bool = True,
    force_general_iva_on_exempt: bool = False,
    observations: str = "",
) -> dict[str, Any]:
    """Consolida 1 (1:1) o varias (N:1) Notas de Entrega en una Factura Fiscal REAL TFHKA."""
    body: dict[str, Any] = {
        "delivery_note_ids": delivery_note_ids,
        "bcv_rate": str(bcv_rate),
        "payment_condition": payment_condition,
        "payments": payments or [],
        "transfer_conciliated_payments": bool(transfer_conciliated_payments),
        "force_general_iva_on_exempt": bool(force_general_iva_on_exempt),
        "observations": observations.strip(),
    }
    if series is not None:
        body["series"] = series.strip().upper()
    return _request_fiscal(
        "POST",
        "/from-delivery-notes",
        json_body=body,
        allow_tunnel_retry=False,
        timeout=_TIMEOUT_EMISION,
    )


def registrar_pago_tfhka(
    *,
    document_id: str,
    amount: str | Decimal | float,
    currency: str,
    exchange_rate: str | Decimal | float,
    payment_method: str = "pago_movil",
    reference: str = "",
    bank_or_channel: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Concilia un cobro OCR / Tesorería contra una Factura Fiscal TFHKA."""
    ikey = idempotency_key or str(uuid.uuid4())
    return _request_fiscal(
        "POST",
        f"/documents/{document_id}/payments",
        json_body={
            "idempotency_key": ikey,
            "payment_method": payment_method,
            "currency": currency,
            "exchange_rate": str(exchange_rate),
            "amount": str(amount),
            "reference": reference.strip(),
            "bank_or_channel": bank_or_channel.strip(),
        },
        allow_tunnel_retry=False,
    )


def listar_pagos_tfhka(document_id: str) -> dict[str, Any]:
    return _request_fiscal("GET", f"/documents/{document_id}/payments", allow_tunnel_retry=True)


def reversar_pago_tfhka(payment_id: str, reason: str) -> dict[str, Any]:
    return _request_fiscal(
        "POST",
        f"/payments/{payment_id}/reverse",
        json_body={"reason": reason.strip()},
        allow_tunnel_retry=False,
    )


def obtener_documento_tfhka(document_id: str) -> dict[str, Any]:
    return _request_fiscal("GET", f"/documents/{document_id}", allow_tunnel_retry=True)


def verificar_estado_tfhka(document_id: str) -> dict[str, Any]:
    """Consulta `/fiscal/documents/{id}/verify-status` para resolver estados `doubtful`."""
    return _request_fiscal(
        "POST",
        f"/documents/{document_id}/verify-status",
        allow_tunnel_retry=False,
        timeout=(5.0, 30.0),
    )


def obtener_archivos_tfhka(document_id: str, expires_in: int = 300) -> dict[str, Any]:
    """Solicita URLs firmadas temporales de Supabase Storage para PDF (QR) y XML."""
    return _request_fiscal(
        "GET",
        f"/documents/{document_id}/files",
        params={"expires_in": int(expires_in)},
        allow_tunnel_retry=True,
    )
