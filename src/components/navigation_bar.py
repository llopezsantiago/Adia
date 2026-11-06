import flet as ft
from src.theme.colors import (
    COLOR_BG,
    COLOR_ACCENT,
    COLOR_TEXT_MUTED,
    COLOR_BORDER_SUBTLE,
)


class MobileBottomBar(ft.Container):
    """Barra inferior de navegación con botón central flotante para Negocio."""

    def __init__(self, on_change_tab):
        super().__init__()
        self.on_change_tab = on_change_tab
        self.current_index = 0

        self.bgcolor = COLOR_BG
        self.padding = ft.Padding.only(left=16, right=16, bottom=10, top=4)
        self.border = ft.Border(top=ft.BorderSide(1, COLOR_BORDER_SUBTLE))

        # Controles visuales Tab 0: Escanear
        self.icono_escanear = ft.Icon(ft.Icons.DOCUMENT_SCANNER, color=COLOR_ACCENT, size=24)
        self.texto_escanear = ft.Text("Escanear", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT)

        # Controles visuales Tab 1: Negocio (Centro)
        self.icono_usuario = ft.Icon(ft.Icons.STOREFRONT_ROUNDED, color=COLOR_TEXT_MUTED, size=26)
        self.circulo_usuario = ft.Container(
            width=54,
            height=54,
            border_radius=ft.BorderRadius.all(27),
            bgcolor="#0F172A",
            border=ft.Border.all(2, "#334155"),
            alignment=ft.Alignment(0, 0),
            content=self.icono_usuario,
            ink=True,
            on_click=lambda _: self.select_tab(1),
        )

        # Controles visuales Tab 2: Movimientos
        self.icono_movimientos = ft.Icon(
            ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED, color=COLOR_TEXT_MUTED, size=24
        )
        self.texto_movimientos = ft.Text("Movimientos", size=11, color=COLOR_TEXT_MUTED)

        # Contenedor clicable Tab Escanear
        self.btn_tab_escanear = ft.Container(
            expand=True,
            ink=True,
            padding=ft.Padding.symmetric(vertical=6),
            on_click=lambda _: self.select_tab(0),
            content=ft.Column(
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=3,
                controls=[self.icono_escanear, self.texto_escanear],
            ),
        )

        # Contenedor clicable Tab Movimientos
        self.btn_tab_movimientos = ft.Container(
            expand=True,
            ink=True,
            padding=ft.Padding.symmetric(vertical=6),
            on_click=lambda _: self.select_tab(2),
            content=ft.Column(
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=3,
                controls=[self.icono_movimientos, self.texto_movimientos],
            ),
        )

        # Contenedor del botón central
        self.wrapper_circulo_usuario = ft.Container(
            content=self.circulo_usuario,
            offset=ft.Offset(0, -0.15),
        )

        self.content = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_AROUND,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                self.btn_tab_escanear,
                self.wrapper_circulo_usuario,
                self.btn_tab_movimientos,
            ],
        )

    def configurar_para_rol(self, es_empleado: bool):
        """Adapta la visibilidad y nombres de pestañas según el rol RBAC."""
        if es_empleado:
            self.texto_movimientos.value = "Mi Turno"
            self.wrapper_circulo_usuario.visible = False
        else:
            self.texto_movimientos.value = "Movimientos"
            self.wrapper_circulo_usuario.visible = True

        try:
            self.update()
        except Exception:
            pass

    def actualizar_pestana_visual(self, indice: int):
        """Actualiza exclusivamente el estado visual de la barra sin invocar callbacks."""
        self.current_index = indice

        # Reset general
        self.icono_escanear.color = COLOR_TEXT_MUTED
        self.icono_escanear.name = ft.Icons.DOCUMENT_SCANNER_OUTLINED
        self.texto_escanear.color = COLOR_TEXT_MUTED
        self.texto_escanear.weight = ft.FontWeight.NORMAL

        self.icono_movimientos.color = COLOR_TEXT_MUTED
        self.icono_movimientos.name = ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED
        self.texto_movimientos.color = COLOR_TEXT_MUTED
        self.texto_movimientos.weight = ft.FontWeight.NORMAL

        self.circulo_usuario.border = ft.Border.all(2, "#334155")
        self.icono_usuario.color = COLOR_TEXT_MUTED
        self.circulo_usuario.bgcolor = "#0F172A"

        if indice == 0:
            self.icono_escanear.color = COLOR_ACCENT
            self.icono_escanear.name = ft.Icons.DOCUMENT_SCANNER
            self.texto_escanear.color = COLOR_ACCENT
            self.texto_escanear.weight = ft.FontWeight.BOLD
        elif indice == 1:
            self.circulo_usuario.border = ft.Border.all(2.5, COLOR_ACCENT)
            self.icono_usuario.color = COLOR_ACCENT
            self.circulo_usuario.bgcolor = ft.Colors.with_opacity(0.18, COLOR_ACCENT)
        elif indice in (2, 3):  # 2: Movimientos / Dashboard, 3: Historial detallado
            self.icono_movimientos.color = COLOR_ACCENT
            self.icono_movimientos.name = ft.Icons.ACCOUNT_BALANCE_WALLET
            self.texto_movimientos.color = COLOR_ACCENT
            self.texto_movimientos.weight = ft.FontWeight.BOLD

        try:
            self.update()
        except Exception:
            pass

    def select_tab(self, indice: int):
        """Maneja el clic de usuario: actualiza visualmente e invoca el router."""
        self.actualizar_pestana_visual(indice)
        if self.on_change_tab:
            self.on_change_tab(indice)
