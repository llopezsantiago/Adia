"""Componente unificado de pestañas segmentadas futuristas (Obsidian Glass Dock).

Aplica un diseño moderno uniforme en Cobros, Facturas y Negocio:
- Bandeja oscura única con borde sutil cian.
- Pestaña activa con cápsula holográfica translúcida (cian -> violeta),
  borde luminoso y brillo sutil (sin bloques sólidos estridentes).
- Etiquetas siempre en una sola línea (no_wrap=True).
"""

from __future__ import annotations

from typing import Any, Callable
import flet as ft

from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BORDER_SUBTLE,
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
)
from src.theme.styles import gradiente_holo, sombra_glow


class CyberSegmentedTabs(ft.Container):
    """Barra de pestañas segmentadas uniforme con estética Obsidian Glass Dock."""

    def __init__(
        self,
        items: list[tuple[Any, str, Any]],
        *,
        initial_value: Any = None,
        on_change: Callable[[Any], Any] | None = None,
        margin: ft.Margin | None = None,
    ):
        """
        Args:
            items: Lista de tuplas (valor, etiqueta, icono).
            initial_value: Valor inicial seleccionado (por defecto el primero).
            on_change: Callback invocado al cambiar de pestaña. Recibe el valor
                (o None si se llama manualmente como manejador de evento).
            margin: Margen exterior opcional para el dock.
        """
        super().__init__()
        self._items = list(items)
        self._on_change_cb = on_change
        self._tab_buttons: dict[Any, ft.Container] = {}

        valor_ini = initial_value if initial_value is not None else (self._items[0][0] if self._items else None)
        self._selected: list[Any] = [valor_ini] if valor_ini is not None else []

        self.bgcolor = COLOR_SURFACE
        self.border_radius = ft.BorderRadius.all(16)
        self.border = ft.Border.all(1, ft.Colors.with_opacity(0.18, COLOR_ACCENT))
        self.padding = ft.Padding.all(4)
        if margin is not None:
            self.margin = margin

        compacto = len(self._items) >= 4
        botones: list[ft.Container] = []
        for valor, etiqueta, icono in self._items:
            ico_ctrl = ft.Icon(icono, color=COLOR_TEXT_MUTED, size=13 if compacto else 15) if icono is not None else None
            txt_ctrl = ft.Text(
                etiqueta,
                size=10 if compacto else 11,
                weight=ft.FontWeight.W_500,
                color=COLOR_TEXT_MUTED,
                no_wrap=True,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
            row_controls = [ico_ctrl, txt_ctrl] if ico_ctrl is not None else [txt_ctrl]
            btn = ft.Container(
                expand=True,
                ink=True,
                border_radius=ft.BorderRadius.all(12),
                padding=ft.Padding.symmetric(
                    vertical=9 if ico_ctrl is not None else 7,
                    horizontal=3 if compacto else 6,
                ),
                alignment=ft.Alignment(0, 0),
                on_click=lambda _e, v=valor: self.select(v, notify=True),
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=(3 if compacto else 5) if ico_ctrl is not None else 0,
                    controls=row_controls,
                ),
            )
            self._tab_buttons[valor] = btn
            botones.append(btn)

        self.content = ft.Row(
            spacing=4,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=botones,
        )
        self._aplicar_estilos()

    @property
    def selected(self) -> list[Any]:
        return list(self._selected)

    @selected.setter
    def selected(self, val: Any):
        if isinstance(val, (list, tuple, set)):
            lista = list(val)
            self._selected = lista[:1]
        elif val is not None:
            self._selected = [val]
        else:
            self._selected = []
        self._aplicar_estilos()

    @property
    def value(self) -> Any:
        return self._selected[0] if self._selected else None

    @property
    def on_change(self):
        return self._on_change_cb

    @on_change.setter
    def on_change(self, cb):
        self._on_change_cb = cb

    def _aplicar_estilos(self):
        activo_val = self._selected[0] if self._selected else None
        for val, btn in self._tab_buttons.items():
            activo = val == activo_val
            ctrls = btn.content.controls
            ico_ctrl = ctrls[0] if len(ctrls) > 1 else None
            txt_ctrl = ctrls[-1]
            if activo:
                btn.gradient = gradiente_holo()
                btn.bgcolor = None
                btn.border = ft.Border.all(1, ft.Colors.with_opacity(0.55, COLOR_ACCENT))
                btn.shadow = sombra_glow(COLOR_ACCENT, blur=10, opacity=0.18)
                if ico_ctrl is not None:
                    ico_ctrl.color = COLOR_ACCENT
                txt_ctrl.color = COLOR_TEXT_PRIMARY
                txt_ctrl.weight = ft.FontWeight.BOLD
            else:
                btn.gradient = None
                btn.bgcolor = ft.Colors.TRANSPARENT
                btn.border = ft.Border.all(1, ft.Colors.TRANSPARENT)
                btn.shadow = None
                if ico_ctrl is not None:
                    ico_ctrl.color = COLOR_TEXT_MUTED
                txt_ctrl.color = COLOR_TEXT_MUTED
                txt_ctrl.weight = ft.FontWeight.W_500

    def select(self, valor: Any, *, notify: bool = True):
        self._selected = [valor]
        self._aplicar_estilos()
        try:
            self.update()
        except Exception:
            pass
        if notify and callable(self._on_change_cb):
            self._on_change_cb(valor)
