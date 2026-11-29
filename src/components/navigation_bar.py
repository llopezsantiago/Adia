import flet as ft
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BORDER_SUBTLE,
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
)
from src.theme.styles import sombra_glow


class MobileBottomBar(ft.Container):
    """Barra inferior flotante estilo cápsula futurista con 4 destinos uniformes."""

    def __init__(self, on_change_tab):
        super().__init__()
        self.on_change_tab = on_change_tab
        self.current_index = 0

        self.bgcolor = COLOR_SURFACE
        self.margin = ft.Margin.only(left=12, right=12, bottom=10, top=4)
        self.padding = ft.Padding.symmetric(horizontal=6, vertical=6)
        self.border_radius = ft.BorderRadius.all(22)
        self.border = ft.Border.all(1, ft.Colors.with_opacity(0.20, COLOR_ACCENT))
        self.shadow = sombra_glow(COLOR_ACCENT, blur=18, opacity=0.10)

        # Destino 0: Dashboard / Mi Turno
        self.icono_dashboard = ft.Icon(ft.Icons.DASHBOARD_ROUNDED, color=COLOR_ACCENT, size=21)
        self.texto_dashboard = ft.Text("Dashboard", size=10, weight=ft.FontWeight.BOLD, color=COLOR_ACCENT)

        # Destino 1: Cobros (uniforme con el resto de pestañas, sin círculo flotante)
        self.icono_cobros = ft.Icon(ft.Icons.POINT_OF_SALE_OUTLINED, color=COLOR_TEXT_MUTED, size=21)
        self.texto_cobros = ft.Text("Cobros", size=10, color=COLOR_TEXT_MUTED)

        # Destino 6: Facturas y Notas de Entrega (Admin y Empleados)
        self.icono_facturas = ft.Icon(ft.Icons.RECEIPT_LONG_OUTLINED, color=COLOR_TEXT_MUTED, size=21)
        self.texto_facturas = ft.Text("Facturas", size=10, color=COLOR_TEXT_MUTED)

        # Destino 2: Negocio (Solo Admin)
        self.icono_negocio = ft.Icon(ft.Icons.STOREFRONT_OUTLINED, color=COLOR_TEXT_MUTED, size=21)
        self.texto_negocio = ft.Text("Negocio", size=10, color=COLOR_TEXT_MUTED)

        def _crear_tab(icono, texto, indice_destino: int):
            return ft.Container(
                expand=True,
                ink=True,
                border_radius=ft.BorderRadius.all(16),
                padding=ft.Padding.symmetric(vertical=7, horizontal=4),
                on_click=lambda _: self.select_tab(indice_destino),
                content=ft.Column(
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=2,
                    controls=[icono, texto],
                ),
            )

        self.btn_tab_dashboard = _crear_tab(self.icono_dashboard, self.texto_dashboard, 0)
        self.btn_tab_cobros = _crear_tab(self.icono_cobros, self.texto_cobros, 1)
        # Alias de retrocompatibilidad para pruebas/referencias previas
        self.wrapper_circulo_cobros = self.btn_tab_cobros
        self.btn_tab_facturas = _crear_tab(self.icono_facturas, self.texto_facturas, 6)
        self.btn_tab_negocio = _crear_tab(self.icono_negocio, self.texto_negocio, 2)

        self.content = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_AROUND,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=4,
            controls=[
                self.btn_tab_dashboard,
                self.btn_tab_cobros,
                self.btn_tab_facturas,
                self.btn_tab_negocio,
            ],
        )
        self._aplicar_estilo_activo(0)

    def _aplicar_estilo_activo(self, indice: int):
        tabs = [
            (self.btn_tab_dashboard, self.icono_dashboard, self.texto_dashboard, ft.Icons.DASHBOARD_ROUNDED, ft.Icons.DASHBOARD_OUTLINED, indice in (0, 3)),
            (self.btn_tab_cobros, self.icono_cobros, self.texto_cobros, ft.Icons.POINT_OF_SALE_ROUNDED, ft.Icons.POINT_OF_SALE_OUTLINED, indice == 1),
            (self.btn_tab_facturas, self.icono_facturas, self.texto_facturas, ft.Icons.RECEIPT_LONG_ROUNDED, ft.Icons.RECEIPT_LONG_OUTLINED, indice == 6),
            (self.btn_tab_negocio, self.icono_negocio, self.texto_negocio, ft.Icons.STOREFRONT_ROUNDED, ft.Icons.STOREFRONT_OUTLINED, indice in (2, 4, 5)),
        ]
        for btn, ico, txt, ico_on, ico_off, activo in tabs:
            ico.color = COLOR_ACCENT if activo else COLOR_TEXT_MUTED
            ico.name = ico_on if activo else ico_off
            txt.color = COLOR_ACCENT if activo else COLOR_TEXT_MUTED
            txt.weight = ft.FontWeight.BOLD if activo else ft.FontWeight.NORMAL
            btn.bgcolor = ft.Colors.with_opacity(0.13, COLOR_ACCENT) if activo else ft.Colors.TRANSPARENT
            btn.border = (
                ft.Border.all(1, ft.Colors.with_opacity(0.32, COLOR_ACCENT))
                if activo
                else ft.Border.all(1, ft.Colors.TRANSPARENT)
            )

    def configurar_para_rol(self, es_empleado: bool):
        """Adapta la visibilidad y nombres de pestañas según el rol RBAC."""
        if es_empleado:
            self.texto_dashboard.value = "Mi Turno"
            self.btn_tab_facturas.visible = True
            self.btn_tab_negocio.visible = False
        else:
            self.texto_dashboard.value = "Dashboard"
            self.btn_tab_facturas.visible = True
            self.btn_tab_negocio.visible = True

        try:
            self.update()
        except Exception:
            pass

    def actualizar_pestana_visual(self, indice: int):
        """Actualiza exclusivamente el estado visual de la barra sin invocar callbacks."""
        self.current_index = indice
        self._aplicar_estilo_activo(indice)
        try:
            self.update()
        except Exception:
            pass

    def select_tab(self, indice: int):
        """Maneja el clic de usuario: actualiza visualmente e invoca el router."""
        self.actualizar_pestana_visual(indice)
        if self.on_change_tab:
            self.on_change_tab(indice)
