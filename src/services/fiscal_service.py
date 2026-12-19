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

_RIF_RE = re.compile(r"^([VEJGC])[-\s]?(\d{6,10})(?:[-\s]?(\d))?$")
_PASSPORT_RE = re.compile(r"^P[-\s]?([A-Z0-9]{6,11})$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def q2(valor: Decimal | str | int) -> Decimal:
    return Decimal(str(valor)).quantize(_Q2, rounding=ROUND_HALF_UP)


def validar_ficha_comprador(cliente: dict[str, Any] | None) -> tuple[bool, list[str]]:
    """Valida visual y localmente la ficha fiscal del comprador antes de habilitar 'Emitir'."""
    if not cliente or not isinstance(cliente, dict):
        return False, ["Seleccione un cliente fiscal."]

    faltantes: list[str] = []
    rif = str(cliente.get("rif") or "").strip().upper()
    m_num = _RIF_RE.fullmatch(rif)
    m_pas = _PASSPORT_RE.fullmatch(rif)
    if not (m_num or m_pas):
        faltantes.append("RIF/ID válido con prefijo V, E, J, G, P o C")
    elif m_num and m_num.group(1) in ("J", "G", "C"):
        digits = f"{m_num.group(2)}{m_num.group(3) or ''}"
        if not (8 <= len(digits) <= 10):
            faltantes.append(f"RIF {m_num.group(1)} debe tener entre 8 y 10 dígitos")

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


def _prorratear_monto_en_cubetas(
    buckets: dict[str, Decimal],
    total_amount: Decimal,
    *,
    cap_to_bucket: bool = False,
) -> dict[str, Decimal]:
    out = {k: _CERO for k in buckets}
    amt = q2(total_amount)
    if amt <= _CERO:
        return out
    total_base = q2(sum(buckets.values(), _CERO))
    if total_base <= _CERO:
        return out
    if cap_to_bucket:
        amt = min(amt, total_base)
    non_zero = [k for k, v in buckets.items() if v > _CERO]
    if len(non_zero) == 1:
        out[non_zero[0]] = amt
        return out
    asignado = _CERO
    for k in non_zero:
        parte = q2(amt * buckets[k] / total_base)
        if cap_to_bucket:
            parte = min(parte, buckets[k])
        out[k] = parte
        asignado = q2(asignado + parte)
    residuo = q2(amt - asignado)
    if residuo != _CERO:
        if cap_to_bucket:
            mayor_k = max(non_zero, key=lambda k: buckets[k] - out[k] if residuo > _CERO else out[k])
        else:
            mayor_k = max(non_zero, key=lambda k: buckets[k])
        out[mayor_k] = q2(out[mayor_k] + residuo)
    return out


def _prorratear_descuento_global(
    buckets: dict[str, Decimal],
    total_discount: Decimal,
) -> dict[str, Decimal]:
    return _prorratear_monto_en_cubetas(buckets, total_discount, cap_to_bucket=True)


def calcular_preview_tfhka(
    items: list[dict[str, Any]],
    *,
    bcv_rate: Decimal,
    currency: str = "VES",
    is_spe: bool = False,
    doc_type: str = "01",
    payments: list[dict[str, Any]] | None = None,
    global_discount: Decimal = _CERO,
    global_surcharge: Decimal = _CERO,
) -> dict[str, Decimal]:
    """Calcula en vivo con `Decimal` exacto el desglose fiscal TFHKA (IVA + Desc./Rec. Global + IGTF)."""
    tasa = Decimal(str(bcv_rate)) if Decimal(str(bcv_rate)) > _CERO else Decimal("1")
    en_divisa = str(currency or "VES").upper() in ("USD", "EUR")

    raw_ves = {"E": _CERO, "P": _CERO, "G": _CERO, "R": _CERO, "A": _CERO}
    iva_line_ves = {"G": _CERO, "R": _CERO, "A": _CERO}

    for it in items:
        cant = Decimal(str(it.get("quantity") or "0"))
        pu = Decimal(str(it.get("unit_price") or "0"))
        disc = Decimal(str(it.get("discount") or "0"))
        tax_code = str(it.get("tax_code") or "G").upper()
        if tax_code not in raw_ves:
            tax_code = "G"
        rate = TAX_RATES_TFHKA.get(tax_code, TAX_RATES_TFHKA["G"])

        if en_divisa:
            bruto_doc = q2(cant * pu)
            neto_doc = max(_CERO, q2(bruto_doc - q2(disc)))
            neto = q2(neto_doc * tasa)
        else:
            bruto = q2(cant * pu)
            neto = max(_CERO, q2(bruto - q2(disc)))

        iva = q2(neto * rate / _CIEN) if rate > _CERO else _CERO
        raw_ves[tax_code] = q2(raw_ves[tax_code] + neto)
        if tax_code in iva_line_ves:
            iva_line_ves[tax_code] = q2(iva_line_ves[tax_code] + iva)

    subtotal_before_disc = q2(sum(raw_ves.values(), _CERO))
    g_disc_in = max(_CERO, q2(global_discount))
    g_disc_ves = q2(g_disc_in * tasa) if en_divisa else g_disc_in
    g_disc_ves = min(g_disc_ves, subtotal_before_disc)

    g_surch_in = max(_CERO, q2(global_surcharge)) if doc_type != "04" else _CERO
    g_surch_ves = q2(g_surch_in * tasa) if en_divisa else g_surch_in

    disc_map = _prorratear_descuento_global(raw_ves, g_disc_ves)
    surch_map = _prorratear_monto_en_cubetas(raw_ves, g_surch_ves, cap_to_bucket=False)
    exempt = q2(raw_ves["E"] - disc_map["E"] + surch_map["E"])
    perceived = q2(raw_ves["P"] - disc_map["P"] + surch_map["P"])
    base_g = q2(raw_ves["G"] - disc_map["G"] + surch_map["G"])
    base_r = q2(raw_ves["R"] - disc_map["R"] + surch_map["R"])
    base_a = q2(raw_ves["A"] - disc_map["A"] + surch_map["A"])
    subtotal = q2(exempt + perceived + base_g + base_r + base_a)

    if g_disc_ves == _CERO and g_surch_ves == _CERO:
        iva_g = iva_line_ves["G"]
        iva_r = iva_line_ves["R"]
        iva_a = iva_line_ves["A"]
    else:
        iva_g = q2(base_g * TAX_RATES_TFHKA["G"] / _CIEN) if base_g > _CERO else _CERO
        iva_r = q2(base_r * TAX_RATES_TFHKA["R"] / _CIEN) if base_r > _CERO else _CERO
        iva_a = q2(base_a * TAX_RATES_TFHKA["A"] / _CIEN) if base_a > _CERO else _CERO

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
        "subtotal_before_discount": subtotal_before_disc,
        "global_discount": g_disc_ves,
        "global_surcharge": g_surch_ves,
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


def calcular_preview_retencion(
    *,
    doc_type: str,
    taxable_base: Decimal,
    total_amount: Decimal,
    tax_rate_pct: Decimal,
    retention_pct: Decimal,
    subtrahend: Decimal = _CERO,
) -> dict[str, Decimal]:
    """Calcula en vivo IVA/ISLR retenido y percibido con `Decimal` exacto."""
    base = max(_CERO, q2(taxable_base))
    total = max(_CERO, q2(total_amount))
    if doc_type == "05":
        iva = q2(base * q2(tax_rate_pct) / _CIEN)
        retenido = q2(iva * q2(retention_pct) / _CIEN)
    else:
        iva = _CERO
        bruto = q2(base * q2(retention_pct) / _CIEN)
        retenido = max(_CERO, q2(bruto - max(_CERO, q2(subtrahend))))
    percibido = max(_CERO, q2(total - retenido))
    return {
        "base": base,
        "iva": iva,
        "retenido": retenido,
        "percibido": percibido,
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


def listar_numeraciones_tfhka(doc_type: str = "", series: str = "") -> dict[str, Any]:
    """Consulta rangos de numeración activos y alerta de umbral bajo en TFHKA."""
    return _request_fiscal(
        "GET",
        "/numeraciones",
        params={"doc_type": doc_type, "series": series.strip().upper()},
        allow_tunnel_retry=True,
    )


def sincronizar_correlativo_tfhka(doc_type: str = "01", series: str = "") -> dict[str, Any]:
    """Sincroniza el correlativo local con `/api/UltimoDocumento` de TFHKA para evitar choques 201."""
    return _request_fiscal(
        "POST",
        "/numeraciones/sync-sequence",
        json_body={"doc_type": doc_type, "series": series.strip().upper()},
        allow_tunnel_retry=False,
    )


def reenviar_correo_tfhka(document_id: str, emails: list[str] | None = None) -> dict[str, Any]:
    """Reenvía por correo electrónico un documento fiscal emitido vía TFHKA."""
    return _request_fiscal(
        "POST",
        f"/documents/{document_id}/resend-email",
        json_body={"emails": [e.strip() for e in (emails or []) if e and e.strip()]},
        allow_tunnel_retry=False,
    )


def anular_documento_tfhka(document_id: str, reason: str) -> dict[str, Any]:
    """Anula un documento anulable según normativa HKA/SENIAT (solo ADMIN)."""
    return _request_fiscal(
        "POST",
        f"/documents/{document_id}/annul",
        json_body={"reason": reason.strip()},
        allow_tunnel_retry=False,
    )


def obtener_resumen_reportes_fiscales(
    *, year: int, month: int, period: str = "ALL"
) -> dict[str, Any]:
    """Obtiene el resumen tributario del período (Libro de Ventas + Retenciones IVA/ISLR)."""
    return _request_fiscal(
        "GET",
        "/reports/summary",
        params={"year": int(year), "month": int(month), "period": period.upper()},
        allow_tunnel_retry=True,
    )


def _descargar_binario_fiscal(
    path: str,
    *,
    params: dict[str, Any],
    default_filename: str,
) -> dict[str, Any]:
    base_url = obtener_base_url_backend(forzar_refresco=False)
    if not base_url:
        return {"ok": False, "error": "Gateway Fiscal no disponible."}
    headers = _construir_headers()
    for intento in range(2):
        url = f"{base_url}/fiscal{path}"
        try:
            resp = _session.get(url, headers=headers, params=params, timeout=(5.0, 30.0))
            if 200 <= resp.status_code < 300:
                cd = resp.headers.get("content-disposition") or ""
                m_fn = re.search(r'filename="?([^";]+)"?', cd)
                fname = m_fn.group(1) if m_fn else default_filename
                return {"ok": True, "bytes": resp.content, "filename": fname}
            if resp.status_code in _CODIGOS_REINTENTO_LECTURA and intento == 0:
                _cache_url["url"] = None
                nueva = obtener_base_url_backend(forzar_refresco=True)
                if nueva and nueva != base_url:
                    base_url = nueva
                    continue
            msg, code = _extraer_error_respuesta(resp)
            if code == "TOKEN_EXPIRED" and intento == 0:
                from src.api import auth_client
                if auth_client.refrescar_tokens_remoto():
                    headers = _construir_headers()
                    continue
            return {"ok": False, "error": msg, "status_code": resp.status_code}
        except Exception as exc:
            if intento == 0:
                _cache_url["url"] = None
                nueva = obtener_base_url_backend(forzar_refresco=True)
                if nueva and nueva != base_url:
                    base_url = nueva
                    continue
            return {"ok": False, "error": f"Error descargando reporte fiscal: {exc}"}
    return {"ok": False, "error": "No se pudo descargar el reporte fiscal."}


def descargar_libro_ventas_seniat(
    *, year: int, month: int, period: str = "ALL", fmt: str = "xlsx"
) -> dict[str, Any]:
    fmt_c = (fmt or "xlsx").strip().lower()
    per_c = (period or "ALL").strip().upper()
    return _descargar_binario_fiscal(
        "/reports/sales-book",
        params={"year": int(year), "month": int(month), "period": per_c, "format": fmt_c},
        default_filename=f"Libro_Ventas_SENIAT_{int(year):04d}_{int(month):02d}_{per_c}.{fmt_c}",
    )


def descargar_txt_retenciones_iva(
    *, year: int, month: int, period: str = "ALL"
) -> dict[str, Any]:
    per_c = (period or "ALL").strip().upper()
    return _descargar_binario_fiscal(
        "/reports/iva-retentions-txt",
        params={"year": int(year), "month": int(month), "period": per_c},
        default_filename=f"Retenciones_IVA_SENIAT_{int(year):04d}_{int(month):02d}_{per_c}.txt",
    )
