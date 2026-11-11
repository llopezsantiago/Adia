import flet as ft
from src.theme.colors import (
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
    COLOR_INCOME,
    COLOR_EXPENSE,
    COLOR_ACCENT,
    COLOR_BORDER_SUBTLE,
)


class MobileTransaccion(ft.Container):
    """Elemento visual de transacción para la lista de movimientos con diseño Neobanco estructurado (estilo Tesorería FX)."""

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
        self.border_radius = ft.BorderRadius.all(12)
        self.padding = ft.Padding.all(12)
        self.border = ft.Border.all(1, COLOR_BORDER_SUBTLE)
        self.ink = True
        if on_click:
            self.on_click = on_click

        color_tipo = COLOR_INCOME if es_ingreso else COLOR_EXPENSE
        prefijo = "+" if es_ingreso else "-"

        # 1. Determinación de Badge de Tipo/Moneda
        banco_str = str(banco or "Banco").strip()
        b_lower = banco_str.lower()
        t_cobro_lower = str(tipo_cobro or "").lower()

        if t_cobro_lower == "cash_usd" or "efectivo" in b_lower:
            badge_texto = "EFECTIVO USD"
            badge_color = COLOR_INCOME
        elif t_cobro_lower == "digital_usd" or "zelle" in b_lower:
            badge_texto = "ZELLE"
            badge_color = COLOR_ACCENT
        elif "paypal" in b_lower or "binance" in b_lower or "zinli" in b_lower:
            badge_texto = "USD DIGITAL"
            badge_color = COLOR_ACCENT
        else:
            badge_texto = "PAGO MÓVIL"
            badge_color = ft.Colors.AMBER_400

        # Fecha formateada limpia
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

        # 4. Fila inferior de referencia y cuenta
        ref_texto = f"Ref: {ref}" if ref else "Sin ref."
        cuenta_afectada = f"{banco_str} · {texto_secundario}" if texto_secundario else banco_str

        self.content = ft.Column(
            spacing=5,
            controls=[
                # Fila 1: Badge a la izquierda y fecha/hora a la derecha
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Container(
                            content=ft.Text(
                                badge_texto,
                                size=9,
                                weight=ft.FontWeight.BOLD,
                                color=badge_color,
                            ),
                            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                            border_radius=ft.BorderRadius.all(4),
                            bgcolor=ft.Colors.with_opacity(0.12, badge_color),
                        ),
                        ft.Text(fecha_corta, size=10, color=COLOR_TEXT_MUTED),
                    ],
                ),
                # Fila 2: Nombre del cliente/concepto a la izquierda y monto destacado a la derecha
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Text(
                            titulo_cliente,
                            size=13,
                            weight=ft.FontWeight.BOLD,
                            color=ft.Colors.WHITE,
                            expand=True,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text(
                            texto_principal,
                            size=14,
                            weight=ft.FontWeight.BOLD,
                            color=color_tipo,
                        ),
                    ],
                ),
                # Fila 3: Referencia bancaria y cuenta afectada en texto atenuado
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text(
                            ref_texto,
                            size=10,
                            color=COLOR_TEXT_MUTED,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text(
                            cuenta_afectada,
                            size=10,
                            color=COLOR_TEXT_MUTED,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                ),
            ],
        )
