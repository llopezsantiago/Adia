# src/views/dashboard_view.py
"""Vista unificada de Movimientos, Dashboard y Liquidez de Tesorería.

Conecta directamente con `treasury_service.get_wallets_summary()` para reportar
saldos reales en caja/cuentas, separando la liquidez disponible de las ventas del día.
"""

import asyncio
from datetime import datetime
import flet as ft
from src.core.session import SessionManager
from src.services.auth_service import cerrar_sesion_activa
from src.database.database import (
    obtener_todas_las_transacciones,
    obtener_transacciones_turno,
    obtener_resumen_turno_empleado,
    sincronizar_transacciones_remotas_a_local,
    limpiar_monto,
)
from src.services.treasury_service import get_wallets_summary
from src.utils.bcv_module import obtener_tasas_bcv_cache
from src.components.kpi_card import MobileKPICard
from src.components.transaction_card import MobileTransaccion
from src.utils.excel_exporter import generar_reporte_excel
from src.utils.feedback import mostrar_snackbar, cerrar_dialogo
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


def crear_vista_dashboard(
    page: ft.Page,
    file_picker: ft.FilePicker = None,
    ir_a_pestana=None,
    on_logout=None,
):
    """Vista unificada de Movimientos y Dashboard con KPIs financieros de tesorería y turno."""

    es_empleado = SessionManager.es_empleado()
    sesion = SessionManager.obtener_sesion() or {}
    emp_id = sesion.get("usuario_id", 0)
    negocio_id = sesion.get("negocio_id", 1)
    codigo_negocio = sesion.get("codigo_negocio", "")
    nombre_usuario = sesion.get("nombre_usuario", "Usuario")
    fecha_hoy = datetime.now().strftime("%Y-%m-%d")

    # ==========================================
    # CÁLCULO DE MÉTRICAS DE TESORERÍA (BILLETERAS)
    # ==========================================
    def calcular_metricas_tesoreria() -> dict:
        try:
            resumen_w = get_wallets_summary()
        except Exception as ex:
            print(f"⚠️ Error al consultar billeteras en dashboard: {ex}")
            resumen_w = []

        tasa_usd_bcv, _ = obtener_tasas_bcv_cache()
        if tasa_usd_bcv <= 0:
            tasa_usd_bcv = 56.50

        cash_usd = 0.0
        dig_usd = 0.0
        bank_ves = 0.0

        for w in resumen_w:
            t_w = w.get("type")
            b_w = float(w.get("balance", 0.0) or 0.0)
            if t_w == "cash_usd":
                cash_usd = b_w
            elif t_w == "digital_usd":
                dig_usd = b_w
            elif t_w == "bank_ves":
                bank_ves = b_w

        tot_usd = round(cash_usd + dig_usd, 2)
        ves_en_usd = round(bank_ves / tasa_usd_bcv, 2) if tasa_usd_bcv > 0 else 0.0
        patrimonio_usd = round(tot_usd + ves_en_usd, 2)

        return {
            "cash_usd": cash_usd,
            "digital_usd": dig_usd,
            "bank_ves": bank_ves,
            "total_usd": tot_usd,
            "tasa_bcv": tasa_usd_bcv,
            "ves_en_usd": ves_en_usd,
            "patrimonio_usd": patrimonio_usd,
        }

    metricas_tesoreria = calcular_metricas_tesoreria()

    # ==========================================
    # CONSTRUCCIÓN DE TARJETAS KPIS SEGÚN ROL
    # ==========================================
    if es_empleado:
        # Métricas del turno del operador actual
        todas_las_transacciones = obtener_transacciones_turno(emp_id, negocio_id=negocio_id)
        resumen_turno = obtener_resumen_turno_empleado(emp_id, negocio_id=negocio_id)

        card_kpi_1 = MobileKPICard(
            "Comprobantes",
            f"{resumen_turno['total_comprobantes']}",
            "Registrados en Turno",
            ft.Icons.DOCUMENT_SCANNER,
            COLOR_ACCENT,
        )
        card_kpi_2 = MobileKPICard(
            "Total en Bs.",
            f"Bs. {resumen_turno['total_bs']:,.2f}",
            "Mi Turno",
            ft.Icons.ARROW_DOWNWARD,
            COLOR_INCOME,
        )
        card_kpi_3 = MobileKPICard(
            "Total en Divisa",
            f"${resumen_turno['total_usd']:,.2f}",
            "Equivalente USD",
            ft.Icons.ATTACH_MONEY,
            COLOR_INCOME,
        )
        tarjeta_ventas_hoy = None
        chips_billeteras_row = None
    else:
        # Administrador / Dueño: KPIs de Liquidez Real y Arqueo Consolidado (Estructura Arqueo Tesorería FX)
        todas_las_transacciones = obtener_todas_las_transacciones(negocio_id)

        # Fila 1: Dos tarjetas 50/50: Caja Efectivo USD y Zelle / Digital USD
        card_kpi_1 = MobileKPICard(
            "Caja Efectivo USD",
            f"${metricas_tesoreria['cash_usd']:,.2f}",
            f"Total: ${metricas_tesoreria['total_usd']:,.2f}",
            ft.Icons.PAYMENTS_ROUNDED,
            COLOR_INCOME,
            on_click=lambda _: ir_a_pestana(2) if ir_a_pestana else None,
        )
        card_kpi_1.data = {"tipo": "usd_disponible", "valor": metricas_tesoreria["total_usd"]}

        card_kpi_3 = MobileKPICard(
            "Zelle / Digital USD",
            f"${metricas_tesoreria['digital_usd']:,.2f}",
            f"Patrimonio: ${metricas_tesoreria['patrimonio_usd']:,.2f}",
            ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED,
            COLOR_ACCENT,
            on_click=lambda _: ir_a_pestana(2) if ir_a_pestana else None,
        )
        card_kpi_3.data = {"tipo": "patrimonio_usd", "valor": metricas_tesoreria["patrimonio_usd"]}

        # Fila 2: Tarjeta horizontal completa: Banco VES (Pago Móvil)
        card_kpi_2 = MobileKPICard(
            "Banco VES (Pago Móvil)",
            f"Bs. {metricas_tesoreria['bank_ves']:,.2f}",
            f"≈ ${metricas_tesoreria['ves_en_usd']:,.2f} (@ {metricas_tesoreria['tasa_bcv']:.2f})",
            ft.Icons.ACCOUNT_BALANCE_ROUNDED,
            ft.Colors.AMBER_400,
            horizontal=True,
            on_click=lambda _: ir_a_pestana(2) if ir_a_pestana else None,
        )
        card_kpi_2.data = {"tipo": "bank_ves", "valor": metricas_tesoreria["bank_ves"]}

        # 2. Resumen Rápido de Billeteras (Desglose Compacto e Interactivo)
        def formatear_monto_chip(monto: float, moneda: str = "USD") -> str:
            simbolo = "$" if moneda == "USD" else "Bs."
            if monto >= 1_000_000:
                return f"{simbolo} {monto / 1_000_000:.1f}M"
            elif monto >= 10_000:
                return f"{simbolo} {monto / 1_000:.1f}K"
            elif monto >= 1_000:
                return f"{simbolo} {monto:,.0f}"
            else:
                return f"{simbolo} {monto:,.2f}"

        txt_chip_efectivo = ft.Text(formatear_monto_chip(metricas_tesoreria['cash_usd'], "USD"), size=11, color=ft.Colors.WHITE, weight=ft.FontWeight.BOLD)
        txt_chip_zelle = ft.Text(formatear_monto_chip(metricas_tesoreria['digital_usd'], "USD"), size=11, color=ft.Colors.WHITE, weight=ft.FontWeight.BOLD)
        txt_chip_banco = ft.Text(formatear_monto_chip(metricas_tesoreria['bank_ves'], "VES"), size=11, color=ft.Colors.WHITE, weight=ft.FontWeight.BOLD)

        def crear_chip_billetera(etiqueta: str, txt_control: ft.Text, icono: str, color_ico: str):
            return ft.Container(
                expand=True,
                bgcolor=COLOR_SURFACE,
                padding=ft.Padding.symmetric(horizontal=6, vertical=6),
                border_radius=ft.BorderRadius.all(10),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                ink=True,
                tooltip="Toca para gestionar en Tesorería FX",
                on_click=lambda _: ir_a_pestana(2) if ir_a_pestana else None,
                content=ft.Row(
                    spacing=5,
                    alignment=ft.MainAxisAlignment.CENTER,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Icon(icono, color=color_ico, size=15),
                        ft.Column(
                            spacing=1,
                            tight=True,
                            controls=[
                                ft.Text(etiqueta, size=9, color=COLOR_TEXT_MUTED, weight=ft.FontWeight.W_500, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                txt_control,
                            ],
                        ),
                    ],
                ),
            )

        chips_billeteras_row = ft.Row(
            spacing=8,
            controls=[
                crear_chip_billetera("Efectivo", txt_chip_efectivo, ft.Icons.PAYMENTS_ROUNDED, COLOR_INCOME),
                crear_chip_billetera("Zelle", txt_chip_zelle, ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED, COLOR_ACCENT),
                crear_chip_billetera("Banco VES", txt_chip_banco, ft.Icons.ACCOUNT_BALANCE_ROUNDED, ft.Colors.AMBER_400),
            ],
        )

        # 3. Separación Clara: Volumen de Ventas Cobradas del Día (Hoy)
        ventas_hoy = [
            t for t in todas_las_transacciones
            if str(t.get("fecha", "")).startswith(fecha_hoy) and t.get("tipo") == "Ingreso"
        ]
        tot_v_hoy_bs = sum(limpiar_monto(t.get("monto_bs", 0)) for t in ventas_hoy)
        tot_v_hoy_usd = sum(limpiar_monto(t.get("monto_usd", 0)) for t in ventas_hoy)

        txt_ventas_hoy_bs = ft.Text(f"+ Bs. {tot_v_hoy_bs:,.2f}", size=13, weight=ft.FontWeight.BOLD, color=COLOR_INCOME)
        txt_ventas_hoy_usd = ft.Text(f"+ ${tot_v_hoy_usd:,.2f}", size=11, color=COLOR_TEXT_MUTED, weight=ft.FontWeight.W_500)
        txt_ventas_hoy_conteo = ft.Text(f"{len(ventas_hoy)} comprobantes registrados", size=10, color=COLOR_TEXT_MUTED)

        tarjeta_ventas_hoy = ft.Container(
            bgcolor=COLOR_SURFACE,
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Row(
                        spacing=10,
                        controls=[
                            ft.Container(
                                width=34,
                                height=34,
                                border_radius=ft.BorderRadius.all(10),
                                bgcolor=ft.Colors.with_opacity(0.12, COLOR_INCOME),
                                alignment=ft.Alignment(0, 0),
                                content=ft.Icon(ft.Icons.POINT_OF_SALE_ROUNDED, color=COLOR_INCOME, size=18),
                            ),
                            ft.Column(
                                spacing=1,
                                controls=[
                                    ft.Text("Ventas Cobradas Hoy", size=11, weight=ft.FontWeight.W_600, color=ft.Colors.WHITE),
                                    txt_ventas_hoy_conteo,
                                ],
                            ),
                        ],
                    ),
                    ft.Column(
                        horizontal_alignment=ft.CrossAxisAlignment.END,
                        spacing=1,
                        controls=[
                            txt_ventas_hoy_bs,
                            txt_ventas_hoy_usd,
                        ],
                    ),
                ],
            ),
        )

    # Contenedor dinámico de la lista de transacciones
    columna_transacciones = ft.Column(spacing=10)

    # Lista mutable de transacciones filtradas para render y exportación Excel
    transacciones_filtradas = list(todas_las_transacciones)

    # Modal de detalle de transacción
    def ver_detalle_transaccion(t):
        simbolo = "€" if str(t.get("moneda", "USD")).upper() == "EUR" else "$"
        monto_bs_val = limpiar_monto(t.get("monto_bs", 0))
        monto_div_val = limpiar_monto(t.get("monto_usd", 0))
        estado_conc = str(t.get("estado_conciliacion", "PENDIENTE")).upper()

        color_estado = COLOR_TEXT_MUTED
        if estado_conc == "CONCILIADO":
            color_estado = COLOR_INCOME
        elif estado_conc == "NO_ACREDITADO":
            color_estado = COLOR_EXPENSE

        desc_val = str(t.get("descripcion", "")).strip()
        detalles_controles = [
            ft.Text(f"Banco / Canal: {t.get('banco', 'Banco')}", size=13),
            ft.Text(f"Fecha: {t.get('fecha', '')}", size=13),
            ft.Text(f"Origen / Emisor: {t.get('origen', 'N/A')}", size=13),
            ft.Text(f"Tipo: {t.get('tipo', 'Ingreso')}", size=13),
            ft.Text(f"Categoría: {t.get('categoria', 'General')}", size=13),
            ft.Row(
                [
                    ft.Text("Auditoría Bancaria: ", size=13),
                    ft.Text(estado_conc, size=13, weight=ft.FontWeight.BOLD, color=color_estado),
                ],
                spacing=4,
            ),
        ]
        if desc_val:
            detalles_controles.append(ft.Text(f"Descripción: {desc_val}", size=13))

        detalles_controles.extend([
            ft.Divider(height=1),
            ft.Text(f"Monto Bs: Bs. {monto_bs_val:,.2f}", size=14, weight=ft.FontWeight.BOLD),
            ft.Text(f"Monto Divisa: {simbolo}{monto_div_val:,.2f} ({t.get('moneda', 'USD')})", size=13, color=COLOR_ACCENT),
        ])

        dlg = ft.AlertDialog(
            title=ft.Text(f"Transacción #{t.get('referencia', '')}", weight=ft.FontWeight.BOLD),
            content=ft.Column(tight=True, spacing=8, controls=detalles_controles),
            actions=[
                ft.FilledButton(
                    "Cerrar",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                    on_click=lambda _: cerrar_dialogo(page, dlg),
                )
            ],
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(dlg)
        else:
            page.open(dlg)

    def renderizar_lista(transacciones_a_mostrar):
        if not transacciones_a_mostrar:
            columna_transacciones.controls = [
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Icon(ft.Icons.SEARCH_OFF_ROUNDED, size=40, color=COLOR_TEXT_MUTED),
                            ft.Text(
                                "No se encontraron movimientos con los filtros seleccionados",
                                size=13,
                                color=COLOR_TEXT_MUTED,
                                text_align=ft.TextAlign.CENTER,
                            ),
                        ],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=8,
                    ),
                    padding=ft.Padding.symmetric(vertical=30),
                    alignment=ft.Alignment(0, 0),
                )
            ]
        else:
            controles_tarjetas = []
            for t in transacciones_a_mostrar:
                monto_bs_val = limpiar_monto(t.get("monto_bs", 0))
                monto_usd_val = limpiar_monto(t.get("monto_usd", 0))
                moneda_t = str(t.get("moneda", "USD")).upper()
                tipo_cobro_t = str(t.get("tipo_cobro", "")).lower()
                banco_t = str(t.get("banco", "Banco"))
                banco_lower = banco_t.lower()
                es_ingreso = (t.get("tipo", "Ingreso") == "Ingreso")
                prefijo = "+" if es_ingreso else "-"

                # Detección inteligente de cobro originado en USD (Efectivo / Zelle / etc.)
                es_usd_original = (
                    moneda_t == "USD"
                    or tipo_cobro_t in ("cash_usd", "digital_usd")
                    or "efectivo" in banco_lower
                    or "zelle" in banco_lower
                    or "paypal" in banco_lower
                    or "binance" in banco_lower
                    or "zinli" in banco_lower
                    or (monto_usd_val > 0 and monto_bs_val == 0)
                )

                if es_usd_original and monto_usd_val > 0:
                    # Enfatizar monto USD en grande y el contravalor en Bs. discreto
                    monto_principal = f"{prefijo}${monto_usd_val:,.2f} USD"
                    monto_secundario = f"≈ Bs. {monto_bs_val:,.2f}" if monto_bs_val > 0 else "USD Directo"
                else:
                    simbolo_div = "€" if moneda_t == "EUR" else "$"
                    monto_principal = f"{prefijo}Bs. {monto_bs_val:,.2f}"
                    monto_secundario = f"≈ {simbolo_div}{monto_usd_val:,.2f}" if monto_usd_val > 0 else f"{simbolo_div}0.00"

                controles_tarjetas.append(
                    MobileTransaccion(
                        banco=banco_t,
                        ref=str(t.get("referencia", "")),
                        fecha=str(t.get("fecha", "")),
                        bs=f"{monto_bs_val:,.2f}",
                        usd=f"${monto_usd_val:,.2f}",
                        es_ingreso=es_ingreso,
                        on_click=lambda _, trans=t: ver_detalle_transaccion(trans),
                        descripcion=str(t.get("descripcion", "")).strip(),
                        monto_principal=monto_principal,
                        monto_secundario=monto_secundario,
                        cliente=str(t.get("origen", "")).strip(),
                        tipo_cobro=tipo_cobro_t,
                    )
                )
            columna_transacciones.controls = controles_tarjetas

    # --- CONTROLES DE FILTRADO AVANZADO ---
    borde_campo = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(12))

    txt_buscar = ft.TextField(
        hint_text="Buscar por referencia, banco, emisor...",
        prefix_icon=ft.Icons.SEARCH,
        expand=True,
        border=borde_campo,
        text_size=13,
        dense=True,
        bgcolor=COLOR_SURFACE_HIGH,
    )

    dropdown_filtro_tipo = ft.Dropdown(
        label="Tipo",
        border=borde_campo,
        dense=True,
        text_size=12,
        value="Todos",
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option("Todos"),
            ft.dropdown.Option("Ingreso"),
            ft.dropdown.Option("Egreso"),
        ],
        expand=2,
    )

    dropdown_filtro_banco = ft.Dropdown(
        label="Banco / Canal",
        border=borde_campo,
        dense=True,
        text_size=12,
        value="Todos",
        bgcolor=COLOR_SURFACE_HIGH,
        options=[
            ft.dropdown.Option("Todos"),
            ft.dropdown.Option("Banco de Venezuela"),
            ft.dropdown.Option("Banco Mercantil"),
            ft.dropdown.Option("Banesco"),
            ft.dropdown.Option("BBVA Banco Provincial"),
            ft.dropdown.Option("BNC"),
            ft.dropdown.Option("Caja Efectivo USD"),
            ft.dropdown.Option("Zelle"),
            ft.dropdown.Option("Otros / Pago Móvil"),
        ],
        expand=3,
    )

    lbl_contador = ft.Text(
        f"Registros: {len(todas_las_transacciones)}",
        size=12,
        color=COLOR_TEXT_MUTED,
    )

    txt_btn_excel = ft.Text(
        f"EXPORTAR FILTRADOS A EXCEL ({len(todas_las_transacciones)})",
        color="#0B0F19",
        weight=ft.FontWeight.BOLD,
        size=12,
    )

    def coincide_banco(t_banco_val, filtro_val):
        if not filtro_val or filtro_val == "Todos":
            return True
        tb = str(t_banco_val or "").strip().lower()
        sb = str(filtro_val).strip().lower()
        if tb == sb or sb in tb or tb in sb:
            return True

        alias_map = {
            "banco de venezuela": ["venezuela", "bdv"],
            "banco mercantil": ["mercantil"],
            "banesco": ["banesco"],
            "bbva banco provincial": ["provincial", "bbva"],
            "bnc": ["banco nacional de credito", "credito"],
            "caja efectivo usd": ["efectivo", "caja"],
            "zelle": ["zelle", "digital"],
            "otros / pago móvil": ["otros", "otro", "pago movil", "pagomovil", "pago móvil"],
        }
        for alias in alias_map.get(sb, []):
            if alias in tb or tb in alias:
                return True
        return False

    def aplicar_filtros(e=None):
        nonlocal transacciones_filtradas
        query = (txt_buscar.value or "").strip().lower()
        t_sel = dropdown_filtro_tipo.value or "Todos"
        b_sel = dropdown_filtro_banco.value or "Todos"

        transacciones_filtradas = []
        for t in todas_las_transacciones:
            ref = str(t.get("referencia", "")).lower()
            origen = str(t.get("origen", "")).lower()
            banco = str(t.get("banco", "")).lower()
            cat = str(t.get("categoria", "")).lower()
            fecha = str(t.get("fecha", "")).lower()
            desc = str(t.get("descripcion", "")).lower()

            coincide_q = (
                not query
                or query in ref
                or query in origen
                or query in banco
                or query in cat
                or query in fecha
                or query in desc
            )
            coincide_tipo = (t_sel == "Todos") or (t.get("tipo") == t_sel)
            c_banco = coincide_banco(t.get("banco"), b_sel)

            if coincide_q and coincide_tipo and c_banco:
                transacciones_filtradas.append(t)

        lbl_contador.value = f"Mostrando {len(transacciones_filtradas)} de {len(todas_las_transacciones)}"
        txt_btn_excel.value = f"EXPORTAR FILTRADOS A EXCEL ({len(transacciones_filtradas)})"
        renderizar_lista(transacciones_filtradas)
        try:
            columna_transacciones.update()
            lbl_contador.update()
            txt_btn_excel.update()
        except Exception:
            pass

    def on_filtro_tipo_select(e=None):
        if e and getattr(e, "data", None):
            dropdown_filtro_tipo.value = e.data
        aplicar_filtros()

    def on_filtro_banco_select(e=None):
        if e and getattr(e, "data", None):
            dropdown_filtro_banco.value = e.data
        aplicar_filtros()

    txt_buscar.on_change = aplicar_filtros
    dropdown_filtro_tipo.on_select = on_filtro_tipo_select
    dropdown_filtro_tipo.on_change = on_filtro_tipo_select
    dropdown_filtro_banco.on_select = on_filtro_banco_select
    dropdown_filtro_banco.on_change = on_filtro_banco_select

    def limpiar_filtros(e):
        txt_buscar.value = ""
        dropdown_filtro_tipo.value = "Todos"
        dropdown_filtro_banco.value = "Todos"
        aplicar_filtros()
        try:
            txt_buscar.update()
            dropdown_filtro_tipo.update()
            dropdown_filtro_banco.update()
        except Exception:
            pass

    # --- RECARGA REACTIVA DE DATOS Y BILLETERAS ---
    def recargar_datos_completos(e=None):
        """Recarga en tiempo real los saldos de tesorería y transacciones."""
        nonlocal metricas_tesoreria, todas_las_transacciones
        metricas_tesoreria = calcular_metricas_tesoreria()

        if es_empleado:
            todas_las_transacciones = obtener_transacciones_turno(emp_id, negocio_id=negocio_id)
            res_t = obtener_resumen_turno_empleado(emp_id, negocio_id=negocio_id)
            card_kpi_1.actualizar_valores(f"{res_t['total_comprobantes']}", "Registrados en Turno")
            card_kpi_2.actualizar_valores(f"Bs. {res_t['total_bs']:,.2f}", "Mi Turno")
            card_kpi_3.actualizar_valores(f"${res_t['total_usd']:,.2f}", "Equivalente USD")
        else:
            todas_las_transacciones = obtener_todas_las_transacciones(negocio_id)
            card_kpi_1.actualizar_valores(
                f"${metricas_tesoreria['cash_usd']:,.2f}",
                f"Total: ${metricas_tesoreria['total_usd']:,.2f}",
            )
            card_kpi_1.data = {"tipo": "usd_disponible", "valor": metricas_tesoreria["total_usd"]}

            card_kpi_3.actualizar_valores(
                f"${metricas_tesoreria['digital_usd']:,.2f}",
                f"Patrimonio: ${metricas_tesoreria['patrimonio_usd']:,.2f}",
            )
            card_kpi_3.data = {"tipo": "patrimonio_usd", "valor": metricas_tesoreria["patrimonio_usd"]}

            card_kpi_2.actualizar_valores(
                f"Bs. {metricas_tesoreria['bank_ves']:,.2f}",
                f"≈ ${metricas_tesoreria['ves_en_usd']:,.2f} (@ {metricas_tesoreria['tasa_bcv']:.2f})",
            )
            card_kpi_2.data = {"tipo": "bank_ves", "valor": metricas_tesoreria["bank_ves"]}

            txt_chip_efectivo.value = formatear_monto_chip(metricas_tesoreria['cash_usd'], "USD")
            txt_chip_zelle.value = formatear_monto_chip(metricas_tesoreria['digital_usd'], "USD")
            txt_chip_banco.value = formatear_monto_chip(metricas_tesoreria['bank_ves'], "VES")

            # Actualizar ventas del día
            v_hoy = [
                t for t in todas_las_transacciones
                if str(t.get("fecha", "")).startswith(fecha_hoy) and t.get("tipo") == "Ingreso"
            ]
            t_hoy_bs = sum(limpiar_monto(t.get("monto_bs", 0)) for t in v_hoy)
            t_hoy_usd = sum(limpiar_monto(t.get("monto_usd", 0)) for t in v_hoy)
            txt_ventas_hoy_bs.value = f"+ Bs. {t_hoy_bs:,.2f}"
            txt_ventas_hoy_usd.value = f"+ ${t_hoy_usd:,.2f}"
            txt_ventas_hoy_conteo.value = f"{len(v_hoy)} comprobantes registrados"

        aplicar_filtros()
        try:
            if page:
                page.update()
        except Exception:
            pass

    # --- EXPORTACIÓN DIRECTA A EXCEL ---
    if file_picker is None:
        file_picker = ft.FilePicker()

    async def exportar_excel(e):
        if not transacciones_filtradas:
            mostrar_snackbar(page, "⚠️ No hay transacciones filtradas para exportar.", es_exito=False)
            return

        path_salida = await file_picker.save_file(
            dialog_title="Exportar Reporte Excel",
            file_name=f"reporte_movimientos_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
            allowed_extensions=["xlsx"],
        )
        if not path_salida:
            return

        exito, msg = generar_reporte_excel(transacciones_filtradas, path_salida)
        if exito:
            mostrar_snackbar(page, f"✅ Se exportaron {len(transacciones_filtradas)} transacciones a Excel", es_exito=True)
        else:
            mostrar_snackbar(page, f"⚠️ {msg}", es_exito=False)

    btn_exportar_excel = ft.FilledButton(
        content=ft.Row(
            [ft.Icon(ft.Icons.FILE_DOWNLOAD_ROUNDED, color="#0B0F19", size=18), txt_btn_excel],
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=8,
        ),
        style=ft.ButtonStyle(bgcolor=COLOR_ACCENT),
        height=44,
        on_click=exportar_excel,
    )

    def confirmar_cerrar_turno(e):
        def ejecutar_cierre(ev):
            cerrar_dialogo(page, modal_turno)
            cerrar_sesion_activa()
            mostrar_snackbar(page, "Turno finalizado con éxito", es_exito=True)
            if on_logout:
                on_logout()

        modal_turno = ft.AlertDialog(
            title=ft.Row([ft.Icon(ft.Icons.LOGOUT_ROUNDED, color=COLOR_EXPENSE), ft.Text("Cerrar Turno")], spacing=8),
            content=ft.Text(f"¿Deseas finalizar tu turno y salir, {nombre_usuario}?", size=13),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_turno)),
                ft.FilledButton("Finalizar Turno", style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE), on_click=ejecutar_cierre),
            ],
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(modal_turno)
        else:
            page.open(modal_turno)

    banner_empleado = ft.Container(
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(14),
        padding=ft.Padding.symmetric(horizontal=14, vertical=10),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        content=ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Row(
                    spacing=10,
                    controls=[
                        ft.Icon(ft.Icons.BADGE_ROUNDED, color=COLOR_ACCENT, size=22),
                        ft.Column(
                            spacing=2,
                            controls=[
                                ft.Text(f"Operador: {nombre_usuario}", size=13, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE),
                                ft.Text(f"Jornada de Hoy · {fecha_hoy}", size=11, color=COLOR_TEXT_MUTED),
                            ],
                        ),
                    ],
                ),
                ft.OutlinedButton(
                    "Cerrar Turno",
                    style=ft.ButtonStyle(
                        side=ft.BorderSide(1, COLOR_EXPENSE),
                        color=COLOR_EXPENSE,
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(8)),
                    ),
                    height=34,
                    on_click=confirmar_cerrar_turno,
                ),
            ],
        ),
    )

    # Render inicial de la lista
    renderizar_lista(todas_las_transacciones)

    controles_vista = []
    if es_empleado:
        controles_vista.append(banner_empleado)
        controles_vista.extend([
            ft.Text("Métricas de Mi Turno", size=13, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
            ft.ResponsiveRow(
                spacing=8,
                run_spacing=8,
                controls=[
                    ft.Container(card_kpi_1, col={"xs": 12, "sm": 4}),
                    ft.Container(card_kpi_2, col={"xs": 6, "sm": 4}),
                    ft.Container(card_kpi_3, col={"xs": 6, "sm": 4}),
                ],
            ),
        ])
    else:
        # Administrador: Liquidez en Billeteras + Resumen Rápido + Ventas del Día
        controles_vista.extend([
            ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Text("LIQUIDEZ EN BILLETERAS", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                    ft.TextButton(
                        "Tesorería FX",
                        icon=ft.Icons.ARROW_FORWARD,
                        icon_color=COLOR_ACCENT,
                        on_click=lambda _: ir_a_pestana(2) if ir_a_pestana else None,
                    ),
                ],
            ),
            ft.ResponsiveRow(
                spacing=8,
                run_spacing=8,
                controls=[
                    ft.Container(card_kpi_1, col={"xs": 6, "sm": 6}),
                    ft.Container(card_kpi_3, col={"xs": 6, "sm": 6}),
                    ft.Container(card_kpi_2, col={"xs": 12, "sm": 12}),
                ],
            ),
            chips_billeteras_row,
            ft.Container(height=4),
            ft.Text("VOLUMEN DE VENTAS DEL DÍA", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
            tarjeta_ventas_hoy,
        ])

    # Controles comunes de búsqueda y filtros
    controles_vista.extend([
        ft.Row(
            [
                txt_buscar,
                ft.IconButton(
                    ft.Icons.FILTER_LIST_OFF,
                    tooltip="Restablecer filtros",
                    icon_color=COLOR_TEXT_MUTED,
                    on_click=limpiar_filtros,
                ),
            ],
            spacing=8,
        ),
        ft.Row([dropdown_filtro_tipo, dropdown_filtro_banco], spacing=8),
    ])

    # Sincronización remota y botón de refresco
    if not es_empleado and codigo_negocio:
        async def ejecutar_refresco_manual(e):
            btn_refrescar_sync.icon = ft.Icons.HOURGLASS_EMPTY
            try:
                btn_refrescar_sync.update()
            except Exception:
                pass
            try:
                nuevos = await asyncio.to_thread(
                    sincronizar_transacciones_remotas_a_local, negocio_id, codigo_negocio
                )
                recargar_datos_completos()
                if nuevos > 0:
                    mostrar_snackbar(page, f"✅ Se sincronizaron {nuevos} movimientos nuevos.", es_exito=True)
                else:
                    mostrar_snackbar(page, "✓ Movimientos y saldos actualizados.", es_exito=True)
            except Exception as err:
                mostrar_snackbar(page, f"Aviso: {err}", es_exito=False)
            finally:
                btn_refrescar_sync.icon = ft.Icons.REFRESH
                try:
                    btn_refrescar_sync.update()
                except Exception:
                    pass

        btn_refrescar_sync = ft.IconButton(
            icon=ft.Icons.REFRESH,
            icon_size=18,
            icon_color=COLOR_ACCENT,
            tooltip="Sincronizar movimientos con la nube",
            on_click=ejecutar_refresco_manual,
        )

        if page and hasattr(page, "run_task"):
            async def _sincronizar_fondo():
                try:
                    nuevos = await asyncio.to_thread(
                        sincronizar_transacciones_remotas_a_local, negocio_id, codigo_negocio
                    )
                    if nuevos > 0:
                        recargar_datos_completos()
                except Exception:
                    pass

            page.run_task(_sincronizar_fondo)
    else:
        btn_refrescar_sync = ft.IconButton(
            icon=ft.Icons.REFRESH,
            icon_size=18,
            icon_color=COLOR_ACCENT,
            tooltip="Actualizar saldos y movimientos",
            on_click=lambda _: recargar_datos_completos(),
        )

    if not es_empleado:
        controles_vista.append(btn_exportar_excel)

    controles_vista.extend([
        ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            controls=[
                ft.Row(
                    [
                        ft.Text(
                            "Comprobantes del Turno" if es_empleado else "Movimientos",
                            size=14,
                            weight=ft.FontWeight.BOLD,
                            color=ft.Colors.WHITE,
                        ),
                        btn_refrescar_sync,
                    ],
                    spacing=4,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                lbl_contador,
            ],
        ),
        columna_transacciones,
        ft.Container(height=20),
    ])

    return ft.ListView(
        expand=True,
        spacing=12,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        controls=controles_vista,
    )
