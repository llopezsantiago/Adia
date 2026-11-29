# src/views/business_view.py
"""Centro de Mando Administrativo (Business Hub) para Adia Mobile.

Estructura modular con pestañas internas:
- Pestaña 0: Tesorería FX (Compra/Venta de Divisas y Arqueo de Billeteras)
- Pestaña 1: Conciliación Bancaria Automática
- Pestaña 2: Gestión (Datos de Empresa, Operadores, Exportación Excel y Seguridad)
"""

import asyncio
from datetime import datetime
import threading
import flet as ft
from src.core.session import SessionManager
from src.services.auth_service import cambiar_password_dueno, cerrar_sesion_activa
from src.database.database import (
    actualizar_datos_negocio_db,
    guardar_configuracion,
    obtener_configuracion,
    obtener_negocio_por_id,
    obtener_todas_las_transacciones,
)
from src.api.config_remoto import (
    obtener_url_servidor,
    diagnosticar_enlace_remoto,
    obtener_url_en_cache,
)
from src.utils.feedback import abrir_dialogo, mostrar_snackbar, cerrar_dialogo
from src.utils.excel_exporter import generar_reporte_excel_bytes
from src.views.fx_treasury_component import crear_componente_tesoreria_fx
from src.views.reconciliation_view import crear_vista_conciliacion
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


