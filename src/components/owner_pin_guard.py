# src/components/owner_pin_guard.py
"""Modal reutilizable de autorización por PIN de Dueño (con fallback a clave maestra).

Se utiliza para proteger operaciones fiscales críticas:
- Configuración de credenciales y entorno de Imprenta Digital TFHKA.
- Emisión de Notas de Crédito (anulación fiscal de facturas emitidas).
"""

from __future__ import annotations

from typing import Callable
import flet as ft

from src.core.security import verify_password, verify_pin
from src.core.session import SessionManager
from src.database.database import (
    obtener_admin_por_email,
    obtener_admin_por_id,
    obtener_configuracion,
)
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BG,
    COLOR_BORDER_SUBTLE,
    COLOR_EXPENSE,
    COLOR_ON_ACCENT,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
)
from src.theme.styles import gradiente_glass, gradiente_holo
from src.utils.feedback import abrir_dialogo, cerrar_dialogo, mostrar_snackbar


def validar_credencial_dueno(secreto: str) -> tuple[bool, str, str]:
    """Valida PIN de 4 dígitos del Dueño (si está configurado) o su contraseña maestra.

    Retorna `(valido, mensaje, modo_usado)` donde `modo_usado` es `'pin'` o `'password'`.
    """
    if not SessionManager.es_admin():
        return False, "⚠️ Operación exclusiva para el Dueño / Administrador.", "denied"

    valor = str(secreto or "").strip()
    pin_hash = SessionManager.obtener_pin_admin_hash()
    if pin_hash:
        if len(valor) != 4 or not valor.isdigit():
            return False, "⚠️ Ingrese su PIN numérico de 4 dígitos.", "pin"
        if verify_pin(valor, pin_hash):
            return True, "✅ Autorizado.", "pin"
        return False, "⚠️ PIN de Dueño incorrecto.", "pin"

    # Fallback: contraseña maestra del Administrador cuando aún no se definió PIN de App Lock
    if not valor:
        return False, "⚠️ Ingrese su contraseña maestra de Administrador.", "password"

    sesion = SessionManager.obtener_sesion() or {}
    admin = obtener_admin_por_id(
        admin_id=sesion.get("usuario_id"),
        negocio_id=sesion.get("negocio_id"),
    )
    if not admin and sesion.get("email_o_alias") and "@" in str(sesion.get("email_o_alias")):
        admin = obtener_admin_por_email(str(sesion["email_o_alias"]))

    if admin and admin.get("password_hash"):
        if verify_password(valor, admin["password_hash"]):
            return True, "✅ Autorizado.", "password"
        return False, "⚠️ Contraseña maestra incorrecta.", "password"

    clave_legacy = obtener_configuracion("clave_caja", "")
    if clave_legacy:
        ok = (valor == clave_legacy) if "$" not in clave_legacy else verify_password(valor, clave_legacy)
        if ok:
            return True, "✅ Autorizado.", "password"
        return False, "⚠️ Contraseña incorrecta.", "password"

    return False, "⚠️ No hay PIN ni contraseña maestra configurada para autorizar esta acción.", "password"


def exigir_pin_dueno(
    page: ft.Page,
    *,
    titulo_accion: str,
    descripcion: str,
    on_autorizado: Callable[[], None],
) -> None:
    """Abre un modal de verificación por PIN de Dueño antes de ejecutar `on_autorizado`."""
    if not SessionManager.es_admin():
        mostrar_snackbar(
            page,
            "⚠️ Acción restringida exclusivamente al Dueño / Administrador del negocio.",
            es_exito=False,
        )
        return

    tiene_pin = bool(SessionManager.obtener_pin_admin_hash())
    borde = ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(10))

    txt_secreto = ft.TextField(
        label="PIN de Dueño (4 dígitos)" if tiene_pin else "Contraseña maestra de Admin",
        hint_text="••••" if tiene_pin else "Ingresa tu contraseña",
        password=True,
        can_reveal_password=True,
        max_length=4 if tiene_pin else None,
        keyboard_type=ft.KeyboardType.NUMBER if tiene_pin else ft.KeyboardType.TEXT,
        border=borde,
        bgcolor=COLOR_SURFACE_HIGH,
        text_size=14,
        autofocus=True,
        prefix_icon=ft.Icons.LOCK_OUTLINE_ROUNDED,
    )
    lbl_error = ft.Text("", size=11, color=COLOR_EXPENSE, visible=False)

    def _verificar(_e=None):
        ok, msg, _ = validar_credencial_dueno(txt_secreto.value or "")
        if ok:
            cerrar_dialogo(page, dlg_guard)
            on_autorizado()
        else:
            lbl_error.value = msg
            lbl_error.visible = True
            txt_secreto.value = ""
            try:
                lbl_error.update()
                txt_secreto.update()
            except Exception:
                pass

    txt_secreto.on_submit = _verificar

    dlg_guard = ft.AlertDialog(
        bgcolor=COLOR_BG,
        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(22)),
        title_padding=ft.Padding.only(left=18, right=18, top=16, bottom=6),
        content_padding=ft.Padding.only(left=16, right=16, top=6, bottom=8),
        actions_padding=ft.Padding.only(left=16, right=16, bottom=14, top=4),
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
                    content=ft.Icon(ft.Icons.VERIFIED_USER_ROUNDED, color=COLOR_ACCENT, size=18),
                ),
                ft.Column(
                    spacing=1,
                    expand=True,
                    controls=[
                        ft.Text(
                            titulo_accion,
                            size=14,
                            weight=ft.FontWeight.BOLD,
                            color=COLOR_TEXT_PRIMARY,
                        ),
                        ft.Text(
                            "Confirmación por PIN de Dueño"
                            if tiene_pin
                            else "Sin PIN configurado · Usando clave maestra",
                            size=10,
                            color=COLOR_TEXT_MUTED,
                        ),
                    ],
                ),
            ],
        ),
        content=ft.Container(
            width=310,
            content=ft.Column(
                tight=True,
                spacing=10,
                controls=[
                    ft.Container(
                        gradient=gradiente_glass(),
                        bgcolor=COLOR_SURFACE,
                        padding=ft.Padding.all(12),
                        border_radius=ft.BorderRadius.all(14),
                        border=ft.Border.all(1, COLOR_BORDER_SUBTLE),
                        content=ft.Column(
                            spacing=10,
                            controls=[
                                ft.Text(descripcion, size=11, color=COLOR_TEXT_MUTED),
                                txt_secreto,
                                lbl_error,
                            ],
                        ),
                    ),
                ],
            ),
        ),
        actions=[
            ft.TextButton("Cancelar", on_click=lambda _: cerrar_dialogo(page, dlg_guard)),
            ft.FilledButton(
                "Autorizar",
                style=ft.ButtonStyle(
                    bgcolor=COLOR_ACCENT,
                    color=COLOR_ON_ACCENT,
                    shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(12)),
                ),
                on_click=_verificar,
            ),
        ],
    )
    abrir_dialogo(page, dlg_guard)
