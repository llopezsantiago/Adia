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
from datetime import datetime
from decimal import Decimal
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
from src.utils.bcv_module import obtener_tasas_bcv_cache
from src.utils.currency_input import (
    decimal_a_mascara_ve,
    formatear_monto_ve,
    parsear_monto_ve,
    vincular_mascara_moneda,
)
from src.utils.feedback import abrir_dialogo, cerrar_dialogo, mostrar_snackbar

_ESTADO_BADGE = {
    "issued": ("EMITIDA", COLOR_INCOME),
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

    def _altura_modal(base: int = 460) -> int:
        try:
            h = float(getattr(page, "height", 0) or 0)
            if h > 300:
                return min(base, max(330, int(h * 0.56)))
        except Exception:
            pass
        return base

    async def _abrir_url_externa(url: str):
        if not url:
            mostrar_snackbar(page, "⚠️ Enlace de archivo no disponible aún.", es_exito=False)
            return
        try:
            if hasattr(page, "launch_url"):
                res = page.launch_url(url)
                if asyncio.iscoroutine(res):
                    await res
                return
        except Exception:
            pass
        mostrar_snackbar(page, f"Enlace generado: {url[:60]}...", es_exito=True)

    # =========================================================================
    # MODAL: EMITIR NOTA DE CRÉDITO TFHKA (PROTEGIDA POR PIN DE DUEÑO)
    # =========================================================================
    def abrir_modal_nc_tfhka(doc_origen: dict[str, Any], on_emitida=None):
        def _abrir_formulario_nc():
            nc_ref_state = {"ref": f"NC-UI-{uuid.uuid4().hex[:16].upper()}"}
            txt_motivo = ft.TextField(
                label="Motivo de anulación / Nota de Crédito",
                hint_text="Ej. Devolución total / Error en datos fiscales",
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
                motivo = (txt_motivo.value or "").strip()
                if len(motivo) < 4:
                    mostrar_snackbar(page, "Indique un motivo fiscal de al menos 4 caracteres.", es_exito=False)
                    return

                btn_emitir_nc.disabled = True
                btn_emitir_nc.content = ft.Text("Enviando...")
                _safe_update(btn_emitir_nc)

                try:
                    items_orig = doc_origen.get("items") or []
                    items_payload = [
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
                    total_sin_igtf = (
                        Decimal(str(doc_origen.get("subtotal") or "0"))
                        + Decimal(str(doc_origen.get("iva_total") or "0"))
                    )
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
                            "email": str(doc_origen.get("customer_email") or "cliente@correo.com"),
                        },
                        "items": items_payload,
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
                        "observations": f"NC sobre Factura #{doc_origen.get('internal_number')} · {motivo}",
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
                    btn_emitir_nc.disabled = False
                    btn_emitir_nc.content = ft.Text("Emitir NC")
                    _safe_update(btn_emitir_nc)

            btn_emitir_nc.on_click = _confirmar_nc

            dlg_nc = ft.AlertDialog(
                bgcolor=COLOR_BG,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
                title=ft.Text("Nota de Crédito TFHKA", size=15, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
                content=ft.Container(
                    width=320,
                    content=ft.Column(
                        tight=True,
                        spacing=10,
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
                                            color=COLOR_EXPENSE,
                                            weight=ft.FontWeight.BOLD,
                                        ),
                                    ],
                                ),
                            ),
                            txt_motivo,
                        ],
                    ),
                ),
                actions=[
                    ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_nc)),
                    btn_emitir_nc,
                ],
            )
            abrir_dialogo(page, dlg_nc)

        exigir_pin_dueno(
            page,
            titulo_accion="Autorizar Nota de Crédito",
            descripcion="La emisión de una Nota de Crédito anula fiscalmente la factura en TFHKA. Ingrese su PIN de Dueño.",
            on_autorizado=_abrir_formulario_nc,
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
        pay_status = str(doc.get("payment_status") or ("CONCILIADO" if doc_type == "02" else "PENDIENTE")).upper()
        paid_val = Decimal(str(doc.get("paid_amount_bs") or "0.00"))
        bal_val = Decimal(
            str(
                doc.get("balance_due_bs")
                if doc.get("balance_due_bs") is not None
                else (Decimal("0.00") if doc_type == "02" else (doc.get("grand_total") or "0.00"))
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

        async def _descargar_archivo(tipo: str):
            res = await asyncio.to_thread(fiscal_service.obtener_archivos_tfhka, str(doc["id"]))
            if not res.get("ok"):
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error obteniendo archivos')}", es_exito=False)
                return
            files = res["data"] or {}
            url = files.get("pdf_signed_url") if tipo == "pdf" else files.get("xml_signed_url")
            if not url and tipo == "pdf" and files.get("qr_url"):
                url = files.get("qr_url")
            if not url:
                mostrar_snackbar(
                    page,
                    f"⚠️ El archivo {tipo.upper()} aún no está disponible en Storage.",
                    es_exito=False,
                )
                return
            await _abrir_url_externa(url)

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
            if bal_val > Decimal("0.00") and doc_type != "02" and callable(ir_a_cobrar_fn):
                doc_para_cobro = {
                    "id": str(doc["id"]),
                    "_source": "tfhka",
                    "numero_documento": f"FAC #{doc.get('internal_number')} (Ctrl {doc.get('control_number') or 'OK'})",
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
                                    ft.Icon(ft.Icons.PICTURE_AS_PDF_ROUNDED, size=15, color=COLOR_ON_ACCENT),
                                    ft.Text("PDF / QR", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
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
                        ft.OutlinedButton(
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.CENTER,
                                spacing=5,
                                tight=True,
                                controls=[
                                    ft.Icon(ft.Icons.CODE_ROUNDED, size=15, color=COLOR_INCOME),
                                    ft.Text("XML", size=12, weight=ft.FontWeight.BOLD, color=COLOR_INCOME),
                                ],
                            ),
                            expand=True,
                            height=38,
                            style=ft.ButtonStyle(
                                side=ft.BorderSide(1, COLOR_INCOME),
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                            ),
                            on_click=lambda _: page.run_task(_descargar_archivo, "xml"),
                        ),
                    ],
                )
            )
            if es_admin and doc_type == "01":
                filas_footer.append(
                    ft.Row(
                        controls=[
                            ft.OutlinedButton(
                                content=ft.Row(
                                    alignment=ft.MainAxisAlignment.CENTER,
                                    spacing=6,
                                    controls=[
                                        ft.Icon(ft.Icons.LOCK_OUTLINE_ROUNDED, size=14, color=COLOR_EXPENSE),
                                        ft.Text("Emitir Nota de Crédito", size=12, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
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
                            )
                        ]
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

        body_controls: list[ft.Control] = [
            ft.Container(
                bgcolor=COLOR_SURFACE_HIGH,
                padding=ft.Padding.all(10),
                border_radius=ft.BorderRadius.all(10),
                content=ft.Column(
                    spacing=3,
                    controls=[
                        _fila_kv("Correlativo Interno:", f"{doc.get('series') or ''}-{doc.get('internal_number')}"),
                        _fila_kv(
                            "N° de Control TFHKA:",
                            str(doc.get("control_number") or "Sin asignar"),
                            bold=True,
                            color=COLOR_INCOME if doc.get("control_number") else COLOR_WARN,
                        ),
                        _fila_kv("Fecha emisión:", _fmt_fecha(doc.get("issued_at") or doc.get("created_at"))),
                        _fila_kv("Tasa BCV:", f"Bs. {formatear_monto_ve(doc.get('bcv_rate'))}"),
                    ],
                ),
            ),
            ft.Container(
                bgcolor=COLOR_SURFACE_HIGH,
                padding=ft.Padding.all(10),
                border_radius=ft.BorderRadius.all(10),
                content=ft.Column(
                    spacing=2,
                    controls=[
                        ft.Text("COMPRADOR", size=9, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                        ft.Text(str(doc.get("customer_name") or ""), size=12, weight=ft.FontWeight.BOLD),
                        ft.Text(f"RIF: {doc.get('customer_rif') or ''}", size=11, color=ft.Colors.WHITE),
                        ft.Text(f"Correo: {doc.get('customer_email') or 'N/A'}", size=10, color=COLOR_TEXT_MUTED),
                    ],
                ),
            ),
        ]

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

        body_controls.extend([
            ft.Text("ÍTEMS", size=10, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
            *(items_controls or [ft.Text("Sin ítems", size=11, color=COLOR_TEXT_MUTED)]),
            ft.Container(
                gradient=gradiente_hero(),
                padding=ft.Padding.all(10),
                border_radius=ft.BorderRadius.all(12),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
                content=ft.Column(
                    spacing=3,
                    controls=[
                        _fila_kv("Exento:", f"Bs. {formatear_monto_ve(doc.get('exempt_total'))}"),
                        _fila_kv("Base G (16%):", f"Bs. {formatear_monto_ve(doc.get('taxable_base_g'))}"),
                        _fila_kv("Base R (8%):", f"Bs. {formatear_monto_ve(doc.get('taxable_base_r'))}"),
                        _fila_kv("Base A (31%):", f"Bs. {formatear_monto_ve(doc.get('taxable_base_a'))}"),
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
                    ],
                ),
            ),
        ])

        if status == "issued" and doc_type != "02":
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
        if page and hasattr(page, "run_task") and status == "issued" and doc_type != "02":
            page.run_task(_cargar_pagos_tfhka)

    # =========================================================================
    # MODAL: EMITIR FACTURA DIGITAL TFHKA (VALIDACIÓN FICHA + PAGOS + IGTF)
    # =========================================================================
    def abrir_modal_emitir_tfhka(on_emitido=None):
        tasa_usd, _ = obtener_tasas_bcv_cache()
        tasa_ini = tasa_usd if tasa_usd > 0 else 56.50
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
        lbl_iva = ft.Text("Bs. 0,00", size=11, color=COLOR_TEXT_PRIMARY)
        lbl_igtf = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.BOLD, color=COLOR_WARN)
        lbl_tot_bs = ft.Text("Bs. 0,00", size=14, weight=ft.FontWeight.W_800, color=COLOR_ACCENT)
        lbl_tot_usd = ft.Text("US$ 0,00", size=11, color=COLOR_TEXT_MUTED)
        lbl_pago_resumen = ft.Text("100% Bolívares (Pago Móvil)", size=10, color=COLOR_TEXT_MUTED)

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

        seg_modo_pago = CyberSegmentedTabs(
            items=[
                ("VES", "Bolívares", None),
                ("USD", "Divisa $", None),
                ("MIX", "Mixto", None),
            ],
            initial_value="VES",
        )

        txt_monto_usd_mix = vincular_mascara_moneda(
            ft.TextField(
                label="Porción pagada en USD ($)",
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
            if total_con_iva <= Decimal("0"):
                return []
            if modo == "VES":
                return [{
                    "method_code": "02",
                    "description": "Pago Movil",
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
                usd_amt = fiscal_service.q2(total_pagar / tasa_dec) if tasa_dec > 0 else Decimal("0.00")
                return [{
                    "method_code": "09",
                    "description": "Efectivo Divisa",
                    "currency": "USD",
                    "amount": f"{usd_amt:.2f}",
                    "exchange_rate": f"{tasa_dec:.4f}",
                }]

            # Modo MIX: porción USD ingresada + resto en Pago Móvil Bs (incluyendo IGTF 3% sobre la porción USD)
            usd_parcial = parsear_monto_ve(txt_monto_usd_mix.value)
            usd_bs = fiscal_service.q2(usd_parcial * tasa_dec)
            if usd_parcial <= Decimal("0"):
                return [{
                    "method_code": "02",
                    "description": "Pago Movil",
                    "currency": "VES",
                    "amount": f"{total_con_iva:.2f}",
                }]
            base_igtf = min(usd_bs, total_con_iva)
            igtf_est = fiscal_service.q2(base_igtf * Decimal("0.03")) if es_spe_now else Decimal("0.00")
            total_pagar = fiscal_service.q2(total_con_iva + igtf_est)
            bs_resto = fiscal_service.q2(total_pagar - usd_bs)
            pagos = [{
                "method_code": "09",
                "description": "Efectivo Divisa",
                "currency": "USD",
                "amount": f"{usd_parcial:.2f}",
                "exchange_rate": f"{tasa_dec:.4f}",
            }]
            if bs_resto > Decimal("0"):
                pagos.append({
                    "method_code": "02",
                    "description": "Pago Movil",
                    "currency": "VES",
                    "amount": f"{bs_resto:.2f}",
                })
            return pagos

        def _refrescar_validacion_y_preview(_ev=None):
            cli = _cliente_actual()
            ficha_ok, faltantes = fiscal_service.validar_ficha_comprador(cli)
            if ficha_ok:
                lbl_val_ficha.value = f"Ficha fiscal válida · {cli['rif']} · {cli['email']}"
                lbl_val_ficha.color = COLOR_INCOME
                ico_val_ficha.name = ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
                ico_val_ficha.color = COLOR_INCOME
                banner_ficha.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_INCOME))
            else:
                lbl_val_ficha.value = "Ficha incompleta: " + ", ".join(faltantes)
                lbl_val_ficha.color = COLOR_EXPENSE
                ico_val_ficha.name = ft.Icons.WARNING_AMBER_ROUNDED
                ico_val_ficha.color = COLOR_EXPENSE
                banner_ficha.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_EXPENSE))

            modo = seg_modo_pago.value or "VES"
            txt_monto_usd_mix.visible = modo == "MIX"
            wrap_monto_usd_mix.visible = modo == "MIX"

            tasa_dec = parsear_monto_ve(txt_tasa.value)
            if tasa_dec <= Decimal("0"):
                tasa_dec = Decimal("1")

            es_spe_now = _es_spe_actual()
            prev_base = fiscal_service.calcular_preview_tfhka(
                items_agregados,
                bcv_rate=tasa_dec,
                currency="VES",
                is_spe=es_spe_now,
                payments=[],
            )
            pagos_calc = _construir_pagos_preview(tasa_dec, prev_base["total_con_iva"])
            prev = fiscal_service.calcular_preview_tfhka(
                items_agregados,
                bcv_rate=tasa_dec,
                currency="VES",
                is_spe=es_spe_now,
                payments=pagos_calc,
            )

            lbl_sub.value = f"Bs. {formatear_monto_ve(prev['subtotal'])}"
            lbl_ex.value = f"Bs. {formatear_monto_ve(prev['exempt_total'])}"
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
            lbl_tot_usd.value = f"US$ {formatear_monto_ve(prev['grand_total_usd'])}"

            if pagos_calc:
                partes = [f"{p['description']}: {p['currency']} {formatear_monto_ve(p['amount'])}" for p in pagos_calc]
                lbl_pago_resumen.value = " · ".join(partes)
            else:
                lbl_pago_resumen.value = "Agregue ítems para calcular las formas de pago."

            btn_emitir.disabled = sending_lock["active"] or (not ficha_ok) or (len(items_agregados) == 0)

            for c in (
                banner_ficha,
                wrap_monto_usd_mix,
                txt_monto_usd_mix,
                lbl_sub,
                lbl_ex,
                lbl_iva,
                lbl_igtf,
                lbl_tot_bs,
                lbl_tot_usd,
                lbl_pago_resumen,
                btn_emitir,
            ):
                _safe_update(c)

        seg_modo_pago.on_change = _refrescar_validacion_y_preview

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
        col_items = ft.Column(spacing=6)

        def _render_items():
            col_items.controls.clear()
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
                                            f"{it['quantity']} × Bs. {formatear_monto_ve(it['unit_price'])} · [{it['tax_code']}]"
                                            + (f" · Desc Bs. {formatear_monto_ve(it['discount'])}" if Decimal(it["discount"]) > 0 else ""),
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
            d = (txt_desc.value or "").strip()
            try:
                cant = Decimal(str(txt_cant.value or "0").replace(",", "."))
                pu = parsear_monto_ve(txt_pu.value)
                disc = parsear_monto_ve(txt_desc_item.value)
                if not d or cant <= 0 or pu <= 0 or disc < 0:
                    raise ValueError()
            except Exception:
                mostrar_snackbar(page, "Complete descripción, cantidad (>0) y precio en Bs.", es_exito=False)
                return
            bruto_item = fiscal_service.q2(cant * pu)
            if disc > bruto_item:
                mostrar_snackbar(
                    page,
                    f"⚠️ El descuento (Bs. {formatear_monto_ve(disc)}) no puede superar el subtotal del ítem (Bs. {formatear_monto_ve(bruto_item)}).",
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
                prev_base = fiscal_service.calcular_preview_tfhka(
                    items_agregados, bcv_rate=tasa_dec, currency="VES", is_spe=_es_spe_actual()
                )
                pagos_calc = _construir_pagos_preview(tasa_dec, prev_base["total_con_iva"])

                payload = {
                    "doc_type": "01",
                    "sale_or_payment_ref": emit_ref_state["ref"],
                    "currency": "VES",
                    "bcv_rate": f"{tasa_dec:.4f}",
                    "buyer": {
                        "rif": cli["rif"],
                        "name": cli["razon_social"],
                        "address": cli["direccion_fiscal"],
                        "email": cli["email"],
                        "phone": cli.get("telefono") or "",
                    },
                    "items": items_agregados,
                    "payments": pagos_calc,
                    "include_other_currency": True,
                }

                res = await asyncio.to_thread(fiscal_service.emitir_documento_tfhka, payload)
                if res.get("ok"):
                    doc_out = res["data"]
                    cerrar_dialogo(page, dlg_emit)
                    mostrar_snackbar(
                        page,
                        f"✅ Factura emitida · N° Control: {doc_out.get('control_number')}",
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
                                    ft.Text("FORMA DE PAGO Y TASA BCV", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                                    ft.Container(padding=ft.Padding.only(top=2), content=txt_tasa),
                                    seg_modo_pago,
                                    wrap_monto_usd_mix,
                                    lbl_pago_resumen,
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
                                    ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[ft.Text("Exento:", size=11, color=COLOR_TEXT_MUTED), lbl_ex]),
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
        abrir_dialogo(page, dlg_emit)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_clientes_y_cfg)

    return {
        "abrir_modal_emitir_tfhka": abrir_modal_emitir_tfhka,
        "abrir_detalle_tfhka": abrir_detalle_tfhka,
        "abrir_modal_nc_tfhka": abrir_modal_nc_tfhka,
        "tfhka_state": tfhka_state,
    }
