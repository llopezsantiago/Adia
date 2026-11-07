import asyncio
import flet as ft
from src.database.database import inicializar_bd
from src.core.session import SessionManager
from src.services.auth_service import cerrar_sesion_activa, cambiar_pin_empleado
from src.utils.feedback import mostrar_snackbar, cerrar_dialogo
from src.components.navigation_bar import MobileBottomBar
from src.views.auth_view import crear_vista_auth
from src.views.app_lock_view import crear_vista_app_lock
from src.views.form_view import crear_formulario_registro
from src.views.dashboard_view import crear_vista_dashboard
from src.views.business_view import crear_vista_negocio
from src.views.reconciliation_view import crear_vista_conciliacion
from src.views.staff_manage_view import crear_vista_gestion_personal
from src.theme.colors import (
    COLOR_BG,
    COLOR_ACCENT,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_TEXT_MUTED,
    COLOR_BORDER_SUBTLE,
)


def main(page: ft.Page):
    # Polyfill de compatibilidad para APIs de diálogo en Flet 1.0.x
    if not hasattr(page, "open"):
        def _open(control):
            if hasattr(page, "show_dialog"):
                page.show_dialog(control)
            else:
                page.overlay.append(control)
                control.open = True
                page.update()
        page.open = _open

    if not hasattr(page, "close"):
        def _close(control=None):
            if hasattr(page, "pop_dialog"):
                page.pop_dialog()
            elif control is not None:
                control.open = False
                control.update()
            else:
                page.update()
        page.close = _close

    # Inicialización de la base de datos local SQLite y migraciones RBAC
    inicializar_bd()

    page.title = "Adia Mobile"
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = COLOR_BG
    page.padding = 0

    # Adaptabilidad responsiva de ventana: en desktop permite redimensionar libremente;
    # en dispositivos móviles se adapta de forma 100% fluida a la pantalla nativa.
    try:
        if hasattr(page, "window"):
            page.window.resizable = True
            if not (hasattr(page, "platform") and page.platform in [ft.PagePlatform.ANDROID, ft.PagePlatform.IOS]):
                page.window.width = 412
                page.window.height = 890
    except Exception:
        pass

    # Instancia de FilePicker (Service control en Flet 1.0+)
    file_picker = ft.FilePicker()

    # Diálogo de notificaciones del sistema
    def mostrar_notificaciones(e):
        es_admin = SessionManager.es_admin()
        sesion = SessionManager.obtener_sesion() or {}
        rol_desc = "Administrador del Negocio" if es_admin else f"Operador: {sesion.get('nombre_usuario', '')}"

        dlg = ft.AlertDialog(
            title=ft.Row(
                [ft.Icon(ft.Icons.NOTIFICATIONS_ROUNDED, color=COLOR_ACCENT), ft.Text("Notificaciones")],
                spacing=8,
            ),
            content=ft.Text(
                f"• Perfil activo: {rol_desc}.\n"
                "• Sistema OCR remoto enlazado vía Supabase y Cloudflare.\n"
                "• Tasas oficiales BCV sincronizadas.\n"
                "• Control de acceso basado en roles (RBAC) activo.\n"
                "• Base de datos local SQLite en modo WAL.",
                size=13,
            ),
            actions=[
                ft.FilledButton(
                    "Entendido",
                    style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                    on_click=lambda _: cerrar_dialogo(page, dlg),
                )
            ],
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(dlg)
        else:
            page.open(dlg)

    # Contenedor dinámico del cuerpo de la aplicación
    cuerpo = ft.Container(expand=True)

    # Callbacks de ciclo de sesión
    def al_cerrar_sesion():
        cerrar_sesion_activa()
        montar_interfaz()

    def al_iniciar_sesion(sesion_datos):
        SessionManager.desbloquear()
        montar_interfaz()

    def al_desbloquear_app():
        montar_interfaz()

    def bloquear_pantalla(e=None):
        SessionManager.bloquear()
        montar_interfaz()

    def confirmar_logout_rapido(e):
        sesion = SessionManager.obtener_sesion() or {}
        nombre_u = sesion.get("nombre_usuario", "Usuario")
        modal_logout = ft.AlertDialog(
            title=ft.Row([ft.Icon(ft.Icons.LOGOUT_ROUNDED, color=COLOR_EXPENSE), ft.Text("Cerrar Sesión")], spacing=8),
            content=ft.Text(f"¿Deseas cerrar la sesión activa de '{nombre_u}'?", size=13),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_logout)),
                ft.FilledButton(
                    "Cerrar Sesión",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=lambda _: (cerrar_dialogo(page, modal_logout), al_cerrar_sesion()),
                ),
            ],
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(modal_logout)
        else:
            page.open(modal_logout)

    def mostrar_modal_sesion_suspendida():
        SessionManager.cerrar_sesion()
        dlg_susp = ft.AlertDialog(
            title=ft.Row(
                [ft.Icon(ft.Icons.BLOCK_ROUNDED, color=COLOR_EXPENSE), ft.Text("Acceso Suspendido")],
                spacing=8,
            ),
            content=ft.Text(
                "Tu cuenta de operador ha sido suspendida por el Administrador del negocio.\n\n"
                "La sesión activa se cerrará de inmediato.",
                size=13,
            ),
            actions=[
                ft.FilledButton(
                    "Entendido",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=lambda _: (cerrar_dialogo(page, dlg_susp), montar_interfaz()),
                ),
            ],
            barrier_dismissible=False,
        )
        if hasattr(page, "show_dialog"):
            page.show_dialog(dlg_susp)
        else:
            page.open(dlg_susp)
        page.update()

    # Función de navegación centralizada con UI Guard para RBAC
    def ir_a_pestana(indice: int):
        # Si es empleado, verificar primero que su cuenta no haya sido suspendida
        if SessionManager.es_empleado():
            if not SessionManager.validar_sesion_vigente():
                mostrar_modal_sesion_suspendida()
                return

        es_empleado = SessionManager.es_empleado()

        # UI Guard: Si es operador/empleado, bloquear acceso a configuración de negocio, personal y conciliación
        if es_empleado and indice in (1, 4, 5):
            mostrar_snackbar(
                page,
                "⚠️ Acceso restringido. Esta sección es exclusiva para el Administrador del negocio.",
                es_exito=False,
            )
            indice = 0

        if indice == 0:
            cuerpo.content = crear_formulario_registro(page, file_picker, ir_a_pestana)
        elif indice == 1:
            cuerpo.content = crear_vista_negocio(page, file_picker, ir_a_pestana, on_logout=al_cerrar_sesion)
        elif indice in (2, 3):
            cuerpo.content = crear_vista_dashboard(page, file_picker, ir_a_pestana, on_logout=al_cerrar_sesion)
        elif indice == 4:
            cuerpo.content = crear_vista_conciliacion(page, file_picker, ir_a_pestana)
        elif indice == 5:
            cuerpo.content = crear_vista_gestion_personal(page, on_volver=lambda: ir_a_pestana(1))

        # Sincronización visual garantizada de la barra inferior
        indice_visual = 1 if indice in (1, 4, 5) else (2 if indice in (2, 3) else indice)
        bottom_bar.actualizar_pestana_visual(indice_visual)
        page.update()

    # Barra inferior con botón central elevado
    bottom_bar = MobileBottomBar(on_change_tab=ir_a_pestana)

    # Constructor dinámico de la barra superior según rol
    def construir_app_bar():
        sesion = SessionManager.obtener_sesion() or {}
        es_admin = SessionManager.es_admin()
        es_empleado = SessionManager.es_empleado()
        nombre_negocio = sesion.get("nombre_negocio", "ADIA")
        nombre_usuario = sesion.get("nombre_usuario", "Usuario")
        rol_tag = "ADMIN" if es_admin else f"TURNO: {nombre_usuario.upper()}"
        color_badge = COLOR_ACCENT if es_admin else COLOR_INCOME

        def modal_seguridad_operador(e=None):
            emp_id = sesion.get("usuario_id", 0)
            txt_pin_act = ft.TextField(
                label="PIN Actual (4 dígitos)",
                password=True,
                can_reveal_password=True,
                max_length=4,
                keyboard_type=ft.KeyboardType.NUMBER,
                text_align=ft.TextAlign.CENTER,
                border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
            )
            txt_pin_nue = ft.TextField(
                label="Nuevo PIN (4 dígitos)",
                password=True,
                can_reveal_password=True,
                max_length=4,
                keyboard_type=ft.KeyboardType.NUMBER,
                text_align=ft.TextAlign.CENTER,
                border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10)),
            )
            switch_huella_op = ft.Switch(
                label="Permitir huella dactilar",
                value=SessionManager.es_huella_habilitada(),
                active_color=COLOR_ACCENT,
            )

            def guardar_ajustes_operador(ev):
                if txt_pin_act.value or txt_pin_nue.value:
                    ok, msg = cambiar_pin_empleado(emp_id, txt_pin_act.value, txt_pin_nue.value)
                    if not ok:
                        mostrar_snackbar(page, msg, es_exito=False)
                        return
                SessionManager.establecer_huella_habilitada(switch_huella_op.value)
                cerrar_dialogo(page, modal_op)
                mostrar_snackbar(page, "✅ Seguridad de turno actualizada con éxito", es_exito=True)

            modal_op = ft.AlertDialog(
                title=ft.Row([ft.Icon(ft.Icons.SECURITY_ROUNDED, color=COLOR_ACCENT), ft.Text("Seguridad de Turno")], spacing=8),
                content=ft.Column(
                    [
                        ft.Text(f"Operador: {nombre_usuario}", size=12, color=COLOR_TEXT_MUTED),
                        ft.Container(height=4),
                        txt_pin_act,
                        txt_pin_nue,
                        ft.Divider(height=1),
                        switch_huella_op,
                    ],
                    tight=True,
                    spacing=10,
                ),
                actions=[
                    ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_op)),
                    ft.FilledButton(
                        "Guardar Cambios",
                        style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                        on_click=guardar_ajustes_operador,
                    ),
                ],
            )
            if hasattr(page, "show_dialog"):
                page.show_dialog(modal_op)
            else:
                page.open(modal_op)

        iconos_header = []
        if SessionManager.es_bloqueo_habilitado():
            iconos_header.append(
                ft.IconButton(
                    ft.Icons.LOCK_OUTLINE_ROUNDED,
                    icon_color=COLOR_TEXT_MUTED,
                    icon_size=20,
                    tooltip="Bloquear Pantalla Ahora",
                    on_click=bloquear_pantalla,
                )
            )
        iconos_header.extend([
            ft.IconButton(
                ft.Icons.NOTIFICATIONS_OUTLINED,
                icon_color=COLOR_TEXT_MUTED,
                icon_size=20,
                tooltip="Notificaciones del Sistema",
                on_click=mostrar_notificaciones,
            ),
            ft.IconButton(
                ft.Icons.LOGOUT_ROUNDED,
                icon_color=COLOR_TEXT_MUTED,
                icon_size=20,
                tooltip="Cerrar Sesión",
                on_click=confirmar_logout_rapido,
            ),
        ])

        badge_rol = ft.Container(
            content=ft.Text(rol_tag[:18], size=9, weight=ft.FontWeight.BOLD, color=color_badge),
            bgcolor=ft.Colors.with_opacity(0.12, color_badge),
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
            border_radius=ft.BorderRadius.all(4),
            ink=es_empleado,
            on_click=modal_seguridad_operador if es_empleado else None,
            tooltip="Toca para cambiar tu PIN o huella" if es_empleado else None,
        )

        return ft.Container(
            padding=ft.Padding.symmetric(horizontal=16, vertical=10),
            border=ft.Border(bottom=ft.BorderSide(1, COLOR_BORDER_SUBTLE)),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Row(
                        expand=True,
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Icon(ft.Icons.WALLET, color=COLOR_ACCENT, size=24),
                            ft.Column(
                                expand=True,
                                spacing=1,
                                controls=[
                                    ft.Text("ADIA", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE),
                                    ft.Text(nombre_negocio[:22], size=10, color=COLOR_TEXT_MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                ],
                            ),
                            badge_rol,
                        ],
                    ),
                    ft.Row(
                        spacing=2,
                        controls=iconos_header,
                    ),
                ],
            ),
        )

    # Montaje condicional según estado de autenticación (Router Principal)
    def montar_interfaz():
        page.controls.clear()

        # Validar vigencia de la sesión: si un empleado fue suspendido o eliminado, forzar login
        if not SessionManager.esta_autenticado() or not SessionManager.validar_sesion_vigente():
            SessionManager.cerrar_sesion()
            page.add(
                ft.SafeArea(
                    expand=True,
                    content=crear_vista_auth(page, on_login_success=al_iniciar_sesion),
                )
            )
        elif SessionManager.requiere_desbloqueo():
            # Usuario autenticado con sesión bloqueada por App Lock
            page.add(
                ft.SafeArea(
                    expand=True,
                    content=crear_vista_app_lock(
                        page,
                        on_unlock=al_desbloquear_app,
                        on_logout=al_cerrar_sesion,
                    ),
                )
            )
        else:
            # Usuario autenticado y desbloqueado: Renderizar Shell Principal con navegación adaptada por RBAC
            es_emp = SessionManager.es_empleado()
            bottom_bar.configurar_para_rol(es_emp)
            app_bar = construir_app_bar()

            page.add(
                ft.SafeArea(
                    expand=True,
                    content=ft.Column(
                        expand=True,
                        spacing=0,
                        controls=[
                            app_bar,
                            cuerpo,
                            bottom_bar,
                        ],
                    ),
                )
            )
            # Cargar vista inicial (Escanear Comprobantes)
            ir_a_pestana(0)

        page.update()

    # Vigilante en segundo plano para expulsión en tiempo real ante suspensión
    _vigilante_iniciado = False

    def iniciar_vigilante_sesion():
        nonlocal _vigilante_iniciado
        if _vigilante_iniciado:
            return
        _vigilante_iniciado = True

        async def _bucle_vigilancia():
            while True:
                try:
                    await asyncio.sleep(2.5)
                    if SessionManager.esta_autenticado() and SessionManager.es_empleado():
                        if not SessionManager.validar_sesion_vigente():
                            mostrar_modal_sesion_suspendida()
                except Exception:
                    pass

        if hasattr(page, "run_task"):
            page.run_task(_bucle_vigilancia)

    # Iniciar la vigilancia reactiva y evaluar sesión persistida
    iniciar_vigilante_sesion()
    montar_interfaz()


if __name__ == "__main__":
    ft.run(main)
