# src/views/billing_view.py
"""Vista móvil de Facturación Digital, Notas de Entrega (1:1 y N:1) y Clientes.

Cliente delgado conectado a los endpoints /api/v1 del Backend Ubuntu:
- Formato de visualización fiscal alineado con Providencia SENIAT SNAT/2011/00071 (Art. 13)
  y Providencia SNAT/2024/000102 (Facturación Digital).
- Entrada monetaria con máscara 00,00 de derecha a izquierda (estilo POS) y vista previa IVA en vivo.
- Preserva idempotency_key (UUID) por intento para evitar duplicados ante cortes de red.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
import flet as ft

from src.api import facturacion_client as api_fact
from src.components.segmented_tabs import CyberSegmentedTabs
from src.core.session import SessionManager
from src.database.database import obtener_negocio_por_id
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BG,
    COLOR_BORDER,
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
from src.theme.styles import gradiente_glass, gradiente_hero, gradiente_holo, sombra_glow
from src.utils.bcv_module import obtener_tasas_bcv_cache
from src.utils.currency_input import (
    decimal_a_mascara_ve,
    formatear_monto_ve,
    parsear_monto_ve,
    vincular_mascara_moneda,
)
from src.utils.feedback import abrir_dialogo, cerrar_dialogo, mostrar_snackbar

_Q2 = Decimal("0.01")
_CIEN = Decimal("100")

_ETIQUETA_DOC_SENIAT = {
    "FACTURA": "FACTURA",
    "NOTA_ENTREGA": "NOTA DE ENTREGA",
    "NOTA_CREDITO": "NOTA DE CRÉDITO",
    "NOTA_DEBITO": "NOTA DE DÉBITO",
}

_ALICUOTAS_PREVIEW = {
    "EXENTO": Decimal("0.00"),
    "GENERAL": Decimal("16.00"),
    "REDUCIDA": Decimal("8.00"),
    "ADICIONAL": Decimal("31.00"),
}

_MARCA_IVA_LINEA = {
    "EXENTO": "(E)",
    "GENERAL": "(G 16%)",
    "REDUCIDA": "(R 8%)",
    "ADICIONAL": "(A 31%)",
}


def _badge(texto: str, color: str) -> ft.Container:
    return ft.Container(
        content=ft.Text(texto, size=9, weight=ft.FontWeight.BOLD, color=color),
        bgcolor=ft.Colors.with_opacity(0.14, color),
        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
        border_radius=ft.BorderRadius.all(6),
    )


def _color_estado_fiscal(estado: str) -> str:
    e = str(estado or "").upper()
    if e == "EMITIDO":
        return COLOR_INCOME
    if e == "CONTINGENCIA":
        return COLOR_WARN
    if e == "ANULADO":
        return COLOR_EXPENSE
    return COLOR_TEXT_MUTED


def _color_estado_cobro(estado: str) -> str:
    e = str(estado or "").upper()
    if e == "CONCILIADO":
        return COLOR_INCOME
    if e == "ABONADO_PARCIAL":
        return COLOR_ACCENT
    return COLOR_WARN


def _fmt_num(val: Any) -> str:
    return formatear_monto_ve(val)


def _fmt_cant(val: Any) -> str:
    """Formatea cantidades sin ceros decimales innecesarios (ej. 3.0000 -> 3, 2.5000 -> 2,5)."""
    try:
        dec = Decimal(str(val or "0")).normalize()
        txt = format(dec, "f")
        if "." in txt:
            txt = txt.rstrip("0").rstrip(".")
        return txt.replace(".", ",")
    except Exception:
        return str(val or "0")


def _fmt_fecha_emision(val: Any) -> str:
    if not val:
        return "Pendiente"
    s = str(val).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(val)[:19]


def _fila_fiscal(etiqueta: str, valor: str, *, bold: bool = False, color: str | None = None, size: int = 11) -> ft.Row:
    return ft.Row(
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        controls=[
            ft.Text(
                etiqueta,
                size=size,
                weight=ft.FontWeight.BOLD if bold else ft.FontWeight.NORMAL,
                color=color or (ft.Colors.WHITE if bold else COLOR_TEXT_MUTED),
            ),
            ft.Text(
                valor,
                size=size,
                weight=ft.FontWeight.BOLD if bold else ft.FontWeight.W_600,
                color=color or ft.Colors.WHITE,
            ),
        ],
    )


def calcular_preview_fiscal(
    items: list[dict[str, Any]],
    moneda_base: str,
    tasa_cambio: Decimal,
    *,
    config_fiscal: dict[str, Any] | None = None,
    monto_pagado_divisa_bs: Decimal = Decimal("0.00"),
    es_fiscal: bool = True,
    aplicar_igtf_auto: bool = False,
) -> dict[str, Decimal]:
    """Calcula en vivo con Decimal exacto el desglose fiscal (Base, Exento, IVA, IGTF, Total)."""
    cfg = config_fiscal or {}
    alicuotas = {
        "EXENTO": Decimal("0.00"),
        "GENERAL": Decimal(str(cfg.get("alicuota_iva_general") or "16.00")),
        "REDUCIDA": Decimal(str(cfg.get("alicuota_iva_reducida") or "8.00")),
        "ADICIONAL": Decimal(str(cfg.get("alicuota_iva_adicional") or "31.00")),
    }
    tasa = tasa_cambio if tasa_cambio > Decimal("0") else Decimal("1")
    exento = Decimal("0.00")
    base_gravada = Decimal("0.00")
    total_iva = Decimal("0.00")

    for it in items:
        cant = Decimal(str(it.get("cantidad") or "0"))
        prec_in = Decimal(str(it.get("precio_unitario") or "0"))
        tipo_iva = str(it.get("tipo_iva") or "GENERAL").upper()
        alicuota = alicuotas.get(tipo_iva, alicuotas["GENERAL"])

        prec_bs = prec_in if moneda_base == "VES" else (prec_in * tasa)
        subtotal_neto = (cant * prec_bs).quantize(_Q2, rounding=ROUND_HALF_UP)
        iva_linea = (
            (subtotal_neto * alicuota / _CIEN).quantize(_Q2, rounding=ROUND_HALF_UP)
            if alicuota > Decimal("0")
            else Decimal("0.00")
        )
        if tipo_iva == "EXENTO":
            exento += subtotal_neto
        else:
            base_gravada += subtotal_neto
            total_iva += iva_linea

    subtotal_con_iva = (exento + base_gravada + total_iva).quantize(_Q2, rounding=ROUND_HALF_UP)
    monto_igtf = Decimal("0.00")
    aliq_igtf = Decimal(str(cfg.get("alicuota_igtf") or "3.00"))
    if es_fiscal and subtotal_con_iva > Decimal("0"):
        if aplicar_igtf_auto:
            monto_igtf = (subtotal_con_iva * aliq_igtf / _CIEN).quantize(_Q2, rounding=ROUND_HALF_UP)
        elif bool(cfg.get("es_sujeto_pasivo_especial")) and monto_pagado_divisa_bs > Decimal("0"):
            base_igtf = min(monto_pagado_divisa_bs, subtotal_con_iva).quantize(_Q2, rounding=ROUND_HALF_UP)
            monto_igtf = (base_igtf * aliq_igtf / _CIEN).quantize(_Q2, rounding=ROUND_HALF_UP)

    total_bs = (subtotal_con_iva + monto_igtf).quantize(_Q2, rounding=ROUND_HALF_UP)
    total_div = (total_bs / tasa).quantize(_Q2, rounding=ROUND_HALF_UP) if tasa > Decimal("0") else Decimal("0.00")
    return {
        "exento_bs": exento.quantize(_Q2, rounding=ROUND_HALF_UP),
        "base_gravada_bs": base_gravada.quantize(_Q2, rounding=ROUND_HALF_UP),
        "total_iva_bs": total_iva.quantize(_Q2, rounding=ROUND_HALF_UP),
        "subtotal_con_iva_bs": subtotal_con_iva,
        "monto_igtf_bs": monto_igtf,
        "total_bs": total_bs,
        "total_divisa": total_div,
    }


def crear_vista_facturacion(page: ft.Page, ir_a_pestana=None):
    """Construye el Hub móvil de Facturación Digital, Notas de Entrega y Clientes."""
    es_admin = SessionManager.es_admin()
    sesion = SessionManager.obtener_sesion() or {}
    negocio_id_local = sesion.get("negocio_id")

    borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))

    estado_ui: dict[str, Any] = {
        "subtab": 0,  # 0=Documentos, 1=NE->Factura, 2=Clientes
        "clientes_cache": [],
        "docs_cache": [],
        "ne_seleccionadas": {},
        "ne_cliente_fijado": None,
        "negocio_asegurado": False,
        "config_fiscal": {},
        "ultimo_error_sync": "",
    }

    cuerpo_subvista = ft.Container(expand=True)

    def _safe_update(ctrl=None):
        try:
            if ctrl is not None:
                ctrl.update()
            elif page is not None:
                page.update()
        except Exception:
            pass

    def _altura_modal(base: int = 440) -> int:
        """Calcula altura segura para modales en teléfonos Android con teclado virtual."""
        try:
            h_pag = getattr(page, "height", None) or 0
            if h_pag and float(h_pag) > 300:
                return min(base, max(320, int(float(h_pag) * 0.54)))
        except Exception:
            pass
        return base

    async def _asegurar_negocio_una_vez(notificar_error: bool = False):
        if not negocio_id_local:
            return
        if not estado_ui["negocio_asegurado"]:
            try:
                neg = await asyncio.to_thread(obtener_negocio_por_id, negocio_id_local)
                if neg and neg.get("nombre_comercio") and neg.get("rif"):
                    res = await asyncio.to_thread(
                        api_fact.asegurar_negocio_remoto,
                        neg["nombre_comercio"],
                        neg["rif"],
                        neg.get("direccion", ""),
                        neg.get("telefono", ""),
                    )
                    if res.get("ok"):
                        estado_ui["negocio_asegurado"] = True
                        estado_ui["ultimo_error_sync"] = ""
                    else:
                        estado_ui["ultimo_error_sync"] = str(res.get("error") or "No se pudo sincronizar el comercio")
                        if notificar_error:
                            mostrar_snackbar(
                                page,
                                f"⚠️ Error sincronizando empresa con servidor fiscal: {estado_ui['ultimo_error_sync']}",
                                es_exito=False,
                            )
            except Exception as exc:
                estado_ui["ultimo_error_sync"] = str(exc)
                if notificar_error:
                    mostrar_snackbar(
                        page,
                        f"⚠️ Sin enlace para sincronizar empresa: {exc}",
                        es_exito=False,
                    )

        if estado_ui["negocio_asegurado"] and not estado_ui["config_fiscal"]:
            try:
                res_cfg = await asyncio.to_thread(api_fact.obtener_config_fiscal)
                if res_cfg.get("ok") and isinstance(res_cfg.get("data"), dict):
                    estado_ui["config_fiscal"] = res_cfg["data"]
            except Exception:
                pass

    # =========================================================================
    # MODAL: REGISTRAR / EDITAR CLIENTE
    # =========================================================================
    def abrir_modal_cliente(cliente_edit: dict | None = None, on_guardado=None):
        es_edicion = cliente_edit is not None
        txt_rif = ft.TextField(
            label="RIF (ej. J-12345678-9 o V-18765432-0)",
            value=cliente_edit.get("rif", "") if es_edicion else "",
            read_only=es_edicion,
            border=borde_campo,
            text_size=13,
        )
        txt_razon = ft.TextField(
            label="Razón Social / Nombre Completo",
            value=cliente_edit.get("razon_social", "") if es_edicion else "",
            border=borde_campo,
            text_size=13,
        )
        txt_dir = ft.TextField(
            label="Domicilio Fiscal",
            value=cliente_edit.get("direccion_fiscal", "") if es_edicion else "",
            border=borde_campo,
            text_size=13,
            multiline=True,
            min_lines=2,
            max_lines=3,
        )
        txt_tel = ft.TextField(
            label="Teléfono (opcional)",
            value=cliente_edit.get("telefono", "") if es_edicion else "",
            border=borde_campo,
            text_size=13,
        )
        dd_tipo = ft.Dropdown(
            label="Tipo de Contribuyente",
            value=cliente_edit.get("tipo_contribuyente", "ORDINARIO") if es_edicion else "ORDINARIO",
            border=borde_campo,
            text_size=13,
            options=[
                ft.dropdown.Option("ORDINARIO", "Ordinario"),
                ft.dropdown.Option("ESPECIAL", "Especial (SPE)"),
                ft.dropdown.Option("FORMAL", "Formal"),
                ft.dropdown.Option("NO_CONTRIBUYENTE", "No Contribuyente"),
            ],
        )

        async def guardar_click(_ev):
            if not txt_rif.value or not txt_razon.value or not txt_dir.value:
                mostrar_snackbar(page, "Completa RIF, Razón Social y Domicilio Fiscal.", es_exito=False)
                return
            await _asegurar_negocio_una_vez(notificar_error=True)
            if es_edicion:
                res = await asyncio.to_thread(
                    api_fact.actualizar_cliente,
                    int(cliente_edit["id"]),
                    {
                        "razon_social": txt_razon.value.strip(),
                        "direccion_fiscal": txt_dir.value.strip(),
                        "telefono": (txt_tel.value or "").strip(),
                        "tipo_contribuyente": dd_tipo.value or "ORDINARIO",
                    },
                )
            else:
                res = await asyncio.to_thread(
                    api_fact.crear_cliente,
                    {
                        "rif": txt_rif.value.strip().upper(),
                        "razon_social": txt_razon.value.strip(),
                        "direccion_fiscal": txt_dir.value.strip(),
                        "telefono": (txt_tel.value or "").strip(),
                        "tipo_contribuyente": dd_tipo.value or "ORDINARIO",
                    },
                )
            if res.get("ok"):
                cerrar_dialogo(page, dlg)
                mostrar_snackbar(
                    page,
                    "✅ Cliente actualizado." if es_edicion else "✅ Cliente registrado con éxito.",
                    es_exito=True,
                )
                if on_guardado:
                    on_guardado()
            else:
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error guardando cliente')}", es_exito=False)

        dlg = ft.AlertDialog(
            title=ft.Text("Editar Cliente" if es_edicion else "Nuevo Cliente Fiscal", size=15, weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=320,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[txt_rif, txt_razon, txt_dir, txt_tel, dd_tipo],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg)),
                ft.FilledButton(
                    "Guardar",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                    on_click=guardar_click,
                ),
            ],
        )
        abrir_dialogo(page, dlg)

    # =========================================================================
    # MODAL: REGISTRAR ABONO / CONCILIAR PAGO CONTRA DOCUMENTO
    # =========================================================================
    def abrir_modal_abono(doc: dict, on_conciliado=None):
        tasa_usd, tasa_eur = obtener_tasas_bcv_cache()
        tasa_def = tasa_usd if tasa_usd > 0 else float(doc.get("tasa_cambio_snapshot") or 56.5)
        ikey_abono = {"val": api_fact.generar_idempotency_key()}

        dd_moneda = ft.Dropdown(
            label="Moneda del Pago",
            value="VES",
            border=borde_campo,
            text_size=13,
            options=[
                ft.dropdown.Option("VES", "Bolívares (VES)"),
                ft.dropdown.Option("USD", "Dólares (USD)"),
            ],
        )
        dd_canal = ft.Dropdown(
            label="Canal / Tipo Cobro",
            value="pago_movil",
            border=borde_campo,
            text_size=13,
            options=[
                ft.dropdown.Option("pago_movil", "Pago Móvil (Bs.)"),
                ft.dropdown.Option("transferencia_ves", "Transferencia Bancaria (Bs.)"),
                ft.dropdown.Option("punto_venta", "Punto de Venta (Bs.)"),
                ft.dropdown.Option("cash_usd", "Efectivo USD ($)"),
                ft.dropdown.Option("digital_usd", "Zelle / Digital USD ($)"),
            ],
        )
        dd_ref_tasa_ab = ft.Dropdown(
            label="Tasa de Referencia BCV",
            value="BCV_USD",
            border=borde_campo,
            text_size=13,
            options=[
                ft.dropdown.Option("BCV_USD", "Tasa USD BCV"),
                ft.dropdown.Option("BCV_EUR", "Tasa EUR BCV (Ref. en $)"),
            ],
        )
        txt_monto = vincular_mascara_moneda(
            ft.TextField(label="Monto a Aplicar (00,00)", border=borde_campo, text_size=13),
            valor_inicial=doc.get("saldo_pendiente_bs") or 0,
        )
        txt_tasa = vincular_mascara_moneda(
            ft.TextField(label="Tasa BCV Aplicada (00,00)", border=borde_campo, text_size=13),
            valor_inicial=tasa_def,
        )
        txt_ref = ft.TextField(
            label="Referencia / Comprobante",
            border=borde_campo,
            text_size=13,
        )
        txt_banco = ft.TextField(
            label="Banco / Emisor (opcional)",
            border=borde_campo,
            text_size=13,
        )

        def _al_cambiar_ref_tasa_ab(_e):
            if dd_ref_tasa_ab.value == "BCV_EUR" and tasa_eur > 0:
                txt_tasa.value = decimal_a_mascara_ve(tasa_eur)
            elif tasa_usd > 0:
                txt_tasa.value = decimal_a_mascara_ve(tasa_usd)
            _safe_update(txt_tasa)

        dd_ref_tasa_ab.on_change = _al_cambiar_ref_tasa_ab

        async def confirmar_abono(_ev):
            monto_dec = parsear_monto_ve(txt_monto.value)
            tasa_dec = parsear_monto_ve(txt_tasa.value)
            if monto_dec <= Decimal("0") or tasa_dec <= Decimal("0"):
                mostrar_snackbar(page, "Ingresa un monto y una tasa mayores a 00,00.", es_exito=False)
                return

            res = await asyncio.to_thread(
                api_fact.conciliar_pago,
                documento_id=str(doc["id"]),
                monto_pago=f"{monto_dec:.2f}",
                moneda_pago=dd_moneda.value or "VES",
                tasa_cambio_aplicada=f"{tasa_dec:.4f}",
                tipo_cobro=dd_canal.value or "pago_movil",
                referencia_pago=(txt_ref.value or "").strip(),
                banco_o_canal=(txt_banco.value or "").strip(),
                idempotency_key=ikey_abono["val"],
            )
            if res.get("ok"):
                data = res["data"]
                cerrar_dialogo(page, dlg_ab)
                msg_igtf = (
                    f" · IGTF: Bs. {_fmt_num(data.get('monto_igtf_calculado'))}"
                    if data.get("genera_igtf")
                    else ""
                )
                mostrar_snackbar(
                    page,
                    f"✅ Pago aplicado ({data.get('documento_estado_cobro')} · Saldo: Bs. {_fmt_num(data.get('documento_saldo_pendiente_bs'))}){msg_igtf}",
                    es_exito=True,
                )
                if on_conciliado:
                    on_conciliado()
            else:
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'No se pudo conciliar')}", es_exito=False)

        dlg_ab = ft.AlertDialog(
            title=ft.Text(f"Abonar a {doc.get('numero_documento', 'Documento')}", size=14, weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=320,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        ft.Text(
                            f"Saldo pendiente: Bs. {_fmt_num(doc.get('saldo_pendiente_bs'))}",
                            size=12,
                            color=COLOR_ACCENT,
                            weight=ft.FontWeight.BOLD,
                        ),
                        dd_moneda,
                        dd_canal,
                        dd_ref_tasa_ab,
                        txt_monto,
                        txt_tasa,
                        txt_ref,
                        txt_banco,
                    ],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_ab)),
                ft.FilledButton(
                    "Conciliar Pago",
                    style=ft.ButtonStyle(bgcolor=COLOR_INCOME, color=COLOR_ON_ACCENT),
                    on_click=confirmar_abono,
                ),
            ],
        )
        abrir_dialogo(page, dlg_ab)

    # =========================================================================
    # MODAL: EMITIR NOTA DE CRÉDITO (SOLO ADMIN — INMUTABILIDAD FISCAL)
    # =========================================================================
    def abrir_modal_nota_credito(doc: dict, on_emitida=None):
        ikey_nc = {"val": api_fact.generar_idempotency_key()}
        txt_motivo = ft.TextField(
            label="Motivo fiscal de la Nota de Crédito",
            hint_text="Ej. Devolución total de mercancía / Error en facturación",
            border=borde_campo,
            text_size=13,
            multiline=True,
            min_lines=2,
            max_lines=3,
        )

        async def confirmar_nc(_ev):
            motivo = (txt_motivo.value or "").strip()
            if len(motivo) < 4:
                mostrar_snackbar(page, "Indica un motivo de al menos 4 caracteres.", es_exito=False)
                return
            res = await asyncio.to_thread(
                api_fact.emitir_nota_ajuste,
                tipo_documento="NOTA_CREDITO",
                documento_origen_id=str(doc["id"]),
                motivo_ajuste=motivo,
                idempotency_key=ikey_nc["val"],
            )
            if res.get("ok"):
                nc = res["data"]
                cerrar_dialogo(page, dlg_nc)
                mostrar_snackbar(
                    page,
                    f"✅ Nota de Crédito {nc.get('numero_documento')} emitida (Control: {nc.get('numero_control') or 'Contingencia'}).",
                    es_exito=True,
                )
                if on_emitida:
                    on_emitida()
            else:
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error emitiendo NC')}", es_exito=False)

        dlg_nc = ft.AlertDialog(
            title=ft.Text("Emitir Nota de Crédito (100%)", size=14, weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=320,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    controls=[
                        ft.Text(
                            f"Las facturas emitidas son inmutables. Se generará una Nota de Crédito vinculada a {doc.get('numero_documento')} por Bs. {_fmt_num(doc.get('total_bs'))}.",
                            size=11,
                            color=COLOR_TEXT_MUTED,
                        ),
                        txt_motivo,
                    ],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_nc)),
                ft.FilledButton(
                    "Emitir NC",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=confirmar_nc,
                ),
            ],
        )
        abrir_dialogo(page, dlg_nc)

    # =========================================================================
    # MODAL: EMITIR NOTA DE DÉBITO (SOLO ADMIN — CARGOS ADICIONALES)
    # =========================================================================
    def abrir_modal_nota_debito(doc: dict, on_emitida=None):
        ikey_nd = {"val": api_fact.generar_idempotency_key()}
        moneda_orig = str(doc.get("moneda_base") or "USD").upper()
        txt_desc_nd = ft.TextField(
            label="Concepto del cargo adicional",
            hint_text="Ej. Diferencial cambiario / Intereses / Flete adicional",
            border=borde_campo,
            text_size=13,
        )
        txt_monto_nd = vincular_mascara_moneda(
            ft.TextField(
                label=f"Monto sin IVA en {moneda_orig} (00,00)",
                border=borde_campo,
                text_size=13,
            ),
            valor_inicial=0,
        )
        dd_iva_nd = ft.Dropdown(
            label="Alícuota IVA",
            value="GENERAL",
            border=borde_campo,
            text_size=13,
            options=[
                ft.dropdown.Option("GENERAL", "General (16%)"),
                ft.dropdown.Option("EXENTO", "Exento (0%)"),
                ft.dropdown.Option("REDUCIDA", "Reducida (8%)"),
                ft.dropdown.Option("ADICIONAL", "Adicional (31%)"),
            ],
        )
        txt_motivo_nd = ft.TextField(
            label="Motivo fiscal de la Nota de Débito",
            hint_text="Ej. Ajuste por diferencial o cargo adicional acordado",
            border=borde_campo,
            text_size=13,
            multiline=True,
            min_lines=2,
            max_lines=3,
        )

        async def confirmar_nd(_ev):
            desc = (txt_desc_nd.value or "").strip()
            motivo = (txt_motivo_nd.value or "").strip()
            monto_dec = parsear_monto_ve(txt_monto_nd.value)
            if not desc or monto_dec <= Decimal("0") or len(motivo) < 4:
                mostrar_snackbar(
                    page,
                    "Completa concepto, monto mayor a 00,00 y motivo (mín. 4 caracteres).",
                    es_exito=False,
                )
                return

            res = await asyncio.to_thread(
                api_fact.emitir_nota_ajuste,
                tipo_documento="NOTA_DEBITO",
                documento_origen_id=str(doc["id"]),
                motivo_ajuste=motivo,
                items=[
                    {
                        "descripcion": desc,
                        "cantidad": "1.0000",
                        "precio_unitario": f"{monto_dec:.2f}",
                        "tipo_iva": dd_iva_nd.value or "GENERAL",
                    }
                ],
                idempotency_key=ikey_nd["val"],
            )
            if res.get("ok"):
                nd = res["data"]
                cerrar_dialogo(page, dlg_nd)
                mostrar_snackbar(
                    page,
                    f"✅ Nota de Débito {nd.get('numero_documento')} emitida (Control: {nd.get('numero_control') or 'Contingencia'}).",
                    es_exito=True,
                )
                if on_emitida:
                    on_emitida()
            else:
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error emitiendo ND')}", es_exito=False)

        dlg_nd = ft.AlertDialog(
            title=ft.Text("Emitir Nota de Débito", size=14, weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=320,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        ft.Text(
                            f"Ajuste fiscal vinculado a {doc.get('numero_documento')} (Moneda: {moneda_orig}).",
                            size=11,
                            color=COLOR_TEXT_MUTED,
                        ),
                        txt_desc_nd,
                        txt_monto_nd,
                        dd_iva_nd,
                        txt_motivo_nd,
                    ],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_nd)),
                ft.FilledButton(
                    "Emitir ND",
                    style=ft.ButtonStyle(bgcolor=COLOR_WARN, color=COLOR_ON_ACCENT),
                    on_click=confirmar_nd,
                ),
            ],
        )
        abrir_dialogo(page, dlg_nd)

    # =========================================================================
    # MODAL: REVERSAR PAGO CONCILIADO (SOLO ADMIN)
    # =========================================================================
    def abrir_modal_reversar_pago(pago: dict, on_reversado=None):
        txt_motivo_rev = ft.TextField(
            label="Motivo del reverso de pago",
            hint_text="Ej. Referencia errónea / Pago no acreditado en banco",
            border=borde_campo,
            text_size=13,
            multiline=True,
            min_lines=2,
            max_lines=3,
        )

        async def confirmar_rev(_ev):
            motivo = (txt_motivo_rev.value or "").strip()
            if len(motivo) < 4:
                mostrar_snackbar(page, "Indica un motivo de al menos 4 caracteres.", es_exito=False)
                return
            res = await asyncio.to_thread(api_fact.reversar_pago, str(pago["id"]), motivo)
            if res.get("ok"):
                cerrar_dialogo(page, dlg_rev)
                mostrar_snackbar(page, "✅ Pago reversado. Saldo del documento recalculado.", es_exito=True)
                if on_reversado:
                    on_reversado()
            else:
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'No se pudo reversar el pago')}", es_exito=False)

        dlg_rev = ft.AlertDialog(
            title=ft.Text("Reversar Pago Conciliado", size=14, weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=320,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    controls=[
                        ft.Text(
                            f"Se reversará el abono de Bs. {_fmt_num(pago.get('monto_aplicado_bs'))} (Ref: {pago.get('referencia_pago') or 'N/A'}). El registro quedará en auditoría.",
                            size=11,
                            color=COLOR_TEXT_MUTED,
                        ),
                        txt_motivo_rev,
                    ],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_rev)),
                ft.FilledButton(
                    "Reversar",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=confirmar_rev,
                ),
            ],
        )
        abrir_dialogo(page, dlg_rev)

    # =========================================================================
    # MODAL: DETALLE DE DOCUMENTO (FORMATO LEGAL SENIAT 00071 Art. 13 + 000102)
    # =========================================================================
    def abrir_detalle_documento(doc: dict, on_refrescar=None):
        tipo_doc = str(doc.get("tipo_documento") or "FACTURA").upper()
        es_fiscal = tipo_doc != "NOTA_ENTREGA"
        titulo_legal = _ETIQUETA_DOC_SENIAT.get(tipo_doc, tipo_doc)
        moneda_base = str(doc.get("moneda_base") or "USD").upper()
        simbolo_div = "€" if moneda_base == "EUR" else "US$"

        lista_pagos_col = ft.Column(
            spacing=6,
            controls=[ft.Text("Cargando pagos conciliados...", size=11, color=COLOR_TEXT_MUTED)],
        )

        async def _cargar_pagos():
            res = await asyncio.to_thread(api_fact.listar_pagos_documento, str(doc["id"]))
            lista_pagos_col.controls.clear()
            if not res.get("ok"):
                lista_pagos_col.controls.append(
                    ft.Text(f"⚠️ {res.get('error', 'Sin conexión')}", size=11, color=COLOR_EXPENSE)
                )
            else:
                pagos = res.get("data") or []
                if not pagos:
                    lista_pagos_col.controls.append(
                        ft.Text("Sin pagos aplicados aún.", size=11, color=COLOR_TEXT_MUTED)
                    )
                for p in pagos:
                    rev = p.get("estado") == "REVERSADO"
                    btn_rev = (
                        ft.IconButton(
                            ft.Icons.UNDO_ROUNDED,
                            tooltip="Reversar pago",
                            icon_size=16,
                            icon_color=COLOR_EXPENSE,
                            on_click=lambda _ev, pago_item=p: (
                                cerrar_dialogo(page, dlg_det),
                                abrir_modal_reversar_pago(pago_item, on_reversado=on_refrescar),
                            ),
                        )
                        if (es_admin and not rev)
                        else ft.Container()
                    )
                    lista_pagos_col.controls.append(
                        ft.Container(
                            bgcolor=COLOR_SURFACE_HIGH,
                            padding=ft.Padding.all(8),
                            border_radius=ft.BorderRadius.all(8),
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Column(
                                        spacing=2,
                                        expand=True,
                                        controls=[
                                            ft.Text(
                                                f"Bs. {_fmt_num(p.get('monto_aplicado_bs'))} ({p.get('tipo_cobro')})",
                                                size=11,
                                                weight=ft.FontWeight.BOLD,
                                                color=COLOR_TEXT_MUTED if rev else ft.Colors.WHITE,
                                            ),
                                            ft.Text(
                                                f"Ref: {p.get('referencia_pago') or 'N/A'} · {p.get('estado')}",
                                                size=10,
                                                color=COLOR_EXPENSE if rev else COLOR_TEXT_MUTED,
                                            ),
                                        ],
                                    ),
                                    ft.Row(
                                        spacing=2,
                                        controls=[
                                            _badge("IGTF", COLOR_WARN) if p.get("genera_igtf") else ft.Container(),
                                            btn_rev,
                                        ],
                                    ),
                                ],
                            ),
                        )
                    )
            _safe_update(lista_pagos_col)

        async def _reintentar_cont(_ev):
            res = await asyncio.to_thread(api_fact.reintentar_contingencia, str(doc["id"]))
            if res.get("ok"):
                d_new = res["data"]
                cerrar_dialogo(page, dlg_det)
                mostrar_snackbar(
                    page,
                    f"✅ Timbrado exitoso. N° Control: {d_new.get('numero_control')}",
                    es_exito=True,
                )
                if on_refrescar:
                    on_refrescar()
            else:
                mostrar_snackbar(page, f"⚠️ {res.get('error')}", es_exito=False)

        acciones = [ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_det))]
        saldo_val = float(doc.get("saldo_pendiente_bs") or 0)
        if (
            saldo_val > 0
            and tipo_doc != "NOTA_CREDITO"
            and doc.get("estado_fiscal") in ("EMITIDO", "CONTINGENCIA")
        ):
            acciones.append(
                ft.FilledButton(
                    "Abonar",
                    style=ft.ButtonStyle(bgcolor=COLOR_INCOME, color=COLOR_ON_ACCENT),
                    on_click=lambda _: (
                        cerrar_dialogo(page, dlg_det),
                        abrir_modal_abono(doc, on_conciliado=on_refrescar),
                    ),
                )
            )
        if es_admin and doc.get("estado_fiscal") == "CONTINGENCIA":
            acciones.append(
                ft.FilledButton(
                    "Timbrar",
                    style=ft.ButtonStyle(bgcolor=COLOR_WARN, color=COLOR_ON_ACCENT),
                    on_click=_reintentar_cont,
                )
            )
        if es_admin and tipo_doc == "FACTURA" and doc.get("estado_fiscal") == "EMITIDO":
            acciones.append(
                ft.OutlinedButton(
                    "Nota Débito",
                    style=ft.ButtonStyle(color=COLOR_WARN, side=ft.BorderSide(1, COLOR_WARN)),
                    on_click=lambda _: (
                        cerrar_dialogo(page, dlg_det),
                        abrir_modal_nota_debito(doc, on_emitida=on_refrescar),
                    ),
                )
            )
            acciones.append(
                ft.OutlinedButton(
                    "Nota Crédito",
                    style=ft.ButtonStyle(color=COLOR_EXPENSE, side=ft.BorderSide(1, COLOR_EXPENSE)),
                    on_click=lambda _: (
                        cerrar_dialogo(page, dlg_det),
                        abrir_modal_nota_credito(doc, on_emitida=on_refrescar),
                    ),
                )
            )

        # 1. Bloque de Ítems (Art. 13 num. 9 y 10: descripción, cantidad, P.U. y SUBTOTAL NETO sin IVA)
        items_ui: list[ft.Control] = []
        for it in (doc.get("items") or []):
            t_iva = str(it.get("tipo_iva") or "GENERAL").upper()
            marca_iva = _MARCA_IVA_LINEA.get(t_iva, "(G)")
            cant_s = _fmt_cant(it.get("cantidad"))
            pu_bs_s = _fmt_num(it.get("precio_unitario_bs"))
            sub_neto_s = _fmt_num(it.get("subtotal_neto_bs"))
            items_ui.append(
                ft.Container(
                    bgcolor=COLOR_SURFACE_HIGH,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    border_radius=ft.BorderRadius.all(8),
                    content=ft.Column(
                        spacing=2,
                        controls=[
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Text(
                                        f"{it.get('descripcion_snapshot', '')} {marca_iva}",
                                        size=11,
                                        weight=ft.FontWeight.W_600,
                                        expand=True,
                                    ),
                                    ft.Text(
                                        f"Bs. {sub_neto_s}",
                                        size=11,
                                        weight=ft.FontWeight.BOLD,
                                        color=ft.Colors.WHITE,
                                    ),
                                ],
                            ),
                            ft.Text(
                                f"Cant: {cant_s} {it.get('unidad_medida', 'UND')} × P.U.: Bs. {pu_bs_s} (sin IVA)",
                                size=10,
                                color=COLOR_TEXT_MUTED,
                            ),
                        ],
                    ),
                )
            )

        # 2. Desglose Tributario Legal (Art. 13 num. 11, 12, 13 y 14 + Ley del IVA Art. 25)
        base_gen = Decimal(str(doc.get("base_imponible_general_bs") or "0"))
        base_red = Decimal(str(doc.get("base_imponible_reducida_bs") or "0"))
        base_adi = Decimal(str(doc.get("base_imponible_adicional_bs") or "0"))
        iva_gen = Decimal(str(doc.get("monto_iva_general_bs") or "0"))
        iva_red = Decimal(str(doc.get("monto_iva_reducido_bs") or "0"))
        iva_adi = Decimal(str(doc.get("monto_iva_adicional_bs") or "0"))
        monto_igtf = Decimal(str(doc.get("monto_igtf_bs") or "0"))
        desc_tot = Decimal(str(doc.get("descuento_total_bs") or "0"))

        filas_impuestos: list[ft.Control] = [
            _fila_fiscal("Monto Exento / Exonerado:", f"Bs. {_fmt_num(doc.get('subtotal_exento_bs'))}"),
        ]
        if desc_tot > Decimal("0"):
            filas_impuestos.append(_fila_fiscal("Descuentos:", f"-Bs. {_fmt_num(desc_tot)}"))
        if base_gen > Decimal("0") or (base_red == Decimal("0") and base_adi == Decimal("0")):
            filas_impuestos.append(_fila_fiscal("Base Imponible IVA (16%):", f"Bs. {_fmt_num(base_gen)}"))
            filas_impuestos.append(_fila_fiscal("IVA Alícuota General (16%):", f"Bs. {_fmt_num(iva_gen)}"))
        if base_red > Decimal("0"):
            filas_impuestos.append(_fila_fiscal("Base Imponible IVA (8%):", f"Bs. {_fmt_num(base_red)}"))
            filas_impuestos.append(_fila_fiscal("IVA Alícuota Reducida (8%):", f"Bs. {_fmt_num(iva_red)}"))
        if base_adi > Decimal("0"):
            filas_impuestos.append(_fila_fiscal("Base Imponible IVA (31%):", f"Bs. {_fmt_num(base_adi)}"))
            filas_impuestos.append(_fila_fiscal("IVA Alícuota Adicional (31%):", f"Bs. {_fmt_num(iva_adi)}"))
        if doc.get("aplica_igtf") or monto_igtf > Decimal("0"):
            aliq_igtf = _fmt_num(doc.get("alicuota_igtf_snapshot") or 3)
            filas_impuestos.append(_fila_fiscal(f"Base Imponible IGTF ({aliq_igtf}%):", f"Bs. {_fmt_num(doc.get('base_igtf_bs'))}"))
            filas_impuestos.append(_fila_fiscal(f"IGTF ({aliq_igtf}%):", f"Bs. {_fmt_num(monto_igtf)}", color=COLOR_WARN))

        filas_impuestos.extend([
            ft.Divider(height=6, color=COLOR_BORDER),
            _fila_fiscal("TOTAL A PAGAR (Bs.):", f"Bs. {_fmt_num(doc.get('total_bs'))}", bold=True, color=COLOR_ACCENT, size=13),
            _fila_fiscal(
                f"Equivalente Ref. ({moneda_base}):",
                f"{simbolo_div} {_fmt_num(doc.get('total_divisa'))}",
                bold=True,
                color=ft.Colors.WHITE,
                size=11,
            ),
            ft.Text(
                f"Tasa oficial BCV aplicada: Bs. {_fmt_num(doc.get('tasa_cambio_snapshot'))} / {moneda_base} "
                f"(Fecha tasa: {doc.get('fecha_tasa_snapshot') or 'N/A'} · Art. 25 Ley IVA).",
                size=9,
                color=COLOR_TEXT_MUTED,
            ),
        ])

        # 3. Pie Legal (Providencia SNAT/2024/000102 + SNAT/2011/00071)
        if es_fiscal:
            hash_corto = str(doc.get("hash_fiscal") or "")[:16]
            pie_legal = ft.Container(
                bgcolor=COLOR_SURFACE_HIGH,
                padding=ft.Padding.all(8),
                border_radius=ft.BorderRadius.all(8),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=2,
                    controls=[
                        ft.Text(
                            "Emitido mediante medio digital conforme a Providencias SENIAT SNAT/2024/000102 y SNAT/2011/00071.",
                            size=9,
                            color=COLOR_TEXT_MUTED,
                        ),
                        ft.Text(
                            f"Imprenta Digital: {str(doc.get('imprenta_proveedor') or 'pendiente').upper()}  ·  Hash: {hash_corto or 'N/A'}",
                            size=9,
                            color=COLOR_TEXT_MUTED,
                        ),
                    ],
                ),
            )
        else:
            pie_legal = ft.Container(
                bgcolor=ft.Colors.with_opacity(0.10, COLOR_WARN),
                padding=ft.Padding.all(8),
                border_radius=ft.BorderRadius.all(8),
                border=ft.Border.all(1, COLOR_WARN),
                content=ft.Text(
                    "DOCUMENTO OPERATIVO — SIN DERECHO A CRÉDITO FISCAL (Art. 13 Prov. SNAT/2011/00071).",
                    size=9,
                    weight=ft.FontWeight.BOLD,
                    color=COLOR_WARN,
                ),
            )

        dlg_det = ft.AlertDialog(
            title=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text(titulo_legal, size=14, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                            ft.Text(f"N° {doc.get('numero_documento') or 'BORRADOR'}", size=11, color=ft.Colors.WHITE),
                        ],
                    ),
                    _badge(str(doc.get("estado_fiscal", "")), _color_estado_fiscal(doc.get("estado_fiscal", ""))),
                ],
            ),
            content=ft.Container(
                width=320,
                height=_altura_modal(440),
                content=ft.Column(
                    spacing=8,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        # Encabezado Emisor (Art. 13 num. 3 y 4)
                        ft.Container(
                            bgcolor=COLOR_SURFACE_HIGH,
                            padding=ft.Padding.all(10),
                            border_radius=ft.BorderRadius.all(10),
                            content=ft.Column(
                                spacing=2,
                                controls=[
                                    ft.Text("EMISOR", size=9, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                                    ft.Text(str(doc.get("emisor_razon_social_snapshot") or ""), size=12, weight=ft.FontWeight.BOLD),
                                    ft.Text(f"RIF: {doc.get('emisor_rif_snapshot') or 'N/A'}", size=11, color=ft.Colors.WHITE),
                                    ft.Text(
                                        f"Domicilio Fiscal: {doc.get('emisor_direccion_snapshot') or 'No especificado'}",
                                        size=10,
                                        color=COLOR_TEXT_MUTED,
                                    ),
                                    ft.Divider(height=6, color=COLOR_BORDER_SUBTLE),
                                    _fila_fiscal(
                                        "N° de Control Digital:",
                                        str(doc.get("numero_control") or ("No aplica (Operativo)" if not es_fiscal else "Pendiente")),
                                        bold=es_fiscal,
                                        color=COLOR_INCOME if doc.get("numero_control") else COLOR_WARN,
                                        size=10,
                                    ),
                                    _fila_fiscal("Fecha y Hora de Emisión:", _fmt_fecha_emision(doc.get("emitido_en")), size=10),
                                ],
                            ),
                        ),
                        # Adquirente / Cliente (Art. 13 num. 7 y 8)
                        ft.Container(
                            bgcolor=COLOR_SURFACE_HIGH,
                            padding=ft.Padding.all(10),
                            border_radius=ft.BorderRadius.all(10),
                            content=ft.Column(
                                spacing=2,
                                controls=[
                                    ft.Text("ADQUIRENTE / CLIENTE", size=9, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                                    ft.Text(str(doc.get("cliente_razon_social_snapshot") or ""), size=12, weight=ft.FontWeight.BOLD),
                                    ft.Text(f"RIF: {doc.get('cliente_rif_snapshot') or 'N/A'}", size=11, color=ft.Colors.WHITE),
                                    ft.Text(
                                        f"Domicilio Fiscal: {doc.get('cliente_direccion_snapshot') or 'No especificado'}",
                                        size=10,
                                        color=COLOR_TEXT_MUTED,
                                    ),
                                ],
                            ),
                        ),
                        # Conceptos / Ítems
                        ft.Text("DESCRIPCIÓN DE BIENES / SERVICIOS", size=10, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                        *(items_ui or [ft.Text("Sin ítems", size=11, color=COLOR_TEXT_MUTED)]),
                        # Desglose Tributario
                        ft.Container(
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(10),
                            border_radius=ft.BorderRadius.all(10),
                            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                            content=ft.Column(spacing=4, controls=filas_impuestos),
                        ),
                        pie_legal,
                        # Estado Operativo de Cobranza
                        ft.Divider(height=4, color=COLOR_BORDER_SUBTLE),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Text("COBRANZA Y CONCILIACIÓN", size=10, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                                _badge(str(doc.get("estado_cobro", "")), _color_estado_cobro(doc.get("estado_cobro", ""))),
                            ],
                        ),
                        _fila_fiscal("Monto Pagado:", f"Bs. {_fmt_num(doc.get('monto_pagado_bs'))}", color=COLOR_INCOME),
                        _fila_fiscal(
                            "Saldo Pendiente:",
                            f"Bs. {_fmt_num(doc.get('saldo_pendiente_bs'))}",
                            bold=True,
                            color=COLOR_WARN if saldo_val > 0 else COLOR_INCOME,
                        ),
                        lista_pagos_col,
                    ],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=acciones,
        )
        abrir_dialogo(page, dlg_det)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_pagos)

    # =========================================================================
    # MODAL: CREAR / EMITIR NUEVO DOCUMENTO (ESTILO OBSIDIAN GLASS DOCK)
    # =========================================================================
    def abrir_modal_nuevo_documento(on_emitido=None):
        tasa_usd, tasa_eur = obtener_tasas_bcv_cache()
        tasa_ini = tasa_usd if tasa_usd > 0 else 56.50
        ikey_doc = {"val": api_fact.generar_idempotency_key()}

        dd_cliente = ft.Dropdown(
            label="Cliente",
            expand=True,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            options=[
                ft.dropdown.Option(str(c["id"]), f"{c['razon_social']} ({c['rif']})")
                for c in estado_ui["clientes_cache"]
            ],
        )
        if estado_ui["clientes_cache"]:
            dd_cliente.value = str(estado_ui["clientes_cache"][0]["id"])

        # Controles de valores dinámicos del resumen fiscal (alineados izq/der a ancho completo)
        lbl_val_base = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
        lbl_val_exento = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
        lbl_val_iva = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
        aliq_igtf_ini = _fmt_cant(estado_ui["config_fiscal"].get("alicuota_igtf") or "3")
        lbl_lbl_igtf = ft.Text(f"IGTF ({aliq_igtf_ini}% · Pago USD):", size=11, color=COLOR_WARN)
        lbl_val_igtf = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.BOLD, color=COLOR_WARN)
        fila_prev_igtf = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            visible=True,  # USD + Factura es el estado inicial -> IGTF obligatorio junto al IVA
            controls=[lbl_lbl_igtf, lbl_val_igtf],
        )
        lbl_val_total_bs = ft.Text("Bs. 0,00", size=14, weight=ft.FontWeight.W_800, color=COLOR_ACCENT)
        lbl_val_total_usd = ft.Text("US$ 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)

        items_agregados: list[dict[str, Any]] = []
        col_items = ft.Column(spacing=6)

        def _es_spe_activo() -> bool:
            return bool(estado_ui["config_fiscal"].get("es_sujeto_pasivo_especial"))

        def _igtf_condicional_activo() -> bool:
            es_fac = (seg_tipo_doc.value or "FACTURA") == "FACTURA"
            es_usd = (seg_moneda.value or "USD") == "USD"
            if not (es_fac and es_usd):
                return False
            # Si es empleado y la config fiscal ya cargó con SPE=False, el servidor no cobrará IGTF
            if not es_admin and estado_ui["config_fiscal"] and not _es_spe_activo():
                return False
            return True

        def _actualizar_preview(_val=None):
            tasa_dec = parsear_monto_ve(txt_tasa.value)
            mon = seg_moneda.value or "USD"
            es_fac = (seg_tipo_doc.value or "FACTURA") == "FACTURA"
            igtf_on = _igtf_condicional_activo()
            prev = calcular_preview_fiscal(
                items_agregados,
                mon,
                tasa_dec,
                config_fiscal=estado_ui["config_fiscal"],
                es_fiscal=es_fac,
                aplicar_igtf_auto=igtf_on,
            )
            lbl_val_base.value = f"Bs. {_fmt_num(prev['base_gravada_bs'])}"
            lbl_val_exento.value = f"Bs. {_fmt_num(prev['exento_bs'])}"
            lbl_val_iva.value = f"Bs. {_fmt_num(prev['total_iva_bs'])}"
            aliq_igtf = _fmt_cant(estado_ui["config_fiscal"].get("alicuota_igtf") or "3")
            lbl_lbl_igtf.value = f"IGTF ({aliq_igtf}% · Pago USD):"
            lbl_val_igtf.value = f"Bs. {_fmt_num(prev['monto_igtf_bs'])}"
            fila_prev_igtf.visible = igtf_on
            lbl_val_total_bs.value = f"Bs. {_fmt_num(prev['total_bs'])}"
            lbl_val_total_usd.value = f"US$ {_fmt_num(prev['total_divisa'])}"

            for c in (
                lbl_val_base,
                lbl_val_exento,
                lbl_val_iva,
                lbl_lbl_igtf,
                lbl_val_igtf,
                fila_prev_igtf,
                lbl_val_total_bs,
                lbl_val_total_usd,
            ):
                _safe_update(c)

        txt_tasa = vincular_mascara_moneda(
            ft.TextField(
                label="Tasa BCV",
                border=borde_campo,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=13,
            ),
            valor_inicial=tasa_ini,
            on_valor_cambiado=_actualizar_preview,
        )

        lbl_aviso_igtf = ft.Text(
            f"Incluye IGTF ({aliq_igtf_ini}%) por pago en USD",
            size=11,
            weight=ft.FontWeight.W_600,
            color=COLOR_WARN,
            expand=True,
        )
        banner_igtf_usd = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.08, COLOR_WARN),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_WARN)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            visible=True,
            content=ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, color=COLOR_WARN, size=16),
                    lbl_aviso_igtf,
                ],
            ),
        )

        def _sincronizar_condicionales_moneda_y_tipo():
            es_fac = (seg_tipo_doc.value or "FACTURA") == "FACTURA"
            mon = seg_moneda.value or "USD"
            es_usd = mon == "USD"

            # 1. Denominación dinámica en Precio sin IVA (USD / VES)
            txt_item_precio.label = f"Precio sin IVA ({mon})"
            lbl_items_titulo.value = f"ÍTEMS (PRECIO SIN IVA · {mon})"

            # 2. IGTF condicional automático (sin interruptor): aplica al pagar en USD en Factura Fiscal
            mostrar_igtf = es_fac and es_usd
            banner_igtf_usd.visible = mostrar_igtf
            aliq_igtf = _fmt_cant(estado_ui["config_fiscal"].get("alicuota_igtf") or "3")
            if mostrar_igtf and not es_admin and estado_ui["config_fiscal"] and not _es_spe_activo():
                lbl_aviso_igtf.value = "Pago en USD · IGTF pendiente de activar SPE por Admin"
            else:
                lbl_aviso_igtf.value = f"Incluye IGTF ({aliq_igtf}%) por pago en USD"

            _safe_update(txt_item_precio)
            _safe_update(lbl_items_titulo)
            _safe_update(banner_igtf_usd)
            _safe_update(lbl_aviso_igtf)
            _render_items()

        def _cambio_tipo(_v=None):
            _sincronizar_condicionales_moneda_y_tipo()

        def _cambio_moneda(_v=None):
            _sincronizar_condicionales_moneda_y_tipo()

        def _cambio_ref_tasa(_v=None):
            if seg_ref_tasa.value == "BCV_EUR" and tasa_eur > 0:
                txt_tasa.value = decimal_a_mascara_ve(tasa_eur)
            elif tasa_usd > 0:
                txt_tasa.value = decimal_a_mascara_ve(tasa_usd)
            _safe_update(txt_tasa)
            _actualizar_preview()

        # Selectores Obsidian Glass Dock (reemplazan dropdowns apilados)
        seg_tipo_doc = CyberSegmentedTabs(
            items=[
                ("FACTURA", "Factura Fiscal", ft.Icons.RECEIPT_LONG_ROUNDED),
                ("NOTA_ENTREGA", "Nota Entrega", ft.Icons.LOCAL_SHIPPING_ROUNDED),
            ],
            initial_value="FACTURA",
            on_change=_cambio_tipo,
        )
        seg_moneda = CyberSegmentedTabs(
            items=[
                ("USD", "USD ($)", None),
                ("VES", "Bs. (VES)", None),
            ],
            initial_value="USD",
            on_change=_cambio_moneda,
        )
        seg_ref_tasa = CyberSegmentedTabs(
            items=[
                ("BCV_USD", "USD BCV", None),
                ("BCV_EUR", "EUR BCV", None),
            ],
            initial_value="BCV_USD",
            on_change=_cambio_ref_tasa,
        )
        seg_item_iva = CyberSegmentedTabs(
            items=[
                ("GENERAL", "16%", None),
                ("EXENTO", "0%", None),
                ("REDUCIDA", "8%", None),
                ("ADICIONAL", "31%", None),
            ],
            initial_value="GENERAL",
        )

        lbl_items_titulo = ft.Text(
            "ÍTEMS (PRECIO SIN IVA · USD)",
            size=10,
            weight=ft.FontWeight.W_700,
            color=COLOR_TEXT_MUTED,
        )
        txt_item_desc = ft.TextField(
            label="Descripción del bien o servicio",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
        )
        txt_item_cant = ft.TextField(
            label="Cant.",
            value="1",
            keyboard_type=ft.KeyboardType.NUMBER,
            text_align=ft.TextAlign.RIGHT,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            col={"xs": 4},
        )
        txt_item_precio = vincular_mascara_moneda(
            ft.TextField(
                label="Precio sin IVA (USD)",
                border=borde_campo,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                col={"xs": 8},
            ),
            valor_inicial=0,
        )

        def _render_items():
            col_items.controls.clear()
            mon_actual = seg_moneda.value or "USD"
            pref_mon = "$" if mon_actual == "USD" else "Bs. "
            for idx, it in enumerate(items_agregados):
                def _rm(_e, i=idx):
                    items_agregados.pop(i)
                    _render_items()
                    _actualizar_preview()

                col_items.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE_HIGH,
                        padding=ft.Padding.only(left=10, right=4, top=4, bottom=4),
                        border_radius=ft.BorderRadius.all(10),
                        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                        content=ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Column(
                                    expand=True,
                                    spacing=1,
                                    controls=[
                                        ft.Text(
                                            it["descripcion"],
                                            size=11,
                                            weight=ft.FontWeight.W_600,
                                            color=COLOR_TEXT_PRIMARY,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                        ft.Text(
                                            f"{_fmt_cant(it['cantidad'])} × {pref_mon}{_fmt_num(it['precio_unitario'])}  {_MARCA_IVA_LINEA.get(it['tipo_iva'], '')}",
                                            size=10,
                                            color=COLOR_TEXT_MUTED,
                                        ),
                                    ],
                                ),
                                ft.IconButton(
                                    ft.Icons.DELETE_OUTLINE_ROUNDED,
                                    icon_size=16,
                                    icon_color=COLOR_EXPENSE,
                                    on_click=_rm,
                                ),
                            ],
                        ),
                    )
                )
            _safe_update(col_items)
            _actualizar_preview()

        def _agregar_item(_e):
            desc = (txt_item_desc.value or "").strip()
            try:
                cant = Decimal(str(txt_item_cant.value or "0").replace(",", "."))
                prec = parsear_monto_ve(txt_item_precio.value)
                if not desc or cant <= Decimal("0") or prec <= Decimal("0"):
                    raise ValueError()
            except Exception:
                mostrar_snackbar(
                    page,
                    "Completa descripción, cantidad (>0) y precio mayor a 00,00.",
                    es_exito=False,
                )
                return

            items_agregados.append({
                "descripcion": desc,
                "cantidad": f"{cant:.4f}",
                "precio_unitario": f"{prec:.2f}",
                "tipo_iva": seg_item_iva.value or "GENERAL",
            })
            txt_item_desc.value = ""
            txt_item_cant.value = "1"
            txt_item_precio.value = "00,00"
            _render_items()
            _safe_update(txt_item_desc)
            _safe_update(txt_item_cant)
            _safe_update(txt_item_precio)

        txt_obs = ft.TextField(
            label="Observaciones (opcional)",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
        )

        async def _cargar_clientes_si_vacio():
            await _asegurar_negocio_una_vez()
            aliq_igtf = _fmt_cant(estado_ui["config_fiscal"].get("alicuota_igtf") or "3")
            lbl_aviso_igtf.value = f"Incluye IGTF ({aliq_igtf}%) por pago en USD"
            _safe_update(lbl_aviso_igtf)
            _actualizar_preview()
            if estado_ui["clientes_cache"]:
                return
            res_c = await asyncio.to_thread(api_fact.listar_clientes)
            if res_c.get("ok"):
                estado_ui["clientes_cache"] = res_c.get("data") or []
                dd_cliente.options = [
                    ft.dropdown.Option(str(c["id"]), f"{c['razon_social']} ({c['rif']})")
                    for c in estado_ui["clientes_cache"]
                ]
                if estado_ui["clientes_cache"]:
                    dd_cliente.value = str(estado_ui["clientes_cache"][0]["id"])
                _safe_update(dd_cliente)

        async def _emitir_click(_ev):
            if not dd_cliente.value:
                mostrar_snackbar(page, "Selecciona o crea primero un cliente.", es_exito=False)
                return
            if not items_agregados:
                mostrar_snackbar(page, "Agrega al menos un ítem antes de emitir.", es_exito=False)
                return
            tasa_dec = parsear_monto_ve(txt_tasa.value)
            if tasa_dec <= Decimal("0"):
                mostrar_snackbar(page, "Ingresa una tasa BCV válida mayor a 00,00.", es_exito=False)
                return

            await _asegurar_negocio_una_vez(notificar_error=True)
            fuente = seg_ref_tasa.value or "BCV_USD"
            tipo_sel = seg_tipo_doc.value or "FACTURA"
            mon_sel = seg_moneda.value or "USD"
            es_fac = tipo_sel == "FACTURA"
            igtf_on = _igtf_condicional_activo()

            prev_emit = calcular_preview_fiscal(
                items_agregados,
                mon_sel,
                tasa_dec,
                config_fiscal=estado_ui["config_fiscal"],
                es_fiscal=es_fac,
                aplicar_igtf_auto=igtf_on,
            )

            # Si el usuario emite en USD con IGTF habilitado y el comercio aún no tiene SPE activo
            # en el backend, lo habilitamos para que el cálculo legal del servidor coincida al centavo.
            if igtf_on and not _es_spe_activo() and es_admin:
                res_spe = await asyncio.to_thread(
                    api_fact.actualizar_config_fiscal,
                    {"es_sujeto_pasivo_especial": True},
                )
                if res_spe.get("ok") and isinstance(res_spe.get("data"), dict):
                    estado_ui["config_fiscal"] = res_spe["data"]

            payload_doc: dict[str, Any] = {
                "tipo_documento": tipo_sel,
                "cliente_id": int(dd_cliente.value),
                "moneda_base": mon_sel,
                "tasa_cambio": f"{tasa_dec:.4f}",
                "fuente_tasa": fuente,
                "emitir_inmediatamente": True,
                "observaciones": (txt_obs.value or "").strip(),
                "items": items_agregados,
            }
            if igtf_on and prev_emit["subtotal_con_iva_bs"] > Decimal("0"):
                payload_doc["monto_pagado_divisa_bs"] = f"{prev_emit['subtotal_con_iva_bs']:.2f}"

            res = await asyncio.to_thread(
                api_fact.crear_o_emitir_documento,
                payload_doc,
                idempotency_key=ikey_doc["val"],
            )
            if res.get("ok"):
                doc_out = res["data"]
                cerrar_dialogo(page, dlg_new)
                mostrar_snackbar(
                    page,
                    f"✅ {doc_out.get('numero_documento')} ({doc_out.get('estado_fiscal')}) · Total Bs. {_fmt_num(doc_out.get('total_bs'))}",
                    es_exito=True,
                )
                if on_emitido:
                    on_emitido()
            else:
                mostrar_snackbar(page, f"⚠️ {res.get('error', 'No se pudo emitir')}", es_exito=False)

        # Tarjeta Obsidian Glass: Moneda y Tasa BCV (+ aviso automático de IGTF en USD)
        card_moneda_tasa = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Column(
                        spacing=6,
                        controls=[
                            ft.Text("MONEDA DE PAGO", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                            seg_moneda,
                        ],
                    ),
                    ft.Column(
                        spacing=6,
                        controls=[
                            ft.Text("TASA DE REFERENCIA BCV", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                            seg_ref_tasa,
                        ],
                    ),
                    ft.Container(
                        padding=ft.Padding.only(top=6),
                        content=txt_tasa,
                    ),
                    banner_igtf_usd,
                ],
            ),
        )

        # Tarjeta Obsidian Glass: Ítems (Precio sin IVA · USD/VES)
        card_items_builder = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    lbl_items_titulo,
                    txt_item_desc,
                    ft.ResponsiveRow([txt_item_cant, txt_item_precio], spacing=8, run_spacing=8),
                    ft.Column(
                        spacing=4,
                        controls=[
                            ft.Text("Alícuota IVA", size=10, color=COLOR_TEXT_MUTED),
                            seg_item_iva,
                        ],
                    ),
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
                                ft.Icon(ft.Icons.ADD_CIRCLE_OUTLINE_ROUNDED, size=17, color=COLOR_ACCENT),
                                ft.Text("Agregar ítem", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                            ],
                        ),
                    ),
                    col_items,
                ],
            ),
        )

        # Tarjeta Hero Resumen Fiscal a ancho completo
        card_resumen_fiscal = ft.Container(
            gradient=gradiente_hero(),
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
            content=ft.Column(
                spacing=4,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[ft.Text("Base Gravada:", size=11, color=COLOR_TEXT_MUTED), lbl_val_base],
                    ),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[ft.Text("Exento:", size=11, color=COLOR_TEXT_MUTED), lbl_val_exento],
                    ),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[ft.Text("Total IVA:", size=11, color=COLOR_TEXT_MUTED), lbl_val_iva],
                    ),
                    fila_prev_igtf,
                    ft.Divider(height=8, color=COLOR_BORDER_SUBTLE),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text("TOTAL (Bs.):", size=12, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            lbl_val_total_bs,
                        ],
                    ),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text("Equivalente Ref.:", size=10, color=COLOR_TEXT_MUTED),
                            lbl_val_total_usd,
                        ],
                    ),
                ],
            ),
        )

        # Observaciones plegables (mantiene el modal limpio y sin sobrecarga)
        panel_extra_doc = ft.Container(
            bgcolor=COLOR_SURFACE,
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.ExpansionTile(
                title=ft.Row(
                    spacing=8,
                    controls=[
                        ft.Icon(ft.Icons.NOTES_ROUNDED, color=COLOR_ACCENT, size=15),
                        ft.Text("Observaciones (opcional)", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY),
                    ],
                ),
                expanded=False,
                tile_padding=ft.Padding.symmetric(horizontal=12, vertical=0),
                controls_padding=ft.Padding.only(left=12, right=12, top=10, bottom=12),
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
                collapsed_shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
                controls=[txt_obs],
            ),
        )

        dlg_new = ft.AlertDialog(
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
                        content=ft.Icon(ft.Icons.RECEIPT_LONG_ROUNDED, color=COLOR_ACCENT, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text("Emitir Documento", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Facturación Digital SENIAT", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(460),
                padding=ft.Padding.only(top=6, right=6),
                content=ft.Column(
                    spacing=12,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        seg_tipo_doc,
                        ft.Row([dd_cliente]),
                        card_moneda_tasa,
                        card_items_builder,
                        card_resumen_fiscal,
                        panel_extra_doc,
                    ],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_new)),
                ft.FilledButton(
                    "Emitir",
                    style=ft.ButtonStyle(
                        bgcolor=COLOR_ACCENT,
                        color=COLOR_ON_ACCENT,
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                    ),
                    on_click=_emitir_click,
                ),
            ],
        )
        abrir_dialogo(page, dlg_new)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_clientes_si_vacio)

    # =========================================================================
    # SUB-PESTAÑA 0: DOCUMENTOS (FACTURAS, NE, NC, ND)
    # =========================================================================
    def construir_subvista_documentos():
        dd_filtro_tipo = ft.Dropdown(
            label="Tipo",
            value="TODOS",
            border=borde_campo,
            text_size=12,
            expand=True,
            options=[
                ft.dropdown.Option("TODOS", "Todos"),
                ft.dropdown.Option("FACTURA", "Facturas"),
                ft.dropdown.Option("NOTA_ENTREGA", "Notas Entrega"),
                ft.dropdown.Option("NOTA_CREDITO", "Notas Crédito"),
                ft.dropdown.Option("NOTA_DEBITO", "Notas Débito"),
            ],
        )
        dd_filtro_cobro = ft.Dropdown(
            label="Cobro",
            value="TODOS",
            border=borde_campo,
            text_size=12,
            expand=True,
            options=[
                ft.dropdown.Option("TODOS", "Todos"),
                ft.dropdown.Option("PENDIENTE", "Pendiente"),
                ft.dropdown.Option("ABONADO_PARCIAL", "Abonado"),
                ft.dropdown.Option("CONCILIADO", "Conciliado"),
            ],
        )
        lista_docs = ft.Column(spacing=8)

        async def cargar_docs(_e=None):
            lista_docs.controls = [
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=24),
                    alignment=ft.Alignment(0, 0),
                    content=ft.ProgressRing(width=24, height=24, color=COLOR_ACCENT),
                )
            ]
            _safe_update(lista_docs)
            await _asegurar_negocio_una_vez()

            tipo_q = None if dd_filtro_tipo.value == "TODOS" else dd_filtro_tipo.value
            cobro_q = None if dd_filtro_cobro.value == "TODOS" else dd_filtro_cobro.value
            res = await asyncio.to_thread(
                api_fact.listar_documentos,
                tipo_documento=tipo_q,
                estado_cobro=cobro_q,
                limit=40,
            )
            lista_docs.controls.clear()
            if not res.get("ok"):
                lista_docs.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE,
                        padding=ft.Padding.all(14),
                        border_radius=ft.BorderRadius.all(12),
                        border=ft.Border.all(1, COLOR_EXPENSE),
                        content=ft.Column(
                            spacing=6,
                            controls=[
                                ft.Text("Servidor de facturación no disponible", size=13, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
                                ft.Text(str(res.get("error", "")), size=11, color=COLOR_TEXT_MUTED),
                                ft.OutlinedButton("Reintentar", icon=ft.Icons.REFRESH, on_click=lambda _: page.run_task(cargar_docs)),
                            ],
                        ),
                    )
                )
            else:
                docs = res.get("data") or []
                estado_ui["docs_cache"] = docs
                if not docs:
                    lista_docs.controls.append(
                        ft.Container(
                            padding=ft.Padding.symmetric(vertical=28),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Text("No hay documentos para los filtros seleccionados.", size=12, color=COLOR_TEXT_MUTED),
                        )
                    )
                for d in docs:
                    mon_doc = str(d.get("moneda_base") or "USD").upper()
                    simb_doc = "€" if mon_doc == "EUR" else "$"
                    saldo_doc = float(d.get("saldo_pendiente_bs") or 0)
                    lista_docs.controls.append(
                        ft.Container(
                            gradient=gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(14),
                            border_radius=ft.BorderRadius.all(16),
                            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                            ink=True,
                            on_click=lambda _e, doc_item=d: abrir_detalle_documento(
                                doc_item, on_refrescar=lambda: page.run_task(cargar_docs)
                            ),
                            content=ft.Column(
                                spacing=6,
                                controls=[
                                    ft.Row(
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        controls=[
                                            ft.Text(
                                                d.get("numero_documento") or "BORRADOR",
                                                size=13,
                                                weight=ft.FontWeight.BOLD,
                                                color=ft.Colors.WHITE,
                                                expand=True,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            ft.Row(
                                                spacing=4,
                                                controls=[
                                                    _badge(str(d.get("estado_fiscal", "")), _color_estado_fiscal(d.get("estado_fiscal", ""))),
                                                    _badge(str(d.get("estado_cobro", "")), _color_estado_cobro(d.get("estado_cobro", ""))),
                                                ],
                                            ),
                                        ],
                                    ),
                                    ft.Text(
                                        f"{d.get('cliente_razon_social_snapshot', '')} · {d.get('cliente_rif_snapshot', '')}",
                                        size=11,
                                        color=COLOR_TEXT_MUTED,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    ft.Divider(height=4, color=COLOR_BORDER_SUBTLE),
                                    ft.Row(
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        spacing=8,
                                        controls=[
                                            ft.Text(
                                                f"Total: Bs. {_fmt_num(d.get('total_bs'))}",
                                                size=12,
                                                weight=ft.FontWeight.BOLD,
                                                color=COLOR_ACCENT,
                                                expand=True,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            ft.Text(
                                                f"{simb_doc}{_fmt_num(d.get('total_divisa'))}",
                                                size=11,
                                                weight=ft.FontWeight.W_600,
                                                color=COLOR_TEXT_MUTED,
                                            ),
                                        ],
                                    ),
                                    ft.Row(
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        spacing=8,
                                        controls=[
                                            ft.Text(
                                                "Saldo pendiente:" if saldo_doc > 0 else "Saldo:",
                                                size=10,
                                                color=COLOR_TEXT_MUTED,
                                            ),
                                            ft.Text(
                                                f"Bs. {_fmt_num(d.get('saldo_pendiente_bs'))}",
                                                size=11,
                                                weight=ft.FontWeight.W_600,
                                                color=COLOR_WARN if saldo_doc > 0 else COLOR_INCOME,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                        )
                    )
            _safe_update(lista_docs)

        dd_filtro_tipo.on_change = lambda _: page.run_task(cargar_docs)
        dd_filtro_cobro.on_change = lambda _: page.run_task(cargar_docs)

        vista = ft.ListView(
            expand=True,
            spacing=10,
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text("Documentos Emitidos", size=14, weight=ft.FontWeight.BOLD),
                        ft.Row(
                            spacing=4,
                            controls=[
                                ft.IconButton(
                                    ft.Icons.REFRESH,
                                    icon_size=20,
                                    icon_color=COLOR_TEXT_MUTED,
                                    on_click=lambda _: page.run_task(cargar_docs),
                                ),
                                ft.FilledButton(
                                    "Nuevo",
                                    icon=ft.Icons.ADD,
                                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                                    on_click=lambda _: abrir_modal_nuevo_documento(
                                        on_emitido=lambda: page.run_task(cargar_docs)
                                    ),
                                ),
                            ],
                        ),
                    ],
                ),
                ft.Row([dd_filtro_tipo, dd_filtro_cobro], spacing=8),
                lista_docs,
                ft.Container(height=24),
            ],
        )
        if page and hasattr(page, "run_task"):
            page.run_task(cargar_docs)
        return vista

    # =========================================================================
    # SUB-PESTAÑA 1: CONVERSIÓN NOTA DE ENTREGA -> FACTURA (1:1 Y N:1)
    # =========================================================================
    def construir_subvista_conversion_ne():
        estado_ui["ne_seleccionadas"] = {}
        estado_ui["ne_cliente_fijado"] = None

        lbl_sel = ft.Text(
            "Selecciona 1 (1:1) o varias Notas de Entrega del mismo cliente (N:1).",
            size=11,
            color=COLOR_TEXT_MUTED,
        )
        btn_convertir = ft.FilledButton(
            "Facturar Seleccionadas (0)",
            icon=ft.Icons.RECEIPT_LONG_ROUNDED,
            disabled=True,
            style=ft.ButtonStyle(bgcolor=COLOR_INCOME, color=COLOR_ON_ACCENT),
        )
        lista_ne = ft.Column(spacing=8)

        def _actualizar_estado_boton():
            cant = len(estado_ui["ne_seleccionadas"])
            btn_convertir.text = f"Facturar Seleccionadas ({cant})"
            btn_convertir.disabled = cant == 0
            if cant == 0:
                estado_ui["ne_cliente_fijado"] = None
                lbl_sel.value = "Selecciona 1 (1:1) o varias Notas de Entrega del mismo cliente (N:1)."
            else:
                modo = "1:1" if cant == 1 else f"Consolidada N:1 ({cant})"
                lbl_sel.value = f"Modo {modo} listo para convertir en 1 Factura Fiscal."
            _safe_update(lbl_sel)
            _safe_update(btn_convertir)

        def _abrir_confirmacion_conversion(_ev):
            sel_ids = list(estado_ui["ne_seleccionadas"].keys())
            if not sel_ids:
                return
            tasa_usd, tasa_eur = obtener_tasas_bcv_cache()
            tasa_def = tasa_usd if tasa_usd > 0 else 56.50
            ikey_conv = {"val": api_fact.generar_idempotency_key()}

            dd_ref_conv = ft.Dropdown(
                label="Tasa de Referencia BCV",
                value="BCV_USD",
                border=borde_campo,
                text_size=13,
                options=[
                    ft.dropdown.Option("BCV_USD", "Tasa USD BCV"),
                    ft.dropdown.Option("BCV_EUR", "Tasa EUR BCV (Ref. en $)"),
                ],
            )
            txt_tasa_conv = vincular_mascara_moneda(
                ft.TextField(label="Tasa BCV para la Factura (00,00)", border=borde_campo, text_size=13),
                valor_inicial=tasa_def,
            )

            def _al_cambiar_ref_conv(_e):
                if dd_ref_conv.value == "BCV_EUR" and tasa_eur > 0:
                    txt_tasa_conv.value = decimal_a_mascara_ve(tasa_eur)
                elif tasa_usd > 0:
                    txt_tasa_conv.value = decimal_a_mascara_ve(tasa_usd)
                _safe_update(txt_tasa_conv)

            dd_ref_conv.on_change = _al_cambiar_ref_conv
            sw_transferir = ft.Switch(
                label="Heredar abonos previos a la Factura",
                value=True,
                active_color=COLOR_ACCENT,
            )

            async def _confirmar(_e):
                t_dec = parsear_monto_ve(txt_tasa_conv.value)
                if t_dec <= Decimal("0"):
                    mostrar_snackbar(page, "Tasa inválida (debe ser mayor a 00,00).", es_exito=False)
                    return

                res = await asyncio.to_thread(
                    api_fact.convertir_notas_entrega_a_factura,
                    notas_entrega_ids=sel_ids,
                    tasa_cambio=f"{t_dec:.4f}",
                    fuente_tasa=dd_ref_conv.value or "BCV_USD",
                    transferir_pagos_conciliados=bool(sw_transferir.value),
                    idempotency_key=ikey_conv["val"],
                )
                if res.get("ok"):
                    fac = res["data"]
                    cerrar_dialogo(page, dlg_c)
                    estado_ui["ne_seleccionadas"] = {}
                    estado_ui["ne_cliente_fijado"] = None
                    mostrar_snackbar(
                        page,
                        f"✅ Factura {fac.get('numero_documento')} emitida (Control: {fac.get('numero_control') or 'Contingencia'}).",
                        es_exito=True,
                    )
                    page.run_task(cargar_ne)
                else:
                    mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error en conversión')}", es_exito=False)

            dlg_c = ft.AlertDialog(
                title=ft.Text("Convertir NE a Factura Fiscal", size=14, weight=ft.FontWeight.BOLD),
                content=ft.Container(
                    width=320,
                    content=ft.Column(
                        tight=True,
                        spacing=8,
                        controls=[
                            ft.Text(f"Se consolidarán {len(sel_ids)} Nota(s) de Entrega en 1 Factura.", size=12),
                            dd_ref_conv,
                            txt_tasa_conv,
                            sw_transferir,
                        ],
                    ),
                ),
                actions_overflow_button_spacing=8,
                actions=[
                    ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_c)),
                    ft.FilledButton(
                        "Emitir Factura",
                        style=ft.ButtonStyle(bgcolor=COLOR_INCOME, color=COLOR_ON_ACCENT),
                        on_click=_confirmar,
                    ),
                ],
            )
            abrir_dialogo(page, dlg_c)

        btn_convertir.on_click = _abrir_confirmacion_conversion

        async def cargar_ne(_e=None):
            lista_ne.controls = [
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=24),
                    alignment=ft.Alignment(0, 0),
                    content=ft.ProgressRing(width=24, height=24, color=COLOR_ACCENT),
                )
            ]
            _safe_update(lista_ne)
            await _asegurar_negocio_una_vez()

            res = await asyncio.to_thread(
                api_fact.listar_documentos,
                tipo_documento="NOTA_ENTREGA",
                estado_fiscal="EMITIDO",
                solo_pendientes_facturar=True,
                limit=50,
            )
            lista_ne.controls.clear()
            estado_ui["ne_seleccionadas"] = {}
            estado_ui["ne_cliente_fijado"] = None
            _actualizar_estado_boton()

            if not res.get("ok"):
                lista_ne.controls.append(
                    ft.Text(f"⚠️ {res.get('error', 'Error cargando Notas de Entrega')}", size=12, color=COLOR_EXPENSE)
                )
            else:
                notas = res.get("data") or []
                if not notas:
                    lista_ne.controls.append(
                        ft.Text("No hay Notas de Entrega pendientes por facturar.", size=12, color=COLOR_TEXT_MUTED)
                    )
                for n in notas:
                    doc_id_str = str(n["id"])
                    cli_id = int(n["cliente_id"])

                    def _on_chk(ev, d_id=doc_id_str, doc_obj=n, c_id=cli_id):
                        if ev.control.value:
                            fijado = estado_ui["ne_cliente_fijado"]
                            if fijado is not None and fijado != c_id:
                                ev.control.value = False
                                _safe_update(ev.control)
                                mostrar_snackbar(
                                    page,
                                    "⚠️ Solo puedes consolidar (N:1) Notas de Entrega del mismo cliente.",
                                    es_exito=False,
                                )
                                return
                            estado_ui["ne_cliente_fijado"] = c_id
                            estado_ui["ne_seleccionadas"][d_id] = doc_obj
                        else:
                            estado_ui["ne_seleccionadas"].pop(d_id, None)
                        _actualizar_estado_boton()

                    lista_ne.controls.append(
                        ft.Container(
                            gradient=gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(12),
                            border_radius=ft.BorderRadius.all(16),
                            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                            content=ft.Row(
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Checkbox(value=False, active_color=COLOR_INCOME, on_change=_on_chk),
                                    ft.Column(
                                        expand=True,
                                        spacing=2,
                                        controls=[
                                            ft.Text(
                                                str(n.get("numero_documento") or "NE"),
                                                size=12,
                                                weight=ft.FontWeight.BOLD,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            ft.Text(
                                                f"Bs. {_fmt_num(n.get('total_bs'))}",
                                                size=12,
                                                weight=ft.FontWeight.W_600,
                                                color=COLOR_ACCENT,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            ft.Text(
                                                f"{n.get('cliente_razon_social_snapshot')} ({n.get('cliente_rif_snapshot')})",
                                                size=10,
                                                color=COLOR_TEXT_MUTED,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                        ],
                                    ),
                                    _badge(str(n.get("estado_cobro", "")), _color_estado_cobro(n.get("estado_cobro", ""))),
                                ],
                            ),
                        )
                    )
            _safe_update(lista_ne)

        vista = ft.ListView(
            expand=True,
            spacing=10,
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text("Notas de Entrega → Factura", size=14, weight=ft.FontWeight.BOLD),
                        ft.IconButton(
                            ft.Icons.REFRESH,
                            icon_size=20,
                            icon_color=COLOR_TEXT_MUTED,
                            on_click=lambda _: page.run_task(cargar_ne),
                        ),
                    ],
                ),
                lbl_sel,
                btn_convertir,
                lista_ne,
                ft.Container(height=24),
            ],
        )
        if page and hasattr(page, "run_task"):
            page.run_task(cargar_ne)
        return vista

    # =========================================================================
    # SUB-PESTAÑA 2: CLIENTES
    # =========================================================================
    def construir_subvista_clientes():
        txt_buscar = ft.TextField(
            label="Buscar por RIF o Razón Social",
            prefix_icon=ft.Icons.SEARCH,
            border=borde_campo,
            text_size=13,
        )
        lista_cli = ft.Column(spacing=8)

        async def cargar_clientes(_e=None):
            lista_cli.controls = [
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=24),
                    alignment=ft.Alignment(0, 0),
                    content=ft.ProgressRing(width=24, height=24, color=COLOR_ACCENT),
                )
            ]
            _safe_update(lista_cli)
            await _asegurar_negocio_una_vez()

            res = await asyncio.to_thread(
                api_fact.listar_clientes, buscar=(txt_buscar.value or "").strip()
            )
            lista_cli.controls.clear()
            if not res.get("ok"):
                lista_cli.controls.append(
                    ft.Text(f"⚠️ {res.get('error', 'Sin conexión con backend')}", size=12, color=COLOR_EXPENSE)
                )
            else:
                clientes = res.get("data") or []
                estado_ui["clientes_cache"] = clientes
                if not clientes:
                    lista_cli.controls.append(
                        ft.Text("No hay clientes registrados.", size=12, color=COLOR_TEXT_MUTED)
                    )
                for c in clientes:
                    lista_cli.controls.append(
                        ft.Container(
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(12),
                            border_radius=ft.BorderRadius.all(12),
                            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                            ink=True,
                            on_click=lambda _e, cli=c: abrir_modal_cliente(
                                cliente_edit=cli, on_guardado=lambda: page.run_task(cargar_clientes)
                            ),
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Column(
                                        expand=True,
                                        spacing=2,
                                        controls=[
                                            ft.Text(c.get("razon_social", ""), size=13, weight=ft.FontWeight.BOLD),
                                            ft.Text(
                                                f"{c.get('rif', '')} · {c.get('direccion_fiscal', '')}",
                                                size=11,
                                                color=COLOR_TEXT_MUTED,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                        ],
                                    ),
                                    _badge(str(c.get("tipo_contribuyente", "ORDINARIO")), COLOR_ACCENT),
                                ],
                            ),
                        )
                    )
            _safe_update(lista_cli)

        txt_buscar.on_submit = lambda _: page.run_task(cargar_clientes)

        vista = ft.ListView(
            expand=True,
            spacing=10,
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text("Clientes Fiscales", size=14, weight=ft.FontWeight.BOLD),
                        ft.FilledButton(
                            "Nuevo",
                            icon=ft.Icons.PERSON_ADD_ALT_1_ROUNDED,
                            style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                            on_click=lambda _: abrir_modal_cliente(
                                on_guardado=lambda: page.run_task(cargar_clientes)
                            ),
                        ),
                    ],
                ),
                ft.Row(
                    spacing=6,
                    controls=[
                        ft.Container(txt_buscar, expand=True),
                        ft.IconButton(
                            ft.Icons.SEARCH,
                            icon_color=COLOR_ACCENT,
                            on_click=lambda _: page.run_task(cargar_clientes),
                        ),
                    ],
                ),
                lista_cli,
                ft.Container(height=24),
            ],
        )
        if page and hasattr(page, "run_task"):
            page.run_task(cargar_clientes)
        return vista

    # =========================================================================
    # BARRA SUPERIOR DE SUB-PESTAÑAS UNIFICADA (OBSIDIAN GLASS DOCK)
    # =========================================================================
    def cambiar_subtab(idx: int):
        estado_ui["subtab"] = idx
        barra_pills.select(idx, notify=False)

        if idx == 0:
            cuerpo_subvista.content = construir_subvista_documentos()
        elif idx == 1:
            cuerpo_subvista.content = construir_subvista_conversion_ne()
        else:
            cuerpo_subvista.content = construir_subvista_clientes()

        _safe_update(barra_pills)
        _safe_update(cuerpo_subvista)

    barra_pills = CyberSegmentedTabs(
        items=[
            (0, "Documentos", ft.Icons.RECEIPT_LONG_ROUNDED),
            (1, "NE → Fac", ft.Icons.LOCAL_SHIPPING_ROUNDED),
            (2, "Clientes", ft.Icons.PEOPLE_ALT_ROUNDED),
        ],
        initial_value=0,
        on_change=cambiar_subtab,
        margin=ft.Margin.only(left=12, right=12, top=10, bottom=4),
    )

    cambiar_subtab(0)

    return ft.Column(
        expand=True,
        spacing=0,
        controls=[barra_pills, cuerpo_subvista],
    )
