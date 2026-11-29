# src/utils/currency_input.py
"""Utilidades de formato monetario venezolano (00,00) con entrada de derecha a izquierda (estilo POS).

Al escribir dígitos en un campo monetario, los valores se desplazan de derecha a izquierda:
  ""     -> "00,00"
  "5"    -> "00,05"
  "50"   -> "00,50"
  "550"  -> "05,50"
  "1250" -> "12,50"
  "125050" -> "1.250,50"
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any, Callable
import flet as ft

_Q2 = Decimal("0.01")


def formatear_centavos_rtl(texto_crudo: str) -> str:
    """Convierte cualquier cadena ingresada en formato `00,00` desplazando dígitos derecha → izquierda."""
    digitos = re.sub(r"\D", "", str(texto_crudo or ""))
    # Limitar a 13 dígitos (hasta 99.999.999.999,99) para evitar desbordamientos accidentales
    digitos = digitos[-13:]
    centavos = int(digitos) if digitos else 0
    entero = centavos // 100
    decimales = centavos % 100
    if entero < 10:
        parte_entera = f"{entero:02d}"
    else:
        parte_entera = f"{entero:,}".replace(",", ".")
    return f"{parte_entera},{decimales:02d}"


def decimal_a_mascara_ve(valor: Any) -> str:
    """Convierte un valor numérico (`Decimal`, `float`, `int`, `str`) a la máscara `00,00`."""
    try:
        dec = Decimal(str(valor or "0")).quantize(_Q2, rounding=ROUND_HALF_UP)
        if dec < Decimal("0"):
            dec = Decimal("0.00")
    except (InvalidOperation, ValueError):
        dec = Decimal("0.00")
    centavos = int((dec * 100).to_integral_value(rounding=ROUND_HALF_UP))
    return formatear_centavos_rtl(str(centavos))


def parsear_monto_ve(texto: str) -> Decimal:
    """Convierte una cadena con máscara venezolana (`1.250,50` o `00,00`) a `Decimal` exacto."""
    s = str(texto or "").strip()
    if not s:
        return Decimal("0.00")
    if "," in s:
        normalizado = s.replace(".", "").replace(",", ".")
    else:
        normalizado = s
    normalizado = re.sub(r"[^\d.]", "", normalizado)
    if not normalizado:
        return Decimal("0.00")
    try:
        return Decimal(normalizado).quantize(_Q2, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


def formatear_monto_ve(valor: Any) -> str:
    """Formatea un monto para presentación legal venezolana (`1.250,50` con coma decimal)."""
    try:
        dec = Decimal(str(valor or "0")).quantize(_Q2, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        dec = Decimal("0.00")
    neg = dec < Decimal("0")
    abs_dec = abs(dec)
    entero = int(abs_dec)
    decimales = int(((abs_dec - entero) * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if decimales == 100:
        entero += 1
        decimales = 0
    parte_entera = f"{entero:,}".replace(",", ".")
    pref = "-" if neg else ""
    return f"{pref}{parte_entera},{decimales:02d}"


def vincular_mascara_moneda(
    campo: ft.TextField,
    valor_inicial: Any = 0,
    on_valor_cambiado: Callable[[Decimal], None] | None = None,
) -> ft.TextField:
    """Configura un `ft.TextField` con máscara fija `00,00` desplazando dígitos de derecha a izquierda."""
    campo.value = decimal_a_mascara_ve(valor_inicial)
    campo.text_align = ft.TextAlign.RIGHT
    campo.keyboard_type = ft.KeyboardType.NUMBER

    def _on_change(ev):
        formateado = formatear_centavos_rtl(ev.control.value)
        cambio = ev.control.value != formateado
        ev.control.value = formateado
        if hasattr(ev.control, "selection") and hasattr(ft, "TextSelection"):
            try:
                fin = len(formateado)
                ev.control.selection = ft.TextSelection(base_offset=fin, extent_offset=fin)
            except Exception:
                pass
        if cambio:
            try:
                ev.control.update()
            except Exception:
                pass
        if on_valor_cambiado:
            on_valor_cambiado(parsear_monto_ve(formateado))

    campo.on_change = _on_change
    return campo
