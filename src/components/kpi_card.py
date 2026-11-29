import flet as ft
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BORDER_SUBTLE,
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
)
from src.theme.styles import gradiente_glass, gradiente_hero, sombra_glow


class MobileKPICard(ft.Container):
    """Tarjeta KPI con estética Obsidian Glass y acento luminoso minimalista."""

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
        self.expand = True
        self.border_radius = ft.BorderRadius.all(18)
        self.horizontal = horizontal

        color_glow = COLOR_ACCENT if color_icono == ft.Colors.WHITE else color_icono
        if horizontal:
            self.gradient = gradiente_hero()
            self.border = ft.Border.all(1, ft.Colors.with_opacity(0.35, color_glow))
            self.shadow = sombra_glow(color_glow, blur=16, opacity=0.14)
        else:
            self.gradient = gradiente_glass()
            self.bgcolor = COLOR_SURFACE
            self.border = ft.Border.all(1, ft.Colors.with_opacity(0.18, color_glow) if color_icono != ft.Colors.WHITE else COLOR_BORDER_SUBTLE)

        if on_click:
            self.on_click = on_click
            self.ink = True

        self.lbl_bs = ft.Text(
            bs,
            size=19 if horizontal else 16,
            weight=ft.FontWeight.W_800,
            color=color_icono if color_icono != ft.Colors.WHITE else COLOR_TEXT_PRIMARY,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        txt_sub = usd if (not usd or usd.startswith(("≈", "$", "Bs.", "•", "+", "-")) or " " in usd) else f"≈ {usd}"
        self.lbl_usd = ft.Text(
            txt_sub,
            size=11,
            color=COLOR_TEXT_MUTED,
            weight=ft.FontWeight.W_500,
            visible=bool(usd),
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )

        icono_chip = ft.Container(
            width=40 if horizontal else 30,
            height=40 if horizontal else 30,
            border_radius=ft.BorderRadius.all(12 if horizontal else 10),
            bgcolor=ft.Colors.with_opacity(0.13, color_glow),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.28, color_glow)),
            alignment=ft.Alignment(0, 0),
            content=ft.Icon(icono, color=color_glow, size=20 if horizontal else 16),
        )

        if horizontal:
            self.padding = ft.Padding.symmetric(horizontal=16, vertical=14)
            self.content = ft.Row(
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    icono_chip,
                    ft.Column(
                        spacing=2,
                        expand=True,
                        controls=[
                            ft.Text(
                                titulo,
                                size=11,
                                color=COLOR_TEXT_MUTED,
                                weight=ft.FontWeight.W_600,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            self.lbl_bs,
                            self.lbl_usd,
                        ],
                    ),
                ],
            )
        else:
            self.height = 104
            self.padding = ft.Padding.all(12)
            self.content = ft.Column(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                spacing=4,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Text(
                                titulo,
                                size=11,
                                color=COLOR_TEXT_MUTED,
                                weight=ft.FontWeight.W_600,
                                expand=True,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            icono_chip,
                        ],
                    ),
                    self.lbl_bs,
                    self.lbl_usd,
                ],
            )

    def actualizar_valores(self, bs: str, usd: str = ""):
        self.lbl_bs.value = bs
        txt_sub = usd if (not usd or usd.startswith(("≈", "$", "Bs.", "•", "+", "-")) or " " in usd) else f"≈ {usd}"
        self.lbl_usd.value = txt_sub
        self.lbl_usd.visible = bool(usd)
