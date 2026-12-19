# src/views/dashboard_view.py
"""Vista unificada de Movimientos Comerciales, Dashboard y Resumen de Ventas.

Reporta métricas de facturación y ventas en divisas y bolívares,
con desglose por medios de cobro y listado de transacciones comerciales.
"""

import asyncio
from datetime import datetime, timedelta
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
from src.utils.bcv_module import obtener_tasas_bcv_cache
from src.utils.currency_input import formatear_monto_ve
from src.components.kpi_card import MobileKPICard
from src.components.transaction_card import MobileTransaccion
from src.utils.excel_exporter import generar_reporte_excel_bytes
from src.utils.feedback import mostrar_snackbar, abrir_dialogo, cerrar_dialogo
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
    # CÁLCULO DE MÉTRICAS DE OPERACIONES Y VENTAS
    # ==========================================
    tasa_usd_bcv, _ = obtener_tasas_bcv_cache()
    if tasa_usd_bcv <= 0:
        tasa_usd_bcv = 56.50

    def calcular_metricas_ventas(transacciones_lista, t_bcv: float) -> dict:
        ingresos_cash_usd = 0.0
        ingresos_digital_usd = 0.0
        ingresos_ves = 0.0
        cant_ingresos = 0

        egresos_cash_usd = 0.0
        egresos_digital_usd = 0.0
        egresos_ves = 0.0
        cant_egresos = 0

        for t in transacciones_lista:
            m_bs = limpiar_monto(t.get("monto_bs", 0))
            m_usd = limpiar_monto(t.get("monto_usd", 0))
            moneda = str(t.get("moneda", "VES")).upper()
            tipo_cobro = str(t.get("tipo_cobro", "")).lower()
            banco_lower = str(t.get("banco", "")).lower()
            tipo_op = str(t.get("tipo", "Ingreso")).strip().capitalize()

            es_efectivo_ves = (
                tipo_cobro in ("cash_ves", "efectivo_bs", "efectivo_ves")
                or (
                    "efectivo" in banco_lower
                    and any(k in banco_lower for k in ("bs", "ves", "bolivar", "bolívar"))
                )
            )
            es_usd = (
                not es_efectivo_ves
                and (
                    moneda in ("USD", "EUR")
                    or tipo_cobro in ("cash_usd", "digital_usd")
                    or (moneda != "VES" and "efectivo" in banco_lower)
                    or "zelle" in banco_lower
                    or "paypal" in banco_lower
                    or "binance" in banco_lower
                    or "zinli" in banco_lower
                    or (m_usd > 0 and m_bs == 0)
                )
            )

            es_digital = (
                tipo_cobro == "digital_usd"
                or "zelle" in banco_lower
                or "paypal" in banco_lower
                or "binance" in banco_lower
                or "zinli" in banco_lower
            )

            if tipo_op == "Ingreso":
                cant_ingresos += 1
                if es_usd:
                    if moneda == "EUR" and m_bs > 0 and t_bcv > 0:
                        val_usd = round(m_bs / t_bcv, 2)
                    else:
                        val_usd = m_usd if m_usd > 0 else (round(m_bs / t_bcv, 2) if t_bcv > 0 else 0.0)
                    if es_digital:
                        ingresos_digital_usd += val_usd
                    else:
                        ingresos_cash_usd += val_usd
                else:
                    val_bs = m_bs if m_bs > 0 else (round(m_usd * t_bcv, 2) if t_bcv > 0 else 0.0)
                    ingresos_ves += val_bs
            elif tipo_op == "Egreso":
                cant_egresos += 1
                if es_usd:
                    if moneda == "EUR" and m_bs > 0 and t_bcv > 0:
                        val_usd = round(m_bs / t_bcv, 2)
                    else:
                        val_usd = m_usd if m_usd > 0 else (round(m_bs / t_bcv, 2) if t_bcv > 0 else 0.0)
                    if es_digital:
                        egresos_digital_usd += val_usd
                    else:
                        egresos_cash_usd += val_usd
                else:
                    val_bs = m_bs if m_bs > 0 else (round(m_usd * t_bcv, 2) if t_bcv > 0 else 0.0)
                    egresos_ves += val_bs

        # Totales brutos por moneda
        tot_ingresos_usd_divisa = round(ingresos_cash_usd + ingresos_digital_usd, 2)
        tot_egresos_usd_divisa = round(egresos_cash_usd + egresos_digital_usd, 2)
        ingresos_ves = round(ingresos_ves, 2)
        egresos_ves = round(egresos_ves, 2)

        # Equivalentes consolidados en USD y VES a tasa BCV
        ingresos_ves_en_usd = round(ingresos_ves / t_bcv, 2) if t_bcv > 0 else 0.0
        egresos_ves_en_usd = round(egresos_ves / t_bcv, 2) if t_bcv > 0 else 0.0

        total_ingresos_usd = round(tot_ingresos_usd_divisa + ingresos_ves_en_usd, 2)
        total_egresos_usd = round(tot_egresos_usd_divisa + egresos_ves_en_usd, 2)

        total_ingresos_bs = round(ingresos_ves + (tot_ingresos_usd_divisa * t_bcv), 2)
        total_egresos_bs = round(egresos_ves + (tot_egresos_usd_divisa * t_bcv), 2)

        # Montos Netos (Ingresos - Egresos)
        neto_cash_usd = round(ingresos_cash_usd - egresos_cash_usd, 2)
        neto_digital_usd = round(ingresos_digital_usd - egresos_digital_usd, 2)
        neto_usd = round(tot_ingresos_usd_divisa - tot_egresos_usd_divisa, 2)
        neto_ves = round(ingresos_ves - egresos_ves, 2)
        neto_ves_en_usd = round(neto_ves / t_bcv, 2) if t_bcv > 0 else 0.0
        balance_neto_total_usd = round(neto_usd + neto_ves_en_usd, 2)

        # Movimientos del día de hoy
        movimientos_hoy = [
            t for t in transacciones_lista
            if str(t.get("fecha", "")).startswith(fecha_hoy)
        ]
        hoy_ingresos_bs = 0.0
        hoy_ingresos_usd = 0.0
        hoy_cant_ingresos = 0

        hoy_egresos_bs = 0.0
        hoy_egresos_usd = 0.0
        hoy_cant_egresos = 0

        for t in movimientos_hoy:
            m_bs = limpiar_monto(t.get("monto_bs", 0))
            m_usd = limpiar_monto(t.get("monto_usd", 0))
            mon_h = str(t.get("moneda", "VES")).upper()
            if mon_h == "EUR" and m_bs > 0 and t_bcv > 0:
                m_usd = round(m_bs / t_bcv, 2)
            elif m_usd > 0 and m_bs == 0 and t_bcv > 0:
                m_bs = round(m_usd * t_bcv, 2)
            elif m_bs > 0 and m_usd == 0 and t_bcv > 0:
                m_usd = round(m_bs / t_bcv, 2)

            tipo_t = str(t.get("tipo", "Ingreso")).strip().capitalize()
            if tipo_t == "Ingreso":
                hoy_cant_ingresos += 1
                hoy_ingresos_bs += m_bs
                hoy_ingresos_usd += m_usd
            elif tipo_t == "Egreso":
                hoy_cant_egresos += 1
                hoy_egresos_bs += m_bs
                hoy_egresos_usd += m_usd

        hoy_neto_bs = round(hoy_ingresos_bs - hoy_egresos_bs, 2)
        hoy_neto_usd = round(hoy_ingresos_usd - hoy_egresos_usd, 2)

        return {
            "total_ingresos_usd": total_ingresos_usd,
            "total_ingresos_bs": total_ingresos_bs,
            "total_egresos_usd": total_egresos_usd,
            "total_egresos_bs": total_egresos_bs,
            "ingresos_cash_usd": ingresos_cash_usd,
            "ingresos_digital_usd": ingresos_digital_usd,
            "egresos_cash_usd": egresos_cash_usd,
            "egresos_digital_usd": egresos_digital_usd,
            "ingresos_ves": ingresos_ves,
            "egresos_ves": egresos_ves,
            "cant_ingresos": cant_ingresos,
            "cant_egresos": cant_egresos,
            "neto_cash_usd": neto_cash_usd,
            "neto_digital_usd": neto_digital_usd,
            "neto_usd": neto_usd,
            "neto_ves": neto_ves,
            "neto_ves_en_usd": neto_ves_en_usd,
            "balance_neto_total_usd": balance_neto_total_usd,
            "tasa_bcv": t_bcv,
            "hoy_ingresos_bs": round(hoy_ingresos_bs, 2),
            "hoy_ingresos_usd": round(hoy_ingresos_usd, 2),
            "hoy_egresos_bs": round(hoy_egresos_bs, 2),
            "hoy_egresos_usd": round(hoy_egresos_usd, 2),
            "hoy_cant_ingresos": hoy_cant_ingresos,
            "hoy_cant_egresos": hoy_cant_egresos,
            "hoy_neto_bs": hoy_neto_bs,
            "hoy_neto_usd": hoy_neto_usd,
        }

    # ==========================================
    # CONSTRUCCIÓN DE TARJETAS KPIS SEGÚN ROL
    # ==========================================
    if es_empleado:
        # Métricas del turno del operador actual
        todas_las_transacciones = obtener_transacciones_turno(emp_id, fecha=fecha_hoy, negocio_id=negocio_id)
        resumen_turno = obtener_resumen_turno_empleado(emp_id, fecha=fecha_hoy, negocio_id=negocio_id)
        sub_turno = (
            f"{resumen_turno.get('cant_ingresos', 0)} cobros · {resumen_turno.get('cant_egresos', 0)} salidas"
            if resumen_turno.get("cant_egresos", 0) > 0
            else "Registrados en Turno"
        )

        card_kpi_1 = MobileKPICard(
            "Comprobantes",
            f"{resumen_turno['total_comprobantes']}",
            sub_turno,
            ft.Icons.DOCUMENT_SCANNER,
            COLOR_ACCENT,
        )
        card_kpi_2 = MobileKPICard(
            "Total en Bs.",
            f"Bs. {formatear_monto_ve(resumen_turno['total_bs'])}",
            "Mi Turno",
            ft.Icons.ARROW_DOWNWARD,
            COLOR_INCOME,
        )
        card_kpi_3 = MobileKPICard(
            "Total en Divisa",
            f"${formatear_monto_ve(resumen_turno['total_usd'])}",
            "Equivalente USD",
            ft.Icons.ATTACH_MONEY,
            COLOR_INCOME,
        )
    else:
        # Administrador / Dueño: Indicadores Comerciales y Operativos (Opción B: Cobros, Egresos, Netos)
        todas_las_transacciones = obtener_todas_las_transacciones(negocio_id)
        metricas_ventas = calcular_metricas_ventas(todas_las_transacciones, tasa_usd_bcv)

        # 1. Total Cobros (Ingresos brutos consolidados)
        card_kpi_1 = MobileKPICard(
            "Total Cobros",
            f"+ ${formatear_monto_ve(metricas_ventas['total_ingresos_usd'])}",
            f"+ Bs. {formatear_monto_ve(metricas_ventas['total_ingresos_bs'])} · {metricas_ventas['cant_ingresos']} cobros",
            ft.Icons.TRENDING_UP_ROUNDED,
            COLOR_INCOME,
        )
        card_kpi_1.data = {"tipo": "total_cobros", "valor": metricas_ventas["total_ingresos_usd"]}

        # 2. Total Egresos (Gastos / Salidas consolidados - Tarjeta dedicada)
        card_kpi_2 = MobileKPICard(
            "Total Egresos",
            f"- ${formatear_monto_ve(metricas_ventas['total_egresos_usd'])}",
            f"- Bs. {formatear_monto_ve(metricas_ventas['total_egresos_bs'])} · {metricas_ventas['cant_egresos']} salidas",
            ft.Icons.TRENDING_DOWN_ROUNDED,
            COLOR_EXPENSE,
        )
        card_kpi_2.data = {"tipo": "total_egresos", "valor": metricas_ventas["total_egresos_usd"]}

        # 3. Ventas en Divisa (Neto: Ingresos USD - Egresos USD)
        pref_usd = "+" if metricas_ventas["neto_usd"] >= 0 else "-"
        card_kpi_3 = MobileKPICard(
            "Ventas en Divisa",
            f"{pref_usd}${formatear_monto_ve(abs(metricas_ventas['neto_usd']))}",
            f"Efec: ${formatear_monto_ve(metricas_ventas['neto_cash_usd'])} · Zelle: ${formatear_monto_ve(metricas_ventas['neto_digital_usd'])}",
            ft.Icons.PAYMENTS_ROUNDED,
            COLOR_INCOME if metricas_ventas["neto_usd"] >= 0 else COLOR_EXPENSE,
        )
        card_kpi_3.data = {"tipo": "ventas_usd", "valor": metricas_ventas["neto_usd"]}

        # 4. Ventas en Bolívares (Neto: Ingresos VES - Egresos VES)
        pref_ves = "+" if metricas_ventas["neto_ves"] >= 0 else "-"
        card_kpi_4 = MobileKPICard(
            "Ventas en Bolívares",
            f"{pref_ves}Bs. {formatear_monto_ve(abs(metricas_ventas['neto_ves']))}",
            f"≈ ${formatear_monto_ve(metricas_ventas['neto_ves_en_usd'])} (@ {formatear_monto_ve(metricas_ventas['tasa_bcv'])})",
            ft.Icons.POINT_OF_SALE_ROUNDED,
            COLOR_WARN,
        )
        card_kpi_4.data = {"tipo": "ventas_ves", "valor": metricas_ventas["neto_ves"]}

        # 5. Balance Neto del Día (Horizontal destacada)
        pref_h_bs = "+" if metricas_ventas["hoy_neto_bs"] >= 0 else "-"
        pref_h_usd = "+" if metricas_ventas["hoy_neto_usd"] >= 0 else "-"
        card_kpi_5 = MobileKPICard(
            "Ventas Cobradas Hoy (Neto)",
            f"{pref_h_bs}Bs. {formatear_monto_ve(abs(metricas_ventas['hoy_neto_bs']))}",
            f"{pref_h_usd}${formatear_monto_ve(abs(metricas_ventas['hoy_neto_usd']))} netos · {metricas_ventas['hoy_cant_ingresos']} cobros / {metricas_ventas['hoy_cant_egresos']} egresos",
            ft.Icons.INSIGHTS_ROUNDED,
            COLOR_INCOME if metricas_ventas["hoy_neto_bs"] >= 0 else COLOR_EXPENSE,
            horizontal=True,
        )
        card_kpi_5.data = {"tipo": "ventas_hoy", "valor": metricas_ventas["hoy_neto_bs"]}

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
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                    on_click=lambda _: cerrar_dialogo(page, dlg),
                )
            ],
        )
        abrir_dialogo(page, dlg)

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

    fecha_ayer = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    def _construir_opciones_fecha(lista_tx: list, fecha_extra: str = None) -> list:
        fechas_unicas = sorted(
            {
                str(t.get("fecha", ""))[:10].strip()
                for t in (lista_tx or [])
                if len(str(t.get("fecha", "")).strip()) >= 10
            },
            reverse=True,
        )
        opts = [
            ft.dropdown.Option(key="Todas", text="Todas las fechas"),
            ft.dropdown.Option(key=fecha_hoy, text=f"Hoy ({fecha_hoy})"),
            ft.dropdown.Option(key=fecha_ayer, text=f"Ayer ({fecha_ayer})"),
        ]
        vistas = {"Todas", fecha_hoy, fecha_ayer}
        if fecha_extra and fecha_extra not in vistas:
            opts.append(ft.dropdown.Option(key=fecha_extra, text=fecha_extra))
            vistas.add(fecha_extra)
        for f_val in fechas_unicas:
            if f_val not in vistas:
                opts.append(ft.dropdown.Option(key=f_val, text=f_val))
                vistas.add(f_val)
        return opts

    dropdown_filtro_fecha = ft.Dropdown(
        label="Fecha",
        border=borde_campo,
        dense=True,
        text_size=12,
        value="Todas",
        bgcolor=COLOR_SURFACE_HIGH,
        options=_construir_opciones_fecha(todas_las_transacciones),
        expand=True,
    )

    def _al_seleccionar_calendario(e):
        val = getattr(selector_calendario, "value", None)
        if not val and e and getattr(e, "data", None):
            val = e.data
        if not val:
            return
        if hasattr(val, "strftime"):
            f_str = val.strftime("%Y-%m-%d")
        else:
            f_str = str(val)[:10].strip()
        if not f_str:
            return
        dropdown_filtro_fecha.options = _construir_opciones_fecha(todas_las_transacciones, fecha_extra=f_str)
        dropdown_filtro_fecha.value = f_str
        aplicar_filtros()
        try:
            dropdown_filtro_fecha.update()
        except Exception:
            pass

    selector_calendario = ft.DatePicker(
        first_date=datetime(2020, 1, 1),
        last_date=datetime(2035, 12, 31),
        help_text="Seleccionar fecha de movimientos",
        confirm_text="Filtrar",
        cancel_text="Cancelar",
        on_change=_al_seleccionar_calendario,
    )

    def _abrir_calendario_fecha(e):
        abrir_dialogo(page, selector_calendario)

    btn_calendario_fecha = ft.IconButton(
        ft.Icons.CALENDAR_MONTH_ROUNDED,
        tooltip="Elegir fecha en calendario",
        icon_color=COLOR_ACCENT,
        bgcolor=COLOR_SURFACE_HIGH,
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=12),
            side=ft.BorderSide(1, COLOR_BORDER_SUBTLE),
        ),
        on_click=_abrir_calendario_fecha,
    )

    lbl_contador = ft.Text(
        f"Registros: {len(todas_las_transacciones)}",
        size=12,
        color=COLOR_TEXT_MUTED,
    )

    txt_btn_excel = ft.Text(
        f"EXPORTAR FILTRADOS A EXCEL ({len(todas_las_transacciones)})",
        color=COLOR_ON_ACCENT,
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

    def _normalizar_fecha_comparacion(valor_fecha: str) -> str:
        s = str(valor_fecha or "").strip()[:10]
        if len(s) == 10 and s[2] in ("/", "-") and s[5] in ("/", "-"):
            partes = s.replace("/", "-").split("-")
            if len(partes[0]) == 2 and len(partes[2]) == 4:
                return f"{partes[2]}-{partes[1]}-{partes[0]}"
        return s

    def coincide_fecha(t_dict: dict, f_dropdown: str) -> bool:
        f_objetivo = "" if not f_dropdown or f_dropdown == "Todas" else f_dropdown.strip()
        if not f_objetivo:
            return True
        f_obj_norm = _normalizar_fecha_comparacion(f_objetivo).lower()
        f_tx_raw = str(t_dict.get("fecha", "")).strip().lower()
        f_tx_norm = _normalizar_fecha_comparacion(f_tx_raw).lower()
        return (
            f_tx_raw.startswith(f_obj_norm)
            or f_tx_norm.startswith(f_obj_norm)
            or f_obj_norm in f_tx_raw
        )

    def aplicar_filtros(e=None):
        nonlocal transacciones_filtradas
        query = (txt_buscar.value or "").strip().lower()
        t_sel = dropdown_filtro_tipo.value or "Todos"
        b_sel = dropdown_filtro_banco.value or "Todos"
        f_sel = dropdown_filtro_fecha.value or "Todas"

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
            c_fecha = coincide_fecha(t, f_sel)

            if coincide_q and coincide_tipo and c_banco and c_fecha:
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
        dropdown_filtro_fecha.options = _construir_opciones_fecha(
            todas_las_transacciones,
            fecha_extra=dropdown_filtro_fecha.value if dropdown_filtro_fecha.value != "Todas" else None,
        )
        aplicar_filtros()

    def on_filtro_banco_select(e=None):
        if e and getattr(e, "data", None):
            dropdown_filtro_banco.value = e.data
        dropdown_filtro_fecha.options = _construir_opciones_fecha(
            todas_las_transacciones,
            fecha_extra=dropdown_filtro_fecha.value if dropdown_filtro_fecha.value != "Todas" else None,
        )
        aplicar_filtros()

    def on_filtro_fecha_select(e=None):
        if e and getattr(e, "data", None):
            dropdown_filtro_fecha.value = e.data
        val_f = dropdown_filtro_fecha.value or "Todas"
        dropdown_filtro_fecha.options = _construir_opciones_fecha(
            todas_las_transacciones,
            fecha_extra=val_f if val_f != "Todas" else None,
        )
        aplicar_filtros()

    txt_buscar.on_change = aplicar_filtros
    dropdown_filtro_tipo.on_select = on_filtro_tipo_select
    dropdown_filtro_banco.on_select = on_filtro_banco_select
    dropdown_filtro_fecha.on_select = on_filtro_fecha_select

    def limpiar_filtros(e):
        txt_buscar.value = ""
        dropdown_filtro_tipo.value = "Todos"
        dropdown_filtro_banco.value = "Todos"
        dropdown_filtro_fecha.value = "Todas"
        dropdown_filtro_fecha.options = _construir_opciones_fecha(todas_las_transacciones)
        aplicar_filtros()
        try:
            txt_buscar.update()
            dropdown_filtro_tipo.update()
            dropdown_filtro_banco.update()
            dropdown_filtro_fecha.update()
        except Exception:
            pass

    # --- RECARGA REACTIVA DE DATOS ---
    def recargar_datos_completos(e=None):
        """Recarga en tiempo real los indicadores de ventas y transacciones."""
        nonlocal todas_las_transacciones
        tasa_bcv_actual, _ = obtener_tasas_bcv_cache()
        if tasa_bcv_actual <= 0:
            tasa_bcv_actual = 56.50

        if es_empleado:
            todas_las_transacciones = obtener_transacciones_turno(emp_id, fecha=fecha_hoy, negocio_id=negocio_id)
            res_t = obtener_resumen_turno_empleado(emp_id, fecha=fecha_hoy, negocio_id=negocio_id)
            sub_t = (
                f"{res_t.get('cant_ingresos', 0)} cobros · {res_t.get('cant_egresos', 0)} salidas"
                if res_t.get("cant_egresos", 0) > 0
                else "Registrados en Turno"
            )
            card_kpi_1.actualizar_valores(f"{res_t['total_comprobantes']}", sub_t)
            card_kpi_2.actualizar_valores(f"Bs. {formatear_monto_ve(res_t['total_bs'])}", "Mi Turno")
            card_kpi_3.actualizar_valores(f"${formatear_monto_ve(res_t['total_usd'])}", "Equivalente USD")
        else:
            todas_las_transacciones = obtener_todas_las_transacciones(negocio_id)
            m_ventas = calcular_metricas_ventas(todas_las_transacciones, tasa_bcv_actual)

            card_kpi_1.actualizar_valores(
                f"+ ${formatear_monto_ve(m_ventas['total_ingresos_usd'])}",
                f"+ Bs. {formatear_monto_ve(m_ventas['total_ingresos_bs'])} · {m_ventas['cant_ingresos']} cobros",
            )
            card_kpi_1.data = {"tipo": "total_cobros", "valor": m_ventas["total_ingresos_usd"]}

            card_kpi_2.actualizar_valores(
                f"- ${formatear_monto_ve(m_ventas['total_egresos_usd'])}",
                f"- Bs. {formatear_monto_ve(m_ventas['total_egresos_bs'])} · {m_ventas['cant_egresos']} salidas",
            )
            card_kpi_2.data = {"tipo": "total_egresos", "valor": m_ventas["total_egresos_usd"]}

            pref_usd = "+" if m_ventas["neto_usd"] >= 0 else "-"
            card_kpi_3.actualizar_valores(
                f"{pref_usd}${formatear_monto_ve(abs(m_ventas['neto_usd']))}",
                f"Efec: ${formatear_monto_ve(m_ventas['neto_cash_usd'])} · Zelle: ${formatear_monto_ve(m_ventas['neto_digital_usd'])}",
            )
            card_kpi_3.data = {"tipo": "ventas_usd", "valor": m_ventas["neto_usd"]}

            pref_ves = "+" if m_ventas["neto_ves"] >= 0 else "-"
            card_kpi_4.actualizar_valores(
                f"{pref_ves}Bs. {formatear_monto_ve(abs(m_ventas['neto_ves']))}",
                f"≈ ${formatear_monto_ve(m_ventas['neto_ves_en_usd'])} (@ {formatear_monto_ve(m_ventas['tasa_bcv'])})",
            )
            card_kpi_4.data = {"tipo": "ventas_ves", "valor": m_ventas["neto_ves"]}

            pref_h_bs = "+" if m_ventas["hoy_neto_bs"] >= 0 else "-"
            pref_h_usd = "+" if m_ventas["hoy_neto_usd"] >= 0 else "-"
            card_kpi_5.actualizar_valores(
                f"{pref_h_bs}Bs. {formatear_monto_ve(abs(m_ventas['hoy_neto_bs']))}",
                f"{pref_h_usd}${formatear_monto_ve(abs(m_ventas['hoy_neto_usd']))} netos · {m_ventas['hoy_cant_ingresos']} cobros / {m_ventas['hoy_cant_egresos']} egresos",
            )
            card_kpi_5.data = {"tipo": "ventas_hoy", "valor": m_ventas["hoy_neto_bs"]}

        dropdown_filtro_fecha.options = _construir_opciones_fecha(todas_las_transacciones)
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

        try:
            exito, excel_bytes, msg = await asyncio.to_thread(
                generar_reporte_excel_bytes, transacciones_filtradas
            )
            if not exito or not excel_bytes:
                mostrar_snackbar(page, f"⚠️ {msg}", es_exito=False)
                return

            path_salida = await file_picker.save_file(
                dialog_title="Exportar Reporte Excel",
                file_name=f"reporte_movimientos_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
                allowed_extensions=["xlsx"],
                src_bytes=excel_bytes,
            )
            if path_salida:
                mostrar_snackbar(page, f"✅ Se exportaron {len(transacciones_filtradas)} transacciones a Excel", es_exito=True)
        except Exception as ex:
            mostrar_snackbar(page, f"Error al exportar: {ex}", es_exito=False)

    btn_exportar_excel = ft.FilledButton(
        content=ft.Row(
            [ft.Icon(ft.Icons.FILE_DOWNLOAD_ROUNDED, color=COLOR_ON_ACCENT, size=18), txt_btn_excel],
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=8,
        ),
        style=ft.ButtonStyle(
            bgcolor=COLOR_ACCENT,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
        ),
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
        abrir_dialogo(page, modal_turno)

    banner_empleado = ft.Container(
        gradient=gradiente_glass(),
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(16),
        padding=ft.Padding.symmetric(horizontal=14, vertical=12),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.22, COLOR_ACCENT)),
        content=ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Row(
                    expand=True,
                    spacing=10,
                    controls=[
                        ft.Icon(ft.Icons.BADGE_ROUNDED, color=COLOR_ACCENT, size=22),
                        ft.Column(
                            expand=True,
                            spacing=2,
                            controls=[
                                ft.Text(
                                    f"Operador: {nombre_usuario}",
                                    size=13,
                                    weight=ft.FontWeight.BOLD,
                                    color=ft.Colors.WHITE,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    f"Jornada de Hoy · {fecha_hoy}",
                                    size=11,
                                    color=COLOR_TEXT_MUTED,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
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

    # Barra de accesos rápidos futurista (1 toque a Cobros o Facturas)
    acciones_rapidas = ft.Row(
        spacing=10,
        controls=[
            ft.Container(
                expand=True,
                bgcolor=COLOR_ACCENT,
                border_radius=ft.BorderRadius.all(14),
                padding=ft.Padding.symmetric(vertical=11, horizontal=12),
                shadow=sombra_glow(COLOR_ACCENT, blur=14, opacity=0.22),
                ink=True,
                on_click=(lambda _: ir_a_pestana(1)) if callable(ir_a_pestana) else None,
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=6,
                    controls=[
                        ft.Icon(ft.Icons.ADD_CIRCLE_ROUNDED, color=COLOR_ON_ACCENT, size=18),
                        ft.Text("Nuevo Cobro", size=12, weight=ft.FontWeight.BOLD, color=COLOR_ON_ACCENT),
                    ],
                ),
            ),
            ft.Container(
                expand=True,
                gradient=gradiente_holo(),
                border_radius=ft.BorderRadius.all(14),
                padding=ft.Padding.symmetric(vertical=11, horizontal=12),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.35, COLOR_ACCENT_SECONDARY)),
                ink=True,
                on_click=(lambda _: ir_a_pestana(6)) if callable(ir_a_pestana) else None,
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=6,
                    controls=[
                        ft.Icon(ft.Icons.RECEIPT_LONG_ROUNDED, color=COLOR_ACCENT, size=18),
                        ft.Text("Nueva Factura", size=12, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                    ],
                ),
            ),
        ],
    )

    controles_vista = []
    if es_empleado:
        controles_vista.append(banner_empleado)
        controles_vista.extend([
            acciones_rapidas,
            ft.Text("MÉTRICAS DE MI TURNO", size=10, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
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
        # Administrador: Hero del Día primero + Acciones Rápidas + Grid compacto 2x2
        controles_vista.extend([
            ft.Row(
                alignment=ft.MainAxisAlignment.START,
                controls=[
                    ft.Text("RESUMEN DE OPERACIONES Y VENTAS", size=10, weight=ft.FontWeight.W_700, color=COLOR_TEXT_MUTED),
                ],
            ),
            card_kpi_5,
            acciones_rapidas,
            ft.ResponsiveRow(
                spacing=8,
                run_spacing=8,
                controls=[
                    ft.Container(card_kpi_1, col={"xs": 6, "sm": 6}),
                    ft.Container(card_kpi_2, col={"xs": 6, "sm": 6}),
                    ft.Container(card_kpi_3, col={"xs": 6, "sm": 6}),
                    ft.Container(card_kpi_4, col={"xs": 6, "sm": 6}),
                ],
            ),
            ft.Container(height=2),
        ])

    # Búsqueda limpia + Filtros avanzados plegables (reduce ruido visual en móvil)
    panel_filtros_avanzados = ft.Container(
        bgcolor=COLOR_SURFACE,
        border_radius=ft.BorderRadius.all(14),
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        content=ft.ExpansionTile(
            title=ft.Row(
                spacing=8,
                controls=[
                    ft.Icon(ft.Icons.TUNE_ROUNDED, color=COLOR_ACCENT, size=16),
                    ft.Text("Filtros y fechas", size=12, weight=ft.FontWeight.W_600, color=COLOR_TEXT_PRIMARY),
                ],
            ),
            expanded=False,
            tile_padding=ft.Padding.symmetric(horizontal=12, vertical=0),
            controls_padding=ft.Padding.only(left=12, right=12, top=12, bottom=12),
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
            collapsed_shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
            controls=[
                ft.Column(
                    spacing=8,
                    controls=[
                        ft.Row([dropdown_filtro_tipo, dropdown_filtro_banco], spacing=8),
                        ft.Row([dropdown_filtro_fecha, btn_calendario_fecha], spacing=8),
                    ],
                )
            ],
        ),
    )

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
            spacing=6,
        ),
        panel_filtros_avanzados,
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
