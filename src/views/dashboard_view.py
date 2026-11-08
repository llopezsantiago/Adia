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
from src.components.kpi_card import MobileKPICard
from src.components.transaction_card import MobileTransaccion
from src.utils.excel_exporter import generar_reporte_excel
from src.utils.feedback import mostrar_snackbar, cerrar_dialogo
from src.theme.colors import (
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_ACCENT,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_TEXT_MUTED,
    COLOR_BORDER_SUBTLE,
)


def crear_vista_dashboard(
    page: ft.Page,
    file_picker: ft.FilePicker = None,
    ir_a_pestana=None,
    on_logout=None,
):
    """Vista unificada de Movimientos y Dashboard con KPIs financieros adaptados por rol."""

    es_empleado = SessionManager.es_empleado()
    sesion = SessionManager.obtener_sesion() or {}
    emp_id = sesion.get("usuario_id", 0)
    negocio_id = sesion.get("negocio_id", 1)
    codigo_negocio = sesion.get("codigo_negocio", "")
    nombre_usuario = sesion.get("nombre_usuario", "Usuario")
    fecha_hoy = datetime.now().strftime("%Y-%m-%d")

    if es_empleado:
        # Métricas y comprobantes del operador actual aislados por rol y negocio
        todas_las_transacciones = obtener_transacciones_turno(emp_id, negocio_id=negocio_id)
        resumen_turno = obtener_resumen_turno_empleado(emp_id, negocio_id=negocio_id)

        card_ingresos = MobileKPICard(
            "Comprobantes",
            f"{resumen_turno['total_comprobantes']}",
            "Registrados",
            ft.Icons.DOCUMENT_SCANNER,
            COLOR_ACCENT,
        )
        card_egresos = MobileKPICard(
            "Total en Bs.",
            f"Bs. {resumen_turno['total_bs']:,.2f}",
            "Mi Turno",
            ft.Icons.ARROW_DOWNWARD,
            COLOR_INCOME,
        )
        card_balance = MobileKPICard(
            "Total en Divisa",
            f"${resumen_turno['total_usd']:,.2f}",
            "Equivalente USD",
            ft.Icons.ATTACH_MONEY,
            COLOR_INCOME,
        )
    else:
        # Métricas globales para el Administrador / Dueño (Carga instantánea Local-First: 0ms)
        todas_las_transacciones = obtener_todas_las_transacciones(negocio_id)

        total_ingresos_bs = sum(
            limpiar_monto(t.get("monto_bs", 0))
            for t in todas_las_transacciones
            if t.get("tipo") == "Ingreso"
        )
        total_ingresos_usd = sum(
            limpiar_monto(t.get("monto_usd", 0))
            for t in todas_las_transacciones
            if t.get("tipo") == "Ingreso"
        )

        total_egresos_bs = sum(
            limpiar_monto(t.get("monto_bs", 0))
            for t in todas_las_transacciones
            if t.get("tipo") == "Egreso"
        )
        total_egresos_usd = sum(
            limpiar_monto(t.get("monto_usd", 0))
            for t in todas_las_transacciones
            if t.get("tipo") == "Egreso"
        )

        balance_bs = total_ingresos_bs - total_egresos_bs
        balance_usd = total_ingresos_usd - total_egresos_usd

        card_ingresos = MobileKPICard(
            "Ingresos",
            f"Bs. {total_ingresos_bs:,.2f}",
            f"${total_ingresos_usd:,.2f}",
            ft.Icons.ARROW_DOWNWARD,
            COLOR_INCOME,
        )
        card_egresos = MobileKPICard(
            "Egresos",
            f"Bs. {total_egresos_bs:,.2f}",
            f"${total_egresos_usd:,.2f}",
            ft.Icons.ARROW_UPWARD,
            COLOR_EXPENSE,
        )
        card_balance = MobileKPICard(
            "Balance",
            f"Bs. {balance_bs:,.2f}",
            f"${balance_usd:,.2f}",
            ft.Icons.ACCOUNT_BALANCE_WALLET,
            COLOR_ACCENT if balance_bs >= 0 else COLOR_EXPENSE,
        )

    # Contenedor dinámico de la lista de transacciones
    columna_transacciones = ft.Column(spacing=10)

    # Lista mutable de transacciones filtradas para render y exportación Excel
    transacciones_filtradas = list(todas_las_transacciones)

    # Detalle de transacción en modal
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
            ft.Text(f"Banco: {t.get('banco', 'Banco')}", size=13),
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
            ft.Text(
                f"Monto Bs: Bs. {monto_bs_val:,.2f}",
                size=14,
                weight=ft.FontWeight.BOLD,
            ),
            ft.Text(
                f"Monto Divisa: {simbolo}{monto_div_val:,.2f} ({t.get('moneda', 'USD')})",
                size=13,
                color=COLOR_ACCENT,
            ),
        ])

        dlg = ft.AlertDialog(
            title=ft.Text(
                f"Transacción #{t.get('referencia', '')}",
                weight=ft.FontWeight.BOLD,
            ),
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
                            ft.Icon(
                                ft.Icons.SEARCH_OFF_ROUNDED,
                                size=40,
                                color=COLOR_TEXT_MUTED,
                            ),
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
            columna_transacciones.controls = [
                MobileTransaccion(
                    banco=str(t.get("banco", "Banco")),
                    ref=str(t.get("referencia", "")),
                    fecha=str(t.get("fecha", "")),
                    bs=f"{limpiar_monto(t.get('monto_bs', 0)):,.2f}",
                    usd=f"{'€' if str(t.get('moneda', 'USD')).upper() == 'EUR' else '$'}{limpiar_monto(t.get('monto_usd', 0)):,.2f}",
                    es_ingreso=(t.get("tipo", "Ingreso") == "Ingreso"),
                    on_click=lambda _, trans=t: ver_detalle_transaccion(trans),
                    descripcion=str(t.get("descripcion", "")).strip(),
                )
                for t in transacciones_a_mostrar
            ]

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
        label="Banco",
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
            "otros / pago móvil": [
                "otros",
                "otro",
                "pago movil",
                "pagomovil",
                "pago móvil",
                "zelle",
            ],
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

    # --- EXPORTACIÓN DIRECTA A EXCEL ---
    if file_picker is None:
        file_picker = ft.FilePicker()

    async def exportar_excel(e):
        if not transacciones_filtradas:
            mostrar_snackbar(
                page,
                "⚠️ No hay transacciones filtradas para exportar.",
                es_exito=False,
            )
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
            mostrar_snackbar(
                page,
                f"✅ Se exportaron {len(transacciones_filtradas)} transacciones a Excel",
                es_exito=True,
            )
        else:
            mostrar_snackbar(page, f"⚠️ {msg}", es_exito=False)

    btn_exportar_excel = ft.FilledButton(
        content=ft.Row(
            [
                ft.Icon(
                    ft.Icons.FILE_DOWNLOAD_ROUNDED, color="#0B0F19", size=18
                ),
                txt_btn_excel,
            ],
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

    # Render inicial
    renderizar_lista(todas_las_transacciones)

    controles_vista = []
    if es_empleado:
        controles_vista.append(banner_empleado)

    controles_vista.extend([
        # 1. Resumen Mensual / De Turno (KPIs)
        ft.Text(
            "Métricas de Mi Turno" if es_empleado else "Resumen Mensual",
            size=13,
            weight=ft.FontWeight.BOLD,
            color=COLOR_TEXT_MUTED,
        ),
        ft.Row(
            scroll=ft.ScrollMode.ADAPTIVE,
            spacing=12,
            controls=[
                card_ingresos,
                card_egresos,
                card_balance,
            ],
        ),

        # 2. Búsqueda y Botón Restablecer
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

        # 3. Filtros Avanzados (Tipo y Banco)
        ft.Row([dropdown_filtro_tipo, dropdown_filtro_banco], spacing=8),
    ])

    # Botón de refresco manual y sincronización en segundo plano (0 ms de lag)
    if not es_empleado and codigo_negocio:
        async def ejecutar_refresco_manual(e):
            btn_refrescar_sync.icon = ft.Icons.HOURGLASS_EMPTY
            btn_refrescar_sync.update()
            try:
                nuevos = await asyncio.to_thread(
                    sincronizar_transacciones_remotas_a_local, negocio_id, codigo_negocio
                )
                nonlocal todas_las_transacciones
                todas_las_transacciones = await asyncio.to_thread(
                    obtener_todas_las_transacciones, negocio_id
                )
                tot_ing_bs = sum(limpiar_monto(t.get("monto_bs", 0)) for t in todas_las_transacciones if t.get("tipo") == "Ingreso")
                tot_ing_usd = sum(limpiar_monto(t.get("monto_usd", 0)) for t in todas_las_transacciones if t.get("tipo") == "Ingreso")
                tot_eg_bs = sum(limpiar_monto(t.get("monto_bs", 0)) for t in todas_las_transacciones if t.get("tipo") == "Egreso")
                tot_eg_usd = sum(limpiar_monto(t.get("monto_usd", 0)) for t in todas_las_transacciones if t.get("tipo") == "Egreso")
                bal_bs = tot_ing_bs - tot_eg_bs
                bal_usd = tot_ing_usd - tot_eg_usd

                card_ingresos.actualizar_valores(f"Bs. {tot_ing_bs:,.2f}", f"${tot_ing_usd:,.2f}")
                card_egresos.actualizar_valores(f"Bs. {tot_eg_bs:,.2f}", f"${tot_eg_usd:,.2f}")
                card_balance.actualizar_valores(f"Bs. {bal_bs:,.2f}", f"${bal_usd:,.2f}")

                aplicar_filtros()
                lbl_contador.value = f"Registros: {len(transacciones_filtradas)}"
                txt_btn_excel.value = f"EXPORTAR FILTRADOS A EXCEL ({len(transacciones_filtradas)})"
                if nuevos > 0:
                    mostrar_snackbar(page, f"✅ Se sincronizaron {nuevos} movimientos nuevos.", es_exito=True)
                else:
                    mostrar_snackbar(page, "✓ Movimientos actualizados.", es_exito=True)
            except Exception as err:
                mostrar_snackbar(page, f"Aviso: {err}", es_exito=False)
            finally:
                btn_refrescar_sync.icon = ft.Icons.REFRESH
                page.update()

        btn_refrescar_sync = ft.IconButton(
            icon=ft.Icons.REFRESH,
            icon_size=18,
            icon_color=COLOR_ACCENT,
            tooltip="Sincronizar movimientos con la nube",
            on_click=ejecutar_refresco_manual,
        )

        if hasattr(page, "run_task"):
            async def _sincronizar_fondo():
                try:
                    nuevos = await asyncio.to_thread(
                        sincronizar_transacciones_remotas_a_local, negocio_id, codigo_negocio
                    )
                    if nuevos > 0:
                        nonlocal todas_las_transacciones
                        todas_las_transacciones = await asyncio.to_thread(
                            obtener_todas_las_transacciones, negocio_id
                        )
                        tot_ing_bs = sum(limpiar_monto(t.get("monto_bs", 0)) for t in todas_las_transacciones if t.get("tipo") == "Ingreso")
                        tot_ing_usd = sum(limpiar_monto(t.get("monto_usd", 0)) for t in todas_las_transacciones if t.get("tipo") == "Ingreso")
                        tot_eg_bs = sum(limpiar_monto(t.get("monto_bs", 0)) for t in todas_las_transacciones if t.get("tipo") == "Egreso")
                        tot_eg_usd = sum(limpiar_monto(t.get("monto_usd", 0)) for t in todas_las_transacciones if t.get("tipo") == "Egreso")
                        bal_bs = tot_ing_bs - tot_eg_bs
                        bal_usd = tot_ing_usd - tot_eg_usd

                        card_ingresos.actualizar_valores(f"Bs. {tot_ing_bs:,.2f}", f"${tot_ing_usd:,.2f}")
                        card_egresos.actualizar_valores(f"Bs. {tot_eg_bs:,.2f}", f"${tot_eg_usd:,.2f}")
                        card_balance.actualizar_valores(f"Bs. {bal_bs:,.2f}", f"${bal_usd:,.2f}")

                        aplicar_filtros()
                        lbl_contador.value = f"Registros: {len(transacciones_filtradas)}"
                        txt_btn_excel.value = f"EXPORTAR FILTRADOS A EXCEL ({len(transacciones_filtradas)})"
                        page.update()
                except Exception:
                    pass

            page.run_task(_sincronizar_fondo)
    else:
        btn_refrescar_sync = ft.Container(width=0, height=0)

    # El botón de exportación a Excel solo está disponible para el Dueño/Admin
    if not es_empleado:
        controles_vista.append(btn_exportar_excel)

    controles_vista.extend([
        # 5. Cabecera de Movimientos con Contador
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

        # 6. Lista de Tarjetas
        columna_transacciones,
        ft.Container(height=20),
    ])

    return ft.ListView(
        expand=True,
        spacing=14,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        controls=controles_vista,
    )
