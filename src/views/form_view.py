import asyncio
from datetime import datetime
import flet as ft
from src.core.session import SessionManager
from src.api.config_remoto import enviar_comprobante_remoto as procesar_comprobante
from src.database.database import guardar_transaccion, limpiar_monto
from src.services.treasury_service import (
    get_wallets_summary,
    deposit_funds,
    withdraw_funds,
)
from src.utils.bcv_module import actualizar_tasas_bcv_red, obtener_tasas_bcv_cache
from src.utils.feedback import mostrar_snackbar, mostrar_alerta
from src.theme.colors import (
    COLOR_BG,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_ACCENT,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_TEXT_MUTED,
    COLOR_BORDER,
    COLOR_BORDER_SUBTLE,
)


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
    page: ft.Page, file_picker: ft.FilePicker = None, ir_a_pestana=None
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
    def cargar_billeteras_disponibles(moneda_filtro: str = None) -> list[dict]:
        try:
            resumen = get_wallets_summary()
            if moneda_filtro:
                return [w for w in resumen if w.get("currency") == moneda_filtro]
            return list(resumen)
        except Exception as ex:
            print(f"⚠️ Error cargando billeteras: {ex}")
            return []

    # Dropdown de Billetera Destino
    dropdown_billetera = ft.Dropdown(
        label="Billetera",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[],
    )

    def actualizar_dropdown_billeteras(modo: str):
        if modo == "pago_movil":
            billeteras = cargar_billeteras_disponibles("VES")
            default_pref = "bank_ves"
        elif modo == "cash_usd":
            billeteras = cargar_billeteras_disponibles("USD")
            default_pref = "cash_usd"
        else:  # digital_usd
            billeteras = cargar_billeteras_disponibles("USD")
            default_pref = "digital_usd"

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
    txt_tasa_header = ft.Text(
        f"1 USD = Bs. {tasa_activa['valor']:.2f}",
        size=10,
        weight=ft.FontWeight.W_600,
        color=COLOR_TEXT_MUTED,
    )

    txt_indicador_reactivo = ft.Text(
        f"≈ $ 0.00 USD (@ {tasa_activa['valor']:.2f})",
        size=12,
        color=COLOR_TEXT_MUTED,
        weight=ft.FontWeight.W_500,
        text_align=ft.TextAlign.CENTER,
    )

    txt_fecha = ft.TextField(
        label="Fecha",
        value=datetime.now().strftime("%Y-%m-%d"),
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        height=48,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_referencia = ft.TextField(
        label="Referencia",
        value="",
        hint_text="Nro. de comprobante (Requerido)",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        height=48,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_origen = ft.TextField(
        label="Cliente / Pagador",
        value="",
        hint_text="Nombre del pagador o cliente",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        height=48,
        dense=True,
        content_padding=14,
        prefix_icon=ft.Icons.PERSON_OUTLINE,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    # 1. Campos para Modo Bs. Pago Móvil
    txt_monto_bs = ft.TextField(
        label="Monto (Bs.)",
        value="",
        hint_text="0.00",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=28,
        text_style=ft.TextStyle(weight=ft.FontWeight.BOLD, color=COLOR_INCOME),
        text_align=ft.TextAlign.CENTER,
        prefix=ft.Text("Bs. ", size=18, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
        height=52,
        dense=True,
        content_padding=14,
        keyboard_type=ft.KeyboardType.NUMBER,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_monto_usd_calc = ft.TextField(
        label="Equivalente ($)",
        value="$ 0.00",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        read_only=True,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
        visible=False,
    )

    # 2. Campos para Modo $ Efectivo / $ Digital
    txt_monto_usd_input = ft.TextField(
        label="Monto ($)",
        value="",
        hint_text="0.00",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=28,
        text_style=ft.TextStyle(weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
        text_align=ft.TextAlign.CENTER,
        prefix=ft.Text("$ ", size=18, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
        height=52,
        dense=True,
        content_padding=14,
        keyboard_type=ft.KeyboardType.NUMBER,
        bgcolor=COLOR_SURFACE_HIGH,
        visible=False,
    )

    txt_monto_bs_equivalente = ft.TextField(
        label="Equivalente (Bs.)",
        value="Bs. 0.00",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        read_only=True,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
    )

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
        border=borde_campo,
        text_size=13,
        height=48,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
        options=list(OPCIONES_BANCOS_VES),
    )

    dropdown_categoria = ft.Dropdown(
        label="Categoría Contable",
        value=CATEGORIAS_POR_TIPO["Ingreso"][0],
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        height=48,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option(key=cat, text=cat)
            for cat in CATEGORIAS_POR_TIPO["Ingreso"]
        ],
    )

    txt_descripcion = ft.TextField(
        label="Descripción Corta",
        hint_text="Ej: Pago almuerzo / Venta",
        value="",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        height=48,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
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
        try:
            dropdown_categoria.update()
        except Exception:
            pass

    dropdown_tipo = ft.Dropdown(
        label="Tipo Flujo",
        value="Ingreso",
        col={"xs": 12, "sm": 12},
        border=borde_campo,
        text_size=13,
        dense=True,
        content_padding=14,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option(key="Ingreso", text="Ingreso"),
            ft.dropdown.Option(key="Egreso", text="Egreso"),
        ],
        on_select=on_tipo_flujo_cambiado,
    )
    dropdown_tipo.on_change = on_tipo_flujo_cambiado

    # --- RECALCULAR CONVERSIONES EN TIEMPO REAL ---
    def recalcular_conversion_bs(e=None):
        """Calcula monto USD cuando se escribe en Bs."""
        try:
            monto_bs = limpiar_monto(txt_monto_bs.value)
            simbolo = "€ " if tasa_activa["moneda"] == "EUR" else "$ "
            txt_monto_usd_calc.label = f"Monto Convertido ({tasa_activa['moneda']})"

            if tasa_activa["valor"] > 0 and monto_bs > 0:
                calculado = monto_bs / tasa_activa["valor"]
                txt_monto_usd_calc.value = f"{simbolo}{calculado:,.2f}"
                txt_indicador_reactivo.value = f"≈ {simbolo}{calculado:,.2f} {tasa_activa['moneda']} (@ {tasa_activa['valor']:.2f})"
            else:
                txt_monto_usd_calc.value = f"{simbolo}0.00"
                txt_indicador_reactivo.value = f"≈ {simbolo}0.00 {tasa_activa['moneda']} (@ {tasa_activa['valor']:.2f})"
        except Exception:
            txt_monto_usd_calc.value = "$ 0.00"
            txt_indicador_reactivo.value = "≈ $ 0.00 USD"

        try:
            txt_monto_usd_calc.update()
            txt_indicador_reactivo.update()
        except Exception:
            pass

    def recalcular_conversion_usd(e=None):
        """Calcula equivalente en Bs. cuando se escribe en USD ($)."""
        try:
            monto_usd = limpiar_monto(txt_monto_usd_input.value)
            if tasa_activa["valor"] > 0 and monto_usd > 0:
                calculado_bs = monto_usd * tasa_activa["valor"]
                txt_monto_bs_equivalente.value = f"Bs. {calculado_bs:,.2f}"
                txt_indicador_reactivo.value = f"≈ Bs. {calculado_bs:,.2f} (@ {tasa_activa['valor']:.2f})"
            else:
                txt_monto_bs_equivalente.value = "Bs. 0.00"
                txt_indicador_reactivo.value = f"≈ Bs. 0.00 (@ {tasa_activa['valor']:.2f})"
        except Exception:
            txt_monto_bs_equivalente.value = "Bs. 0.00"
            txt_indicador_reactivo.value = "≈ Bs. 0.00"

        try:
            txt_monto_bs_equivalente.update()
            txt_indicador_reactivo.update()
        except Exception:
            pass

    txt_monto_bs.on_change = recalcular_conversion_bs
    txt_monto_usd_input.on_change = recalcular_conversion_usd

    # --- SELECTOR DE TASAS (USD / EUR) ---
    def cambiar_tasa(moneda: str):
        tasa_activa["moneda"] = moneda
        tasa_activa["valor"] = tasas[moneda]
        txt_tasa_display.value = f"Bs. {tasa_activa['valor']:.2f}"
        txt_tasa_header.value = f"1 {moneda} = Bs. {tasa_activa['valor']:.2f}"

        btn_usd.bgcolor = COLOR_ACCENT if moneda == "USD" else COLOR_SURFACE_HIGH
        btn_usd.content.color = "#0B0F19" if moneda == "USD" else ft.Colors.WHITE

        btn_eur.bgcolor = COLOR_ACCENT if moneda == "EUR" else COLOR_SURFACE_HIGH
        btn_eur.content.color = "#0B0F19" if moneda == "EUR" else ft.Colors.WHITE

        recalcular_conversion_bs()
        recalcular_conversion_usd()
        try:
            btn_usd.update()
            btn_eur.update()
            txt_tasa_display.update()
            txt_tasa_header.update()
        except Exception:
            pass

    btn_usd = ft.Container(
        content=ft.Text("USD BCV", size=12, weight=ft.FontWeight.BOLD, color="#0B0F19"),
        bgcolor=COLOR_ACCENT,
        padding=ft.Padding.symmetric(horizontal=14, vertical=8),
        border_radius=ft.BorderRadius.all(10),
        ink=True,
        on_click=lambda _: cambiar_tasa("USD"),
    )

    btn_eur = ft.Container(
        content=ft.Text("EUR BCV", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE),
        bgcolor=COLOR_SURFACE_HIGH,
        padding=ft.Padding.symmetric(horizontal=14, vertical=8),
        border_radius=ft.BorderRadius.all(10),
        ink=True,
        on_click=lambda _: cambiar_tasa("EUR"),
    )

    # Tarjeta compacta de cálculo para divisas con tasa BCV activa
    card_calculo_divisas = ft.Container(
        bgcolor=COLOR_SURFACE_HIGH,
        border_radius=ft.BorderRadius.all(12),
        padding=ft.Padding.all(12),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        visible=False,
        content=ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Row(
                            spacing=6,
                            controls=[
                                ft.Icon(ft.Icons.CURRENCY_EXCHANGE_ROUNDED, size=16, color=COLOR_ACCENT),
                                ft.Text("Tasa Oficial BCV", size=11, color=COLOR_TEXT_MUTED, weight=ft.FontWeight.W_500),
                            ],
                        ),
                        txt_tasa_display,
                    ],
                ),
                ft.Row(spacing=8, controls=[btn_usd, btn_eur]),
                txt_monto_bs_equivalente,
            ],
        ),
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
            )

            archivos = res if isinstance(res, list) else getattr(res, "files", [])
            if archivos and len(archivos) > 0:
                archivo = archivos[0]
                ruta_archivo = getattr(archivo, "path", str(archivo))

                if ruta_archivo:
                    progreso_ocr.visible = True
                    lbl_estado_ocr.value = "Analizando comprobante en servidor OCR..."
                    lbl_estado_ocr.color = COLOR_ACCENT
                    page.update()

                    resultado_ocr = await asyncio.to_thread(procesar_comprobante, ruta_archivo)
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

    # --- CONTENEDOR OCR COMPACTO (PAGO MÓVIL) ---
    card_ocr = ft.Container(
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(12),
        padding=ft.Padding.all(12),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.35, COLOR_ACCENT)),
        visible=True,
        content=ft.Row(
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Container(
                    width=38,
                    height=38,
                    border_radius=ft.BorderRadius.all(10),
                    bgcolor=ft.Colors.with_opacity(0.12, COLOR_ACCENT),
                    alignment=ft.Alignment(0, 0),
                    content=ft.Icon(ft.Icons.DOCUMENT_SCANNER_ROUNDED, color=COLOR_ACCENT, size=20),
                ),
                ft.Column(
                    spacing=2,
                    expand=True,
                    controls=[
                        ft.Text(
                            "Auto-completar Comprobante",
                            size=12,
                            weight=ft.FontWeight.BOLD,
                            color=ft.Colors.WHITE,
                        ),
                        lbl_estado_ocr,
                        progreso_ocr,
                    ],
                ),
                ft.FilledTonalButton(
                    "Subir Captura",
                    icon=ft.Icons.IMAGE_SEARCH,
                    style=ft.ButtonStyle(
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(8)),
                    ),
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

        if modo == "pago_movil":
            card_ocr.visible = True
            txt_monto_bs.visible = True
            txt_monto_usd_calc.visible = True
            txt_monto_usd_input.visible = False
            card_calculo_divisas.visible = False
            dropdown_banco.visible = True
            dropdown_banco.label = "Banco Emisor"
            dropdown_banco.options = list(OPCIONES_BANCOS_VES)
            dropdown_banco.value = "Banco de Venezuela"
            txt_referencia.hint_text = "Nro. comprobante (Requerido)"
            txt_origen.label = "Cliente / Pagador"
            txt_origen.hint_text = "Nombre del pagador o cliente"
        elif modo == "cash_usd":
            card_ocr.visible = False
            txt_monto_bs.visible = False
            txt_monto_usd_calc.visible = False
            txt_monto_usd_input.visible = True
            card_calculo_divisas.visible = True
            dropdown_banco.visible = False
            txt_referencia.hint_text = "Nro. recibo (Opcional)"
            txt_origen.label = "Cliente / Pagador"
            txt_origen.hint_text = "Nombre del cliente en caja"
            recalcular_conversion_usd()
        else:  # digital_usd
            card_ocr.visible = False
            txt_monto_bs.visible = False
            txt_monto_usd_calc.visible = False
            txt_monto_usd_input.visible = True
            card_calculo_divisas.visible = True
            dropdown_banco.visible = True
            dropdown_banco.label = "Plataforma"
            dropdown_banco.options = list(OPCIONES_DIGITAL_USD)
            dropdown_banco.value = "Zelle"
            txt_referencia.hint_text = "ID confirmación (Opcional)"
            txt_origen.label = "Cliente / Pagador"
            txt_origen.hint_text = "Nombre o correo del pagador"
            recalcular_conversion_usd()

        try:
            page.update()
        except Exception:
            pass

    # --- SELECTOR SEGMENTADO DE TIPO DE COBRO ---
    seg_tipo_cobro = ft.SegmentedButton(
        selected=["pago_movil"],
        allow_empty_selection=False,
        allow_multiple_selection=False,
        show_selected_icon=False,
        segments=[
            ft.Segment(
                value="pago_movil",
                label=ft.Text("Bs. Pago Móvil", size=11, weight=ft.FontWeight.BOLD),
                icon=ft.Icon(ft.Icons.PHONE_ANDROID_ROUNDED, size=15),
            ),
            ft.Segment(
                value="cash_usd",
                label=ft.Text("$ Efectivo", size=11, weight=ft.FontWeight.BOLD),
                icon=ft.Icon(ft.Icons.PAYMENTS_OUTLINED, size=15),
            ),
            ft.Segment(
                value="digital_usd",
                label=ft.Text("$ Digital", size=11, weight=ft.FontWeight.BOLD),
                icon=ft.Icon(ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED, size=15),
            ),
        ],
        on_change=al_cambiar_tipo_cobro,
    )

    # --- CONFIRMAR Y GUARDAR COBRO MULTIDIVISA ---
    def confirmar_guardar(e):
        if SessionManager.es_empleado() and not SessionManager.validar_sesion_vigente():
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
                monto_operacion = monto_usd_num
                moneda_op = "USD"
                banco_op = "Caja Efectivo USD"

            else:  # digital_usd
                monto_usd_num = limpiar_monto(txt_monto_usd_input.value)
                if monto_usd_num <= 0:
                    mostrar_snackbar(page, "⚠️ Ingrese un monto en USD ($) válido mayor a cero.", es_exito=False)
                    return

                if not ref_val:
                    ref_val = f"DIG-{datetime.now().strftime('%y%m%d%H%M%S')}"

                monto_bs_num = round(monto_usd_num * tasa_v, 2)
                monto_operacion = monto_usd_num
                moneda_op = "USD"
                banco_op = dropdown_banco.value or "Zelle / Digital"

            # 2. Billetera destino
            wallet_id = dropdown_billetera.value
            if not wallet_id:
                # Billetera por defecto como fallback seguro
                wallet_id = "4087c3c5-917c-5da1-b3a1-16c12094f031" if moneda_op == "VES" else (
                    "e1280414-e6b7-532d-b0d8-ab52a56aa8bb" if modo == "cash_usd" else "ca708537-134f-5183-b432-a16281087f11"
                )

            fecha_val = str(txt_fecha.value or "").strip() or datetime.now().strftime("%Y-%m-%d")
            tipo_sel = dropdown_tipo.value or "Ingreso"
            cats_validas = CATEGORIAS_POR_TIPO.get(tipo_sel, CATEGORIAS_POR_TIPO["Ingreso"])
            cat_sel = dropdown_categoria.value
            if cat_sel not in cats_validas:
                cat_sel = cats_validas[0] if cats_validas else "Ventas / Facturación"

            sesion_actual = SessionManager.obtener_sesion() or {}
            datos = {
                "fecha": fecha_val,
                "referencia": ref_val,
                "origen": str(txt_origen.value or "").strip() or ("Cliente Mostrador" if modo != "pago_movil" else "No especificado"),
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

            # 3. Guardar la venta en la base de datos local
            exito, mensaje = guardar_transaccion(datos)
            if not exito:
                mostrar_alerta(page, "Atención", str(mensaje))
                return

            # 4. Actualizar inmediatamente el balance de la billetera afectada vía TreasuryService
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
            except Exception as ex_b:
                print(f"⚠️ Error actualizando balance de tesorería: {ex_b}")

            # 5. Feedback al usuario con saldo en tiempo real
            if res_billetera and res_billetera.get("success"):
                nom_b = res_billetera.get("wallet_name", "Billetera")
                nuevo_sal = res_billetera.get("new_balance", 0.0)
                mon_b = res_billetera.get("currency", moneda_op)
                simbolo_sal = "$" if mon_b == "USD" else "Bs."
                mostrar_snackbar(
                    page,
                    f"✅ Cobro registrado con éxito. Saldo {nom_b}: {simbolo_sal} {nuevo_sal:,.2f}",
                    es_exito=True,
                )
            else:
                mostrar_snackbar(page, "✅ Transacción registrada con éxito", es_exito=True)

            # 6. Limpieza para nuevo cobro y actualización del dropdown de billeteras
            txt_referencia.value = ""
            txt_origen.value = ""
            txt_monto_bs.value = ""
            txt_monto_usd_calc.value = "$ 0.00"
            txt_monto_usd_input.value = ""
            txt_monto_bs_equivalente.value = "Bs. 0.00"
            txt_indicador_reactivo.value = f"≈ $ 0.00 USD (@ {tasa_activa['valor']:.2f})"
            txt_descripcion.value = ""
            dropdown_tipo.value = "Ingreso"
            actualizar_categorias_por_tipo("Ingreso")
            txt_fecha.value = datetime.now().strftime("%Y-%m-%d")
            lbl_estado_ocr.value = "Selecciona una captura para auto-completar los datos"
            lbl_estado_ocr.color = COLOR_TEXT_MUTED
            actualizar_dropdown_billeteras(modo)

            page.update()

        except Exception as ex:
            mostrar_snackbar(page, f"Error al registrar cobro: {ex}", es_exito=False)

    # --- TARJETA PRINCIPAL DESTACADA: MONTO Y DESTINO (ESTILO NEOBANCO / POS) ---
    card_hero_monto = ft.Container(
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(16),
        padding=ft.Padding.all(14),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        content=ft.Column(
            spacing=12,
            controls=[
                # Cabecera de sección con tasa BCV activa en chip
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Row(
                            spacing=6,
                            controls=[
                                ft.Icon(ft.Icons.POINT_OF_SALE_ROUNDED, size=16, color=COLOR_ACCENT),
                                ft.Text("MONTO Y DESTINO", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                            ],
                        ),
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                            border_radius=ft.BorderRadius.all(6),
                            bgcolor=COLOR_SURFACE_HIGH,
                            content=txt_tasa_header,
                        ),
                    ],
                ),
                # Selector Segmentado de Moneda
                seg_tipo_cobro,
                # Contenedor Hero de Monto Grande e Indicador Reactivo
                ft.Container(
                    bgcolor=COLOR_SURFACE_HIGH,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(vertical=8, horizontal=12),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    content=ft.Column(
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=4,
                        controls=[
                            txt_monto_bs,
                            txt_monto_usd_calc,
                            txt_monto_usd_input,
                            txt_indicador_reactivo,
                        ],
                    ),
                ),
                # Tarjeta de Cálculo para Divisas (BCV)
                card_calculo_divisas,
                # Selector Estilizado de Billetera Receptora
                dropdown_billetera,
            ],
        ),
    )

    # --- TARJETA SECUNDARIA ÚNICA DE DATOS DEL PAGO Y CLASIFICACIÓN ---
    card_detalles_cobro = ft.Container(
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(16),
        padding=ft.Padding.all(14),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        content=ft.Column(
            spacing=12,
            controls=[
                ft.Row(
                    spacing=6,
                    controls=[
                        ft.Icon(ft.Icons.RECEIPT_LONG_ROUNDED, size=16, color=COLOR_ACCENT),
                        ft.Text("DATOS DEL PAGO", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT),
                    ],
                ),
                dropdown_banco,
                txt_origen,
                txt_referencia,
                txt_fecha,
                ft.Divider(color=COLOR_BORDER_SUBTLE, height=8),
                ft.Row(
                    spacing=6,
                    controls=[
                        ft.Icon(ft.Icons.CATEGORY_OUTLINED, size=15, color=COLOR_TEXT_MUTED),
                        ft.Text("CLASIFICACIÓN (OPCIONAL)", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                    ],
                ),
                dropdown_tipo,
                dropdown_categoria,
                txt_descripcion,
            ],
        ),
    )

    # --- BOTÓN DE ACCIÓN INFERIOR DESTACADO ---
    btn_confirmar_cobro = ft.FilledButton(
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=8,
            controls=[
                ft.Icon(ft.Icons.CHECK_CIRCLE, color="#0B0F19", size=20),
                ft.Text("Confirmar y Registrar Cobro", weight=ft.FontWeight.BOLD, color="#0B0F19", size=14),
            ],
        ),
        style=ft.ButtonStyle(
            bgcolor=COLOR_ACCENT,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
        ),
        height=50,
        on_click=confirmar_guardar,
    )

    # --- CONTENEDOR MÓVIL CENTRALIZADO (ESTILO APP NATIVA, MAX 480PX) ---
    ancho_formulario = 480
    if page:
        ancho_pantalla = getattr(page, "width", None) or (
            getattr(getattr(page, "window", None), "width", None)
        )
        if ancho_pantalla and ancho_pantalla < 480:
            ancho_formulario = None

    form_container = ft.Container(
        alignment=ft.Alignment(0, -1),
        expand=True,
        content=ft.Container(
            width=ancho_formulario,
            expand=True if ancho_formulario is None else False,
            content=ft.ListView(
                expand=True,
                spacing=14,
                padding=ft.Padding.symmetric(horizontal=14, vertical=12),
                controls=[
                    card_hero_monto,
                    card_ocr,
                    card_detalles_cobro,
                    ft.Container(height=4),
                    btn_confirmar_cobro,
                    ft.Container(height=36),
                ],
            ),
        ),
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

    if page and hasattr(page, "run_task"):
        page.run_task(refrescar_tasas_segundo_plano)

    return form_container
