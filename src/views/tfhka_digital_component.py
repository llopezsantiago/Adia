# src/views/tfhka_digital_component.py
"""Sub-vista de Facturación Digital The Factory HKA (TFHKA) integrada en Adia.

Incluye:
- Emisión de Facturas (01) con validación visual de ficha fiscal del comprador.
- Soporte de formas de pago (Bs / Divisas / Mixto) y vista previa exacta en Decimal
  (IVA por alícuota G/R/A/E/P, tasa BCV e IGTF 3% solo sobre divisas si is_spe=True).
- Bloqueo estricto del botón 'Emitir' durante estado `sending`.
- Historial con badges (`emitida`, `rechazada`, `dudosa`).
- Regla UX crítica: en estado `doubtful` se deshabilita cualquier reenvío y se muestra
  ÚNICAMENTE el botón 'Verificar estado en TFHKA'.
- Visor/Descarga de PDF (con QR) y XML vía URLs firmadas temporales de Supabase Storage.
- Acción 'Emitir Nota de Crédito' protegida por PIN de Dueño con referencia precargada.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import os
from typing import Any, Callable
import uuid
import flet as ft

from src.api import facturacion_client as api_fact
from src.components.owner_pin_guard import exigir_pin_dueno
from src.components.segmented_tabs import CyberSegmentedTabs
from src.core.session import SessionManager
from src.services import fiscal_service
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BG,
    COLOR_BORDER_SUBTLE,
    COLOR_EXPENSE,
    COLOR_INCOME,
    COLOR_ON_ACCENT,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_WARN,
)
from src.theme.styles import gradiente_glass, gradiente_hero, gradiente_holo
from src.utils.bcv_module import obtener_tasas_bcv_cache, tiene_tasa_bcv_valida
from src.utils.currency_input import (
    decimal_a_mascara_ve,
    formatear_monto_ve,
    parsear_monto_ve,
    vincular_mascara_moneda,
)
from src.utils.feedback import abrir_dialogo, cerrar_dialogo, mostrar_snackbar

_ESTADO_BADGE = {
    "issued": ("EMITIDA", COLOR_INCOME),
    "annulled": ("ANULADO", COLOR_EXPENSE),
    "rejected": ("RECHAZADA", COLOR_EXPENSE),
    "doubtful": ("DUDOSA", COLOR_WARN),
    "sending": ("ENVIANDO", COLOR_ACCENT),
    "draft": ("BORRADOR", COLOR_TEXT_MUTED),
}

_TIPO_LABEL = {
    "01": "FACTURA DIGITAL",
    "02": "NOTA DE CRÉDITO",
    "03": "NOTA DE DÉBITO",
    "04": "GUÍA DE DESPACHO",
    "05": "RETENCIÓN IVA",
    "06": "RETENCIÓN ISLR",
}


def _badge(texto: str, color: str) -> ft.Container:
    return ft.Container(
        content=ft.Text(texto, size=9, weight=ft.FontWeight.BOLD, color=color),
        bgcolor=ft.Colors.with_opacity(0.14, color),
        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
        border_radius=ft.BorderRadius.all(6),
    )


def _fmt_fecha(val: Any) -> str:
    if not val:
        return "Pendiente"
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(val)[:19]


def _fila_kv(label: str, value: str, *, bold: bool = False, color: str | None = None) -> ft.Row:
    return ft.Row(
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        spacing=8,
        controls=[
            ft.Text(
                label,
                size=11,
                weight=ft.FontWeight.BOLD if bold else ft.FontWeight.NORMAL,
                color=color or (ft.Colors.WHITE if bold else COLOR_TEXT_MUTED),
                expand=True,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
            ft.Text(
                value,
                size=11,
                weight=ft.FontWeight.BOLD if bold else ft.FontWeight.W_600,
                color=color or ft.Colors.WHITE,
                no_wrap=True,
            ),
        ],
    )


def _color_estado_cobro(estado: str) -> str:
    e = str(estado or "PENDIENTE").upper()
    if e == "CONCILIADO":
        return COLOR_INCOME
    if e == "ABONADO_PARCIAL":
        return COLOR_ACCENT
    return COLOR_WARN


def crear_modales_tfhka(
    page: ft.Page,
    *,
    estado_ui: dict[str, Any],
    asegurar_negocio_fn: Callable[..., Any],
    abrir_modal_cliente_fn: Callable[..., Any],
    ir_a_cobrar_fn: Callable[[dict[str, Any]], Any] | None = None,
    file_picker: ft.FilePicker | None = None,
) -> dict[str, Any]:
    """Construye y retorna los modales reutilizables TFHKA (emitir, detalle, nota crédito)."""
    es_admin = SessionManager.es_admin()
    borde = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))
    tfhka_state: dict[str, Any] = {
        "config": None,
        "docs": [],
    }

    def _safe_update(ctrl=None):
        try:
            if ctrl is not None:
                ctrl.update()
            elif page is not None:
                page.update()
        except Exception:
            pass

    def _fila_switch_notificar(sw: ft.Switch, texto: str, color: str) -> ft.Container:
        return ft.Container(
            bgcolor=COLOR_SURFACE_HIGH,
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.only(left=10, right=6, top=2, bottom=2),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=8,
                controls=[
                    ft.Icon(ft.Icons.MARK_EMAIL_READ_OUTLINED, size=15, color=color),
                    ft.Text(
                        texto,
                        size=11,
                        weight=ft.FontWeight.W_500,
                        color=COLOR_TEXT_PRIMARY,
                        expand=True,
                        max_lines=2,
                    ),
                    sw,
                ],
            ),
        )

    def _altura_modal(base: int = 460) -> int:
        try:
            h = float(getattr(page, "height", 0) or 0)
            if h > 300:
                return min(base, max(330, int(h * 0.56)))
        except Exception:
            pass
        return base

    # =========================================================================
    # MODAL: EMITIR NOTA DE CRÉDITO TFHKA — TOTAL O PARCIAL (PIN DE DUEÑO)
    # =========================================================================
    def abrir_modal_nc_tfhka(doc_origen: dict[str, Any], on_emitida=None):
        def _abrir_formulario_nc():
            nc_ref_state = {"ref": f"NC-UI-{uuid.uuid4().hex[:16].upper()}"}
            sending_lock_nc = {"active": False}
            items_orig = doc_origen.get("items") or []
            g_disc_orig = Decimal(str(doc_origen.get("global_discount") or "0.00"))
            g_disc_reason_orig = str(doc_origen.get("global_discount_reason") or "").strip()
            g_surch_orig = Decimal(str(doc_origen.get("global_surcharge") or "0.00"))
            g_surch_reason_orig = str(doc_origen.get("global_surcharge_reason") or "").strip()

            seg_modo_nc = CyberSegmentedTabs(
                items=[
                    ("TOTAL", "Anulación Total", None),
                    ("PARCIAL", "Devolución Parcial", None),
                ],
                initial_value="TOTAL",
            )

            # Controles editables por ítem para devolución parcial
            parcial_rows_state: list[dict[str, Any]] = []
            col_parcial_items = ft.Column(spacing=6, visible=False)
            lbl_nc_preview = ft.Text(
                f"Total a acreditar: Bs. {formatear_monto_ve(doc_origen.get('grand_total'))}",
                size=11,
                weight=ft.FontWeight.BOLD,
                color=COLOR_EXPENSE,
            )

            def _recolectar_items_nc() -> list[dict[str, Any]]:
                if (seg_modo_nc.value or "TOTAL") == "TOTAL":
                    return [
                        {
                            "code": str(it.get("code") or f"ITEM-{idx}"),
                            "description": str(it.get("description") or "Ítem"),
                            "quantity": str(it.get("quantity") or "1"),
                            "unit_price": str(it.get("unit_price") or "0.00"),
                            "discount": str(it.get("discount") or "0.00"),
                            "tax_code": str(it.get("tax_code") or "G"),
                        }
                        for idx, it in enumerate(items_orig, start=1)
                    ]
                sel_items: list[dict[str, Any]] = []
                for idx, st in enumerate(parcial_rows_state, start=1):
                    if not st["cb"].value:
                        continue
                    try:
                        q_sel = Decimal(str(st["txt_qty"].value or "0").replace(",", "."))
                    except Exception:
                        q_sel = Decimal("0")
                    q_max = Decimal(str(st["orig"].get("quantity") or "1"))
                    if q_sel <= Decimal("0"):
                        continue
                    q_sel = min(q_sel, q_max)
                    orig_disc = Decimal(str(st["orig"].get("discount") or "0"))
                    prop_disc = fiscal_service.q2(orig_disc * q_sel / q_max) if q_max > 0 else Decimal("0.00")
                    sel_items.append({
                        "code": str(st["orig"].get("code") or f"ITEM-{idx}"),
                        "description": str(st["orig"].get("description") or "Ítem"),
                        "quantity": f"{q_sel:.4f}",
                        "unit_price": str(st["orig"].get("unit_price") or "0.00"),
                        "discount": f"{prop_disc:.2f}",
                        "tax_code": str(st["orig"].get("tax_code") or "G"),
                    })
                return sel_items

            def _recalcular_nc_preview(_ev=None):
                es_parcial = (seg_modo_nc.value or "TOTAL") == "PARCIAL"
                col_parcial_items.visible = es_parcial
                its = _recolectar_items_nc()
                tasa_d = Decimal(str(doc_origen.get("bcv_rate") or "1.0000"))
                gd_use = Decimal("0.00") if es_parcial else g_disc_orig
                gs_use = Decimal("0.00") if es_parcial else g_surch_orig
                prev = fiscal_service.calcular_preview_tfhka(
                    its,
                    bcv_rate=tasa_d,
                    currency="VES",
                    is_spe=False,
                    doc_type="02",
                    global_discount=gd_use,
                    global_surcharge=gs_use,
                )
                lbl_nc_preview.value = (
                    f"Total a acreditar ({len(its)} ítem/s): Bs. {formatear_monto_ve(prev['total_con_iva'])}"
                )
                _safe_update(col_parcial_items)
                _safe_update(lbl_nc_preview)

            for it in items_orig:
                cb_i = ft.Checkbox(value=True, active_color=COLOR_EXPENSE)
                tf_q = ft.TextField(
                    label="Cant.",
                    value=str(it.get("quantity") or "1"),
                    width=76,
                    dense=True,
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=11,
                    keyboard_type=ft.KeyboardType.NUMBER,
                )
                cb_i.on_change = _recalcular_nc_preview
                tf_q.on_change = _recalcular_nc_preview
                parcial_rows_state.append({"orig": it, "cb": cb_i, "txt_qty": tf_q})
                col_parcial_items.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE_HIGH,
                        padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                        border_radius=ft.BorderRadius.all(10),
                        content=ft.Row(
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                cb_i,
                                ft.Column(
                                    expand=True,
                                    spacing=1,
                                    controls=[
                                        ft.Text(
                                            str(it.get("description") or "Ítem"),
                                            size=11,
                                            weight=ft.FontWeight.W_600,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                        ft.Text(
                                            f"Orig: {it.get('quantity')} × Bs. {formatear_monto_ve(it.get('unit_price'))} [{it.get('tax_code')}]",
                                            size=9,
                                            color=COLOR_TEXT_MUTED,
                                        ),
                                    ],
                                ),
                                tf_q,
                            ],
                        ),
                    )
                )

            seg_modo_nc.on_change = _recalcular_nc_preview

            txt_motivo = ft.TextField(
                label="Motivo de anulación / devolución",
                hint_text="Ej. Devolución parcial de mercancía / Error en datos fiscales",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=13,
                multiline=True,
                min_lines=2,
                max_lines=3,
            )
            btn_emitir_nc = ft.FilledButton(
                content=ft.Text("Emitir NC"),
                style=ft.ButtonStyle(
                    bgcolor=COLOR_EXPENSE,
                    color=ft.Colors.WHITE,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                ),
            )

            async def _confirmar_nc(_e):
                if sending_lock_nc["active"]:
                    return
                motivo = (txt_motivo.value or "").strip()
                if len(motivo) < 4:
                    mostrar_snackbar(page, "Indique un motivo fiscal de al menos 4 caracteres.", es_exito=False)
                    return

                items_payload = _recolectar_items_nc()
                if not items_payload:
                    mostrar_snackbar(page, "Seleccione al menos un ítem con cantidad mayor a cero.", es_exito=False)
                    return

                email_orig = str(doc_origen.get("customer_email") or "").strip()
                if not email_orig or "@" not in email_orig:
                    mostrar_snackbar(page, "⚠️ La factura original no tiene un correo fiscal válido registrado.", es_exito=False)
                    return

                sending_lock_nc["active"] = True
                btn_emitir_nc.disabled = True
                btn_emitir_nc.content = ft.Text("Enviando...")
                _safe_update(btn_emitir_nc)

                try:
                    es_parcial = (seg_modo_nc.value or "TOTAL") == "PARCIAL"
                    tasa_d = Decimal(str(doc_origen.get("bcv_rate") or "1.0000"))
                    gd_use = Decimal("0.00") if es_parcial else g_disc_orig
                    gs_use = Decimal("0.00") if es_parcial else g_surch_orig
                    prev_nc = fiscal_service.calcular_preview_tfhka(
                        items_payload,
                        bcv_rate=tasa_d,
                        currency="VES",
                        is_spe=False,
                        doc_type="02",
                        global_discount=gd_use,
                        global_surcharge=gs_use,
                    )
                    total_sin_igtf = prev_nc["total_con_iva"]
                    payload_nc = {
                        "doc_type": "02",
                        "series": str(doc_origen.get("series") or ""),
                        "sale_or_payment_ref": nc_ref_state["ref"],
                        "currency": "VES",
                        "bcv_rate": str(doc_origen.get("bcv_rate") or "1.0000"),
                        "buyer": {
                            "rif": str(doc_origen.get("customer_rif") or ""),
                            "name": str(doc_origen.get("customer_name") or ""),
                            "address": str(doc_origen.get("customer_address") or "Venezuela"),
                            "email": email_orig,
                            "notify": True,
                        },
                        "items": items_payload,
                        "global_discount": f"{gd_use:.2f}",
                        "global_discount_reason": g_disc_reason_orig if gd_use > 0 else "",
                        "global_surcharge": f"{gs_use:.2f}",
                        "global_surcharge_reason": g_surch_reason_orig if gs_use > 0 else "",
                        "payments": [
                            {
                                "method_code": "02",
                                "description": "Pago Movil",
                                "currency": "VES",
                                "amount": f"{total_sin_igtf:.2f}",
                            }
                        ],
                        "affected_document": {
                            "document_id": str(doc_origen["id"]),
                            "reason": motivo,
                        },
                        "observations": f"NC ({seg_modo_nc.value}) sobre Factura #{doc_origen.get('internal_number')} · {motivo}",
                    }

                    res = await asyncio.to_thread(fiscal_service.emitir_documento_tfhka, payload_nc)
                    if res.get("ok"):
                        nc_out = res["data"]
                        cerrar_dialogo(page, dlg_nc)
                        mostrar_snackbar(
                            page,
                            f"✅ Nota de Crédito emitida · N° Control: {nc_out.get('control_number')}",
                            es_exito=True,
                        )
                        if on_emitida:
                            on_emitida()
                    elif res.get("doubtful"):
                        cerrar_dialogo(page, dlg_nc)
                        mostrar_snackbar(
                            page,
                            "⚠️ Estado DUDOSO en TFHKA. Use 'Verificar estado en TFHKA' en el historial.",
                            es_exito=False,
                        )
                        if on_emitida:
                            on_emitida()
                    else:
                        nc_ref_state["ref"] = f"NC-UI-{uuid.uuid4().hex[:16].upper()}"
                        mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error emitiendo NC')}", es_exito=False)
                finally:
                    sending_lock_nc["active"] = False
                    btn_emitir_nc.disabled = False
                    btn_emitir_nc.content = ft.Text("Emitir NC")
                    _safe_update(btn_emitir_nc)

            btn_emitir_nc.on_click = _confirmar_nc

            dlg_nc = ft.AlertDialog(
                bgcolor=COLOR_BG,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
                title=ft.Text("Nota de Crédito TFHKA", size=15, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
                content=ft.Container(
                    width=330,
                    height=_altura_modal(420),
                    content=ft.Column(
                        spacing=10,
                        scroll=ft.ScrollMode.AUTO,
                        controls=[
                            ft.Container(
                                bgcolor=ft.Colors.with_opacity(0.08, COLOR_EXPENSE),
                                border=ft.Border.all(1, ft.Colors.with_opacity(0.35, COLOR_EXPENSE)),
                                border_radius=ft.BorderRadius.all(12),
                                padding=ft.Padding.all(10),
                                content=ft.Column(
                                    spacing=3,
                                    controls=[
                                        ft.Text(
                                            f"Factura afectada: #{doc_origen.get('internal_number')} "
                                            f"(Control: {doc_origen.get('control_number')})",
                                            size=11,
                                            weight=ft.FontWeight.BOLD,
                                            color=COLOR_TEXT_PRIMARY,
                                        ),
                                        ft.Text(
                                            f"Cliente: {doc_origen.get('customer_name')} ({doc_origen.get('customer_rif')})",
                                            size=10,
                                            color=COLOR_TEXT_MUTED,
                                        ),
                                        ft.Text(
                                            f"Monto original: Bs. {formatear_monto_ve(doc_origen.get('grand_total'))}",
                                            size=10,
                                            color=COLOR_TEXT_MUTED,
                                        ),
                                    ],
                                ),
                            ),
                            seg_modo_nc,
                            col_parcial_items,
                            lbl_nc_preview,
                            txt_motivo,
                        ],
                    ),
                ),
                actions=[
                    ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_nc)),
                    btn_emitir_nc,
                ],
            )
            _recalcular_nc_preview()
            abrir_dialogo(page, dlg_nc)

        exigir_pin_dueno(
            page,
            titulo_accion="Autorizar Nota de Crédito",
            descripcion="La Nota de Crédito (total o parcial) ajusta fiscalmente la factura en TFHKA. Ingrese su PIN de Dueño.",
            on_autorizado=_abrir_formulario_nc,
        )

    # =========================================================================
    # MODAL: EMITIR NOTA DE DÉBITO TFHKA (03 — RECARGO / DIFERENCIAL, PIN DUEÑO)
    # =========================================================================
    def abrir_modal_nd_tfhka(doc_origen: dict[str, Any], on_emitida=None):
        def _abrir_formulario_nd():
            nd_ref_state = {"ref": f"ND-UI-{uuid.uuid4().hex[:16].upper()}"}
            sending_lock_nd = {"active": False}
            items_nd: list[dict[str, Any]] = []
            es_spe_nd = bool((tfhka_state.get("config") or {}).get("is_spe", False))
            tasa_bcv_hoy, _ = obtener_tasas_bcv_cache()
            tasa_nd_efectiva = (
                Decimal(str(tasa_bcv_hoy)).quantize(Decimal("0.0001"))
                if tasa_bcv_hoy and tasa_bcv_hoy > 0
                else Decimal(str(doc_origen.get("bcv_rate") or "1.0000"))
            )

            txt_desc_nd = ft.TextField(label="Concepto del recargo / diferencial", border=borde, bgcolor=COLOR_SURFACE_HIGH, text_size=12)
            txt_monto_nd = vincular_mascara_moneda(
                ft.TextField(label="Monto base sin IVA (Bs.)", border=borde, bgcolor=COLOR_SURFACE_HIGH, text_size=12),
                valor_inicial=0,
            )
            seg_tax_nd = CyberSegmentedTabs(
                items=[("G", "G 16%", None), ("R", "R 8%", None), ("A", "A 31%", None), ("E", "E 0%", None)],
                initial_value="G",
            )
            seg_pago_nd = CyberSegmentedTabs(
                items=[("VES", "Bolívares", None), ("USD", "Divisa $", None)],
                initial_value="VES",
            )
            txt_motivo_nd = ft.TextField(
                label="Motivo fiscal de la Nota de Débito",
                hint_text="Ej. Diferencial cambiario / Intereses de mora / Recargo",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                multiline=True,
                min_lines=2,
                max_lines=3,
            )
            col_items_nd = ft.Column(spacing=5)
            lbl_tot_nd = ft.Text("Total ND: Bs. 0,00", size=12, weight=ft.FontWeight.BOLD, color=COLOR_WARN)

            def _refrescar_nd(_ev=None):
                tasa_d = tasa_nd_efectiva
                p_base = fiscal_service.calcular_preview_tfhka(
                    items_nd, bcv_rate=tasa_d, currency="VES", is_spe=es_spe_nd, doc_type="03"
                )
                pagos_nd = []
                if p_base["total_con_iva"] > Decimal("0"):
                    if (seg_pago_nd.value or "VES") == "USD":
                        igtf_e = fiscal_service.q2(p_base["total_con_iva"] * Decimal("0.03")) if es_spe_nd else Decimal("0.00")
                        usd_a = fiscal_service.q2((p_base["total_con_iva"] + igtf_e) / tasa_d) if tasa_d > 0 else Decimal("0.00")
                        pagos_nd = [{"method_code": "09", "description": "Efectivo Divisa", "currency": "USD", "amount": f"{usd_a:.2f}", "exchange_rate": f"{tasa_d:.4f}"}]
                    else:
                        pagos_nd = [{"method_code": "02", "description": "Pago Movil", "currency": "VES", "amount": f"{p_base['total_con_iva']:.2f}"}]
                prev = fiscal_service.calcular_preview_tfhka(
                    items_nd, bcv_rate=tasa_d, currency="VES", is_spe=es_spe_nd, doc_type="03", payments=pagos_nd
                )
                lbl_tot_nd.value = (
                    f"Base: Bs. {formatear_monto_ve(prev['subtotal'])} · "
                    f"IVA: Bs. {formatear_monto_ve(prev['iva_total'])} · "
                    f"IGTF: Bs. {formatear_monto_ve(prev['igtf_total'])} · "
                    f"TOTAL: Bs. {formatear_monto_ve(prev['grand_total'])}"
                )
                _safe_update(lbl_tot_nd)
                return pagos_nd

            seg_pago_nd.on_change = _refrescar_nd

            def _render_items_nd():
                col_items_nd.controls.clear()
                for idx, it_n in enumerate(items_nd):
                    def _rm_nd(_e, i=idx):
                        items_nd.pop(i)
                        _render_items_nd()

                    col_items_nd.controls.append(
                        ft.Container(
                            bgcolor=COLOR_SURFACE_HIGH,
                            padding=ft.Padding.only(left=10, right=4, top=3, bottom=3),
                            border_radius=ft.BorderRadius.all(8),
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Text(
                                        f"• {it_n['description']} — Bs. {formatear_monto_ve(it_n['unit_price'])} [{it_n['tax_code']}]",
                                        size=11,
                                        color=COLOR_TEXT_PRIMARY,
                                        expand=True,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    ft.IconButton(ft.Icons.DELETE_OUTLINE_ROUNDED, icon_size=16, icon_color=COLOR_EXPENSE, on_click=_rm_nd),
                                ],
                            ),
                        )
                    )
                _safe_update(col_items_nd)
                _refrescar_nd()

            def _agregar_nd(_e):
                d = (txt_desc_nd.value or "").strip()
                m = parsear_monto_ve(txt_monto_nd.value)
                if not d or m <= Decimal("0"):
                    mostrar_snackbar(page, "Ingrese concepto y monto mayor a cero.", es_exito=False)
                    return
                items_nd.append({
                    "code": f"ND{len(items_nd) + 1:02d}",
                    "description": d,
                    "quantity": "1.00",
                    "unit_price": f"{m:.2f}",
                    "discount": "0.00",
                    "tax_code": seg_tax_nd.value or "G",
                })
                txt_desc_nd.value = ""
                txt_monto_nd.value = "00,00"
                for c in (txt_desc_nd, txt_monto_nd):
                    _safe_update(c)
                _render_items_nd()

            btn_emitir_nd = ft.FilledButton(
                content=ft.Text("Emitir Nota de Débito"),
                style=ft.ButtonStyle(bgcolor=COLOR_WARN, color=COLOR_ON_ACCENT, shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12))),
            )

            async def _confirmar_nd(_e):
                if sending_lock_nd["active"]:
                    return
                motivo = (txt_motivo_nd.value or "").strip()
                if not items_nd:
                    mostrar_snackbar(page, "Agregue al menos un concepto de recargo.", es_exito=False)
                    return
                if len(motivo) < 4:
                    mostrar_snackbar(page, "Indique el motivo de la Nota de Débito (mín. 4 caracteres).", es_exito=False)
                    return
                email_orig_nd = str(doc_origen.get("customer_email") or "").strip()
                if not email_orig_nd or "@" not in email_orig_nd:
                    mostrar_snackbar(page, "⚠️ La factura original no tiene un correo fiscal válido registrado.", es_exito=False)
                    return
                sending_lock_nd["active"] = True
                btn_emitir_nd.disabled = True
                btn_emitir_nd.content = ft.Text("Enviando...", color=COLOR_ON_ACCENT)
                _safe_update(btn_emitir_nd)
                try:
                    pagos_nd = _refrescar_nd()
                    payload_nd = {
                        "doc_type": "03",
                        "series": str(doc_origen.get("series") or ""),
                        "sale_or_payment_ref": nd_ref_state["ref"],
                        "currency": "VES",
                        "bcv_rate": f"{tasa_nd_efectiva:.4f}",
                        "buyer": {
                            "rif": str(doc_origen.get("customer_rif") or ""),
                            "name": str(doc_origen.get("customer_name") or ""),
                            "address": str(doc_origen.get("customer_address") or "Venezuela"),
                            "email": email_orig_nd,
                            "notify": True,
                        },
                        "items": items_nd,
                        "payments": pagos_nd,
                        "affected_document": {"document_id": str(doc_origen["id"]), "reason": motivo},
                        "observations": f"ND sobre Factura #{doc_origen.get('internal_number')} · {motivo}",
                    }
                    res = await asyncio.to_thread(fiscal_service.emitir_documento_tfhka, payload_nd)
                    if res.get("ok"):
                        cerrar_dialogo(page, dlg_nd)
                        mostrar_snackbar(page, f"✅ Nota de Débito emitida · Control: {res['data'].get('control_number')}", es_exito=True)
                        if on_emitida:
                            on_emitida()
                    elif res.get("doubtful"):
                        cerrar_dialogo(page, dlg_nd)
                        mostrar_snackbar(page, "⚠️ Estado DUDOSO en TFHKA. Use 'Verificar estado en TFHKA'.", es_exito=False)
                        if on_emitida:
                            on_emitida()
                    else:
                        nd_ref_state["ref"] = f"ND-UI-{uuid.uuid4().hex[:16].upper()}"
                        mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error emitiendo ND')}", es_exito=False)
                finally:
                    sending_lock_nd["active"] = False
                    btn_emitir_nd.disabled = False
                    btn_emitir_nd.content = ft.Text("Emitir Nota de Débito", color=COLOR_ON_ACCENT)
                    _safe_update(btn_emitir_nd)

            btn_emitir_nd.on_click = _confirmar_nd
            dlg_nd = ft.AlertDialog(
                bgcolor=COLOR_BG,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
                title=ft.Text("Nota de Débito", size=15, weight=ft.FontWeight.BOLD, color=COLOR_WARN),
                content=ft.Container(
                    width=330,
                    height=_altura_modal(430),
                    content=ft.Column(
                        spacing=10,
                        scroll=ft.ScrollMode.AUTO,
                        controls=[
                            ft.Text(
                                f"Factura afectada: #{doc_origen.get('internal_number')} · {doc_origen.get('customer_name')}",
                                size=11,
                                color=COLOR_TEXT_MUTED,
                            ),
                            txt_desc_nd,
                            txt_monto_nd,
                            seg_tax_nd,
                            ft.OutlinedButton("+ Agregar concepto", on_click=_agregar_nd),
                            col_items_nd,
                            seg_pago_nd,
                            lbl_tot_nd,
                            txt_motivo_nd,
                        ],
                    ),
                ),
                actions=[
                    ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_nd)),
                    btn_emitir_nd,
                ],
            )
            abrir_dialogo(page, dlg_nd)

        exigir_pin_dueno(
            page,
            titulo_accion="Autorizar Nota de Débito",
            descripcion="La Nota de Débito agrega un recargo o diferencial fiscal en TFHKA. Ingrese su PIN de Dueño.",
            on_autorizado=_abrir_formulario_nd,
        )

    # =========================================================================
    # MODAL: REVERSAR PAGO DE FACTURA TFHKA (SOLO ADMIN)
    # =========================================================================
    def abrir_modal_reversar_pago_tfhka(pago: dict[str, Any], on_reversado=None):
        txt_motivo = ft.TextField(
            label="Motivo del reverso",
            hint_text="Ej. Transferencia duplicada / Error de monto",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            multiline=True,
            min_lines=2,
            max_lines=3,
        )
        btn_rev = ft.FilledButton(
            content=ft.Text("Reversar"),
            style=ft.ButtonStyle(
                bgcolor=COLOR_EXPENSE,
                color=ft.Colors.WHITE,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
            ),
        )

        async def _confirmar_rev(_e):
            mot = (txt_motivo.value or "").strip()
            if len(mot) < 4:
                mostrar_snackbar(page, "Indique un motivo de al menos 4 caracteres.", es_exito=False)
                return
            btn_rev.disabled = True
            btn_rev.content = ft.Text("Reversando...")
            _safe_update(btn_rev)
            try:
                res = await asyncio.to_thread(fiscal_service.reversar_pago_tfhka, str(pago["id"]), mot)
                if res.get("ok"):
                    from src.services.treasury_service import reversar_cobro_en_caja_local
                    ok_caja, det_caja = await asyncio.to_thread(
                        reversar_cobro_en_caja_local,
                        payment_id=str(pago["id"]),
                        payment_method=str(pago.get("payment_method") or "pago_movil"),
                        currency=str(pago.get("currency") or "VES"),
                        amount_bs=pago.get("amount_bs") or 0,
                        amount_currency=pago.get("amount_currency") or 0,
                        reference=str(pago.get("reference") or ""),
                        bank_or_channel=str(pago.get("bank_or_channel") or ""),
                        reason=mot,
                    )
                    cerrar_dialogo(page, dlg_rev)
                    msg_rev = (
                        f"✅ Pago reversado · {det_caja}"
                        if ok_caja
                        else f"Pago reversado en factura. Aviso: {det_caja}"
                    )
                    mostrar_snackbar(page, msg_rev, es_exito=True)
                    if on_reversado:
                        on_reversado()
                else:
                    mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error reversando pago')}", es_exito=False)
            finally:
                btn_rev.disabled = False
                btn_rev.content = ft.Text("Reversar")
                _safe_update(btn_rev)

        btn_rev.on_click = _confirmar_rev
        dlg_rev = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title=ft.Text("Reversar Pago", size=15, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
            content=ft.Container(
                width=310,
                content=ft.Column(
                    tight=True,
                    spacing=10,
                    controls=[
                        ft.Text(
                            f"Monto: Bs. {formatear_monto_ve(pago.get('amount_bs'))} · Ref: {pago.get('reference') or 'N/A'}",
                            size=11,
                            color=COLOR_TEXT_MUTED,
                        ),
                        txt_motivo,
                    ],
                ),
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_rev)),
                btn_rev,
            ],
        )
        abrir_dialogo(page, dlg_rev)

    # =========================================================================
    # MODAL: DETALLE DE DOCUMENTO TFHKA (PDF/XML, COBRANZA, VERIFICACIÓN DOUBTFUL, NC)
    # =========================================================================
    def abrir_detalle_tfhka(doc: dict[str, Any], on_refrescar=None):
        status = str(doc.get("status") or "draft").lower()
        doc_type = str(doc.get("doc_type") or "01")
        badge_txt, badge_col = _ESTADO_BADGE.get(status, (status.upper(), COLOR_TEXT_MUTED))
        pay_status = str(doc.get("payment_status") or ("CONCILIADO" if doc_type in ("02", "04", "05", "06") else "PENDIENTE")).upper()
        paid_val = Decimal(str(doc.get("paid_amount_bs") or "0.00"))
        bal_val = Decimal(
            str(
                doc.get("balance_due_bs")
                if doc.get("balance_due_bs") is not None
                else (Decimal("0.00") if doc_type in ("02", "04", "05", "06") else (doc.get("grand_total") or "0.00"))
            )
        )

        lista_pagos_tfhka = ft.Column(
            spacing=6,
            controls=[ft.Text("Cargando pagos conciliados...", size=10, color=COLOR_TEXT_MUTED)],
        )

        async def _cargar_pagos_tfhka():
            if status != "issued":
                lista_pagos_tfhka.controls.clear()
                _safe_update(lista_pagos_tfhka)
                return
            res_p = await asyncio.to_thread(fiscal_service.listar_pagos_tfhka, str(doc["id"]))
            lista_pagos_tfhka.controls.clear()
            if not res_p.get("ok"):
                lista_pagos_tfhka.controls.append(
                    ft.Text(f"⚠️ {res_p.get('error', 'Sin conexión')}", size=10, color=COLOR_TEXT_MUTED)
                )
            else:
                pagos = res_p.get("data") or []
                if not pagos:
                    lista_pagos_tfhka.controls.append(
                        ft.Text("Sin cobros OCR aplicados aún.", size=10, color=COLOR_TEXT_MUTED)
                    )
                for p in pagos:
                    rev = str(p.get("status") or "").upper() == "REVERSADO"
                    btn_r = (
                        ft.IconButton(
                            ft.Icons.UNDO_ROUNDED,
                            tooltip="Reversar pago",
                            icon_size=15,
                            icon_color=COLOR_EXPENSE,
                            on_click=lambda _ev, pi=p: (
                                cerrar_dialogo(page, dlg_det),
                                abrir_modal_reversar_pago_tfhka(pi, on_reversado=on_refrescar),
                            ),
                        )
                        if (es_admin and not rev)
                        else ft.Container()
                    )
                    lista_pagos_tfhka.controls.append(
                        ft.Container(
                            bgcolor=COLOR_SURFACE_HIGH,
                            padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                            border_radius=ft.BorderRadius.all(8),
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Column(
                                        spacing=1,
                                        expand=True,
                                        controls=[
                                            ft.Text(
                                                f"Bs. {formatear_monto_ve(p.get('amount_bs'))} ({p.get('payment_method')})",
                                                size=11,
                                                weight=ft.FontWeight.BOLD,
                                                color=COLOR_TEXT_MUTED if rev else ft.Colors.WHITE,
                                            ),
                                            ft.Text(
                                                f"Ref: {p.get('reference') or 'N/A'} · {p.get('status')}",
                                                size=10,
                                                color=COLOR_EXPENSE if rev else COLOR_TEXT_MUTED,
                                            ),
                                        ],
                                    ),
                                    ft.Row(
                                        spacing=2,
                                        controls=[
                                            _badge("IGTF", COLOR_WARN) if p.get("igtf_applicable") else ft.Container(),
                                            btn_r,
                                        ],
                                    ),
                                ],
                            ),
                        )
                    )
            _safe_update(lista_pagos_tfhka)

        btn_verificar = ft.FilledButton(
            content=ft.Row(
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=6,
                controls=[
                    ft.Icon(ft.Icons.FACT_CHECK_ROUNDED, size=16, color=COLOR_ON_ACCENT),
                    ft.Text("Verificar estado en TFHKA", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                ],
            ),
            height=42,
            expand=True,
            style=ft.ButtonStyle(
                bgcolor=COLOR_WARN,
                color=COLOR_ON_ACCENT,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
            ),
        )

        async def _verificar_estado(_e):
            btn_verificar.disabled = True
            btn_verificar.content = ft.Text("Consultando TFHKA...", color=COLOR_ON_ACCENT)
            _safe_update(btn_verificar)
            try:
                res = await asyncio.to_thread(fiscal_service.verificar_estado_tfhka, str(doc["id"]))
                if res.get("ok"):
                    ver = res["data"]
                    doc_upd = ver.get("document") or {}
                    cerrar_dialogo(page, dlg_det)
                    if doc_upd.get("status") == "issued":
                        mostrar_snackbar(
                            page,
                            f"✅ Confirmado en TFHKA como EMITIDO · N° Control: {doc_upd.get('control_number')}",
                            es_exito=True,
                        )
                    else:
                        mostrar_snackbar(
                            page,
                            f"ℹ️ {ver.get('provider_message') or 'Estado actualizado.'}",
                            es_exito=True,
                        )
                    if on_refrescar:
                        on_refrescar()
                else:
                    mostrar_snackbar(page, f"⚠️ {res.get('error', 'No se pudo consultar TFHKA')}", es_exito=False)
            finally:
                btn_verificar.disabled = False
                btn_verificar.content = ft.Text("Verificar estado en TFHKA", color=COLOR_ON_ACCENT)
                _safe_update(btn_verificar)

        btn_verificar.on_click = _verificar_estado

        archivos_cache: dict[str, dict[str, Any]] = {}

        def _nombre_archivo_doc(tipo: str) -> str:
            pref_map = {
                "01": "Factura",
                "02": "NotaCredito",
                "03": "NotaDebito",
                "04": "GuiaDespacho",
                "05": "RetencionIVA",
                "06": "RetencionISLR",
            }
            pref = pref_map.get(doc_type, "Documento")
            num_limpio = str(doc.get("internal_number") or "0").strip()
            ctrl_limpio = str(doc.get("control_number") or "").strip().replace("/", "-")
            suf = f"_{ctrl_limpio}" if ctrl_limpio else ""
            ext = "pdf" if tipo == "pdf" else "xml"
            return f"{pref}_TFHKA_{num_limpio}{suf}.{ext}"

        def _resolver_carpeta_descargas() -> str:
            try:
                plat = getattr(page, "platform", None)
                es_android = bool(plat and "android" in str(plat).lower())
            except Exception:
                es_android = False

            if es_android:
                for cand in ("/storage/emulated/0/Download", "/sdcard/Download"):
                    if os.path.isdir(cand) and os.access(cand, os.W_OK):
                        return cand

            home = os.path.expanduser("~")
            # Respetar XDG_DOWNLOAD_DIR en Linux (ej. ~/Descargas en español)
            xdg_cfg = os.path.join(home, ".config", "user-dirs.dirs")
            if os.path.isfile(xdg_cfg):
                try:
                    with open(xdg_cfg, "r", encoding="utf-8") as fh:
                        for line in fh:
                            if line.strip().startswith("XDG_DOWNLOAD_DIR="):
                                raw_val = line.split("=", 1)[1].strip().strip('"').strip("'")
                                raw_val = raw_val.replace("$HOME", home)
                                if raw_val and os.path.isdir(raw_val):
                                    return raw_val
                except Exception:
                    pass

            for cand_name in ("Descargas", "Downloads"):
                cand_path = os.path.join(home, cand_name)
                if os.path.isdir(cand_path):
                    return cand_path

            fallback = os.path.join(home, "Downloads")
            os.makedirs(fallback, exist_ok=True)
            return fallback

        async def _obtener_bytes_archivo(tipo: str) -> dict[str, Any] | None:
            cached = archivos_cache.get(tipo)
            if cached and cached.get("bytes"):
                return cached

            res = await asyncio.to_thread(fiscal_service.obtener_archivos_tfhka, str(doc["id"]))
            if not res.get("ok"):
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error obteniendo archivos')}", es_exito=False)
                return None
            files = res["data"] or {}
            url = files.get("pdf_signed_url") if tipo == "pdf" else files.get("xml_signed_url")
            if not url:
                mostrar_snackbar(
                    page,
                    f"⚠️ El archivo {tipo.upper()} aún no está disponible en Storage.",
                    es_exito=False,
                )
                return None

            def _bajar_bytes(u: str) -> bytes:
                import requests as _req
                r = _req.get(u, timeout=20)
                r.raise_for_status()
                return r.content

            try:
                raw_bytes = await asyncio.to_thread(_bajar_bytes, url)
            except Exception as exc_dl:
                mostrar_snackbar(page, f"⚠️ No se pudo descargar el {tipo.upper()}: {exc_dl}", es_exito=False)
                return None

            if not raw_bytes:
                mostrar_snackbar(page, f"⚠️ El archivo {tipo.upper()} descargado está vacío.", es_exito=False)
                return None

            info = {
                "bytes": raw_bytes,
                "filename": _nombre_archivo_doc(tipo),
                "mime": "application/pdf" if tipo == "pdf" else "application/xml",
                "ext": "pdf" if tipo == "pdf" else "xml",
                "url": url,
                "saved_path": None,
            }
            archivos_cache[tipo] = info
            return info

        async def _guardar_en_descargas(info: dict[str, Any]) -> str | None:
            raw_bytes: bytes = info["bytes"]
            filename: str = info["filename"]
            ext: str = info["ext"]

            # 1. Intentar guardado directo en Descargas (Linux/Windows/macOS y Android con permiso)
            try:
                plat = getattr(page, "platform", None)
                es_movil = bool(plat and hasattr(plat, "is_mobile") and plat.is_mobile())
            except Exception:
                es_movil = False

            if not es_movil:
                try:
                    carpeta = _resolver_carpeta_descargas()
                    destino = os.path.join(carpeta, filename)
                    with open(destino, "wb") as f_out:
                        f_out.write(raw_bytes)
                    info["saved_path"] = destino
                    return destino
                except Exception:
                    pass
            else:
                # Android: intentar /storage/emulated/0/Download directo primero
                for cand in ("/storage/emulated/0/Download", "/sdcard/Download"):
                    if os.path.isdir(cand) and os.access(cand, os.W_OK):
                        try:
                            destino = os.path.join(cand, filename)
                            with open(destino, "wb") as f_out:
                                f_out.write(raw_bytes)
                            info["saved_path"] = destino
                            return destino
                        except Exception:
                            break
                # Android 11+ Scoped Storage: usar selector nativo de Descargas vía FilePicker
                if file_picker is not None:
                    try:
                        saved = await file_picker.save_file(
                            dialog_title=f"Guardar {ext.upper()} en Descargas",
                            file_name=filename,
                            src_bytes=raw_bytes,
                            allowed_extensions=[ext],
                        )
                        if saved:
                            info["saved_path"] = str(saved)
                            return str(saved)
                    except Exception:
                        pass

            # Último respaldo: directorio temporal de la app (siempre escribible)
            try:
                import tempfile
                destino_tmp = os.path.join(tempfile.gettempdir(), filename)
                with open(destino_tmp, "wb") as f_out:
                    f_out.write(raw_bytes)
                info["saved_path"] = destino_tmp
                return destino_tmp
            except Exception:
                return None

        async def _descargar_archivo(tipo: str):
            mostrar_snackbar(page, f"Descargando {tipo.upper()}...", es_exito=True, tipo="info", duracion_ms=1800)
            info = await _obtener_bytes_archivo(tipo)
            if not info:
                return
            destino = await _guardar_en_descargas(info)
            if destino:
                nombre_ok = os.path.basename(destino)
                mostrar_snackbar(
                    page,
                    f"✅ Guardado en Descargas: {nombre_ok}",
                    es_exito=True,
                )
            else:
                mostrar_snackbar(
                    page,
                    f"⚠️ No se pudo guardar el archivo {tipo.upper()} en el dispositivo.",
                    es_exito=False,
                )

        async def _compartir_archivo(tipo: str = "pdf"):
            mostrar_snackbar(page, f"Preparando {tipo.upper()} para compartir...", es_exito=True, tipo="info", duracion_ms=1800)
            info = await _obtener_bytes_archivo(tipo)
            if not info:
                return
            # Asegurar copia guardada en Descargas también
            if not info.get("saved_path"):
                await _guardar_en_descargas(info)

            raw_bytes: bytes = info["bytes"]
            filename: str = info["filename"]
            mime: str = info["mime"]
            ctrl_txt = str(doc.get("control_number") or "").strip()
            asunto = f"Comprobante Fiscal #{doc.get('internal_number')}" + (f" · Ctrl {ctrl_txt}" if ctrl_txt else "")
            texto_comp = f"{asunto} — {doc.get('customer_name') or ''}".strip()

            # 1. Hoja nativa de compartir del SO (WhatsApp, Telegram, Gmail, Drive, etc. en Android/iOS)
            try:
                if hasattr(ft, "Share") and hasattr(ft, "ShareFile"):
                    sh = ft.Share()
                    sf = ft.ShareFile.from_bytes(data=raw_bytes, mime_type=mime, name=filename)
                    await sh.share_files(
                        [sf],
                        title=asunto,
                        subject=asunto,
                        text=texto_comp,
                    )
                    mostrar_snackbar(page, f"✅ {tipo.upper()} listo en compartir ({filename})", es_exito=True)
                    return
            except Exception:
                pass

            # 2. En escritorio (donde el SO no tiene hoja Share nativa): abrir el archivo local descargado
            saved_p = info.get("saved_path")
            if saved_p and os.path.isfile(saved_p):
                try:
                    import subprocess
                    import sys as _sys
                    if _sys.platform.startswith("linux"):
                        subprocess.Popen(["xdg-open", saved_p])
                    elif _sys.platform == "darwin":
                        subprocess.Popen(["open", saved_p])
                    elif hasattr(os, "startfile"):
                        os.startfile(saved_p)  # type: ignore[attr-defined]
                    mostrar_snackbar(
                        page,
                        f"✅ Guardado en Descargas y abierto: {filename}",
                        es_exito=True,
                    )
                    return
                except Exception:
                    pass

            mostrar_snackbar(
                page,
                f"✅ Archivo guardado en Descargas: {filename}",
                es_exito=True,
            )

        filas_footer: list[ft.Control] = []

        # REGLA UX CRÍTICA: En estado `doubtful` deshabilitar CUALQUIER reenvío
        # y mostrar ÚNICAMENTE el botón "Verificar estado en TFHKA".
        if status == "doubtful":
            filas_footer.append(
                ft.Container(
                    bgcolor=ft.Colors.with_opacity(0.10, COLOR_WARN),
                    border=ft.Border.all(1, COLOR_WARN),
                    border_radius=ft.BorderRadius.all(10),
                    padding=ft.Padding.all(8),
                    content=ft.Text(
                        "Estado DUDOSO: El reenvío está bloqueado para evitar duplicidad fiscal. "
                        "Verifique el estado real en TFHKA.",
                        size=10,
                        color=COLOR_WARN,
                    ),
                )
            )
            filas_footer.append(ft.Row(controls=[btn_verificar]))
        elif status == "issued":
            if bal_val > Decimal("0.00") and doc_type in ("01", "03") and callable(ir_a_cobrar_fn):
                _pref_cob = "ND" if doc_type == "03" else "FAC"
                doc_para_cobro = {
                    "id": str(doc["id"]),
                    "_source": "tfhka",
                    "doc_type": doc_type,
                    "internal_number": doc.get("internal_number"),
                    "control_number": doc.get("control_number"),
                    "customer_rif": doc.get("customer_rif"),
                    "payment_status": doc.get("payment_status") or "PENDIENTE",
                    "paid_amount_bs": str(doc.get("paid_amount_bs") or "0.00"),
                    "bcv_rate": str(doc.get("bcv_rate") or "0"),
                    "currency": str(doc.get("currency") or "VES"),
                    "igtf_total": str(doc.get("igtf_total") or "0.00"),
                    "payments_json": list(doc.get("payments_json") or []),
                    "numero_documento": f"{_pref_cob} #{doc.get('internal_number')} (Ctrl {doc.get('control_number') or 'OK'})",
                    "cliente_razon_social_snapshot": str(doc.get("customer_name") or "Cliente"),
                    "saldo_pendiente_bs": str(bal_val),
                    "total_bs": str(doc.get("grand_total") or "0.00"),
                }
                filas_footer.append(
                    ft.Row(
                        controls=[
                            ft.FilledButton(
                                content=ft.Row(
                                    alignment=ft.MainAxisAlignment.CENTER,
                                    spacing=6,
                                    tight=True,
                                    controls=[
                                        ft.Icon(ft.Icons.PAYMENTS_OUTLINED, size=16, color=COLOR_ON_ACCENT),
                                        ft.Text("Abonar / Cobrar", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                                    ],
                                ),
                                expand=True,
                                height=40,
                                style=ft.ButtonStyle(
                                    bgcolor=COLOR_INCOME,
                                    color=COLOR_ON_ACCENT,
                                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                                ),
                                on_click=lambda _: (
                                    cerrar_dialogo(page, dlg_det),
                                    ir_a_cobrar_fn(doc_para_cobro),
                                ),
                            )
                        ]
                    )
                )
            filas_footer.append(
                ft.Row(
                    spacing=8,
                    controls=[
                        ft.FilledButton(
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.CENTER,
                                spacing=5,
                                tight=True,
                                controls=[
                                    ft.Icon(ft.Icons.DOWNLOAD_ROUNDED, size=15, color=COLOR_ON_ACCENT),
                                    ft.Text("Guardar PDF", size=11.5, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                                ],
                            ),
                            expand=True,
                            height=38,
                            style=ft.ButtonStyle(
                                bgcolor=COLOR_ACCENT,
                                color=COLOR_ON_ACCENT,
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                            ),
                            on_click=lambda _: page.run_task(_descargar_archivo, "pdf"),
                        ),
                        ft.FilledButton(
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.CENTER,
                                spacing=5,
                                tight=True,
                                controls=[
                                    ft.Icon(ft.Icons.SHARE_ROUNDED, size=15, color=COLOR_ON_ACCENT),
                                    ft.Text("Compartir", size=11.5, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                                ],
                            ),
                            expand=True,
                            height=38,
                            style=ft.ButtonStyle(
                                bgcolor=COLOR_INCOME,
                                color=COLOR_ON_ACCENT,
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                            ),
                            on_click=lambda _: page.run_task(_compartir_archivo, "pdf"),
                        ),
                    ],
                )
            )
            def _abrir_reenviar_correo(_e=None):
                txt_emails = ft.TextField(
                    label="Correo(s) destinatario(s)",
                    value=str(doc.get("customer_email") or ""),
                    hint_text="cliente@empresa.com (separe con coma si hay varios)",
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                )

                async def _enviar_mail(_ev):
                    raw_ems = [em.strip() for em in (txt_emails.value or "").split(",") if em.strip()]
                    if not raw_ems:
                        mostrar_snackbar(page, "Ingrese al menos un correo electrónico.", es_exito=False)
                        return
                    res_m = await asyncio.to_thread(
                        fiscal_service.reenviar_correo_tfhka, str(doc["id"]), raw_ems
                    )
                    if res_m.get("ok"):
                        cerrar_dialogo(page, dlg_mail)
                        mostrar_snackbar(
                            page,
                            f"✅ Documento reenviado a {', '.join(raw_ems)}",
                            es_exito=True,
                        )
                    else:
                        mostrar_snackbar(page, f"⚠️ {res_m.get('error', 'Error enviando correo')}", es_exito=False)

                dlg_mail = ft.AlertDialog(
                    bgcolor=COLOR_BG,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(20)),
                    title=ft.Text("Reenviar por Correo", size=14, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                    content=ft.Container(
                        width=310,
                        content=ft.Column(
                            tight=True,
                            spacing=8,
                            controls=[
                                ft.Text(
                                    f"Control: {doc.get('control_number') or doc.get('internal_number')}",
                                    size=11,
                                    color=COLOR_TEXT_MUTED,
                                ),
                                txt_emails,
                            ],
                        ),
                    ),
                    actions=[
                        ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_mail)),
                        ft.FilledButton(
                            "Enviar",
                            style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                            on_click=_enviar_mail,
                        ),
                    ],
                )
                abrir_dialogo(page, dlg_mail)

            def _abrir_anular_doc(_e=None):
                def _form_anular():
                    txt_mot_ann = ft.TextField(
                        label="Motivo de anulación (obligatorio)",
                        hint_text="Ej. Traslado cancelado por el cliente",
                        border=borde,
                        bgcolor=COLOR_SURFACE_HIGH,
                        text_size=12,
                        multiline=True,
                        min_lines=2,
                        max_lines=3,
                    )

                    async def _confirmar_ann(_ev):
                        mot = (txt_mot_ann.value or "").strip()
                        if len(mot) < 8:
                            mostrar_snackbar(page, "Indique un motivo de al menos 8 caracteres.", es_exito=False)
                            return
                        res_a = await asyncio.to_thread(
                            fiscal_service.anular_documento_tfhka, str(doc["id"]), mot
                        )
                        if res_a.get("ok"):
                            cerrar_dialogo(page, dlg_ann)
                            cerrar_dialogo(page, dlg_det)
                            mostrar_snackbar(page, "✅ Documento anulado ante TFHKA.", es_exito=True)
                            if on_refrescar:
                                on_refrescar()
                        else:
                            mostrar_snackbar(page, f"⚠️ {res_a.get('error', 'No se pudo anular')}", es_exito=False)

                    dlg_ann = ft.AlertDialog(
                        bgcolor=COLOR_BG,
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(20)),
                        title=ft.Text("Anular Documento Fiscal", size=14, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
                        content=ft.Container(
                            width=310,
                            content=ft.Column(
                                tight=True,
                                spacing=8,
                                controls=[
                                    ft.Text(
                                        "Esta acción anulará el documento de forma irreversible en The Factory HKA.",
                                        size=11,
                                        color=COLOR_TEXT_MUTED,
                                    ),
                                    txt_mot_ann,
                                ],
                            ),
                        ),
                        actions=[
                            ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_ann)),
                            ft.FilledButton(
                                "Confirmar Anulación",
                                style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                                on_click=_confirmar_ann,
                            ),
                        ],
                    )
                    abrir_dialogo(page, dlg_ann)

                exigir_pin_dueno(
                    page,
                    titulo_accion="Autorizar Anulación",
                    descripcion="Anular un documento ante la Imprenta Digital requiere PIN de Dueño.",
                    on_autorizado=_form_anular,
                )

            filas_footer.append(
                ft.Row(
                    spacing=8,
                    controls=[
                        ft.OutlinedButton(
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.CENTER,
                                spacing=5,
                                tight=True,
                                controls=[
                                    ft.Icon(ft.Icons.CODE_ROUNDED, size=14, color=COLOR_INCOME),
                                    ft.Text("XML", size=11, weight=ft.FontWeight.BOLD, color=COLOR_INCOME),
                                ],
                            ),
                            expand=True,
                            height=36,
                            style=ft.ButtonStyle(
                                side=ft.BorderSide(1, ft.Colors.with_opacity(0.50, COLOR_INCOME)),
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                            ),
                            on_click=lambda _: page.run_task(_descargar_archivo, "xml"),
                        ),
                        ft.OutlinedButton(
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.CENTER,
                                spacing=5,
                                tight=True,
                                controls=[
                                    ft.Icon(ft.Icons.FORWARD_TO_INBOX_ROUNDED, size=14, color=COLOR_ACCENT),
                                    ft.Text("Correo", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                                ],
                            ),
                            expand=True,
                            height=36,
                            style=ft.ButtonStyle(
                                side=ft.BorderSide(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                            ),
                            on_click=_abrir_reenviar_correo,
                        ),
                        *(
                            [
                                ft.OutlinedButton(
                                    content=ft.Row(
                                        alignment=ft.MainAxisAlignment.CENTER,
                                        spacing=5,
                                        tight=True,
                                        controls=[
                                            ft.Icon(ft.Icons.CANCEL_OUTLINED, size=14, color=COLOR_EXPENSE),
                                            ft.Text("Anular", size=11, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
                                        ],
                                    ),
                                    expand=True,
                                    height=36,
                                    style=ft.ButtonStyle(
                                        side=ft.BorderSide(1, COLOR_EXPENSE),
                                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                                    ),
                                    on_click=_abrir_anular_doc,
                                )
                            ]
                            if (es_admin and doc_type in ("04", "05", "06"))
                            else []
                        ),
                    ],
                )
            )

            if es_admin and doc_type == "01":
                filas_footer.append(
                    ft.Row(
                        spacing=8,
                        controls=[
                            ft.OutlinedButton(
                                content=ft.Row(
                                    alignment=ft.MainAxisAlignment.CENTER,
                                    spacing=5,
                                    tight=True,
                                    controls=[
                                        ft.Icon(ft.Icons.LOCK_OUTLINE_ROUNDED, size=13, color=COLOR_EXPENSE),
                                        ft.Text("Nota Crédito", size=11, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
                                    ],
                                ),
                                expand=True,
                                height=38,
                                style=ft.ButtonStyle(
                                    side=ft.BorderSide(1, COLOR_EXPENSE),
                                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                                ),
                                on_click=lambda _: (
                                    cerrar_dialogo(page, dlg_det),
                                    abrir_modal_nc_tfhka(doc, on_emitida=on_refrescar),
                                ),
                            ),
                            ft.OutlinedButton(
                                content=ft.Row(
                                    alignment=ft.MainAxisAlignment.CENTER,
                                    spacing=5,
                                    tight=True,
                                    controls=[
                                        ft.Icon(ft.Icons.TRENDING_UP_ROUNDED, size=13, color=COLOR_WARN),
                                        ft.Text("Nota Débito", size=11, weight=ft.FontWeight.BOLD, color=COLOR_WARN),
                                    ],
                                ),
                                expand=True,
                                height=38,
                                style=ft.ButtonStyle(
                                    side=ft.BorderSide(1, COLOR_WARN),
                                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                                ),
                                on_click=lambda _: (
                                    cerrar_dialogo(page, dlg_det),
                                    abrir_modal_nd_tfhka(doc, on_emitida=on_refrescar),
                                ),
                            ),
                        ],
                    )
                )

        filas_footer.append(
            ft.Row(
                alignment=ft.MainAxisAlignment.CENTER,
                controls=[
                    ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_det))
                ],
            )
        )

        items_controls = []
        for it in (doc.get("items") or []):
            items_controls.append(
                ft.Container(
                    bgcolor=COLOR_SURFACE_HIGH,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    border_radius=ft.BorderRadius.all(8),
                    content=ft.Column(
                        spacing=2,
                        controls=[
                            _fila_kv(
                                f"{it.get('description')} ({it.get('tax_code')})",
                                f"Bs. {formatear_monto_ve(it.get('line_subtotal'))}",
                                bold=True,
                            ),
                            ft.Text(
                                f"Cant: {it.get('quantity')} × Bs. {formatear_monto_ve(it.get('unit_price'))}"
                                + (f" · Desc: Bs. {formatear_monto_ve(it.get('discount'))}" if Decimal(str(it.get("discount") or "0")) > 0 else ""),
                                size=10,
                                color=COLOR_TEXT_MUTED,
                            ),
                        ],
                    ),
                )
            )

        _serie_det = str(doc.get("series") or "").strip()
        _corr_det = f"{_serie_det}-{doc.get('internal_number')}" if _serie_det else str(doc.get("internal_number") or "")
        _venc_det = ""
        if doc.get("due_date"):
            _raw_v = str(doc.get("due_date") or "").strip()[:10]
            try:
                _venc_det = datetime.strptime(_raw_v, "%Y-%m-%d").strftime("%d/%m/%Y")
            except ValueError:
                _venc_det = _raw_v

        _pagos_decl = doc.get("payments_json") or []
        _lbl_pago_decl = ""
        _col_pago_decl = COLOR_TEXT_PRIMARY
        _ico_pago_decl = ft.Icons.ACCOUNT_BALANCE_ROUNDED
        _LABELS_DET_PAGO = {
            "01": "Depósito (Bs.)",
            "02": "Pago Móvil (Bs.)",
            "03": "Punto de Venta (Bs.)",
            "04": "Tarjeta Crédito (Bs.)",
            "05": "Transferencia (Bs.)",
            "08": "Efectivo Bolívares",
            "09": "Efectivo Divisa (Físico)",
            "10": "Divisa Digital (Zelle)",
            "11": "Divisa Digital (Electrónico)",
        }
        _bcv_det = Decimal(str(doc.get("bcv_rate") or "0"))
        _doc_curr = str(doc.get("currency") or "VES").upper()
        _pref_div_det = "EUR €" if _doc_curr == "EUR" else "US$"
        _filas_desglose_pago: list[ft.Control] = []

        if isinstance(_pagos_decl, list) and _pagos_decl and doc_type in ("01", "03"):
            _cods = {str(p.get("method_code") or "") for p in _pagos_decl if isinstance(p, dict)}
            _tiene_bs = any(c in ("01", "02", "03", "04", "05", "06", "08") for c in _cods)
            _tiene_ef_div = "09" in _cods
            _tiene_dig_div = any(c in ("10", "11") for c in _cods)
            if _tiene_bs and (_tiene_ef_div or _tiene_dig_div):
                _lbl_pago_decl = "Mixto (Bs. + Divisa)"
                _col_pago_decl = COLOR_WARN
                _ico_pago_decl = ft.Icons.CALL_SPLIT_ROUNDED
            elif _tiene_ef_div:
                _lbl_pago_decl = "Efectivo Divisa"
                _col_pago_decl = COLOR_WARN
                _ico_pago_decl = ft.Icons.LOCAL_ATM_ROUNDED
            elif _tiene_dig_div:
                _lbl_pago_decl = "Divisa Digital"
                _col_pago_decl = COLOR_ACCENT
                _ico_pago_decl = ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED
            elif "08" in _cods:
                _lbl_pago_decl = "Efectivo Bolívares"
                _col_pago_decl = COLOR_INCOME
                _ico_pago_decl = ft.Icons.PAYMENTS_ROUNDED
            else:
                _lbl_pago_decl = "Bolívares"
                _col_pago_decl = COLOR_INCOME
                _ico_pago_decl = ft.Icons.ACCOUNT_BALANCE_ROUNDED

            for _p_item in _pagos_decl:
                if not isinstance(_p_item, dict):
                    continue
                _p_cod = str(_p_item.get("method_code") or "").zfill(2)
                _p_curr = str(_p_item.get("currency") or "VES").upper()
                _p_amt = Decimal(str(_p_item.get("amount") or "0"))
                _p_lbl = _LABELS_DET_PAGO.get(_p_cod) or str(_p_item.get("description") or "Pago")
                if _p_curr in ("USD", "EUR"):
                    _p_pref = "EUR €" if _p_curr == "EUR" else "US$"
                    _p_col = COLOR_WARN if _p_cod == "09" else COLOR_ACCENT
                    _p_val_str = f"{_p_pref} {formatear_monto_ve(_p_amt)}"
                else:
                    _p_col = COLOR_INCOME
                    _p_val_str = f"Bs. {formatear_monto_ve(_p_amt)}"
                _filas_desglose_pago.append(
                    _fila_kv(f"{_p_lbl}:", _p_val_str, bold=True, color=_p_col)
                )

        body_controls: list[ft.Control] = [
            ft.Container(
                bgcolor=COLOR_SURFACE_HIGH,
                padding=ft.Padding.all(10),
                border_radius=ft.BorderRadius.all(10),
                content=ft.Column(
                    spacing=3,
                    controls=[
                        _fila_kv("Correlativo Interno:", _corr_det),
                        _fila_kv(
                            "N° de Control TFHKA:",
                            str(doc.get("control_number") or "Sin asignar"),
                            bold=True,
                            color=COLOR_INCOME if doc.get("control_number") else COLOR_WARN,
                        ),
                        _fila_kv("Fecha emisión:", _fmt_fecha(doc.get("issued_at") or doc.get("created_at"))),
                        *([_fila_kv("Vencimiento:", _venc_det)] if _venc_det else []),
                        *([_fila_kv("Forma de pago:", _lbl_pago_decl, bold=True, color=_col_pago_decl)] if _lbl_pago_decl else []),
                        *([_fila_kv("Tasa BCV:", f"Bs. {formatear_monto_ve(doc.get('bcv_rate'))}")] if doc_type not in ("05", "06") else []),
                    ],
                ),
            ),
            *(
                [
                    ft.Container(
                        bgcolor=ft.Colors.with_opacity(0.09, _col_pago_decl),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, _col_pago_decl)),
                        padding=ft.Padding.all(10),
                        border_radius=ft.BorderRadius.all(10),
                        content=ft.Column(
                            spacing=4,
                            controls=[
                                ft.Row(
                                    spacing=6,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    controls=[
                                        ft.Icon(_ico_pago_decl, size=14, color=_col_pago_decl),
                                        ft.Text(
                                            "MONTO A PAGAR POR INSTRUMENTO",
                                            size=9,
                                            weight=ft.FontWeight.BOLD,
                                            color=_col_pago_decl,
                                        ),
                                    ],
                                ),
                                *_filas_desglose_pago,
                            ],
                        ),
                    )
                ]
                if _filas_desglose_pago
                else []
            ),
            ft.Container(
                bgcolor=COLOR_SURFACE_HIGH,
                padding=ft.Padding.all(10),
                border_radius=ft.BorderRadius.all(10),
                content=ft.Column(
                    spacing=2,
                    controls=[
                        ft.Text(
                            "SUJETO RETENIDO (PROVEEDOR)" if doc_type in ("05", "06") else "COMPRADOR",
                            size=9,
                            weight=ft.FontWeight.BOLD,
                            color=COLOR_TEXT_MUTED,
                        ),
                        ft.Text(str(doc.get("customer_name") or ""), size=12, weight=ft.FontWeight.BOLD),
                        ft.Text(f"RIF: {doc.get('customer_rif') or ''}", size=11, color=ft.Colors.WHITE),
                        ft.Text(f"Correo: {doc.get('customer_email') or 'N/A'}", size=10, color=COLOR_TEXT_MUTED),
                    ],
                ),
            ),
        ]

        if status == "annulled":
            body_controls.append(
                ft.Container(
                    bgcolor=ft.Colors.with_opacity(0.10, COLOR_EXPENSE),
                    border=ft.Border.all(1, COLOR_EXPENSE),
                    border_radius=ft.BorderRadius.all(10),
                    padding=ft.Padding.all(8),
                    content=ft.Text(
                        f"DOCUMENTO ANULADO: {doc.get('annulment_reason') or 'Sin motivo registrado'}",
                        size=10,
                        weight=ft.FontWeight.BOLD,
                        color=COLOR_EXPENSE,
                    ),
                )
            )

        if doc.get("error_message"):
            body_controls.append(
                ft.Container(
                    bgcolor=ft.Colors.with_opacity(0.10, COLOR_EXPENSE if status == "rejected" else COLOR_WARN),
                    border=ft.Border.all(1, COLOR_EXPENSE if status == "rejected" else COLOR_WARN),
                    border_radius=ft.BorderRadius.all(10),
                    padding=ft.Padding.all(8),
                    content=ft.Text(
                        str(doc.get("error_message")),
                        size=10,
                        color=COLOR_EXPENSE if status == "rejected" else COLOR_WARN,
                    ),
                )
            )

        extra_meta = doc.get("extra_metadata") or {}
        if doc_type in ("05", "06"):
            ret_lines = extra_meta.get("retention_lines") or []
            ret_controls = [
                ft.Container(
                    bgcolor=COLOR_SURFACE_HIGH,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    border_radius=ft.BorderRadius.all(8),
                    content=ft.Column(
                        spacing=2,
                        controls=[
                            _fila_kv(
                                f"Doc {rl.get('document_type')}-{rl.get('document_number')} (Ctrl {rl.get('control_number')})",
                                f"Ret: Bs. {formatear_monto_ve(rl.get('retained_amount'))}",
                                bold=True,
                                color=COLOR_ACCENT,
                            ),
                            ft.Text(
                                f"Base: Bs. {formatear_monto_ve(rl.get('taxable_base'))} · "
                                f"Retención: {rl.get('retention_pct')}% · Percibido: Bs. {formatear_monto_ve(rl.get('perceived_amount'))}",
                                size=10,
                                color=COLOR_TEXT_MUTED,
                            ),
                        ],
                    ),
                )
                for rl in ret_lines
            ]
            body_controls.extend([
                ft.Text("FACTURAS RETENIDAS", size=10, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                *(ret_controls or [ft.Text("Sin detalle de retención", size=11, color=COLOR_TEXT_MUTED)]),
                ft.Container(
                    gradient=gradiente_hero(),
                    padding=ft.Padding.all(10),
                    border_radius=ft.BorderRadius.all(12),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
                    content=ft.Column(
                        spacing=3,
                        controls=[
                            _fila_kv("Total Base Imponible:", f"Bs. {formatear_monto_ve(doc.get('subtotal'))}"),
                            *([_fila_kv("Total IVA:", f"Bs. {formatear_monto_ve(doc.get('iva_total'))}")] if doc_type == "05" else []),
                            ft.Divider(height=6, color=COLOR_BORDER_SUBTLE),
                            _fila_kv(
                                "TOTAL RETENIDO:",
                                f"Bs. {formatear_monto_ve(doc.get('retention_total') or doc.get('grand_total'))}",
                                bold=True,
                                color=COLOR_ACCENT,
                            ),
                        ],
                    ),
                ),
            ])
        else:
            if doc_type == "04" and isinstance(extra_meta.get("guiaDespacho"), dict):
                gd = extra_meta["guiaDespacho"]
                cond = gd.get("conductor") or {}
                veh = gd.get("vehiculo") or {}
                body_controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE_HIGH,
                        padding=ft.Padding.all(10),
                        border_radius=ft.BorderRadius.all(10),
                        content=ft.Column(
                            spacing=2,
                            controls=[
                                ft.Text("TRANSPORTE Y TRASLADO", size=9, weight=ft.FontWeight.BOLD, color=COLOR_WARN),
                                _fila_kv("Modalidad:", "Guía de Despacho" if str(gd.get("esGuiaDespacho")) == "1" else "Orden de Entrega"),
                                _fila_kv("Motivo:", str(gd.get("motivoTraslado") or "")),
                                _fila_kv("Origen:", str(gd.get("origenProducto") or "")),
                                _fila_kv("Conductor:", f"{cond.get('nombreCompleto') or ''} ({cond.get('tipoIdentificacion') or ''}-{cond.get('numeroIdentificacion') or ''})"),
                                _fila_kv("Vehículo / Placa:", f"{veh.get('tipoVehiculo') or ''} · {veh.get('numeroPlaca') or ''}"),
                            ],
                        ),
                    )
                )

            perc_val = Decimal(str(doc.get("perceived_total") or "0"))
            gdisc_val = Decimal(str(doc.get("global_discount") or "0"))
            gsurch_val = Decimal(str(doc.get("global_surcharge") or "0"))
            resumen_rows: list[ft.Control] = [
                _fila_kv("Exento:", f"Bs. {formatear_monto_ve(doc.get('exempt_total'))}"),
                *([_fila_kv("Percibido (0%):", f"Bs. {formatear_monto_ve(perc_val)}")] if perc_val > 0 else []),
                _fila_kv("Base G (16%):", f"Bs. {formatear_monto_ve(doc.get('taxable_base_g'))}"),
                _fila_kv("Base R (8%):", f"Bs. {formatear_monto_ve(doc.get('taxable_base_r'))}"),
                _fila_kv("Base A (31%):", f"Bs. {formatear_monto_ve(doc.get('taxable_base_a'))}"),
                *([_fila_kv("Desc. Global:", f"- Bs. {formatear_monto_ve(gdisc_val)}", color=COLOR_WARN)] if gdisc_val > 0 else []),
                *([_fila_kv("Recargo Global:", f"+ Bs. {formatear_monto_ve(gsurch_val)}", color=COLOR_ACCENT)] if gsurch_val > 0 else []),
                _fila_kv("Total IVA:", f"Bs. {formatear_monto_ve(doc.get('iva_total'))}"),
                _fila_kv(
                    "IGTF (3% divisas):",
                    f"Bs. {formatear_monto_ve(doc.get('igtf_total'))}",
                    color=COLOR_WARN if Decimal(str(doc.get("igtf_total") or "0")) > 0 else COLOR_TEXT_MUTED,
                ),
                ft.Divider(height=6, color=COLOR_BORDER_SUBTLE),
                _fila_kv(
                    "TOTAL A PAGAR:",
                    f"Bs. {formatear_monto_ve(doc.get('grand_total'))}",
                    bold=True,
                    color=COLOR_ACCENT,
                ),
                *(
                    [
                        _fila_kv(
                            "Equiv. Divisa (BCV):",
                            f"{_pref_div_det} {formatear_monto_ve((Decimal(str(doc.get('grand_total') or '0')) / _bcv_det).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))}",
                            bold=True,
                            color=COLOR_TEXT_PRIMARY,
                        )
                    ]
                    if _bcv_det > Decimal("0")
                    else []
                ),
            ]
            body_controls.extend([
                ft.Text("ÍTEMS", size=10, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                *(items_controls or [ft.Text("Sin ítems", size=11, color=COLOR_TEXT_MUTED)]),
                ft.Container(
                    gradient=gradiente_hero(),
                    padding=ft.Padding.all(10),
                    border_radius=ft.BorderRadius.all(12),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
                    content=ft.Column(spacing=3, controls=resumen_rows),
                ),
            ])

        if status == "issued" and doc_type in ("01", "03"):
            body_controls.extend([
                ft.Divider(height=4, color=COLOR_BORDER_SUBTLE),
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text("COBRANZA Y CONCILIACIÓN", size=10, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                        _badge(pay_status, _color_estado_cobro(pay_status)),
                    ],
                ),
                _fila_kv("Monto Pagado:", f"Bs. {formatear_monto_ve(paid_val)}", color=COLOR_INCOME),
                _fila_kv(
                    "Saldo Pendiente:",
                    f"Bs. {formatear_monto_ve(bal_val)}",
                    bold=True,
                    color=COLOR_WARN if bal_val > Decimal("0") else COLOR_INCOME,
                ),
                *(
                    [
                        _fila_kv(
                            "Saldo en Divisa (BCV):",
                            f"{_pref_div_det} {formatear_monto_ve((bal_val / _bcv_det).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))}",
                            bold=True,
                            color=COLOR_WARN,
                        )
                    ]
                    if (_bcv_det > Decimal("0") and bal_val > Decimal("0"))
                    else []
                ),
                lista_pagos_tfhka,
            ])

        dlg_det = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=6),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=12, top=4),
            title=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Text(_TIPO_LABEL.get(doc_type, "DOCUMENTO"), size=14, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                    _badge(badge_txt, badge_col),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(420),
                content=ft.Column(spacing=8, scroll=ft.ScrollMode.AUTO, controls=body_controls),
            ),
            actions=[
                ft.Container(
                    width=330,
                    content=ft.Column(spacing=8, tight=True, controls=filas_footer),
                )
            ],
        )
        abrir_dialogo(page, dlg_det)
        if page and hasattr(page, "run_task") and status == "issued" and doc_type in ("01", "03"):
            page.run_task(_cargar_pagos_tfhka)

    # =========================================================================
    # MODAL: EMITIR FACTURA DIGITAL TFHKA (VALIDACIÓN FICHA + PAGOS + IGTF)
    # =========================================================================
    def abrir_modal_emitir_tfhka(on_emitido=None):
        tasa_bcv_ok = tiene_tasa_bcv_valida()
        tasa_usd, tasa_eur = obtener_tasas_bcv_cache()
        tasa_ini = tasa_usd if (tasa_bcv_ok and tasa_usd > 0) else 0.0
        tasa_eur_ini = tasa_eur if (tasa_bcv_ok and tasa_eur > 0) else (round(tasa_ini * 1.08, 2) if tasa_ini > 0 else 0.0)
        def _es_spe_actual() -> bool:
            return bool((tfhka_state.get("config") or {}).get("is_spe", False))
        sending_lock = {"active": False}
        items_agregados: list[dict[str, Any]] = []
        emit_ref_state = {"ref": f"FAC-UI-{uuid.uuid4().hex[:16].upper()}"}

        cliente_sel_id: dict[str, str | None] = {
            "val": str(estado_ui["clientes_cache"][0]["id"]) if estado_ui.get("clientes_cache") else None
        }

        lbl_cli_nombre = ft.Text(
            "Seleccionar comprador...",
            size=12,
            weight=ft.FontWeight.W_600,
            color=COLOR_TEXT_PRIMARY,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        lbl_cli_rif = ft.Text(
            "Toca para abrir el directorio fiscal",
            size=10,
            color=COLOR_TEXT_MUTED,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )

        lbl_val_ficha = ft.Text("Seleccione un comprador para validar su ficha fiscal.", size=10, color=COLOR_TEXT_MUTED, expand=True)
        ico_val_ficha = ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=15, color=COLOR_ACCENT)
        banner_ficha = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.06, COLOR_ACCENT),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=10, vertical=7),
            content=ft.Row(spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[ico_val_ficha, lbl_val_ficha]),
        )

        # Preview en vivo
        lbl_sub = ft.Text("Bs. 0,00", size=11, color=COLOR_TEXT_PRIMARY)
        lbl_ex = ft.Text("Bs. 0,00", size=11, color=COLOR_TEXT_PRIMARY)
        lbl_perc = ft.Text("Bs. 0,00", size=11, color=COLOR_TEXT_PRIMARY)
        lbl_gdisc = ft.Text("Bs. 0,00", size=11, color=COLOR_WARN)
        lbl_gsurch = ft.Text("Bs. 0,00", size=11, color=COLOR_ACCENT)
        lbl_iva = ft.Text("Bs. 0,00", size=11, color=COLOR_TEXT_PRIMARY)
        lbl_igtf = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.BOLD, color=COLOR_WARN)
        lbl_tot_bs = ft.Text("Bs. 0,00", size=14, weight=ft.FontWeight.W_800, color=COLOR_ACCENT)
        lbl_tot_usd = ft.Text("US$ 0,00", size=11, color=COLOR_TEXT_MUTED)
        ico_pago_banner = ft.Icon(ft.Icons.ACCOUNT_BALANCE_ROUNDED, size=16, color=COLOR_INCOME)
        lbl_pago_titulo = ft.Text(
            "Pago en Bolívares (Pago Móvil) · Sin IGTF",
            size=11,
            weight=ft.FontWeight.BOLD,
            color=COLOR_INCOME,
            max_lines=2,
        )
        lbl_pago_resumen = ft.Text("Agregue ítems para calcular las formas de pago.", size=10, color=COLOR_TEXT_MUTED, max_lines=2)
        banner_metodo_pago = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.09, COLOR_INCOME),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.42, COLOR_INCOME)),
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            content=ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ico_pago_banner,
                    ft.Column(
                        expand=True,
                        spacing=2,
                        controls=[lbl_pago_titulo, lbl_pago_resumen],
                    ),
                ],
            ),
        )

        seg_moneda_doc = CyberSegmentedTabs(
            items=[
                ("VES", "Bs.", None),
                ("USD", "USD $", None),
                ("EUR", "EUR €", None),
            ],
            initial_value="VES",
        )
        txt_desc_global = vincular_mascara_moneda(
            ft.TextField(
                label="Descuento global (Bs.)",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
            ),
            valor_inicial=0,
            on_valor_cambiado=lambda _v: _refrescar_validacion_y_preview(),
        )
        txt_motivo_desc_global = ft.TextField(
            label="Motivo descuento global (opcional)",
            hint_text="Ej. Descuento comercial 10%",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
        )
        txt_recargo_global = vincular_mascara_moneda(
            ft.TextField(
                label="Recargo global (Bs.)",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
            ),
            valor_inicial=0,
            on_valor_cambiado=lambda _v: _refrescar_validacion_y_preview(),
        )
        txt_motivo_recargo = ft.TextField(
            label="Concepto recargo (opcional)",
            hint_text="Ej. Flete / Delivery / Servicio",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
        )
        sw_notificar_cli = ft.Switch(
            value=True,
            active_color=COLOR_ACCENT,
            scale=0.80,
        )

        btn_emitir = ft.FilledButton(
            content=ft.Text("Emitir"),
            disabled=True,
            style=ft.ButtonStyle(
                bgcolor=COLOR_ACCENT,
                color=COLOR_ON_ACCENT,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
            ),
        )

        def _cliente_actual() -> dict[str, Any] | None:
            cid = cliente_sel_id["val"]
            if not cid:
                return None
            for c in (estado_ui.get("clientes_cache") or []):
                if str(c.get("id")) == str(cid):
                    return c
            return None

        def _sincronizar_tarjeta_comprador():
            cli = _cliente_actual()
            if cli:
                lbl_cli_nombre.value = str(cli.get("razon_social") or "Cliente")
                lbl_cli_nombre.color = COLOR_TEXT_PRIMARY
                lbl_cli_rif.value = f"{cli.get('rif', '')} · {cli.get('tipo_contribuyente', 'ORDINARIO')}"
            else:
                lbl_cli_nombre.value = "Seleccionar comprador..."
                lbl_cli_nombre.color = COLOR_TEXT_MUTED
                lbl_cli_rif.value = "Toca para abrir el directorio fiscal"
            _safe_update(lbl_cli_nombre)
            _safe_update(lbl_cli_rif)

        def _abrir_selector_comprador(_ev=None):
            txt_filtro_cli = ft.TextField(
                hint_text="Buscar por nombre o RIF...",
                prefix_icon=ft.Icons.SEARCH_ROUNDED,
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                dense=True,
                content_padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            )
            col_opciones = ft.Column(spacing=8, scroll=ft.ScrollMode.AUTO)

            def _render_opciones(_e=None):
                q = (txt_filtro_cli.value or "").strip().lower()
                clientes = estado_ui.get("clientes_cache") or []
                filtrados = [
                    c for c in clientes
                    if not q
                    or q in str(c.get("razon_social") or "").lower()
                    or q in str(c.get("rif") or "").lower()
                ]
                col_opciones.controls.clear()
                if not filtrados:
                    col_opciones.controls.append(
                        ft.Container(
                            padding=ft.Padding.symmetric(vertical=24),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Text(
                                "No se encontraron clientes con ese criterio.",
                                size=11,
                                color=COLOR_TEXT_MUTED,
                            ),
                        )
                    )
                for c in filtrados:
                    es_sel = str(c.get("id")) == str(cliente_sel_id["val"])
                    ok_f, _ = fiscal_service.validar_ficha_comprador(c)

                    def _elegir(_ev_click, cid=str(c["id"])):
                        cliente_sel_id["val"] = cid
                        cerrar_dialogo(page, dlg_picker)
                        _sincronizar_tarjeta_comprador()
                        _refrescar_validacion_y_preview()

                    col_opciones.controls.append(
                        ft.Container(
                            gradient=gradiente_holo() if es_sel else gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                            border_radius=ft.BorderRadius.all(14),
                            border=ft.Border.all(
                                1.2 if es_sel else 1,
                                COLOR_ACCENT if es_sel else COLOR_BORDER_SUBTLE,
                            ),
                            ink=True,
                            on_click=_elegir,
                            content=ft.Row(
                                spacing=10,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Container(
                                        width=32,
                                        height=32,
                                        border_radius=ft.BorderRadius.all(10),
                                        bgcolor=ft.Colors.with_opacity(0.16 if es_sel else 0.10, COLOR_ACCENT),
                                        alignment=ft.Alignment(0, 0),
                                        content=ft.Icon(
                                            ft.Icons.CHECK_CIRCLE_ROUNDED if es_sel else ft.Icons.BUSINESS_OUTLINED,
                                            size=17,
                                            color=COLOR_ACCENT,
                                        ),
                                    ),
                                    ft.Column(
                                        expand=True,
                                        spacing=2,
                                        controls=[
                                            ft.Row(
                                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                                spacing=6,
                                                controls=[
                                                    ft.Text(
                                                        str(c.get("razon_social") or ""),
                                                        size=12,
                                                        weight=ft.FontWeight.BOLD,
                                                        color=COLOR_TEXT_PRIMARY,
                                                        expand=True,
                                                        max_lines=1,
                                                        overflow=ft.TextOverflow.ELLIPSIS,
                                                    ),
                                                    _badge(
                                                        "VÁLIDO" if ok_f else "FALTA DATA",
                                                        COLOR_INCOME if ok_f else COLOR_WARN,
                                                    ),
                                                ],
                                            ),
                                            ft.Text(
                                                f"{c.get('rif', '')} · {c.get('email') or 'Sin correo'}",
                                                size=10,
                                                color=COLOR_TEXT_MUTED,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                        )
                    )
                _safe_update(col_opciones)

            txt_filtro_cli.on_change = _render_opciones
            _render_opciones()

            dlg_picker = ft.AlertDialog(
                bgcolor=COLOR_BG,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
                title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
                content_padding=ft.Padding.only(left=16, right=12, top=6, bottom=8),
                actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
                title=ft.Row(
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(
                            width=34,
                            height=34,
                            border_radius=ft.BorderRadius.all(10),
                            gradient=gradiente_holo(),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(ft.Icons.PEOPLE_ALT_ROUNDED, color=COLOR_ACCENT, size=18),
                        ),
                        ft.Column(
                            spacing=1,
                            controls=[
                                ft.Text("Seleccionar Comprador", size=14, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                ft.Text("Directorio Fiscal · SENIAT", size=10, color=COLOR_TEXT_MUTED),
                            ],
                        ),
                    ],
                ),
                content=ft.Container(
                    width=325,
                    height=_altura_modal(360),
                    padding=ft.Padding.only(right=4),
                    content=ft.Column(
                        spacing=10,
                        controls=[
                            txt_filtro_cli,
                            ft.Container(expand=True, content=col_opciones),
                        ],
                    ),
                ),
                actions=[
                    ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_picker)),
                    ft.FilledButton(
                        "+ Nuevo",
                        style=ft.ButtonStyle(
                            bgcolor=COLOR_ACCENT,
                            color=COLOR_ON_ACCENT,
                            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                        ),
                        on_click=lambda _: (
                            cerrar_dialogo(page, dlg_picker),
                            abrir_modal_cliente_fn(
                                cliente_edit=None,
                                on_guardado=lambda: page.run_task(_cargar_clientes_y_cfg, True),
                            ),
                        ),
                    ),
                ],
            )
            abrir_dialogo(page, dlg_picker)

        btn_selector_comprador = ft.Container(
            bgcolor=COLOR_SURFACE_HIGH,
            border_radius=ft.BorderRadius.all(12),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
            padding=ft.Padding.symmetric(horizontal=10, vertical=9),
            ink=True,
            on_click=_abrir_selector_comprador,
            content=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=30,
                        height=30,
                        border_radius=ft.BorderRadius.all(8),
                        bgcolor=ft.Colors.with_opacity(0.14, COLOR_ACCENT),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.BUSINESS_OUTLINED, size=16, color=COLOR_ACCENT),
                    ),
                    ft.Column(
                        expand=True,
                        spacing=1,
                        controls=[lbl_cli_nombre, lbl_cli_rif],
                    ),
                    ft.Icon(ft.Icons.UNFOLD_MORE_ROUNDED, size=18, color=COLOR_TEXT_MUTED),
                ],
            ),
        )
        _sincronizar_tarjeta_comprador()

        seg_condicion_pago = CyberSegmentedTabs(
            items=[
                ("Inmediato", "Contado", None),
                ("Crédito", "Crédito", None),
            ],
            initial_value="Inmediato",
        )
        txt_fecha_venc = ft.TextField(
            label="Fecha vencimiento (DD/MM/YYYY)",
            value=(datetime.now() + timedelta(days=15)).strftime("%d/%m/%Y"),
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
        )

        def _fijar_plazo_dias(dias: int):
            txt_fecha_venc.value = (datetime.now() + timedelta(days=dias)).strftime("%d/%m/%Y")
            _safe_update(txt_fecha_venc)

        wrap_credito = ft.Container(
            visible=False,
            content=ft.Column(
                spacing=6,
                controls=[
                    ft.Row(
                        spacing=6,
                        controls=[
                            ft.OutlinedButton("7 días", expand=True, height=30, on_click=lambda _: _fijar_plazo_dias(7)),
                            ft.OutlinedButton("15 días", expand=True, height=30, on_click=lambda _: _fijar_plazo_dias(15)),
                            ft.OutlinedButton("30 días", expand=True, height=30, on_click=lambda _: _fijar_plazo_dias(30)),
                        ],
                    ),
                    txt_fecha_venc,
                ],
            ),
        )

        seg_modo_pago = CyberSegmentedTabs(
            items=[
                ("VES", "Bolívares", None),
                ("USD", "Divisa", None),
                ("MIX", "Mixto", None),
            ],
            initial_value="VES",
        )

        dd_metodo_bs = ft.Dropdown(
            label="Instrumento en Bolívares",
            value="02",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            options=[
                ft.dropdown.Option("02", "Pago Móvil"),
                ft.dropdown.Option("05", "Transferencia Bancaria"),
                ft.dropdown.Option("03", "Punto de Venta (Débito)"),
                ft.dropdown.Option("04", "Tarjeta de Crédito"),
                ft.dropdown.Option("08", "Efectivo Bolívares"),
                ft.dropdown.Option("01", "Depósito en Cuenta"),
            ],
        )
        dd_metodo_div = ft.Dropdown(
            label="Instrumento en Divisas",
            value="09",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            visible=False,
            options=[
                ft.dropdown.Option("09", "Efectivo Divisa"),
                ft.dropdown.Option("10", "Zelle / Transferencia Divisa"),
                ft.dropdown.Option("11", "Pago Electrónico Divisa"),
            ],
        )
        _LABELS_METODO_PAGO = {
            "01": "Deposito en Cuenta",
            "02": "Pago Movil",
            "03": "Tarjeta de Debito",
            "04": "Tarjeta de Credito",
            "05": "Transferencia Bancaria",
            "08": "Efectivo Bolivares",
            "09": "Efectivo Divisa",
            "10": "Transferencia Divisa / Zelle",
            "11": "Pago Electronico Divisa",
        }

        txt_monto_usd_mix = vincular_mascara_moneda(
            ft.TextField(
                label="Porción pagada en Divisa ($/€)",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                visible=False,
            ),
            valor_inicial=0,
            on_valor_cambiado=lambda _v: _refrescar_validacion_y_preview(),
        )
        wrap_monto_usd_mix = ft.Container(
            padding=ft.Padding.only(top=2),
            visible=False,
            content=txt_monto_usd_mix,
        )

        txt_tasa = vincular_mascara_moneda(
            ft.TextField(
                label="Tasa BCV oficial (Bs/USD)",
                helper=None if tasa_bcv_ok else "⚠️ Tasa BCV no sincronizada — ingrese la tasa oficial del día",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
            ),
            valor_inicial=tasa_ini,
            on_valor_cambiado=lambda _v: _refrescar_validacion_y_preview(),
        )

        def _construir_pagos_preview(tasa_dec: Decimal, total_con_iva: Decimal) -> list[dict[str, Any]]:
            es_spe_now = _es_spe_actual()
            modo = seg_modo_pago.value or "VES"
            mon_doc_actual = seg_moneda_doc.value or "VES"
            mon_div = "EUR" if mon_doc_actual == "EUR" else "USD"
            cod_bs = dd_metodo_bs.value or "02"
            desc_bs = _LABELS_METODO_PAGO.get(cod_bs, "Pago Movil")
            cod_div = dd_metodo_div.value or "09"
            desc_div = _LABELS_METODO_PAGO.get(cod_div, "Efectivo Divisa")

            if total_con_iva <= Decimal("0"):
                return []
            if modo == "VES":
                return [{
                    "method_code": cod_bs,
                    "description": desc_bs,
                    "currency": "VES",
                    "amount": f"{total_con_iva:.2f}",
                }]
            if modo == "USD":
                igtf_est = (
                    fiscal_service.q2(total_con_iva * Decimal("0.03"))
                    if es_spe_now
                    else Decimal("0.00")
                )
                total_pagar = fiscal_service.q2(total_con_iva + igtf_est)
                div_amt = fiscal_service.q2(total_pagar / tasa_dec) if tasa_dec > 0 else Decimal("0.00")
                return [{
                    "method_code": cod_div,
                    "description": desc_div,
                    "currency": mon_div,
                    "amount": f"{div_amt:.2f}",
                    "exchange_rate": f"{tasa_dec:.4f}",
                }]

            # Modo MIX: porción divisa (topada al total) + resto en Bs (incluyendo IGTF 3% sobre la porción divisa)
            div_parcial = parsear_monto_ve(txt_monto_usd_mix.value)
            if div_parcial <= Decimal("0"):
                return [{
                    "method_code": cod_bs,
                    "description": desc_bs,
                    "currency": "VES",
                    "amount": f"{total_con_iva:.2f}",
                }]
            div_bs_raw = fiscal_service.q2(div_parcial * tasa_dec)
            base_igtf = min(div_bs_raw, total_con_iva)
            igtf_est = fiscal_service.q2(base_igtf * Decimal("0.03")) if es_spe_now else Decimal("0.00")
            total_pagar = fiscal_service.q2(total_con_iva + igtf_est)
            div_max = fiscal_service.q2(total_pagar / tasa_dec) if tasa_dec > 0 else Decimal("0.00")
            div_efectivo = min(div_parcial, div_max)
            div_bs = fiscal_service.q2(div_efectivo * tasa_dec)
            bs_resto = max(Decimal("0.00"), fiscal_service.q2(total_pagar - div_bs))
            pagos = [{
                "method_code": cod_div,
                "description": desc_div,
                "currency": mon_div,
                "amount": f"{div_efectivo:.2f}",
                "exchange_rate": f"{tasa_dec:.4f}",
            }]
            if bs_resto > Decimal("0"):
                pagos.append({
                    "method_code": cod_bs,
                    "description": desc_bs,
                    "currency": "VES",
                    "amount": f"{bs_resto:.2f}",
                })
            return pagos

        # Constructor de ítems con descuento por ítem y alícuotas TFHKA (G, R, A, E, P)
        txt_desc = ft.TextField(label="Descripción", border=borde, bgcolor=COLOR_SURFACE_HIGH, text_size=12)
        txt_cant = ft.TextField(label="Cant.", value="1", keyboard_type=ft.KeyboardType.NUMBER, border=borde, bgcolor=COLOR_SURFACE_HIGH, text_size=12, expand=1)
        txt_pu = vincular_mascara_moneda(
            ft.TextField(label="P.U. sin IVA (Bs.)", border=borde, bgcolor=COLOR_SURFACE_HIGH, text_size=12, expand=2),
            valor_inicial=0,
        )
        txt_desc_item = vincular_mascara_moneda(
            ft.TextField(label="Descuento ítem (Bs.)", border=borde, bgcolor=COLOR_SURFACE_HIGH, text_size=12),
            valor_inicial=0,
        )
        seg_tax = CyberSegmentedTabs(
            items=[
                ("G", "G 16%", None),
                ("R", "R 8%", None),
                ("A", "A 31%", None),
                ("E", "E 0%", None),
                ("P", "P 0%", None),
            ],
            initial_value="G",
        )

        def _refrescar_validacion_y_preview(_ev=None):
            cli = _cliente_actual()
            ficha_ok, faltantes = fiscal_service.validar_ficha_comprador(cli)
            if ficha_ok and cli:
                lbl_val_ficha.value = f"Ficha fiscal válida · {cli['rif']} · {cli['email']}"
                lbl_val_ficha.color = COLOR_INCOME
                ico_val_ficha.icon = ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
                ico_val_ficha.color = COLOR_INCOME
                banner_ficha.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_INCOME))
            else:
                lbl_val_ficha.value = "Ficha incompleta: " + ", ".join(faltantes)
                lbl_val_ficha.color = COLOR_EXPENSE
                ico_val_ficha.icon = ft.Icons.WARNING_AMBER_ROUNDED
                ico_val_ficha.color = COLOR_EXPENSE
                banner_ficha.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_EXPENSE))

            modo = seg_modo_pago.value or "VES"
            es_credito = (seg_condicion_pago.value or "Inmediato") == "Crédito"
            wrap_credito.visible = es_credito
            dd_metodo_bs.visible = modo in ("VES", "MIX")
            dd_metodo_div.visible = modo in ("USD", "MIX")
            txt_monto_usd_mix.visible = modo == "MIX"
            wrap_monto_usd_mix.visible = modo == "MIX"

            mon_doc = seg_moneda_doc.value or "VES"
            sim_doc = "EUR €" if mon_doc == "EUR" else ("USD $" if mon_doc == "USD" else "Bs.")
            txt_tasa.label = "Tasa BCV oficial (Bs/EUR)" if mon_doc == "EUR" else "Tasa BCV oficial (Bs/USD)"
            tasa_dec = parsear_monto_ve(txt_tasa.value)
            if tasa_dec <= Decimal("0"):
                tasa_dec = Decimal("1")

            txt_pu.label = f"P.U. sin IVA ({sim_doc})"
            txt_desc_item.label = f"Descuento ítem ({sim_doc})"
            txt_desc_global.label = f"Descuento global ({sim_doc})"
            txt_recargo_global.label = f"Recargo global ({sim_doc})"
            g_disc_val = parsear_monto_ve(txt_desc_global.value)
            g_surch_val = parsear_monto_ve(txt_recargo_global.value)

            es_spe_now = _es_spe_actual()
            prev_base = fiscal_service.calcular_preview_tfhka(
                items_agregados,
                bcv_rate=tasa_dec,
                currency=mon_doc,
                is_spe=es_spe_now,
                payments=[],
                global_discount=g_disc_val,
                global_surcharge=g_surch_val,
            )
            pagos_calc = _construir_pagos_preview(tasa_dec, prev_base["total_con_iva"])
            prev = fiscal_service.calcular_preview_tfhka(
                items_agregados,
                bcv_rate=tasa_dec,
                currency=mon_doc,
                is_spe=es_spe_now,
                payments=pagos_calc,
                global_discount=g_disc_val,
                global_surcharge=g_surch_val,
            )

            lbl_sub.value = f"Bs. {formatear_monto_ve(prev['subtotal'])}"
            lbl_ex.value = f"Bs. {formatear_monto_ve(prev['exempt_total'])}"
            lbl_perc.value = f"Bs. {formatear_monto_ve(prev['perceived_total'])}"
            lbl_gdisc.value = f"- Bs. {formatear_monto_ve(prev['global_discount'])}" if prev["global_discount"] > Decimal("0") else "Bs. 0,00"
            lbl_gsurch.value = f"+ Bs. {formatear_monto_ve(prev['global_surcharge'])}" if prev["global_surcharge"] > Decimal("0") else "Bs. 0,00"
            desglose_iva = []
            if prev["iva_g"] > Decimal("0"):
                desglose_iva.append(f"G:{formatear_monto_ve(prev['iva_g'])}")
            if prev["iva_r"] > Decimal("0"):
                desglose_iva.append(f"R:{formatear_monto_ve(prev['iva_r'])}")
            if prev["iva_a"] > Decimal("0"):
                desglose_iva.append(f"A:{formatear_monto_ve(prev['iva_a'])}")
            suf_iva = f" ({' · '.join(desglose_iva)})" if len(desglose_iva) > 1 else ""
            lbl_iva.value = f"Bs. {formatear_monto_ve(prev['iva_total'])}{suf_iva}"
            lbl_igtf.value = f"Bs. {formatear_monto_ve(prev['igtf_total'])}" + (" (SPE)" if es_spe_now else " (No SPE)")
            lbl_tot_bs.value = f"Bs. {formatear_monto_ve(prev['grand_total'])}"
            pref_ref = "EUR €" if mon_doc == "EUR" else "US$"
            lbl_tot_usd.value = f"{pref_ref} {formatear_monto_ve(prev['grand_total_usd'])}"

            # Anuncio claro y destacado del tipo de pago (Bolívares / Efectivo / Divisa Digital / Mixto)
            cod_bs_now = dd_metodo_bs.value or "02"
            cod_div_now = dd_metodo_div.value or "09"
            igtf_tag = "Aplica IGTF 3% (SPE)" if es_spe_now else "Sin IGTF (No SPE)"
            if modo == "VES":
                if cod_bs_now == "08":
                    p_tit = "Pago en Efectivo Bolívares · Exento de IGTF (0%)"
                    p_ico = ft.Icons.PAYMENTS_ROUNDED
                else:
                    p_tit = f"Pago en Bolívares ({_LABELS_METODO_PAGO.get(cod_bs_now, 'Banco')}) · Exento de IGTF (0%)"
                    p_ico = ft.Icons.ACCOUNT_BALANCE_ROUNDED
                p_col = COLOR_INCOME
            elif modo == "USD":
                if cod_div_now == "09":
                    p_tit = f"Pago en Efectivo Divisa · {igtf_tag}"
                    p_ico = ft.Icons.LOCAL_ATM_ROUNDED
                    p_col = COLOR_WARN
                else:
                    p_tit = f"Pago en Divisa Digital ({_LABELS_METODO_PAGO.get(cod_div_now, 'Digital')}) · {igtf_tag}"
                    p_ico = ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED
                    p_col = COLOR_ACCENT
            else:
                div_lbl_m = "Efectivo Divisa" if cod_div_now == "09" else "Divisa Digital"
                bs_lbl_m = "Efectivo Bs." if cod_bs_now == "08" else "Bolívares"
                p_tit = f"Pago Mixto ({bs_lbl_m} + {div_lbl_m}) · {'IGTF 3% solo sobre divisa' if es_spe_now else 'Sin IGTF'}"
                p_ico = ft.Icons.CALL_SPLIT_ROUNDED
                p_col = COLOR_WARN

            ico_pago_banner.icon = p_ico
            ico_pago_banner.color = p_col
            lbl_pago_titulo.value = p_tit
            lbl_pago_titulo.color = p_col
            banner_metodo_pago.bgcolor = ft.Colors.with_opacity(0.09, p_col)
            banner_metodo_pago.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, p_col))

            if pagos_calc:
                partes = [f"{p['description']}: {p['currency']} {formatear_monto_ve(p['amount'])}" for p in pagos_calc]
                cond_txt = f"A CRÉDITO (Vence {txt_fecha_venc.value}) · " if es_credito else "DE CONTADO · "
                lbl_pago_resumen.value = cond_txt + " · ".join(partes)
            else:
                lbl_pago_resumen.value = "Agregue ítems para ver el monto exacto por forma de pago."

            btn_emitir.disabled = sending_lock["active"] or (not ficha_ok) or (len(items_agregados) == 0)

            for c in (
                banner_ficha,
                wrap_credito,
                dd_metodo_bs,
                dd_metodo_div,
                wrap_monto_usd_mix,
                txt_monto_usd_mix,
                txt_tasa,
                txt_pu,
                txt_desc_item,
                txt_desc_global,
                txt_recargo_global,
                lbl_sub,
                lbl_ex,
                lbl_perc,
                lbl_gdisc,
                lbl_gsurch,
                lbl_iva,
                lbl_igtf,
                lbl_tot_bs,
                lbl_tot_usd,
                banner_metodo_pago,
                btn_emitir,
            ):
                _safe_update(c)

        def _al_cambiar_moneda(_ev=None):
            mon_sel = seg_moneda_doc.value or "VES"
            if mon_sel == "EUR":
                txt_tasa.value = decimal_a_mascara_ve(tasa_eur_ini)
            else:
                txt_tasa.value = decimal_a_mascara_ve(tasa_ini)
            _render_items()

        seg_condicion_pago.on_change = _refrescar_validacion_y_preview
        seg_modo_pago.on_change = _refrescar_validacion_y_preview
        seg_moneda_doc.on_change = _al_cambiar_moneda
        dd_metodo_bs.on_select = _refrescar_validacion_y_preview
        dd_metodo_div.on_select = _refrescar_validacion_y_preview

        col_items = ft.Column(spacing=6)

        def _prefijo_moneda_doc() -> str:
            m = seg_moneda_doc.value or "VES"
            if m == "USD":
                return "$ "
            if m == "EUR":
                return "€ "
            return "Bs. "

        def _render_items():
            col_items.controls.clear()
            pref_mon = _prefijo_moneda_doc()
            for idx, it in enumerate(items_agregados):
                def _rm(_e, i=idx):
                    items_agregados.pop(i)
                    _render_items()

                col_items.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE_HIGH,
                        padding=ft.Padding.only(left=10, right=4, top=4, bottom=4),
                        border_radius=ft.BorderRadius.all(10),
                        content=ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Column(
                                    expand=True,
                                    spacing=1,
                                    controls=[
                                        ft.Text(it["description"], size=11, weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                        ft.Text(
                                            f"{it['quantity']} × {pref_mon}{formatear_monto_ve(it['unit_price'])} · [{it['tax_code']}]"
                                            + (f" · Desc {pref_mon}{formatear_monto_ve(it['discount'])}" if Decimal(it["discount"]) > 0 else ""),
                                            size=10,
                                            color=COLOR_TEXT_MUTED,
                                        ),
                                    ],
                                ),
                                ft.IconButton(ft.Icons.DELETE_OUTLINE_ROUNDED, icon_size=16, icon_color=COLOR_EXPENSE, on_click=_rm),
                            ],
                        ),
                    )
                )
            _safe_update(col_items)
            _refrescar_validacion_y_preview()

        def _agregar_item(_e):
            pref_mon = _prefijo_moneda_doc()
            mon_lbl = (seg_moneda_doc.value or "VES")
            d = (txt_desc.value or "").strip()
            try:
                cant = Decimal(str(txt_cant.value or "0").replace(",", "."))
                pu = parsear_monto_ve(txt_pu.value)
                disc = parsear_monto_ve(txt_desc_item.value)
                if not d or cant <= 0 or pu <= 0 or disc < 0:
                    raise ValueError()
            except Exception:
                mostrar_snackbar(page, f"Complete descripción, cantidad (>0) y precio en {mon_lbl}.", es_exito=False)
                return
            bruto_item = fiscal_service.q2(cant * pu)
            if disc > bruto_item:
                mostrar_snackbar(
                    page,
                    f"⚠️ El descuento ({pref_mon}{formatear_monto_ve(disc)}) no puede superar el subtotal del ítem ({pref_mon}{formatear_monto_ve(bruto_item)}).",
                    es_exito=False,
                )
                return
            items_agregados.append({
                "code": f"P{len(items_agregados) + 1:03d}",
                "description": d,
                "quantity": f"{cant:.2f}",
                "unit_price": f"{pu:.2f}",
                "discount": f"{disc:.2f}",
                "tax_code": seg_tax.value or "G",
            })
            txt_desc.value = ""
            txt_cant.value = "1"
            txt_pu.value = "00,00"
            txt_desc_item.value = "00,00"
            for c in (txt_desc, txt_cant, txt_pu, txt_desc_item):
                _safe_update(c)
            _render_items()

        async def _emitir_click(_e):
            if sending_lock["active"]:
                return
            cli = _cliente_actual()
            ok_f, falt = fiscal_service.validar_ficha_comprador(cli)
            if not ok_f or not cli:
                mostrar_snackbar(page, "⚠️ Complete la ficha fiscal: " + ", ".join(falt), es_exito=False)
                return
            if not items_agregados:
                mostrar_snackbar(page, "⚠️ Agregue al menos un ítem.", es_exito=False)
                return
            tasa_dec = parsear_monto_ve(txt_tasa.value)
            if tasa_dec <= Decimal("0"):
                mostrar_snackbar(page, "⚠️ Ingrese una tasa BCV válida.", es_exito=False)
                return

            # Bloqueo inmediato anti-doble clic mientras el estado es `sending`
            sending_lock["active"] = True
            btn_emitir.disabled = True
            btn_emitir.content = ft.Text("Enviando...")
            _safe_update(btn_emitir)

            try:
                await asegurar_negocio_fn(notificar_error=True)
                mon_doc = seg_moneda_doc.value or "VES"
                cond_pago = seg_condicion_pago.value or "Inmediato"
                due_val = (txt_fecha_venc.value or "").strip() if cond_pago == "Crédito" else None
                if due_val is not None:
                    try:
                        datetime.strptime(due_val, "%d/%m/%Y")
                    except ValueError:
                        mostrar_snackbar(page, "⚠️ Fecha de vencimiento inválida. Use formato DD/MM/YYYY.", es_exito=False)
                        return
                g_disc_val = parsear_monto_ve(txt_desc_global.value)
                g_surch_val = parsear_monto_ve(txt_recargo_global.value)
                prev_base = fiscal_service.calcular_preview_tfhka(
                    items_agregados,
                    bcv_rate=tasa_dec,
                    currency=mon_doc,
                    is_spe=_es_spe_actual(),
                    global_discount=g_disc_val,
                    global_surcharge=g_surch_val,
                )
                pagos_calc = _construir_pagos_preview(tasa_dec, prev_base["total_con_iva"])

                payload = {
                    "doc_type": "01",
                    "sale_or_payment_ref": emit_ref_state["ref"],
                    "currency": mon_doc,
                    "bcv_rate": f"{tasa_dec:.4f}",
                    "payment_condition": cond_pago,
                    "due_date": due_val,
                    "buyer": {
                        "rif": cli["rif"],
                        "name": cli["razon_social"],
                        "address": cli["direccion_fiscal"],
                        "email": cli["email"],
                        "phone": cli.get("telefono") or "",
                        "notify": bool(sw_notificar_cli.value),
                    },
                    "items": items_agregados,
                    "global_discount": f"{g_disc_val:.2f}",
                    "global_discount_reason": (txt_motivo_desc_global.value or "").strip(),
                    "global_surcharge": f"{g_surch_val:.2f}",
                    "global_surcharge_reason": (txt_motivo_recargo.value or "").strip(),
                    "payments": pagos_calc,
                    "include_other_currency": True,
                }

                res = await asyncio.to_thread(fiscal_service.emitir_documento_tfhka, payload)
                if res.get("ok"):
                    doc_out = res["data"]
                    _modo_emit = seg_pago.value or "VES"
                    _cod_bs_e = dd_metodo_bs.value or "02"
                    _cod_div_e = dd_metodo_div.value or "09"
                    if _modo_emit == "VES":
                        _tag_pago_ok = "Efectivo Bs." if _cod_bs_e == "08" else f"Bolívares ({_LABELS_METODO_PAGO.get(_cod_bs_e, 'Banco')})"
                    elif _modo_emit == "USD":
                        _tag_pago_ok = "Efectivo Divisa" if _cod_div_e == "09" else "Divisa Digital"
                    else:
                        _tag_pago_ok = "Mixto (Bs. + Divisa)"
                    cerrar_dialogo(page, dlg_emit)
                    mostrar_snackbar(
                        page,
                        f"✅ Factura emitida ({_tag_pago_ok}) · N° Control: {doc_out.get('control_number')}",
                        es_exito=True,
                    )
                    if on_emitido:
                        on_emitido()
                elif res.get("doubtful"):
                    cerrar_dialogo(page, dlg_emit)
                    mostrar_snackbar(
                        page,
                        "⚠️ Emisión DUDOSA por timeout/red. NO reemita; use 'Verificar estado en TFHKA' en el historial.",
                        es_exito=False,
                    )
                    if on_emitido:
                        on_emitido()
                else:
                    emit_ref_state["ref"] = f"FAC-UI-{uuid.uuid4().hex[:16].upper()}"
                    mostrar_snackbar(page, f"⚠️ {res.get('error', 'Rechazada por TFHKA')}", es_exito=False)
            finally:
                sending_lock["active"] = False
                btn_emitir.content = ft.Text("Emitir")
                _refrescar_validacion_y_preview()

        btn_emitir.on_click = _emitir_click

        async def _cargar_clientes_y_cfg(forzar_recarga_clientes: bool = False):
            await asegurar_negocio_fn()
            res_cfg = await asyncio.to_thread(fiscal_service.obtener_config_tfhka)
            if res_cfg.get("ok") and isinstance(res_cfg.get("data"), dict):
                tfhka_state["config"] = res_cfg["data"]
            if forzar_recarga_clientes or not estado_ui.get("clientes_cache"):
                res_c = await asyncio.to_thread(api_fact.listar_clientes)
                if res_c.get("ok"):
                    estado_ui["clientes_cache"] = res_c.get("data") or []
                    if estado_ui["clientes_cache"] and (not cliente_sel_id["val"] or forzar_recarga_clientes):
                        cliente_sel_id["val"] = str(estado_ui["clientes_cache"][-1 if forzar_recarga_clientes else 0]["id"])
            _sincronizar_tarjeta_comprador()
            _refrescar_validacion_y_preview()

        dlg_emit = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
            title=ft.Row(
                spacing=10,
                controls=[
                    ft.Container(
                        width=34,
                        height=34,
                        border_radius=ft.BorderRadius.all(10),
                        gradient=gradiente_holo(),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.CLOUD_UPLOAD_ROUNDED, color=COLOR_ACCENT, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text("Factura Digital TFHKA", size=14, weight=ft.FontWeight.BOLD),
                            ft.Text("Imprenta Digital · SNAT/2024/000102", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=335,
                height=_altura_modal(470),
                padding=ft.Padding.only(top=4, right=6),
                content=ft.Column(
                    spacing=10,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        ft.Container(
                            gradient=gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(10),
                            border_radius=ft.BorderRadius.all(14),
                            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                            content=ft.Column(
                                spacing=8,
                                controls=[
                                    ft.Row(
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        controls=[
                                            ft.Text(
                                                "COMPRADOR · ADQUIRENTE",
                                                size=10,
                                                weight=ft.FontWeight.W_700,
                                                color=COLOR_TEXT_MUTED,
                                            ),
                                            ft.Container(
                                                bgcolor=ft.Colors.with_opacity(0.12, COLOR_ACCENT),
                                                border=ft.Border.all(1, ft.Colors.with_opacity(0.38, COLOR_ACCENT)),
                                                border_radius=ft.BorderRadius.all(8),
                                                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                                                ink=True,
                                                on_click=lambda _: abrir_modal_cliente_fn(
                                                    cliente_edit=_cliente_actual(),
                                                    on_guardado=lambda: page.run_task(_cargar_clientes_y_cfg, True),
                                                ),
                                                content=ft.Row(
                                                    spacing=4,
                                                    tight=True,
                                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                                    controls=[
                                                        ft.Icon(ft.Icons.EDIT_OUTLINED, size=12, color=COLOR_ACCENT),
                                                        ft.Text("Editar", size=10, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                                                    ],
                                                ),
                                            ),
                                        ],
                                    ),
                                    btn_selector_comprador,
                                    banner_ficha,
                                    _fila_switch_notificar(
                                        sw_notificar_cli,
                                        "Enviar copia al correo del cliente",
                                        COLOR_ACCENT,
                                    ),
                                ],
                            ),
                        ),
                        ft.Container(
                            gradient=gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(12),
                            border_radius=ft.BorderRadius.all(14),
                            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                            content=ft.Column(
                                spacing=12,
                                controls=[
                                    ft.Text("ÍTEMS Y ALÍCUOTAS TFHKA", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                                    seg_moneda_doc,
                                    txt_desc,
                                    ft.Row([txt_cant, txt_pu], spacing=8),
                                    txt_desc_item,
                                    seg_tax,
                                    ft.Container(
                                        bgcolor=ft.Colors.with_opacity(0.10, COLOR_ACCENT),
                                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                                        border_radius=ft.BorderRadius.all(12),
                                        padding=ft.Padding.symmetric(vertical=9, horizontal=12),
                                        ink=True,
                                        on_click=_agregar_item,
                                        content=ft.Row(
                                            alignment=ft.MainAxisAlignment.CENTER,
                                            spacing=6,
                                            controls=[
                                                ft.Icon(ft.Icons.ADD_CIRCLE_OUTLINE_ROUNDED, size=16, color=COLOR_ACCENT),
                                                ft.Text("Agregar ítem", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                                            ],
                                        ),
                                    ),
                                    col_items,
                                    ft.Divider(height=4, color=COLOR_BORDER_SUBTLE),
                                    txt_desc_global,
                                    txt_motivo_desc_global,
                                    txt_recargo_global,
                                    txt_motivo_recargo,
                                ],
                            ),
                        ),
                        ft.Container(
                            gradient=gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(12),
                            border_radius=ft.BorderRadius.all(14),
                            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                            content=ft.Column(
                                spacing=14,
                                controls=[
                                    ft.Text("CONDICIÓN, MÉTODO DE PAGO Y TASA BCV", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                                    seg_condicion_pago,
                                    wrap_credito,
                                    ft.Container(padding=ft.Padding.only(top=2), content=txt_tasa),
                                    seg_modo_pago,
                                    dd_metodo_bs,
                                    dd_metodo_div,
                                    wrap_monto_usd_mix,
                                    banner_metodo_pago,
                                ],
                            ),
                        ),
                        ft.Container(
                            gradient=gradiente_hero(),
                            padding=ft.Padding.all(10),
                            border_radius=ft.BorderRadius.all(14),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
                            content=ft.Column(
                                spacing=3,
                                controls=[
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Subtotal:", size=11, color=COLOR_TEXT_MUTED), lbl_sub]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Exento (E):", size=11, color=COLOR_TEXT_MUTED), lbl_ex]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Percibido (P):", size=11, color=COLOR_TEXT_MUTED), lbl_perc]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Desc. Global:", size=11, color=COLOR_WARN), lbl_gdisc]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Recargo Global:", size=11, color=COLOR_ACCENT), lbl_gsurch]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("IVA:", size=11, color=COLOR_TEXT_MUTED), lbl_iva]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("IGTF (3%):", size=11, color=COLOR_WARN), lbl_igtf]),
                                    ft.Divider(height=6, color=COLOR_BORDER_SUBTLE),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("TOTAL:", size=12, weight=ft.FontWeight.BOLD), lbl_tot_bs]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Equiv. Ref.:", size=10, color=COLOR_TEXT_MUTED), lbl_tot_usd]),
                                ],
                            ),
                        ),
                    ],
                ),
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_emit)),
                btn_emitir,
            ],
        )
        _refrescar_validacion_y_preview()
        abrir_dialogo(page, dlg_emit)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_clientes_y_cfg)

    # =========================================================================
    # MODAL: GUÍA DE DESPACHO / ORDEN DE ENTREGA FISCAL TFHKA (04) — OBSIDIAN GLASS
    # =========================================================================
    def abrir_modal_guia_tfhka(on_emitido=None):
        tasa_usd, _ = obtener_tasas_bcv_cache()
        tasa_ini = tasa_usd if tasa_usd > 0 else 56.50
        guia_ref_state = {"ref": f"GD-UI-{uuid.uuid4().hex[:16].upper()}"}
        sending_lock_gd = {"active": False}
        items_gd: list[dict[str, Any]] = []
        padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)
        color_gd = COLOR_INCOME

        dest_sel_id: dict[str, str | None] = {
            "val": str(estado_ui["clientes_cache"][0]["id"]) if estado_ui.get("clientes_cache") else None
        }

        lbl_dest_nombre = ft.Text(
            "Seleccionar destinatario...",
            size=12,
            weight=ft.FontWeight.W_600,
            color=COLOR_TEXT_MUTED,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        lbl_dest_rif = ft.Text(
            "Toca para abrir el directorio fiscal",
            size=10,
            color=COLOR_TEXT_MUTED,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        lbl_val_dest = ft.Text(
            "Seleccione un destinatario para validar su ficha fiscal.",
            size=10,
            color=COLOR_TEXT_MUTED,
            expand=True,
        )
        ico_val_dest = ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=15, color=color_gd)
        banner_dest = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.06, color_gd),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=10, vertical=7),
            content=ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[ico_val_dest, lbl_val_dest],
            ),
        )

        def _dest_actual() -> dict[str, Any] | None:
            did = dest_sel_id["val"]
            if not did:
                return None
            for c in (estado_ui.get("clientes_cache") or []):
                if str(c.get("id")) == str(did):
                    return c
            return None

        def _sincronizar_tarjeta_dest():
            cli = _dest_actual()
            if cli:
                lbl_dest_nombre.value = str(cli.get("razon_social") or "Destinatario")
                lbl_dest_nombre.color = COLOR_TEXT_PRIMARY
                lbl_dest_rif.value = f"{cli.get('rif', '')} · {cli.get('tipo_contribuyente', 'ORDINARIO')}"
            else:
                lbl_dest_nombre.value = "Seleccionar destinatario..."
                lbl_dest_nombre.color = COLOR_TEXT_MUTED
                lbl_dest_rif.value = "Toca para abrir el directorio fiscal"
            _safe_update(lbl_dest_nombre)
            _safe_update(lbl_dest_rif)

        def _abrir_selector_dest(_ev=None):
            txt_filtro = ft.TextField(
                hint_text="Buscar destinatario por nombre o RIF...",
                prefix_icon=ft.Icons.SEARCH_ROUNDED,
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                dense=True,
                content_padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            )
            col_opts = ft.Column(spacing=8, scroll=ft.ScrollMode.AUTO)

            def _render_opts(_e=None):
                q = (txt_filtro.value or "").strip().lower()
                lista = estado_ui.get("clientes_cache") or []
                filtrados = [
                    c for c in lista
                    if not q
                    or q in str(c.get("razon_social") or "").lower()
                    or q in str(c.get("rif") or "").lower()
                ]
                col_opts.controls.clear()
                if not filtrados:
                    col_opts.controls.append(
                        ft.Container(
                            padding=ft.Padding.symmetric(vertical=24),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Text("No se encontraron destinatarios.", size=11, color=COLOR_TEXT_MUTED),
                        )
                    )
                for c in filtrados:
                    es_sel = str(c.get("id")) == str(dest_sel_id["val"])
                    ok_f, _ = fiscal_service.validar_ficha_comprador(c)

                    def _elegir(_ev_c, cid=str(c["id"])):
                        dest_sel_id["val"] = cid
                        cerrar_dialogo(page, dlg_picker_d)
                        _sincronizar_tarjeta_dest()
                        _refrescar_preview_gd()

                    col_opts.controls.append(
                        ft.Container(
                            gradient=gradiente_holo() if es_sel else gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                            border_radius=ft.BorderRadius.all(14),
                            border=ft.Border.all(1.2 if es_sel else 1, color_gd if es_sel else COLOR_BORDER_SUBTLE),
                            ink=True,
                            on_click=_elegir,
                            content=ft.Row(
                                spacing=10,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Container(
                                        width=32,
                                        height=32,
                                        border_radius=ft.BorderRadius.all(10),
                                        bgcolor=ft.Colors.with_opacity(0.16 if es_sel else 0.10, color_gd),
                                        alignment=ft.Alignment(0, 0),
                                        content=ft.Icon(
                                            ft.Icons.CHECK_CIRCLE_ROUNDED if es_sel else ft.Icons.BUSINESS_OUTLINED,
                                            size=17,
                                            color=color_gd,
                                        ),
                                    ),
                                    ft.Column(
                                        expand=True,
                                        spacing=2,
                                        controls=[
                                            ft.Row(
                                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                                spacing=6,
                                                controls=[
                                                    ft.Text(
                                                        str(c.get("razon_social") or ""),
                                                        size=12,
                                                        weight=ft.FontWeight.BOLD,
                                                        color=COLOR_TEXT_PRIMARY,
                                                        expand=True,
                                                        max_lines=1,
                                                        overflow=ft.TextOverflow.ELLIPSIS,
                                                    ),
                                                    _badge("VÁLIDO" if ok_f else "FALTA DATA", COLOR_INCOME if ok_f else COLOR_WARN),
                                                ],
                                            ),
                                            ft.Text(
                                                f"{c.get('rif', '')} · {c.get('email') or 'Sin correo'}",
                                                size=10,
                                                color=COLOR_TEXT_MUTED,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                        )
                    )
                _safe_update(col_opts)

            txt_filtro.on_change = _render_opts
            _render_opts()

            dlg_picker_d = ft.AlertDialog(
                bgcolor=COLOR_BG,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
                title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
                content_padding=ft.Padding.only(left=16, right=12, top=6, bottom=8),
                actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
                title=ft.Row(
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(
                            width=34,
                            height=34,
                            border_radius=ft.BorderRadius.all(10),
                            bgcolor=ft.Colors.with_opacity(0.14, color_gd),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, color_gd)),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(ft.Icons.PEOPLE_ALT_ROUNDED, color=color_gd, size=18),
                        ),
                        ft.Column(
                            spacing=1,
                            controls=[
                                ft.Text("Seleccionar Destinatario", size=14, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                ft.Text("Directorio Fiscal · Traslados", size=10, color=COLOR_TEXT_MUTED),
                            ],
                        ),
                    ],
                ),
                content=ft.Container(
                    width=325,
                    height=_altura_modal(360),
                    padding=ft.Padding.only(right=4),
                    content=ft.Column(spacing=10, controls=[txt_filtro, ft.Container(expand=True, content=col_opts)]),
                ),
                actions=[
                    ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_picker_d)),
                    ft.FilledButton(
                        "+ Nuevo",
                        style=ft.ButtonStyle(
                            bgcolor=COLOR_ACCENT,
                            color=COLOR_ON_ACCENT,
                            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                        ),
                        on_click=lambda _: (
                            cerrar_dialogo(page, dlg_picker_d),
                            abrir_modal_cliente_fn(
                                cliente_edit=None,
                                on_guardado=lambda: page.run_task(_cargar_destinatarios, True),
                            ),
                        ),
                    ),
                ],
            )
            abrir_dialogo(page, dlg_picker_d)

        btn_selector_dest = ft.Container(
            bgcolor=COLOR_SURFACE_HIGH,
            border_radius=ft.BorderRadius.all(12),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, color_gd)),
            padding=ft.Padding.symmetric(horizontal=10, vertical=9),
            ink=True,
            on_click=_abrir_selector_dest,
            content=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=30,
                        height=30,
                        border_radius=ft.BorderRadius.all(8),
                        bgcolor=ft.Colors.with_opacity(0.14, color_gd),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.BUSINESS_OUTLINED, size=16, color=color_gd),
                    ),
                    ft.Column(expand=True, spacing=1, controls=[lbl_dest_nombre, lbl_dest_rif]),
                    ft.Icon(ft.Icons.UNFOLD_MORE_ROUNDED, size=18, color=COLOR_TEXT_MUTED),
                ],
            ),
        )
        _sincronizar_tarjeta_dest()

        seg_tipo_gd = CyberSegmentedTabs(
            items=[("1", "Guía de Despacho", None), ("0", "Orden de Entrega", None)],
            initial_value="1",
        )
        txt_motivo_gd = ft.TextField(
            label="Motivo de traslado",
            hint_text="Ej. Venta / Traslado a sucursal",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
        )
        txt_origen_gd = ft.TextField(
            label="Origen del producto",
            hint_text="Ej. Almacén Principal Caracas",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
        )
        txt_cond_nom = ft.TextField(
            label="Nombre del conductor",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
        )
        txt_cond_id = ft.TextField(
            label="Cédula / RIF",
            hint_text="19876543",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
            expand=1,
        )
        txt_cond_tel = ft.TextField(
            label="Teléfono",
            hint_text="0414-0000000",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
            expand=1,
        )
        txt_veh_tipo = ft.TextField(
            label="Tipo vehículo",
            value="Camión",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
            expand=1,
        )
        txt_veh_placa = ft.TextField(
            label="Placa",
            hint_text="A12BC3D",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
            expand=1,
        )

        txt_it_desc = ft.TextField(
            label="Producto / Mercancía",
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
        )
        txt_it_cant = ft.TextField(
            label="Cant.",
            value="1",
            keyboard_type=ft.KeyboardType.NUMBER,
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=padding_campo,
            expand=1,
        )
        txt_it_pu = vincular_mascara_moneda(
            ft.TextField(
                label="P.U. ref. (Bs.)",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                content_padding=padding_campo,
                expand=2,
            ),
            valor_inicial=0,
        )
        col_it_gd = ft.Column(spacing=6)

        lbl_gd_mod = ft.Text("Guía de Despacho", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
        lbl_gd_cnt = ft.Text("0 ítem(s)", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
        lbl_gd_tot = ft.Text("Bs. 0,00", size=14, weight=ft.FontWeight.W_800, color=color_gd)

        btn_emit_gd = ft.FilledButton(
            content=ft.Row(
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=6,
                tight=True,
                controls=[
                    ft.Icon(ft.Icons.LOCAL_SHIPPING_ROUNDED, size=15, color=COLOR_ON_ACCENT),
                    ft.Text("Emitir Guía", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                ],
            ),
            height=42,
            expand=True,
            disabled=True,
            style=ft.ButtonStyle(
                bgcolor=COLOR_INCOME,
                color=COLOR_ON_ACCENT,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
            ),
        )

        def _refrescar_preview_gd(_ev=None):
            cli = _dest_actual()
            ficha_ok, falt = fiscal_service.validar_ficha_comprador(cli)
            if ficha_ok and cli:
                lbl_val_dest.value = f"Ficha fiscal válida · {cli['rif']} · {cli['email']}"
                lbl_val_dest.color = COLOR_INCOME
                ico_val_dest.icon = ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
                ico_val_dest.color = COLOR_INCOME
                banner_dest.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_INCOME))
            else:
                lbl_val_dest.value = "Ficha incompleta: " + ", ".join(falt)
                lbl_val_dest.color = COLOR_EXPENSE
                ico_val_dest.icon = ft.Icons.WARNING_AMBER_ROUNDED
                ico_val_dest.color = COLOR_EXPENSE
                banner_dest.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_EXPENSE))

            es_guia = (seg_tipo_gd.value or "1") == "1"
            lbl_gd_mod.value = "Guía de Despacho" if es_guia else "Orden de Entrega"
            lbl_gd_cnt.value = f"{len(items_gd)} ítem(s)"
            prev_gd = fiscal_service.calcular_preview_tfhka(
                items_gd, bcv_rate=Decimal(str(tasa_ini)), currency="VES", is_spe=False, doc_type="04"
            )
            lbl_gd_tot.value = f"Bs. {formatear_monto_ve(prev_gd['total_con_iva'])}"
            btn_emit_gd.disabled = sending_lock_gd["active"] or (not ficha_ok) or (len(items_gd) == 0)
            for ctrl in (banner_dest, lbl_gd_mod, lbl_gd_cnt, lbl_gd_tot, btn_emit_gd):
                _safe_update(ctrl)

        seg_tipo_gd.on_change = _refrescar_preview_gd

        def _render_items_gd():
            col_it_gd.controls.clear()
            for idx, it in enumerate(items_gd):
                def _rm_gd(_e, i=idx):
                    items_gd.pop(i)
                    _render_items_gd()

                col_it_gd.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE_HIGH,
                        padding=ft.Padding.only(left=10, right=4, top=4, bottom=4),
                        border_radius=ft.BorderRadius.all(10),
                        content=ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Column(
                                    expand=True,
                                    spacing=1,
                                    controls=[
                                        ft.Text(it["description"], size=11, weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                        ft.Text(
                                            f"{it['quantity']} × Bs. {formatear_monto_ve(it['unit_price'])}",
                                            size=10,
                                            color=COLOR_TEXT_MUTED,
                                        ),
                                    ],
                                ),
                                ft.IconButton(ft.Icons.DELETE_OUTLINE_ROUNDED, icon_size=16, icon_color=COLOR_EXPENSE, on_click=_rm_gd),
                            ],
                        ),
                    )
                )
            _safe_update(col_it_gd)
            _refrescar_preview_gd()

        def _add_it_gd(_e):
            d = (txt_it_desc.value or "").strip()
            try:
                cant = Decimal(str(txt_it_cant.value or "0").replace(",", "."))
                pu = parsear_monto_ve(txt_it_pu.value)
                if not d or cant <= 0 or pu < 0:
                    raise ValueError()
            except Exception:
                mostrar_snackbar(page, "Indique producto y cantidad mayor a cero.", es_exito=False)
                return
            items_gd.append({
                "code": f"GD{len(items_gd) + 1:03d}",
                "description": d,
                "quantity": f"{cant:.2f}",
                "unit_price": f"{pu:.2f}",
                "discount": "0.00",
                "tax_code": "G",
            })
            txt_it_desc.value = ""
            txt_it_cant.value = "1"
            txt_it_pu.value = "00,00"
            for c in (txt_it_desc, txt_it_cant, txt_it_pu):
                _safe_update(c)
            _render_items_gd()

        async def _cargar_destinatarios(forzar: bool = False):
            await asegurar_negocio_fn()
            if forzar or not estado_ui.get("clientes_cache"):
                res_c = await asyncio.to_thread(api_fact.listar_clientes)
                if res_c.get("ok"):
                    estado_ui["clientes_cache"] = res_c.get("data") or []
                    if estado_ui["clientes_cache"] and (not dest_sel_id["val"] or forzar):
                        dest_sel_id["val"] = str(estado_ui["clientes_cache"][-1 if forzar else 0]["id"])
            _sincronizar_tarjeta_dest()
            _refrescar_preview_gd()

        sw_notificar_gd = ft.Switch(
            value=True,
            active_color=color_gd,
            scale=0.80,
        )

        async def _confirmar_gd(_e):
            if sending_lock_gd["active"]:
                return
            cli = _dest_actual()
            ok_f, falt = fiscal_service.validar_ficha_comprador(cli)
            if not ok_f or not cli:
                mostrar_snackbar(page, "⚠️ Ficha del destinatario incompleta: " + ", ".join(falt), es_exito=False)
                return
            if not items_gd:
                mostrar_snackbar(page, "Agregue al menos un ítem a despachar.", es_exito=False)
                return
            if not (txt_motivo_gd.value or "").strip() or not (txt_origen_gd.value or "").strip() or not (txt_cond_nom.value or "").strip() or not (txt_veh_placa.value or "").strip():
                mostrar_snackbar(page, "Complete motivo, origen, conductor y placa del vehículo.", es_exito=False)
                return

            sending_lock_gd["active"] = True
            btn_emit_gd.disabled = True
            btn_emit_gd.content = ft.Text("Enviando...", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT)
            _safe_update(btn_emit_gd)
            try:
                await asegurar_negocio_fn(notificar_error=True)
                payload_gd = {
                    "doc_type": "04",
                    "sale_or_payment_ref": guia_ref_state["ref"],
                    "currency": "VES",
                    "bcv_rate": f"{Decimal(str(tasa_ini)):.4f}",
                    "buyer": {
                        "rif": cli["rif"],
                        "name": cli["razon_social"],
                        "address": cli["direccion_fiscal"],
                        "email": cli["email"],
                        "phone": cli.get("telefono") or "",
                        "notify": bool(sw_notificar_gd.value),
                    },
                    "items": items_gd,
                    "dispatch_guide": {
                        "is_dispatch_guide": (seg_tipo_gd.value or "1") == "1",
                        "transfer_reason": (txt_motivo_gd.value or "").strip(),
                        "product_origin": (txt_origen_gd.value or "").strip(),
                        "driver_name": (txt_cond_nom.value or "").strip(),
                        "driver_id_type": "V",
                        "driver_id_number": "".join(ch for ch in (txt_cond_id.value or "000000") if ch.isdigit()) or "000000",
                        "driver_license": "LICENCIA",
                        "driver_contact": (txt_cond_tel.value or "").strip(),
                        "vehicle_type": (txt_veh_tipo.value or "Vehículo").strip(),
                        "transport_number": "N/A",
                        "vehicle_plate": (txt_veh_placa.value or "").strip().upper(),
                    },
                }
                res = await asyncio.to_thread(fiscal_service.emitir_documento_tfhka, payload_gd)
                if res.get("ok"):
                    cerrar_dialogo(page, dlg_gd)
                    mostrar_snackbar(page, f"✅ Guía emitida · N° Control: {res['data'].get('control_number')}", es_exito=True)
                    if on_emitido:
                        on_emitido()
                elif res.get("doubtful"):
                    cerrar_dialogo(page, dlg_gd)
                    mostrar_snackbar(page, "⚠️ Emisión DUDOSA. Verifique estado en el historial.", es_exito=False)
                    if on_emitido:
                        on_emitido()
                else:
                    guia_ref_state["ref"] = f"GD-UI-{uuid.uuid4().hex[:16].upper()}"
                    mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error emitiendo Guía')}", es_exito=False)
            finally:
                sending_lock_gd["active"] = False
                btn_emit_gd.content = ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=6,
                    tight=True,
                    controls=[
                        ft.Icon(ft.Icons.LOCAL_SHIPPING_ROUNDED, size=15, color=COLOR_ON_ACCENT),
                        ft.Text("Emitir Guía", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                    ],
                )
                _refrescar_preview_gd()

        btn_emit_gd.on_click = _confirmar_gd

        card_dest_gd = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=8,
                controls=[
                    ft.Text("MODALIDAD DE TRASLADO", size=9, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    seg_tipo_gd,
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Text("DESTINATARIO · RECEPTOR", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                            ft.Container(
                                bgcolor=ft.Colors.with_opacity(0.12, color_gd),
                                border=ft.Border.all(1, ft.Colors.with_opacity(0.38, color_gd)),
                                border_radius=ft.BorderRadius.all(8),
                                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                                ink=True,
                                on_click=lambda _: abrir_modal_cliente_fn(
                                    cliente_edit=_dest_actual(),
                                    on_guardado=lambda: page.run_task(_cargar_destinatarios, True),
                                ),
                                content=ft.Row(
                                    spacing=4,
                                    tight=True,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    controls=[
                                        ft.Icon(ft.Icons.EDIT_OUTLINED, size=12, color=color_gd),
                                        ft.Text("Editar", size=10, weight=ft.FontWeight.BOLD, color=color_gd),
                                    ],
                                ),
                            ),
                        ],
                    ),
                    btn_selector_dest,
                    banner_dest,
                    _fila_switch_notificar(
                        sw_notificar_gd,
                        "Enviar copia al correo del destinatario",
                        color_gd,
                    ),
                ],
            ),
        )

        card_transporte_gd = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=12,
                controls=[
                    ft.Text("TRASLADO Y TRANSPORTE", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    txt_motivo_gd,
                    txt_origen_gd,
                    txt_cond_nom,
                    ft.Row([txt_cond_id, txt_cond_tel], spacing=8),
                    ft.Row([txt_veh_tipo, txt_veh_placa], spacing=8),
                ],
            ),
        )

        card_items_gd = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Text("ÍTEMS A TRASLADAR", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    txt_it_desc,
                    ft.Row([txt_it_cant, txt_it_pu], spacing=8),
                    ft.Container(
                        bgcolor=ft.Colors.with_opacity(0.10, color_gd),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, color_gd)),
                        border_radius=ft.BorderRadius.all(12),
                        padding=ft.Padding.symmetric(vertical=9, horizontal=12),
                        ink=True,
                        on_click=_add_it_gd,
                        content=ft.Row(
                            alignment=ft.MainAxisAlignment.CENTER,
                            spacing=6,
                            controls=[
                                ft.Icon(ft.Icons.ADD_CIRCLE_OUTLINE_ROUNDED, size=16, color=color_gd),
                                ft.Text("Agregar ítem", size=12, weight=ft.FontWeight.BOLD, color=color_gd),
                            ],
                        ),
                    ),
                    col_it_gd,
                ],
            ),
        )

        card_resumen_gd = ft.Container(
            gradient=gradiente_hero(),
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, color_gd)),
            content=ft.Column(
                spacing=4,
                controls=[
                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Modalidad:", size=11, color=COLOR_TEXT_MUTED), lbl_gd_mod]),
                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Cantidad de ítems:", size=11, color=COLOR_TEXT_MUTED), lbl_gd_cnt]),
                    ft.Divider(height=6, color=COLOR_BORDER_SUBTLE),
                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Valor Referencial:", size=12, weight=ft.FontWeight.BOLD), lbl_gd_tot]),
                ],
            ),
        )

        dlg_gd = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=6),
            title=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=34,
                        height=34,
                        border_radius=ft.BorderRadius.all(10),
                        bgcolor=ft.Colors.with_opacity(0.14, color_gd),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, color_gd)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.DIRECTIONS_CAR_OUTLINED, color=color_gd, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        expand=True,
                        controls=[
                            ft.Text("Guía de Despacho / Orden", size=14, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Text("Imprenta Digital · Respaldo de Traslado", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=335,
                height=_altura_modal(465),
                padding=ft.Padding.only(top=4, right=6),
                content=ft.Column(
                    spacing=10,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        card_dest_gd,
                        card_transporte_gd,
                        card_items_gd,
                        card_resumen_gd,
                    ],
                ),
            ),
            actions=[
                ft.Container(
                    width=335,
                    content=ft.Row(
                        spacing=8,
                        controls=[
                            ft.OutlinedButton(
                                "Cancelar",
                                height=42,
                                style=ft.ButtonStyle(
                                    side=ft.BorderSide(1, COLOR_BORDER_SUBTLE),
                                    color=COLOR_TEXT_MUTED,
                                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                                ),
                                on_click=lambda _: cerrar_dialogo(page, dlg_gd),
                            ),
                            btn_emit_gd,
                        ],
                    ),
                )
            ],
        )
        _refrescar_preview_gd()
        abrir_dialogo(page, dlg_gd)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_destinatarios)

    # =========================================================================
    # MODAL: COMPROBANTE DE RETENCIÓN IVA (05) O ISLR (06) — OBSIDIAN GLASS
    # =========================================================================
    def abrir_modal_retencion_tfhka(tipo_ret: str = "05", on_emitido=None):
        es_iva = tipo_ret == "05"
        titulo_ret = "Retención de IVA" if es_iva else "Retención de ISLR"
        subtitulo_ret = (
            "Imprenta Digital · Providencia SNAT 0049"
            if es_iva
            else "Imprenta Digital · Decreto 1808 SENIAT"
        )
        color_tema = COLOR_ACCENT if es_iva else COLOR_EXPENSE
        icono_tema = ft.Icons.PERCENT_ROUNDED if es_iva else ft.Icons.GAVEL_ROUNDED

        def _abrir_form_ret():
            ret_ref_state = {"ref": f"RET{tipo_ret}-UI-{uuid.uuid4().hex[:14].upper()}"}
            sending_lock_ret = {"active": False}
            padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)

            prov_sel_id: dict[str, str | None] = {
                "val": str(estado_ui["clientes_cache"][0]["id"]) if estado_ui.get("clientes_cache") else None
            }

            lbl_prov_nombre = ft.Text(
                "Seleccionar sujeto retenido...",
                size=12,
                weight=ft.FontWeight.W_600,
                color=COLOR_TEXT_MUTED,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
            lbl_prov_rif = ft.Text(
                "Toca para abrir el directorio fiscal",
                size=10,
                color=COLOR_TEXT_MUTED,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
            lbl_val_prov = ft.Text(
                "Seleccione un proveedor para validar su ficha fiscal.",
                size=10,
                color=COLOR_TEXT_MUTED,
                expand=True,
            )
            ico_val_prov = ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=15, color=color_tema)
            banner_prov = ft.Container(
                bgcolor=ft.Colors.with_opacity(0.06, color_tema),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                border_radius=ft.BorderRadius.all(10),
                padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                content=ft.Row(
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[ico_val_prov, lbl_val_prov],
                ),
            )

            def _prov_actual() -> dict[str, Any] | None:
                pid = prov_sel_id["val"]
                if not pid:
                    return None
                for c in (estado_ui.get("clientes_cache") or []):
                    if str(c.get("id")) == str(pid):
                        return c
                return None

            def _sincronizar_tarjeta_prov():
                cli = _prov_actual()
                if cli:
                    lbl_prov_nombre.value = str(cli.get("razon_social") or "Proveedor")
                    lbl_prov_nombre.color = COLOR_TEXT_PRIMARY
                    lbl_prov_rif.value = f"{cli.get('rif', '')} · {cli.get('tipo_contribuyente', 'ORDINARIO')}"
                else:
                    lbl_prov_nombre.value = "Seleccionar sujeto retenido..."
                    lbl_prov_nombre.color = COLOR_TEXT_MUTED
                    lbl_prov_rif.value = "Toca para abrir el directorio fiscal"
                _safe_update(lbl_prov_nombre)
                _safe_update(lbl_prov_rif)

            def _abrir_selector_prov(_ev=None):
                txt_filtro = ft.TextField(
                    hint_text="Buscar proveedor por nombre o RIF...",
                    prefix_icon=ft.Icons.SEARCH_ROUNDED,
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                    dense=True,
                    content_padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                )
                col_opts = ft.Column(spacing=8, scroll=ft.ScrollMode.AUTO)

                def _render_opts(_e=None):
                    q = (txt_filtro.value or "").strip().lower()
                    lista = estado_ui.get("clientes_cache") or []
                    filtrados = [
                        c for c in lista
                        if not q
                        or q in str(c.get("razon_social") or "").lower()
                        or q in str(c.get("rif") or "").lower()
                    ]
                    col_opts.controls.clear()
                    if not filtrados:
                        col_opts.controls.append(
                            ft.Container(
                                padding=ft.Padding.symmetric(vertical=24),
                                alignment=ft.Alignment(0, 0),
                                content=ft.Text(
                                    "No se encontraron registros con ese criterio.",
                                    size=11,
                                    color=COLOR_TEXT_MUTED,
                                ),
                            )
                        )
                    for c in filtrados:
                        es_sel = str(c.get("id")) == str(prov_sel_id["val"])
                        ok_f, _ = fiscal_service.validar_ficha_comprador(c)

                        def _elegir(_ev_c, cid=str(c["id"])):
                            prov_sel_id["val"] = cid
                            cerrar_dialogo(page, dlg_picker_p)
                            _sincronizar_tarjeta_prov()
                            _recalc_ret()

                        col_opts.controls.append(
                            ft.Container(
                                gradient=gradiente_holo() if es_sel else gradiente_glass(),
                                bgcolor=COLOR_SURFACE,
                                padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                                border_radius=ft.BorderRadius.all(14),
                                border=ft.Border.all(
                                    1.2 if es_sel else 1,
                                    color_tema if es_sel else COLOR_BORDER_SUBTLE,
                                ),
                                ink=True,
                                on_click=_elegir,
                                content=ft.Row(
                                    spacing=10,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    controls=[
                                        ft.Container(
                                            width=32,
                                            height=32,
                                            border_radius=ft.BorderRadius.all(10),
                                            bgcolor=ft.Colors.with_opacity(0.16 if es_sel else 0.10, color_tema),
                                            alignment=ft.Alignment(0, 0),
                                            content=ft.Icon(
                                                ft.Icons.CHECK_CIRCLE_ROUNDED if es_sel else ft.Icons.BUSINESS_OUTLINED,
                                                size=17,
                                                color=color_tema,
                                            ),
                                        ),
                                        ft.Column(
                                            expand=True,
                                            spacing=2,
                                            controls=[
                                                ft.Row(
                                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                                    spacing=6,
                                                    controls=[
                                                        ft.Text(
                                                            str(c.get("razon_social") or ""),
                                                            size=12,
                                                            weight=ft.FontWeight.BOLD,
                                                            color=COLOR_TEXT_PRIMARY,
                                                            expand=True,
                                                            max_lines=1,
                                                            overflow=ft.TextOverflow.ELLIPSIS,
                                                        ),
                                                        _badge(
                                                            "VÁLIDO" if ok_f else "FALTA DATA",
                                                            COLOR_INCOME if ok_f else COLOR_WARN,
                                                        ),
                                                    ],
                                                ),
                                                ft.Text(
                                                    f"{c.get('rif', '')} · {c.get('email') or 'Sin correo'}",
                                                    size=10,
                                                    color=COLOR_TEXT_MUTED,
                                                    max_lines=1,
                                                    overflow=ft.TextOverflow.ELLIPSIS,
                                                ),
                                            ],
                                        ),
                                    ],
                                ),
                            )
                        )
                    _safe_update(col_opts)

                txt_filtro.on_change = _render_opts
                _render_opts()

                dlg_picker_p = ft.AlertDialog(
                    bgcolor=COLOR_BG,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
                    title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
                    content_padding=ft.Padding.only(left=16, right=12, top=6, bottom=8),
                    actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
                    title=ft.Row(
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Container(
                                width=34,
                                height=34,
                                border_radius=ft.BorderRadius.all(10),
                                gradient=gradiente_holo(),
                                border=ft.Border.all(1, ft.Colors.with_opacity(0.45, color_tema)),
                                alignment=ft.Alignment(0, 0),
                                content=ft.Icon(ft.Icons.PEOPLE_ALT_ROUNDED, color=color_tema, size=18),
                            ),
                            ft.Column(
                                spacing=1,
                                controls=[
                                    ft.Text("Sujeto Retenido", size=14, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                    ft.Text("Directorio Fiscal · Proveedores", size=10, color=COLOR_TEXT_MUTED),
                                ],
                            ),
                        ],
                    ),
                    content=ft.Container(
                        width=325,
                        height=_altura_modal(360),
                        padding=ft.Padding.only(right=4),
                        content=ft.Column(
                            spacing=10,
                            controls=[txt_filtro, ft.Container(expand=True, content=col_opts)],
                        ),
                    ),
                    actions=[
                        ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_picker_p)),
                        ft.FilledButton(
                            "+ Nuevo",
                            style=ft.ButtonStyle(
                                bgcolor=COLOR_ACCENT,
                                color=COLOR_ON_ACCENT,
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                            ),
                            on_click=lambda _: (
                                cerrar_dialogo(page, dlg_picker_p),
                                abrir_modal_cliente_fn(
                                    cliente_edit=None,
                                    on_guardado=lambda: page.run_task(_cargar_proveedores, True),
                                ),
                            ),
                        ),
                    ],
                )
                abrir_dialogo(page, dlg_picker_p)

            btn_selector_prov = ft.Container(
                bgcolor=COLOR_SURFACE_HIGH,
                border_radius=ft.BorderRadius.all(12),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.32, color_tema)),
                padding=ft.Padding.symmetric(horizontal=10, vertical=9),
                ink=True,
                on_click=_abrir_selector_prov,
                content=ft.Row(
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(
                            width=30,
                            height=30,
                            border_radius=ft.BorderRadius.all(8),
                            bgcolor=ft.Colors.with_opacity(0.14, color_tema),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(ft.Icons.BUSINESS_OUTLINED, size=16, color=color_tema),
                        ),
                        ft.Column(
                            expand=True,
                            spacing=1,
                            controls=[lbl_prov_nombre, lbl_prov_rif],
                        ),
                        ft.Icon(ft.Icons.UNFOLD_MORE_ROUNDED, size=18, color=COLOR_TEXT_MUTED),
                    ],
                ),
            )
            _sincronizar_tarjeta_prov()

            txt_f_fecha = ft.TextField(
                label="Fecha factura (DD/MM/AAAA)",
                value=datetime.now().strftime("%d/%m/%Y"),
                prefix_icon=ft.Icons.CALENDAR_TODAY_OUTLINED,
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                content_padding=padding_campo,
            )
            txt_f_num = ft.TextField(
                label="N° Factura",
                hint_text="00001",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                content_padding=padding_campo,
                expand=1,
            )
            txt_f_ctrl = ft.TextField(
                label="N° Control",
                hint_text="00-00001",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                content_padding=padding_campo,
                expand=1,
            )

            # Live preview labels
            lbl_res_base = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
            lbl_res_mid_titulo = ft.Text("IVA Factura (16%):" if es_iva else "Sustraendo:", size=11, color=COLOR_TEXT_MUTED)
            lbl_res_mid = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
            lbl_res_ret_titulo = ft.Text("MONTO RETENIDO (75%):" if es_iva else "ISLR RETENIDO:", size=12, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY)
            lbl_res_ret = ft.Text("Bs. 0,00", size=14, weight=ft.FontWeight.W_800, color=color_tema)
            lbl_res_perc = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_INCOME)

            btn_emit_ret = ft.FilledButton(
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=6,
                    tight=True,
                    controls=[
                        ft.Icon(ft.Icons.VERIFIED_OUTLINED, size=15, color=COLOR_ON_ACCENT),
                        ft.Text("Emitir Retención", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                    ],
                ),
                height=42,
                expand=True,
                disabled=True,
                style=ft.ButtonStyle(
                    bgcolor=COLOR_ACCENT,
                    color=COLOR_ON_ACCENT,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                ),
            )

            recalc_cb: dict[str, Callable[..., Any] | None] = {"fn": None}

            def _disparar_recalc_ret(_v=None):
                fn = recalc_cb["fn"]
                if fn is not None:
                    fn()

            txt_f_total = vincular_mascara_moneda(
                ft.TextField(
                    label="Monto total factura (Bs.)",
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                    content_padding=padding_campo,
                ),
                valor_inicial=0,
                on_valor_cambiado=_disparar_recalc_ret,
            )
            txt_f_base = vincular_mascara_moneda(
                ft.TextField(
                    label="Base imponible (Bs.)",
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                    content_padding=padding_campo,
                ),
                valor_inicial=0,
                on_valor_cambiado=_disparar_recalc_ret,
            )

            seg_ret_pct = CyberSegmentedTabs(
                items=[("75", "Retener 75%", None), ("100", "Retener 100%", None)],
                initial_value="75",
            )
            seg_iva_aliq = CyberSegmentedTabs(
                items=[("16", "IVA 16%", None), ("8", "IVA 8%", None), ("31", "IVA 31%", None)],
                initial_value="16",
            )
            txt_islr_pct = ft.TextField(
                label="Tarifa (%)",
                value="1.00",
                keyboard_type=ft.KeyboardType.NUMBER,
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                content_padding=padding_campo,
                expand=1,
            )
            txt_islr_cod = ft.TextField(
                label="Cód. Concepto",
                value="053",
                hint_text="053",
                border=borde,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                content_padding=padding_campo,
                expand=1,
            )
            txt_islr_sust = vincular_mascara_moneda(
                ft.TextField(
                    label="Sustraendo (Bs.)",
                    border=borde,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                    content_padding=padding_campo,
                ),
                valor_inicial=0,
                on_valor_cambiado=_disparar_recalc_ret,
            )

            lineas_ret: list[dict[str, Any]] = []
            col_lineas_ret = ft.Column(spacing=6)
            sw_notificar_ret = ft.Switch(
                value=True,
                active_color=color_tema,
                scale=0.80,
            )

            def _construir_linea_ret_actual() -> tuple[dict[str, Any] | None, str | None]:
                base_d = parsear_monto_ve(txt_f_base.value)
                tot_d = parsear_monto_ve(txt_f_total.value)
                f_num = (txt_f_num.value or "").strip()
                f_ctrl = (txt_f_ctrl.value or "").strip()
                if base_d <= 0 or tot_d <= 0 or not f_num or not f_ctrl:
                    return None, "Complete N° factura, N° control, monto total y base imponible (>0)."
                if base_d > tot_d + Decimal("0.01"):
                    return None, "⚠️ La base imponible no puede superar el monto total de la factura."
                if es_iva:
                    tax_p = Decimal(seg_iva_aliq.value or "16")
                    ret_p = Decimal(seg_ret_pct.value or "75")
                    sust_d = Decimal("0.00")
                    cod_c = ""
                else:
                    try:
                        ret_p = Decimal(str(txt_islr_pct.value or "1").replace(",", "."))
                        if ret_p <= 0 or ret_p > 100:
                            raise ValueError()
                    except Exception:
                        return None, "Porcentaje ISLR inválido (0.01 a 100)."
                    tax_p = ret_p
                    sust_d = parsear_monto_ve(txt_islr_sust.value)
                    cod_c = (txt_islr_cod.value or "").strip()
                    if not cod_c:
                        return None, "Indique el Código de Concepto SENIAT (ej. 053)."
                pr_ln = fiscal_service.calcular_preview_retencion(
                    doc_type=tipo_ret,
                    taxable_base=base_d,
                    total_amount=tot_d,
                    tax_rate_pct=tax_p,
                    retention_pct=ret_p,
                    subtrahend=sust_d,
                )
                return {
                    "document_date": (txt_f_fecha.value or "").strip(),
                    "document_type": "01",
                    "document_number": f_num,
                    "control_number": f_ctrl,
                    "total_amount": f"{tot_d:.2f}",
                    "exempt_amount": "0.00",
                    "taxable_base": f"{base_d:.2f}",
                    "tax_rate_pct": f"{tax_p:.2f}",
                    "retention_pct": f"{ret_p:.2f}",
                    "subtrahend": f"{sust_d:.2f}",
                    "concept_code": cod_c,
                    "currency": "VES",
                    "_preview": pr_ln,
                }, None

            def _recalc_ret(_ev=None):
                cli = _prov_actual()
                ficha_ok, faltantes = fiscal_service.validar_ficha_comprador(cli)
                if ficha_ok and cli:
                    lbl_val_prov.value = f"Ficha fiscal válida · {cli['rif']} · {cli['email']}"
                    lbl_val_prov.color = COLOR_INCOME
                    ico_val_prov.icon = ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
                    ico_val_prov.color = COLOR_INCOME
                    banner_prov.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_INCOME))
                else:
                    lbl_val_prov.value = "Ficha incompleta: " + ", ".join(faltantes)
                    lbl_val_prov.color = COLOR_EXPENSE
                    ico_val_prov.icon = ft.Icons.WARNING_AMBER_ROUNDED
                    ico_val_prov.color = COLOR_EXPENSE
                    banner_prov.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_EXPENSE))

                base_d = parsear_monto_ve(txt_f_base.value)
                tot_d = parsear_monto_ve(txt_f_total.value)
                if es_iva:
                    tax_p = Decimal(seg_iva_aliq.value or "16")
                    ret_p = Decimal(seg_ret_pct.value or "75")
                    sust_d = Decimal("0.00")
                else:
                    try:
                        ret_p = Decimal(str(txt_islr_pct.value or "1").replace(",", "."))
                    except Exception:
                        ret_p = Decimal("1.00")
                    tax_p = ret_p
                    sust_d = parsear_monto_ve(txt_islr_sust.value)

                if lineas_ret:
                    sum_base = sum((Decimal(str(ln["_preview"]["base"])) for ln in lineas_ret), Decimal("0.00"))
                    sum_iva = sum((Decimal(str(ln["_preview"]["iva"])) for ln in lineas_ret), Decimal("0.00"))
                    sum_sust = sum((Decimal(str(ln["subtrahend"])) for ln in lineas_ret), Decimal("0.00"))
                    sum_ret = sum((Decimal(str(ln["_preview"]["retenido"])) for ln in lineas_ret), Decimal("0.00"))
                    sum_perc = sum((Decimal(str(ln["_preview"]["percibido"])) for ln in lineas_ret), Decimal("0.00"))
                    # Si el usuario además está escribiendo otra factura en curso, sumarla al preview
                    if base_d > 0 and tot_d > 0:
                        pr_cur = fiscal_service.calcular_preview_retencion(
                            doc_type=tipo_ret, taxable_base=base_d, total_amount=tot_d,
                            tax_rate_pct=tax_p, retention_pct=ret_p, subtrahend=sust_d,
                        )
                        sum_base += pr_cur["base"]
                        sum_iva += pr_cur["iva"]
                        sum_sust += sust_d
                        sum_ret += pr_cur["retenido"]
                        sum_perc += pr_cur["percibido"]
                    lbl_res_base.value = f"Bs. {formatear_monto_ve(sum_base)}"
                    if es_iva:
                        lbl_res_mid_titulo.value = f"Total IVA ({len(lineas_ret)} fact.):"
                        lbl_res_mid.value = f"Bs. {formatear_monto_ve(sum_iva)}"
                        lbl_res_ret_titulo.value = "TOTAL RETENIDO:"
                    else:
                        lbl_res_mid_titulo.value = "Total Sustraendo:"
                        lbl_res_mid.value = f"- Bs. {formatear_monto_ve(sum_sust)}" if sum_sust > 0 else "Bs. 0,00"
                        lbl_res_ret_titulo.value = f"TOTAL ISLR ({len(lineas_ret)} fact.):"
                    lbl_res_ret.value = f"Bs. {formatear_monto_ve(sum_ret)}"
                    lbl_res_perc.value = f"Bs. {formatear_monto_ve(sum_perc)}"
                    tiene_datos = True
                else:
                    pr = fiscal_service.calcular_preview_retencion(
                        doc_type=tipo_ret,
                        taxable_base=base_d,
                        total_amount=tot_d,
                        tax_rate_pct=tax_p,
                        retention_pct=ret_p,
                        subtrahend=sust_d,
                    )
                    lbl_res_base.value = f"Bs. {formatear_monto_ve(pr['base'])}"
                    if es_iva:
                        lbl_res_mid_titulo.value = f"IVA Factura ({int(tax_p)}%):"
                        lbl_res_mid.value = f"Bs. {formatear_monto_ve(pr['iva'])}"
                        lbl_res_ret_titulo.value = f"RETENIDO ({int(ret_p)}%):"
                    else:
                        lbl_res_mid_titulo.value = "Sustraendo:"
                        lbl_res_mid.value = f"- Bs. {formatear_monto_ve(sust_d)}" if sust_d > 0 else "Bs. 0,00"
                        lbl_res_ret_titulo.value = f"ISLR RETENIDO ({ret_p}%):"
                    lbl_res_ret.value = f"Bs. {formatear_monto_ve(pr['retenido'])}"
                    lbl_res_perc.value = f"Bs. {formatear_monto_ve(pr['percibido'])}"
                    tiene_datos = (base_d > 0) and (tot_d > 0)

                btn_emit_ret.disabled = sending_lock_ret["active"] or (not ficha_ok) or (not tiene_datos)
                for ctrl in (
                    banner_prov,
                    lbl_res_base,
                    lbl_res_mid_titulo,
                    lbl_res_mid,
                    lbl_res_ret_titulo,
                    lbl_res_ret,
                    lbl_res_perc,
                    btn_emit_ret,
                ):
                    _safe_update(ctrl)

            def _render_lineas_ret():
                col_lineas_ret.controls.clear()
                for idx, ln in enumerate(lineas_ret):
                    def _rm_ln(_e, i=idx):
                        lineas_ret.pop(i)
                        _render_lineas_ret()

                    col_lineas_ret.controls.append(
                        ft.Container(
                            bgcolor=COLOR_SURFACE_HIGH,
                            padding=ft.Padding.only(left=10, right=4, top=4, bottom=4),
                            border_radius=ft.BorderRadius.all(10),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.28, color_tema)),
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Column(
                                        expand=True,
                                        spacing=1,
                                        controls=[
                                            ft.Text(
                                                f"Fact. {ln['document_number']} · Ctrl {ln['control_number']}",
                                                size=11,
                                                weight=ft.FontWeight.W_600,
                                                color=COLOR_TEXT_PRIMARY,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            ft.Text(
                                                f"Base Bs. {formatear_monto_ve(ln['taxable_base'])} · Ret: Bs. {formatear_monto_ve(ln['_preview']['retenido'])}",
                                                size=10,
                                                color=color_tema,
                                            ),
                                        ],
                                    ),
                                    ft.IconButton(ft.Icons.DELETE_OUTLINE_ROUNDED, icon_size=16, icon_color=COLOR_EXPENSE, on_click=_rm_ln),
                                ],
                            ),
                        )
                    )
                _safe_update(col_lineas_ret)
                _recalc_ret()

            def _agregar_factura_ret(_e=None):
                ln, err = _construir_linea_ret_actual()
                if err or not ln:
                    mostrar_snackbar(page, err or "Complete los datos de la factura.", es_exito=False)
                    return
                lineas_ret.append(ln)
                txt_f_num.value = ""
                txt_f_ctrl.value = ""
                txt_f_total.value = "00,00"
                txt_f_base.value = "00,00"
                if not es_iva:
                    txt_islr_sust.value = "00,00"
                for c in (txt_f_num, txt_f_ctrl, txt_f_total, txt_f_base, txt_islr_sust):
                    _safe_update(c)
                _render_lineas_ret()

            recalc_cb["fn"] = _recalc_ret
            seg_ret_pct.on_change = _recalc_ret
            seg_iva_aliq.on_change = _recalc_ret
            txt_islr_pct.on_change = _recalc_ret

            async def _cargar_proveedores(forzar: bool = False):
                await asegurar_negocio_fn()
                if forzar or not estado_ui.get("clientes_cache"):
                    res_c = await asyncio.to_thread(api_fact.listar_clientes)
                    if res_c.get("ok"):
                        estado_ui["clientes_cache"] = res_c.get("data") or []
                        if estado_ui["clientes_cache"] and (not prov_sel_id["val"] or forzar):
                            prov_sel_id["val"] = str(estado_ui["clientes_cache"][-1 if forzar else 0]["id"])
                _sincronizar_tarjeta_prov()
                _recalc_ret()

            async def _confirmar_ret(_e):
                if sending_lock_ret["active"]:
                    return
                prov_cli = _prov_actual()
                ok_f, falt = fiscal_service.validar_ficha_comprador(prov_cli)
                if not ok_f or not prov_cli:
                    mostrar_snackbar(page, "⚠️ Ficha del sujeto retenido incompleta: " + ", ".join(falt), es_exito=False)
                    return

                # Armar lista final: facturas ya agregadas + factura actual si está llena
                items_enviar: list[dict[str, Any]] = [
                    {k: v for k, v in ln.items() if k != "_preview"} for ln in lineas_ret
                ]
                hay_en_curso = bool((txt_f_num.value or "").strip() or parsear_monto_ve(txt_f_base.value) > 0)
                if hay_en_curso or not items_enviar:
                    ln_cur, err_cur = _construir_linea_ret_actual()
                    if err_cur or not ln_cur:
                        if not items_enviar:
                            mostrar_snackbar(page, err_cur or "Complete los datos de la factura.", es_exito=False)
                            return
                    else:
                        items_enviar.append({k: v for k, v in ln_cur.items() if k != "_preview"})

                sending_lock_ret["active"] = True
                btn_emit_ret.disabled = True
                btn_emit_ret.content = ft.Text("Enviando...", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT)
                _safe_update(btn_emit_ret)
                try:
                    await asegurar_negocio_fn(notificar_error=True)
                    payload_ret = {
                        "doc_type": tipo_ret,
                        "sale_or_payment_ref": ret_ref_state["ref"],
                        "currency": "VES",
                        "bcv_rate": "1.0000",
                        "buyer": {
                            "rif": prov_cli["rif"],
                            "name": prov_cli["razon_social"],
                            "address": prov_cli["direccion_fiscal"],
                            "email": prov_cli["email"],
                            "phone": prov_cli.get("telefono") or "",
                            "notify": bool(sw_notificar_ret.value),
                        },
                        "retention_items": items_enviar,
                    }
                    res = await asyncio.to_thread(fiscal_service.emitir_documento_tfhka, payload_ret)
                    if res.get("ok"):
                        cerrar_dialogo(page, dlg_ret)
                        mostrar_snackbar(page, f"✅ Retención emitida · Control: {res['data'].get('control_number')}", es_exito=True)
                        if on_emitido:
                            on_emitido()
                    elif res.get("doubtful"):
                        cerrar_dialogo(page, dlg_ret)
                        mostrar_snackbar(page, "⚠️ Emisión DUDOSA. Verifique estado en el historial.", es_exito=False)
                        if on_emitido:
                            on_emitido()
                    else:
                        ret_ref_state["ref"] = f"RET{tipo_ret}-UI-{uuid.uuid4().hex[:14].upper()}"
                        mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error emitiendo retención')}", es_exito=False)
                finally:
                    sending_lock_ret["active"] = False
                    btn_emit_ret.content = ft.Row(
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=6,
                        tight=True,
                        controls=[
                            ft.Icon(ft.Icons.VERIFIED_OUTLINED, size=15, color=COLOR_ON_ACCENT),
                            ft.Text("Emitir Retención", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                        ],
                    )
                    _recalc_ret()

            btn_emit_ret.on_click = _confirmar_ret

            card_proveedor = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=8,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text(
                                    "SUJETO RETENIDO · PROVEEDOR",
                                    size=10,
                                    weight=ft.FontWeight.W_700,
                                    color=COLOR_TEXT_MUTED,
                                ),
                                ft.Container(
                                    bgcolor=ft.Colors.with_opacity(0.12, color_tema),
                                    border=ft.Border.all(1, ft.Colors.with_opacity(0.38, color_tema)),
                                    border_radius=ft.BorderRadius.all(8),
                                    padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                                    ink=True,
                                    on_click=lambda _: abrir_modal_cliente_fn(
                                        cliente_edit=_prov_actual(),
                                        on_guardado=lambda: page.run_task(_cargar_proveedores, True),
                                    ),
                                    content=ft.Row(
                                        spacing=4,
                                        tight=True,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        controls=[
                                            ft.Icon(ft.Icons.EDIT_OUTLINED, size=12, color=color_tema),
                                            ft.Text("Editar", size=10, weight=ft.FontWeight.BOLD, color=color_tema),
                                        ],
                                    ),
                                ),
                            ],
                        ),
                        btn_selector_prov,
                        banner_prov,
                        _fila_switch_notificar(
                            sw_notificar_ret,
                            "Enviar copia al correo del proveedor",
                            color_tema,
                        ),
                    ],
                ),
            )

            card_factura_prov = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=12,
                    controls=[
                        ft.Text(
                            "FACTURA DEL PROVEEDOR",
                            size=10,
                            weight=ft.FontWeight.W_700,
                            color=COLOR_TEXT_MUTED,
                        ),
                        txt_f_fecha,
                        ft.Row([txt_f_num, txt_f_ctrl], spacing=8),
                        txt_f_total,
                        txt_f_base,
                        ft.Container(
                            bgcolor=ft.Colors.with_opacity(0.10, color_tema),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, color_tema)),
                            border_radius=ft.BorderRadius.all(12),
                            padding=ft.Padding.symmetric(vertical=8, horizontal=12),
                            ink=True,
                            on_click=_agregar_factura_ret,
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.CENTER,
                                spacing=6,
                                controls=[
                                    ft.Icon(ft.Icons.ADD_CIRCLE_OUTLINE_ROUNDED, size=15, color=color_tema),
                                    ft.Text("Agregar factura (multi-factura)", size=11, weight=ft.FontWeight.BOLD, color=color_tema),
                                ],
                            ),
                        ),
                        col_lineas_ret,
                    ],
                ),
            )

            param_ctrls: list[ft.Control] = (
                [
                    ft.Text("ALÍCUOTA IVA DE LA FACTURA", size=9, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    seg_iva_aliq,
                    ft.Text("PORCENTAJE A RETENER (SENIAT)", size=9, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    seg_ret_pct,
                ]
                if es_iva
                else [
                    ft.Text("PARÁMETROS DECRETO 1808 (ISLR)", size=9, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    ft.Row([txt_islr_pct, txt_islr_cod], spacing=8),
                    txt_islr_sust,
                    ft.Text(
                        "Ej. 053 Servicios · 001 Honorarios · 055 Comisiones",
                        size=10,
                        color=COLOR_TEXT_MUTED,
                    ),
                ]
            )
            card_parametros = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(spacing=10, controls=param_ctrls),
            )

            card_resumen_ret = ft.Container(
                gradient=gradiente_hero(),
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.35, color_tema)),
                content=ft.Column(
                    spacing=4,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[ft.Text("Base Imponible:", size=11, color=COLOR_TEXT_MUTED), lbl_res_base],
                        ),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[lbl_res_mid_titulo, lbl_res_mid],
                        ),
                        ft.Divider(height=6, color=COLOR_BORDER_SUBTLE),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[lbl_res_ret_titulo, lbl_res_ret],
                        ),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[ft.Text("Neto Percibido:", size=10, color=COLOR_TEXT_MUTED), lbl_res_perc],
                        ),
                    ],
                ),
            )

            dlg_ret = ft.AlertDialog(
                bgcolor=COLOR_BG,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
                title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
                content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
                actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=6),
                title=ft.Row(
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(
                            width=34,
                            height=34,
                            border_radius=ft.BorderRadius.all(10),
                            bgcolor=ft.Colors.with_opacity(0.14, color_tema),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, color_tema)),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(icono_tema, color=color_tema, size=18),
                        ),
                        ft.Column(
                            spacing=1,
                            expand=True,
                            controls=[
                                ft.Text(
                                    titulo_ret,
                                    size=14,
                                    weight=ft.FontWeight.BOLD,
                                    color=COLOR_TEXT_PRIMARY,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(subtitulo_ret, size=10, color=COLOR_TEXT_MUTED),
                            ],
                        ),
                    ],
                ),
                content=ft.Container(
                    width=335,
                    height=_altura_modal(465),
                    padding=ft.Padding.only(top=4, right=6),
                    content=ft.Column(
                        spacing=10,
                        scroll=ft.ScrollMode.AUTO,
                        controls=[
                            card_proveedor,
                            card_factura_prov,
                            card_parametros,
                            card_resumen_ret,
                        ],
                    ),
                ),
                actions=[
                    ft.Container(
                        width=335,
                        content=ft.Row(
                            spacing=8,
                            controls=[
                                ft.OutlinedButton(
                                    "Cancelar",
                                    height=42,
                                    style=ft.ButtonStyle(
                                        side=ft.BorderSide(1, COLOR_BORDER_SUBTLE),
                                        color=COLOR_TEXT_MUTED,
                                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                                    ),
                                    on_click=lambda _: cerrar_dialogo(page, dlg_ret),
                                ),
                                btn_emit_ret,
                            ],
                        ),
                    )
                ],
            )
            _recalc_ret()
            abrir_dialogo(page, dlg_ret)
            if page and hasattr(page, "run_task"):
                page.run_task(_cargar_proveedores)

        exigir_pin_dueno(
            page,
            titulo_accion=f"Autorizar {titulo_ret}",
            descripcion="Los comprobantes de retención fiscal requieren autorización del Administrador (PIN de Dueño).",
            on_autorizado=_abrir_form_ret,
        )

    # =========================================================================
    # MODAL: REPORTES TRIBUTARIOS SENIAT (LIBRO DE VENTAS + TXT RETENCIONES IVA)
    # =========================================================================
    def abrir_modal_reportes_fiscales():
        if not es_admin:
            mostrar_snackbar(page, "Solo el Administrador puede exportar reportes SENIAT.", es_exito=False)
            return

        hoy = datetime.now()
        pad_sel = ft.Padding.symmetric(horizontal=10, vertical=8)
        dd_anio = ft.Dropdown(
            label="Año",
            value=str(hoy.year),
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=pad_sel,
            expand=2,
            options=[ft.dropdown.Option(str(y), str(y)) for y in range(hoy.year - 2, hoy.year + 2)],
        )
        _MESES = [
            ("1", "Enero"), ("2", "Febrero"), ("3", "Marzo"), ("4", "Abril"),
            ("5", "Mayo"), ("6", "Junio"), ("7", "Julio"), ("8", "Agosto"),
            ("9", "Septiembre"), ("10", "Octubre"), ("11", "Noviembre"), ("12", "Diciembre"),
        ]
        dd_mes = ft.Dropdown(
            label="Mes",
            value=str(hoy.month),
            border=borde,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=pad_sel,
            expand=3,
            options=[ft.dropdown.Option(k, v) for k, v in _MESES],
        )
        seg_periodo = CyberSegmentedTabs(
            items=[
                ("ALL", "Mes", None),
                ("Q1", "1ra Quinc.", None),
                ("Q2", "2da Quinc.", None),
            ],
            initial_value="ALL",
        )

        lbl_rep_docs = ft.Text("Consultando período...", size=11, color=COLOR_TEXT_MUTED)
        lbl_rep_ventas = ft.Text("Bs. 0,00", size=12, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY)
        lbl_rep_iva = ft.Text("Bs. 0,00", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT)
        lbl_rep_igtf = ft.Text("Bs. 0,00", size=11, color=COLOR_WARN)
        lbl_rep_ret_iva = ft.Text("Bs. 0,00", size=12, weight=ft.FontWeight.BOLD, color=COLOR_INCOME)

        async def _cargar_resumen(_e=None):
            anio = int(dd_anio.value or hoy.year)
            mes = int(dd_mes.value or hoy.month)
            per = seg_periodo.value or "ALL"
            res = await asyncio.to_thread(
                fiscal_service.obtener_resumen_reportes_fiscales,
                year=anio,
                month=mes,
                period=per,
            )
            if res.get("ok") and isinstance(res.get("data"), dict):
                d = res["data"]
                cnt = d.get("counts") or {}
                lbl_rep_docs.value = (
                    f"Fac: {cnt.get('facturas', 0)} · NC: {cnt.get('notas_credito', 0)} · "
                    f"ND: {cnt.get('notas_debito', 0)} · Ret. IVA: {cnt.get('retenciones_iva', 0)}"
                )
                lbl_rep_ventas.value = f"Bs. {formatear_monto_ve(d.get('total_ventas_con_iva'))}"
                lbl_rep_iva.value = f"Bs. {formatear_monto_ve(d.get('total_iva'))}"
                lbl_rep_igtf.value = f"Bs. {formatear_monto_ve(d.get('total_igtf'))}"
                lbl_rep_ret_iva.value = f"Bs. {formatear_monto_ve(d.get('total_retenciones_iva'))}"
            else:
                lbl_rep_docs.value = f"⚠️ {res.get('error', 'Sin conexión al Gateway Fiscal')}"
            for c in (lbl_rep_docs, lbl_rep_ventas, lbl_rep_iva, lbl_rep_igtf, lbl_rep_ret_iva):
                _safe_update(c)

        dd_anio.on_select = lambda _: page.run_task(_cargar_resumen) if hasattr(page, "run_task") else None
        dd_mes.on_select = lambda _: page.run_task(_cargar_resumen) if hasattr(page, "run_task") else None
        seg_periodo.on_change = lambda _: page.run_task(_cargar_resumen) if hasattr(page, "run_task") else None

        async def _exportar_archivo(tipo: str):
            anio = int(dd_anio.value or hoy.year)
            mes = int(dd_mes.value or hoy.month)
            per = seg_periodo.value or "ALL"
            if tipo in ("xlsx", "csv"):
                res = await asyncio.to_thread(
                    fiscal_service.descargar_libro_ventas_seniat,
                    year=anio,
                    month=mes,
                    period=per,
                    fmt=tipo,
                )
                ext = tipo
            else:
                res = await asyncio.to_thread(
                    fiscal_service.descargar_txt_retenciones_iva,
                    year=anio,
                    month=mes,
                    period=per,
                )
                ext = "txt"
            if not res.get("ok"):
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'No se pudo generar el archivo')}", es_exito=False)
                return
            raw_bytes: bytes = res.get("bytes") or b""
            if len(raw_bytes) == 0:
                msg_vacio = (
                    "ℹ️ No hay comprobantes de retención de IVA emitidos en este período."
                    if ext == "txt"
                    else "ℹ️ No hay documentos fiscales emitidos en este período."
                )
                mostrar_snackbar(page, msg_vacio, es_exito=False)
                return

            # En Flet 1.x FilePicker es un Service (NUNCA se agrega a page.overlay).
            picker = file_picker if file_picker is not None else ft.FilePicker()
            try:
                guardado = await picker.save_file(
                    dialog_title="Guardar Reporte Fiscal SENIAT",
                    file_name=str(res.get("filename") or f"reporte_seniat.{ext}"),
                    allowed_extensions=[ext],
                    src_bytes=raw_bytes,
                )
                if guardado:
                    # En escritorio, garantizar escritura efectiva de bytes si el diálogo devolvió la ruta
                    if isinstance(guardado, str):
                        try:
                            if not os.path.exists(guardado) or os.path.getsize(guardado) == 0:
                                with open(guardado, "wb") as f_out:
                                    f_out.write(raw_bytes)
                        except OSError:
                            pass
                    mostrar_snackbar(page, f"✅ Reporte guardado: {res.get('filename')}", es_exito=True)
            except Exception as exc:
                mostrar_snackbar(page, f"⚠️ Error guardando archivo: {exc}", es_exito=False)

        dlg_rep = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
            title=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=34,
                        height=34,
                        border_radius=ft.BorderRadius.all(10),
                        gradient=gradiente_holo(),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.SUMMARIZE_ROUNDED, color=COLOR_ACCENT, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        expand=True,
                        controls=[
                            ft.Text("Reportes Fiscales SENIAT", size=14, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Libro de Ventas · TXT Retenciones IVA", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=335,
                height=_altura_modal(410),
                padding=ft.Padding.only(top=4, right=6),
                content=ft.Column(
                    spacing=10,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        ft.Container(
                            gradient=gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(12),
                            border_radius=ft.BorderRadius.all(14),
                            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                            content=ft.Column(
                                spacing=10,
                                controls=[
                                    ft.Text("PERÍODO FISCAL", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                                    ft.Row([dd_mes, dd_anio], spacing=8),
                                    seg_periodo,
                                ],
                            ),
                        ),
                        ft.Container(
                            gradient=gradiente_hero(),
                            padding=ft.Padding.all(12),
                            border_radius=ft.BorderRadius.all(14),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, COLOR_ACCENT)),
                            content=ft.Column(
                                spacing=4,
                                controls=[
                                    lbl_rep_docs,
                                    ft.Divider(height=6, color=COLOR_BORDER_SUBTLE),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Ventas c/ IVA:", size=11, color=COLOR_TEXT_MUTED), lbl_rep_ventas]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Débito IVA:", size=11, color=COLOR_TEXT_MUTED), lbl_rep_iva]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("IGTF (3%):", size=11, color=COLOR_TEXT_MUTED), lbl_rep_igtf]),
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Retenciones IVA:", size=11, color=COLOR_TEXT_MUTED), lbl_rep_ret_iva]),
                                ],
                            ),
                        ),
                        ft.FilledButton(
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.CENTER,
                                spacing=6,
                                controls=[
                                    ft.Icon(ft.Icons.TABLE_VIEW_ROUNDED, size=16, color=COLOR_ON_ACCENT),
                                    ft.Text("Libro de Ventas (.xlsx)", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                                ],
                            ),
                            height=40,
                            style=ft.ButtonStyle(
                                bgcolor=COLOR_ACCENT,
                                color=COLOR_ON_ACCENT,
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                            ),
                            on_click=lambda _: page.run_task(_exportar_archivo, "xlsx"),
                        ),
                        ft.Row(
                            spacing=8,
                            controls=[
                                ft.OutlinedButton(
                                    content=ft.Row(
                                        alignment=ft.MainAxisAlignment.CENTER,
                                        spacing=5,
                                        tight=True,
                                        controls=[
                                            ft.Icon(ft.Icons.DESCRIPTION_OUTLINED, size=14, color=COLOR_ACCENT),
                                            ft.Text("Libro (.csv)", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT, no_wrap=True),
                                        ],
                                    ),
                                    expand=True,
                                    height=38,
                                    style=ft.ButtonStyle(
                                        side=ft.BorderSide(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                                    ),
                                    on_click=lambda _: page.run_task(_exportar_archivo, "csv"),
                                ),
                                ft.OutlinedButton(
                                    content=ft.Row(
                                        alignment=ft.MainAxisAlignment.CENTER,
                                        spacing=5,
                                        tight=True,
                                        controls=[
                                            ft.Icon(ft.Icons.UPLOAD_FILE_ROUNDED, size=14, color=COLOR_INCOME),
                                            ft.Text("TXT IVA", size=11, weight=ft.FontWeight.BOLD, color=COLOR_INCOME, no_wrap=True),
                                        ],
                                    ),
                                    expand=True,
                                    height=38,
                                    style=ft.ButtonStyle(
                                        side=ft.BorderSide(1, ft.Colors.with_opacity(0.45, COLOR_INCOME)),
                                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                                    ),
                                    on_click=lambda _: page.run_task(_exportar_archivo, "txt"),
                                ),
                            ],
                        ),
                    ],
                ),
            ),
            actions=[
                ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_rep)),
            ],
        )
        abrir_dialogo(page, dlg_rep)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_resumen)

    return {
        "abrir_modal_emitir_tfhka": abrir_modal_emitir_tfhka,
        "abrir_detalle_tfhka": abrir_detalle_tfhka,
        "abrir_modal_nc_tfhka": abrir_modal_nc_tfhka,
        "abrir_modal_nd_tfhka": abrir_modal_nd_tfhka,
        "abrir_modal_guia_tfhka": abrir_modal_guia_tfhka,
        "abrir_modal_retencion_tfhka": abrir_modal_retencion_tfhka,
        "abrir_modal_reportes_fiscales": abrir_modal_reportes_fiscales,
        "tfhka_state": tfhka_state,
    }
