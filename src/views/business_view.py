# src/views/business_view.py
import asyncio
import flet as ft
from src.core.session import SessionManager
from src.services.auth_service import cerrar_sesion_activa
from src.database.database import obtener_configuracion, guardar_configuracion
from src.api.config_remoto import (
    obtener_url_servidor,
    diagnosticar_enlace_remoto,
    obtener_url_en_cache,
)
from src.utils.feedback import mostrar_snackbar, cerrar_dialogo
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


def crear_vista_negocio(
    page: ft.Page,
    file_picker: ft.FilePicker = None,
    ir_a_pestana=None,
    on_logout=None,
):
    """Vista de Negocio / Empresa con persistencia real en SQLite, gestión RBAC y verificación de red."""

    sesion_actual = SessionManager.obtener_sesion() or {}
    nombre_guardado = sesion_actual.get("nombre_negocio") or obtener_configuracion("nombre_negocio", "Comercializadora Central")
    rif_guardado = sesion_actual.get("codigo_negocio") or obtener_configuracion("rif_negocio", "J-50123456-0")
    nombre_admin = sesion_actual.get("nombre_usuario", "Administrador")

    txt_nombre_empresa = ft.Text(
        nombre_guardado,
        size=16,
        weight=ft.FontWeight.BOLD,
        color=ft.Colors.WHITE,
    )
    txt_rif_empresa = ft.Text(
        f"{rif_guardado} · Admin: {nombre_admin}",
        size=12,
        color=COLOR_TEXT_MUTED,
    )

    # Modal para editar datos de la empresa
    def modal_editar_empresa(e):
        input_nombre = ft.TextField(
            label="Nombre del Negocio",
            value=obtener_configuracion("nombre_negocio", "Comercializadora Central"),
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )
        input_rif = ft.TextField(
            label="RIF / Identificación Fiscal",
            value=obtener_configuracion("rif_negocio", "J-50123456-0"),
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )

        def guardar_empresa(ev):
            nuevo_n = input_nombre.value.strip() or "Comercializadora Central"
            nuevo_r = input_rif.value.strip() or "J-50123456-0"
            guardar_configuracion("nombre_negocio", nuevo_n)
            guardar_configuracion("rif_negocio", nuevo_r)

            txt_nombre_empresa.value = nuevo_n
            txt_rif_empresa.value = f"{nuevo_r} · Sucursal Principal"
            txt_nombre_empresa.update()
            txt_rif_empresa.update()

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
        if hasattr(page, "show_dialog"):
            page.show_dialog(modal_empresa)
        else:
            page.open(modal_empresa)

    # Modal para cambio de clave con persistencia
    def modal_cambio_clave(e):
        clave_actual_db = obtener_configuracion("clave_caja", "")

        txt_old = ft.TextField(
            label="Clave actual de caja",
            password=True,
            can_reveal_password=True,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )
        txt_new = ft.TextField(
            label="Nueva clave",
            password=True,
            can_reveal_password=True,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )

        def guardar_clave(ev):
            if clave_actual_db:
                from src.core.security import verify_password
                valido = (txt_old.value == clave_actual_db) if "$" not in clave_actual_db else verify_password(txt_old.value, clave_actual_db)
                if not valido:
                    mostrar_snackbar(page, "⚠️ La clave actual es incorrecta", es_exito=False)
                    return

            if not txt_new.value or len(txt_new.value) < 4:
                mostrar_snackbar(page, "⚠️ La nueva clave debe tener al menos 4 caracteres", es_exito=False)
                return

            from src.core.security import hash_password
            guardar_configuracion("clave_caja", hash_password(txt_new.value))
            cerrar_dialogo(page, modal_clave)
            mostrar_snackbar(page, "✅ Clave de seguridad actualizada correctamente", es_exito=True)

        modal_clave = ft.AlertDialog(
            title=ft.Text("Seguridad de Acceso"),
            content=ft.Column([txt_old, txt_new], tight=True, spacing=10),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_clave)),
                ft.FilledButton(
                    "Guardar",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                    on_click=guardar_clave,
                ),
            ],
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(modal_clave)
        else:
            page.open(modal_clave)

    switch_tile_lock = ft.Switch(
        value=SessionManager.es_bloqueo_habilitado(),
        active_color=COLOR_ACCENT,
    )

    def modal_configurar_app_lock(e=None):
        esta_activo = SessionManager.es_bloqueo_habilitado()
        txt_pin_lock = ft.TextField(
            label="PIN Rápido de Dueño (4 dígitos)",
            password=True,
            can_reveal_password=True,
            max_length=4,
            keyboard_type=ft.KeyboardType.NUMBER,
            text_align=ft.TextAlign.CENTER,
            border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
        )
        txt_pin_lock_confirm = ft.TextField(
            label="Confirmar PIN (4 dígitos)",
            password=True,
            can_reveal_password=True,
            max_length=4,
            keyboard_type=ft.KeyboardType.NUMBER,
            text_align=ft.TextAlign.CENTER,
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

        def guardar_config_lock(ev):
            activo = switch_lock_activo.value
            p1 = txt_pin_lock.value.strip()
            p2 = txt_pin_lock_confirm.value.strip()

            if activo:
                if p1 or not obtener_configuracion("app_lock_pin_hash", ""):
                    if len(p1) != 4 or not p1.isdigit():
                        mostrar_snackbar(
                            page,
                            "⚠️ El PIN debe constar exactamente de 4 dígitos numéricos.",
                            es_exito=False,
                        )
                        return
                    if p1 != p2:
                        mostrar_snackbar(
                            page,
                            "⚠️ Los PINs ingresados no coinciden.",
                            es_exito=False,
                        )
                        return

            SessionManager.establecer_bloqueo_habilitado(activo, p1 if p1 else None)
            SessionManager.establecer_huella_habilitada(switch_huella_admin.value)
            cerrar_dialogo(page, modal_lock)
            switch_tile_lock.value = activo
            try:
                switch_tile_lock.update()
            except Exception:
                pass
            mostrar_snackbar(
                page,
                "✅ Seguridad de App Lock actualizada correctamente",
                es_exito=True,
            )

        modal_lock = ft.AlertDialog(
            title=ft.Row(
                [
                    ft.Icon(ft.Icons.SECURITY_ROUNDED, color=COLOR_ACCENT),
                    ft.Text("Bloqueo de Aplicación"),
                ],
                spacing=8,
            ),
            content=ft.Column(
                [
                    ft.Text(
                        "Protege el acceso a la app exigiendo PIN o Huella cada vez que se reabre.",
                        size=12,
                        color=COLOR_TEXT_MUTED,
                    ),
                    switch_lock_activo,
                    ft.Divider(height=1),
                    ft.Text(
                        "Definir PIN de Administrador (4 dígitos)",
                        size=12,
                        weight=ft.FontWeight.W_600,
                    ),
                    txt_pin_lock,
                    txt_pin_lock_confirm,
                    ft.Divider(height=1),
                    switch_huella_admin,
                ],
                tight=True,
                spacing=10,
            ),
            actions=[
                ft.TextButton(
                    "Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_lock)
                ),
                ft.FilledButton(
                    "Guardar",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                    on_click=guardar_config_lock,
                ),
            ],
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(modal_lock)
        else:
            page.open(modal_lock)

    switch_tile_lock.on_change = lambda _: modal_configurar_app_lock()

    # Componentes reactivos del botón y estado del enlace OCR Supabase
    url_inicial = obtener_url_en_cache()
    ultimo_diagnostico = None
    verificando_enlace = False

    icono_enlace_c = ft.Icon(
        ft.Icons.CLOUD_DONE_ROUNDED if url_inicial else ft.Icons.CLOUD_QUEUE_ROUNDED,
        color=COLOR_INCOME if url_inicial else COLOR_ACCENT,
        size=22,
    )
    contenedor_icono_enlace = ft.Container(
        width=40,
        height=40,
        border_radius=ft.BorderRadius.all(12),
        bgcolor=ft.Colors.with_opacity(0.12, COLOR_INCOME if url_inicial else COLOR_ACCENT),
        alignment=ft.Alignment(0, 0),
        content=icono_enlace_c,
    )

    badge_texto_enlace = ft.Text(
        "EN CACHÉ" if url_inicial else "COMPROBAR",
        size=9,
        weight=ft.FontWeight.BOLD,
        color=COLOR_INCOME if url_inicial else COLOR_ACCENT,
    )
    badge_enlace = ft.Container(
        content=badge_texto_enlace,
        padding=ft.Padding.symmetric(horizontal=7, vertical=2),
        border_radius=ft.BorderRadius.all(6),
        bgcolor=ft.Colors.with_opacity(0.12, COLOR_INCOME if url_inicial else COLOR_ACCENT),
    )

    txt_subtitulo_enlace = ft.Text(
        f"Túnel conocido: {url_inicial[:32]}..." if url_inicial else "Toca para diagnosticar conexión con servidor OCR",
        size=11,
        color=COLOR_TEXT_MUTED,
        no_wrap=False,
        max_lines=2,
        overflow=ft.TextOverflow.ELLIPSIS,
    )

    btn_sync_enlace = ft.IconButton(
        icon=ft.Icons.SYNC_ROUNDED,
        icon_color=COLOR_ACCENT,
        tooltip="Diagnosticar conexión",
    )

    def actualizar_ui_enlace():
        try:
            contenedor_icono_enlace.update()
            badge_enlace.update()
            txt_subtitulo_enlace.update()
            btn_sync_enlace.update()
        except Exception:
            try:
                page.update()
            except Exception:
                pass

    def modal_detalle_enlace(res: dict):
        es_ok = res.get("ok", False)
        color_res = COLOR_INCOME if es_ok else COLOR_EXPENSE
        icono_res = ft.Icons.CHECK_CIRCLE_ROUNDED if es_ok else ft.Icons.WARNING_ROUNDED

        filas = [
            ft.Row(
                [
                    ft.Icon(icono_res, color=color_res, size=24),
                    ft.Text(
                        "Servidor OCR en Línea" if es_ok else "Servidor OCR Desconectado",
                        size=15,
                        weight=ft.FontWeight.BOLD,
                        color=color_res,
                    ),
                ],
                spacing=8,
            ),
            ft.Container(height=6),
            ft.Text(f"• Estado: {res.get('mensaje', 'N/A')}", size=12, color=ft.Colors.WHITE),
            ft.Text(f"• Detalle: {res.get('detalle', 'N/A')}", size=12, color=COLOR_TEXT_MUTED),
        ]

        if res.get("latencia_ms") is not None:
            filas.append(
                ft.Text(f"• Latencia de respuesta: {res.get('latencia_ms')} ms", size=12, color=COLOR_ACCENT)
            )

        if res.get("url"):
            filas.extend([
                ft.Container(height=6),
                ft.Text("URL del Túnel Cloudflare:", size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_MUTED),
                ft.Container(
                    bgcolor=COLOR_SURFACE_HIGH,
                    padding=ft.Padding.all(8),
                    border_radius=ft.BorderRadius.all(8),
                    border=ft.Border.all(1, COLOR_BORDER),
                    content=ft.Text(res.get("url"), size=11, selectable=True, color=ft.Colors.WHITE70),
                ),
            ])

        async def reintentar_desde_modal(ev):
            cerrar_dialogo(page, dlg_diag)
            await verificar_conexion_remota(ev)

        dlg_diag = ft.AlertDialog(
            title=ft.Text("Diagnóstico Enlace OCR"),
            content=ft.Column(filas, tight=True, spacing=6),
            actions=[
                ft.TextButton("Cerrar", on_click=lambda _: cerrar_dialogo(page, dlg_diag)),
                ft.FilledButton(
                    "Reintentar Diagnóstico",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                    on_click=reintentar_desde_modal,
                ),
            ],
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(dlg_diag)
        else:
            page.open(dlg_diag)

    # Diagnóstico real de conexión con Supabase / Servidor OCR
    async def verificar_conexion_remota(e=None):
        nonlocal verificando_enlace, ultimo_diagnostico
        if verificando_enlace:
            return
        verificando_enlace = True

        # Animación de carga y estado 'Probando'
        contenedor_icono_enlace.content = ft.ProgressRing(width=20, height=20, stroke_width=2.2, color=COLOR_ACCENT)
        contenedor_icono_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_ACCENT)
        badge_texto_enlace.value = "PROBANDO"
        badge_texto_enlace.color = COLOR_ACCENT
        badge_enlace.bgcolor = ft.Colors.with_opacity(0.15, COLOR_ACCENT)
        txt_subtitulo_enlace.value = "Comprobando Supabase y túnel Cloudflare en PC..."
        txt_subtitulo_enlace.color = COLOR_ACCENT
        btn_sync_enlace.disabled = True

        actualizar_ui_enlace()

        try:
            # Diagnóstico integral en segundo plano sin congelar la UI
            resultado = await asyncio.to_thread(diagnosticar_enlace_remoto, 4.0, 4.0)
            ultimo_diagnostico = resultado

            if resultado.get("ok"):
                url = resultado.get("url", "")
                url_corta = url.replace("https://", "").replace("/api/escanear", "")
                if len(url_corta) > 26:
                    url_corta = f"{url_corta[:24]}..."

                latencia = resultado.get("latencia_ms", 0)
                contenedor_icono_enlace.content = ft.Icon(ft.Icons.CLOUD_DONE_ROUNDED, color=COLOR_INCOME, size=22)
                contenedor_icono_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_INCOME)
                badge_texto_enlace.value = "EN LÍNEA"
                badge_texto_enlace.color = COLOR_INCOME
                badge_enlace.bgcolor = ft.Colors.with_opacity(0.15, COLOR_INCOME)
                txt_subtitulo_enlace.value = f"Túnel activo ({latencia} ms) · {url_corta}"
                txt_subtitulo_enlace.color = COLOR_TEXT_MUTED

                mostrar_snackbar(page, f"✓ Servidor OCR remoto en línea ({latencia} ms)", es_exito=True)
            else:
                contenedor_icono_enlace.content = ft.Icon(ft.Icons.CLOUD_OFF_ROUNDED, color=COLOR_EXPENSE, size=22)
                contenedor_icono_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_EXPENSE)
                badge_texto_enlace.value = "OFFLINE"
                badge_texto_enlace.color = COLOR_EXPENSE
                badge_enlace.bgcolor = ft.Colors.with_opacity(0.15, COLOR_EXPENSE)
                txt_subtitulo_enlace.value = f"{resultado.get('mensaje')} (Toca para ver detalle)"
                txt_subtitulo_enlace.color = COLOR_EXPENSE

                mostrar_snackbar(
                    page,
                    f"⚠️ {resultado.get('mensaje')}: {resultado.get('detalle')}",
                    es_exito=False,
                )
        except Exception as ex:
            contenedor_icono_enlace.content = ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, color=COLOR_EXPENSE, size=22)
            contenedor_icono_enlace.bgcolor = ft.Colors.with_opacity(0.12, COLOR_EXPENSE)
            badge_texto_enlace.value = "ERROR"
            badge_texto_enlace.color = COLOR_EXPENSE
            badge_enlace.bgcolor = ft.Colors.with_opacity(0.15, COLOR_EXPENSE)
            txt_subtitulo_enlace.value = f"Error al diagnosticar: {str(ex)[:40]}"
            txt_subtitulo_enlace.color = COLOR_EXPENSE
            mostrar_snackbar(page, f"Error al diagnosticar: {str(ex)}", es_exito=False)
        finally:
            verificando_enlace = False
            btn_sync_enlace.disabled = False
            actualizar_ui_enlace()

    async def on_click_tile_enlace(e):
        if ultimo_diagnostico:
            modal_detalle_enlace(ultimo_diagnostico)
        else:
            await verificar_conexion_remota(e)

    btn_sync_enlace.on_click = verificar_conexion_remota

    def confirmar_cerrar_sesion(e):
        def ejecutar_salida(ev):
            cerrar_dialogo(page, modal_salida)
            cerrar_sesion_activa()
            mostrar_snackbar(page, "Sesión cerrada correctamente", es_exito=True)
            if on_logout:
                on_logout()

        modal_salida = ft.AlertDialog(
            title=ft.Row(
                [
                    ft.Icon(ft.Icons.LOGOUT_ROUNDED, color=COLOR_EXPENSE, size=24),
                    ft.Text("Cerrar Sesión"),
                ],
                spacing=8,
            ),
            content=ft.Text(f"¿Estás seguro de que deseas salir de la cuenta de {nombre_admin}?", size=13),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_salida)),
                ft.FilledButton(
                    "Cerrar Sesión",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=ejecutar_salida,
                ),
            ],
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(modal_salida)
        else:
            page.open(modal_salida)

    return ft.ListView(
        expand=True,
        spacing=16,
        padding=ft.Padding.symmetric(horizontal=16, vertical=16),
        controls=[
            # 1. Identidad del Negocio (Clicable para editar)
            ft.Container(
                bgcolor=COLOR_SURFACE_HIGH,
                border_radius=ft.BorderRadius.all(18),
                padding=ft.Padding.all(18),
                border=ft.Border.all(1, COLOR_BORDER),
                ink=True,
                on_click=modal_editar_empresa,
                content=ft.Row(
                    spacing=14,
                    controls=[
                        ft.Container(
                            width=56,
                            height=56,
                            border_radius=ft.BorderRadius.all(14),
                            bgcolor=ft.Colors.with_opacity(0.15, COLOR_ACCENT),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(ft.Icons.STOREFRONT_ROUNDED, size=30, color=COLOR_ACCENT),
                        ),
                        ft.Column(
                            spacing=2,
                            expand=True,
                            controls=[
                                ft.Row(
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    controls=[
                                        txt_nombre_empresa,
                                        ft.Icon(ft.Icons.EDIT_ROUNDED, size=16, color=COLOR_TEXT_MUTED),
                                    ],
                                ),
                                txt_rif_empresa,
                                ft.Row(
                                    [
                                        ft.Container(
                                            width=8,
                                            height=8,
                                            border_radius=ft.BorderRadius.all(4),
                                            bgcolor=COLOR_INCOME,
                                        ),
                                        ft.Text(
                                            "Auditoría Activa",
                                            size=11,
                                            color=COLOR_INCOME,
                                            weight=ft.FontWeight.W_500,
                                        ),
                                    ],
                                    spacing=6,
                                ),
                            ],
                        ),
                    ],
                ),
            ),

            # 2. Centro de Conciliación Bancaria
            ft.Text(
                "AUDITORÍA BANCARIA",
                size=12,
                weight=ft.FontWeight.BOLD,
                color=COLOR_TEXT_MUTED,
            ),
            ft.Container(
                bgcolor=COLOR_SURFACE,
                border_radius=ft.BorderRadius.all(16),
                padding=ft.Padding.symmetric(horizontal=16, vertical=8),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.ListTile(
                    content_padding=0,
                    leading=ft.Icon(ft.Icons.VERIFIED_USER_ROUNDED, color=COLOR_ACCENT),
                    title=ft.Text("Conciliación Bancaria Automática", size=13, weight=ft.FontWeight.W_600),
                    subtitle=ft.Text(
                        "Cotejar comprobantes OCR vs extractos oficiales (Mercantil, BNC, BDV)",
                        size=11,
                        color=COLOR_TEXT_MUTED,
                    ),
                    trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                    on_click=lambda _: ir_a_pestana(4) if ir_a_pestana else None,
                ),
            ),

            # 3. Equipo y Código de Negocio
            ft.Text(
                "EQUIPO Y VINCULACIÓN",
                size=12,
                weight=ft.FontWeight.BOLD,
                color=COLOR_TEXT_MUTED,
            ),
            ft.Container(
                bgcolor=COLOR_SURFACE,
                border_radius=ft.BorderRadius.all(16),
                padding=ft.Padding.symmetric(horizontal=16, vertical=8),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.ListTile(
                    content_padding=0,
                    leading=ft.Icon(ft.Icons.BADGE_ROUNDED, color=COLOR_ACCENT),
                    title=ft.Text("Código de Negocio y Operadores", size=13, weight=ft.FontWeight.W_600),
                    subtitle=ft.Text(
                        "Administrar código ADIA-XXXX y autorizar personal de caja",
                        size=11,
                        color=COLOR_TEXT_MUTED,
                    ),
                    trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                    on_click=lambda _: ir_a_pestana(5) if ir_a_pestana else None,
                ),
            ),

            # 4. Base de Datos y Seguridad
            ft.Text(
                "DATOS Y SEGURIDAD",
                size=12,
                weight=ft.FontWeight.BOLD,
                color=COLOR_TEXT_MUTED,
            ),
            ft.Container(
                bgcolor=COLOR_SURFACE,
                border_radius=ft.BorderRadius.all(16),
                padding=ft.Padding.symmetric(horizontal=16, vertical=8),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                content=ft.Column(
                    spacing=0,
                    controls=[
                        ft.ListTile(
                            content_padding=ft.Padding.symmetric(horizontal=0, vertical=4),
                            leading=contenedor_icono_enlace,
                            title=ft.Row(
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Text("Estado Enlace OCR Supabase", size=13, weight=ft.FontWeight.W_600),
                                    badge_enlace,
                                ],
                            ),
                            subtitle=txt_subtitulo_enlace,
                            trailing=btn_sync_enlace,
                            on_click=on_click_tile_enlace,
                        ),
                        ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                        ft.ListTile(
                            content_padding=0,
                            leading=ft.Icon(ft.Icons.LOCK_ROUNDED, color=COLOR_ACCENT if SessionManager.es_bloqueo_habilitado() else COLOR_TEXT_MUTED),
                            title=ft.Text("Bloqueo de Pantalla (App Lock)", size=13, weight=ft.FontWeight.W_600),
                            subtitle=ft.Text("Exigir PIN o Huella al reabrir la aplicación", size=11, color=COLOR_TEXT_MUTED),
                            trailing=switch_tile_lock,
                            on_click=modal_configurar_app_lock,
                        ),
                        ft.Divider(color=COLOR_BORDER_SUBTLE, height=1),
                        ft.ListTile(
                            content_padding=0,
                            leading=ft.Icon(ft.Icons.LOCK_RESET_ROUNDED, color=COLOR_TEXT_MUTED),
                            title=ft.Text("Cambiar Contraseña", size=13, weight=ft.FontWeight.W_600),
                            subtitle=ft.Text("Modificar clave de acceso a la caja", size=11, color=COLOR_TEXT_MUTED),
                            trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT, color=COLOR_TEXT_MUTED, size=20),
                            on_click=modal_cambio_clave,
                        ),
                    ],
                ),
            ),

            # 5. Botón de Salir
            ft.Container(height=4),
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
            ft.Container(height=20),
        ],
    )