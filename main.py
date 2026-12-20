import asyncio
import os
try:
    import certifi
    _ca_bundle = certifi.where()
    if _ca_bundle and os.path.exists(_ca_bundle):
        os.environ.setdefault("SSL_CERT_FILE", _ca_bundle)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", _ca_bundle)
except Exception:
    pass
import flet as ft
from src.database.database import inicializar_bd
from src.utils.bcv_module import actualizar_tasas_bcv_red
from src.core.session import SessionManager
from src.services.auth_service import cerrar_sesion_activa, cambiar_pin_empleado
from src.utils.feedback import mostrar_snackbar, abrir_dialogo, cerrar_dialogo
from src.components.navigation_bar import MobileBottomBar
from src.views.auth_view import crear_vista_auth
from src.views.app_lock_view import crear_vista_app_lock
from src.views.form_view import crear_formulario_registro
from src.views.dashboard_view import crear_vista_dashboard
from src.views.business_view import crear_vista_negocio
from src.views.billing_view import crear_vista_facturacion
from src.views.reconciliation_view import crear_vista_conciliacion
from src.views.staff_manage_view import crear_vista_gestion_personal
from src.theme.colors import (
    COLOR_BG,
    COLOR_SURFACE,
    COLOR_ACCENT,
    COLOR_ACCENT_SECONDARY,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_MUTED,
    COLOR_ON_ACCENT,
    COLOR_BORDER_SUBTLE,
)
from src.theme.styles import construir_tema_adia, gradiente_glass, gradiente_holo, sombra_glow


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

    page.title = "Adia Mobile"
    page.theme_mode = ft.ThemeMode.DARK
    tema_adia = construir_tema_adia()
    page.theme = tema_adia
    page.dark_theme = tema_adia
    page.bgcolor = COLOR_BG
    page.padding = 0  # Fondo AMOLED a pantalla completa con barra flotante

    # Configuración de Viewport solo en escritorio (en Android/iOS ocupa pantalla completa nativa)
    try:
        plat = getattr(page, "platform", None)
        es_movil = bool(plat and hasattr(plat, "is_mobile") and plat.is_mobile())
        if not es_movil and hasattr(page, "window"):
            page.window.width = 390
            page.window.height = 844
            page.window.resizable = True
    except Exception:
        pass

    # Splash de inicio suave (Obsidian Cyber-Cyan sobre #05070D para evitar saltos abruptos al abrir)
    splash_inicio = ft.Container(
        expand=True,
        bgcolor=COLOR_BG,
        alignment=ft.Alignment(0, 0),
        opacity=1.0,
        animate_opacity=ft.Animation(180, ft.AnimationCurve.EASE_OUT),
        content=ft.Column(
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=18,
            controls=[
                ft.Image(
                    src="splash.png",
                    width=210,
                    height=210,
                    fit=ft.BoxFit.CONTAIN,
                ),
                ft.Container(
                    width=116,
                    border_radius=ft.BorderRadius.all(4),
                    clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                    content=ft.ProgressBar(
                        width=116,
                        height=2,
                        color=COLOR_ACCENT,
                        bgcolor=COLOR_SURFACE,
                    ),
                ),
            ],
        ),
    )
    page.add(splash_inicio)
    page.update()

    # Instancia de FilePicker (Service control en Flet 1.0+)
    file_picker = ft.FilePicker()

    # Diálogo de notificaciones del sistema (Obsidian Glass)
    def mostrar_notificaciones(e):
        es_admin = SessionManager.es_admin()
        sesion = SessionManager.obtener_sesion() or {}
        rol_desc = "Administrador del Negocio" if es_admin else f"Operador: {sesion.get('nombre_usuario', '')}"
        jwt_activo = bool(SessionManager.obtener_access_token())

        items_estado = [
            (ft.Icons.PERSON_ROUNDED, COLOR_ACCENT, "Perfil activo", rol_desc),
            (
                ft.Icons.VERIFIED_USER_ROUNDED,
                COLOR_INCOME if jwt_activo else COLOR_EXPENSE,
                "Sesión segura JWT",
                "Token firmado activo" if jwt_activo else "Pendiente de inicio de sesión",
            ),
            (ft.Icons.CLOUD_DONE_ROUNDED, COLOR_ACCENT, "Enlace OCR y Fiscal", "Backend remoto + Supabase en línea"),
            (ft.Icons.CURRENCY_EXCHANGE_ROUNDED, COLOR_INCOME, "Tasas oficiales BCV", "Sincronización automática activa"),
            (ft.Icons.STORAGE_ROUNDED, COLOR_ACCENT_SECONDARY, "Almacenamiento local", "SQLite en modo WAL de alto rendimiento"),
        ]

        filas_info = []
        for ico, col, tit, sub in items_estado:
            filas_info.append(
                ft.Row(
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Container(
                            width=28,
                            height=28,
                            border_radius=ft.BorderRadius.all(8),
                            bgcolor=ft.Colors.with_opacity(0.14, col),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, col)),
                            alignment=ft.Alignment(0, 0),
                            content=ft.Icon(ico, color=col, size=15),
                        ),
                        ft.Column(
                            expand=True,
                            spacing=1,
                            controls=[
                                ft.Text(tit, size=11, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                                ft.Text(sub, size=11, color=COLOR_TEXT_MUTED, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                            ],
                        ),
                    ],
                )
            )

        dlg = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=8),
            content_padding=ft.Padding.only(left=18, right=18, top=4, bottom=10),
            actions_padding=ft.Padding.only(left=18, right=18, bottom=16, top=6),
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
                        content=ft.Icon(ft.Icons.NOTIFICATIONS_ROUNDED, color=COLOR_ACCENT, size=18),
                    ),
                    ft.Column(
                        expand=True,
                        spacing=1,
                        controls=[
                            ft.Text("Estado del Sistema", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Centro de notificaciones Adia", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=324,
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                border_radius=ft.BorderRadius.all(16),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                padding=ft.Padding.all(12),
                content=ft.Column(tight=True, spacing=10, controls=filas_info),
            ),
            actions=[
                ft.FilledButton(
                    content=ft.Text("Entendido", weight=ft.FontWeight.BOLD),
                    style=ft.ButtonStyle(
                        bgcolor=COLOR_ACCENT,
                        color=COLOR_ON_ACCENT,
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                    ),
                    on_click=lambda _: cerrar_dialogo(page, dlg),
                )
            ],
        )
        abrir_dialogo(page, dlg)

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
        SessionManager.desbloquear()
        montar_interfaz()

    def bloquear_pantalla(e=None):
        SessionManager.bloquear()
        montar_interfaz()

    btn_bloquear_header = ft.IconButton(
        ft.Icons.LOCK_OUTLINE_ROUNDED,
        icon_color=COLOR_TEXT_MUTED,
        icon_size=20,
        tooltip="Bloquear Pantalla Ahora",
        on_click=bloquear_pantalla,
        visible=False,
    )

    def refrescar_boton_bloqueo():
        btn_bloquear_header.visible = SessionManager.es_bloqueo_habilitado()
        try:
            btn_bloquear_header.update()
        except Exception:
            pass

    def confirmar_logout_rapido(e):
        sesion = SessionManager.obtener_sesion() or {}
        nombre_u = sesion.get("nombre_usuario", "Usuario")
        modal_logout = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=8),
            content_padding=ft.Padding.only(left=18, right=18, top=4, bottom=10),
            actions_padding=ft.Padding.only(left=18, right=18, bottom=16, top=6),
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
                        content=ft.Icon(ft.Icons.LOGOUT_ROUNDED, color=COLOR_EXPENSE, size=18),
                    ),
                    ft.Column(
                        expand=True,
                        spacing=1,
                        controls=[
                            ft.Text("Cerrar Sesión", size=15, weight=ft.FontWeight.BOLD, color=COLOR_TEXT_PRIMARY),
                            ft.Text("Finalizar turno actual", size=10, color=COLOR_TEXT_MUTED),
                        ],
                    ),
                ],
            ),
            content=ft.Container(
                width=310,
                gradient=gradiente_glass(),
                bgcolor=COLOR_SURFACE,
                border_radius=ft.BorderRadius.all(14),
                border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                padding=ft.Padding.all(13),
                content=ft.Text(
                    f"¿Deseas cerrar la sesión activa de '{nombre_u}'?",
                    size=13,
                    color=COLOR_TEXT_PRIMARY,
                ),
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_logout)),
                ft.FilledButton(
                    content=ft.Text("Cerrar Sesión", weight=ft.FontWeight.BOLD),
                    style=ft.ButtonStyle(
                        bgcolor=COLOR_EXPENSE,
                        color=ft.Colors.WHITE,
                        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                    ),
                    on_click=lambda _: (cerrar_dialogo(page, modal_logout), al_cerrar_sesion()),
                ),
            ],
        )
        abrir_dialogo(page, modal_logout)

    def mostrar_modal_sesion_suspendida():
        SessionManager.cerrar_sesion()
        montar_interfaz()
        mostrar_snackbar(
            page,
            "⚠️ Tu cuenta de operador fue suspendida por la administración. Sesión cerrada.",
            es_exito=False,
        )

    # Función de navegación centralizada con UI Guard para RBAC y cambio instantáneo (0 ms)
    def ir_a_pestana(indice: int, subpestana: int = 0, doc_cobro_inicial: dict | None = None):
        # 1. Retroalimentación táctil inmediata en la barra de navegación (0 ms)
        # 0: Dashboard/Mi Turno, 1: Cobros, 6: Facturas/NE, 2: Negocio (y subvistas 4, 5)
        indice_visual = 6 if indice == 6 else (2 if indice in (2, 4, 5) else (1 if indice == 1 else 0))
        bottom_bar.actualizar_pestana_visual(indice_visual)

        # 2. Validación ultra-rápida en SQLite local (sin bloquear con llamadas a la nube)
        if SessionManager.es_empleado():
            if not SessionManager.validar_sesion_vigente_local():
                mostrar_modal_sesion_suspendida()
                return

        es_empleado = SessionManager.es_empleado()

        # UI Guard: Si es operador/empleado, bloquear acceso a configuración de negocio, personal y conciliación
        if es_empleado and indice in (2, 4, 5):
            mostrar_snackbar(
                page,
                "⚠️ Acceso restringido. Esta sección es exclusiva para el Administrador del negocio.",
                es_exito=False,
            )
            indice = 0
            indice_visual = 0
            bottom_bar.actualizar_pestana_visual(indice_visual)

        if indice in (0, 3):
            cuerpo.content = crear_vista_dashboard(page, file_picker, ir_a_pestana, on_logout=al_cerrar_sesion)
        elif indice == 1:
            cuerpo.content = crear_formulario_registro(
                page, file_picker, ir_a_pestana, doc_inicial=doc_cobro_inicial
            )
        elif indice == 2:
            cuerpo.content = crear_vista_negocio(
                page,
                file_picker,
                ir_a_pestana,
                on_logout=al_cerrar_sesion,
                subpestana_inicial=subpestana,
                on_cambio_seguridad=refrescar_boton_bloqueo,
            )
        elif indice == 4:
            cuerpo.content = crear_vista_conciliacion(page, file_picker, ir_a_pestana)
        elif indice == 5:
            cuerpo.content = crear_vista_gestion_personal(page, on_volver=lambda: ir_a_pestana(2, subpestana=2))
        elif indice == 6:
            cuerpo.content = crear_vista_facturacion(page, ir_a_pestana, file_picker=file_picker)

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
            from src.services.biometrics_service import verificar_soporte_biometria_async

            estado_bio_op = {"soportada": False}
            lbl_bio_op = ft.Text(
                "Verificando sensor biométrico...",
                size=11,
                color=COLOR_TEXT_MUTED,
            )
            switch_huella_op = ft.Switch(
                label="Desbloqueo con huella",
                value=SessionManager.es_huella_habilitada(),
                disabled=True,
                active_color=COLOR_ACCENT,
            )

            async def _cargar_bio_op():
                ok_b, msg_b = await verificar_soporte_biometria_async(page)
                estado_bio_op["soportada"] = ok_b
                switch_huella_op.disabled = not ok_b
                lbl_bio_op.value = (
                    "Sensor de huella listo (PIN siempre disponible como respaldo)."
                    if ok_b
                    else msg_b
                )
                try:
                    switch_huella_op.update()
                    lbl_bio_op.update()
                except Exception:
                    pass

            def guardar_ajustes_operador(ev):
                if txt_pin_act.value or txt_pin_nue.value:
                    ok, msg = cambiar_pin_empleado(emp_id, txt_pin_act.value, txt_pin_nue.value)
                    if not ok:
                        mostrar_snackbar(page, msg, es_exito=False)
                        return
                if estado_bio_op["soportada"]:
                    SessionManager.establecer_huella_habilitada(bool(switch_huella_op.value))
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
                        lbl_bio_op,
                    ],
                    tight=True,
                    spacing=10,
                ),
                actions=[
                    ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_op)),
                    ft.FilledButton(
                        "Guardar Cambios",
                        style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                        on_click=guardar_ajustes_operador,
                    ),
                ],
            )
            abrir_dialogo(page, modal_op)
            if page and hasattr(page, "run_task"):
                page.run_task(_cargar_bio_op)

        btn_bloquear_header.visible = SessionManager.es_bloqueo_habilitado()
        iconos_header = [
            btn_bloquear_header,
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
        ]

        badge_rol = ft.Container(
            content=ft.Text(rol_tag[:16], size=9, weight=ft.FontWeight.BOLD, color=color_badge),
            bgcolor=ft.Colors.with_opacity(0.12, color_badge),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, color_badge)),
            padding=ft.Padding.symmetric(horizontal=8, vertical=3),
            border_radius=ft.BorderRadius.all(20),
            ink=es_empleado,
            on_click=modal_seguridad_operador if es_empleado else None,
            tooltip="Toca para cambiar tu PIN o huella" if es_empleado else None,
        )

        emblema_adia = ft.Container(
            width=38,
            height=38,
            border_radius=ft.BorderRadius.all(12),
            gradient=gradiente_holo(),
            bgcolor=COLOR_SURFACE,
            border=ft.Border.all(1.2, ft.Colors.with_opacity(0.52, COLOR_ACCENT)),
            shadow=sombra_glow(COLOR_ACCENT, blur=12, opacity=0.22),
            alignment=ft.Alignment(0, 0),
            padding=ft.Padding.all(6),
            content=ft.Image(
                src="isotipo.png",
                width=24,
                height=18,
                fit=ft.BoxFit.CONTAIN,
                filter_quality=ft.FilterQuality.HIGH,
                anti_alias=True,
            ),
        )

        return ft.Container(
            bgcolor=COLOR_BG,
            padding=ft.Padding.only(left=16, right=10, top=10, bottom=10),
            border=ft.Border(bottom=ft.BorderSide(1, COLOR_BORDER_SUBTLE)),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Row(
                        expand=True,
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            emblema_adia,
                            ft.Column(
                                expand=True,
                                spacing=1,
                                controls=[
                                    ft.Row(
                                        spacing=6,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        controls=[
                                            ft.Text("ADIA", size=15, weight=ft.FontWeight.W_800, color=COLOR_TEXT_PRIMARY),
                                            badge_rol,
                                        ],
                                    ),
                                    ft.Text(
                                        nombre_negocio[:26],
                                        size=11,
                                        color=COLOR_TEXT_MUTED,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                ],
                            ),
                        ],
                    ),
                    ft.Row(
                        spacing=0,
                        controls=iconos_header,
                    ),
                ],
            ),
        )

    # Montaje condicional según estado de autenticación (Router Principal)
    def montar_interfaz():
        page.controls.clear()

        # Validar vigencia local de la sesión sin bloquear el hilo UI con red (el vigilante valida en la nube en segundo plano)
        if not SessionManager.esta_autenticado() or not SessionManager.validar_sesion_vigente_local():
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
                    await asyncio.sleep(4.0)
                    if SessionManager.esta_autenticado() and SessionManager.es_empleado():
                        # Ejecutado en hilo secundario para evitar congelar el event loop y la interfaz
                        vigente = await asyncio.to_thread(SessionManager.validar_sesion_vigente)
                        if not vigente:
                            mostrar_modal_sesion_suspendida()
                except Exception:
                    pass

        if hasattr(page, "run_task"):
            page.run_task(_bucle_vigilancia)

    # Arranque progresivo: inicializa BD durante el splash y transiciona con desvanecimiento suave
    if hasattr(page, "run_task"):
        async def _precargar_tasas_bcv():
            try:
                await asyncio.to_thread(actualizar_tasas_bcv_red)
            except Exception:
                pass

        async def _arrancar_app():
            t0 = asyncio.get_running_loop().time()
            try:
                await asyncio.to_thread(inicializar_bd)
            except Exception:
                inicializar_bd()
            # Precarga no bloqueante de tasas oficiales BCV una vez creada la BD local
            page.run_task(_precargar_tasas_bcv)
            # Mantener el splash interno lo justo para una transición limpia sin doble espera en Android
            restante = max(0.0, 0.25 - (asyncio.get_running_loop().time() - t0))
            if restante > 0:
                await asyncio.sleep(restante)
            try:
                splash_inicio.opacity = 0.0
                splash_inicio.update()
                await asyncio.sleep(0.18)
            except Exception:
                pass
            iniciar_vigilante_sesion()
            montar_interfaz()

        page.run_task(_arrancar_app)
    else:
        inicializar_bd()
        iniciar_vigilante_sesion()
        montar_interfaz()


if __name__ == "__main__":
    ft.run(main, assets_dir="assets")
