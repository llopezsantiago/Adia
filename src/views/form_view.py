import asyncio
from datetime import datetime
import flet as ft
from src.core.session import SessionManager
from src.api.config_remoto import enviar_comprobante_remoto as procesar_comprobante
from src.database.database import guardar_transaccion, limpiar_monto
from src.utils.bcv_module import actualizar_tasas_bcv_red, obtener_tasas_bcv_cache
from src.utils.feedback import mostrar_snackbar, mostrar_alerta
from src.theme.colors import (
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


def crear_formulario_registro(
    page: ft.Page, file_picker: ft.FilePicker = None, ir_a_pestana=None
):
    """Vista de Escaneo de Comprobantes y Registro con diseño Slate/Neobanco."""

    # 1. Obtención de tasas oficiales BCV (desde caché local SQLite para evitar freeze de inicio 0ms)
    tasa_usd_real, tasa_eur_real = obtener_tasas_bcv_cache()
    tasas = {
        "USD": tasa_usd_real if tasa_usd_real > 0 else 56.50,
        "EUR": tasa_eur_real if tasa_eur_real > 0 else 61.20,
    }
    tasa_activa = {"moneda": "USD", "valor": tasas["USD"]}

    borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(12))

    # --- CAMPOS DEL FORMULARIO ---
    txt_monto_bs = ft.TextField(
        label="Monto Bs.",
        value="",
        hint_text="0.00",
        expand=1,
        border=borde_campo,
        text_size=13,
        keyboard_type=ft.KeyboardType.NUMBER,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_monto_usd = ft.TextField(
        label="Monto Convertido (USD)",
        value="$ 0.00",
        expand=1,
        border=borde_campo,
        text_size=13,
        read_only=True,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_tasa_display = ft.Text(
        f"Bs. {tasa_activa['valor']:.2f}",
        size=14,
        weight=ft.FontWeight.BOLD,
        color=COLOR_INCOME,
    )

    txt_fecha = ft.TextField(
        label="Fecha",
        value=datetime.now().strftime("%Y-%m-%d"),
        expand=1,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_referencia = ft.TextField(
        label="Referencia",
        value="",
        hint_text="Nro. de comprobante",
        expand=1,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    txt_origen = ft.TextField(
        label="Nombre / Emisor",
        value="",
        hint_text="Nombre del pagador o cliente",
        border=borde_campo,
        text_size=13,
        prefix_icon=ft.Icons.PERSON_OUTLINE,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    dropdown_banco = ft.Dropdown(
        label="Banco",
        value="Banco de Venezuela",
        expand=1,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option(key="Banco de Venezuela", text="Venezuela (BDV)"),
            ft.dropdown.Option(key="Banco Mercantil", text="Mercantil"),
            ft.dropdown.Option(key="Banesco", text="Banesco"),
            ft.dropdown.Option(key="BBVA Banco Provincial", text="Provincial"),
            ft.dropdown.Option(key="BNC", text="BNC"),
            ft.dropdown.Option(key="Otros / Pago Móvil", text="Otros / Pago Móvil"),
        ],
    )

    dropdown_categoria = ft.Dropdown(
        label="Categoría Contable",
        value=CATEGORIAS_POR_TIPO["Ingreso"][0],
        expand=1,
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
        hint_text="Ej: Pago almuerzo / Venta lote",
        value="",
        expand=1,
        border=borde_campo,
        text_size=13,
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
        try:
            page.update()
        except Exception:
            pass

    dropdown_tipo = ft.Dropdown(
        label="Tipo Flujo",
        value="Ingreso",
        expand=1,
        border=borde_campo,
        text_size=13,
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option(key="Ingreso", text="Ingreso"),
            ft.dropdown.Option(key="Egreso", text="Egreso"),
        ],
        on_select=on_tipo_flujo_cambiado,
    )
    dropdown_tipo.on_change = on_tipo_flujo_cambiado

    # --- RECALCULAR CONVERSIÓN OPTIMIZADO (Sin page.update() para evitar lag al escribir) ---
    def recalcular_conversion(e=None):
        try:
            monto_bs = limpiar_monto(txt_monto_bs.value)
            simbolo = "€ " if tasa_activa["moneda"] == "EUR" else "$ "
            txt_monto_usd.label = f"Monto Convertido ({tasa_activa['moneda']})"

            if tasa_activa["valor"] > 0 and monto_bs > 0:
                calculado = monto_bs / tasa_activa["valor"]
                txt_monto_usd.value = f"{simbolo}{calculado:,.2f}"
            else:
                txt_monto_usd.value = f"{simbolo}0.00"
        except Exception:
            txt_monto_usd.value = "$ 0.00"

        # Actualiza únicamente el control de resultado, sin recalcular todo el DOM de Flet
        try:
            txt_monto_usd.update()
        except Exception:
            pass

    txt_monto_bs.on_change = recalcular_conversion

    # --- SELECTOR DE TASAS (USD / EUR) ---
    def cambiar_tasa(moneda: str):
        tasa_activa["moneda"] = moneda
        tasa_activa["valor"] = tasas[moneda]
        txt_tasa_display.value = f"Bs. {tasa_activa['valor']:.2f}"

        btn_usd.bgcolor = COLOR_ACCENT if moneda == "USD" else COLOR_SURFACE_HIGH
        btn_usd.content.color = "#0B0F19" if moneda == "USD" else ft.Colors.WHITE

        btn_eur.bgcolor = COLOR_ACCENT if moneda == "EUR" else COLOR_SURFACE_HIGH
        btn_eur.content.color = "#0B0F19" if moneda == "EUR" else ft.Colors.WHITE

        recalcular_conversion()
        try:
            btn_usd.update()
            btn_eur.update()
            txt_tasa_display.update()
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

    # --- ESTADO Y PROCESAMIENTO OCR DESBLOQUEADO (ASYNC THREAD) ---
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

                    # ✅ Desacoplado al hilo de fondo para evitar freeze de la UI y ANRs en Android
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

                        recalcular_conversion()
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

    # --- GUARDAR TRANSACCIÓN CON SOPORTE MULTIDIVISA ---
    def confirmar_guardar(e):
        if SessionManager.es_empleado() and not SessionManager.validar_sesion_vigente():
            mostrar_snackbar(page, "⚠️ Tu cuenta de operador se encuentra suspendida.", es_exito=False)
            return
        try:
            ref_val = str(txt_referencia.value or "").strip()
            monto_bs_num = limpiar_monto(txt_monto_bs.value)

            if not ref_val:
                mostrar_snackbar(page, "⚠️ El número de referencia es obligatorio.", es_exito=False)
                return

            if monto_bs_num <= 0:
                mostrar_snackbar(page, "⚠️ Ingrese un monto en Bs. válido mayor a cero.", es_exito=False)
                return

            # Calcular monto en divisas según la tasa activa
            tasa_v = tasa_activa["valor"] if tasa_activa["valor"] > 0 else 1.0
            monto_divisa_num = round(monto_bs_num / tasa_v, 2)

            fecha_val = str(txt_fecha.value or "").strip() or datetime.now().strftime("%Y-%m-%d")
            tipo_sel = dropdown_tipo.value or "Ingreso"
            cats_validas = CATEGORIAS_POR_TIPO.get(tipo_sel, CATEGORIAS_POR_TIPO["Ingreso"])
            cat_sel = dropdown_categoria.value
            if cat_sel not in cats_validas:
                cat_sel = cats_validas[0] if cats_validas else "General"

            sesion_actual = SessionManager.obtener_sesion() or {}
            datos = {
                "fecha": fecha_val,
                "referencia": ref_val,
                "origen": str(txt_origen.value or "").strip() or "No especificado",
                "monto_bs": monto_bs_num,
                "monto_usd": monto_divisa_num,
                "moneda": tasa_activa["moneda"],
                "banco": dropdown_banco.value or "Banco de Venezuela",
                "tipo": tipo_sel,
                "categoria": cat_sel,
                "descripcion": str(txt_descripcion.value or "").strip(),
                "negocio_id": sesion_actual.get("negocio_id"),
                "creado_por_id": sesion_actual.get("usuario_id"),
                "creado_por_rol": sesion_actual.get("rol", "ADMIN"),
            }

            exito, mensaje = guardar_transaccion(datos)
            if exito:
                mostrar_snackbar(page, "✅ Transacción registrada con éxito", es_exito=True)
                # Limpiar formulario para nuevo registro
                txt_referencia.value = ""
                txt_origen.value = ""
                txt_monto_bs.value = ""
                txt_monto_usd.value = "$ 0.00"
                txt_descripcion.value = ""
                dropdown_tipo.value = "Ingreso"
                actualizar_categorias_por_tipo("Ingreso")
                txt_fecha.value = datetime.now().strftime("%Y-%m-%d")
                lbl_estado_ocr.value = "Selecciona una captura para auto-completar los datos"
                lbl_estado_ocr.color = COLOR_TEXT_MUTED
            else:
                mostrar_alerta(page, "Atención", str(mensaje))

            page.update()
        except Exception as ex:
            mostrar_snackbar(page, f"Error al registrar: {ex}", es_exito=False)

    # --- RETORNO DE LA VISTA COMPLETA (ListView Slate) ---
    form_container = ft.ListView(
        expand=True,
        spacing=16,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        controls=[
            # 1. Tarjeta Selección Dinámica de Tasa BCV
            ft.Container(
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.all(14),
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=10,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Text(
                                    "Tasa para Conversión (BCV)",
                                    size=12,
                                    color=COLOR_TEXT_MUTED,
                                    weight=ft.FontWeight.W_600,
                                ),
                                txt_tasa_display,
                            ],
                        ),
                        ft.Row(spacing=8, controls=[btn_usd, btn_eur]),
                    ],
                ),
            ),

            # 2. Tarjeta Cargar y Escanear Comprobante
            ft.Container(
                bgcolor=COLOR_SURFACE_HIGH,
                border_radius=ft.BorderRadius.all(16),
                padding=ft.Padding.all(18),
                border=ft.Border.all(1, COLOR_BORDER),
                content=ft.Column(
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=8,
                    controls=[
                        ft.Icon(ft.Icons.DOCUMENT_SCANNER_ROUNDED, size=34, color=COLOR_ACCENT),
                        ft.Text(
                            "Cargar Comprobante",
                            size=14,
                            weight=ft.FontWeight.BOLD,
                            color=ft.Colors.WHITE,
                        ),
                        progreso_ocr,
                        lbl_estado_ocr,
                        ft.FilledTonalButton(
                            "Buscar Archivo",
                            icon=ft.Icons.IMAGE_SEARCH,
                            on_click=abrir_selector,
                        ),
                    ],
                ),
            ),

            # 3. Datos clasificados y formulario
            ft.Text(
                "Datos extraídos y Clasificación",
                size=13,
                weight=ft.FontWeight.BOLD,
                color=COLOR_TEXT_MUTED,
            ),
            ft.Row([txt_fecha, txt_referencia], spacing=10),
            txt_origen,
            ft.Row([txt_monto_bs, txt_monto_usd], spacing=10),
            ft.Row([dropdown_banco, dropdown_tipo], spacing=10),
            ft.Row([dropdown_categoria, txt_descripcion], spacing=10),

            # 4. Botón de Confirmación
            ft.Container(height=4),
            ft.FilledButton(
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=8,
                    controls=[
                        ft.Icon(ft.Icons.CHECK_CIRCLE, color="#0B0F19"),
                        ft.Text("Confirmar y Guardar", weight=ft.FontWeight.BOLD, color="#0B0F19"),
                    ],
                ),
                style=ft.ButtonStyle(bgcolor=COLOR_ACCENT),
                height=48,
                on_click=confirmar_guardar,
            ),
            ft.Container(height=20),
        ],
    )

    # 5. Tarea en segundo plano para refrescar tasa BCV desde la web oficial sin bloquear UI
    async def refrescar_tasas_segundo_plano():
        try:
            usd, eur = await asyncio.to_thread(actualizar_tasas_bcv_red)
            if usd > 0 and eur > 0:
                tasas["USD"] = usd
                tasas["EUR"] = eur
                tasa_activa["valor"] = tasas[tasa_activa["moneda"]]
                txt_tasa_display.value = f"Bs. {tasa_activa['valor']:.2f}"
                recalcular_conversion()
                try:
                    txt_tasa_display.update()
                except Exception:
                    pass
        except Exception:
            pass

    if page and hasattr(page, "run_task"):
        page.run_task(refrescar_tasas_segundo_plano)

    return form_container
