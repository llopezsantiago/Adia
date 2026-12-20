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
import os
import time
from typing import Any
import flet as ft

from src.api import facturacion_client as api_fact
from src.components.segmented_tabs import CyberSegmentedTabs
from src.core.session import SessionManager
from src.services import fiscal_service
from src.utils.nota_entrega_pdf import (
    cargar_logo_empresa_bytes,
    extraer_pago_y_obs_ne,
    generar_pdf_nota_entrega,
    serializar_observaciones_ne,
)
from src.views.tfhka_digital_component import crear_modales_tfhka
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

# Caché ligero por sesión/negocio para evitar recargas redundantes y ahorrar cómputo en BD
_TTL_CONFIG_SEG = 300.0  # 5 minutos para config fiscal / TFHKA
_TTL_LISTAS_SEG = 30.0   # 30 segundos para listados al alternar pestañas
_CACHE_FACTURACION: dict[str, Any] = {
    "codigo_negocio": "",
    "negocio_asegurado": False,
    "config_fiscal": None,
    "config_fiscal_ts": 0.0,
    "config_tfhka": None,
    "config_tfhka_ts": 0.0,
    "docs_feed": None,
    "docs_tfhka": None,
    "docs_ts": 0.0,
    "ne_pendientes": None,
    "ne_ts": 0.0,
    "clientes": None,
    "clientes_ts": 0.0,
}


def invalidar_cache_facturacion(*, solo_datos: bool = False, solo_config: bool = False) -> None:
    """Invalida la caché de facturación tras mutaciones (emitir, cobrar, editar) o cierre de sesión."""
    if not solo_config:
        _CACHE_FACTURACION["docs_feed"] = None
        _CACHE_FACTURACION["docs_tfhka"] = None
        _CACHE_FACTURACION["docs_ts"] = 0.0
        _CACHE_FACTURACION["ne_pendientes"] = None
        _CACHE_FACTURACION["ne_ts"] = 0.0
        _CACHE_FACTURACION["clientes"] = None
        _CACHE_FACTURACION["clientes_ts"] = 0.0
    if not solo_datos:
        _CACHE_FACTURACION["config_fiscal"] = None
        _CACHE_FACTURACION["config_fiscal_ts"] = 0.0
        _CACHE_FACTURACION["config_tfhka"] = None
        _CACHE_FACTURACION["config_tfhka_ts"] = 0.0
        if not solo_config:
            _CACHE_FACTURACION["codigo_negocio"] = ""
            _CACHE_FACTURACION["negocio_asegurado"] = False


