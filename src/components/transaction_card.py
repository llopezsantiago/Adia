import flet as ft
from src.theme.colors import (
    COLOR_SURFACE_HIGH,
    COLOR_TEXT_MUTED,
    COLOR_INCOME,
    COLOR_EXPENSE,
)


class MobileTransaccion(ft.Container):
    """Elemento visual de transacción para la lista de movimientos con diseño Neobanco."""

    def __init__(
        self,
        banco: str,
        ref: str,
        fecha: str,
        bs: str,
        usd: str,
        es_ingreso: bool,
        on_click=None,
        descripcion: str = "",
        monto_principal: str = None,
        monto_secundario: str = None,
    ):
        super().__init__()
        self.bgcolor = COLOR_SURFACE_HIGH
        self.border_radius = ft.BorderRadius.all(14)
        self.padding = ft.Padding.symmetric(horizontal=14, vertical=12)
        self.ink = True
        if on_click:
            self.on_click = on_click

        color_tipo = COLOR_INCOME if es_ingreso else COLOR_EXPENSE
        icono_tipo = ft.Icons.ARROW_DOWNWARD if es_ingreso else ft.Icons.ARROW_UPWARD
        prefijo = "+" if es_ingreso else "-"
        subtitulo = f"{descripcion} · Ref: {ref}" if descripcion else f"Ref: {ref} · {fecha}"

        # Texto principal y secundario con soporte inteligente (USD prioritario si fue en divisas)
        texto_principal = monto_principal if monto_principal is not None else f"{prefijo}{bs}"
        texto_secundario = monto_secundario if monto_secundario is not None else usd

        self.content = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            controls=[
                ft.Row(
                    spacing=12,
                    controls=[
                        ft.Container(
                            bgcolor=ft.Colors.with_opacity(0.15, color_tipo),
                            padding=ft.Padding.all(8),
                            border_radius=ft.BorderRadius.all(10),
                            content=ft.Icon(icono_tipo, color=color_tipo, size=18),
                        ),
                        ft.Column(
                            spacing=2,
                            controls=[
                                ft.Text(
                                    banco or "Banco",
                                    size=14,
                                    weight=ft.FontWeight.BOLD,
                                    color=ft.Colors.WHITE,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    subtitulo,
                                    size=11,
                                    color=COLOR_TEXT_MUTED,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                        ),
                    ],
                ),
                ft.Column(
                    horizontal_alignment=ft.CrossAxisAlignment.END,
                    spacing=2,
                    controls=[
                        ft.Text(
                            texto_principal,
                            size=14,
                            weight=ft.FontWeight.BOLD,
                            color=color_tipo,
                        ),
                        ft.Text(texto_secundario, size=11, color=COLOR_TEXT_MUTED),
                    ],
                ),
            ],
        )
