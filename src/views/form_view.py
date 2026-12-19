import asyncio
from datetime import datetime
import flet as ft
from src.core.session import SessionManager
from src.api.config_remoto import enviar_comprobante_remoto as procesar_comprobante
from src.api import facturacion_client as api_fact
from src.services import fiscal_service
from src.database.database import (
    guardar_transaccion,
    limpiar_monto,
    eliminar_transaccion_por_referencia,
    verificar_duplicado_transaccion,
)
from src.services.treasury_service import (
    get_wallets_summary,
    validate_funds,
    deposit_funds,
    withdraw_funds,
)
from src.utils.bcv_module import actualizar_tasas_bcv_red, obtener_tasas_bcv_cache
from src.utils.currency_input import formatear_monto_ve
from src.utils.feedback import abrir_dialogo, cerrar_dialogo, mostrar_snackbar, mostrar_alerta
from src.components.segmented_tabs import CyberSegmentedTabs
from src.theme.colors import (
    COLOR_BG,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_ACCENT,
    COLOR_ACCENT_SECONDARY,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_WARN,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_MUTED,
    COLOR_ON_ACCENT,
    COLOR_BORDER,
    COLOR_BORDER_SUBTLE,
)
from src.theme.styles import gradiente_glass, gradiente_holo, sombra_glow


CATEGORIAS_POR_TIPO = {
    "Ingreso": [
        "Ventas / Facturación",
    ],
    "Egreso": [
        "Compra / Proveedores",
        "Pago de Servicios",
        "Nómina / Sueldos",
        "Alquiler / Arrendamiento",
        "Impuestos / Tasas",
        "Compras de Insumos",
        "Otros Gastos Operativos",
    ],
}

OPCIONES_BANCOS_VES = [
    ft.dropdown.Option(key="Banco de Venezuela", text="Venezuela (BDV)"),
    ft.dropdown.Option(key="Banco Mercantil", text="Mercantil"),
    ft.dropdown.Option(key="Banesco", text="Banesco"),
    ft.dropdown.Option(key="BBVA Banco Provincial", text="Provincial"),
    ft.dropdown.Option(key="BNC", text="BNC"),
    ft.dropdown.Option(key="Otros / Pago Móvil", text="Otros / Pago Móvil"),
]

OPCIONES_DIGITAL_USD = [
    ft.dropdown.Option(key="Zelle", text="Zelle"),
    ft.dropdown.Option(key="PayPal", text="PayPal"),
    ft.dropdown.Option(key="Binance Pay", text="Binance Pay (USDT)"),
    ft.dropdown.Option(key="Zinli", text="Zinli"),
    ft.dropdown.Option(key="Banesco Panamá", text="Banesco Panamá"),
    ft.dropdown.Option(key="Wally Tech", text="Wally Tech"),
    ft.dropdown.Option(key="Otros / Digital", text="Otros / Digital"),
]


