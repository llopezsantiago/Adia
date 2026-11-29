import flet as ft
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_ON_ACCENT,
    COLOR_SURFACE_HIGH,
)


def abrir_dialogo(page: ft.Page, dialogo: ft.Control):
    """Abre un AlertDialog, DatePicker o SnackBar de forma compatible con Flet 1.0+."""
    if not page or dialogo is None:
        return
    if hasattr(page, "show_dialog"):
        page.show_dialog(dialogo)
    elif hasattr(page, "open"):
        page.open(dialogo)
    else:
        if hasattr(page, "overlay") and dialogo not in page.overlay:
            page.overlay.append(dialogo)
        dialogo.open = True
        page.update()


def mostrar_snackbar(page: ft.Page, mensaje: str, es_exito: bool = True):
    """Muestra un SnackBar flotante compatible con Flet 1.0+."""
    if not page:
        return
    snack = ft.SnackBar(
        content=ft.Text(
            str(mensaje),
            color=COLOR_ON_ACCENT if es_exito else ft.Colors.WHITE,
            weight=ft.FontWeight.W_600,
        ),
        bgcolor=COLOR_INCOME if es_exito else COLOR_EXPENSE,
        behavior=ft.SnackBarBehavior.FLOATING,
        shape=ft.RoundedRectangleBorder(radius=ft.BorderRadius.all(14)),
        duration=3500,
    )
    abrir_dialogo(page, snack)


def mostrar_alerta(page: ft.Page, titulo: str, mensaje: str):
    """Muestra un modal de alerta AlertDialog compatible con Flet 1.0+."""
    dlg = ft.AlertDialog(
        title=ft.Row(
            [
                ft.Icon(
                    ft.Icons.WARNING_AMBER_ROUNDED,
                    color=COLOR_EXPENSE,
                    size=24,
                ),
                ft.Text(str(titulo), weight=ft.FontWeight.BOLD, size=16),
            ],
            spacing=8,
        ),
        content=ft.Text(str(mensaje), size=14),
        actions=[
            ft.FilledButton(
                "Entendido",
                style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color=COLOR_ON_ACCENT),
                on_click=lambda _: cerrar_dialogo(page, dlg),
            )
        ],
    )
    abrir_dialogo(page, dlg)


def cerrar_dialogo(page: ft.Page, dialogo: ft.Control = None):
    """Cierra el diálogo o modal activo compatible con Flet 1.0+."""
    if hasattr(page, "pop_dialog"):
        page.pop_dialog()
    elif hasattr(page, "close"):
        page.close(dialogo)
    elif dialogo is not None:
        dialogo.open = False
        dialogo.update()
    else:
        page.update()

