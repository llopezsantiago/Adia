# src/views/app_lock_view.py
"""Vista de Pantalla de Bloqueo de Aplicación (App Lock) para Adia Mobile.

Protege la sesión persistida (Dueño o Empleado) exigiendo el PIN numérico de 4 dígitos
o validación biométrica por huella dactilar al entrar a la app con cuenta ya iniciada.
"""

import asyncio
import flet as ft
from src.core.session import SessionManager
from src.services.auth_service import validar_pin_desbloqueo, cerrar_sesion_activa
from src.services.biometrics_service import (
    autenticar_biometria_async,
    verificar_soporte_biometria_async,
)
from src.utils.feedback import mostrar_snackbar, abrir_dialogo, cerrar_dialogo
from src.theme.colors import (
    COLOR_BG,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_ACCENT,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_TEXT_MUTED,
    COLOR_BORDER_SUBTLE,
)
from src.theme.styles import gradiente_holo, sombra_glow


def crear_vista_app_lock(page: ft.Page, on_unlock=None, on_logout=None):
    """Genera la interfaz de desbloqueo rápido por PIN o Huella Dactilar."""

    sesion = SessionManager.obtener_sesion() or {}
    es_admin = SessionManager.es_admin()
    nombre_usuario = sesion.get("nombre_usuario", "Usuario")
    nombre_negocio = sesion.get("nombre_negocio", "ADIA")
    rol_label = "ADMINISTRADOR" if es_admin else f"TURNO: {nombre_usuario.upper()}"
    badge_color = COLOR_ACCENT if es_admin else COLOR_INCOME

    # Estado interno del PIN (máximo 4 dígitos)
    digitos: list[str] = []
    intentos_fallidos = 0
    bloqueado_temporal = False

    # Mensaje de error / advertencia
    lbl_mensaje = ft.Text(
        "Ingresa tu PIN de 4 dígitos para acceder",
        size=12,
        color=COLOR_TEXT_MUTED,
        text_align=ft.TextAlign.CENTER,
    )

    # 4 Indicadores visuales de puntos (Dots)
    puntos_controles = []
    for _ in range(4):
        punto = ft.Container(
            width=16,
            height=16,
            border_radius=8,
            border=ft.Border.all(2, COLOR_BORDER_SUBTLE),
            bgcolor=ft.Colors.TRANSPARENT,
            animate=ft.Animation(180, ft.AnimationCurve.EASE_OUT),
        )
        puntos_controles.append(punto)

    fila_puntos = ft.Row(
        puntos_controles,
        alignment=ft.MainAxisAlignment.CENTER,
        spacing=18,
    )

    def _actualizar_ui_bloqueo():
        try:
            fila_puntos.update()
            lbl_mensaje.update()
        except Exception:
            pass

    def refrescar_puntos():
        cant = len(digitos)
        for i in range(4):
            if i < cant:
                puntos_controles[i].bgcolor = COLOR_ACCENT
                puntos_controles[i].border = ft.Border.all(2, COLOR_ACCENT)
            else:
                puntos_controles[i].bgcolor = ft.Colors.TRANSPARENT
                puntos_controles[i].border = ft.Border.all(2, COLOR_BORDER_SUBTLE)
        _actualizar_ui_bloqueo()

    def pintar_puntos_estado(color_estado):
        for p in puntos_controles:
            p.bgcolor = color_estado
            p.border = ft.Border.all(2, color_estado)
        _actualizar_ui_bloqueo()

    async def verificar_pin_completo():
        nonlocal intentos_fallidos, bloqueado_temporal
        pin_ingresado = "".join(digitos)
        ok, msg = validar_pin_desbloqueo(pin_ingresado)

        if ok:
            # Feedback visual de éxito (4 puntos verdes)
            lbl_mensaje.value = "✓ Desbloqueando..."
            lbl_mensaje.color = COLOR_INCOME
            pintar_puntos_estado(COLOR_INCOME)
            await asyncio.sleep(0.22)
            if on_unlock:
                on_unlock()
        else:
            intentos_fallidos += 1
            digitos.clear()
            lbl_mensaje.color = COLOR_EXPENSE

            # Si el operador fue suspendido o la sesión ya no es válida, expulsar de inmediato a la pantalla de login
            if not SessionManager.esta_autenticado() or "suspendid" in msg.lower() or "inactiv" in msg.lower():
                lbl_mensaje.value = msg
                pintar_puntos_estado(COLOR_EXPENSE)
                await asyncio.sleep(1.2)
                if on_logout:
                    on_logout()
                return

            if intentos_fallidos >= 5:
                bloqueado_temporal = True
                lbl_mensaje.value = "⚠️ Demasiados intentos. Espera 10 segundos..."
                pintar_puntos_estado(COLOR_EXPENSE)
                await asyncio.sleep(10)
                bloqueado_temporal = False
                intentos_fallidos = 0
                lbl_mensaje.value = "Ingresa tu PIN de 4 dígitos para acceder"
                lbl_mensaje.color = COLOR_TEXT_MUTED
                refrescar_puntos()
            else:
                lbl_mensaje.value = f"{msg} (Intento {intentos_fallidos} de 5)"
                pintar_puntos_estado(COLOR_EXPENSE)
                await asyncio.sleep(0.35)
                refrescar_puntos()

    def pulsar_digito(d: str):
        if bloqueado_temporal:
            return
        if len(digitos) < 4:
            digitos.append(str(d))
            refrescar_puntos()
            if len(digitos) == 4:
                if hasattr(page, "run_task"):
                    page.run_task(verificar_pin_completo)
                else:
                    asyncio.create_task(verificar_pin_completo())

    def borrar_ultimo(e=None):
        if bloqueado_temporal:
            return
        if digitos:
            digitos.pop()
            refrescar_puntos()

    huella_en_curso = {"activo": False}

    async def intentar_huella(e=None):
        if bloqueado_temporal or huella_en_curso["activo"]:
            return
        huella_en_curso["activo"] = True
        try:
            ok, msg = await autenticar_biometria_async(page)
            if ok:
                SessionManager.desbloquear()
                lbl_mensaje.value = msg
                lbl_mensaje.color = COLOR_INCOME
                pintar_puntos_estado(COLOR_INCOME)
                await asyncio.sleep(0.20)
                if on_unlock:
                    on_unlock()
            else:
                if not SessionManager.esta_autenticado() or "suspendid" in msg.lower():
                    lbl_mensaje.value = msg
                    lbl_mensaje.color = COLOR_EXPENSE
                    pintar_puntos_estado(COLOR_EXPENSE)
                    await asyncio.sleep(1.0)
                    if on_logout:
                        on_logout()
                    return
                es_cancelado = "pin" in msg.lower() and "bloqueado" not in msg.lower()
                lbl_mensaje.value = msg
                lbl_mensaje.color = COLOR_TEXT_MUTED if es_cancelado else COLOR_EXPENSE
                _actualizar_ui_bloqueo()
        finally:
            huella_en_curso["activo"] = False

    # Botón circular táctil para el teclado numérico
    def crear_boton_teclado(valor: str):
        return ft.Container(
            content=ft.Text(valor, size=22, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE),
            width=72,
            height=72,
            border_radius=36,
            bgcolor=COLOR_SURFACE,
            alignment=ft.Alignment(0, 0),
            ink=True,
            on_click=lambda _: pulsar_digito(valor),
            border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        )

    # Botón de huella (se activa dinámicamente tras consultar hardware nativo en Android/iOS)
    btn_huella_activo = ft.Container(
        content=ft.Icon(ft.Icons.FINGERPRINT_ROUNDED, size=32, color=COLOR_ACCENT),
        width=72,
        height=72,
        border_radius=36,
        bgcolor=ft.Colors.with_opacity(0.10, COLOR_ACCENT),
        alignment=ft.Alignment(0, 0),
        ink=True,
        on_click=intentar_huella,
        border=ft.Border.all(1.2, ft.Colors.with_opacity(0.50, COLOR_ACCENT)),
        shadow=sombra_glow(COLOR_ACCENT, blur=12, opacity=0.18),
        tooltip="Desbloquear con Huella Dactilar",
        visible=False,
    )
    btn_huella_slot = ft.Container(
        width=72,
        height=72,
        alignment=ft.Alignment(0, 0),
        content=btn_huella_activo,
    )

    btn_borrar = ft.Container(
        content=ft.Icon(ft.Icons.BACKSPACE_OUTLINED, size=24, color=COLOR_TEXT_MUTED),
        width=72,
        height=72,
        border_radius=36,
        bgcolor=COLOR_SURFACE,
        alignment=ft.Alignment(0, 0),
        ink=True,
        on_click=borrar_ultimo,
        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
        tooltip="Borrar dígito",
    )

    teclado_grid = ft.Column(
        spacing=12,
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        controls=[
            ft.Row([crear_boton_teclado("1"), crear_boton_teclado("2"), crear_boton_teclado("3")], alignment=ft.MainAxisAlignment.CENTER, spacing=16),
            ft.Row([crear_boton_teclado("4"), crear_boton_teclado("5"), crear_boton_teclado("6")], alignment=ft.MainAxisAlignment.CENTER, spacing=16),
            ft.Row([crear_boton_teclado("7"), crear_boton_teclado("8"), crear_boton_teclado("9")], alignment=ft.MainAxisAlignment.CENTER, spacing=16),
            ft.Row([btn_huella_slot, crear_boton_teclado("0"), btn_borrar], alignment=ft.MainAxisAlignment.CENTER, spacing=16),
        ],
    )

    async def _inicializar_biometria():
        await asyncio.sleep(0.10)
        if not SessionManager.es_huella_habilitada():
            return
        ok_soporte, _ = await verificar_soporte_biometria_async(page)
        if not ok_soporte:
            return
        btn_huella_activo.visible = True
        lbl_mensaje.value = "Usa tu huella o ingresa tu PIN de 4 dígitos"
        lbl_mensaje.color = COLOR_TEXT_MUTED
        try:
            btn_huella_activo.update()
            lbl_mensaje.update()
        except Exception:
            pass
        await asyncio.sleep(0.22)
        await intentar_huella()

    if page and hasattr(page, "run_task"):
        page.run_task(_inicializar_biometria)

    # Modal Fail-Safe: Olvido de PIN / Cerrar sesión
    def confirmar_escape_logout(e):
        def ejecutar_escape(ev):
            cerrar_dialogo(page, modal_escape)
            cerrar_sesion_activa()
            if on_logout:
                on_logout()

        modal_escape = ft.AlertDialog(
            bgcolor=COLOR_BG,
            shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
            title=ft.Row([ft.Icon(ft.Icons.LOCK_RESET_ROUNDED, color=COLOR_EXPENSE), ft.Text("¿Olvidaste tu PIN?")], spacing=8),
            content=ft.Text(
                "Puedes cerrar la sesión activa y volver a ingresar con tus credenciales completas "
                "(Correo y Contraseña para Dueño, o Código de Negocio para Empleado).\n\n"
                "¿Deseas cerrar la sesión de esta cuenta?",
                size=13,
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, modal_escape)),
                ft.FilledButton(
                    "Cerrar Sesión",
                    style=ft.ButtonStyle(bgcolor=COLOR_EXPENSE, color=ft.Colors.WHITE),
                    on_click=ejecutar_escape,
                ),
            ],
        )
        abrir_dialogo(page, modal_escape)

    btn_escape = ft.TextButton(
        content=ft.Row(
            [
                ft.Icon(ft.Icons.LOGOUT_ROUNDED, size=16, color=COLOR_TEXT_MUTED),
                ft.Text("¿Olvidaste tu PIN? Cerrar sesión", size=12, color=COLOR_TEXT_MUTED),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=6,
        ),
        on_click=confirmar_escape_logout,
    )

    # Encabezado Neobanco de Bloqueo
    header_lock = ft.Column(
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        spacing=6,
        controls=[
            ft.Container(
                width=68,
                height=68,
                border_radius=ft.BorderRadius.all(22),
                gradient=gradiente_holo(),
                border=ft.Border.all(1.5, ft.Colors.with_opacity(0.45, COLOR_ACCENT)),
                shadow=sombra_glow(COLOR_ACCENT, blur=18, opacity=0.22),
                alignment=ft.Alignment(0, 0),
                content=ft.Icon(ft.Icons.LOCK_ROUNDED, size=32, color=COLOR_ACCENT),
            ),
            ft.Container(height=4),
            ft.Text(nombre_negocio, size=18, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE),
            ft.Container(
                content=ft.Text(rol_label, size=10, weight=ft.FontWeight.BOLD, color=badge_color),
                bgcolor=ft.Colors.with_opacity(0.12, badge_color),
                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                border_radius=ft.BorderRadius.all(6),
            ),
        ],
    )

    tarjeta_bloqueo = ft.Container(
        alignment=ft.Alignment(0, 0),
        content=ft.Column(
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=16,
            controls=[
                ft.Container(height=8),
                header_lock,
                ft.Container(height=6),
                fila_puntos,
                lbl_mensaje,
                ft.Container(height=6),
                teclado_grid,
                ft.Container(height=10),
                btn_escape,
                ft.Container(height=10),
            ],
        ),
    )

    fila_responsiva_bloqueo = ft.ResponsiveRow(
        alignment=ft.MainAxisAlignment.CENTER,
        controls=[
            ft.Container(
                col={"xs": 12, "sm": 10, "md": 8, "lg": 6, "xl": 4},
                content=tarjeta_bloqueo,
            )
        ],
    )

    return ft.Container(
        expand=True,
        bgcolor=COLOR_BG,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        alignment=ft.Alignment(0, 0),
        content=ft.ListView(
            expand=True,
            controls=[fila_responsiva_bloqueo],
        ),
    )
