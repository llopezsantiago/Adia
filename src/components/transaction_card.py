import flet as ft
from src.theme.colors import (
    COLOR_ACCENT,
    COLOR_BORDER_SUBTLE,
    COLOR_EXPENSE,
    COLOR_INCOME,
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_WARN,
)
from src.theme.styles import gradiente_glass


class MobileTransaccion(ft.Container):
    """Tarjeta de movimiento simplificada y escaneable con estética Obsidian Glass."""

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
        cliente: str = "",
        tipo_cobro: str = "",
    ):
        super().__init__()
        self.bgcolor = COLOR_SURFACE
        self.gradient = gradiente_glass()
        self.border_radius = ft.BorderRadius.all(16)
        self.padding = ft.Padding.symmetric(horizontal=14, vertical=12)
        self.border = ft.Border.all(1, COLOR_BORDER_SUBTLE)
        self.ink = True
        if on_click:
            self.on_click = on_click

        color_tipo = COLOR_INCOME if es_ingreso else COLOR_EXPENSE
        icono_flujo = ft.Icons.SOUTH_WEST_ROUNDED if es_ingreso else ft.Icons.NORTH_EAST_ROUNDED
        prefijo = "+" if es_ingreso else "-"

        # 1. Determinación de Badge compacto de canal
        banco_str = str(banco or "Banco").strip()
        b_lower = banco_str.lower()
        t_cobro_lower = str(tipo_cobro or "").lower()

        if t_cobro_lower == "cash_usd" or "efectivo" in b_lower:
            badge_texto = "EFECTIVO"
            badge_color = COLOR_INCOME
        elif t_cobro_lower == "digital_usd" or "zelle" in b_lower:
            badge_texto = "ZELLE"
            badge_color = COLOR_ACCENT
        elif "paypal" in b_lower or "binance" in b_lower or "zinli" in b_lower:
            badge_texto = "DIGITAL"
            badge_color = COLOR_ACCENT
        else:
            badge_texto = "PAGO MÓVIL"
            badge_color = COLOR_WARN

        # Fecha corta limpia
        fecha_str = str(fecha or "").strip()
        try:
            fecha_corta = fecha_str[:16].replace("T", " ")
        except Exception:
            fecha_corta = fecha_str

        # 2. Textos de monto
        texto_principal = monto_principal if monto_principal is not None else f"{prefijo}{bs}"
        texto_secundario = monto_secundario if monto_secundario is not None else usd

        # 3. Nombre del cliente o concepto
        titulo_cliente = cliente or descripcion or banco_str
        if not titulo_cliente or titulo_cliente in ("N/A", "No especificado"):
            titulo_cliente = descripcion or banco_str or "Cliente Mostrador"

        # 4. Metadato compacto (Ref + Fecha)
        ref_texto = f"Ref {ref}" if ref else banco_str
        meta_inferior = f"{ref_texto} · {fecha_corta}" if fecha_corta else ref_texto

        self.content = ft.Row(
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                # Indicador direccional luminoso
                ft.Container(
                    width=36,
                    height=36,
                    border_radius=ft.BorderRadius.all(12),
                    bgcolor=ft.Colors.with_opacity(0.12, color_tipo),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.28, color_tipo)),
                    alignment=ft.Alignment(0, 0),
                    content=ft.Icon(icono_flujo, color=color_tipo, size=18),
                ),
                # Zona central: Título + Badge + Referencia/Fecha
                ft.Column(
                    expand=True,
                    spacing=4,
                    controls=[
                        ft.Text(
                            titulo_cliente,
                            size=13,
                            weight=ft.FontWeight.BOLD,
                            color=COLOR_TEXT_PRIMARY,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Row(
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Container(
                                    content=ft.Text(
                                        badge_texto,
                                        size=8,
                                        weight=ft.FontWeight.BOLD,
                                        color=badge_color,
                                    ),
                                    padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                                    border_radius=ft.BorderRadius.all(6),
                                    bgcolor=ft.Colors.with_opacity(0.12, badge_color),
                                ),
                                ft.Text(
                                    meta_inferior,
                                    size=10,
                                    color=COLOR_TEXT_MUTED,
                                    expand=True,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                        ),
                    ],
                ),
                # Zona derecha: Monto principal + equivalente discreto
                ft.Column(
                    spacing=2,
                    horizontal_alignment=ft.CrossAxisAlignment.END,
                    controls=[
                        ft.Text(
                            texto_principal,
                            size=14,
                            weight=ft.FontWeight.W_800,
                            color=color_tipo,
                        ),
                        ft.Text(
                            texto_secundario or "",
                            size=10,
                            color=COLOR_TEXT_MUTED,
                            visible=bool(texto_secundario),
                        ),
                    ],
                ),
            ],
        )
