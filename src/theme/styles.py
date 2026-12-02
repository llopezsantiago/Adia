"""Primitivas visuales futuristas (Obsidian Cyber-Cyan) reutilizables para Adia Mobile."""

import flet as ft
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_ACCENT_SECONDARY,
    COLOR_BG,
    COLOR_BORDER_SUBTLE,
    COLOR_SURFACE,
    COLOR_SURFACE_HIGH,
    COLOR_TEXT_MUTED,
)


def borde_input_futurista(radius: int = 14) -> ft.OutlineInputBorder:
    return ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(radius))


def gradiente_hero() -> ft.LinearGradient:
    """Degradado espacial sutil (azul abisal -> obsidiana -> toque violeta)."""
    return ft.LinearGradient(
        begin=ft.Alignment(-1, -1),
        end=ft.Alignment(1, 1),
        colors=["#0F1B33", "#0A0F1E", "#16102E"],
    )


def gradiente_glass() -> ft.LinearGradient:
    """Degradado sutil de vidrio oscuro para tarjetas modernas."""
    return ft.LinearGradient(
        begin=ft.Alignment(-1, -1),
        end=ft.Alignment(1, 1),
        colors=["#121A2E", "#0C111F"],
    )


def gradiente_cyber_accent() -> ft.LinearGradient:
    """Degradado luminoso cian eléctrico -> azul hielo para CTAs y emblemas."""
    return ft.LinearGradient(
        begin=ft.Alignment(-1, 0),
        end=ft.Alignment(1, 0),
        colors=[COLOR_ACCENT, "#38BDF8"],
    )


def gradiente_holo() -> ft.LinearGradient:
    """Degradado holográfico sutil cian -> violeta para banners destacados."""
    return ft.LinearGradient(
        begin=ft.Alignment(-1, -1),
        end=ft.Alignment(1, 1),
        colors=[
            ft.Colors.with_opacity(0.16, COLOR_ACCENT),
            ft.Colors.with_opacity(0.14, COLOR_ACCENT_SECONDARY),
        ],
    )


def sombra_glow(color: str = COLOR_ACCENT, blur: float = 16, opacity: float = 0.16) -> ft.BoxShadow:
    return ft.BoxShadow(
        blur_radius=blur,
        spread_radius=0,
        color=ft.Colors.with_opacity(opacity, color),
        offset=ft.Offset(0, 4),
    )


def etiqueta_seccion(texto: str) -> ft.Text:
    return ft.Text(
        texto.upper(),
        size=10,
        weight=ft.FontWeight.W_700,
        color=COLOR_TEXT_MUTED,
    )


def construir_tema_adia() -> ft.Theme:
    """Tema Material 3 oscuro con semilla cian eléctrico para controles nativos Flet."""
    return ft.Theme(
        color_scheme_seed=COLOR_ACCENT,
        use_material3=True,
        scaffold_bgcolor=COLOR_BG,
        card_bgcolor=COLOR_SURFACE,
        divider_color=COLOR_BORDER_SUBTLE,
        dialog_theme=ft.DialogTheme(bgcolor=COLOR_SURFACE),
        scrollbar_theme=ft.ScrollbarTheme(
            thumb_visibility=False,
            track_visibility=False,
            thickness=0,
            thumb_color=ft.Colors.TRANSPARENT,
            track_color=ft.Colors.TRANSPARENT,
            interactive=False,
        ),
    )