def crear_formulario_registro(
    page: ft.Page,
    file_picker: ft.FilePicker = None,
    ir_a_pestana=None,
    doc_inicial: dict | None = None,
):
    """Vista de Registro de Cobros Multimoneda (Pago Móvil / Efectivo $ / Digital $) con diseño Neobanco."""

    # 1. Obtención de tasas oficiales BCV (desde caché local SQLite para evitar freeze de inicio 0ms)
    tasa_usd_real, tasa_eur_real = obtener_tasas_bcv_cache()
    tasas = {
        "USD": tasa_usd_real if tasa_usd_real > 0 else 56.50,
        "EUR": tasa_eur_real if tasa_eur_real > 0 else 61.20,
    }
    tasa_activa = {"moneda": "USD", "valor": tasas["USD"]}

    borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(12))

    # --- CARGA DINÁMICA DE BILLETERAS ---
    def cargar_billeteras_disponibles(tipo_filtro: str = None) -> list[dict]:
        try:
            resumen = get_wallets_summary()
            if tipo_filtro:
                return [
                    w for w in resumen
                    if w.get("type") == tipo_filtro or str(w.get("id", "")).startswith(tipo_filtro)
                ]
            return list(resumen)
        except Exception as ex:
            print(f"⚠️ Error cargando billeteras: {ex}")
            return []

    # Dropdown de Billetera Destino
    dropdown_billetera = ft.Dropdown(
        label="Billetera",
        col={"xs": 12, "sm": 12},
        expand=True,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[],
    )

    # Caché local de documentos pendientes cargados desde el backend para validación y detalle
    docs_pendientes_map: dict[str, dict] = {}

    lbl_info_doc_fiscal = ft.Text(
        "Cargando facturas y notas de entrega pendientes...",
        size=10,
        color=COLOR_TEXT_MUTED,
        max_lines=2,
        overflow=ft.TextOverflow.ELLIPSIS,
    )

    ico_doc_sel = ft.Icon(ft.Icons.RECEIPT_LONG_OUTLINED, size=18, color=COLOR_TEXT_MUTED)
    box_ico_doc_sel = ft.Container(
        width=34,
        height=34,
        border_radius=ft.BorderRadius.all(10),
        bgcolor=ft.Colors.with_opacity(0.12, COLOR_TEXT_MUTED),
        alignment=ft.Alignment(0, 0),
        content=ico_doc_sel,
    )
    lbl_doc_sel_titulo = ft.Text(
        "Cargando documentos...",
        size=12,
        weight=ft.FontWeight.BOLD,
        color=COLOR_TEXT_MUTED,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    lbl_doc_sel_sub = ft.Text(
        "Toca para elegir una Factura o Nota de Entrega",
        size=10,
        color=COLOR_TEXT_MUTED,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
    )

    def _badge_doc(texto: str, color: str) -> ft.Container:
        return ft.Container(
            bgcolor=ft.Colors.with_opacity(0.15, color),
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
            border_radius=ft.BorderRadius.all(6),
            content=ft.Text(texto, size=9, weight=ft.FontWeight.BOLD, color=color),
        )

    def _altura_modal_doc(base: int = 380) -> int:
        try:
            h_pag = getattr(page, "height", None) or 0
            if h_pag and float(h_pag) > 300:
                return min(base, max(280, int(float(h_pag) * 0.50)))
        except Exception:
            pass
        return base

    def _refrescar_boton_selector_doc(actualizar_ui: bool = True):
        doc_id = str(dropdown_documento_fiscal.value or "").strip()
        doc_obj = docs_pendientes_map.get(doc_id)
        if doc_obj:
            es_tf = doc_obj.get("_source") == "tfhka"
            col_doc = COLOR_ACCENT if es_tf else COLOR_WARN
            num = str(doc_obj.get("numero_documento") or "DOC")
            cli = str(doc_obj.get("cliente_razon_social_snapshot") or "Cliente")
            saldo = float(doc_obj.get("saldo_pendiente_bs") or 0)

            ico_doc_sel.icon = ft.Icons.CLOUD_DONE_ROUNDED if es_tf else ft.Icons.LOCAL_SHIPPING_ROUNDED
            ico_doc_sel.color = col_doc
            box_ico_doc_sel.bgcolor = ft.Colors.with_opacity(0.14, col_doc)
            lbl_doc_sel_titulo.value = num
            lbl_doc_sel_titulo.color = COLOR_TEXT_PRIMARY
            lbl_doc_sel_sub.value = f"{cli} · Saldo Bs. {formatear_monto_ve(saldo)}"
            lbl_doc_sel_sub.color = col_doc
            btn_selector_doc.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, col_doc))
        else:
            ico_doc_sel.icon = ft.Icons.RECEIPT_LONG_OUTLINED
            ico_doc_sel.color = COLOR_TEXT_MUTED
            box_ico_doc_sel.bgcolor = ft.Colors.with_opacity(0.12, COLOR_TEXT_MUTED)
            lbl_doc_sel_titulo.value = (
                "Seleccionar documento..." if docs_pendientes_map else "Sin documentos pendientes"
            )
            lbl_doc_sel_titulo.color = COLOR_TEXT_MUTED
            lbl_doc_sel_sub.value = (
                "Toca aquí para elegir Factura o Nota de Entrega"
                if docs_pendientes_map
                else "Emite una Factura TFHKA o Nota de Entrega"
            )
            lbl_doc_sel_sub.color = COLOR_TEXT_MUTED
            btn_selector_doc.border = ft.Border.all(1, COLOR_BORDER_SUBTLE)

        if actualizar_ui:
            try:
                btn_selector_doc.update()
            except Exception:
                pass

    def _al_seleccionar_doc_fiscal(_e=None):
        doc_id = str(dropdown_documento_fiscal.value or "").strip()
        doc_obj = docs_pendientes_map.get(doc_id)
        _refrescar_boton_selector_doc(actualizar_ui=True)
        if doc_obj:
            cli = str(doc_obj.get("cliente_razon_social_snapshot") or "Cliente")
            total_pend = len(docs_pendientes_map)
            suf_lista = (
                f" · {total_pend} pendientes (toca para cambiar)"
                if total_pend > 1
                else " · Toca la tarjeta para ver detalle"
            )
            lbl_info_doc_fiscal.value = f"Listo para conciliar{suf_lista}"
            lbl_info_doc_fiscal.color = COLOR_TEXT_MUTED
            if not (txt_origen.value or "").strip():
                txt_origen.value = cli
                try:
                    txt_origen.update()
                except Exception:
                    pass
        else:
            lbl_info_doc_fiscal.value = "⚠️ Selecciona una Factura o Nota de Entrega para registrar el ingreso."
            lbl_info_doc_fiscal.color = COLOR_EXPENSE
        try:
            lbl_info_doc_fiscal.update()
        except Exception:
            pass

    def _abrir_selector_documento_cobro(_e=None):
        if page is None:
            return
        txt_buscar_doc = ft.TextField(
            hint_text="Buscar por N°, control o cliente...",
            prefix_icon=ft.Icons.SEARCH_ROUNDED,
            border=borde_campo,
            bgcolor=COLOR_SURFACE_HIGH,
            text_size=12,
            content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        )
        col_lista_docs_modal = ft.Column(spacing=8)

        def _render_lista_modal(filtro: str = ""):
            q = (filtro or "").strip().lower()
            col_lista_docs_modal.controls.clear()
            sel_actual = str(dropdown_documento_fiscal.value or "").strip()

            docs_items = list(docs_pendientes_map.values())
            filtrados = []
            for d in docs_items:
                haystack = " ".join(
                    [
                        str(d.get("numero_documento") or ""),
                        str(d.get("control_number") or ""),
                        str(d.get("cliente_razon_social_snapshot") or ""),
                        str(d.get("customer_rif") or d.get("cliente_rif_snapshot") or ""),
                    ]
                ).lower()
                if not q or q in haystack:
                    filtrados.append(d)

            if not filtrados:
                col_lista_docs_modal.controls.append(
                    ft.Container(
                        bgcolor=COLOR_SURFACE,
                        border_radius=ft.BorderRadius.all(14),
                        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                        padding=ft.Padding.symmetric(vertical=24, horizontal=14),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Column(
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=6,
                            controls=[
                                ft.Icon(ft.Icons.RECEIPT_LONG_OUTLINED, size=26, color=COLOR_TEXT_MUTED),
                                ft.Text(
                                    "No hay documentos que coincidan."
                                    if q
                                    else "No hay documentos pendientes por cobrar.",
                                    size=11,
                                    color=COLOR_TEXT_MUTED,
                                    text_align=ft.TextAlign.CENTER,
                                ),
                            ],
                        ),
                    )
                )
            else:
                for d in filtrados:
                    dk = str(d.get("id") or "")
                    es_sel = dk == sel_actual
                    es_tf = d.get("_source") == "tfhka"
                    col_tipo = COLOR_ACCENT if es_tf else COLOR_WARN
                    saldo = float(d.get("saldo_pendiente_bs") or 0)
                    est_pago = str(
                        d.get("payment_status") or d.get("estado_cobro") or "PENDIENTE"
                    ).upper()
                    col_est = COLOR_ACCENT if est_pago == "ABONADO_PARCIAL" else COLOR_WARN
                    lbl_est = "ABONADO" if est_pago == "ABONADO_PARCIAL" else "PENDIENTE"

                    if es_tf:
                        titulo_card = f"FAC #{d.get('internal_number') or ''}"
                        ctrl = str(d.get("control_number") or "").strip()
                        sub_ctrl = f"Control: {ctrl}" if ctrl else "Factura Digital TFHKA"
                    else:
                        titulo_card = str(d.get("numero_documento") or "NOTA DE ENTREGA")
                        sub_ctrl = "Nota de Entrega · Operativa"

                    cli_nom = str(d.get("cliente_razon_social_snapshot") or "Cliente")
                    cli_rif = str(d.get("customer_rif") or d.get("cliente_rif_snapshot") or "").strip()
                    linea_cli = f"{cli_nom} · {cli_rif}" if cli_rif else cli_nom

                    def _elegir(_ev, key_sel=dk):
                        dropdown_documento_fiscal.value = key_sel
                        _al_seleccionar_doc_fiscal()
                        cerrar_dialogo(page, dlg_docs)

                    col_lista_docs_modal.controls.append(
                        ft.Container(
                            gradient=gradiente_holo() if es_sel else gradiente_glass(),
                            bgcolor=COLOR_SURFACE,
                            padding=ft.Padding.all(12),
                            border_radius=ft.BorderRadius.all(15),
                            border=ft.Border.all(
                                1.4 if es_sel else 1,
                                COLOR_ACCENT if es_sel else COLOR_BORDER_SUBTLE,
                            ),
                            shadow=sombra_glow(COLOR_ACCENT, blur=10, opacity=0.14) if es_sel else None,
                            ink=True,
                            on_click=_elegir,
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
                                                bgcolor=ft.Colors.with_opacity(0.14, col_tipo),
                                                alignment=ft.Alignment(0, 0),
                                                content=ft.Icon(
                                                    ft.Icons.CLOUD_DONE_ROUNDED
                                                    if es_tf
                                                    else ft.Icons.LOCAL_SHIPPING_ROUNDED,
                                                    size=16,
                                                    color=col_tipo,
                                                ),
                                            ),
                                            ft.Column(
                                                expand=True,
                                                spacing=1,
                                                controls=[
                                                    ft.Text(
                                                        titulo_card,
                                                        size=12,
                                                        weight=ft.FontWeight.BOLD,
                                                        color=COLOR_TEXT_PRIMARY,
                                                        max_lines=1,
                                                        overflow=ft.TextOverflow.ELLIPSIS,
                                                    ),
                                                    ft.Text(
                                                        sub_ctrl,
                                                        size=10,
                                                        color=COLOR_INCOME if es_tf else COLOR_WARN,
                                                        max_lines=1,
                                                        overflow=ft.TextOverflow.ELLIPSIS,
                                                    ),
                                                ],
                                            ),
                                            ft.Column(
                                                horizontal_alignment=ft.CrossAxisAlignment.END,
                                                spacing=3,
                                                controls=[
                                                    _badge_doc("TFHKA" if es_tf else "NE", col_tipo),
                                                    _badge_doc(lbl_est, col_est),
                                                ],
                                            ),
                                        ],
                                    ),
                                    ft.Text(
                                        linea_cli,
                                        size=11,
                                        color=COLOR_TEXT_MUTED,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    ft.Divider(height=4, color=COLOR_BORDER_SUBTLE),
                                    ft.Row(
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        controls=[
                                            ft.Text("Saldo pendiente", size=10, color=COLOR_TEXT_MUTED),
                                            ft.Row(
                                                spacing=6,
                                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                                controls=[
                                                    ft.Text(
                                                        f"Bs. {formatear_monto_ve(saldo)}",
                                                        size=13,
                                                        weight=ft.FontWeight.W_800,
                                                        color=COLOR_ACCENT if es_sel else COLOR_TEXT_PRIMARY,
                                                    ),
                                                    ft.Icon(
                                                        ft.Icons.CHECK_CIRCLE_ROUNDED,
                                                        size=16,
                                                        color=COLOR_ACCENT,
                                                    )
                                                    if es_sel
                                                    else ft.Container(),
                                                ],
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                        )
                    )
            try:
                col_lista_docs_modal.update()
            except Exception:
                pass

        txt_buscar_doc.on_change = lambda ev: _render_lista_modal(ev.control.value or "")

        async def _refrescar_en_modal(_ev=None):
            await cargar_documentos_pendientes_bg()
            _render_lista_modal(txt_buscar_doc.value or "")

        _render_lista_modal("")

        dlg_docs = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=14, top=16, bottom=6),
            content_padding=ft.Padding.only(left=16, right=12, top=6, bottom=8),
            actions_padding=ft.Padding.only(left=16, right=16, bottom=12, top=4),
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
                        expand=True,
                        spacing=1,
                        controls=[
                            ft.Text("Documentos por Cobrar", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Facturas TFHKA y Notas de Entrega", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                    ft.IconButton(
                        ft.Icons.REFRESH_ROUNDED,
                        icon_size=18,
                        icon_color=COLOR_TEXT_MUTED,
                        tooltip="Actualizar lista",
                        on_click=lambda _: page.run_task(_refrescar_en_modal) if hasattr(page, "run_task") else None,
                    ),
                ],
            ),
            content=ft.Container(
                width=330,
                height=_altura_modal_doc(390),
                padding=ft.Padding.only(top=4, right=4),
                content=ft.Column(
                    spacing=10,
                    controls=[
                        txt_buscar_doc,
                        ft.Container(
                            expand=True,
                            content=ft.Column(
                                scroll=ft.ScrollMode.AUTO,
                                spacing=8,
                                controls=[col_lista_docs_modal],
                            ),
                        ),
                    ],
                ),
            ),
            actions=[
                ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_docs)),
            ],
        )
        abrir_dialogo(page, dlg_docs)

    btn_selector_doc = ft.Container(
        bgcolor=COLOR_SURFACE_HIGH,
        border_radius=ft.BorderRadius.all(12),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        padding=ft.Padding.symmetric(horizontal=10, vertical=10),
        ink=True,
        on_click=_abrir_selector_documento_cobro,
        content=ft.Row(
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                box_ico_doc_sel,
                ft.Column(
                    expand=True,
                    spacing=2,
                    controls=[lbl_doc_sel_titulo, lbl_doc_sel_sub],
                ),
                ft.Icon(ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED, color=COLOR_ACCENT, size=20),
            ],
        ),
    )

    # Control de estado oculto (mantiene compatibilidad con pruebas automatizadas)
    dropdown_documento_fiscal = ft.Dropdown(
        label="Factura / Nota de Entrega",
        hint_text="Selecciona el documento a cobrar o abonar",
        visible=False,
        value=None,
        options=[],
        on_select=_al_seleccionar_doc_fiscal,
    )

    def actualizar_dropdown_billeteras(modo: str):
        if modo == "pago_movil":
            default_pref = "bank_ves"
        elif modo == "cash_usd":
            default_pref = "cash_usd"
        else:  # digital_usd
            default_pref = "digital_usd"
        billeteras = cargar_billeteras_disponibles(default_pref)

        opciones = []
        sel_id = None
        for b in billeteras:
            nom_raw = str(b.get("name") or "")
            if "Efectivo" in nom_raw:
                nom_corto = "Efectivo"
            elif "Zelle" in nom_raw or "Digital" in nom_raw:
                nom_corto = "Zelle"
            elif "Banco" in nom_raw or "Pago Móvil" in nom_raw or b.get("currency") == "VES":
                nom_corto = "Banco"
            else:
                nom_corto = nom_raw.split()[0] if nom_raw else "Billetera"

            bal = float(b.get("balance", 0.0) or 0.0)
            bal_fmt = f"{int(bal):,}" if bal.is_integer() else f"{bal:,.2f}"
            if b.get("currency") == "USD":
                texto = f"{nom_corto} (${bal_fmt})"
            else:
                texto = f"{nom_corto} (Bs. {bal_fmt})"

            opciones.append(ft.dropdown.Option(key=b.get("id"), text=texto))
            if b.get("type") == default_pref or b.get("id") == default_pref:
                sel_id = b.get("id")

        if not sel_id and opciones:
            sel_id = opciones[0].key

        dropdown_billetera.options = opciones
        dropdown_billetera.value = sel_id

    # Inicializar con billeteras de Pago Móvil (VES)
    actualizar_dropdown_billeteras("pago_movil")

    # --- CAMPOS DEL FORMULARIO ---
    txt_fecha = ft.TextField(
        label="Fecha",
        value=datetime.now().strftime("%Y-%m-%d"),
        col={"xs": 12, "sm": 6},
        expand=True,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_referencia = ft.TextField(
        label="Referencia",
        value="",
        hint_text="Nro. de comprobante (Requerido)",
        col={"xs": 12, "sm": 6},
        expand=True,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_origen = ft.TextField(
        label="Nombre / Emisor",
        value="",
        hint_text="Nombre del pagador o cliente",
        expand=True,
        border=borde_campo,
        text_size=13,
        prefix_icon=ft.Icons.PERSON_OUTLINE,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    # 1. Campos para Modo Bs. Pago Móvil
    txt_monto_bs = ft.TextField(
        label="Monto (Bs.)",
        value="",
        hint_text="0.00",
        col={"xs": 12, "sm": 6},
        border=borde_campo,
        text_size=17,
        text_style=ft.TextStyle(weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
        keyboard_type=ft.KeyboardType.NUMBER,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_monto_usd_calc = ft.TextField(
        label="Equivalente ($)",
        value="$ 0.00",
        col={"xs": 12, "sm": 6},
        border=borde_campo,
        text_size=14,
        text_style=ft.TextStyle(weight=ft.FontWeight.W_600, color=COLOR_INCOME),
        read_only=True,
        bgcolor=COLOR_SURFACE,
    )

    # 2. Campos para Modo $ Efectivo / $ Digital
    txt_monto_usd_input = ft.TextField(
        label="Monto ($)",
        value="",
        hint_text="0.00",
        col={"xs": 12, "sm": 6},
        border=borde_campo,
        text_size=17,
        text_style=ft.TextStyle(weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
        keyboard_type=ft.KeyboardType.NUMBER,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_monto_bs_equivalente = ft.TextField(
        label="Equivalente (Bs.)",
        value="Bs. 0.00",
        col={"xs": 12, "sm": 6},
        border=borde_campo,
        text_size=14,
        text_style=ft.TextStyle(weight=ft.FontWeight.W_600, color=COLOR_INCOME),
        read_only=True,
        bgcolor=COLOR_SURFACE,
    )

    # Fila responsiva de montos condicionales
    row_monto_bs_group = ft.ResponsiveRow([txt_monto_bs, txt_monto_usd_calc], spacing=10, run_spacing=14, visible=True)
    row_monto_usd_group = ft.ResponsiveRow([txt_monto_usd_input, txt_monto_bs_equivalente], spacing=10, run_spacing=14, visible=False)

    txt_tasa_display = ft.Text(
        f"Bs. {tasa_activa['valor']:.2f}",
        size=14,
        weight=ft.FontWeight.BOLD,
        color=COLOR_INCOME,
    )

    dropdown_banco = ft.Dropdown(
        label="Banco Emisor",
        value="Banco de Venezuela",
        col={"xs": 12, "sm": 12},
        expand=True,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        options=list(OPCIONES_BANCOS_VES),
    )

    dropdown_categoria = ft.Dropdown(
        label="Categoría Contable",
        value=CATEGORIAS_POR_TIPO["Ingreso"][0],
        col={"xs": 12, "sm": 12},
        expand=True,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option(key=cat, text=cat)
            for cat in CATEGORIAS_POR_TIPO["Ingreso"]
        ],
    )

    txt_descripcion = ft.TextField(
        label="Descripción Corta",
        hint_text="Ej: Pago almuerzo / Venta mostrador",
        value="",
        expand=True,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    # Botón dinámico de confirmación (adapta texto y color según Tipo Flujo)
    txt_btn_guardar = ft.Text("Confirmar y Guardar Cobro", weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT, size=14)
    icon_btn_guardar = ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, color=COLOR_ON_ACCENT, size=20)
    btn_guardar = ft.FilledButton(
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=8,
            controls=[icon_btn_guardar, txt_btn_guardar],
        ),
        style=ft.ButtonStyle(
            bgcolor=COLOR_ACCENT,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
        ),
        height=50,
        on_click=lambda e: confirmar_guardar(e),
    )

    def actualizar_categorias_por_tipo(tipo: str):
        cats = CATEGORIAS_POR_TIPO.get(tipo, CATEGORIAS_POR_TIPO["Ingreso"])
        dropdown_categoria.options = [
            ft.dropdown.Option(key=cat, text=cat) for cat in cats
        ]
        if dropdown_categoria.value not in cats:
            dropdown_categoria.value = cats[0] if cats else None

    def on_tipo_flujo_cambiado(e=None):
        nuevo_tipo = None
        if e is not None:
            if isinstance(getattr(e, "data", None), str) and e.data:
                nuevo_tipo = e.data
            elif hasattr(e, "control") and getattr(e.control, "value", None):
                nuevo_tipo = e.control.value

        if not nuevo_tipo:
            nuevo_tipo = dropdown_tipo.value or "Ingreso"

        dropdown_tipo.value = nuevo_tipo
        actualizar_categorias_por_tipo(nuevo_tipo)

        # Adaptar visualmente botón y labels según tipo de flujo
        if nuevo_tipo == "Egreso":
            txt_btn_guardar.value = "Confirmar y Registrar Egreso"
            txt_btn_guardar.color = ft.Colors.WHITE
            icon_btn_guardar.icon = ft.Icons.REMOVE_CIRCLE_ROUNDED
            icon_btn_guardar.color = ft.Colors.WHITE
            btn_guardar.style = ft.ButtonStyle(bgcolor=COLOR_EXPENSE)
            txt_origen.label = "Proveedor / Beneficiario"
            txt_origen.hint_text = "Nombre del proveedor o persona a pagar"
            dropdown_documento_fiscal.value = None
            bloque_documento_fiscal.visible = False
        else:
            txt_btn_guardar.value = "Confirmar y Guardar Cobro"
            txt_btn_guardar.color = COLOR_ON_ACCENT
            icon_btn_guardar.icon = ft.Icons.CHECK_CIRCLE_ROUNDED
            icon_btn_guardar.color = COLOR_ON_ACCENT
            btn_guardar.style = ft.ButtonStyle(
                bgcolor=COLOR_ACCENT,
                shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
            )
            modo = "pago_movil"
            if hasattr(seg_tipo_cobro, "selected") and seg_tipo_cobro.selected:
                sel = seg_tipo_cobro.selected
                modo = list(sel)[0] if isinstance(sel, (list, tuple, set)) and len(sel) > 0 else (sel if isinstance(sel, str) else "pago_movil")
            txt_origen.label = "Nombre / Emisor" if modo == "pago_movil" else "Cliente / Pagador"
            txt_origen.hint_text = "Nombre del pagador o cliente"
            bloque_documento_fiscal.visible = True
            _refrescar_boton_selector_doc(actualizar_ui=True)

        try:
            dropdown_categoria.update()
            dropdown_documento_fiscal.update()
            bloque_documento_fiscal.update()
            btn_guardar.update()
            txt_origen.update()
        except Exception:
            pass

    dropdown_tipo = ft.Dropdown(
        label="Tipo Flujo",
        value="Ingreso",
        col={"xs": 12, "sm": 12},
        expand=True,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option(key="Ingreso", text="Ingreso"),
            ft.dropdown.Option(key="Egreso", text="Egreso"),
        ],
        on_select=on_tipo_flujo_cambiado,
    )

    # --- RECALCULAR CONVERSIONES EN TIEMPO REAL ---
    def recalcular_conversion_bs(e=None):
        """Calcula equivalente en USD ($) usando la tasa BCV seleccionada (USD o EUR como referencia)."""
        try:
            monto_bs = limpiar_monto(txt_monto_bs.value)
            ref_tag = "Ref. EUR BCV" if tasa_activa["moneda"] == "EUR" else "Ref. USD BCV"
            txt_monto_usd_calc.label = f"Equivalente ($ · {ref_tag})"

            if tasa_activa["valor"] > 0 and monto_bs > 0:
                calculado = monto_bs / tasa_activa["valor"]
                txt_monto_usd_calc.value = f"$ {calculado:,.2f}"
            else:
                txt_monto_usd_calc.value = "$ 0.00"
        except Exception:
            txt_monto_usd_calc.value = "$ 0.00"

        try:
            txt_monto_usd_calc.update()
        except Exception:
            pass

    def recalcular_conversion_usd(e=None):
        """Calcula equivalente en Bs. cuando se escribe en USD ($) usando la tasa BCV de referencia."""
        try:
            monto_usd = limpiar_monto(txt_monto_usd_input.value)
            if tasa_activa["valor"] > 0 and monto_usd > 0:
                calculado_bs = monto_usd * tasa_activa["valor"]
                txt_monto_bs_equivalente.value = f"Bs. {calculado_bs:,.2f}"
            else:
                txt_monto_bs_equivalente.value = "Bs. 0.00"
        except Exception:
            txt_monto_bs_equivalente.value = "Bs. 0.00"

        try:
            txt_monto_bs_equivalente.update()
        except Exception:
            pass

    txt_monto_bs.on_change = recalcular_conversion_bs
    txt_monto_usd_input.on_change = recalcular_conversion_usd

    # --- SELECTOR DE TASA DE REFERENCIA (USD BCV / EUR BCV) ---
    # Nota de negocio: EUR BCV se usa únicamente como tasa de referencia para
    # convertir Bs. <-> USD; el dinero recibido en divisas sigue siendo USD ($).
    def cambiar_tasa(moneda: str):
        tasa_activa["moneda"] = moneda
        tasa_activa["valor"] = tasas[moneda]
        txt_tasa_display.value = f"Bs. {tasa_activa['valor']:.2f}"
        txt_monto_usd_input.label = "Monto ($)"

        btn_usd.bgcolor = COLOR_ACCENT if moneda == "USD" else COLOR_SURFACE_HIGH
        btn_usd.content.color = COLOR_ON_ACCENT if moneda == "USD" else COLOR_TEXT_PRIMARY

        btn_eur.bgcolor = COLOR_ACCENT if moneda == "EUR" else COLOR_SURFACE_HIGH
        btn_eur.content.color = COLOR_ON_ACCENT if moneda == "EUR" else COLOR_TEXT_PRIMARY

        recalcular_conversion_bs()
        recalcular_conversion_usd()
        try:
            btn_usd.update()
            btn_eur.update()
            txt_tasa_display.update()
            txt_monto_usd_input.update()
        except Exception:
            pass

    btn_usd = ft.Container(
        content=ft.Text("USD BCV", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
        bgcolor=COLOR_ACCENT,
        padding=ft.Padding.symmetric(horizontal=12, vertical=6),
        border_radius=ft.BorderRadius.all(20),
        ink=True,
        on_click=lambda _: cambiar_tasa("USD"),
    )

    btn_eur = ft.Container(
        content=ft.Text("EUR BCV", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
        bgcolor=COLOR_SURFACE_HIGH,
        padding=ft.Padding.symmetric(horizontal=12, vertical=6),
        border_radius=ft.BorderRadius.all(20),
        ink=True,
        on_click=lambda _: cambiar_tasa("EUR"),
    )

    # --- PROCESAMIENTO OCR DESBLOQUEADO (ASYNC THREAD) ---
    progreso_ocr = ft.ProgressRing(width=22, height=22, stroke_width=2.5, visible=False, color=COLOR_ACCENT)
    lbl_estado_ocr = ft.Text(
        "Selecciona una captura para auto-completar los datos",
        size=11,
        color=COLOR_TEXT_MUTED,
        text_align=ft.TextAlign.CENTER,
    )

    if file_picker is None:
        file_picker = ft.FilePicker()

    def normalizar_banco(nombre_detectado: str) -> str:
        if not nombre_detectado:
            return "Banco de Venezuela"
        nb = nombre_detectado.lower()
        if "mercantil" in nb:
            return "Banco Mercantil"
        if "banesco" in nb:
            return "Banesco"
        if "venezuela" in nb or "bdv" in nb:
            return "Banco de Venezuela"
        if "provincial" in nb or "bbva" in nb:
            return "BBVA Banco Provincial"
        if "bnc" in nb or "credito" in nb:
            return "BNC"
        return "Otros / Pago Móvil"

    async def abrir_selector(e):
        if SessionManager.es_empleado() and not SessionManager.validar_sesion_vigente():
            mostrar_snackbar(page, "⚠️ Tu cuenta de operador se encuentra suspendida.", es_exito=False)
            return
        try:
            res = await file_picker.pick_files(
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["png", "jpg", "jpeg"],
                with_data=True,
            )

            archivos = res if isinstance(res, list) else getattr(res, "files", [])
            if archivos and len(archivos) > 0:
                archivo = archivos[0]
                ruta_archivo = getattr(archivo, "path", None)
                bytes_archivo = getattr(archivo, "bytes", None)
                nombre_archivo = getattr(archivo, "name", None) or "comprobante.jpg"

                if ruta_archivo or bytes_archivo:
                    progreso_ocr.visible = True
                    lbl_estado_ocr.value = "Analizando comprobante en servidor OCR..."
                    lbl_estado_ocr.color = COLOR_ACCENT
                    page.update()

                    resultado_ocr = await asyncio.to_thread(
                        procesar_comprobante,
                        ruta_archivo,
                        image_bytes=bytes_archivo,
                        filename=nombre_archivo,
                    )
                    progreso_ocr.visible = False

                    if resultado_ocr and resultado_ocr.get("exito"):
                        txt_fecha.value = str(resultado_ocr.get("fecha") or datetime.now().strftime("%Y-%m-%d"))
                        txt_referencia.value = str(resultado_ocr.get("referencia", ""))
                        txt_origen.value = str(resultado_ocr.get("origen", "No especificado"))

                        monto_extraido = resultado_ocr.get("monto_bs", 0.0)
                        txt_monto_bs.value = str(monto_extraido) if monto_extraido else ""

                        banco_detectado = resultado_ocr.get("banco")
                        if banco_detectado:
                            dropdown_banco.value = normalizar_banco(banco_detectado)

                        tipo_detectado = resultado_ocr.get("tipo")
                        if tipo_detectado in CATEGORIAS_POR_TIPO:
                            dropdown_tipo.value = tipo_detectado
                            actualizar_categorias_por_tipo(tipo_detectado)

                        desc_detectada = resultado_ocr.get("descripcion") or resultado_ocr.get("concepto")
                        if desc_detectada:
                            txt_descripcion.value = str(desc_detectada)

                        recalcular_conversion_bs()
                        lbl_estado_ocr.value = "✓ Comprobante analizado con éxito"
                        lbl_estado_ocr.color = COLOR_INCOME
                        mostrar_snackbar(page, "Comprobante procesado con éxito", es_exito=True)
                    else:
                        error_msg = (
                            resultado_ocr.get("error", "No se pudo extraer la información")
                            if isinstance(resultado_ocr, dict)
                            else "Error en el servidor OCR"
                        )
                        lbl_estado_ocr.value = f"⚠️ {error_msg}"
                        lbl_estado_ocr.color = COLOR_EXPENSE
                        mostrar_snackbar(page, f"Error OCR: {error_msg}", es_exito=False)

                    page.update()
        except Exception as ex:
            progreso_ocr.visible = False
            lbl_estado_ocr.value = f"Error al cargar archivo: {ex}"
            lbl_estado_ocr.color = COLOR_EXPENSE
            page.update()
            mostrar_snackbar(page, f"Error al abrir selector: {ex}", es_exito=False)

    # --- CONTENEDOR OCR CONDICIONAL (COMPACTO FUTURISTA) ---
    card_ocr = ft.Container(
        gradient=gradiente_holo(),
        border_radius=ft.BorderRadius.all(16),
        padding=ft.Padding.symmetric(horizontal=14, vertical=12),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.35, COLOR_ACCENT)),
        shadow=sombra_glow(COLOR_ACCENT, blur=14, opacity=0.10),
        visible=True,
        content=ft.Row(
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Container(
                    width=42,
                    height=42,
                    border_radius=ft.BorderRadius.all(12),
                    bgcolor=ft.Colors.with_opacity(0.16, COLOR_ACCENT),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, COLOR_ACCENT)),
                    alignment=ft.Alignment(0, 0),
                    content=ft.Icon(ft.Icons.DOCUMENT_SCANNER_ROUNDED, size=22, color=COLOR_ACCENT),
                ),
                ft.Column(
                    expand=True,
                    spacing=2,
                    controls=[
                        ft.Text(
                            "Escanear Comprobante",
                            size=13,
                            weight=ft.FontWeight.BOLD,
                            color=COLOR_TEXT_PRIMARY,
                        ),
                        lbl_estado_ocr,
                        progreso_ocr,
                    ],
                ),
                ft.FilledTonalButton(
                    "Escanear",
                    icon=ft.Icons.IMAGE_SEARCH,
                    on_click=abrir_selector,
                ),
            ],
        ),
    )

    # --- LÓGICA DE CAMBIO DE MODO MULTIMONEDA ---
    def al_cambiar_tipo_cobro(e=None):
        modo = "pago_movil"
        if hasattr(seg_tipo_cobro, "selected") and seg_tipo_cobro.selected:
            sel = seg_tipo_cobro.selected
            if isinstance(sel, (list, tuple, set)):
                modo = list(sel)[0] if len(sel) > 0 else "pago_movil"
            elif isinstance(sel, str):
                modo = sel

        if e is not None and getattr(e, "data", None):
            import json
            try:
                d = json.loads(e.data)
                if isinstance(d, list) and d:
                    modo = d[0]
                elif isinstance(d, str):
                    modo = d
            except Exception:
                if isinstance(e.data, str) and e.data:
                    modo = e.data

        # Garantizar que selected sea siempre una lista serializable por MsgPack
        seg_tipo_cobro.selected = [modo]
        actualizar_dropdown_billeteras(modo)

        es_egreso = (dropdown_tipo.value == "Egreso")

        if modo == "pago_movil":
            card_ocr.visible = True
            row_monto_bs_group.visible = True
            row_monto_usd_group.visible = False
            dropdown_banco.visible = True
            dropdown_banco.label = "Banco Emisor"
            dropdown_banco.options = list(OPCIONES_BANCOS_VES)
            dropdown_banco.value = "Banco de Venezuela"
            txt_referencia.label = "Referencia"
            txt_referencia.hint_text = "Nro. de comprobante (Requerido)"
            if es_egreso:
                txt_origen.label = "Proveedor / Beneficiario"
                txt_origen.hint_text = "Nombre del proveedor o persona a pagar"
            else:
                txt_origen.label = "Nombre / Emisor"
                txt_origen.hint_text = "Nombre del pagador o cliente"
        elif modo == "cash_usd":
            card_ocr.visible = False
            row_monto_bs_group.visible = False
            row_monto_usd_group.visible = True
            dropdown_banco.visible = False
            txt_referencia.label = "Referencia"
            txt_referencia.hint_text = "Nro. recibo (Opcional)"
            if es_egreso:
                txt_origen.label = "Proveedor / Beneficiario"
                txt_origen.hint_text = "Nombre del proveedor o persona a pagar"
            else:
                txt_origen.label = "Cliente / Pagador"
                txt_origen.hint_text = "Nombre del cliente en caja"
            recalcular_conversion_usd()
        else:  # digital_usd
            card_ocr.visible = False
            row_monto_bs_group.visible = False
            row_monto_usd_group.visible = True
            dropdown_banco.visible = True
            dropdown_banco.label = "Plataforma Digital"
            dropdown_banco.options = list(OPCIONES_DIGITAL_USD)
            dropdown_banco.value = "Zelle"
            txt_referencia.label = "Referencia"
            txt_referencia.hint_text = "ID confirmación o remitente (Opcional)"
            if es_egreso:
                txt_origen.label = "Proveedor / Beneficiario"
                txt_origen.hint_text = "Nombre del proveedor o persona a pagar"
            else:
                txt_origen.label = "Cliente / Pagador"
                txt_origen.hint_text = "Nombre o correo del pagador"
            recalcular_conversion_usd()

        try:
            page.update()
        except Exception:
            pass

    # --- SELECTOR UNIFICADO DE TIPO DE COBRO (OBSIDIAN GLASS DOCK) ---
    seg_tipo_cobro = CyberSegmentedTabs(
        items=[
            ("pago_movil", "Pago Móvil", ft.Icons.PHONE_ANDROID_ROUNDED),
            ("cash_usd", "$ Efectivo", ft.Icons.PAYMENTS_OUTLINED),
            ("digital_usd", "$ Digital", ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED),
        ],
        initial_value="pago_movil",
        on_change=lambda _v=None: al_cambiar_tipo_cobro(None),
    )

    # --- CONFIRMAR Y GUARDAR COBRO MULTIDIVISA ---
    def confirmar_guardar(e):
        if SessionManager.es_empleado() and not SessionManager.validar_sesion_vigente_local():
            mostrar_snackbar(page, "⚠️ Tu cuenta de operador se encuentra suspendida.", es_exito=False)
            return

        try:
            modo = "pago_movil"
            if hasattr(seg_tipo_cobro, "selected") and seg_tipo_cobro.selected:
                sel = seg_tipo_cobro.selected
                if isinstance(sel, (list, tuple, set)):
                    modo = list(sel)[0] if len(sel) > 0 else "pago_movil"
                elif isinstance(sel, str):
                    modo = sel
            ref_val = str(txt_referencia.value or "").strip()
            tasa_v = tasa_activa["valor"] if tasa_activa["valor"] > 0 else 1.0

            # 1. Validaciones específicas según el tipo de cobro
            # Nota: La tasa EUR BCV solo actúa como tasa de referencia para el equivalente en Bs.;
            # el dinero recibido en efectivo o digital siempre es USD ($).
            if modo == "pago_movil":
                monto_bs_num = limpiar_monto(txt_monto_bs.value)
                if monto_bs_num <= 0:
                    mostrar_snackbar(page, "⚠️ Ingrese un monto en Bs. válido mayor a cero.", es_exito=False)
                    return
                if not ref_val:
                    mostrar_snackbar(page, "⚠️ El número de referencia es obligatorio para Pago Móvil.", es_exito=False)
                    return

                monto_usd_num = round(monto_bs_num / tasa_v, 2)
                monto_operacion = monto_bs_num
                moneda_op = "VES"
                banco_op = dropdown_banco.value or "Banco de Venezuela"

            elif modo == "cash_usd":
                monto_usd_num = limpiar_monto(txt_monto_usd_input.value)
                if monto_usd_num <= 0:
                    mostrar_snackbar(page, "⚠️ Ingrese un monto en USD ($) válido mayor a cero.", es_exito=False)
                    return

                if not ref_val:
                    ref_val = f"EFEC-{datetime.now().strftime('%y%m%d%H%M%S')}"

                monto_bs_num = round(monto_usd_num * tasa_v, 2)
                moneda_op = "USD"
                monto_operacion = monto_usd_num
                banco_op = "Caja Efectivo USD"

            else:  # digital_usd
                monto_usd_num = limpiar_monto(txt_monto_usd_input.value)
                if monto_usd_num <= 0:
                    mostrar_snackbar(page, "⚠️ Ingrese un monto en USD ($) válido mayor a cero.", es_exito=False)
                    return

                if not ref_val:
                    ref_val = f"DIG-{datetime.now().strftime('%y%m%d%H%M%S')}"

                monto_bs_num = round(monto_usd_num * tasa_v, 2)
                moneda_op = "USD"
                monto_operacion = monto_usd_num
                banco_op = dropdown_banco.value or "Zelle / Digital"

            # 2. Billetera destino
            wallet_id = dropdown_billetera.value
            if not wallet_id:
                # Billetera canónica por defecto según el modo de cobro
                wallet_id = "bank_ves" if moneda_op == "VES" else (
                    "cash_usd" if modo == "cash_usd" else "digital_usd"
                )

            fecha_val = str(txt_fecha.value or "").strip() or datetime.now().strftime("%Y-%m-%d")
            tipo_sel = dropdown_tipo.value or "Ingreso"
            doc_fiscal_id = str(dropdown_documento_fiscal.value or "").strip()
            doc_sel_obj = docs_pendientes_map.get(doc_fiscal_id) if doc_fiscal_id else None

            # 2.5 Regla obligatoria: todo Ingreso debe aplicarse o abonarse a una Factura o Nota de Entrega
            if tipo_sel == "Ingreso":
                if not doc_fiscal_id:
                    mostrar_alerta(
                        page,
                        "Factura o Nota de Entrega Obligatoria",
                        "⚠️ Cada cobro (ingreso) debe vincularse o abonarse a una Factura o Nota de Entrega pendiente.\n\n"
                        "Selecciona un documento en la lista o emite uno primero desde la pestaña Facturas.",
                    )
                    return
                if doc_sel_obj is not None:
                    from decimal import Decimal as _Dec
                    saldo_doc_dec = _Dec(str(doc_sel_obj.get("saldo_pendiente_bs") or "0")).quantize(_Dec("0.01"))
                    monto_bs_dec = _Dec(str(monto_bs_num)).quantize(_Dec("0.01"))
                    tasa_tol = _Dec(str(tasa_v if tasa_v > 0 else 56.50))
                    tol_bs = (
                        max(_Dec("0.05"), (_Dec("0.01") * tasa_tol).quantize(_Dec("0.01")))
                        if moneda_op in ("USD", "EUR")
                        else _Dec("0.05")
                    )
                    if saldo_doc_dec > _Dec("0.00") and monto_bs_dec > saldo_doc_dec + tol_bs:
                        mostrar_alerta(
                            page,
                            "Monto Excede el Saldo del Documento",
                            f"⚠️ El monto del cobro (Bs. {formatear_monto_ve(monto_bs_dec)}) supera el saldo pendiente de "
                            f"{doc_sel_obj.get('numero_documento', 'este documento')} (Bs. {formatear_monto_ve(saldo_doc_dec)}).",
                        )
                        return

            cats_validas = CATEGORIAS_POR_TIPO.get(tipo_sel, CATEGORIAS_POR_TIPO["Ingreso"])
            cat_sel = dropdown_categoria.value
            if cat_sel not in cats_validas:
                cat_sel = cats_validas[0] if cats_validas else "Ventas / Facturación"

            origen_default = (
                str(doc_sel_obj.get("cliente_razon_social_snapshot") or "").strip()
                if doc_sel_obj
                else ""
            ) or ("Cliente Mostrador" if modo != "pago_movil" else "No especificado")

            sesion_actual = SessionManager.obtener_sesion() or {}
            datos = {
                "fecha": fecha_val,
                "referencia": ref_val,
                "origen": str(txt_origen.value or "").strip() or origen_default,
                "monto_bs": monto_bs_num,
                "monto_usd": monto_usd_num,
                "moneda": moneda_op,
                "banco": banco_op,
                "tipo": tipo_sel,
                "categoria": cat_sel,
                "descripcion": str(txt_descripcion.value or "").strip(),
                "negocio_id": sesion_actual.get("negocio_id"),
                "creado_por_id": sesion_actual.get("usuario_id"),
                "creado_por_rol": sesion_actual.get("rol", "ADMIN"),
                "wallet_id": wallet_id,
                "tipo_cobro": modo,
            }

            def _persistir_local_y_limpiar(detalle_doc_ok: str = ""):
                # Guardar la transacción en SQLite local y acreditar/debitar billetera
                exito, mensaje = guardar_transaccion(datos)
                if not exito:
                    mostrar_alerta(page, "Atención", str(mensaje))
                    return False

                res_billetera = None
                try:
                    if tipo_sel == "Ingreso":
                        res_billetera = deposit_funds(
                            wallet_id=wallet_id,
                            amount=monto_operacion,
                            notes=f"Cobro {modo} ref {ref_val}",
                        )
                    else:
                        res_billetera = withdraw_funds(
                            wallet_id=wallet_id,
                            amount=monto_operacion,
                            notes=f"Egreso {modo} ref {ref_val}",
                        )

                    if not (res_billetera and res_billetera.get("success")):
                        raise Exception("No se pudo confirmar la actualización en la billetera.")
                except Exception as ex_b:
                    print(f"⚠️ Error actualizando balance de tesorería: {ex_b}")
                    eliminar_transaccion_por_referencia(
                        referencia=ref_val,
                        banco=banco_op,
                        negocio_id=sesion_actual.get("negocio_id"),
                    )
                    mostrar_alerta(
                        page,
                        "Error de Tesorería",
                        f"⚠️ No se pudo impactar el balance de la bóveda/billetera: {ex_b}.\n\n"
                        "El registro de venta fue cancelado para evitar inconsistencias contables.",
                    )
                    return False

                nom_b = res_billetera.get("wallet_name", "Billetera")
                nuevo_sal = res_billetera.get("new_balance", 0.0)
                mon_b = res_billetera.get("currency", moneda_op)
                simbolo_sal = "$" if mon_b == "USD" else "Bs."
                tipo_label = "Egreso" if tipo_sel == "Egreso" else "Cobro"
                sufijo_doc = f" · {detalle_doc_ok}" if detalle_doc_ok else ""
                mostrar_snackbar(
                    page,
                    f"✅ {tipo_label} registrado{sufijo_doc}. Saldo {nom_b}: {simbolo_sal} {formatear_monto_ve(nuevo_sal)}",
                    es_exito=True,
                )

                # Limpieza para nuevo cobro y actualización del dropdown de billeteras
                txt_referencia.value = ""
                txt_origen.value = ""
                txt_monto_bs.value = ""
                txt_monto_usd_calc.value = "$ 0.00"
                txt_monto_usd_input.value = ""
                txt_monto_bs_equivalente.value = "Bs. 0.00"
                txt_descripcion.value = ""
                dropdown_tipo.value = "Ingreso"
                actualizar_categorias_por_tipo("Ingreso")
                on_tipo_flujo_cambiado()
                txt_fecha.value = datetime.now().strftime("%Y-%m-%d")
                lbl_estado_ocr.value = "Selecciona una captura para auto-completar los datos"
                lbl_estado_ocr.color = COLOR_TEXT_MUTED
                actualizar_dropdown_billeteras(modo)
                try:
                    page.update()
                except Exception:
                    pass
                return True

            # 3. Flujo EGRESO: validar disponibilidad de fondos y aplicar localmente
            if tipo_sel == "Egreso":
                tiene_fondos, msg_fondos = validate_funds(
                    wallet_id=wallet_id,
                    amount=monto_operacion,
                    negocio_id=sesion_actual.get("negocio_id"),
                )
                if not tiene_fondos:
                    mostrar_alerta(
                        page,
                        "Fondos Insuficientes",
                        f"⚠️ {msg_fondos}",
                    )
                    return
                _persistir_local_y_limpiar()
                return

            # 4. Flujo INGRESO: pre-validar duplicado en SQLite local ANTES de conciliar contra el servidor
            es_dup_local, msg_dup_local = verificar_duplicado_transaccion(datos)
            if es_dup_local:
                mostrar_alerta(page, "Comprobante Duplicado", msg_dup_local)
                return

            # Conciliar PRIMERO contra el servidor Ubuntu (evita descuadre entre caja y factura)
            monto_para_doc = monto_bs_num if moneda_op == "VES" else monto_usd_num
            tasa_para_doc = tasa_v if tasa_v > 0 else 56.50
            tipo_cobro_api = modo
            ikey_conc = api_fact.generar_idempotency_key()
            es_doc_tfhka = bool(doc_sel_obj and doc_sel_obj.get("_source") == "tfhka")

            def _ejecutar_conciliacion_remota() -> dict:
                if es_doc_tfhka:
                    return fiscal_service.registrar_pago_tfhka(
                        document_id=doc_fiscal_id,
                        amount=f"{monto_para_doc:.2f}",
                        currency=moneda_op,
                        exchange_rate=f"{tasa_para_doc:.4f}",
                        payment_method=tipo_cobro_api,
                        reference=ref_val,
                        bank_or_channel=banco_op,
                        idempotency_key=ikey_conc,
                    )
                return api_fact.conciliar_pago(
                    documento_id=doc_fiscal_id,
                    monto_pago=f"{monto_para_doc:.2f}",
                    moneda_pago=moneda_op,
                    tasa_cambio_aplicada=f"{tasa_para_doc:.4f}",
                    tipo_cobro=tipo_cobro_api,
                    referencia_pago=ref_val,
                    banco_o_canal=banco_op,
                    idempotency_key=ikey_conc,
                )

            if page and hasattr(page, "run_task"):
                async def _conciliar_y_guardar_async():
                    btn_guardar.disabled = True
                    txt_btn_guardar.value = "Conciliando pago..."
                    try:
                        btn_guardar.update()
                    except Exception:
                        pass
                    try:
                        res_c = await asyncio.to_thread(_ejecutar_conciliacion_remota)
                        if not res_c.get("ok"):
                            mostrar_alerta(
                                page,
                                "No se pudo conciliar el cobro",
                                f"⚠️ {res_c.get('error', 'Sin conexión con el servidor de facturación')}\n\n"
                                "El cobro NO fue sumado a la caja local para evitar descuadres con el documento.",
                            )
                            return

                        d_c = res_c.get("data") or {}
                        if es_doc_tfhka:
                            est_c = d_c.get("document_payment_status", "OK")
                            sal_c = d_c.get("document_balance_due_bs") or 0
                            det_doc = f"TFHKA {est_c} (Saldo Bs. {formatear_monto_ve(sal_c)})"
                            if d_c.get("igtf_applicable") and float(d_c.get("igtf_amount_bs") or 0) > 0:
                                det_doc += f" · IGTF ref. Bs. {formatear_monto_ve(d_c.get('igtf_amount_bs'))} (emitir ND si aplica)"
                        else:
                            det_doc = (
                                f"Doc {d_c.get('documento_estado_cobro', 'OK')} "
                                f"(Saldo Bs. {formatear_monto_ve(d_c.get('documento_saldo_pendiente_bs') or 0)})"
                            )
                        ok_local = _persistir_local_y_limpiar(detalle_doc_ok=det_doc)
                        if not ok_local:
                            mostrar_alerta(
                                page,
                                "Atención: Cobro Conciliado en Servidor",
                                f"⚠️ El pago SÍ fue aplicado en el documento ({det_doc}, Ref: {ref_val}), "
                                "pero falló el registro en la caja/billetera local.\n\n"
                                "No vuelva a conciliar este documento; verifique su saldo en Tesorería.",
                            )
                        try:
                            from src.views.billing_view import invalidar_cache_facturacion
                            invalidar_cache_facturacion(solo_datos=True)
                        except Exception:
                            pass
                        await cargar_documentos_pendientes_bg()
                    finally:
                        btn_guardar.disabled = False
                        txt_btn_guardar.value = (
                            "Confirmar y Registrar Egreso"
                            if (dropdown_tipo.value or "Ingreso") == "Egreso"
                            else "Confirmar y Guardar Cobro"
                        )
                        try:
                            btn_guardar.update()
                        except Exception:
                            pass

                page.run_task(_conciliar_y_guardar_async)
            else:
                res_c = _ejecutar_conciliacion_remota()
                if not res_c.get("ok"):
                    mostrar_alerta(
                        page,
                        "No se pudo conciliar el cobro",
                        f"⚠️ {res_c.get('error', 'Sin conexión con el servidor de facturación')}",
                    )
                    return
                _persistir_local_y_limpiar()

        except Exception as ex:
            tipo_label = "egreso" if dropdown_tipo.value == "Egreso" else "cobro"
            mostrar_snackbar(page, f"Error al registrar {tipo_label}: {ex}", es_exito=False)

    # --- BLOQUE OBLIGATORIO DE FACTURA / NOTA DE ENTREGA (SIEMPRE VISIBLE EN INGRESOS) ---
    bloque_documento_fiscal = ft.Container(
        gradient=gradiente_glass(),
        bgcolor=COLOR_SURFACE,
        padding=ft.Padding.all(14),
        border_radius=ft.BorderRadius.all(16),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT)),
        visible=True,
        content=ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Row(
                            spacing=6,
                            expand=True,
                            controls=[
                                ft.Icon(ft.Icons.RECEIPT_LONG_ROUNDED, color=COLOR_ACCENT, size=16),
                                ft.Text(
                                    "DOCUMENTO A COBRAR (OBLIGATORIO)",
                                    size=10,
                                    weight=ft.FontWeight.W_700,
                                    color=COLOR_ACCENT,
                                    expand=True,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                        ),
                        ft.IconButton(
                            ft.Icons.REFRESH_ROUNDED,
                            icon_size=18,
                            icon_color=COLOR_TEXT_MUTED,
                            tooltip="Actualizar documentos pendientes",
                            on_click=(
                                lambda _: page.run_task(cargar_documentos_pendientes_bg)
                                if (page and hasattr(page, "run_task"))
                                else None
                            ),
                        ),
                    ],
                ),
                btn_selector_doc,
                dropdown_documento_fiscal,
                lbl_info_doc_fiscal,
            ],
        ),
    )

    # --- PANEL PLEGABLE DE OPCIONES AVANZADAS (FLUJO, BILLETERA, FECHA) ---
    panel_opciones_avanzadas = ft.Container(
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(16),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        content=ft.ExpansionTile(
            title=ft.Row(
                spacing=8,
                controls=[
                    ft.Icon(ft.Icons.TUNE_ROUNDED, color=COLOR_ACCENT, size=16),
                    ft.Text(
                        "Opciones adicionales",
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=COLOR_TEXT_PRIMARY,
                    ),
                ],
            ),
            expanded=False,
            tile_padding=ft.Padding.symmetric(horizontal=14, vertical=2),
            controls_padding=ft.Padding.only(left=14, right=14, top=12, bottom=14),
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(16)),
            collapsed_shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(16)),
            controls=[
                ft.Column(
                    spacing=14,
                    controls=[
                        ft.Row([dropdown_tipo]),
                        ft.Row([dropdown_billetera]),
                        ft.Row([dropdown_categoria]),
                        ft.Row([txt_origen]),
                        ft.Row([txt_fecha]),
                        ft.Row([txt_descripcion]),
                    ],
                )
            ],
        ),
    )

    # --- RETORNO DE LA VISTA COMPLETA (Obsidian Cyber-Cyan Simplificado) ---
    form_container = ft.ListView(
        expand=True,
        spacing=12,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        controls=[
            # 1. Selector unificado de Tipo de Cobro Multimoneda
            seg_tipo_cobro,

            # 2. Barra compacta de Tasa Oficial BCV
            ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Column(
                            spacing=1,
                            controls=[
                                ft.Text(
                                    "Tasa Oficial BCV",
                                    size=10,
                                    color=COLOR_TEXT_MUTED,
                                    weight=ft.FontWeight.W_600,
                                ),
                                txt_tasa_display,
                            ],
                        ),
                        ft.Row(spacing=6, controls=[btn_usd, btn_eur]),
                    ],
                ),
            ),

            # 3. Escáner OCR compacto (solo en Pago Móvil)
            card_ocr,

            # 4. Selección OBLIGATORIA de Factura o Nota de Entrega (en Ingresos)
            bloque_documento_fiscal,

            # 5. Datos esenciales del cobro
            ft.Container(
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(14),
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=14,
                    controls=[
                        ft.Text(
                            "Datos del Cobro",
                            size=11,
                            weight=ft.FontWeight.BOLD,
                            color=COLOR_TEXT_MUTED,
                        ),
                        row_monto_bs_group,
                        row_monto_usd_group,
                        ft.Row([txt_referencia]),
                        ft.Row([dropdown_banco]),
                    ],
                ),
            ),

            # 6. Opciones avanzadas plegables
            panel_opciones_avanzadas,

            # 7. Botón de Confirmación luminoso
            ft.Container(height=2),
            btn_guardar,
            ft.Container(height=28),
        ],
    )

    # 6. Tarea en segundo plano para refrescar tasa BCV desde la web oficial sin bloquear UI
    async def refrescar_tasas_segundo_plano():
        try:
            usd, eur = await asyncio.to_thread(actualizar_tasas_bcv_red)
            if usd > 0 and eur > 0:
                tasas["USD"] = usd
                tasas["EUR"] = eur
                tasa_activa["valor"] = tasas[tasa_activa["moneda"]]
                txt_tasa_display.value = f"Bs. {tasa_activa['valor']:.2f}"
                recalcular_conversion_bs()
                recalcular_conversion_usd()
                try:
                    txt_tasa_display.update()
                except Exception:
                    pass
        except Exception:
            pass

    # 7. Cargar documentos pendientes en segundo plano (Facturas TFHKA + Notas de Entrega NO facturadas)
    async def cargar_documentos_pendientes_bg():
        try:
            r_tf_pend, r_tf_parc, r_ne_abiertas = await asyncio.gather(
                asyncio.to_thread(
                    fiscal_service.listar_documentos_tfhka,
                    status="issued",
                    payment_status="PENDIENTE",
                    limit=25,
                ),
                asyncio.to_thread(
                    fiscal_service.listar_documentos_tfhka,
                    status="issued",
                    payment_status="ABONADO_PARCIAL",
                    limit=25,
                ),
                asyncio.to_thread(
                    fiscal_service.listar_notas_entrega_pendientes_tfhka,
                    limit=40,
                ),
            )

            alguno_ok = any(r.get("ok") for r in (r_tf_pend, r_tf_parc, r_ne_abiertas))
            if not alguno_ok and docs_pendientes_map:
                return

            docs_pendientes_map.clear()
            opciones = []

            # 7.1 Facturas Digitales TFHKA pendientes / abonadas parcialmente
            tfhka_vistos: set[str] = set()
            for r_tf in (r_tf_pend, r_tf_parc):
                if not r_tf.get("ok"):
                    continue
                for d in (r_tf.get("data") or []):
                    if str(d.get("doc_type") or "01") == "02":
                        continue
                    doc_key = str(d.get("id") or "").strip()
                    if not doc_key or doc_key in tfhka_vistos:
                        continue
                    saldo = float(
                        d.get("balance_due_bs")
                        if d.get("balance_due_bs") is not None
                        else (d.get("grand_total") or 0)
                    )
                    if saldo <= 0.005:
                        continue
                    tfhka_vistos.add(doc_key)
                    ctrl = str(d.get("control_number") or "").strip()
                    num_fmt = f"FAC #{d.get('internal_number') or ''}" + (f" · Ctrl {ctrl}" if ctrl else "")
                    cli_full = str(d.get("customer_name") or "")
                    doc_norm = {
                        **d,
                        "_source": "tfhka",
                        "id": doc_key,
                        "numero_documento": num_fmt.strip(),
                        "cliente_razon_social_snapshot": cli_full,
                        "saldo_pendiente_bs": saldo,
                    }
                    docs_pendientes_map[doc_key] = doc_norm
                    opciones.append(
                        ft.dropdown.Option(
                            key=doc_key,
                            text=f"{num_fmt.strip()} · {cli_full[:16]} (Bs. {formatear_monto_ve(saldo)})",
                        )
                    )

            # 7.2 Notas de Entrega operativas (excluye las ya convertidas a Factura TFHKA para evitar doble cobro)
            ne_vistos: set[str] = set()
            if r_ne_abiertas.get("ok"):
                for d in (r_ne_abiertas.get("data") or []):
                    if d.get("estado_cobro") not in ("PENDIENTE", "ABONADO_PARCIAL"):
                        continue
                    doc_key = str(d.get("id") or "").strip()
                    if not doc_key or doc_key in ne_vistos:
                        continue
                    saldo = float(d.get("saldo_pendiente_bs") or 0)
                    if saldo <= 0.005:
                        continue
                    ne_vistos.add(doc_key)
                    doc_norm = {**d, "_source": "v1"}
                    docs_pendientes_map[doc_key] = doc_norm
                    num = d.get("numero_documento") or "NE"
                    cli = str(d.get("cliente_razon_social_snapshot") or "")[:16]
                    opciones.append(
                        ft.dropdown.Option(
                            key=doc_key,
                            text=f"{num} · {cli} (Bs. {formatear_monto_ve(saldo)})",
                        )
                    )

            dropdown_documento_fiscal.options = opciones
            val_prev = str(dropdown_documento_fiscal.value or "").strip()
            if opciones:
                if val_prev not in docs_pendientes_map:
                    dropdown_documento_fiscal.value = opciones[0].key
                _al_seleccionar_doc_fiscal()
            else:
                dropdown_documento_fiscal.value = None
                _refrescar_boton_selector_doc(actualizar_ui=True)
                if not alguno_ok:
                    lbl_info_doc_fiscal.value = "⚠️ Sin conexión con el servidor de facturación. Pulsa 🔄 para reintentar."
                else:
                    lbl_info_doc_fiscal.value = "⚠️ No hay Facturas TFHKA ni Notas de Entrega pendientes. Emite una desde Facturas."
                lbl_info_doc_fiscal.color = COLOR_EXPENSE
                try:
                    lbl_info_doc_fiscal.update()
                except Exception:
                    pass
            try:
                dropdown_documento_fiscal.update()
            except Exception:
                pass
        except Exception:
            pass

    # Preselección instantánea (0 ms) si se llegó desde Facturas -> "Abonar"
    if isinstance(doc_inicial, dict) and doc_inicial.get("id"):
        _dk_ini = str(doc_inicial["id"])
        docs_pendientes_map[_dk_ini] = doc_inicial
        _num_ini = doc_inicial.get("numero_documento") or "DOC"
        _cli_ini = str(doc_inicial.get("cliente_razon_social_snapshot") or "")[:18]
        _sal_ini = float(doc_inicial.get("saldo_pendiente_bs") or 0)
        dropdown_documento_fiscal.options = [
            ft.dropdown.Option(
                key=_dk_ini,
                text=f"{_num_ini} · {_cli_ini} (Saldo Bs. {formatear_monto_ve(_sal_ini)})",
            )
        ]
        dropdown_documento_fiscal.value = _dk_ini
        _al_seleccionar_doc_fiscal()

    async def _sincronizar_billeteras_bg():
        try:
            from src.services.treasury_service import sincronizar_tesoreria_desde_nube
            ok_s = await asyncio.to_thread(sincronizar_tesoreria_desde_nube, 10)
            if ok_s:
                _refrescar_dropdown_billeteras()
        except Exception:
            pass

    if page and hasattr(page, "run_task"):
        page.run_task(refrescar_tasas_segundo_plano)
        page.run_task(cargar_documentos_pendientes_bg)
        page.run_task(_sincronizar_billeteras_bg)

    return form_container
