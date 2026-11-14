import flet as ft
from src.theme.colors import (
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
    COLOR_BORDER_SUBTLE,
)


class MobileKPICard(ft.Container):
    """Tarjeta KPI para el resumen gerencial con diseño Neobanco estructurado (estilo Tesorería FX)."""

    def __init__(
        self,
        titulo: str,
        bs: str,
        usd: str = "",
        icono: str = ft.Icons.ACCOUNT_BALANCE_WALLET_ROUNDED,
        color_icono: str = ft.Colors.WHITE,
        on_click=None,
        horizontal: bool = False,
    ):
        super().__init__()
        self.bgcolor = COLOR_SURFACE
        self.border_radius = ft.BorderRadius.all(14)
        self.expand = True
        self.border = ft.Border.all(1, COLOR_BORDER_SUBTLE)
        if on_click:
            self.on_click = on_click
            self.ink = True

        self.horizontal = horizontal
        self.lbl_bs = ft.Text(
            bs,
            size=17,
            weight=ft.FontWeight.BOLD,
            color=color_icono if color_icono != ft.Colors.WHITE else ft.Colors.WHITE,
        )
        txt_sub = usd if (not usd or usd.startswith(("≈", "$", "Bs.", "•")) or " " in usd) else f"≈ {usd}"
        self.lbl_usd = ft.Text(
            txt_sub,
            size=11,
            color=COLOR_TEXT_MUTED,
            weight=ft.FontWeight.W_500,
            visible=bool(usd),
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )

        if horizontal:
            self.padding = ft.Padding.symmetric(horizontal=14, vertical=12)
            self.content = ft.Row(
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=38,
                        height=38,
                        border_radius=ft.BorderRadius.all(10),
                        bgcolor=ft.Colors.with_opacity(0.12, color_icono),
                        alignment=ft.Alignment(0, 0),
                        content=ft.Icon(icono, color=color_icono, size=20),
                    ),
                    ft.Column(
                        spacing=2,
                        expand=True,
                        controls=[
                            ft.Text(
                                titulo,
                                size=11,
                                color=COLOR_TEXT_MUTED,
                                weight=ft.FontWeight.W_500,
                            ),
                            self.lbl_bs,
                            self.lbl_usd,
                        ],
                    ),
                ],
            )
        else:
            self.height = 108
            self.padding = ft.Padding.all(12)
            self.content = ft.Column(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                spacing=4,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text(
                                titulo,
                                size=11,
                                color=COLOR_TEXT_MUTED,
                                weight=ft.FontWeight.W_500,
                            ),
                            ft.Icon(icono, size=18, color=color_icono),
                        ],
                    ),
                    self.lbl_bs,
                    self.lbl_usd,
                ],
            )

    def actualizar_valores(self, bs: str, usd: str = ""):
        self.lbl_bs.value = bs
        txt_sub = usd if (not usd or usd.startswith(("≈", "$", "Bs.", "•")) or " " in usd) else f"≈ {usd}"
        self.lbl_usd.value = txt_sub
        self.lbl_usd.visible = bool(usd)

