import flet as ft
from src.theme.colors import (
    COLOR_SURFACE_HIGH,
    COLOR_TEXT_MUTED,
    COLOR_BORDER,
)


class MobileKPICard(ft.Container):
    """Tarjeta KPI para el resumen gerencial con diseño Neobanco."""

    def __init__(
        self,
        titulo: str,
        bs: str,
        usd: str,
        icono: str,
        color_icono: str,
        on_click=None,
    ):
        super().__init__()
        self.bgcolor = COLOR_SURFACE_HIGH
        self.border_radius = ft.BorderRadius.all(16)
        self.padding = ft.Padding.all(16)
        self.expand = True  # Adaptable al ancho del contenedor padre (sin píxeles fijos)
        self.border = ft.Border.all(1, COLOR_BORDER)
        if on_click:
            self.on_click = on_click
            self.ink = True

        self.lbl_bs = ft.Text(bs, size=16, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE)
        txt_sub = usd if (usd.startswith(("≈", "$", "Bs.", "•")) or " " in usd) else f"≈ {usd}"
        self.lbl_usd = ft.Text(txt_sub, size=12, color=COLOR_TEXT_MUTED, weight=ft.FontWeight.W_500)

        self.content = ft.Column(
            spacing=8,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text(titulo.upper(), size=11, weight=ft.FontWeight.W_600, color=COLOR_TEXT_MUTED),
                        ft.Container(
                            bgcolor=ft.Colors.with_opacity(0.15, color_icono),
                            padding=ft.Padding.all(6),
                            border_radius=ft.BorderRadius.all(8),
                            content=ft.Icon(icono, color=color_icono, size=16),
                        ),
                    ],
                ),
                ft.Column(
                    spacing=2,
                    controls=[
                        self.lbl_bs,
                        self.lbl_usd,
                    ],
                ),
            ],
        )

    def actualizar_valores(self, bs: str, usd: str):
        self.lbl_bs.value = bs
        self.lbl_usd.value = usd if (usd.startswith(("≈", "$", "Bs.", "•")) or " " in usd) else f"≈ {usd}"

