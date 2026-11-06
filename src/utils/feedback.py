import flet as ft
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_INCOME,
    COLOR_EXPENSE,
)


def mostrar_snackbar(page: ft.Page, mensaje: str, es_exito: bool = True):
    """Muestra un SnackBar flotante compatible con Flet 1.0+."""
    snack = ft.SnackBar(
        content=ft.Text(
            str(mensaje),
            color=ft.Colors.WHITE,
            weight=ft.FontWeight.W_500,
        ),
        bgcolor=COLOR_INCOME if es_exito else COLOR_EXPENSE,
        behavior=ft.SnackBarBehavior.FLOATING,
        duration=3500,
    )
    if hasattr(page, "show_dialog"):
        page.show_dialog(snack)
    elif hasattr(page, "open"):
        page.open(snack)
    else:
        page.overlay.append(snack)
        snack.open = True
        page.update()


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
                style=ft.ButtonStyle(bgcolor=COLOR_ACCENT, color="#0B0F19"),
                on_click=lambda _: cerrar_dialogo(page, dlg),
            )
        ],
    )
    if hasattr(page, "show_dialog"):
        page.show_dialog(dlg)
    elif hasattr(page, "open"):
        page.open(dlg)
    else:
        page.dialog = dlg
        dlg.open = True
        page.update()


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

