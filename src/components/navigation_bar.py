import flet as ft
from src.theme.colors import (
    COLOR_BG,
    COLOR_ACCENT,
    COLOR_TEXT_MUTED,
    COLOR_BORDER_SUBTLE,
)


class MobileBottomBar(ft.Container):
    """Barra inferior de navegación con 3 destinos: Dashboard, Cobros y Negocio."""

    def __init__(self, on_change_tab):
        super().__init__()
        self.on_change_tab = on_change_tab
        self.current_index = 0

        self.bgcolor = COLOR_BG
        self.padding = ft.Padding.only(left=16, right=16, bottom=8, top=4)
        self.border = ft.Border(top=ft.BorderSide(1, COLOR_BORDER_SUBTLE))

        # Controles visuales Destino 0: Dashboard
        self.icono_dashboard = ft.Icon(ft.Icons.DASHBOARD_ROUNDED, color=COLOR_ACCENT, size=24)
        self.texto_dashboard = ft.Text("Dashboard", size=11, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT)

        # Controles visuales Destino 1: Cobros (Botón central flotante)
        self.icono_cobros = ft.Icon(ft.Icons.POINT_OF_SALE_ROUNDED, color=COLOR_TEXT_MUTED, size=26)
        self.texto_cobros = ft.Text("Cobros", size=10, color=COLOR_TEXT_MUTED, weight=ft.FontWeight.W_500)
        self.circulo_cobros = ft.Container(
            width=52,
            height=52,
            border_radius=ft.BorderRadius.all(26),
            bgcolor="#0F172A",
            border=ft.Border.all(2, "#334155"),
            alignment=ft.Alignment(0, 0),
            content=self.icono_cobros,
            ink=True,
            tooltip="Registrar Cobro",
            on_click=lambda _: self.select_tab(1),
        )

        # Controles visuales Destino 2: Negocio
        self.icono_negocio = ft.Icon(ft.Icons.STOREFRONT_OUTLINED, color=COLOR_TEXT_MUTED, size=24)
        self.texto_negocio = ft.Text("Negocio", size=11, color=COLOR_TEXT_MUTED)

        # Contenedor clicable Tab Dashboard (0)
        self.btn_tab_dashboard = ft.Container(
            expand=True,
            ink=True,
            padding=ft.Padding.symmetric(vertical=6),
            on_click=lambda _: self.select_tab(0),
            content=ft.Column(
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=3,
                controls=[self.icono_dashboard, self.texto_dashboard],
            ),
        )

        # Contenedor del botón central Cobros (1)
        self.wrapper_circulo_cobros = ft.Container(
            content=ft.Column(
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=2,
                tight=True,
                controls=[
                    ft.Container(
                        content=self.circulo_cobros,
                        offset=ft.Offset(0, -0.15),
                    ),
                    self.texto_cobros,
                ],
            ),
        )

        # Contenedor clicable Tab Negocio (2)
        self.btn_tab_negocio = ft.Container(
            expand=True,
            ink=True,
            padding=ft.Padding.symmetric(vertical=6),
            on_click=lambda _: self.select_tab(2),
            content=ft.Column(
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=3,
                controls=[self.icono_negocio, self.texto_negocio],
            ),
        )

        self.content = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_AROUND,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                self.btn_tab_dashboard,
                self.wrapper_circulo_cobros,
                self.btn_tab_negocio,
            ],
        )

    def configurar_para_rol(self, es_empleado: bool):
        """Adapta la visibilidad y nombres de pestañas según el rol RBAC."""
        if es_empleado:
            self.texto_dashboard.value = "Mi Turno"
            self.btn_tab_negocio.visible = False
        else:
            self.texto_dashboard.value = "Dashboard"
            self.btn_tab_negocio.visible = True

        try:
            self.update()
        except Exception:
            pass

    def actualizar_pestana_visual(self, indice: int):
        """Actualiza exclusivamente el estado visual de la barra sin invocar callbacks."""
        self.current_index = indice

        # Reset general
        self.icono_dashboard.color = COLOR_TEXT_MUTED
        self.icono_dashboard.name = ft.Icons.DASHBOARD_OUTLINED
        self.texto_dashboard.color = COLOR_TEXT_MUTED
        self.texto_dashboard.weight = ft.FontWeight.NORMAL

        self.circulo_cobros.border = ft.Border.all(2, "#334155")
        self.circulo_cobros.bgcolor = "#0F172A"
        self.icono_cobros.color = COLOR_TEXT_MUTED
        self.texto_cobros.color = COLOR_TEXT_MUTED
        self.texto_cobros.weight = ft.FontWeight.NORMAL

        self.icono_negocio.color = COLOR_TEXT_MUTED
        self.icono_negocio.name = ft.Icons.STOREFRONT_OUTLINED
        self.texto_negocio.color = COLOR_TEXT_MUTED
        self.texto_negocio.weight = ft.FontWeight.NORMAL

        if indice in (0, 3):
            self.icono_dashboard.color = COLOR_ACCENT
            self.icono_dashboard.name = ft.Icons.DASHBOARD_ROUNDED
            self.texto_dashboard.color = COLOR_ACCENT
            self.texto_dashboard.weight = ft.FontWeight.BOLD
        elif indice == 1:
            self.circulo_cobros.border = ft.Border.all(2.5, COLOR_ACCENT)
            self.circulo_cobros.bgcolor = ft.Colors.with_opacity(0.18, COLOR_ACCENT)
            self.icono_cobros.color = COLOR_ACCENT
            self.texto_cobros.color = COLOR_ACCENT
            self.texto_cobros.weight = ft.FontWeight.BOLD
        elif indice in (2, 4, 5):
            self.icono_negocio.color = COLOR_ACCENT
            self.icono_negocio.name = ft.Icons.STOREFRONT_ROUNDED
            self.texto_negocio.color = COLOR_ACCENT
            self.texto_negocio.weight = ft.FontWeight.BOLD

        try:
            self.update()
        except Exception:
            pass

    def select_tab(self, indice: int):
        """Maneja el clic de usuario: actualiza visualmente e invoca el router."""
        self.actualizar_pestana_visual(indice)
        if self.on_change_tab:
            self.on_change_tab(indice)