def crear_vista_negocio(
    page: ft.Page,
    file_picker: ft.FilePicker = None,
    ir_a_pestana=None,
    on_logout=None,
    on_cambio_balance=None,
    subpestana_inicial: int = 0,
):
    """Vista principal de Administración y Negocio estructurada como Hub Modular."""

    sesion_actual = SessionManager.obtener_sesion() or {}
    negocio_id = sesion_actual.get("negocio_id", 1)
    negocio_info = obtener_negocio_por_id(negocio_id) if negocio_id else None

    nombre_guardado = (
        (negocio_info.get("nombre_comercio") if negocio_info else None)
        or sesion_actual.get("nombre_negocio")
        or obtener_configuracion("nombre_negocio", "Comercializadora Central")
    )
    rif_guardado = (
        (negocio_info.get("rif") if negocio_info else None)
        or obtener_configuracion("rif_negocio", "J-50123456-0")
    )
    codigo_vinculacion = (
        (negocio_info.get("codigo_vinculacion") if negocio_info else None)
        or sesion_actual.get("codigo_negocio", "")
    )
    nombre_admin = sesion_actual.get("nombre_usuario", "Administrador")
    estado_empresa = {"nombre": nombre_guardado, "rif": rif_guardado}

    # Callback para notificar cambios de balance ejecutados en Tesorería FX
    def al_cambiar_balance_fx():
        if page:
            setattr(page, "_balance_modificado", True)
        if callable(on_cambio_balance):
            try:
                on_cambio_balance()
            except Exception:
                pass

    # Contenedor dinámico de la sub-vista activa dentro del Hub
    cuerpo_subvista = ft.Container(expand=True)
    pestaña_activa = 0  # 0: Tesorería FX, 1: Conciliación, 2: Gestión

    # ==========================================
    # MODALES Y ACCIONES DE GESTIÓN (PESTAÑA 2)
    # ==========================================
    txt_nombre_empresa = ft.Text(
        nombre_guardado,
        size=14,
        weight=ft.FontWeight.BOLD,
        color=ft.Colors.WHITE,
    )
    txt_rif_empresa = ft.Text(
        f"RIF: {rif_guardado}\nAdmin: {nombre_admin}",
        size=11,
        color=COLOR_TEXT_MUTED,
    )

    def modal_editar_empresa(e):
        info_reciente = obtener_negocio_por_id(negocio_id) if negocio_id else None
        val_nombre = (info_reciente.get("nombre_comercio") if info_reciente else None) or estado_empresa["nombre"]
        val_rif = (info_reciente.get("rif") if info_reciente else None) or estado_empresa["rif"]

        input_nombre = ft.TextField(
            label="Nombre del Negocio",
            value=val_nombre,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )
        input_rif = ft.TextField(
            label="RIF / Identificación Fiscal",
            value=val_rif,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )

        def guardar_empresa(ev):
            nuevo_n = input_nombre.value.strip() or "Comercializadora Central"
            nuevo_r = input_rif.value.strip().upper() or "J-50123456-0"
            actualizar_datos_negocio_db(negocio_id, nuevo_n, nuevo_r)
            estado_empresa["nombre"] = nuevo_n
            estado_empresa["rif"] = nuevo_r

            if codigo_vinculacion:
                def _sync_neg():
                    try:
                        import src.services.cloud_sync_service as cloud_sync
                        cloud_sync.sincronizar_negocio_cloud({
                            "codigo_vinculacion": codigo_vinculacion,
                            "nombre_comercio": nuevo_n,
                            "rif": nuevo_r,
                        })
                    except Exception:
                        pass
                threading.Thread(target=_sync_neg, daemon=True).start()

            txt_nombre_empresa.value = nuevo_n
            txt_rif_empresa.value = f"RIF: {nuevo_r}\nAdmin: {nombre_admin}"
            try:
                txt_nombre_empresa.update()
                txt_rif_empresa.update()
            except Exception:
                pass

            cerrar_dialogo(page, modal_empresa)
            mostrar_snackbar(page, "Datos del negocio actualizados con éxito", es_exito=True)

        modal_empresa = ft.AlertDialog(
            title=ft.Text("Datos de la Empresa"),
            content=ft.Column([input_nombre, input_rif], tight=True, spacing=10),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_empresa)),
                ft.FilledButton(
                    "Guardar",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                    on_click=guardar_empresa,
                ),
            ],
        )
        abrir_dialogo(page, modal_empresa)

    def modal_cambio_clave(e):
        txt_old = ft.TextField(
            label="Contraseña maestra actual",
            password=True,
            can_reveal_password=True,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )
        txt_new = ft.TextField(
            label="Nueva contraseña maestra (mín. 6 caracteres)",
            password=True,
            can_reveal_password=True,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )
        txt_confirm = ft.TextField(
            label="Confirmar nueva contraseña",
            password=True,
            can_reveal_password=True,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )

        def guardar_clave(ev):
            if txt_confirm.value and txt_new.value != txt_confirm.value:
                mostrar_snackbar(page, "⚠️ La nueva contraseña y su confirmación no coinciden", es_exito=False)
                return

            admin_uid = sesion_actual.get("usuario_id")
            ok, msg = cambiar_password_dueno(
                password_actual=txt_old.value or "",
                nueva_password=txt_new.value or "",
                admin_id=admin_uid,
                negocio_id=negocio_id,
            )
            if not ok:
                mostrar_snackbar(page, msg, es_exito=False)
                return

            cerrar_dialogo(page, modal_clave)
            mostrar_snackbar(page, msg, es_exito=True)

        modal_clave = ft.AlertDialog(
            title=ft.Text("Cambiar Contraseña Maestra"),
            content=ft.Column([txt_old, txt_new, txt_confirm], tight=True, spacing=10),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_clave)),
                ft.FilledButton(
                    "Guardar",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                    on_click=guardar_clave,
                ),
            ],
        )
        abrir_dialogo(page, modal_clave)

    switch_tile_lock = ft.Switch(
        value=SessionManager.es_bloqueo_habilitado(),
        active_color=COLOR_ACCENT,
    )

    def modal_configurar_app_lock(e=None):
        esta_activo = SessionManager.es_bloqueo_habilitado()
        txt_pin_lock = ft.TextField(
            label="PIN (4 dígitos)",
            password=True,
            can_reveal_password=True,
            max_length=4,
            keyboard_type=ft.KeyboardType.NUMBER,
            text_align=ft.TextAlign.CENTER,
            dense=True,
            content_padding=14,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )
        txt_pin_lock_confirm = ft.TextField(
            label="Confirmar PIN",
            password=True,
            can_reveal_password=True,
            max_length=4,
            keyboard_type=ft.KeyboardType.NUMBER,
            text_align=ft.TextAlign.CENTER,
            dense=True,
            content_padding=14,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )
        switch_lock_activo = ft.Switch(
            label="Exigir bloqueo al entrar",
            value=esta_activo,
            active_color=COLOR_ACCENT,
        )
        switch_huella_admin = ft.Switch(
            label="Permitir huella dactilar",
            value=SessionManager.es_huella_habilitada(),
            active_color=COLOR_ACCENT,
        )

        def cancelar_config_lock(ev):
            cerrar_dialogo(page, modal_lock)
            switch_tile_lock.value = SessionManager.es_bloqueo_habilitado()
            try:
                switch_tile_lock.update()
            except Exception:
                pass

        def guardar_config_lock(ev):
            activo = switch_lock_activo.value
            p1 = txt_pin_lock.value.strip()
            p2 = txt_pin_lock_confirm.value.strip()

            if activo:
                if p1 or not SessionManager.obtener_pin_admin_hash():
                    if len(p1) != 4 or not p1.isdigit():
                        mostrar_snackbar(page, "⚠️ El PIN debe constar exactamente de 4 dígitos numéricos.", es_exito=False)
                        return
                    if p1 != p2:
                        mostrar_snackbar(page, "⚠️ Los PINs ingresados no coinciden.", es_exito=False)
                        return

            SessionManager.establecer_bloqueo_habilitado(activo, p1 if p1 else None)
            SessionManager.establecer_huella_habilitada(switch_huella_admin.value)
            cerrar_dialogo(page, modal_lock)
            switch_tile_lock.value = SessionManager.es_bloqueo_habilitado()
            try:
                switch_tile_lock.update()
            except Exception:
                pass
            mostrar_snackbar(page, "✅ Seguridad de App Lock actualizada correctamente", es_exito=True)

        modal_lock = ft.AlertDialog(
            title=ft.Row([ft.Icon(ft.Icons.SECURITY_ROUNDED, color=COLOR_ACCENT), ft.Text("Bloqueo de Aplicación")], spacing=8),
            content=ft.Container(
                width=340,
                content=ft.Column(
                    scroll=ft.ScrollMode.ADAPTIVE,
                    spacing=12,
                    controls=[
                        ft.Text("Protege el acceso a la app exigiendo PIN o Huella cada vez que se reabre.", size=12, color=COLOR_TEXT_MUTED),
                        switch_lock_activo,
                        ft.Divider(height=1),
                        ft.Text("Definir PIN de Administrador (4 dígitos)", size=12, weight=ft.FontWeight.W_600),
                        txt_pin_lock,
                        txt_pin_lock_confirm,
                        ft.Divider(height=1),
                        switch_huella_admin,
                    ],
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=cancelar_config_lock),
                ft.FilledButton("Guardar", style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"), on_click=guardar_config_lock),
            ],
        )
        abrir_dialogo(page, modal_lock)

    switch_tile_lock.on_change = lambda _: modal_configurar_app_lock()

    # Diagnóstico de enlace OCR Supabase
    url_inicial = obtener_url_en_cache()
    icono_enlace_c = ft.Icon(
        ft.Icons.CLOUD_DONE_ROUNDED if url_inicial else ft.Icons.CLOUD_QUEUE_ROUNDED,
        color=COLOR_INCOME if url_inicial else COLOR_ACCENT,
        size=22,
    )
    contenedor_icono_enlace = ft.Container(
        width=38,
        height=38,
        border_radius=ft.BorderRadius.all(10),
        bgcolor=ft.Colors.with_opacity(0.12, COLOR_INCOME if url_inicial else COLOR_ACCENT),
        alignment=ft.Alignment(0, 0),
        content=icono_enlace_c,
    )
    badge_texto_enlace = ft.Text("EN CACHÉ" if url_inicial else "COMPROBAR", size=9, weight=ft.FontWeight.BOLD, color=COLOR_INCOME if url_inicial else COLOR_ACCENT)
    badge_enlace = ft.Container(
        content=badge_texto_enlace,
        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
        border_radius=ft.BorderRadius.all(6),
        bgcolor=ft.Colors.with_opacity(0.12, COLOR_INCOME if url_inicial else COLOR_ACCENT),
    )
    txt_subtitulo_enlace = ft.Text(
        f"Túnel: {url_inicial[:28]}..." if url_inicial else "Toca para diagnosticar conexión con servidor OCR",
        size=11,
        color=COLOR_TEXT_MUTED,
    )

    async def ejecutar_diagnostico_enlace(ev=None):
        badge_texto_enlace.value = "PROBANDO..."
        badge_texto_enlace.color = COLOR_ACCENT
        badge_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_ACCENT)
        txt_subtitulo_enlace.value = "Consultando endpoint en Supabase..."
        try:
            badge_enlace.update()
            txt_subtitulo_enlace.update()
        except Exception:
            pass

        diag = await asyncio.to_thread(diagnosticar_enlace_remoto)
        if diag.get("ok"):
            icono_enlace_c.name = ft.Icons.CLOUD_DONE_ROUNDED
            icono_enlace_c.color = COLOR_INCOME
            contenedor_icono_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_INCOME)
            badge_texto_enlace.value = "EN LÍNEA"
            badge_texto_enlace.color = COLOR_INCOME
            badge_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_INCOME)
            txt_subtitulo_enlace.value = f"✓ {diag.get('url', '')[:30]}... ({diag.get('latencia_ms', 0)} ms)"
            mostrar_snackbar(page, "✅ Enlace OCR verificado correctamente", es_exito=True)
        else:
            icono_enlace_c.name = ft.Icons.CLOUD_OFF_ROUNDED
            icono_enlace_c.color = COLOR_EXPENSE
            contenedor_icono_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_EXPENSE)
            badge_texto_enlace.value = "ERROR"
            badge_texto_enlace.color = COLOR_EXPENSE
            badge_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_EXPENSE)
            msg_err = diag.get("mensaje") or diag.get("error") or "Sin conexión con servidor OCR"
            det_err = diag.get("detalle") or ""
            txt_subtitulo_enlace.value = f"⚠️ {msg_err}" + (f" ({det_err})" if det_err else "")
            mostrar_snackbar(page, f"⚠️ {msg_err}. {det_err}".strip(), es_exito=False)

        try:
            contenedor_icono_enlace.update()
            badge_enlace.update()
            txt_subtitulo_enlace.update()
        except Exception:
            pass

    # Exportación Contable a Excel
    async def exportar_excel(ev):
        if not file_picker:
            mostrar_snackbar(page, "⚠️ Selector de archivos no disponible en este dispositivo.", es_exito=False)
            return

        fecha_str = datetime.now().strftime("%Y%m%d")
        nom_sanitizado = nombre_guardado.replace(" ", "_").replace("/", "_")

        try:
            todas_tx = await asyncio.to_thread(obtener_todas_las_transacciones, negocio_id)
            exito, excel_bytes, msg = await asyncio.to_thread(generar_reporte_excel_bytes, todas_tx)
            if not exito or not excel_bytes:
                mostrar_snackbar(page, f"⚠️ {msg}", es_exito=False)
                return

            path_salida = await file_picker.save_file(
                dialog_title="Exportar Reporte Contable a Excel",
                file_name=f"Reporte_Contable_{nom_sanitizado}_{fecha_str}.xlsx",
                allowed_extensions=["xlsx"],
                src_bytes=excel_bytes,
            )
            if path_salida:
                mostrar_snackbar(page, f"✅ Se exportaron {len(todas_tx)} transacciones a Excel exitosamente.", es_exito=True)
        except Exception as ex:
            mostrar_snackbar(page, f"Error al exportar: {ex}", es_exito=False)

    def confirmar_cerrar_sesion(ev):
        dlg_logout = ft.AlertDialog(
            title=ft.Text("Cerrar Sesión"),
            content=ft.Text("¿Estás seguro de que deseas salir del centro de administración?", size=13),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_logout)),
                ft.FilledButton(
                    "Salir",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=lambda _: (
                        cerrar_dialogo(page, dlg_logout),
                        cerrar_sesion_activa(),
                        on_logout() if on_logout else (setattr(page, "route", "/login"), page.update()),
                    ),
                ),
            ],
        )
        abrir_dialogo(page, dlg_logout)

    # Vista interna de la Pestaña 2: Gestión
    def construir_vista_gestion() -> ft.Control:
        return ft.ListView(
            expand=True,
            spacing=14,
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            controls=[
                # 1. Tarjeta Identidad del Negocio
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(16),
                    padding=ft.Padding.all(16),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    ink=True,
                    on_click=modal_editar_empresa,
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=8,
                        controls=[
                            ft.Row(
                                spacing=12,
                                expand=True,
                                controls=[
                                    ft.Container(
                                        width=44,
                                        height=44,
                                        border_radius=ft.BorderRadius.all(12),
                                        bgcolor=ft.Colors.with_opacity(0.12, COLOR_ACCENT),
                                        alignment=ft.Alignment(0, 0),
                                        content=ft.Icon(ft.Icons.STOREFRONT_ROUNDED, color=COLOR_ACCENT, size=24),
                                    ),
                                    ft.Column(
                                        spacing=3,
                                        expand=True,
                                        controls=[
                                            txt_nombre_empresa,
                                            txt_rif_empresa,
                                        ],
                                    ),
                                ],
                            ),
                            ft.IconButton(
                                icon=ft.Icons.EDIT_OUTLINED,
                                icon_color=COLOR_ACCENT,
                                tooltip="Editar Datos del Negocio",
                                on_click=modal_editar_empresa,
                            ),
                        ],
                    ),
                ),

                # 2. Equipo y Operadores
                ft.Text("EQUIPO Y VINCULACIÓN", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    content=ft.ListTile(
                        content_padding=0,
                        leading=ft.Icon(ft.Icons.BADGE_ROUNDED, color=COLOR_ACCENT, size=22),
                        title=ft.Text("Código de Negocio y Operadores", size=13, weight=ft.FontWeight.W_600),
                        subtitle=ft.Text("Gestionar código ADIA-XXXX y autorizaciones de caja", size=11, color=COLOR_TEXT_MUTED),
                        trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                        on_click=lambda _: ir_a_pestana(5) if ir_a_pestana else None,
                    ),
                ),

                # 3. Exportación y Auditoría
                ft.Text("REPORTES Y ARQUEO", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    content=ft.Column(
                        spacing=0,
                        controls=[
                            ft.ListTile(
                                content_padding=0,
                                leading=ft.Icon(ft.Icons.TABLE_VIEW_ROUNDED, color=COLOR_INCOME, size=22),
                                title=ft.Text("Exportar Reporte a Excel (.xlsx)", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Descargar libro contable con ventas, compras y conciliación", size=11, color=COLOR_TEXT_MUTED),
                                trailing=ft.Icon(ft.Icons.DOWNLOAD_ROUNDED, color=COLOR_INCOME, size=20),
                                on_click=exportar_excel,
                            ),
                            ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                            ft.ListTile(
                                content_padding=0,
                                leading=ft.Icon(ft.Icons.HISTORY_ROUNDED, color=COLOR_ACCENT, size=22),
                                title=ft.Text("Historial Completo de Movimientos", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Explorar comprobantes con filtros y búsqueda avanzada", size=11, color=COLOR_TEXT_MUTED),
                                trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                                on_click=lambda _: ir_a_pestana(0) if ir_a_pestana else None,
                            ),
                        ],
                    ),
                ),

                # 4. Seguridad y Diagnóstico
                ft.Text("SEGURIDAD Y CONEXIÓN", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                ft.Container(
                    bgcolor=COLOR_SURFACE,
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                    content=ft.Column(
                        spacing=0,
                        controls=[
                            ft.ListTile(
                                content_padding=0,
                                leading=contenedor_icono_enlace,
                                title=ft.Text("Estado Enlace OCR", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Column(
                                    spacing=4,
                                    tight=True,
                                    controls=[
                                        ft.Row(
                                            spacing=6,
                                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                            controls=[
                                                badge_enlace,
                                                ft.Text("Supabase Cloud", size=10, color=COLOR_TEXT_MUTED),
                                            ],
                                        ),
                                        txt_subtitulo_enlace,
                                    ],
                                ),
                                trailing=ft.IconButton(
                                    icon=ft.Icons.REFRESH,
                                    icon_color=COLOR_TEXT_MUTED,
                                    tooltip="Probar conexión",
                                    on_click=ejecutar_diagnostico_enlace,
                                ),
                                on_click=ejecutar_diagnostico_enlace,
                            ),
                            ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                            ft.ListTile(
                                content_padding=0,
                                leading=ft.Icon(ft.Icons.LOCK_ROUNDED, color=COLOR_ACCENT if SessionManager.es_bloqueo_habilitado() else COLOR_TEXT_MUTED, size=22),
                                title=ft.Text("Bloqueo de Aplicación (App Lock)", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Exigir PIN o Huella al reabrir la app", size=11, color=COLOR_TEXT_MUTED),
                                trailing=switch_tile_lock,
                                on_click=modal_configurar_app_lock,
                            ),
                            ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                            ft.ListTile(
                                content_padding=0,
                                leading=ft.Icon(ft.Icons.LOCK_RESET_ROUNDED, color=COLOR_TEXT_MUTED, size=22),
                                title=ft.Text("Cambiar Contraseña Maestra", size=13, weight=ft.FontWeight.W_600),
                                subtitle=ft.Text("Modificar clave de acceso del administrador", size=11, color=COLOR_TEXT_MUTED),
                                trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                                on_click=modal_cambio_clave,
                            ),
                        ],
                    ),
                ),

                # 5. Salir
                ft.Container(height=6),
                ft.OutlinedButton(
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=8,
                        controls=[
                            ft.Icon(ft.Icons.LOGOUT, color=COLOR_EXPENSE, size=18),
                            ft.Text("Cerrar Sesión", color=COLOR_EXPENSE, weight=ft.FontWeight.BOLD, size=13),
                        ],
                    ),
                    style=ft.ButtonStyle(
                        side=ft.BorderSide(1.5, COLOR_EXPENSE),
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                    ),
                    height=46,
                    on_click=confirmar_cerrar_sesion,
                ),
                ft.Container(height=16),
            ],
        )

    # ==========================================
    # SELECTOR DE PESTAÑAS SECUNDARIAS SUPERIOR
    # ==========================================
    # Botón Pestaña 0: Tesorería FX
    btn_tab_fx = ft.Container(
        expand=True,
        bgcolor=COLOR_ACCENT,
        padding=ft.Padding.symmetric(vertical=8, horizontal=6),
        border_radius=ft.BorderRadius.all(10),
        alignment=ft.Alignment(0, 0),
        ink=True,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=5,
            controls=[
                ft.Icon(ft.Icons.CURRENCY_EXCHANGE_ROUNDED, color="#0B0F19", size=16),
                ft.Text("Tesorería FX", size=11, weight=ft.FontWeight.BOLD, color="#0B0F19"),
            ],
        ),
    )

    # Botón Pestaña 1: Conciliación
    btn_tab_concil = ft.Container(
        expand=True,
        bgcolor=COLOR_SURFACE_HIGH,
        padding=ft.Padding.symmetric(vertical=8, horizontal=6),
        border_radius=ft.BorderRadius.all(10),
        alignment=ft.Alignment(0, 0),
        ink=True,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=5,
            controls=[
                ft.Icon(ft.Icons.VERIFIED_USER_ROUNDED, color=COLOR_TEXT_MUTED, size=16),
                ft.Text("Conciliación", size=11, weight=ft.FontWeight.NORMAL, color=COLOR_TEXT_MUTED),
            ],
        ),
    )

    # Botón Pestaña 2: Gestión
    btn_tab_gestion = ft.Container(
        expand=True,
        bgcolor=COLOR_SURFACE_HIGH,
        padding=ft.Padding.symmetric(vertical=8, horizontal=6),
        border_radius=ft.BorderRadius.all(10),
        alignment=ft.Alignment(0, 0),
        ink=True,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=5,
            controls=[
                ft.Icon(ft.Icons.TUNE_ROUNDED, color=COLOR_TEXT_MUTED, size=16),
                ft.Text("Gestión", size=11, weight=ft.FontWeight.NORMAL, color=COLOR_TEXT_MUTED),
            ],
        ),
    )

    def cambiar_pestana_interna(idx: int):
        nonlocal pestaña_activa
        pestaña_activa = idx

        # Reset estilo visual de las 3 pestañas
        btn_tab_fx.bgcolor = COLOR_SURFACE_HIGH
        btn_tab_fx.content.controls[0].color = COLOR_TEXT_MUTED
        btn_tab_fx.content.controls[1].color = COLOR_TEXT_MUTED
        btn_tab_fx.content.controls[1].weight = ft.FontWeight.NORMAL

        btn_tab_concil.bgcolor = COLOR_SURFACE_HIGH
        btn_tab_concil.content.controls[0].color = COLOR_TEXT_MUTED
        btn_tab_concil.content.controls[1].color = COLOR_TEXT_MUTED
        btn_tab_concil.content.controls[1].weight = ft.FontWeight.NORMAL

        btn_tab_gestion.bgcolor = COLOR_SURFACE_HIGH
        btn_tab_gestion.content.controls[0].color = COLOR_TEXT_MUTED
        btn_tab_gestion.content.controls[1].color = COLOR_TEXT_MUTED
        btn_tab_gestion.content.controls[1].weight = ft.FontWeight.NORMAL

        if idx == 0:
            btn_tab_fx.bgcolor = COLOR_ACCENT
            btn_tab_fx.content.controls[0].color = "#0B0F19"
            btn_tab_fx.content.controls[1].color = "#0B0F19"
            btn_tab_fx.content.controls[1].weight = ft.FontWeight.BOLD
            cuerpo_subvista.content = crear_componente_tesoreria_fx(page, on_cambio_balance=al_cambiar_balance_fx)

        elif idx == 1:
            btn_tab_concil.bgcolor = COLOR_ACCENT
            btn_tab_concil.content.controls[0].color = "#0B0F19"
            btn_tab_concil.content.controls[1].color = "#0B0F19"
            btn_tab_concil.content.controls[1].weight = ft.FontWeight.BOLD
            cuerpo_subvista.content = crear_vista_conciliacion(page, file_picker, ir_a_pestana)

        elif idx == 2:
            btn_tab_gestion.bgcolor = COLOR_ACCENT
            btn_tab_gestion.content.controls[0].color = "#0B0F19"
            btn_tab_gestion.content.controls[1].color = "#0B0F19"
            btn_tab_gestion.content.controls[1].weight = ft.FontWeight.BOLD
            cuerpo_subvista.content = construir_vista_gestion()

        try:
            btn_tab_fx.update()
            btn_tab_concil.update()
            btn_tab_gestion.update()
            cuerpo_subvista.update()
        except Exception:
            try:
                page.update()
            except Exception:
                pass

    btn_tab_fx.on_click = lambda _: cambiar_pestana_interna(0)
    btn_tab_concil.on_click = lambda _: cambiar_pestana_interna(1)
    btn_tab_gestion.on_click = lambda _: cambiar_pestana_interna(2)

    # Barra superior de navegación interna (Pills compactos)
    barra_pestanas_hub = ft.Container(
        bgcolor=COLOR_SURFACE,
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        border=ft.Border(bottom=ft.BorderSide(1, COLOR_BORDER_SUBTLE)),
        content=ft.Row(
            spacing=8,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            controls=[
                btn_tab_fx,
                btn_tab_concil,
                btn_tab_gestion,
            ],
        ),
    )

    # Vista inicial según subpestana_inicial (0: Tesorería FX, 1: Conciliación, 2: Gestión)
    cambiar_pestana_interna(subpestana_inicial if subpestana_inicial in (0, 1, 2) else 0)

    return ft.Column(
        expand=True,
        spacing=0,
        controls=[
            barra_pestanas_hub,
            cuerpo_subvista,
        ],
    )