def _asegurar_clave_cache(codigo_negocio: str) -> None:
    cod = str(codigo_negocio or "").strip().upper()
    if _CACHE_FACTURACION["codigo_negocio"] != cod:
        invalidar_cache_facturacion()
        _CACHE_FACTURACION["codigo_negocio"] = cod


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
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        spacing=8,
        controls=[
            ft.Text(
                etiqueta,
                size=size,
                weight=ft.FontWeight.BOLD if bold else ft.FontWeight.NORMAL,
                color=color or (ft.Colors.WHITE if bold else COLOR_TEXT_MUTED),
                expand=True,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
            ft.Text(
                valor,
                size=size,
                weight=ft.FontWeight.BOLD if bold else ft.FontWeight.W_600,
                color=color or ft.Colors.WHITE,
                no_wrap=True,
                text_align=ft.TextAlign.RIGHT,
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
    calcular_iva: bool = True,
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
        alicuota = (
            alicuotas.get(tipo_iva, alicuotas["GENERAL"])
            if (es_fiscal or calcular_iva)
            else Decimal("0.00")
        )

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


def crear_vista_facturacion(page: ft.Page, ir_a_pestana=None, file_picker: ft.FilePicker | None = None):
    """Construye el Hub móvil de Facturación Digital, Notas de Entrega y Clientes."""
    es_admin = SessionManager.es_admin()
    sesion = SessionManager.obtener_sesion() or {}
    negocio_id_local = sesion.get("negocio_id")
    codigo_negocio_actual = str(sesion.get("codigo_negocio") or "").strip().upper()
    _asegurar_clave_cache(codigo_negocio_actual)

    borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))

    estado_ui: dict[str, Any] = {
        "subtab": 0,  # 0=Documentos, 1=NE->Factura, 2=Clientes
        "clientes_cache": list(_CACHE_FACTURACION["clientes"] or []),
        "docs_cache": [],
        "ne_seleccionadas": {},
        "ne_cliente_fijado": None,
        "negocio_asegurado": bool(_CACHE_FACTURACION["negocio_asegurado"]) or bool(SessionManager.obtener_access_token()),
        "config_fiscal": dict(_CACHE_FACTURACION["config_fiscal"] or {}),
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

    async def _asegurar_negocio_una_vez(notificar_error: bool = False, cargar_config_v1: bool = False):
        if not negocio_id_local:
            return
        _asegurar_clave_cache(SessionManager.obtener_codigo_negocio())
        ahora = time.monotonic()

        # Con sesión JWT activa el negocio ya existe y está autenticado en PostgreSQL:
        # evitamos el round-trip redundante `POST /api/v1/negocios/asegurar` en cada carga.
        if SessionManager.obtener_access_token():
            estado_ui["negocio_asegurado"] = True
            _CACHE_FACTURACION["negocio_asegurado"] = True
        elif not estado_ui["negocio_asegurado"]:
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
                        _CACHE_FACTURACION["negocio_asegurado"] = True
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

        if cargar_config_v1 and estado_ui["negocio_asegurado"]:
            cfg_cache = _CACHE_FACTURACION["config_fiscal"]
            if cfg_cache and (ahora - _CACHE_FACTURACION["config_fiscal_ts"] < _TTL_CONFIG_SEG):
                estado_ui["config_fiscal"] = dict(cfg_cache)
            elif not estado_ui["config_fiscal"]:
                try:
                    res_cfg = await asyncio.to_thread(api_fact.obtener_config_fiscal)
                    if res_cfg.get("ok") and isinstance(res_cfg.get("data"), dict):
                        estado_ui["config_fiscal"] = res_cfg["data"]
                        _CACHE_FACTURACION["config_fiscal"] = dict(res_cfg["data"])
                        _CACHE_FACTURACION["config_fiscal_ts"] = time.monotonic()
                except Exception:
                    pass

    # =========================================================================
    # MODAL: REGISTRAR / EDITAR CLIENTE (OBSIDIAN GLASS DOCK)
    # =========================================================================
    def abrir_modal_cliente(cliente_edit: dict | None = None, on_guardado=None):
        es_edicion = cliente_edit is not None
        padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)

        txt_rif = ft.TextField(
            label="RIF / Cédula",
            hint_text="Ej. J-12345678-9 o V-18765432-0",
            value=cliente_edit.get("rif", "") if es_edicion else "",
            read_only=es_edicion,
            border=borde_campo,
            bgcolor=COLOR_SURFACE if es_edicion else COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.BADGE_OUTLINED,
            content_padding=padding_campo,
        )
        txt_razon = ft.TextField(
            label="Razón Social o Nombre",
            hint_text="Ej. Inversiones El Éxito C.A.",
            value=cliente_edit.get("razon_social", "") if es_edicion else "",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.BUSINESS_OUTLINED,
            content_padding=padding_campo,
        )
        txt_dir = ft.TextField(
            label="Domicilio Fiscal",
            hint_text="Av. Principal, Ciudad, Estado",
            value=cliente_edit.get("direccion_fiscal", "") if es_edicion else "",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.LOCATION_ON_OUTLINED,
            multiline=True,
            min_lines=2,
            max_lines=3,
            content_padding=padding_campo,
        )
        txt_tel = ft.TextField(
            label="Teléfono (opcional)",
            hint_text="Ej. 0414-1234567",
            value=cliente_edit.get("telefono", "") if es_edicion else "",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.PHONE_OUTLINED,
            keyboard_type=ft.KeyboardType.PHONE,
            content_padding=padding_campo,
        )
        txt_email = ft.TextField(
            label="Correo electrónico",
            hint_text="Facturación digital · ej. cliente@correo.com",
            value=cliente_edit.get("email", "") if es_edicion else "",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.EMAIL_OUTLINED,
            keyboard_type=ft.KeyboardType.EMAIL,
            content_padding=padding_campo,
        )

        # Selector 2x2 estilo Obsidian Glass Dock para Tipo de Contribuyente (legible y a 1 toque)
        tipo_ini = str(cliente_edit.get("tipo_contribuyente", "ORDINARIO") if es_edicion else "ORDINARIO").upper()
        if tipo_ini not in ("ORDINARIO", "ESPECIAL", "FORMAL", "NO_CONTRIBUYENTE"):
            tipo_ini = "ORDINARIO"
        tipo_contrib_sel = {"val": tipo_ini}
        opciones_contrib = [
            ("ORDINARIO", "Ordinario"),
            ("ESPECIAL", "Especial (SPE)"),
            ("FORMAL", "Formal"),
            ("NO_CONTRIBUYENTE", "No Contribuyente"),
        ]
        pills_contrib: dict[str, tuple[ft.Container, ft.Text]] = {}

        def _refrescar_pills_contrib(actualizar_ui: bool = False):
            activo = tipo_contrib_sel["val"]
            for clave, (pill, lbl) in pills_contrib.items():
                es_act = clave == activo
                pill.gradient = gradiente_holo() if es_act else None
                pill.bgcolor = None if es_act else ft.Colors.TRANSPARENT
                pill.border = (
                    ft.Border.all(1, ft.Colors.with_opacity(0.65, COLOR_ACCENT))
                    if es_act
                    else ft.Border.all(1, ft.Colors.TRANSPARENT)
                )
                pill.shadow = sombra_glow(COLOR_ACCENT, blur=10, opacity=0.18) if es_act else None
                lbl.color = COLOR_TEXT_PRIMARY if es_act else COLOR_TEXT_MUTED
                lbl.weight = ft.FontWeight.BOLD if es_act else ft.FontWeight.W_500
                if actualizar_ui:
                    try:
                        pill.update()
                    except Exception:
                        pass

        def _seleccionar_contrib(clave: str):
            tipo_contrib_sel["val"] = clave
            _refrescar_pills_contrib(actualizar_ui=True)

        for clave, etiqueta in opciones_contrib:
            lbl_p = ft.Text(
                etiqueta,
                size=11,
                weight=ft.FontWeight.W_500,
                color=COLOR_TEXT_MUTED,
                no_wrap=True,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
            pill_p = ft.Container(
                expand=True,
                ink=True,
                border_radius=ft.BorderRadius.all(12),
                padding=ft.Padding.symmetric(vertical=8, horizontal=6),
                alignment=ft.Alignment(0, 0),
                on_click=lambda _e, c=clave: _seleccionar_contrib(c),
                content=lbl_p,
            )
            pills_contrib[clave] = (pill_p, lbl_p)
        _refrescar_pills_contrib(actualizar_ui=False)

        dock_tipo_contrib = ft.Container(
            bgcolor=COLOR_BG,
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.18, COLOR_ACCENT)),
            padding=ft.Padding.all(4),
            content=ft.Column(
                spacing=4,
                controls=[
                    ft.Row(
                        spacing=4,
                        controls=[pills_contrib["ORDINARIO"][0], pills_contrib["ESPECIAL"][0]],
                    ),
                    ft.Row(
                        spacing=4,
                        controls=[pills_contrib["FORMAL"][0], pills_contrib["NO_CONTRIBUYENTE"][0]],
                    ),
                ],
            ),
        )

        # Tarjeta 1: Identidad Fiscal
        card_identidad = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Text("IDENTIDAD FISCAL", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    txt_rif,
                    txt_razon,
                    txt_dir,
                ],
            ),
        )

        # Tarjeta 2: Tipo de Contribuyente y Contacto
        card_perfil_contacto = ft.Container(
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
                            ft.Text("TIPO DE CONTRIBUYENTE", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                            dock_tipo_contrib,
                        ],
                    ),
                    ft.Container(
                        padding=ft.Padding.only(top=4),
                        content=txt_tel,
                    ),
                    txt_email,
                ],
            ),
        )

        btn_guardar_cli = ft.FilledButton(
            content=ft.Text("Guardar"),
            style=ft.ButtonStyle(
                bgcolor=COLOR_ACCENT,
                color=COLOR_ON_ACCENT,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
            ),
        )

        async def guardar_click(_ev):
            if not txt_rif.value or not txt_razon.value or not txt_dir.value:
                mostrar_snackbar(page, "Completa RIF, Razón Social y Domicilio Fiscal.", es_exito=False)
                return
            btn_guardar_cli.disabled = True
            btn_guardar_cli.content = ft.Text("Guardando...")
            try:
                btn_guardar_cli.update()
            except Exception:
                pass
            try:
                await _asegurar_negocio_una_vez(notificar_error=True)
                if es_edicion:
                    res = await asyncio.to_thread(
                        api_fact.actualizar_cliente,
                        int(cliente_edit["id"]),
                        {
                            "razon_social": txt_razon.value.strip(),
                            "direccion_fiscal": txt_dir.value.strip(),
                            "telefono": (txt_tel.value or "").strip(),
                            "email": (txt_email.value or "").strip().lower(),
                            "tipo_contribuyente": tipo_contrib_sel["val"] or "ORDINARIO",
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
                            "email": (txt_email.value or "").strip().lower(),
                            "tipo_contribuyente": tipo_contrib_sel["val"] or "ORDINARIO",
                        },
                    )
                if res.get("ok"):
                    invalidar_cache_facturacion(solo_datos=True)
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
            finally:
                btn_guardar_cli.disabled = False
                btn_guardar_cli.content = ft.Text("Guardar")
                try:
                    btn_guardar_cli.update()
                except Exception:
                    pass

        btn_guardar_cli.on_click = guardar_click

        dlg = ft.AlertDialog(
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
                        content=ft.Icon(
                            ft.Icons.MANAGE_ACCOUNTS_ROUNDED if es_edicion else ft.Icons.PERSON_ADD_ALT_1_ROUNDED,
                            color=COLOR_ACCENT,
                            size=18,
                        ),
                    ),
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text(
                                "Editar Cliente Fiscal" if es_edicion else "Nuevo Cliente Fiscal",
                                size=15,
                                weight=ft.FontWeight.BOLD,
                                color=COLOR_TEXT_PRIMARY,
                            ),
                            ft.Text(
                                "Actualiza los datos del cliente" if es_edicion else "Directorio Fiscal SENIAT",
                                size=10,
                                color=COLOR_TEXT_MUTED,
                            ),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(435),
                padding=ft.Padding.only(top=6, right=6),
                content=ft.Column(
                    spacing=12,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[card_identidad, card_perfil_contacto],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg)),
                btn_guardar_cli,
            ],
        )
        abrir_dialogo(page, dlg)

    # =========================================================================
    # REDIRECCIÓN UNIFICADA A COBROS CON OCR Y DOCUMENTO PRESELECCIONADO
    # =========================================================================
    def ir_a_cobrar_documento(doc: dict):
        num_doc = doc.get("numero_documento") or "el documento"
        if callable(ir_a_pestana):
            try:
                ir_a_pestana(1, doc_cobro_inicial=doc)
            except TypeError:
                ir_a_pestana(1)
            mostrar_snackbar(
                page,
                f"💳 Cobrando {num_doc} · Escanea el comprobante o ingresa el monto.",
                es_exito=True,
            )
        else:
            mostrar_snackbar(
                page,
                f"Ve a la pestaña Cobros y selecciona {num_doc} para registrar el pago.",
                es_exito=True,
            )

    # =========================================================================
    # MODALES REALES DE IMPRENTA DIGITAL TFHKA (EMISIÓN, DETALLE, NC, PAGOS)
    # =========================================================================
    modales_tfhka = crear_modales_tfhka(
        page,
        estado_ui=estado_ui,
        asegurar_negocio_fn=_asegurar_negocio_una_vez,
        abrir_modal_cliente_fn=abrir_modal_cliente,
        ir_a_cobrar_fn=ir_a_cobrar_documento,
        file_picker=file_picker,
    )

    # =========================================================================
    # MODAL: REVERSAR PAGO CONCILIADO (SOLO ADMIN — OBSIDIAN GLASS DOCK)
    # =========================================================================
    def abrir_modal_reversar_pago(pago: dict, on_reversado=None):
        padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)
        txt_motivo_rev = ft.TextField(
            label="Motivo del reverso",
            hint_text="Ej. Referencia errónea / Pago no acreditado",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=13,
            prefix_icon=ft.Icons.DESCRIPTION_OUTLINED,
            multiline=True,
            min_lines=2,
            max_lines=3,
            content_padding=padding_campo,
        )

        card_resumen_rev = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.08, COLOR_EXPENSE),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, COLOR_EXPENSE)),
            border_radius=ft.BorderRadius.all(14),
            padding=ft.Padding.all(12),
            content=ft.Column(
                spacing=4,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        spacing=8,
                        controls=[
                            ft.Text(
                                f"Ref: {pago.get('referencia_pago') or 'N/A'}",
                                size=11,
                                weight=ft.FontWeight.BOLD,
                                color=COLOR_TEXT_PRIMARY,
                                expand=True,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.Text(
                                f"Bs. {_fmt_num(pago.get('monto_aplicado_bs'))}",
                                size=11,
                                weight=ft.FontWeight.BOLD,
                                color=COLOR_EXPENSE,
                                no_wrap=True,
                            ),
                        ],
                    ),
                    ft.Text(
                        "El saldo pendiente del documento será recalculado y este reverso quedará en auditoría.",
                        size=10,
                        color=COLOR_TEXT_MUTED,
                    ),
                ],
            ),
        )

        card_motivo_rev = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=8,
                controls=[
                    ft.Text("JUSTIFICACIÓN DEL REVERSO", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    txt_motivo_rev,
                ],
            ),
        )

        btn_rev_ok = ft.FilledButton(
            content=ft.Text("Reversar"),
            style=ft.ButtonStyle(
                bgcolor=COLOR_EXPENSE,
                color=ft.Colors.WHITE,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
            ),
        )

        async def confirmar_rev(_ev):
            motivo = (txt_motivo_rev.value or "").strip()
            if len(motivo) < 4:
                mostrar_snackbar(page, "Indica un motivo de al menos 4 caracteres.", es_exito=False)
                return
            btn_rev_ok.disabled = True
            btn_rev_ok.content = ft.Text("Reversando...")
            _safe_update(btn_rev_ok)
            try:
                res = await asyncio.to_thread(api_fact.reversar_pago, str(pago["id"]), motivo)
                if res.get("ok"):
                    from src.services.treasury_service import reversar_cobro_en_caja_local
                    ok_caja, det_caja = await asyncio.to_thread(
                        reversar_cobro_en_caja_local,
                        payment_id=str(pago["id"]),
                        payment_method=str(pago.get("tipo_cobro") or "pago_movil"),
                        currency=str(pago.get("moneda_pago") or "VES"),
                        amount_bs=pago.get("monto_aplicado_bs") or 0,
                        amount_currency=pago.get("monto_aplicado_divisa") or 0,
                        reference=str(pago.get("referencia_pago") or ""),
                        bank_or_channel=str(pago.get("banco_o_canal") or ""),
                        reason=motivo,
                    )
                    invalidar_cache_facturacion(solo_datos=True)
                    cerrar_dialogo(page, dlg_rev)
                    msg_rev = (
                        f"✅ Pago reversado · {det_caja}"
                        if ok_caja
                        else f"Pago reversado en documento. Aviso: {det_caja}"
                    )
                    mostrar_snackbar(page, msg_rev, es_exito=True)
                    if on_reversado:
                        on_reversado()
                else:
                    mostrar_snackbar(page, f"⚠️ {res.get('error', 'No se pudo reversar el pago')}", es_exito=False)
            finally:
                btn_rev_ok.disabled = False
                btn_rev_ok.content = ft.Text("Reversar")
                _safe_update(btn_rev_ok)

        btn_rev_ok.on_click = confirmar_rev

        dlg_rev = ft.AlertDialog(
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
                        bgcolor=ft.Colors.with_opacity(0.14, COLOR_EXPENSE),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_EXPENSE)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.UNDO_ROUNDED, color=COLOR_EXPENSE, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text("Reversar Pago", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Auditoría de conciliación", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(255),
                padding=ft.Padding.only(top=6, right=6),
                content=ft.Column(
                    spacing=12,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[card_resumen_rev, card_motivo_rev],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_rev)),
                btn_rev_ok,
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
        fuente_tasa_snap = str(doc.get("fuente_tasa_snapshot") or "BCV_USD").upper()
        divisa_ref = "EUR" if ("EUR" in fuente_tasa_snap or moneda_base == "EUR") else "USD"
        simbolo_div = "US$"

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

        saldo_val = float(doc.get("saldo_pendiente_bs") or 0)
        facturada_tfhka = bool(doc.get("facturada_tfhka"))
        fac_tfhka_id = str(doc.get("factura_tfhka_id") or "").strip()
        fac_tfhka_num = doc.get("factura_tfhka_numero")
        fac_tfhka_ctrl = str(doc.get("factura_tfhka_control") or "").strip()
        btns_primarios: list[ft.Control] = []

        async def _abrir_factura_generada():
            if not fac_tfhka_id:
                return
            fac_obj = next(
                (x for x in (modales_tfhka["tfhka_state"].get("docs") or []) if str(x.get("id")) == fac_tfhka_id),
                None,
            )
            if not fac_obj:
                res_f = await asyncio.to_thread(fiscal_service.obtener_documento_tfhka, fac_tfhka_id)
                if res_f.get("ok") and isinstance(res_f.get("data"), dict):
                    fac_obj = res_f["data"]
            if fac_obj:
                modales_tfhka["abrir_detalle_tfhka"](fac_obj, on_refrescar=on_refrescar)
            else:
                mostrar_snackbar(page, "No se pudo cargar el detalle de la factura asociada.", es_exito=False)

        if facturada_tfhka:
            if fac_tfhka_id:
                btns_primarios.append(
                    ft.FilledButton(
                        content=ft.Row(
                            alignment=ft.MainAxisAlignment.CENTER,
                            spacing=6,
                            tight=True,
                            controls=[
                                ft.Icon(ft.Icons.RECEIPT_LONG_ROUNDED, size=16, color=COLOR_ON_ACCENT),
                                ft.Text(
                                    f"Ver / Abonar Factura #{fac_tfhka_num}" if fac_tfhka_num else "Ver / Abonar Factura",
                                    size=12,
                                    weight=ft.FontWeight.BOLD,
                                    color=COLOR_ON_ACCENT,
                                ),
                            ],
                        ),
                        expand=True,
                        height=40,
                        style=ft.ButtonStyle(
                            bgcolor=COLOR_ACCENT,
                            color=COLOR_ON_ACCENT,
                            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                        ),
                        on_click=lambda _: (
                            cerrar_dialogo(page, dlg_det),
                            page.run_task(_abrir_factura_generada),
                        ),
                    )
                )
        elif saldo_val > 0 and doc.get("estado_fiscal") in ("EMITIDO", "CONTINGENCIA"):
            btns_primarios.append(
                ft.FilledButton(
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=6,
                        tight=True,
                        controls=[
                            ft.Icon(ft.Icons.PAYMENTS_OUTLINED, size=16, color=COLOR_ON_ACCENT),
                            ft.Text("Abonar", size=13, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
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
                        ir_a_cobrar_documento(doc),
                    ),
                )
            )

        # --- GENERACIÓN, GUARDADO Y COMPARTIR PDF (NOTA DE ENTREGA) ---
        cache_pdf_ne: dict[str, Any] = {}

        def _resolver_descargas_ne() -> str:
            home = os.path.expanduser("~")
            for cand in (
                os.path.join(home, "Descargas"),
                os.path.join(home, "Downloads"),
                "/storage/emulated/0/Download",
                "/sdcard/Download",
            ):
                if os.path.isdir(cand) and os.access(cand, os.W_OK):
                    return cand
            fallback = os.path.join(home, "Downloads")
            try:
                os.makedirs(fallback, exist_ok=True)
                if os.access(fallback, os.W_OK):
                    return fallback
            except Exception:
                pass
            import tempfile
            return tempfile.gettempdir()

        async def _preparar_pdf_ne() -> dict[str, Any] | None:
            if cache_pdf_ne.get("bytes"):
                return cache_pdf_ne
            doc_pdf = dict(doc)
            # Respaldo de datos del emisor si faltan en documentos antiguos
            try:
                ses = SessionManager.obtener_sesion() or {}
                neg_loc = obtener_negocio_por_id(ses.get("negocio_id") or 1) or {}
                if not doc_pdf.get("emisor_razon_social_snapshot"):
                    doc_pdf["emisor_razon_social_snapshot"] = (
                        neg_loc.get("nombre_comercio") or ses.get("nombre_negocio") or "Comercio"
                    )
                if not doc_pdf.get("emisor_rif_snapshot"):
                    doc_pdf["emisor_rif_snapshot"] = neg_loc.get("rif") or "N/A"
                if not doc_pdf.get("emisor_direccion_snapshot") and neg_loc.get("direccion"):
                    doc_pdf["emisor_direccion_snapshot"] = neg_loc.get("direccion")
                if not doc_pdf.get("emisor_telefono_snapshot") and neg_loc.get("telefono"):
                    doc_pdf["emisor_telefono_snapshot"] = neg_loc.get("telefono")
            except Exception:
                pass
            try:
                ses_logo = SessionManager.obtener_sesion() or {}
                logo_bytes = cargar_logo_empresa_bytes(ses_logo.get("negocio_id"))
                pdf_bytes, fname = await asyncio.to_thread(
                    generar_pdf_nota_entrega, doc_pdf, logo_empresa_bytes=logo_bytes
                )
                cache_pdf_ne["bytes"] = pdf_bytes
                cache_pdf_ne["filename"] = fname
                cache_pdf_ne["mime"] = "application/pdf"
                return cache_pdf_ne
            except Exception as ex:
                mostrar_snackbar(page, f"⚠️ No se pudo generar el PDF: {ex}", es_exito=False)
                return None

        async def _guardar_pdf_ne(info: dict[str, Any]) -> str | None:
            raw_bytes: bytes = info["bytes"]
            filename: str = info["filename"]
            try:
                plat = getattr(page, "platform", None)
                es_movil = bool(plat and hasattr(plat, "is_mobile") and plat.is_mobile())
            except Exception:
                es_movil = False

            if not es_movil:
                try:
                    destino = os.path.join(_resolver_descargas_ne(), filename)
                    with open(destino, "wb") as f_out:
                        f_out.write(raw_bytes)
                    info["saved_path"] = destino
                    return destino
                except Exception:
                    pass
            else:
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
                if file_picker is not None:
                    try:
                        saved = await file_picker.save_file(
                            dialog_title="Guardar Nota de Entrega (PDF)",
                            file_name=filename,
                            src_bytes=raw_bytes,
                            allowed_extensions=["pdf"],
                        )
                        if saved:
                            info["saved_path"] = str(saved)
                            return str(saved)
                    except Exception:
                        pass

            try:
                import tempfile
                destino_tmp = os.path.join(tempfile.gettempdir(), filename)
                with open(destino_tmp, "wb") as f_out:
                    f_out.write(raw_bytes)
                info["saved_path"] = destino_tmp
                return destino_tmp
            except Exception:
                return None

        async def _descargar_pdf_ne():
            mostrar_snackbar(page, "Generando PDF de Nota de Entrega...", es_exito=True, tipo="info", duracion_ms=1600)
            info = await _preparar_pdf_ne()
            if not info:
                return
            destino = await _guardar_pdf_ne(info)
            if destino:
                mostrar_snackbar(
                    page,
                    f"✅ Guardado en Descargas: {os.path.basename(destino)}",
                    es_exito=True,
                )
            else:
                mostrar_snackbar(page, "⚠️ No se pudo guardar el PDF en el dispositivo.", es_exito=False)

        async def _compartir_pdf_ne():
            mostrar_snackbar(page, "Preparando Nota de Entrega para compartir...", es_exito=True, tipo="info", duracion_ms=1600)
            info = await _preparar_pdf_ne()
            if not info:
                return
            if not info.get("saved_path"):
                await _guardar_pdf_ne(info)

            raw_bytes: bytes = info["bytes"]
            filename: str = info["filename"]
            num_ne = str(doc.get("numero_documento") or "NE").strip()
            cli_ne = str(doc.get("cliente_razon_social_snapshot") or "").strip()
            asunto = f"Nota de Entrega {num_ne}"
            texto_comp = f"{asunto} — {cli_ne} (Total Bs. {_fmt_num(doc.get('total_bs'))})".strip()

            # 1. Hoja nativa de compartir del SO (WhatsApp, Telegram, Gmail, etc. en Android/iOS)
            try:
                if hasattr(ft, "Share") and hasattr(ft, "ShareFile"):
                    sh = ft.Share()
                    sf = ft.ShareFile.from_bytes(data=raw_bytes, mime_type="application/pdf", name=filename)
                    await sh.share_files(
                        [sf],
                        title=asunto,
                        subject=asunto,
                        text=texto_comp,
                    )
                    mostrar_snackbar(page, f"✅ PDF listo en compartir ({filename})", es_exito=True)
                    return
            except Exception:
                pass

            # 2. En escritorio: abrir el archivo local descargado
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
                    mostrar_snackbar(page, f"✅ Guardado en Descargas y abierto: {filename}", es_exito=True)
                    return
                except Exception:
                    pass

            mostrar_snackbar(page, f"✅ PDF guardado en Descargas: {filename}", es_exito=True)

        filas_footer: list[ft.Control] = []
        if btns_primarios:
            filas_footer.append(ft.Row(spacing=8, controls=btns_primarios))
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
                        on_click=lambda _: page.run_task(_descargar_pdf_ne),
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
                        on_click=lambda _: page.run_task(_compartir_pdf_ne),
                    ),
                ],
            )
        )
        filas_footer.append(
            ft.Row(
                alignment=ft.MainAxisAlignment.CENTER,
                controls=[
                    ft.TextButton(
                        content=ft.Text("Cerrar", size=12, weight=ft.FontWeight.W_600, color=COLOR_TEXT_MUTED),
                        height=34,
                        on_click=lambda _: cerrar_dialogo(page, dlg_det),
                    ),
                ],
            )
        )
        acciones = [
            ft.Container(
                width=330,
                content=ft.Column(spacing=8, tight=True, controls=filas_footer),
            )
        ]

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
            ft.Divider(height=8, color=COLOR_BORDER),
            ft.Container(
                gradient=gradiente_hero(),
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                border_radius=ft.BorderRadius.all(10),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.30, COLOR_ACCENT)),
                content=ft.Column(
                    spacing=2,
                    controls=[
                        ft.Text(
                            "TOTAL A PAGAR (Bs.)",
                            size=10,
                            weight=ft.FontWeight.W_700,
                            color=COLOR_TEXT_MUTED,
                        ),
                        ft.Text(
                            f"Bs. {_fmt_num(doc.get('total_bs'))}",
                            size=16,
                            weight=ft.FontWeight.W_800,
                            color=COLOR_ACCENT,
                            selectable=True,
                        ),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            spacing=8,
                            controls=[
                                ft.Text(
                                    f"Equivalente Ref. ({divisa_ref}):",
                                    size=11,
                                    color=COLOR_TEXT_MUTED,
                                    expand=True,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    f"{simbolo_div} {_fmt_num(doc.get('total_divisa'))}",
                                    size=11,
                                    weight=ft.FontWeight.BOLD,
                                    color=COLOR_TEXT_PRIMARY,
                                    no_wrap=True,
                                ),
                            ],
                        ),
                    ],
                ),
            ),
            ft.Text(
                f"Tasa oficial BCV aplicada: Bs. {_fmt_num(doc.get('tasa_cambio_snapshot'))} / {divisa_ref} "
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
        elif facturada_tfhka:
            ctrl_txt = f" · N° Control: {fac_tfhka_ctrl}" if fac_tfhka_ctrl else ""
            pie_legal = ft.Container(
                gradient=gradiente_holo(),
                padding=ft.Padding.all(10),
                border_radius=ft.BorderRadius.all(12),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.55, COLOR_ACCENT)),
                content=ft.Row(
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                    controls=[
                        ft.Icon(ft.Icons.RECEIPT_LONG_ROUNDED, size=18, color=COLOR_ACCENT),
                        ft.Column(
                            expand=True,
                            spacing=2,
                            controls=[
                                ft.Text(
                                    f"Nota de Entrega facturada → Factura TFHKA #{fac_tfhka_num or ''}{ctrl_txt}",
                                    size=11,
                                    weight=ft.FontWeight.BOLD,
                                    color=COLOR_ACCENT,
                                ),
                                ft.Text(
                                    "Los cobros o abonos pendientes deben aplicarse directamente sobre la Factura Fiscal generada.",
                                    size=10,
                                    color=COLOR_TEXT_PRIMARY,
                                ),
                            ],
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

        info_pago_det = extraer_pago_y_obs_ne(doc)
        col_modo_det = (
            COLOR_INCOME if info_pago_det["modo"] == "BOLIVARES"
            else (COLOR_WARN if info_pago_det["modo"] in ("DIVISA_EFECTIVO", "MIXTO") else COLOR_ACCENT)
        )
        card_forma_pago_det = ft.Container(
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(10),
            border_radius=ft.BorderRadius.all(10),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, col_modo_det)),
            content=ft.Column(
                spacing=4,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Text("FORMA DE PAGO", size=9, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                            _badge(info_pago_det["etiqueta"], col_modo_det),
                        ],
                    ),
                    *[
                        _fila_fiscal(lbl_p, val_p, bold=True, color=ft.Colors.WHITE, size=10.5)
                        for lbl_p, val_p in info_pago_det["resumen_lineas"]
                    ],
                ],
            ),
        )

        # Estado Operativo de Cobranza (con equivalente en dólares)
        bloque_obs_det = (
            [
                ft.Container(
                    bgcolor=COLOR_SURFACE_HIGH,
                    padding=ft.Padding.all(8),
                    border_radius=ft.BorderRadius.all(8),
                    content=ft.Text(
                        f"Observaciones: {info_pago_det['obs_limpia']}",
                        size=10,
                        color=COLOR_TEXT_MUTED,
                    ),
                )
            ]
            if info_pago_det["obs_limpia"]
            else []
        )

        dlg_det = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=4, bottom=6),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=12, top=4),
            title=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Column(
                        spacing=1,
                        expand=True,
                        controls=[
                            ft.Text(titulo_legal, size=14, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                            ft.Text(f"N° {doc.get('numero_documento') or 'BORRADOR'}", size=11, color=ft.Colors.WHITE),
                        ],
                    ),
                    _badge(str(doc.get("estado_fiscal", "")), _color_estado_fiscal(doc.get("estado_fiscal", ""))),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(420),
                padding=ft.Padding.only(right=4),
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
                        card_forma_pago_det,
                        *bloque_obs_det,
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
                        _fila_fiscal(
                            "Monto Pagado:",
                            f"Bs. {_fmt_num(info_pago_det['pagado_bs'])} · US$ {_fmt_num(info_pago_det['pagado_div'])}",
                            color=COLOR_INCOME,
                        ),
                        _fila_fiscal(
                            "Saldo Pendiente:",
                            f"Bs. {_fmt_num(info_pago_det['saldo_bs'])} · US$ {_fmt_num(info_pago_det['saldo_div'])}",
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
    # MODAL: CREAR / EMITIR NOTA DE ENTREGA OPERATIVA (OBSIDIAN GLASS DOCK)
    # =========================================================================
    def abrir_modal_nuevo_documento(on_emitido=None):
        """Emite una Nota de Entrega operativa (sin crédito fiscal, convertible a Factura TFHKA en NE → Fac)."""
        tasa_usd, tasa_eur = obtener_tasas_bcv_cache()
        tasa_ini = tasa_usd if tasa_usd > 0 else 56.50
        ikey_doc = {"val": api_fact.generar_idempotency_key()}

        cliente_sel_id: dict[str, str] = {
            "val": str(estado_ui["clientes_cache"][0]["id"]) if estado_ui["clientes_cache"] else ""
        }
        lbl_cli_ne_nombre = ft.Text(
            "Seleccionar cliente...",
            size=12,
            weight=ft.FontWeight.BOLD,
            color=COLOR_TEXT_MUTED,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        lbl_cli_ne_rif = ft.Text(
            "Toca para abrir el directorio",
            size=10,
            color=COLOR_TEXT_MUTED,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )

        def _cliente_ne_actual() -> dict[str, Any] | None:
            cid = str(cliente_sel_id["val"] or "").strip()
            for c in (estado_ui.get("clientes_cache") or []):
                if str(c.get("id")) == cid:
                    return c
            return None

        def _sincronizar_tarjeta_cliente_ne():
            cli = _cliente_ne_actual()
            if cli:
                lbl_cli_ne_nombre.value = str(cli.get("razon_social") or "Cliente")
                lbl_cli_ne_nombre.color = COLOR_TEXT_PRIMARY
                lbl_cli_ne_rif.value = f"{cli.get('rif', '')} · {cli.get('tipo_contribuyente', 'ORDINARIO')}"
            else:
                lbl_cli_ne_nombre.value = "Seleccionar cliente..."
                lbl_cli_ne_nombre.color = COLOR_TEXT_MUTED
                lbl_cli_ne_rif.value = "Toca para abrir el directorio"
            _safe_update(lbl_cli_ne_nombre)
            _safe_update(lbl_cli_ne_rif)

        async def _recargar_clientes_ne(forzar: bool = False):
            await _asegurar_negocio_una_vez(cargar_config_v1=True)
            _actualizar_preview()
            if not forzar and estado_ui["clientes_cache"]:
                if not cliente_sel_id["val"]:
                    cliente_sel_id["val"] = str(estado_ui["clientes_cache"][0]["id"])
                _sincronizar_tarjeta_cliente_ne()
                return
            res_c = await asyncio.to_thread(api_fact.listar_clientes)
            if res_c.get("ok"):
                estado_ui["clientes_cache"] = res_c.get("data") or []
                if estado_ui["clientes_cache"]:
                    ids_ok = {str(c["id"]) for c in estado_ui["clientes_cache"]}
                    if not cliente_sel_id["val"] or cliente_sel_id["val"] not in ids_ok:
                        cliente_sel_id["val"] = str(estado_ui["clientes_cache"][0]["id"])
                else:
                    cliente_sel_id["val"] = ""
                _sincronizar_tarjeta_cliente_ne()

        def _abrir_selector_cliente_ne(_ev=None):
            txt_filtro_cli = ft.TextField(
                hint_text="Buscar por nombre o RIF...",
                prefix_icon=ft.Icons.SEARCH_ROUNDED,
                border=borde_campo,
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
                    tipo_c = str(c.get("tipo_contribuyente") or "ORDINARIO").upper()

                    def _elegir(_ev_click, cid=str(c["id"])):
                        cliente_sel_id["val"] = cid
                        cerrar_dialogo(page, dlg_picker_ne)
                        _sincronizar_tarjeta_cliente_ne()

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
                                                        "SPE" if "ESPECIAL" in tipo_c else "ORD",
                                                        COLOR_WARN if "ESPECIAL" in tipo_c else COLOR_INCOME,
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

            dlg_picker_ne = ft.AlertDialog(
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
                                ft.Text("Seleccionar Cliente", size=14, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                ft.Text("Directorio · Nota de Entrega", size=10, color=COLOR_TEXT_MUTED),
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
                    ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_picker_ne)),
                    ft.FilledButton(
                        "+ Nuevo",
                        style=ft.ButtonStyle(
                            bgcolor=COLOR_ACCENT,
                            color=COLOR_ON_ACCENT,
                            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                        ),
                        on_click=lambda _: (
                            cerrar_dialogo(page, dlg_picker_ne),
                            abrir_modal_cliente(
                                cliente_edit=None,
                                on_guardado=lambda: page.run_task(_recargar_clientes_ne, True),
                            ),
                        ),
                    ),
                ],
            )
            abrir_dialogo(page, dlg_picker_ne)

        btn_selector_cliente_ne = ft.Container(
            bgcolor=COLOR_SURFACE_HIGH,
            border_radius=ft.BorderRadius.all(12),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
            padding=ft.Padding.symmetric(horizontal=10, vertical=9),
            ink=True,
            on_click=_abrir_selector_cliente_ne,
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
                        controls=[lbl_cli_ne_nombre, lbl_cli_ne_rif],
                    ),
                    ft.Icon(ft.Icons.UNFOLD_MORE_ROUNDED, size=18, color=COLOR_TEXT_MUTED),
                ],
            ),
        )
        _sincronizar_tarjeta_cliente_ne()

        card_cliente_ne = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=8,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Text("CLIENTE · DESTINATARIO", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                            ft.Container(
                                bgcolor=ft.Colors.with_opacity(0.12, COLOR_ACCENT),
                                border=ft.Border.all(1, ft.Colors.with_opacity(0.40, COLOR_ACCENT)),
                                border_radius=ft.BorderRadius.all(8),
                                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                                ink=True,
                                on_click=lambda _: abrir_modal_cliente(
                                    cliente_edit=_cliente_ne_actual(),
                                    on_guardado=lambda: page.run_task(_recargar_clientes_ne, True),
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
                    btn_selector_cliente_ne,
                ],
            ),
        )

        lbl_val_base = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
        lbl_val_exento = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
        lbl_val_iva = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
        lbl_val_total_bs = ft.Text("Bs. 0,00", size=14, weight=ft.FontWeight.W_800, color=COLOR_ACCENT)
        lbl_val_total_usd = ft.Text("US$ 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)

        items_agregados: list[dict[str, Any]] = []
        col_items = ft.Column(spacing=6)

        sw_iva_ne = ft.Switch(value=True, active_color=COLOR_ACCENT)
        ultimo_prev_ne: dict[str, Any] = {"total_bs": Decimal("0.00"), "total_div": Decimal("0.00"), "tasa": Decimal("1")}

        seg_pago_ne = CyberSegmentedTabs(
            items=[
                ("BOLIVARES", "Bolívares"),
                ("DIVISA", "Divisa"),
                ("MIXTO", "Mixto"),
            ],
            initial_value="BOLIVARES",
        )
        dd_inst_bs_ne = ft.Dropdown(
            label="Instrumento en Bolívares",
            value="Pago Móvil",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            expand=True,
            options=[
                ft.dropdown.Option("Pago Móvil", "Pago Móvil"),
                ft.dropdown.Option("Transferencia", "Transferencia Bancaria"),
                ft.dropdown.Option("Efectivo Bs.", "Efectivo Bs."),
                ft.dropdown.Option("Punto de Venta", "Punto de Venta"),
            ],
        )
        dd_inst_div_ne = ft.Dropdown(
            label="Instrumento en Divisas",
            value="Efectivo Divisa",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            expand=True,
            visible=False,
            options=[
                ft.dropdown.Option("Efectivo Divisa", "Efectivo Divisa ($)"),
                ft.dropdown.Option("Divisa Digital", "Divisa Digital (Zelle / Electrónico)"),
            ],
        )
        txt_mixto_bs_ne = ft.TextField(
            label="Monto en Bolívares (Mixto)",
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            visible=False,
        )
        lbl_banner_pago_ne_tit = ft.Text(
            "Pago en Bolívares (Pago Móvil)",
            size=11,
            weight=ft.FontWeight.BOLD,
            color=COLOR_INCOME,
        )
        lbl_banner_pago_ne_sub = ft.Text(
            "Agrega ítems para ver el monto en Bs. y su equivalente en US$.",
            size=10,
            color=COLOR_TEXT_MUTED,
        )
        ico_banner_pago_ne = ft.Icon(ft.Icons.ACCOUNT_BALANCE_ROUNDED, size=17, color=COLOR_INCOME)
        banner_pago_ne = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.08, COLOR_INCOME),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_INCOME)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            content=ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ico_banner_pago_ne,
                    ft.Column(
                        expand=True,
                        spacing=2,
                        controls=[lbl_banner_pago_ne_tit, lbl_banner_pago_ne_sub],
                    ),
                ],
            ),
        )

        def _actualizar_banner_pago_ne(_ev=None):
            modo_p = seg_pago_ne.value or "BOLIVARES"
            inst_bs = dd_inst_bs_ne.value or "Pago Móvil"
            inst_div = dd_inst_div_ne.value or "Efectivo Divisa"

            dd_inst_bs_ne.visible = modo_p in ("BOLIVARES", "MIXTO")
            dd_inst_div_ne.visible = modo_p in ("DIVISA", "MIXTO")
            txt_mixto_bs_ne.visible = modo_p == "MIXTO"

            tot_bs: Decimal = ultimo_prev_ne["total_bs"]
            tot_div: Decimal = ultimo_prev_ne["total_div"]
            tasa_d: Decimal = ultimo_prev_ne["tasa"]

            if modo_p == "BOLIVARES":
                col_b = COLOR_INCOME
                ico_banner_pago_ne.icon = ft.Icons.ACCOUNT_BALANCE_ROUNDED
                lbl_banner_pago_ne_tit.value = f"Pago en Bolívares ({inst_bs})"
                lbl_banner_pago_ne_sub.value = (
                    f"Total: Bs. {_fmt_num(tot_bs)} · Equivalente Ref.: US$ {_fmt_num(tot_div)}"
                    if tot_bs > Decimal("0")
                    else "Agrega ítems para ver el monto en Bs. y su equivalente en US$."
                )
            elif modo_p == "DIVISA":
                es_dig = inst_div == "Divisa Digital"
                col_b = COLOR_ACCENT if es_dig else COLOR_WARN
                ico_banner_pago_ne.icon = ft.Icons.SEND_TO_MOBILE_ROUNDED if es_dig else ft.Icons.PAYMENTS_ROUNDED
                lbl_banner_pago_ne_tit.value = (
                    "Pago en Divisa Digital (Zelle / Electrónico)" if es_dig else "Pago en Efectivo Divisa (US$)"
                )
                lbl_banner_pago_ne_sub.value = (
                    f"Total a pagar: US$ {_fmt_num(tot_div)} · Equiv.: Bs. {_fmt_num(tot_bs)}"
                    if tot_bs > Decimal("0")
                    else "Agrega ítems para ver el monto exacto en US$ y Bs."
                )
            else:
                col_b = COLOR_WARN
                ico_banner_pago_ne.icon = ft.Icons.CALL_SPLIT_ROUNDED
                lbl_banner_pago_ne_tit.value = f"Pago Mixto ({inst_bs} + {inst_div})"
                bs_m = parsear_monto_ve(txt_mixto_bs_ne.value)
                if bs_m > tot_bs:
                    bs_m = tot_bs
                bs_m_usd = (
                    (bs_m / tasa_d).quantize(_Q2, rounding=ROUND_HALF_UP)
                    if tasa_d > Decimal("0")
                    else Decimal("0.00")
                )
                rem_bs = max(Decimal("0.00"), tot_bs - bs_m)
                rem_div = (
                    max(Decimal("0.00"), (tot_div - bs_m_usd).quantize(_Q2, rounding=ROUND_HALF_UP))
                    if tot_div > Decimal("0")
                    else (
                        (rem_bs / tasa_d).quantize(_Q2, rounding=ROUND_HALF_UP)
                        if tasa_d > Decimal("0")
                        else Decimal("0.00")
                    )
                )
                lbl_banner_pago_ne_sub.value = (
                    f"Bs. {_fmt_num(bs_m)} en {inst_bs} + US$ {_fmt_num(rem_div)} en {inst_div}"
                    if tot_bs > Decimal("0")
                    else "Indica cuánto se paga en Bs.; el saldo restante se calcula en US$."
                )

            ico_banner_pago_ne.color = col_b
            lbl_banner_pago_ne_tit.color = col_b
            banner_pago_ne.bgcolor = ft.Colors.with_opacity(0.08, col_b)
            banner_pago_ne.border = ft.Border.all(1, ft.Colors.with_opacity(0.32, col_b))
            for ctrl in (dd_inst_bs_ne, dd_inst_div_ne, txt_mixto_bs_ne, banner_pago_ne):
                _safe_update(ctrl)

        seg_pago_ne.on_change = _actualizar_banner_pago_ne
        dd_inst_bs_ne.on_select = _actualizar_banner_pago_ne
        dd_inst_div_ne.on_select = _actualizar_banner_pago_ne
        vincular_mascara_moneda(txt_mixto_bs_ne, valor_inicial=0, on_valor_cambiado=_actualizar_banner_pago_ne)

        def _actualizar_preview(_val=None):
            tasa_dec = parsear_monto_ve(txt_tasa.value)
            mon = seg_moneda.value or "USD"
            prev = calcular_preview_fiscal(
                items_agregados,
                mon,
                tasa_dec,
                config_fiscal=estado_ui["config_fiscal"],
                es_fiscal=False,
                aplicar_igtf_auto=False,
                calcular_iva=bool(sw_iva_ne.value),
            )
            ultimo_prev_ne["total_bs"] = prev["total_bs"]
            ultimo_prev_ne["total_div"] = prev["total_divisa"]
            ultimo_prev_ne["tasa"] = tasa_dec if tasa_dec > Decimal("0") else Decimal("1")

            lbl_val_base.value = f"Bs. {_fmt_num(prev['base_gravada_bs'])}"
            lbl_val_exento.value = f"Bs. {_fmt_num(prev['exento_bs'])}"
            lbl_val_iva.value = (
                f"Bs. {_fmt_num(prev['total_iva_bs'])}"
                if sw_iva_ne.value
                else "Bs. 0,00 (se aplica al facturar)"
            )
            lbl_val_total_bs.value = f"Bs. {_fmt_num(prev['total_bs'])}"
            lbl_val_total_usd.value = f"US$ {_fmt_num(prev['total_divisa'])}"

            for c in (
                lbl_val_base,
                lbl_val_exento,
                lbl_val_iva,
                lbl_val_total_bs,
                lbl_val_total_usd,
            ):
                _safe_update(c)
            _actualizar_banner_pago_ne()

        sw_iva_ne.on_change = _actualizar_preview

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

        banner_ne_info = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.08, COLOR_WARN),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_WARN)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            content=ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, color=COLOR_WARN, size=18),
                    ft.Text(
                        "Documento operativo sin crédito fiscal. Puedes convertirlo a Factura Digital TFHKA en 'NE → Fac'.",
                        size=10,
                        color=COLOR_WARN,
                        expand=True,
                    ),
                ],
            ),
        )

        def _cambio_moneda(_v=None):
            mon = seg_moneda.value or "USD"
            txt_item_precio.label = f"Precio sin IVA ({mon})"
            lbl_items_titulo.value = f"ÍTEMS (PRECIO SIN IVA · {mon})"
            _safe_update(txt_item_precio)
            _safe_update(lbl_items_titulo)
            _render_items()

        def _cambio_ref_tasa(_v=None):
            if seg_ref_tasa.value == "BCV_EUR" and tasa_eur > 0:
                txt_tasa.value = decimal_a_mascara_ve(tasa_eur)
            elif tasa_usd > 0:
                txt_tasa.value = decimal_a_mascara_ve(tasa_usd)
            _safe_update(txt_tasa)
            _actualizar_preview()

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
        cfg_f = estado_ui["config_fiscal"] or {}
        lbl_iva_g = f"{_fmt_cant(cfg_f.get('alicuota_iva_general') or '16')}%"
        lbl_iva_r = f"{_fmt_cant(cfg_f.get('alicuota_iva_reducida') or '8')}%"
        lbl_iva_a = f"{_fmt_cant(cfg_f.get('alicuota_iva_adicional') or '31')}%"
        seg_item_iva = CyberSegmentedTabs(
            items=[
                ("GENERAL", lbl_iva_g, None),
                ("EXENTO", "0%", None),
                ("REDUCIDA", lbl_iva_r, None),
                ("ADICIONAL", lbl_iva_a, None),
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
            pref_mon = "$ " if mon_actual == "USD" else ("€ " if mon_actual == "EUR" else "Bs. ")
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
            await _recargar_clientes_ne(forzar=False)

        btn_emitir_doc = ft.FilledButton(
            content=ft.Text("Guardar NE"),
            style=ft.ButtonStyle(
                bgcolor=COLOR_WARN,
                color=COLOR_ON_ACCENT,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
            ),
        )

        sending_lock_ne = {"active": False}

        async def _emitir_click(_ev):
            if sending_lock_ne["active"]:
                return
            if not cliente_sel_id["val"]:
                mostrar_snackbar(page, "Selecciona o crea primero un cliente.", es_exito=False)
                return
            if not items_agregados:
                mostrar_snackbar(page, "Agrega al menos un ítem antes de emitir.", es_exito=False)
                return
            tasa_dec = parsear_monto_ve(txt_tasa.value)
            if tasa_dec <= Decimal("0"):
                mostrar_snackbar(page, "Ingresa una tasa BCV válida mayor a 00,00.", es_exito=False)
                return

            sending_lock_ne["active"] = True
            btn_emitir_doc.disabled = True
            btn_emitir_doc.content = ft.Text("Guardando...")
            _safe_update(btn_emitir_doc)
            try:
                await _asegurar_negocio_una_vez(notificar_error=True)
                fuente = seg_ref_tasa.value or "BCV_USD"
                mon_sel = seg_moneda.value or "USD"
                modo_p_sel = seg_pago_ne.value or "BOLIVARES"
                inst_bs_sel = dd_inst_bs_ne.value or "Pago Móvil"
                inst_div_sel = dd_inst_div_ne.value or "Efectivo Divisa"

                tot_bs_cur: Decimal = ultimo_prev_ne["total_bs"]
                tot_div_cur: Decimal = ultimo_prev_ne["total_div"]
                if modo_p_sel == "DIVISA":
                    modo_meta = "DIVISA_DIGITAL" if inst_div_sel == "Divisa Digital" else "DIVISA_EFECTIVO"
                    bs_meta = Decimal("0.00")
                    div_meta = tot_div_cur
                elif modo_p_sel == "MIXTO":
                    modo_meta = "MIXTO"
                    bs_meta = parsear_monto_ve(txt_mixto_bs_ne.value)
                    if bs_meta <= Decimal("0") or bs_meta >= tot_bs_cur:
                        mostrar_snackbar(
                            page,
                            "En Pago Mixto, ingresa un monto en Bs. mayor a 0 y menor al total.",
                            es_exito=False,
                        )
                        return
                    bs_meta_usd = (bs_meta / tasa_dec).quantize(_Q2, rounding=ROUND_HALF_UP)
                    div_meta = (
                        max(Decimal("0.00"), (tot_div_cur - bs_meta_usd).quantize(_Q2, rounding=ROUND_HALF_UP))
                        if tot_div_cur > Decimal("0")
                        else ((tot_bs_cur - bs_meta) / tasa_dec).quantize(_Q2, rounding=ROUND_HALF_UP)
                    )
                else:
                    modo_meta = "BOLIVARES"
                    bs_meta = tot_bs_cur
                    div_meta = Decimal("0.00")

                obs_final = serializar_observaciones_ne(
                    txt_obs.value or "",
                    modo_pago=modo_meta,
                    inst_bs=inst_bs_sel,
                    inst_div=inst_div_sel,
                    monto_bs=bs_meta,
                    monto_div=div_meta,
                )

                payload_doc: dict[str, Any] = {
                    "tipo_documento": "NOTA_ENTREGA",
                    "cliente_id": int(cliente_sel_id["val"]),
                    "moneda_base": mon_sel,
                    "tasa_cambio": f"{tasa_dec:.4f}",
                    "fuente_tasa": fuente,
                    "emitir_inmediatamente": True,
                    "calcular_iva_en_ne": bool(sw_iva_ne.value),
                    "observaciones": obs_final,
                    "items": items_agregados,
                }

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
                        f"✅ {doc_out.get('numero_documento')} emitida · Total Bs. {_fmt_num(doc_out.get('total_bs'))}",
                        es_exito=True,
                    )
                    if on_emitido:
                        on_emitido()
                else:
                    mostrar_snackbar(page, f"⚠️ {res.get('error', 'No se pudo emitir la Nota de Entrega')}", es_exito=False)
            finally:
                sending_lock_ne["active"] = False
                btn_emitir_doc.disabled = False
                btn_emitir_doc.content = ft.Text("Guardar NE")
                _safe_update(btn_emitir_doc)

        btn_emitir_doc.on_click = _emitir_click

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
                            ft.Text("MONEDA BASE", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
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
                ],
            ),
        )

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

        card_iva_ne = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            border_radius=ft.BorderRadius.all(14),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=8,
                controls=[
                    ft.Column(
                        expand=True,
                        spacing=2,
                        controls=[
                            ft.Text("Calcular IVA referencial en la NE", size=12, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY),
                            ft.Text(
                                "Apágalo para emitir NE neta sin IVA; la alícuota real de cada ítem se aplicará al facturar.",
                                size=10,
                                color=COLOR_TEXT_MUTED,
                            ),
                        ],
                    ),
                    sw_iva_ne,
                ],
            ),
        )

        card_forma_pago_ne = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Text("FORMA DE PAGO REFERENCIAL", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                    seg_pago_ne,
                    dd_inst_bs_ne,
                    dd_inst_div_ne,
                    txt_mixto_bs_ne,
                    banner_pago_ne,
                ],
            ),
        )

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
                        controls=[ft.Text("IVA Referencial:", size=11, color=COLOR_TEXT_MUTED), lbl_val_iva],
                    ),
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
                    ft.Text(
                        "Documento operativo · El IGTF (3%) aplica solo al facturar en divisas (SPE).",
                        size=9,
                        color=COLOR_TEXT_MUTED,
                    ),
                ],
            ),
        )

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
                        bgcolor=ft.Colors.with_opacity(0.14, COLOR_WARN),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_WARN)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.LOCAL_SHIPPING_ROUNDED, color=COLOR_WARN, size=18),
                    ),
                    ft.Column(
                        spacing=1,
                        controls=[
                            ft.Text("Nueva Nota de Entrega", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Despacho Operativo · Adia", size=10, color=COLOR_TEXT_MUTED),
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
                        banner_ne_info,
                        card_cliente_ne,
                        card_moneda_tasa,
                        card_iva_ne,
                        card_items_builder,
                        card_forma_pago_ne,
                        card_resumen_fiscal,
                        panel_extra_doc,
                    ],
                ),
            ),
            actions_overflow_button_spacing=8,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_new)),
                btn_emitir_doc,
            ],
        )
        abrir_dialogo(page, dlg_new)
        if page and hasattr(page, "run_task"):
            page.run_task(_cargar_clientes_si_vacio)

    # =========================================================================
    # MODAL: ELEGIR TIPO DE NUEVO DOCUMENTO (FACTURA TFHKA vs NOTA DE ENTREGA)
    # =========================================================================
    def abrir_modal_elegir_nuevo_doc(on_emitido=None):
        def _ir_tfhka(_e):
            cerrar_dialogo(page, dlg_pick)
            modales_tfhka["abrir_modal_emitir_tfhka"](on_emitido=on_emitido)

        def _ir_ne(_e):
            cerrar_dialogo(page, dlg_pick)
            abrir_modal_nuevo_documento(on_emitido=on_emitido)

        card_op_tfhka = ft.Container(
            gradient=gradiente_hero(),
            padding=ft.Padding.all(14),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
            ink=True,
            on_click=_ir_tfhka,
            content=ft.Row(
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=40,
                        height=40,
                        border_radius=ft.BorderRadius.all(12),
                        bgcolor=ft.Colors.with_opacity(0.16, COLOR_ACCENT),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.CLOUD_DONE_ROUNDED, color=COLOR_ACCENT, size=20),
                    ),
                    ft.Column(
                        expand=True,
                        spacing=2,
                        controls=[
                            ft.Text("Factura Digital (TFHKA)", size=13, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text(
                                "Emisión fiscal SENIAT con N° de Control, QR, PDF y XML.",
                                size=10,
                                color=COLOR_TEXT_MUTED,
                            ),
                        ],
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT_ROUNDED, color=COLOR_ACCENT, size=20),
                ],
            ),
        )

        card_op_ne = ft.Container(
            gradient=gradiente_glass(),
            bgcolor=COLOR_SURFACE,
            padding=ft.Padding.all(14),
            border_radius=ft.BorderRadius.all(16),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_WARN)),
            ink=True,
            on_click=_ir_ne,
            content=ft.Row(
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=40,
                        height=40,
                        border_radius=ft.BorderRadius.all(12),
                        bgcolor=ft.Colors.with_opacity(0.14, COLOR_WARN),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.40, COLOR_WARN)),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(ft.Icons.LOCAL_SHIPPING_ROUNDED, color=COLOR_WARN, size=20),
                    ),
                    ft.Column(
                        expand=True,
                        spacing=2,
                        controls=[
                            ft.Text("Nota de Entrega Interna (Preventa)", size=13, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text(
                                "Control interno sin N° de Control TFHKA. Convertible en NE → Fac.",
                                size=10,
                                color=COLOR_TEXT_MUTED,
                            ),
                        ],
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT_ROUNDED, color=COLOR_WARN, size=20),
                ],
            ),
        )

        def _ir_guia(_e):
            cerrar_dialogo(page, dlg_pick)
            modales_tfhka["abrir_modal_guia_tfhka"](on_emitido=on_emitido)

        def _ir_ret_iva(_e):
            cerrar_dialogo(page, dlg_pick)
            modales_tfhka["abrir_modal_retencion_tfhka"]("05", on_emitido=on_emitido)

        def _ir_ret_islr(_e):
            cerrar_dialogo(page, dlg_pick)
            modales_tfhka["abrir_modal_retencion_tfhka"]("06", on_emitido=on_emitido)

        def _card_opcion_doc(titulo: str, subtitulo: str, icono, color: str, handler):
            return ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.32, color)),
                ink=True,
                on_click=handler,
                content=ft.Row(
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(
                            width=36,
                            height=36,
                            border_radius=ft.BorderRadius.all(10),
                            bgcolor=ft.Colors.with_opacity(0.14, color),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.40, color)),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(icono, color=color, size=18),
                        ),
                        ft.Column(
                            expand=True,
                            spacing=1,
                            controls=[
                                ft.Text(titulo, size=12, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                ft.Text(subtitulo, size=10, color=COLOR_TEXT_MUTED),
                            ],
                        ),
                        ft.Icon(ft.Icons.CHEVRON_RIGHT_ROUNDED, color=color, size=18),
                    ],
                ),
            )

        opciones_nuevo: list[ft.Control] = [
            card_op_tfhka,
            card_op_ne,
            _card_opcion_doc(
                "Guía de Despacho / Orden",
                "Respaldo SENIAT con N° de Control, QR, conductor y placa.",
                ft.Icons.DIRECTIONS_CAR_OUTLINED,
                COLOR_INCOME,
                _ir_guia,
            ),
        ]
        if es_admin:
            opciones_nuevo.extend([
                _card_opcion_doc(
                    "Retención de IVA (75% / 100%)",
                    "Comprobante de retención IVA a proveedores (PIN Dueño).",
                    ft.Icons.PERCENT_ROUNDED,
                    COLOR_ACCENT,
                    _ir_ret_iva,
                ),
                _card_opcion_doc(
                    "Retención de ISLR",
                    "Comprobante ISLR Decreto 1808 con sustraendo (PIN Dueño).",
                    ft.Icons.GAVEL_ROUNDED,
                    COLOR_EXPENSE,
                    _ir_ret_islr,
                ),
            ])

        dlg_pick = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=16, top=6, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=12, top=2),
            title=ft.Column(
                spacing=2,
                controls=[
                    ft.Text("¿Qué deseas emitir?", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                    ft.Text("Suite Tributaria TFHKA · SNAT/2024/000102", size=10, color=COLOR_TEXT_MUTED),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal(390),
                content=ft.Column(
                    spacing=8,
                    scroll=ft.ScrollMode.AUTO,
                    controls=opciones_nuevo,
                ),
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_pick)),
            ],
        )
        abrir_dialogo(page, dlg_pick)

    # =========================================================================
    # SUB-PESTAÑA 0: DOCUMENTOS UNIFICADOS (FACTURAS TFHKA + NOTAS DE ENTREGA)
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
                ft.dropdown.Option("FACTURA", "Facturas TFHKA"),
                ft.dropdown.Option("NOTA_ENTREGA", "Notas Entrega"),
                ft.dropdown.Option("NOTA_CREDITO", "Notas Crédito"),
                ft.dropdown.Option("NOTA_DEBITO", "Notas Débito"),
                ft.dropdown.Option("GUIA_DESPACHO", "Guías Despacho"),
                ft.dropdown.Option("RETENCION_IVA", "Retención IVA"),
                ft.dropdown.Option("RETENCION_ISLR", "Retención ISLR"),
                ft.dropdown.Option("DUDOSA", "Dudosas TFHKA"),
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
        lista_docs = ft.Column(spacing=10)

        _TFHKA_ESTADO_BADGE = {
            "issued": ("EMITIDA", COLOR_INCOME),
            "annulled": ("ANULADO", COLOR_EXPENSE),
            "rejected": ("RECHAZADA", COLOR_EXPENSE),
            "doubtful": ("DUDOSA", COLOR_WARN),
            "sending": ("ENVIANDO", COLOR_ACCENT),
            "draft": ("BORRADOR", COLOR_TEXT_MUTED),
        }
        _TFHKA_TIPO_LABEL = {
            "01": "FACTURA DIGITAL",
            "02": "NOTA DE CRÉDITO",
            "03": "NOTA DE DÉBITO",
            "04": "GUÍA DE DESPACHO",
            "05": "RETENCIÓN IVA",
            "06": "RETENCIÓN ISLR",
        }
        _TFHKA_STATUS_ICON = {
            "issued": ft.Icons.VERIFIED_ROUNDED,
            "annulled": ft.Icons.CANCEL_OUTLINED,
            "doubtful": ft.Icons.HOURGLASS_TOP_ROUNDED,
            "rejected": ft.Icons.ERROR_OUTLINE_ROUNDED,
            "sending": ft.Icons.CLOUD_SYNC_ROUNDED,
        }

        lbl_alerta_num_docs = ft.Text("", size=10, weight=ft.FontWeight.BOLD, color=COLOR_WARN, expand=True)
        banner_alerta_num = ft.Container(
            visible=False,
            bgcolor=ft.Colors.with_opacity(0.10, COLOR_WARN),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_WARN)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            content=ft.Row(
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=16, color=COLOR_WARN),
                    lbl_alerta_num_docs,
                ],
            ),
        )

        def _render_card_tfhka(d: dict[str, Any]) -> ft.Control:
            st = str(d.get("status") or "draft").lower()
            b_txt, b_col = _TFHKA_ESTADO_BADGE.get(st, (st.upper(), COLOR_TEXT_MUTED))
            st_ico = _TFHKA_STATUS_ICON.get(st, ft.Icons.DESCRIPTION_OUTLINED)
            dt_code = str(d.get("doc_type") or "01")
            dt_lbl = _TFHKA_TIPO_LABEL.get(dt_code, "DOC TFHKA")
            igtf_val = Decimal(str(d.get("igtf_total") or "0"))
            pay_st = str(d.get("payment_status") or "PENDIENTE").upper()
            bal_val = Decimal(str(d.get("balance_due_bs") if d.get("balance_due_bs") is not None else d.get("grand_total") or "0"))
            mostrar_cobro = (st == "issued" and dt_code in ("01", "03"))

            badges_row: list[ft.Control] = [_badge(b_txt, b_col)]
            if mostrar_cobro:
                badges_row.append(_badge(pay_st, _color_estado_cobro(pay_st)))

            extra_controls: list[ft.Control] = []
            if mostrar_cobro:
                extra_controls.append(
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=8,
                        controls=[
                            ft.Text(
                                "Saldo pendiente:" if bal_val > Decimal("0") else "Saldo:",
                                size=10,
                                color=COLOR_TEXT_MUTED,
                            ),
                            ft.Text(
                                f"Bs. {_fmt_num(bal_val)}",
                                size=11,
                                weight=ft.FontWeight.W_600,
                                color=COLOR_WARN if bal_val > Decimal("0") else COLOR_INCOME,
                            ),
                        ],
                    )
                )
            if st == "doubtful":
                extra_controls.append(
                    ft.Container(
                        margin=ft.Margin.only(top=4),
                        content=ft.FilledButton(
                            content=ft.Row(
                                alignment=ft.MainAxisAlignment.CENTER,
                                spacing=6,
                                controls=[
                                    ft.Icon(ft.Icons.FACT_CHECK_ROUNDED, size=14, color=COLOR_ON_ACCENT),
                                    ft.Text("Verificar estado en TFHKA", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                                ],
                            ),
                            height=34,
                            style=ft.ButtonStyle(
                                bgcolor=COLOR_WARN,
                                color=COLOR_ON_ACCENT,
                                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(10)),
                            ),
                            on_click=lambda _ev, item=d: modales_tfhka["abrir_detalle_tfhka"](
                                item, on_refrescar=lambda: (invalidar_cache_facturacion(solo_datos=True), page.run_task(cargar_docs, forzar=True))
                            ),
                        ),
                    )
                )

            _pagos_card = d.get("payments_json") or []
            _badge_pago_ctrl: ft.Control | None = None
            if isinstance(_pagos_card, list) and _pagos_card and dt_code in ("01", "03"):
                _cods_c = {str(p.get("method_code") or "") for p in _pagos_card if isinstance(p, dict)}
                _t_bs = any(c in ("01", "02", "03", "04", "05", "06", "08") for c in _cods_c)
                _t_ef_d = "09" in _cods_c
                _t_dg_d = any(c in ("10", "11") for c in _cods_c)
                _div_sum = sum(
                    (
                        Decimal(str(p.get("amount") or "0"))
                        for p in _pagos_card
                        if isinstance(p, dict) and str(p.get("currency") or "").upper() in ("USD", "EUR")
                    ),
                    Decimal("0.00"),
                )
                _div_curr = next(
                    (
                        str(p.get("currency") or "USD").upper()
                        for p in _pagos_card
                        if isinstance(p, dict) and str(p.get("currency") or "").upper() in ("USD", "EUR")
                    ),
                    "USD",
                )
                _div_pref = "€" if _div_curr == "EUR" else "$"
                _div_tag = f" · {_div_pref}{_fmt_num(_div_sum)}" if _div_sum > Decimal("0") else ""
                if _t_bs and (_t_ef_d or _t_dg_d):
                    _badge_pago_ctrl = _badge(f"Mixto{_div_tag} + Bs.", COLOR_WARN)
                elif _t_ef_d:
                    _badge_pago_ctrl = _badge(f"Efectivo Divisa{_div_tag}", COLOR_WARN)
                elif _t_dg_d:
                    _badge_pago_ctrl = _badge(f"Divisa Digital{_div_tag}", COLOR_ACCENT)
                elif "08" in _cods_c:
                    _badge_pago_ctrl = _badge("Efectivo Bs.", COLOR_INCOME)
                else:
                    _badge_pago_ctrl = _badge("Bolívares", COLOR_INCOME)

            _chips_fila_inf: list[ft.Control] = []
            if _badge_pago_ctrl is not None:
                _chips_fila_inf.append(_badge_pago_ctrl)
            if igtf_val > Decimal("0"):
                _chips_fila_inf.append(_badge(f"IGTF Bs. {_fmt_num(igtf_val)}", COLOR_WARN))

            return ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(13),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(
                    1,
                    COLOR_WARN if st == "doubtful" else ft.Colors.with_opacity(0.24, b_col),
                ),
                ink=True,
                on_click=lambda _ev, item=d: modales_tfhka["abrir_detalle_tfhka"](
                    item, on_refrescar=lambda: (invalidar_cache_facturacion(solo_datos=True), page.run_task(cargar_docs, forzar=True))
                ),
                content=ft.Column(
                    spacing=6,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=8,
                            controls=[
                                ft.Container(
                                    width=30,
                                    height=30,
                                    border_radius=ft.BorderRadius.all(9),
                                    bgcolor=ft.Colors.with_opacity(0.14, b_col),
                                    alignment=ft.Alignment(0, 0),
                                    content=ft.Icon(st_ico, size=16, color=b_col),
                                ),
                                ft.Column(
                                    expand=True,
                                    spacing=1,
                                    controls=[
                                        ft.Text(
                                            f"{dt_lbl} #{d.get('internal_number')}",
                                            size=12,
                                            weight=ft.FontWeight.BOLD,
                                            color=ft.Colors.WHITE,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                        ft.Text(
                                            f"Control TFHKA: {d.get('control_number') or 'Pendiente'}",
                                            size=10,
                                            color=COLOR_INCOME if d.get("control_number") else COLOR_TEXT_MUTED,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                    ],
                                ),
                                ft.Column(
                                    horizontal_alignment=ft.CrossAxisAlignment.END,
                                    spacing=3,
                                    controls=badges_row,
                                ),
                            ],
                        ),
                        ft.Text(
                            f"{d.get('customer_name')} · {d.get('customer_rif')}",
                            size=11,
                            color=COLOR_TEXT_MUTED,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Divider(height=4, color=COLOR_BORDER_SUBTLE),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=6,
                            controls=[
                                ft.Text(
                                    f"Total: Bs. {_fmt_num(d.get('grand_total'))}",
                                    size=12,
                                    weight=ft.FontWeight.BOLD,
                                    color=COLOR_ACCENT,
                                    expand=True,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    _fmt_fecha_emision(d.get("issued_at") or d.get("created_at")),
                                    size=10,
                                    color=COLOR_TEXT_MUTED,
                                    no_wrap=True,
                                ),
                            ],
                        ),
                        *(
                            [
                                ft.Row(
                                    spacing=6,
                                    wrap=True,
                                    controls=_chips_fila_inf,
                                )
                            ]
                            if _chips_fila_inf
                            else []
                        ),
                        *extra_controls,
                    ],
                ),
            )

        def _render_card_ne(d: dict[str, Any]) -> ft.Control:
            mon_doc = str(d.get("moneda_base") or "USD").upper()
            simb_doc = "€" if mon_doc == "EUR" else "$"
            info_p_card = extraer_pago_y_obs_ne(d)
            saldo_doc = float(d.get("saldo_pendiente_bs") or 0)
            es_facturada = bool(d.get("facturada_tfhka"))
            fac_num = d.get("factura_tfhka_numero")
            fac_ctrl = str(d.get("factura_tfhka_control") or "").strip()
            col_ne = COLOR_ACCENT if es_facturada else COLOR_WARN
            col_chip_p = (
                COLOR_INCOME if info_p_card["modo"] == "BOLIVARES"
                else (COLOR_WARN if info_p_card["modo"] in ("DIVISA_EFECTIVO", "MIXTO") else COLOR_ACCENT)
            )
            chip_pago_ne = (
                [_badge(info_p_card["etiqueta_corta"], col_chip_p)]
                if info_p_card["modo"]
                else []
            )
            subtitulo_ne = (
                f"Facturada → TFHKA #{fac_num}" if (es_facturada and fac_num) else (
                    "Facturada en TFHKA" if es_facturada else "Nota de Entrega · Operativa"
                )
            )
            badge_estado_ne = (
                _badge("FACTURADA", COLOR_ACCENT)
                if es_facturada
                else _badge(str(d.get("estado_cobro", "")), _color_estado_cobro(d.get("estado_cobro", "")))
            )
            fila_inferior_ne = (
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=8,
                    controls=[
                        ft.Text(
                            "Factura generada:",
                            size=10,
                            color=COLOR_TEXT_MUTED,
                        ),
                        ft.Text(
                            f"FAC #{fac_num or ''} · Ctrl {fac_ctrl or 'OK'}",
                            size=11,
                            weight=ft.FontWeight.W_600,
                            color=COLOR_ACCENT,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                )
                if es_facturada
                else ft.Row(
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
                            f"Bs. {_fmt_num(info_p_card['saldo_bs'])} · US$ {_fmt_num(info_p_card['saldo_div'])}",
                            size=11,
                            weight=ft.FontWeight.W_600,
                            color=COLOR_WARN if saldo_doc > 0 else COLOR_INCOME,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                )
            )
            return ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(13),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(
                    1,
                    ft.Colors.with_opacity(0.45, COLOR_ACCENT) if es_facturada else COLOR_BORDER_SUBTLE,
                ),
                ink=True,
                on_click=lambda _e, doc_item=d: abrir_detalle_documento(
                    doc_item, on_refrescar=lambda: (invalidar_cache_facturacion(solo_datos=True), page.run_task(cargar_docs, forzar=True))
                ),
                content=ft.Column(
                    spacing=6,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=8,
                            controls=[
                                ft.Container(
                                    width=30,
                                    height=30,
                                    border_radius=ft.BorderRadius.all(9),
                                    bgcolor=ft.Colors.with_opacity(0.14, col_ne),
                                    alignment=ft.Alignment(0, 0),
                                    content=ft.Icon(
                                        ft.Icons.TASK_ALT_ROUNDED if es_facturada else ft.Icons.LOCAL_SHIPPING_ROUNDED,
                                        size=16,
                                        color=col_ne,
                                    ),
                                ),
                                ft.Column(
                                    expand=True,
                                    spacing=1,
                                    controls=[
                                        ft.Text(
                                            d.get("numero_documento") or "NOTA DE ENTREGA",
                                            size=12,
                                            weight=ft.FontWeight.BOLD,
                                            color=ft.Colors.WHITE,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                        ft.Text(
                                            subtitulo_ne,
                                            size=10,
                                            color=col_ne,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                    ],
                                ),
                                badge_estado_ne,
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
                        *(
                            [ft.Row(spacing=6, wrap=True, controls=chip_pago_ne)]
                            if chip_pago_ne
                            else []
                        ),
                        fila_inferior_ne,
                    ],
                ),
            )

        def _renderizar_feed_docs(feed: list[tuple[str, str, dict[str, Any]]]):
            lista_docs.controls.clear()
            estado_ui["docs_cache"] = [item[2] for item in feed]
            if not feed:
                lista_docs.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE,
                        border_radius=ft.BorderRadius.all(14),
                        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                        padding=ft.Padding.symmetric(vertical=28, horizontal=16),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Column(
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=6,
                            controls=[
                                ft.Icon(ft.Icons.RECEIPT_LONG_OUTLINED, size=28, color=COLOR_TEXT_MUTED),
                                ft.Text("No hay documentos para los filtros seleccionados.", size=12, color=COLOR_TEXT_MUTED),
                            ],
                        ),
                    )
                )
            else:
                for _ts, origen, item in feed:
                    if origen == "tfhka":
                        lista_docs.controls.append(_render_card_tfhka(item))
                    else:
                        lista_docs.controls.append(_render_card_ne(item))
            _safe_update(lista_docs)

        async def cargar_docs(_e=None, *, forzar: bool = False):
            _asegurar_clave_cache(SessionManager.obtener_codigo_negocio())
            tipo_q = dd_filtro_tipo.value or "TODOS"
            cobro_q = None if dd_filtro_cobro.value == "TODOS" else dd_filtro_cobro.value
            es_filtro_default = (tipo_q == "TODOS" and cobro_q is None)
            ahora = time.monotonic()

            # Aplicar config TFHKA cacheada en memoria (evita 1 consulta por visita)
            cfg_tf_cache = _CACHE_FACTURACION["config_tfhka"]
            cfg_tf_vigente = bool(
                cfg_tf_cache is not None and (ahora - _CACHE_FACTURACION["config_tfhka_ts"] < _TTL_CONFIG_SEG)
            )
            if cfg_tf_vigente:
                modales_tfhka["tfhka_state"]["config"] = dict(cfg_tf_cache)

            # Si tenemos listado reciente en caché (<30s) y no se pidió refresco manual, render instantáneo (0 consultas BD)
            if (
                not forzar
                and es_filtro_default
                and _CACHE_FACTURACION["docs_feed"] is not None
                and (ahora - _CACHE_FACTURACION["docs_ts"] < _TTL_LISTAS_SEG)
            ):
                if _CACHE_FACTURACION["docs_tfhka"] is not None:
                    modales_tfhka["tfhka_state"]["docs"] = list(_CACHE_FACTURACION["docs_tfhka"])
                _renderizar_feed_docs(list(_CACHE_FACTURACION["docs_feed"]))
                return

            lista_docs.controls = [
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=24),
                    alignment=ft.Alignment(0, 0),
                    content=ft.ProgressRing(width=24, height=24, color=COLOR_ACCENT),
                )
            ]
            _safe_update(lista_docs)
            await _asegurar_negocio_una_vez()

            pedir_tfhka = tipo_q in (
                "TODOS",
                "FACTURA",
                "NOTA_CREDITO",
                "NOTA_DEBITO",
                "GUIA_DESPACHO",
                "RETENCION_IVA",
                "RETENCION_ISLR",
                "DUDOSA",
            )
            pedir_ne = tipo_q in ("TODOS", "NOTA_ENTREGA")
            pedir_cfg_tfhka = (not cfg_tf_vigente) or forzar
            pedir_num_check = es_admin and pedir_cfg_tfhka

            res_tfhka: dict[str, Any] = {"ok": True, "data": []}
            res_ne: dict[str, Any] = {"ok": True, "data": []}
            res_cfg: dict[str, Any] | None = None
            res_num: dict[str, Any] | None = None

            # Ejecutar TODAS las consultas necesarias en UNA sola ronda paralela
            tareas: list[Any] = []
            etiquetas: list[str] = []
            if pedir_cfg_tfhka:
                tareas.append(asyncio.to_thread(fiscal_service.obtener_config_tfhka))
                etiquetas.append("cfg")
            if pedir_num_check:
                tareas.append(asyncio.to_thread(fiscal_service.listar_numeraciones_tfhka))
                etiquetas.append("num")
            if pedir_tfhka:
                st_q = "doubtful" if tipo_q == "DUDOSA" else None
                _map_dt = {
                    "FACTURA": "01",
                    "NOTA_CREDITO": "02",
                    "NOTA_DEBITO": "03",
                    "GUIA_DESPACHO": "04",
                    "RETENCION_IVA": "05",
                    "RETENCION_ISLR": "06",
                }
                dt_q = _map_dt.get(tipo_q)
                pay_q = None if tipo_q in ("DUDOSA", "NOTA_CREDITO", "GUIA_DESPACHO", "RETENCION_IVA", "RETENCION_ISLR") else cobro_q
                tareas.append(
                    asyncio.to_thread(
                        fiscal_service.listar_documentos_tfhka,
                        status=st_q,
                        doc_type=dt_q,
                        payment_status=pay_q,
                        limit=40,
                        offset=0,
                    )
                )
                etiquetas.append("tfhka")
            if pedir_ne:
                tareas.append(
                    asyncio.to_thread(
                        api_fact.listar_documentos,
                        tipo_documento="NOTA_ENTREGA",
                        estado_cobro=cobro_q,
                        limit=40,
                    )
                )
                etiquetas.append("ne")

            resultados = await asyncio.gather(*tareas) if tareas else []
            for tag, res_item in zip(etiquetas, resultados):
                if tag == "cfg":
                    res_cfg = res_item
                elif tag == "num":
                    res_num = res_item
                elif tag == "tfhka":
                    res_tfhka = res_item
                elif tag == "ne":
                    res_ne = res_item

            if res_num and res_num.get("ok") and isinstance(res_num.get("data"), dict):
                dn = res_num["data"]
                alerta_baja = bool(dn.get("low_threshold_alert"))
                banner_alerta_num.visible = alerta_baja
                if alerta_baja:
                    lbl_alerta_num_docs.value = (
                        f"Quedan {dn.get('min_remaining', 0)} números de control disponibles en TFHKA. "
                        "Asigne un nuevo rango en Negocio → Imprenta Digital."
                    )
                _safe_update(banner_alerta_num)

            if res_cfg and res_cfg.get("ok") and isinstance(res_cfg.get("data"), dict):
                modales_tfhka["tfhka_state"]["config"] = res_cfg["data"]
                _CACHE_FACTURACION["config_tfhka"] = dict(res_cfg["data"])
                _CACHE_FACTURACION["config_tfhka_ts"] = time.monotonic()

            lista_docs.controls.clear()

            ninguno_ok = (pedir_tfhka and not res_tfhka.get("ok")) and (not pedir_ne or not res_ne.get("ok"))
            solo_ne_err = (not pedir_tfhka) and pedir_ne and not res_ne.get("ok")
            if ninguno_ok or solo_ne_err:
                res_err = res_tfhka if (pedir_tfhka and not res_tfhka.get("ok")) else res_ne
                err_code = str(res_err.get("error_code") or "")
                err_status = int(res_err.get("status_code") or 0)
                es_err_auth = err_status == 401 or err_code in (
                    "JWT_REQUIRED",
                    "TOKEN_INVALID",
                    "TOKEN_EXPIRED",
                    "SESSION_REVOKED",
                    "ACCOUNT_SUSPENDED",
                )
                if es_err_auth:
                    titulo_err = "Sesión sin autenticar (JWT requerido)"
                    err_txt = (
                        "Esta sesión fue abierta antes de activar JWT. "
                        "Cierra sesión (icono arriba a la derecha) y vuelve a entrar para obtener tu token seguro."
                    )
                else:
                    titulo_err = "Servidor de facturación no disponible"
                    err_txt = res_tfhka.get("error") or res_ne.get("error") or "Error consultando documentos"
                lista_docs.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE,
                        padding=ft.Padding.all(14),
                        border_radius=ft.BorderRadius.all(12),
                        border=ft.Border.all(1, COLOR_EXPENSE),
                        content=ft.Column(
                            spacing=6,
                            controls=[
                                ft.Text(titulo_err, size=13, weight=ft.FontWeight.BOLD, color=COLOR_EXPENSE),
                                ft.Text(str(err_txt), size=11, color=COLOR_TEXT_MUTED),
                                ft.OutlinedButton("Reintentar", icon=ft.Icons.REFRESH, on_click=lambda _: page.run_task(cargar_docs, forzar=True)),
                            ],
                        ),
                    )
                )
                _safe_update(lista_docs)
                return

            feed: list[tuple[str, str, dict[str, Any]]] = []
            tfhka_docs: list[dict[str, Any]] = []
            if pedir_tfhka and res_tfhka.get("ok"):
                tfhka_docs = res_tfhka.get("data") or []
                modales_tfhka["tfhka_state"]["docs"] = tfhka_docs
                for d in tfhka_docs:
                    ts = str(d.get("issued_at") or d.get("created_at") or "")
                    feed.append((ts, "tfhka", d))
            if pedir_ne and res_ne.get("ok"):
                for d in (res_ne.get("data") or []):
                    ts = str(d.get("emitido_en") or d.get("creado_en") or "")
                    feed.append((ts, "ne", d))

            feed.sort(key=lambda x: x[0], reverse=True)
            if es_filtro_default:
                _CACHE_FACTURACION["docs_feed"] = list(feed)
                _CACHE_FACTURACION["docs_tfhka"] = list(tfhka_docs)
                _CACHE_FACTURACION["docs_ts"] = time.monotonic()

            _renderizar_feed_docs(feed)
            if pedir_tfhka and len(tfhka_docs) >= 40:
                offset_state = {"val": len(tfhka_docs)}

                async def _cargar_mas_tfhka(_ev):
                    st_q = "doubtful" if tipo_q == "DUDOSA" else None
                    _map_dt = {
                        "FACTURA": "01",
                        "NOTA_CREDITO": "02",
                        "NOTA_DEBITO": "03",
                        "GUIA_DESPACHO": "04",
                        "RETENCION_IVA": "05",
                        "RETENCION_ISLR": "06",
                    }
                    dt_q = _map_dt.get(tipo_q)
                    pay_q = None if tipo_q in ("DUDOSA", "NOTA_CREDITO", "GUIA_DESPACHO", "RETENCION_IVA", "RETENCION_ISLR") else cobro_q
                    res_more = await asyncio.to_thread(
                        fiscal_service.listar_documentos_tfhka,
                        status=st_q,
                        doc_type=dt_q,
                        payment_status=pay_q,
                        limit=40,
                        offset=offset_state["val"],
                    )
                    mas = (res_more.get("data") or []) if res_more.get("ok") else []
                    if not mas:
                        mostrar_snackbar(page, "No hay más documentos fiscales por cargar.", es_exito=True)
                        return
                    offset_state["val"] += len(mas)
                    for d_extra in mas:
                        lista_docs.controls.insert(-1, _render_card_tfhka(d_extra))
                    _safe_update(lista_docs)

                lista_docs.controls.append(
                    ft.Container(
                        alignment=ft.Alignment(0, 0),
                        padding=ft.Padding.symmetric(vertical=6),
                        content=ft.OutlinedButton(
                            "Cargar más documentos",
                            icon=ft.Icons.EXPAND_MORE_ROUNDED,
                            on_click=lambda _ev: page.run_task(_cargar_mas_tfhka, _ev),
                        ),
                    )
                )
                _safe_update(lista_docs)

        dd_filtro_tipo.on_select = lambda _: page.run_task(cargar_docs, forzar=True)
        dd_filtro_cobro.on_select = lambda _: page.run_task(cargar_docs, forzar=True)

        def _recargar_docs_forzado():
            invalidar_cache_facturacion(solo_datos=True)
            page.run_task(cargar_docs, forzar=True)

        vista = ft.ListView(
            expand=True,
            spacing=10,
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=8,
                    controls=[
                        ft.Column(
                            expand=True,
                            spacing=1,
                            controls=[
                                ft.Text(
                                    "Documentos Emitidos",
                                    size=14,
                                    weight=ft.FontWeight.BOLD,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    "TFHKA Digital + Notas de Entrega",
                                    size=10,
                                    color=COLOR_TEXT_MUTED,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                        ),
                        ft.Row(
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                *(
                                    [
                                        ft.Container(
                                            width=34,
                                            height=34,
                                            border_radius=ft.BorderRadius.all(10),
                                            bgcolor=COLOR_SURFACE_HIGH,
                                            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
                                            alignment=ft.Alignment(0, 0),
                                            ink=True,
                                            tooltip="Reportes Fiscales SENIAT",
                                            on_click=lambda _: modales_tfhka["abrir_modal_reportes_fiscales"](),
                                            content=ft.Icon(ft.Icons.SUMMARIZE_ROUNDED, size=18, color=COLOR_ACCENT),
                                        )
                                    ]
                                    if es_admin
                                    else []
                                ),
                                ft.Container(
                                    width=34,
                                    height=34,
                                    border_radius=ft.BorderRadius.all(10),
                                    bgcolor=COLOR_SURFACE_HIGH,
                                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                                    alignment=ft.Alignment(0, 0),
                                    ink=True,
                                    tooltip="Actualizar documentos",
                                    on_click=lambda _: page.run_task(cargar_docs, forzar=True),
                                    content=ft.Icon(ft.Icons.REFRESH_ROUNDED, size=18, color=COLOR_TEXT_MUTED),
                                ),
                                ft.FilledButton(
                                    content=ft.Row(
                                        spacing=4,
                                        tight=True,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        controls=[
                                            ft.Icon(ft.Icons.ADD_ROUNDED, size=16, color=COLOR_ON_ACCENT),
                                            ft.Text("Nuevo", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT, no_wrap=True),
                                        ],
                                    ),
                                    height=34,
                                    style=ft.ButtonStyle(
                                        bgcolor=COLOR_ACCENT,
                                        color=COLOR_ON_ACCENT,
                                        padding=ft.Padding.symmetric(horizontal=12, vertical=0),
                                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(11)),
                                    ),
                                    on_click=lambda _: abrir_modal_elegir_nuevo_doc(
                                        on_emitido=_recargar_docs_forzado
                                    ),
                                ),
                            ],
                        ),
                    ],
                ),
                banner_alerta_num,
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
            btn_convertir.content = f"Facturar Seleccionadas ({cant})"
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
            notas_sel = list(estado_ui["ne_seleccionadas"].values())
            tasa_usd, tasa_eur = obtener_tasas_bcv_cache()
            es_ne_eur = any(str(n.get("moneda_base") or "").upper() == "EUR" for n in notas_sel)
            tasa_def = (tasa_eur if tasa_eur > 0 else 60.00) if es_ne_eur else (tasa_usd if tasa_usd > 0 else 56.50)
            ref_tasa_inicial = "BCV_EUR" if es_ne_eur else "BCV_USD"
            padding_campo = ft.Padding.symmetric(horizontal=12, vertical=10)
            sending_lock_conv = {"active": False}

            # Detectar estado SPE, abonos previos (y si hubo divisas) e ítems EXENTO en las NE seleccionadas
            cfg_tfhka_act = modales_tfhka["tfhka_state"].get("config") or {}
            es_spe_act = bool(cfg_tfhka_act.get("is_spe", False))
            total_abonos_prev_bs = sum(
                (Decimal(str(n.get("monto_pagado_bs") or "0.00")) for n in notas_sel),
                Decimal("0.00"),
            ).quantize(_Q2, rounding=ROUND_HALF_UP)
            total_divisa_prev_usd = sum(
                (Decimal(str(n.get("pagado_divisa_usd") or "0.00")) for n in notas_sel),
                Decimal("0.00"),
            ).quantize(_Q2, rounding=ROUND_HALF_UP)
            total_ves_prev_bs = sum(
                (Decimal(str(n.get("pagado_ves_bs") or "0.00")) for n in notas_sel),
                Decimal("0.00"),
            ).quantize(_Q2, rounding=ROUND_HALF_UP)

            tiene_items_exentos = False
            for n in notas_sel:
                for it in (n.get("items") or []):
                    if str(it.get("tipo_iva") or "GENERAL").upper() == "EXENTO":
                        tiene_items_exentos = True
                        break

            # Forma de pago inicial inteligente según abonos previos en divisas
            if total_divisa_prev_usd > Decimal("0.00") and total_ves_prev_bs > Decimal("0.00"):
                pago_inicial_modo = "MIXTO"
            elif total_divisa_prev_usd > Decimal("0.00"):
                pago_inicial_modo = "USD"
            else:
                pago_inicial_modo = "VES"

            lbl_conv_base = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
            lbl_conv_iva = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY)
            lbl_conv_igtf = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.W_600, color=COLOR_WARN)
            lbl_conv_total = ft.Text("Bs. 0,00", size=14, weight=ft.FontWeight.W_800, color=COLOR_ACCENT)
            lbl_conv_usd = ft.Text("US$ 0,00", size=10, color=COLOR_TEXT_MUTED)
            lbl_conv_saldo = ft.Text("Bs. 0,00", size=11, weight=ft.FontWeight.BOLD, color=COLOR_INCOME)

            _LABELS_PAGO_CONV = {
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
            dd_conv_bs = ft.Dropdown(
                label="Instrumento en Bolívares",
                value="02",
                border=borde_campo,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                visible=(pago_inicial_modo in ("VES", "MIXTO")),
                options=[
                    ft.dropdown.Option("02", "Pago Móvil"),
                    ft.dropdown.Option("05", "Transferencia Bancaria"),
                    ft.dropdown.Option("03", "Punto de Venta (Débito)"),
                    ft.dropdown.Option("04", "Tarjeta de Crédito"),
                    ft.dropdown.Option("08", "Efectivo Bolívares"),
                    ft.dropdown.Option("01", "Depósito en Cuenta"),
                ],
            )
            dd_conv_div = ft.Dropdown(
                label="Instrumento en Divisas",
                value="09",
                border=borde_campo,
                bgcolor=COLOR_SURFACE_HIGH,
                text_size=12,
                visible=(pago_inicial_modo in ("USD", "MIXTO")),
                options=[
                    ft.dropdown.Option("09", "Efectivo Divisa"),
                    ft.dropdown.Option("10", "Zelle / Transferencia Divisa"),
                    ft.dropdown.Option("11", "Pago Electrónico Divisa"),
                ],
            )
            ico_pago_conv = ft.Icon(ft.Icons.ACCOUNT_BALANCE_ROUNDED, size=16, color=COLOR_INCOME)
            lbl_pago_conv_tit = ft.Text("Pago en Bolívares · Exento de IGTF (0%)", size=11, weight=ft.FontWeight.BOLD, color=COLOR_INCOME, max_lines=2)
            lbl_pago_conv_det = ft.Text("", size=10, color=COLOR_TEXT_MUTED, max_lines=2)
            banner_pago_conv = ft.Container(
                bgcolor=ft.Colors.with_opacity(0.09, COLOR_INCOME),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.45, COLOR_INCOME)),
                border_radius=ft.BorderRadius.all(10),
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                content=ft.Row(
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ico_pago_conv,
                        ft.Column(expand=True, spacing=2, controls=[lbl_pago_conv_tit, lbl_pago_conv_det]),
                    ],
                ),
            )

            sw_transferir = ft.Switch(value=True, active_color=COLOR_ACCENT)
            sw_forzar_iva_16 = ft.Switch(value=False, active_color=COLOR_WARN)

            def _construir_items_preview_conv(tasa_dec: Decimal) -> list[dict[str, Any]]:
                iva_map_p = {"GENERAL": "G", "REDUCIDA": "R", "ADICIONAL": "A", "EXENTO": "E"}
                out: list[dict[str, Any]] = []
                for n in notas_sel:
                    mon_ne = str(n.get("moneda_base") or "USD").upper()
                    for it in (n.get("items") or []):
                        qty = Decimal(str(it.get("cantidad") or "1"))
                        if mon_ne in ("USD", "EUR"):
                            pu_bs = (
                                Decimal(str(it.get("precio_unitario_divisa") or "0")) * tasa_dec
                            ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                            desc_pct = Decimal(str(it.get("descuento_pct") or "0"))
                            desc_bs = (
                                (qty * pu_bs).quantize(_Q2, rounding=ROUND_HALF_UP) * desc_pct / _CIEN
                            ).quantize(_Q2, rounding=ROUND_HALF_UP)
                        else:
                            pu_bs = Decimal(str(it.get("precio_unitario_bs") or "0"))
                            desc_bs = Decimal(str(it.get("descuento_bs") or "0")).quantize(_Q2, rounding=ROUND_HALF_UP)
                        raw_iva = str(it.get("tipo_iva") or "GENERAL").upper()
                        t_code = "G" if (sw_forzar_iva_16.value and raw_iva == "EXENTO") else iva_map_p.get(raw_iva, "G")
                        out.append({
                            "quantity": str(qty),
                            "unit_price": str(pu_bs),
                            "discount": str(desc_bs),
                            "tax_code": t_code,
                        })
                return out

            def _construir_pagos_conv(tasa_dec: Decimal, total_con_iva: Decimal) -> list[dict[str, Any]]:
                modo_p = seg_pago_conv.value or "VES"
                cod_bs_c = dd_conv_bs.value or "02"
                desc_bs_c = _LABELS_PAGO_CONV.get(cod_bs_c, "Pago Movil")
                cod_div_c = dd_conv_div.value or "09"
                desc_div_c = _LABELS_PAGO_CONV.get(cod_div_c, "Efectivo Divisa")
                if total_con_iva <= Decimal("0") or tasa_dec <= Decimal("0"):
                    return []
                if modo_p == "VES":
                    return [{
                        "method_code": cod_bs_c,
                        "description": desc_bs_c,
                        "currency": "VES",
                        "amount": f"{total_con_iva:.2f}",
                    }]
                if modo_p == "USD":
                    igtf_est = (
                        (total_con_iva * Decimal("0.03")).quantize(_Q2, rounding=ROUND_HALF_UP)
                        if es_spe_act
                        else Decimal("0.00")
                    )
                    total_pagar = (total_con_iva + igtf_est).quantize(_Q2, rounding=ROUND_HALF_UP)
                    usd_amt = (total_pagar / tasa_dec).quantize(_Q2, rounding=ROUND_HALF_UP)
                    return [{
                        "method_code": cod_div_c,
                        "description": desc_div_c,
                        "currency": "USD",
                        "amount": f"{usd_amt:.2f}",
                        "exchange_rate": f"{tasa_dec:.4f}",
                    }]
                # MIXTO: porción en USD + remanente en VES (incluyendo IGTF 3% sobre la porción USD si SPE)
                usd_mix = parsear_monto_ve(txt_usd_mixto.value)
                if usd_mix <= Decimal("0.00"):
                    return [{
                        "method_code": cod_bs_c,
                        "description": desc_bs_c,
                        "currency": "VES",
                        "amount": f"{total_con_iva:.2f}",
                    }]
                usd_bs = (usd_mix * tasa_dec).quantize(_Q2, rounding=ROUND_HALF_UP)
                base_igtf = min(usd_bs, total_con_iva)
                igtf_est = (
                    (base_igtf * Decimal("0.03")).quantize(_Q2, rounding=ROUND_HALF_UP)
                    if es_spe_act
                    else Decimal("0.00")
                )
                total_pagar = (total_con_iva + igtf_est).quantize(_Q2, rounding=ROUND_HALF_UP)
                usd_max = (total_pagar / tasa_dec).quantize(_Q2, rounding=ROUND_HALF_UP)
                usd_efectivo = min(usd_mix, usd_max)
                usd_bs_ef = (usd_efectivo * tasa_dec).quantize(_Q2, rounding=ROUND_HALF_UP)
                pagos_m: list[dict[str, Any]] = [{
                    "method_code": cod_div_c,
                    "description": desc_div_c,
                    "currency": "USD",
                    "amount": f"{usd_efectivo:.2f}",
                    "exchange_rate": f"{tasa_dec:.4f}",
                }]
                bs_rest = max(Decimal("0.00"), (total_pagar - usd_bs_ef).quantize(_Q2, rounding=ROUND_HALF_UP))
                if bs_rest > Decimal("0.00"):
                    pagos_m.append({
                        "method_code": cod_bs_c,
                        "description": desc_bs_c,
                        "currency": "VES",
                        "amount": f"{bs_rest:.2f}",
                    })
                return pagos_m

            def _refrescar_preview_conv(_v=None):
                modo_c = seg_pago_conv.value or "VES"
                dd_conv_bs.visible = modo_c in ("VES", "MIXTO")
                dd_conv_div.visible = modo_c in ("USD", "MIXTO")
                box_usd_mixto.visible = (modo_c == "MIXTO")
                t_dec = parsear_monto_ve(txt_tasa_conv.value)
                if t_dec <= Decimal("0"):
                    return
                items_p = _construir_items_preview_conv(t_dec)
                prev_base = fiscal_service.calcular_preview_tfhka(
                    items_p, bcv_rate=t_dec, currency="VES", is_spe=es_spe_act, doc_type="01", payments=[]
                )
                pagos_p = _construir_pagos_conv(t_dec, prev_base["total_con_iva"])
                prev = fiscal_service.calcular_preview_tfhka(
                    items_p, bcv_rate=t_dec, currency="VES", is_spe=es_spe_act, doc_type="01", payments=pagos_p
                )
                lbl_conv_base.value = f"Bs. {_fmt_num(prev['subtotal'])}"
                lbl_conv_iva.value = f"Bs. {_fmt_num(prev['iva_total'])}"
                if es_spe_act:
                    lbl_conv_igtf.value = f"Bs. {_fmt_num(prev['igtf_total'])}"
                else:
                    lbl_conv_igtf.value = "Bs. 0,00 (Ordinario)"
                lbl_conv_total.value = f"Bs. {_fmt_num(prev['grand_total'])}"
                lbl_conv_usd.value = f"≈ US$ {_fmt_num(prev['grand_total_usd'])}"

                cod_bs_n = dd_conv_bs.value or "02"
                cod_div_n = dd_conv_div.value or "09"
                igtf_c_tag = "Aplica IGTF 3% (SPE)" if es_spe_act else "Sin IGTF (Ordinario)"
                if modo_c == "VES":
                    if cod_bs_n == "08":
                        c_tit = "Pago en Efectivo Bolívares · Exento de IGTF (0%)"
                        c_ico = ft.Icons.PAYMENTS_ROUNDED
                    else:
                        c_tit = f"Pago en Bolívares ({_LABELS_PAGO_CONV.get(cod_bs_n, 'Banco')}) · Exento de IGTF (0%)"
                        c_ico = ft.Icons.ACCOUNT_BALANCE_ROUNDED
                    c_col = COLOR_INCOME
                elif modo_c == "USD":
                    if cod_div_n == "09":
                        c_tit = f"Pago en Efectivo Divisa · {igtf_c_tag}"
                        c_ico = ft.Icons.LOCAL_ATM_ROUNDED
                        c_col = COLOR_WARN
                    else:
                        c_tit = f"Pago en Divisa Digital ({_LABELS_PAGO_CONV.get(cod_div_n, 'Digital')}) · {igtf_c_tag}"
                        c_ico = ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED
                        c_col = COLOR_ACCENT
                else:
                    c_bs = "Efectivo Bs." if cod_bs_n == "08" else "Bolívares"
                    c_dv = "Efectivo Divisa" if cod_div_n == "09" else "Divisa Digital"
                    c_tit = f"Pago Mixto ({c_bs} + {c_dv}) · {'IGTF 3% sobre divisa' if es_spe_act else 'Sin IGTF'}"
                    c_ico = ft.Icons.CALL_SPLIT_ROUNDED
                    c_col = COLOR_WARN
                ico_pago_conv.icon = c_ico
                ico_pago_conv.color = c_col
                lbl_pago_conv_tit.value = c_tit
                lbl_pago_conv_tit.color = c_col
                banner_pago_conv.bgcolor = ft.Colors.with_opacity(0.09, c_col)
                banner_pago_conv.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, c_col))
                lbl_pago_conv_det.value = " · ".join(
                    f"{p['description']}: {p['currency']} {_fmt_num(p['amount'])}" for p in pagos_p
                )

                abono_heredado = total_abonos_prev_bs if sw_transferir.value else Decimal("0.00")
                saldo_res = max(Decimal("0.00"), (prev["grand_total"] - abono_heredado).quantize(_Q2, rounding=ROUND_HALF_UP))
                lbl_conv_saldo.value = f"Bs. {_fmt_num(saldo_res)}"
                lbl_conv_saldo.color = COLOR_INCOME if saldo_res <= Decimal("0.00") else COLOR_WARN

                for ctrl in (
                    dd_conv_bs,
                    dd_conv_div,
                    box_usd_mixto,
                    banner_pago_conv,
                    lbl_conv_base,
                    lbl_conv_iva,
                    lbl_conv_igtf,
                    lbl_conv_total,
                    lbl_conv_usd,
                    lbl_conv_saldo,
                ):
                    _safe_update(ctrl)

            txt_tasa_conv = vincular_mascara_moneda(
                ft.TextField(
                    label="Tasa BCV",
                    border=borde_campo,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=13,
                    content_padding=padding_campo,
                ),
                valor_inicial=tasa_def,
                on_valor_cambiado=_refrescar_preview_conv,
            )

            txt_usd_mixto = vincular_mascara_moneda(
                ft.TextField(
                    label="Monto pagado en Divisas (USD)",
                    border=borde_campo,
                    bgcolor=COLOR_SURFACE_HIGH,
                    text_size=12,
                    content_padding=padding_campo,
                ),
                valor_inicial=float(total_divisa_prev_usd),
                on_valor_cambiado=_refrescar_preview_conv,
            )
            box_usd_mixto = ft.Container(
                visible=(pago_inicial_modo == "MIXTO"),
                content=txt_usd_mixto,
            )

            def _al_cambiar_ref_conv(_v=None):
                if seg_ref_conv.value == "BCV_EUR" and tasa_eur > 0:
                    txt_tasa_conv.value = decimal_a_mascara_ve(tasa_eur)
                elif tasa_usd > 0:
                    txt_tasa_conv.value = decimal_a_mascara_ve(tasa_usd)
                _safe_update(txt_tasa_conv)
                _refrescar_preview_conv()

            seg_ref_conv = CyberSegmentedTabs(
                items=[
                    ("BCV_USD", "USD BCV", None),
                    ("BCV_EUR", "EUR BCV", None),
                ],
                initial_value=ref_tasa_inicial,
                on_change=_al_cambiar_ref_conv,
            )

            seg_pago_conv = CyberSegmentedTabs(
                items=[
                    ("VES", "Bolívares", None),
                    ("USD", "Divisas", None),
                    ("MIXTO", "Mixto", None),
                ],
                initial_value=pago_inicial_modo,
                on_change=_refrescar_preview_conv,
            )

            dd_conv_bs.on_select = _refrescar_preview_conv
            dd_conv_div.on_select = _refrescar_preview_conv
            sw_transferir.on_change = _refrescar_preview_conv
            sw_forzar_iva_16.on_change = _refrescar_preview_conv

            card_conv_tasa = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=12,
                    controls=[
                        ft.Text("TASA DE REFERENCIA BCV", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                        seg_ref_conv,
                        txt_tasa_conv,
                    ],
                ),
            )

            sub_pago_spe = (
                "SPE activo: pago en divisas calcula IGTF 3% en TFHKA."
                if es_spe_act
                else "Contribuyente Ordinario: IGTF 0% (no aplica)."
            )
            if total_divisa_prev_usd > Decimal("0.00"):
                sub_pago_spe = f"Detectados US$ {_fmt_num(total_divisa_prev_usd)} abonados en divisas. {sub_pago_spe}"

            card_conv_pago = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=12,
                    controls=[
                        ft.Text("FORMA DE PAGO (IGTF 3% SPE)", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                        seg_pago_conv,
                        dd_conv_bs,
                        dd_conv_div,
                        box_usd_mixto,
                        banner_pago_conv,
                        ft.Text(sub_pago_spe, size=10, color=COLOR_WARN if es_spe_act else COLOR_TEXT_MUTED),
                    ],
                ),
            )

            controles_modal_conv: list[ft.Control] = [card_conv_tasa, card_conv_pago]

            if tiene_items_exentos:
                controles_modal_conv.append(
                    ft.Container(
                        bgcolor=ft.Colors.with_opacity(0.10, COLOR_WARN),
                        padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                        border_radius=ft.BorderRadius.all(14),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.55, COLOR_WARN)),
                        content=ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=8,
                            controls=[
                                ft.Column(
                                    expand=True,
                                    spacing=2,
                                    controls=[
                                        ft.Text("Aplicar IVA 16% a ítems Exento", size=12, weight=ft.FontWeight.BOLD, color=COLOR_WARN),
                                        ft.Text(
                                            "Hay ítems marcados EXENTO (0%) en la NE. Activa esto si son gravados.",
                                            size=10,
                                            color=COLOR_TEXT_PRIMARY,
                                        ),
                                    ],
                                ),
                                sw_forzar_iva_16,
                            ],
                        ),
                    )
                )

            card_conv_abonos = ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.symmetric(horizontal=12, vertical=10),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=8,
                    controls=[
                        ft.Column(
                            expand=True,
                            spacing=2,
                            controls=[
                                ft.Text("Heredar abonos previos", size=12, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY),
                                ft.Text(
                                    f"Abonos previos detectados: Bs. {_fmt_num(total_abonos_prev_bs)}",
                                    size=10,
                                    color=COLOR_TEXT_MUTED,
                                ),
                            ],
                        ),
                        sw_transferir,
                    ],
                ),
            )

            card_conv_preview = ft.Container(
                gradient=gradiente_hero(),
                padding=ft.Padding.all(12),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.35, COLOR_ACCENT)),
                content=ft.Column(
                    spacing=4,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[ft.Text("Subtotal Neto:", size=11, color=COLOR_TEXT_MUTED), lbl_conv_base],
                        ),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[ft.Text("IVA Fiscal:", size=11, color=COLOR_TEXT_MUTED), lbl_conv_iva],
                        ),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[ft.Text("IGTF (3%):", size=11, color=COLOR_TEXT_MUTED), lbl_conv_igtf],
                        ),
                        ft.Divider(height=6, color=COLOR_BORDER_SUBTLE),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Text("TOTAL FACTURA:", size=12, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                lbl_conv_total,
                            ],
                        ),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[ft.Text("Referencia USD:", size=10, color=COLOR_TEXT_MUTED), lbl_conv_usd],
                        ),
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[ft.Text("Saldo pendiente final:", size=11, color=COLOR_TEXT_MUTED), lbl_conv_saldo],
                        ),
                    ],
                ),
            )

            controles_modal_conv.extend([card_conv_abonos, card_conv_preview])

            btn_conv_ok = ft.FilledButton(
                content=ft.Text("Emitir TFHKA"),
                style=ft.ButtonStyle(
                    bgcolor=COLOR_INCOME,
                    color=COLOR_ON_ACCENT,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                ),
            )

            async def _confirmar(_e):
                if sending_lock_conv["active"]:
                    return
                t_dec = parsear_monto_ve(txt_tasa_conv.value)
                if t_dec <= Decimal("0"):
                    mostrar_snackbar(page, "Tasa inválida (debe ser mayor a 00,00).", es_exito=False)
                    return

                primera_ne = next(iter(estado_ui["ne_seleccionadas"].values()), {})
                correo_cli = str(primera_ne.get("cliente_email") or "").strip()
                if not correo_cli or "@" not in correo_cli:
                    mostrar_snackbar(
                        page,
                        "⚠️ Este cliente no tiene correo electrónico registrado. Edítalo en la pestaña 'Clientes' antes de emitir en TFHKA.",
                        es_exito=False,
                    )
                    return

                items_p = _construir_items_preview_conv(t_dec)
                prev_base = fiscal_service.calcular_preview_tfhka(
                    items_p, bcv_rate=t_dec, currency="VES", is_spe=es_spe_act, doc_type="01", payments=[]
                )
                pagos_env = _construir_pagos_conv(t_dec, prev_base["total_con_iva"])

                sending_lock_conv["active"] = True
                btn_conv_ok.disabled = True
                btn_conv_ok.content = ft.Text("Enviando...")
                _safe_update(btn_conv_ok)
                try:
                    res = await asyncio.to_thread(
                        fiscal_service.convertir_ne_a_factura_tfhka,
                        delivery_note_ids=sel_ids,
                        bcv_rate=f"{t_dec:.4f}",
                        payments=pagos_env,
                        transfer_conciliated_payments=bool(sw_transferir.value),
                        force_general_iva_on_exempt=bool(sw_forzar_iva_16.value),
                    )
                    if res.get("ok"):
                        fac = res.get("data") or {}
                        cerrar_dialogo(page, dlg_c)
                        estado_ui["ne_seleccionadas"] = {}
                        estado_ui["ne_cliente_fijado"] = None
                        st_fac = str(fac.get("status") or "").lower()
                        if st_fac == "issued":
                            _mc = seg_pago_conv.value or "VES"
                            _tag_c = (
                                ("Efectivo Bs." if (dd_conv_bs.value or "02") == "08" else "Bolívares")
                                if _mc == "VES"
                                else (("Efectivo Divisa" if (dd_conv_div.value or "09") == "09" else "Divisa Digital") if _mc == "USD" else "Mixto")
                            )
                            mostrar_snackbar(
                                page,
                                f"✅ Factura TFHKA #{fac.get('internal_number')} emitida ({_tag_c}) · Control: {fac.get('control_number')}",
                                es_exito=True,
                            )
                        elif st_fac == "doubtful":
                            mostrar_snackbar(
                                page,
                                "⚠️ Envío en estado DUDOSO. Ve a 'Documentos' y pulsa 'Verificar estado en TFHKA'. No reintentes.",
                                es_exito=False,
                            )
                        else:
                            mostrar_snackbar(
                                page,
                                f"⚠️ Factura #{fac.get('internal_number')} en estado {st_fac.upper()}: {fac.get('error_message') or ''}",
                                es_exito=False,
                            )
                        invalidar_cache_facturacion(solo_datos=True)
                        page.run_task(cargar_ne, forzar=True)
                    elif res.get("doubtful"):
                        cerrar_dialogo(page, dlg_c)
                        mostrar_snackbar(
                            page,
                            f"⚠️ {res.get('error', 'Estado dudoso en TFHKA. Verifica en Documentos.')}",
                            es_exito=False,
                        )
                        invalidar_cache_facturacion(solo_datos=True)
                        page.run_task(cargar_ne, forzar=True)
                    else:
                        mostrar_snackbar(page, f"⚠️ {res.get('error', 'Error en conversión TFHKA')}", es_exito=False)
                finally:
                    sending_lock_conv["active"] = False
                    btn_conv_ok.disabled = False
                    btn_conv_ok.content = ft.Text("Emitir TFHKA")
                    _safe_update(btn_conv_ok)

            btn_conv_ok.on_click = _confirmar

            dlg_c = ft.AlertDialog(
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
                            content=ft.Icon(ft.Icons.CLOUD_DONE_ROUNDED, color=COLOR_ACCENT, size=18),
                        ),
                        ft.Column(
                            spacing=1,
                            controls=[
                                ft.Text("Convertir a Factura TFHKA", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                ft.Text(
                                    f"Consolidar {len(sel_ids)} Nota(s) · Imprenta Digital",
                                    size=10,
                                    color=COLOR_TEXT_MUTED,
                                ),
                            ],
                        ),
                    ],
                ),
                content=ft.Container(
                    width=335,
                    height=_altura_modal(460),
                    padding=ft.Padding.only(top=6, right=6),
                    content=ft.Column(
                        spacing=10,
                        scroll=ft.ScrollMode.AUTO,
                        controls=controles_modal_conv,
                    ),
                ),
                actions_overflow_button_spacing=8,
                actions=[
                    ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_c)),
                    btn_conv_ok,
                ],
            )
            abrir_dialogo(page, dlg_c)
            _refrescar_preview_conv()

        btn_convertir.on_click = _abrir_confirmacion_conversion

        def _renderizar_lista_ne(notas: list[dict[str, Any]]):
            lista_ne.controls.clear()
            estado_ui["ne_seleccionadas"] = {}
            estado_ui["ne_cliente_fijado"] = None
            _actualizar_estado_boton()
            if not notas:
                lista_ne.controls.append(
                    ft.Text("No hay Notas de Entrega pendientes por facturar en TFHKA.", size=12, color=COLOR_TEXT_MUTED)
                )
            for n in notas:
                doc_id_str = str(n["id"])
                cli_id = int(n.get("cliente_id") or 0)
                tiene_correo = bool(str(n.get("cliente_email") or "").strip() and "@" in str(n.get("cliente_email") or ""))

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

                badges_ne = [
                    _badge(str(n.get("estado_cobro", "")), _color_estado_cobro(n.get("estado_cobro", ""))),
                ]
                if not tiene_correo:
                    badges_ne.append(_badge("Sin correo", COLOR_EXPENSE))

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
                                ft.Column(
                                    horizontal_alignment=ft.CrossAxisAlignment.END,
                                    spacing=3,
                                    controls=badges_ne,
                                ),
                            ],
                        ),
                    )
                )
            _safe_update(lista_ne)

        async def cargar_ne(_e=None, *, forzar: bool = False):
            _asegurar_clave_cache(SessionManager.obtener_codigo_negocio())
            ahora = time.monotonic()
            if (
                not forzar
                and _CACHE_FACTURACION["ne_pendientes"] is not None
                and (ahora - _CACHE_FACTURACION["ne_ts"] < _TTL_LISTAS_SEG)
            ):
                _renderizar_lista_ne(list(_CACHE_FACTURACION["ne_pendientes"]))
                return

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
                fiscal_service.listar_notas_entrega_pendientes_tfhka,
                limit=50,
            )
            if not res.get("ok"):
                lista_ne.controls.clear()
                estado_ui["ne_seleccionadas"] = {}
                estado_ui["ne_cliente_fijado"] = None
                _actualizar_estado_boton()
                lista_ne.controls.append(
                    ft.Text(f"⚠️ {res.get('error', 'Error cargando Notas de Entrega')}", size=12, color=COLOR_EXPENSE)
                )
                _safe_update(lista_ne)
                return

            notas = res.get("data") or []
            _CACHE_FACTURACION["ne_pendientes"] = list(notas)
            _CACHE_FACTURACION["ne_ts"] = time.monotonic()
            _renderizar_lista_ne(notas)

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
                            on_click=lambda _: page.run_task(cargar_ne, forzar=True),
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

        def _renderizar_lista_clientes(clientes: list[dict[str, Any]]):
            lista_cli.controls.clear()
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
                            cliente_edit=cli, on_guardado=lambda: page.run_task(cargar_clientes, forzar=True)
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

        async def cargar_clientes(_e=None, *, forzar: bool = False):
            _asegurar_clave_cache(SessionManager.obtener_codigo_negocio())
            busqueda = (txt_buscar.value or "").strip()
            ahora = time.monotonic()
            if (
                not forzar
                and not busqueda
                and _CACHE_FACTURACION["clientes"] is not None
                and (ahora - _CACHE_FACTURACION["clientes_ts"] < _TTL_LISTAS_SEG)
            ):
                _renderizar_lista_clientes(list(_CACHE_FACTURACION["clientes"]))
                return

            lista_cli.controls = [
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=24),
                    alignment=ft.Alignment(0, 0),
                    content=ft.ProgressRing(width=24, height=24, color=COLOR_ACCENT),
                )
            ]
            _safe_update(lista_cli)
            await _asegurar_negocio_una_vez()

            res = await asyncio.to_thread(api_fact.listar_clientes, buscar=busqueda)
            if not res.get("ok"):
                lista_cli.controls.clear()
                lista_cli.controls.append(
                    ft.Text(f"⚠️ {res.get('error', 'Sin conexión con backend')}", size=12, color=COLOR_EXPENSE)
                )
                _safe_update(lista_cli)
                return

            clientes = res.get("data") or []
            if not busqueda:
                _CACHE_FACTURACION["clientes"] = list(clientes)
                _CACHE_FACTURACION["clientes_ts"] = time.monotonic()
            _renderizar_lista_clientes(clientes)

        txt_buscar.on_submit = lambda _: page.run_task(cargar_clientes, forzar=True)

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
                                on_guardado=lambda: page.run_task(cargar_clientes, forzar=True)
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
                            on_click=lambda _: page.run_task(cargar_clientes, forzar=True),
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
