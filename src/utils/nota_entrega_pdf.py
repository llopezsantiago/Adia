# src/utils/nota_entrega_pdf.py
"""Generador PDF puro (sin dependencias externas) para Notas de Entrega de Adia.

Características:
- 100% Python estándar (`zlib`, `struct`, `base64`, `re`) — cero dependencias extra en el APK.
- Logo propio de la empresa del usuario (JPEG vía `/DCTDecode` o PNG con transparencia
  compuesta sobre blanco en Python puro). Si el negocio aún no ha subido su logo, dibuja
  un emblema corporativo limpio con las iniciales del comercio (sin usar el logo de Adia
  en el membrete del cliente).
- Muestra forma de pago (Bolívares, Divisa Efectivo, Divisa Digital o Pago Mixto) y el
  equivalente exacto en dólares (US$) en total, forma de pago, monto pagado y saldo pendiente.
"""

from __future__ import annotations

import base64
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import os
import re
import struct
import zlib
from typing import Any


PAGE_W = 612.0  # Carta (Letter) 8.5 x 11 in
PAGE_H = 792.0
MARGIN_L = 40.0
MARGIN_R = 40.0
CONTENT_W = PAGE_W - MARGIN_L - MARGIN_R  # 532 pt
_Q2 = Decimal("0.01")

# Paleta corporativa print-ready (fondo blanco)
C_DARK = (0.043, 0.071, 0.125)       # #0B1220 Obsidian Dark
C_DARK_SOFT = (0.145, 0.196, 0.278)  # #253247
C_MUTED = (0.388, 0.455, 0.545)      # #63748B
C_CYAN = (0.000, 0.659, 0.722)       # #00A8B8 Cyber Cyan
C_CYAN_BG = (0.933, 0.984, 0.992)    # #EEFBFC
C_AMBER = (0.706, 0.325, 0.035)      # #B45309
C_AMBER_BG = (0.996, 0.961, 0.890)   # #FEF5E3
C_AMBER_BD = (0.922, 0.678, 0.251)   # #EBAD40
C_GREEN = (0.020, 0.588, 0.412)      # #059669
C_GREEN_BG = (0.925, 0.992, 0.961)   # #ECFEF5
C_CARD_BG = (0.969, 0.976, 0.988)    # #F7F9FC
C_ROW_ALT = (0.976, 0.982, 0.992)    # #F9FAFD
C_BORDER = (0.855, 0.886, 0.925)     # #DAE2EC
C_WHITE = (1.0, 1.0, 1.0)

_RE_PAGO_META = re.compile(r"^\[PAGO:([^\]]+)\]\s*", re.IGNORECASE)

# Métricas AFM exactas (en milésimas de em) para Helvetica y Helvetica-Bold
_HELV_W: dict[str, int] = {
    " ": 278, "!": 278, '"': 355, "#": 556, "$": 556, "%": 889, "&": 667, "'": 191,
    "(": 333, ")": 333, "*": 389, "+": 584, ",": 278, "-": 333, ".": 278, "/": 278,
    "0": 556, "1": 556, "2": 556, "3": 556, "4": 556, "5": 556, "6": 556, "7": 556,
    "8": 556, "9": 556, ":": 278, ";": 278, "<": 584, "=": 584, ">": 584, "?": 556,
    "@": 1015, "A": 667, "B": 667, "C": 722, "D": 722, "E": 667, "F": 611, "G": 778,
    "H": 722, "I": 278, "J": 500, "K": 667, "L": 556, "M": 833, "N": 722, "O": 778,
    "P": 667, "Q": 778, "R": 722, "S": 667, "T": 611, "U": 722, "V": 667, "W": 944,
    "X": 667, "Y": 667, "Z": 611, "[": 278, "\\": 278, "]": 278, "^": 469, "_": 556,
    "a": 556, "b": 556, "c": 500, "d": 556, "e": 556, "f": 278, "g": 556, "h": 556,
    "i": 222, "j": 222, "k": 500, "l": 222, "m": 833, "n": 556, "o": 556, "p": 556,
    "q": 556, "r": 333, "s": 500, "t": 278, "u": 556, "v": 500, "w": 722, "x": 500,
    "y": 500, "z": 500, "°": 400, "·": 278, "×": 584, "¿": 611, "¡": 333,
    "á": 556, "é": 556, "í": 278, "ó": 556, "ú": 556, "ü": 556, "ñ": 556,
    "Á": 667, "É": 667, "Í": 278, "Ó": 778, "Ú": 722, "Ü": 722, "Ñ": 722,
}
_HELV_B_W: dict[str, int] = {
    " ": 278, "!": 333, '"': 474, "#": 556, "$": 556, "%": 889, "&": 722, "'": 238,
    "(": 333, ")": 333, "*": 389, "+": 584, ",": 278, "-": 333, ".": 278, "/": 278,
    "0": 556, "1": 556, "2": 556, "3": 556, "4": 556, "5": 556, "6": 556, "7": 556,
    "8": 556, "9": 556, ":": 333, ";": 333, "<": 584, "=": 584, ">": 584, "?": 611,
    "@": 975, "A": 722, "B": 722, "C": 722, "D": 722, "E": 667, "F": 611, "G": 778,
    "H": 722, "I": 278, "J": 556, "K": 722, "L": 611, "M": 833, "N": 722, "O": 778,
    "P": 667, "Q": 778, "R": 722, "S": 667, "T": 611, "U": 722, "V": 667, "W": 944,
    "X": 667, "Y": 667, "Z": 611, "[": 333, "\\": 278, "]": 333, "^": 584, "_": 556,
    "a": 556, "b": 611, "c": 556, "d": 611, "e": 556, "f": 333, "g": 611, "h": 611,
    "i": 278, "j": 278, "k": 556, "l": 278, "m": 889, "n": 611, "o": 611, "p": 611,
    "q": 611, "r": 389, "s": 556, "t": 333, "u": 611, "v": 556, "w": 778, "x": 556,
    "y": 556, "z": 500, "°": 400, "·": 278, "×": 584, "¿": 611, "¡": 333,
    "á": 556, "é": 556, "í": 278, "ó": 611, "ú": 611, "ü": 611, "ñ": 611,
    "Á": 722, "É": 667, "Í": 278, "Ó": 778, "Ú": 722, "Ü": 722, "Ñ": 722,
}


def _to_dec(val: Any) -> Decimal:
    try:
        return Decimal(str(val or "0").replace(",", "."))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


def _fmt_ve(val: Any, decimals: int = 2) -> str:
    d = _to_dec(val)
    s = f"{d:,.{decimals}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_cant(val: Any) -> str:
    d = _to_dec(val)
    if d == d.to_integral_value():
        return str(int(d))
    return _fmt_ve(d, 2).rstrip("0").rstrip(",")


def _fmt_fecha(val: Any) -> str:
    if not val:
        return datetime.now().strftime("%d/%m/%Y %H:%M")
    raw = str(val).strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return raw[:19].replace("T", " ")


# =============================================================================
# GESTIÓN DEL LOGO PROPIO DE LA EMPRESA (SQLite `configuracion`, JPEG / PNG)
# =============================================================================
def _clave_logo_empresa(negocio_id: int | None) -> str:
    nid = int(negocio_id or 1)
    return f"empresa_logo_b64_{nid}"


def validar_imagen_logo(raw_bytes: bytes) -> tuple[bool, str]:
    """Valida que el archivo sea un JPEG o PNG real y de tamaño razonable (≤ 2 MB)."""
    if not raw_bytes:
        return False, "El archivo seleccionado está vacío."
    if len(raw_bytes) > 2 * 1024 * 1024:
        return False, "El logo debe pesar máximo 2 MB."
    parsed = _decodificar_imagen_pdf(raw_bytes)
    if parsed is None:
        return False, "Formato no soportado. Usa una imagen JPG o PNG estándar (RGB/RGBA)."
    return True, "Logo válido."


def guardar_logo_empresa_bytes(negocio_id: int | None, raw_bytes: bytes) -> tuple[bool, str]:
    """Guarda el logo del comercio del usuario en SQLite local (aislado por negocio)."""
    ok, msg = validar_imagen_logo(raw_bytes)
    if not ok:
        return False, msg
    from src.database.database import guardar_configuracion
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    if guardar_configuracion(_clave_logo_empresa(negocio_id), b64):
        return True, "Logo de la empresa guardado correctamente."
    return False, "No se pudo guardar el logo en la base de datos local."


def cargar_logo_empresa_bytes(negocio_id: int | None) -> bytes | None:
    """Recupera los bytes del logo propio del negocio (None si no ha cargado uno)."""
    try:
        from src.database.database import obtener_configuracion
        b64 = obtener_configuracion(_clave_logo_empresa(negocio_id), "")
        if not b64:
            return None
        return base64.b64decode(b64)
    except Exception:
        return None


def eliminar_logo_empresa(negocio_id: int | None) -> bool:
    """Elimina el logo propio del negocio (vuelve al emblema de iniciales)."""
    try:
        from src.database.database import guardar_configuracion
        return guardar_configuracion(_clave_logo_empresa(negocio_id), "")
    except Exception:
        return False


# =============================================================================
# METADATOS DE FORMA DE PAGO EN NOTAS DE ENTREGA (COMPATIBLE 100% CON BACKEND V1)
# =============================================================================
def serializar_observaciones_ne(
    obs_usuario: str,
    *,
    modo_pago: str,
    inst_bs: str = "Pago Móvil",
    inst_div: str = "Efectivo Divisa",
    monto_bs: Decimal | None = None,
    monto_div: Decimal | None = None,
) -> str:
    """Empaqueta de forma compacta la forma de pago elegida junto a las observaciones."""
    modo = (modo_pago or "BOLIVARES").strip().upper()
    obs = (obs_usuario or "").strip()
    if modo == "BOLIVARES":
        tag = f"[PAGO:BOLIVARES|{inst_bs.strip() or 'Pago Móvil'}]"
    elif modo == "DIVISA_EFECTIVO":
        tag = "[PAGO:DIVISA_EFECTIVO|Efectivo Divisa]"
    elif modo == "DIVISA_DIGITAL":
        tag = "[PAGO:DIVISA_DIGITAL|Divisa Digital]"
    elif modo == "MIXTO":
        bs_s = f"{(monto_bs or Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP):.2f}"
        div_s = f"{(monto_div or Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP):.2f}"
        tag = f"[PAGO:MIXTO|{inst_bs.strip() or 'Pago Móvil'}|{inst_div.strip() or 'Efectivo Divisa'}|BS={bs_s}|DIV={div_s}]"
    else:
        return obs[:500]

    combinado = f"{tag}\n{obs}" if obs else tag
    return combinado[:500]


def extraer_pago_y_obs_ne(doc: dict[str, Any]) -> dict[str, Any]:
    """Extrae forma de pago, desglose exacto en Bs. y US$, y observaciones limpias de una NE."""
    obs_raw = str(doc.get("observaciones") or "").strip()
    tasa = _to_dec(doc.get("tasa_cambio_snapshot") or doc.get("tasa_cambio"))
    total_bs = _to_dec(doc.get("total_bs")).quantize(_Q2, rounding=ROUND_HALF_UP)
    total_div = _to_dec(doc.get("total_divisa")).quantize(_Q2, rounding=ROUND_HALF_UP)
    if total_div <= Decimal("0") and tasa > Decimal("0") and total_bs > Decimal("0"):
        total_div = (total_bs / tasa).quantize(_Q2, rounding=ROUND_HALF_UP)

    pagado_bs = _to_dec(doc.get("monto_pagado_bs")).quantize(_Q2, rounding=ROUND_HALF_UP)
    saldo_bs = _to_dec(doc.get("saldo_pendiente_bs")).quantize(_Q2, rounding=ROUND_HALF_UP)
    pagado_div = (
        (pagado_bs / tasa).quantize(_Q2, rounding=ROUND_HALF_UP)
        if tasa > Decimal("0")
        else Decimal("0.00")
    )
    saldo_div = (
        (saldo_bs / tasa).quantize(_Q2, rounding=ROUND_HALF_UP)
        if tasa > Decimal("0")
        else Decimal("0.00")
    )

    modo = ""
    inst_bs = "Pago Móvil"
    inst_div = "Efectivo Divisa"
    tramo_bs = Decimal("0.00")
    tramo_div = Decimal("0.00")
    obs_limpia = obs_raw

    m = _RE_PAGO_META.match(obs_raw)
    if m:
        obs_limpia = obs_raw[m.end():].strip()
        partes = [p.strip() for p in m.group(1).split("|")]
        modo = (partes[0] if partes else "").upper()
        if modo == "BOLIVARES":
            inst_bs = partes[1] if len(partes) > 1 and partes[1] else "Pago Móvil"
            tramo_bs = total_bs
        elif modo == "DIVISA_EFECTIVO":
            inst_div = partes[1] if len(partes) > 1 and partes[1] else "Efectivo Divisa"
            tramo_div = total_div
        elif modo == "DIVISA_DIGITAL":
            inst_div = partes[1] if len(partes) > 1 and partes[1] else "Divisa Digital"
            tramo_div = total_div
        elif modo == "MIXTO":
            if len(partes) > 1 and partes[1]:
                inst_bs = partes[1]
            if len(partes) > 2 and partes[2]:
                inst_div = partes[2]
            for seg in partes[3:]:
                if seg.upper().startswith("BS="):
                    tramo_bs = _to_dec(seg[3:]).quantize(_Q2, rounding=ROUND_HALF_UP)
                elif seg.upper().startswith("DIV="):
                    tramo_div = _to_dec(seg[4:]).quantize(_Q2, rounding=ROUND_HALF_UP)
            # Reconciliación matemática estricta: Bs. pagado + Bs. restante == total_bs
            # y su equivalente en US$ cuadra al centavo con total_div y saldo pendiente.
            if tramo_bs <= Decimal("0") or tramo_bs >= total_bs:
                if tramo_bs <= Decimal("0") and tramo_div > Decimal("0") and tasa > Decimal("0"):
                    rem_bs_est = min(total_bs, (tramo_div * tasa).quantize(_Q2, rounding=ROUND_HALF_UP))
                    tramo_bs = max(Decimal("0.00"), total_bs - rem_bs_est)
                else:
                    tramo_bs = (total_bs / Decimal("2")).quantize(_Q2, rounding=ROUND_HALF_UP)
            rem_bs_mix = max(Decimal("0.00"), (total_bs - tramo_bs).quantize(_Q2, rounding=ROUND_HALF_UP))
            tramo_bs_en_usd = (
                (tramo_bs / tasa).quantize(_Q2, rounding=ROUND_HALF_UP)
                if tasa > Decimal("0")
                else Decimal("0.00")
            )
            tramo_div = (
                max(Decimal("0.00"), (total_div - tramo_bs_en_usd).quantize(_Q2, rounding=ROUND_HALF_UP))
                if total_div > Decimal("0")
                else (
                    (rem_bs_mix / tasa).quantize(_Q2, rounding=ROUND_HALF_UP)
                    if tasa > Decimal("0")
                    else Decimal("0.00")
                )
            )
        else:
            rem_bs_mix = Decimal("0.00")
            tramo_bs_en_usd = Decimal("0.00")
    else:
        rem_bs_mix = Decimal("0.00")
        tramo_bs_en_usd = Decimal("0.00")

    # Garantizar también que pagado_div + saldo_div == total_div cuando aplica
    if total_div > Decimal("0") and (pagado_bs + saldo_bs) == total_bs:
        saldo_div = max(Decimal("0.00"), (total_div - pagado_div).quantize(_Q2, rounding=ROUND_HALF_UP))

    etiqueta = "Por definir en cobro"
    etiqueta_corta = "Por definir"
    resumen_lineas: list[tuple[str, str]] = []
    if modo == "BOLIVARES":
        etiqueta = f"Bolívares ({inst_bs})"
        etiqueta_corta = f"Bolívares · Bs. {_fmt_ve(total_bs)}"
        resumen_lineas = [
            (f"Pago en {inst_bs}:", f"Bs. {_fmt_ve(total_bs)}"),
            ("Equivalente Ref. (USD):", f"US$ {_fmt_ve(total_div)}"),
        ]
    elif modo == "DIVISA_EFECTIVO":
        etiqueta = "Divisa Efectivo (US$)"
        etiqueta_corta = f"Efectivo Divisa · US$ {_fmt_ve(total_div)}"
        resumen_lineas = [
            ("Pago en Efectivo Divisa:", f"US$ {_fmt_ve(total_div)}"),
            ("Equivalente en Bolívares:", f"Bs. {_fmt_ve(total_bs)}"),
        ]
    elif modo == "DIVISA_DIGITAL":
        etiqueta = "Divisa Digital (Zelle / Electrónico)"
        etiqueta_corta = f"Divisa Digital · US$ {_fmt_ve(total_div)}"
        resumen_lineas = [
            ("Pago en Divisa Digital:", f"US$ {_fmt_ve(total_div)}"),
            ("Equivalente en Bolívares:", f"Bs. {_fmt_ve(total_bs)}"),
        ]
    elif modo == "MIXTO":
        etiqueta = f"Pago Mixto ({inst_bs} + {inst_div})"
        etiqueta_corta = f"Mixto · Bs. {_fmt_ve(tramo_bs)} + US$ {_fmt_ve(tramo_div)}"
        resumen_lineas = [
            (f"Porción {inst_bs}:", f"Bs. {_fmt_ve(tramo_bs)} (US$ {_fmt_ve(tramo_bs_en_usd)})"),
            (f"Porción {inst_div}:", f"US$ {_fmt_ve(tramo_div)} (Bs. {_fmt_ve(rem_bs_mix)})"),
        ]
    else:
        resumen_lineas = [
            ("Total en Bolívares:", f"Bs. {_fmt_ve(total_bs)}"),
            ("Equivalente en Dólares:", f"US$ {_fmt_ve(total_div)}"),
        ]

    return {
        "modo": modo,
        "inst_bs": inst_bs,
        "inst_div": inst_div,
        "etiqueta": etiqueta,
        "etiqueta_corta": etiqueta_corta,
        "tramo_bs": tramo_bs,
        "tramo_div": tramo_div,
        "total_bs": total_bs,
        "total_div": total_div,
        "pagado_bs": pagado_bs,
        "pagado_div": pagado_div,
        "saldo_bs": saldo_bs,
        "saldo_div": saldo_div,
        "resumen_lineas": resumen_lineas,
        "obs_limpia": obs_limpia,
    }


# =============================================================================
# DECODIFICADOR DE IMÁGENES PURO PYTHON (JPEG + PNG) PARA PDF 1.4
# =============================================================================
def _parse_jpeg(data: bytes) -> dict[str, Any] | None:
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        return None
    i = 2
    n = len(data)
    while i + 4 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        i += 2
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        seg_len = struct.unpack(">H", data[i : i + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 3 : i + 7])
            comps = data[i + 7] if i + 7 < n else 3
            if comps not in (1, 3):
                return None
            return {
                "filter": "/DCTDecode",
                "color_space": "/DeviceGray" if comps == 1 else "/DeviceRGB",
                "width": int(w),
                "height": int(h),
                "data": data,
            }
        i += seg_len
    return None


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _parse_png_to_rgb(data: bytes) -> dict[str, Any] | None:
    """Decodifica PNG (RGB, RGBA, Grayscale, Grayscale+Alpha, 8-bit, no entrelazado) a RGB sobre fondo blanco."""
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    w = h = bit_depth = color_type = interlace = 0
    idat_parts: list[bytes] = []
    palette: bytes | None = None
    trns: bytes | None = None

    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR" and len(chunk) >= 13:
            w, h, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", chunk[:13])
            if comp != 0 or filt != 0 or interlace != 0 or bit_depth != 8:
                return None
        elif ctype == b"PLTE":
            palette = chunk
        elif ctype == b"tRNS":
            trns = chunk
        elif ctype == b"IDAT":
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break

    if w <= 0 or h <= 0 or w > 4096 or h > 4096 or not idat_parts:
        return None

    bpp_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    if color_type not in bpp_map:
        return None
    bpp = bpp_map[color_type]

    try:
        raw = zlib.decompress(b"".join(idat_parts))
    except Exception:
        return None

    stride = w * bpp
    if len(raw) < h * (stride + 1):
        return None

    prev = bytearray(stride)
    rgb_out = bytearray(w * h * 3)
    out_idx = 0

    for row in range(h):
        base = row * (stride + 1)
        ftype = raw[base]
        scan = bytearray(raw[base + 1 : base + 1 + stride])

        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                scan[i] = (scan[i] + scan[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                scan[i] = (scan[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = scan[i - bpp] if i >= bpp else 0
                scan[i] = (scan[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                left = scan[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                scan[i] = (scan[i] + _paeth(left, up, up_left)) & 0xFF
        elif ftype != 0:
            return None

        prev = scan

        # Convertir scanline a RGB compuesto sobre fondo blanco
        if color_type == 2:  # RGB
            rgb_out[out_idx : out_idx + w * 3] = scan
            out_idx += w * 3
        elif color_type == 6:  # RGBA
            for x in range(0, stride, 4):
                r, g, b, a = scan[x], scan[x + 1], scan[x + 2], scan[x + 3]
                if a == 255:
                    rgb_out[out_idx] = r
                    rgb_out[out_idx + 1] = g
                    rgb_out[out_idx + 2] = b
                elif a == 0:
                    rgb_out[out_idx] = 255
                    rgb_out[out_idx + 1] = 255
                    rgb_out[out_idx + 2] = 255
                else:
                    inv = 255 - a
                    rgb_out[out_idx] = (r * a + 255 * inv) // 255
                    rgb_out[out_idx + 1] = (g * a + 255 * inv) // 255
                    rgb_out[out_idx + 2] = (b * a + 255 * inv) // 255
                out_idx += 3
        elif color_type == 0:  # Grayscale
            for x in range(stride):
                v = scan[x]
                rgb_out[out_idx] = v
                rgb_out[out_idx + 1] = v
                rgb_out[out_idx + 2] = v
                out_idx += 3
        elif color_type == 4:  # Grayscale + Alpha
            for x in range(0, stride, 2):
                v, a = scan[x], scan[x + 1]
                c = (v * a + 255 * (255 - a)) // 255
                rgb_out[out_idx] = c
                rgb_out[out_idx + 1] = c
                rgb_out[out_idx + 2] = c
                out_idx += 3
        elif color_type == 3:  # Indexed palette
            if not palette:
                return None
            for x in range(stride):
                idx = scan[x]
                pi = idx * 3
                r, g, b = (palette[pi], palette[pi + 1], palette[pi + 2]) if pi + 2 < len(palette) else (255, 255, 255)
                a = trns[idx] if (trns is not None and idx < len(trns)) else 255
                inv = 255 - a
                rgb_out[out_idx] = (r * a + 255 * inv) // 255
                rgb_out[out_idx + 1] = (g * a + 255 * inv) // 255
                rgb_out[out_idx + 2] = (b * a + 255 * inv) // 255
                out_idx += 3

    return {
        "filter": "/FlateDecode",
        "color_space": "/DeviceRGB",
        "width": int(w),
        "height": int(h),
        "data": zlib.compress(bytes(rgb_out), level=6),
    }


def _decodificar_imagen_pdf(raw_bytes: bytes | None) -> dict[str, Any] | None:
    if not raw_bytes:
        return None
    img = _parse_jpeg(raw_bytes)
    if img is not None:
        return img
    return _parse_png_to_rgb(raw_bytes)


def _iniciales_negocio(nombre: str) -> str:
    palabras = [p for p in re.findall(r"[A-Za-zÁÉÍÓÚÑáéíóúñ0-9]+", nombre or "") if p.upper() not in ("CA", "C", "A", "SA", "S", "RL", "DE", "LA", "EL", "LOS", "LAS")]
    if len(palabras) >= 2:
        return (palabras[0][0] + palabras[1][0]).upper()
    if palabras:
        return palabras[0][:2].upper()
    return "NE"


# =============================================================================
# PRIMITIVAS DE DIBUJO PDF 1.4
# =============================================================================
def _pdf_escape(texto: str) -> str:
    s = str(texto or "")
    s = (
        s.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2192", "->")
        .replace("\u2022", "-")
        .replace("\u00a0", " ")
    )
    raw = s.encode("cp1252", errors="replace")
    out: list[str] = []
    for b in raw:
        if b == 0x28:
            out.append(r"\(")
        elif b == 0x29:
            out.append(r"\)")
        elif b == 0x5C:
            out.append(r"\\")
        elif 32 <= b <= 126:
            out.append(chr(b))
        else:
            out.append(f"\\{b:03o}")
    return "".join(out)


def _approx_width(texto: str, size: float, bold: bool = False) -> float:
    table = _HELV_B_W if bold else _HELV_W
    default_w = 611 if bold else 556
    s = (
        str(texto or "")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2192", "->")
        .replace("\u2022", "-")
        .replace("\u00a0", " ")
    )
    return sum(table.get(ch, default_w) for ch in s) * (size / 1000.0)


def _wrap_text(texto: str, max_w: float, size: float, bold: bool = False) -> list[str]:
    s = re.sub(r"\s+", " ", str(texto or "").strip())
    if not s:
        return [""]
    words = s.split(" ")
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if _approx_width(cand, size, bold) <= max_w:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            if _approx_width(w, size, bold) > max_w:
                chunk = ""
                for ch in w:
                    if _approx_width(chunk + ch, size, bold) <= max_w:
                        chunk += ch
                    else:
                        if chunk:
                            lines.append(chunk)
                        chunk = ch
                cur = chunk
            else:
                cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


class _PageCanvas:
    def __init__(self) -> None:
        self.ops: list[str] = []

    def _y(self, y_top: float) -> float:
        return PAGE_H - y_top

    def rect(
        self,
        x: float,
        y_top: float,
        w: float,
        h: float,
        *,
        fill: tuple[float, float, float] | None = None,
        stroke: tuple[float, float, float] | None = None,
        lw: float = 0.6,
    ) -> None:
        y_pdf = PAGE_H - y_top - h
        cmds = ["q"]
        if fill is not None:
            cmds.append(f"{fill[0]:.3f} {fill[1]:.3f} {fill[2]:.3f} rg")
        if stroke is not None:
            cmds.append(f"{lw:.2f} w {stroke[0]:.3f} {stroke[1]:.3f} {stroke[2]:.3f} RG")
        cmds.append(f"{x:.2f} {y_pdf:.2f} {w:.2f} {h:.2f} re")
        if fill is not None and stroke is not None:
            cmds.append("B")
        elif fill is not None:
            cmds.append("f")
        elif stroke is not None:
            cmds.append("S")
        cmds.append("Q")
        self.ops.append(" ".join(cmds))

    def line(
        self,
        x1: float,
        y1_top: float,
        x2: float,
        y2_top: float,
        *,
        color: tuple[float, float, float] = C_BORDER,
        lw: float = 0.6,
    ) -> None:
        self.ops.append(
            f"q {lw:.2f} w {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} RG "
            f"{x1:.2f} {self._y(y1_top):.2f} m {x2:.2f} {self._y(y2_top):.2f} l S Q"
        )

    def text(
        self,
        x: float,
        y_top: float,
        texto: str,
        *,
        size: float = 9.0,
        bold: bool = False,
        color: tuple[float, float, float] = C_DARK,
        align: str = "left",
        max_w: float | None = None,
    ) -> None:
        s = str(texto or "")
        if max_w is not None and _approx_width(s, size, bold) > max_w:
            while len(s) > 3 and _approx_width(s + "...", size, bold) > max_w:
                s = s[:-1]
            s = s.rstrip() + "..."
        w_est = _approx_width(s, size, bold)
        if align == "right":
            x_draw = x - w_est
        elif align == "center":
            x_draw = x - (w_est / 2.0)
        else:
            x_draw = x
        y_base = self._y(y_top + size * 0.82)
        font_tag = "/F2" if bold else "/F1"
        esc = _pdf_escape(s)
        self.ops.append(
            f"q {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg "
            f"BT {font_tag} {size:.2f} Tf 1 0 0 1 {x_draw:.2f} {y_base:.2f} Tm ({esc}) Tj ET Q"
        )

    def image_logo(self, x: float, y_top: float, w: float, h: float) -> None:
        y_pdf = PAGE_H - y_top - h
        self.ops.append(f"q {w:.2f} 0 0 {h:.2f} {x:.2f} {y_pdf:.2f} cm /Im1 Do Q")

    def stream_bytes(self) -> bytes:
        return "\n".join(self.ops).encode("latin1")


def _compilar_pdf(pages: list[_PageCanvas], logo_img: dict[str, Any] | None) -> bytes:
    objs: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    add_obj(b"")  # 1: Catalog
    add_obj(b"")  # 2: Pages

    f1_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    f2_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")

    im_id: int | None = None
    if logo_img is not None:
        raw_img: bytes = logo_img["data"]
        im_header = (
            f"<< /Type /XObject /Subtype /Image /Width {logo_img['width']} /Height {logo_img['height']} "
            f"/ColorSpace {logo_img['color_space']} /BitsPerComponent 8 /Filter {logo_img['filter']} "
            f"/Length {len(raw_img)} >>\nstream\n"
        ).encode("ascii")
        im_id = add_obj(im_header + raw_img + b"\nendstream")

    page_ids: list[int] = []
    xobj_res = f" /XObject << /Im1 {im_id} 0 R >>" if im_id is not None else ""
    resources = f"<< /Font << /F1 {f1_id} 0 R /F2 {f2_id} 0 R >>{xobj_res} >>"

    for p in pages:
        raw = p.stream_bytes()
        comp = zlib.compress(raw, level=6)
        c_header = f"<< /Filter /FlateDecode /Length {len(comp)} >>\nstream\n".encode("ascii")
        content_id = add_obj(c_header + comp + b"\nendstream")
        page_body = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W:.0f} {PAGE_H:.0f}] "
            f"/Resources {resources} /Contents {content_id} 0 R >>"
        ).encode("ascii")
        page_ids.append(add_obj(page_body))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for idx, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def generar_pdf_nota_entrega(
    doc: dict[str, Any],
    *,
    logo_empresa_bytes: bytes | None = None,
) -> tuple[bytes, str]:
    """Genera los bytes PDF y el nombre sugerido para una Nota de Entrega operativa.

    Usa el logo propio del negocio del usuario (`logo_empresa_bytes`) si existe; de lo
    contrario muestra un emblema corporativo limpio con las iniciales del comercio.
    """
    logo_img = _decodificar_imagen_pdf(logo_empresa_bytes)

    numero_doc = str(doc.get("numero_documento") or "BORRADOR").strip()
    num_safe = re.sub(r"[^A-Za-z0-9_-]+", "_", numero_doc).strip("_") or "SIN_NUMERO"
    filename = f"Nota_Entrega_{num_safe}.pdf"

    emisor_nom = str(doc.get("emisor_razon_social_snapshot") or "Comercio").strip()
    emisor_rif = str(doc.get("emisor_rif_snapshot") or "N/A").strip()
    emisor_dir = str(doc.get("emisor_direccion_snapshot") or "Domicilio no especificado").strip()
    emisor_tel = str(doc.get("emisor_telefono_snapshot") or "").strip()

    cli_nom = str(doc.get("cliente_razon_social_snapshot") or "Cliente").strip()
    cli_rif = str(doc.get("cliente_rif_snapshot") or "N/A").strip()
    cli_dir = str(doc.get("cliente_direccion_snapshot") or "Domicilio no especificado").strip()

    fecha_em = _fmt_fecha(doc.get("emitido_en") or doc.get("creado_en"))
    estado_cobro = str(doc.get("estado_cobro") or "PENDIENTE").upper()
    moneda_base = str(doc.get("moneda_base") or "USD").upper()
    fuente_tasa = str(doc.get("fuente_tasa_snapshot") or "BCV_USD").upper()
    divisa_ref = "EUR" if ("EUR" in fuente_tasa or moneda_base == "EUR") else "USD"
    tasa_val = _fmt_ve(doc.get("tasa_cambio_snapshot") or 0)
    fecha_tasa = str(doc.get("fecha_tasa_snapshot") or "N/A")

    info_pago = extraer_pago_y_obs_ne(doc)
    observaciones = info_pago["obs_limpia"]

    facturada_tfhka = bool(doc.get("facturada_tfhka"))
    fac_num = doc.get("factura_tfhka_numero")
    fac_ctrl = str(doc.get("factura_tfhka_control") or "").strip()

    pages: list[_PageCanvas] = []

    def nueva_pagina(primera: bool = False) -> tuple[_PageCanvas, float]:
        cv = _PageCanvas()
        pages.append(cv)
        cv.rect(0, 0, PAGE_W, 8, fill=C_DARK)
        cv.rect(0, 8, PAGE_W, 3, fill=C_CYAN)

        if not primera:
            cv.text(MARGIN_L, 24, f"NOTA DE ENTREGA N° {numero_doc} (Continuación)", size=10, bold=True, color=C_DARK)
            cv.text(PAGE_W - MARGIN_R, 25, emisor_nom, size=8.5, color=C_MUTED, align="right")
            cv.line(MARGIN_L, 40, PAGE_W - MARGIN_R, 40, color=C_BORDER)
            return cv, 50.0

        y = 24.0
        # Bloque Izquierdo: Logo propio de la empresa (o emblema de iniciales del comercio)
        box_logo = 56.0
        if logo_img is not None:
            iw, ih = float(logo_img["width"] or 1), float(logo_img["height"] or 1)
            scale = min(box_logo / iw, box_logo / ih)
            lw_draw = iw * scale
            lh_draw = ih * scale
            lx = MARGIN_L + (box_logo - lw_draw) / 2.0
            ly = y + (box_logo - lh_draw) / 2.0
            cv.image_logo(lx, ly, lw_draw, lh_draw)
        else:
            # Emblema corporativo limpio con iniciales del comercio del usuario
            cv.rect(MARGIN_L, y, box_logo, box_logo, fill=C_DARK, stroke=C_CYAN, lw=1.2)
            cv.text(
                MARGIN_L + box_logo / 2.0,
                y + 18.0,
                _iniciales_negocio(emisor_nom),
                size=18.0,
                bold=True,
                color=C_CYAN,
                align="center",
            )

        x_emisor = MARGIN_L + box_logo + 14.0
        emisor_max_w = 240.0
        cv.text(x_emisor, y + 2, "EMISOR", size=7.5, bold=True, color=C_CYAN)
        em_lines = _wrap_text(emisor_nom, emisor_max_w, 11.5, bold=True)[:2]
        ye = y + 14
        for ln in em_lines:
            cv.text(x_emisor, ye, ln, size=11.5, bold=True, color=C_DARK)
            ye += 13.5
        cv.text(x_emisor, ye, f"RIF: {emisor_rif}", size=8.5, bold=True, color=C_DARK_SOFT)
        ye += 11.5
        dir_lines = _wrap_text(emisor_dir, emisor_max_w, 7.8)[:2]
        for ln in dir_lines:
            cv.text(x_emisor, ye, ln, size=7.8, color=C_MUTED)
            ye += 10.0

        # Bloque Derecho: Tarjeta NOTA DE ENTREGA
        box_w = 205.0
        box_x = PAGE_W - MARGIN_R - box_w
        box_h = 74.0
        cv.rect(box_x, y, box_w, box_h, fill=C_CARD_BG, stroke=C_BORDER, lw=0.8)
        cv.rect(box_x, y, box_w, 20, fill=C_DARK)
        cv.text(box_x + box_w / 2, y + 5.5, "NOTA DE ENTREGA", size=9.5, bold=True, color=C_WHITE, align="center")
        cv.text(box_x + 10, y + 25, f"N° {numero_doc}", size=11, bold=True, color=C_CYAN)
        cv.text(box_x + 10, y + 40, f"Emisión: {fecha_em}", size=8.0, color=C_DARK_SOFT)
        estado_lbl = (
            f"Facturada -> FAC #{fac_num}" if (facturada_tfhka and fac_num) else f"Cobranza: {estado_cobro.replace('_', ' ')}"
        )
        cv.text(
            box_x + 10,
            y + 53,
            estado_lbl,
            size=8.0,
            bold=True,
            color=C_CYAN if facturada_tfhka else (C_GREEN if estado_cobro == "PAGADO" else C_AMBER),
        )

        y_next = max(ye + 6, y + box_h + 10)

        # Banner operativo legal
        if facturada_tfhka:
            ctrl_s = f" · N° Control TFHKA: {fac_ctrl}" if fac_ctrl else ""
            cv.rect(MARGIN_L, y_next, CONTENT_W, 24, fill=C_CYAN_BG, stroke=C_CYAN, lw=0.7)
            cv.text(
                MARGIN_L + 10,
                y_next + 7.5,
                f"DOCUMENTO FACTURADO -> Asociado a Factura Digital TFHKA #{fac_num or ''}{ctrl_s}",
                size=8.2,
                bold=True,
                color=C_DARK,
                max_w=CONTENT_W - 20,
            )
        else:
            cv.rect(MARGIN_L, y_next, CONTENT_W, 24, fill=C_AMBER_BG, stroke=C_AMBER_BD, lw=0.7)
            cv.text(
                MARGIN_L + 10,
                y_next + 7.5,
                "DOCUMENTO OPERATIVO DE DESPACHO — SIN DERECHO A CRÉDITO FISCAL (Art. 13 Prov. SNAT/2011/00071)",
                size=7.8,
                bold=True,
                color=C_AMBER,
                max_w=CONTENT_W - 20,
            )
        y_next += 32.0

        # Tarjeta Cliente / Adquirente
        cli_dir_lines = _wrap_text(f"Domicilio: {cli_dir}", CONTENT_W - 20, 8.2)[:2]
        cli_h = 44.0 + (len(cli_dir_lines) - 1) * 10.5
        cv.rect(MARGIN_L, y_next, CONTENT_W, cli_h, fill=C_CARD_BG, stroke=C_BORDER, lw=0.7)
        cv.text(MARGIN_L + 10, y_next + 7, "ADQUIRENTE / CLIENTE", size=7.5, bold=True, color=C_MUTED)
        cv.text(MARGIN_L + 10, y_next + 18, cli_nom, size=10.0, bold=True, color=C_DARK, max_w=340)
        cv.text(PAGE_W - MARGIN_R - 10, y_next + 18.5, f"RIF / C.I.: {cli_rif}", size=8.8, bold=True, color=C_DARK_SOFT, align="right")
        yd = y_next + 31.5
        for ln in cli_dir_lines:
            cv.text(MARGIN_L + 10, yd, ln, size=8.2, color=C_MUTED)
            yd += 10.5

        return cv, y_next + cli_h + 12.0

    def dibujar_encabezado_tabla(cv: _PageCanvas, y: float) -> float:
        cv.rect(MARGIN_L, y, CONTENT_W, 21, fill=C_DARK)
        cv.text(MARGIN_L + 8, y + 6.5, "#", size=8.0, bold=True, color=C_WHITE)
        cv.text(MARGIN_L + 28, y + 6.5, "DESCRIPCIÓN DE BIENES / SERVICIOS", size=8.0, bold=True, color=C_WHITE)
        cv.text(MARGIN_L + 310, y + 6.5, "CANT.", size=8.0, bold=True, color=C_WHITE, align="right")
        cv.text(MARGIN_L + 392, y + 6.5, "P. UNIT (Bs.)", size=8.0, bold=True, color=C_WHITE, align="right")
        cv.text(MARGIN_L + 432, y + 6.5, "IVA", size=8.0, bold=True, color=C_WHITE, align="center")
        cv.text(PAGE_W - MARGIN_R - 8, y + 6.5, "SUBTOTAL (Bs.)", size=8.0, bold=True, color=C_WHITE, align="right")
        return y + 21.0

    cv, y = nueva_pagina(primera=True)
    y = dibujar_encabezado_tabla(cv, y)

    marca_iva_map = {
        "EXENTO": "E (0%)",
        "PERCIBIDO": "P (0%)",
        "REDUCIDA": "R (8%)",
        "GENERAL": "G (16%)",
        "ADICIONAL": "A (31%)",
    }
    items = doc.get("items") or []
    if not items:
        cv.rect(MARGIN_L, y, CONTENT_W, 22, stroke=C_BORDER, lw=0.5)
        cv.text(MARGIN_L + 10, y + 7, "Sin ítems registrados.", size=8.5, color=C_MUTED)
        y += 22.0
    else:
        for idx, it in enumerate(items, start=1):
            desc = str(it.get("descripcion_snapshot") or "Artículo").strip()
            unid = str(it.get("unidad_medida") or "UND").strip()
            cant_s = f"{_fmt_cant(it.get('cantidad'))} {unid}"
            pu_s = _fmt_ve(it.get("precio_unitario_bs"))
            sub_s = _fmt_ve(it.get("subtotal_neto_bs"))
            t_iva = str(it.get("tipo_iva") or "GENERAL").upper()
            iva_lbl = marca_iva_map.get(t_iva, "G (16%)")

            desc_lines = _wrap_text(desc, 212.0, 8.3, bold=True)
            row_h = max(20.0, 9.0 + len(desc_lines) * 10.5)

            if y + row_h > PAGE_H - 95.0:
                cv, y = nueva_pagina(primera=False)
                y = dibujar_encabezado_tabla(cv, y)

            fill_row = C_ROW_ALT if idx % 2 == 0 else C_WHITE
            cv.rect(MARGIN_L, y, CONTENT_W, row_h, fill=fill_row, stroke=C_BORDER, lw=0.4)
            cv.text(MARGIN_L + 8, y + 6, str(idx), size=8.2, color=C_MUTED)
            yl = y + 6
            for dln in desc_lines:
                cv.text(MARGIN_L + 28, yl, dln, size=8.3, bold=(yl == y + 6), color=C_DARK)
                yl += 10.5
            cv.text(MARGIN_L + 310, y + 6, cant_s, size=8.2, color=C_DARK_SOFT, align="right")
            cv.text(MARGIN_L + 392, y + 6, pu_s, size=8.2, color=C_DARK_SOFT, align="right")
            cv.text(MARGIN_L + 432, y + 6, iva_lbl, size=7.8, bold=True, color=C_MUTED, align="center")
            cv.text(PAGE_W - MARGIN_R - 8, y + 6, sub_s, size=8.4, bold=True, color=C_DARK, align="right")
            y += row_h

    # Calcular filas de totales antes de decidir salto de página
    exento = _to_dec(doc.get("subtotal_exento_bs"))
    desc_tot = _to_dec(doc.get("descuento_total_bs"))
    base_gen = _to_dec(doc.get("base_imponible_general_bs"))
    base_red = _to_dec(doc.get("base_imponible_reducida_bs"))
    base_adi = _to_dec(doc.get("base_imponible_adicional_bs"))
    iva_gen = _to_dec(doc.get("monto_iva_general_bs"))
    iva_red = _to_dec(doc.get("monto_iva_reducido_bs"))
    iva_adi = _to_dec(doc.get("monto_iva_adicional_bs"))
    monto_igtf = _to_dec(doc.get("monto_igtf_bs"))

    total_bs = info_pago["total_bs"]
    total_div = info_pago["total_div"]
    pagado_bs = info_pago["pagado_bs"]
    pagado_div = info_pago["pagado_div"]
    saldo_bs = info_pago["saldo_bs"]
    saldo_div = info_pago["saldo_div"]

    filas_tot: list[tuple[str, str, tuple[float, float, float]]] = [
        ("Monto Exento / Exonerado:", f"Bs. {_fmt_ve(exento)}", C_DARK_SOFT),
    ]
    if desc_tot > Decimal("0"):
        filas_tot.append(("Descuentos:", f"-Bs. {_fmt_ve(desc_tot)}", C_AMBER))
    if base_gen > Decimal("0") or (base_red == Decimal("0") and base_adi == Decimal("0")):
        filas_tot.append(("Base Imponible IVA (16%):", f"Bs. {_fmt_ve(base_gen)}", C_DARK_SOFT))
        filas_tot.append(("IVA Alícuota General (16%):", f"Bs. {_fmt_ve(iva_gen)}", C_DARK_SOFT))
    if base_red > Decimal("0"):
        filas_tot.append(("Base Imponible IVA (8%):", f"Bs. {_fmt_ve(base_red)}", C_DARK_SOFT))
        filas_tot.append(("IVA Alícuota Reducida (8%):", f"Bs. {_fmt_ve(iva_red)}", C_DARK_SOFT))
    if base_adi > Decimal("0"):
        filas_tot.append(("Base Imponible IVA (31%):", f"Bs. {_fmt_ve(base_adi)}", C_DARK_SOFT))
        filas_tot.append(("IVA Alícuota Adicional (31%):", f"Bs. {_fmt_ve(iva_adi)}", C_DARK_SOFT))
    if doc.get("aplica_igtf") or monto_igtf > Decimal("0"):
        aliq_i = _fmt_ve(doc.get("alicuota_igtf_snapshot") or 3)
        filas_tot.append((f"IGTF ({aliq_i}%):", f"Bs. {_fmt_ve(monto_igtf)}", C_AMBER))

    obs_lines = _wrap_text(f"Obs: {observaciones}", 232.0, 7.6)[:2] if observaciones else []
    left_needed = 116.0 + len(info_pago["resumen_lineas"]) * 12.5 + len(obs_lines) * 9.5
    right_needed = len(filas_tot) * 14.0 + 58.0
    bloque_resumen_h = max(142.0, left_needed, right_needed)
    bloque_firmas_h = 74.0

    if y + 14.0 + bloque_resumen_h + bloque_firmas_h > PAGE_H - 46.0:
        cv, y = nueva_pagina(primera=False)
    else:
        y += 14.0

    left_w = 258.0
    right_w = CONTENT_W - left_w - 14.0
    right_x = MARGIN_L + left_w + 14.0

    # Bloque Izquierdo: Forma de Pago (Bs. + US$), Referencia BCV, Cobranza (Bs. + US$)
    cv.rect(MARGIN_L, y, left_w, bloque_resumen_h, fill=C_CARD_BG, stroke=C_BORDER, lw=0.7)
    yl = y + 9
    cv.text(MARGIN_L + 10, yl, "FORMA DE PAGO Y EQUIVALENTES", size=7.5, bold=True, color=C_CYAN)
    yl += 12.5
    modo_p = info_pago["modo"]
    col_modo = (
        C_GREEN if modo_p == "BOLIVARES"
        else (C_AMBER if modo_p in ("DIVISA_EFECTIVO", "MIXTO") else C_CYAN)
    )
    cv.text(MARGIN_L + 10, yl, info_pago["etiqueta"], size=8.4, bold=True, color=col_modo, max_w=left_w - 20)
    yl += 13.0
    for lbl_p, val_p in info_pago["resumen_lineas"]:
        cv.text(MARGIN_L + 10, yl, lbl_p, size=7.8, color=C_MUTED)
        cv.text(MARGIN_L + left_w - 10, yl, val_p, size=7.9, bold=True, color=C_DARK, align="right")
        yl += 11.8

    yl += 2.5
    cv.line(MARGIN_L + 10, yl, MARGIN_L + left_w - 10, yl, color=C_BORDER)
    yl += 6.5
    cv.text(MARGIN_L + 10, yl, f"Tasa BCV ({divisa_ref} · {fecha_tasa}):", size=7.8, color=C_MUTED)
    cv.text(MARGIN_L + left_w - 10, yl, f"Bs. {tasa_val}", size=8.0, bold=True, color=C_DARK, align="right")
    yl += 12.0
    cv.text(MARGIN_L + 10, yl, "Monto Pagado:", size=7.8, color=C_MUTED)
    cv.text(
        MARGIN_L + left_w - 10,
        yl,
        f"Bs. {_fmt_ve(pagado_bs)} (US$ {_fmt_ve(pagado_div)})",
        size=7.9,
        bold=True,
        color=C_GREEN,
        align="right",
    )
    yl += 12.0
    cv.text(MARGIN_L + 10, yl, "Saldo Pendiente:", size=7.8, bold=True, color=C_DARK)
    cv.text(
        MARGIN_L + left_w - 10,
        yl,
        f"Bs. {_fmt_ve(saldo_bs)} (US$ {_fmt_ve(saldo_div)})",
        size=8.0,
        bold=True,
        color=C_AMBER if saldo_bs > Decimal("0") else C_GREEN,
        align="right",
    )
    if obs_lines:
        yl += 13.0
        for oln in obs_lines:
            cv.text(MARGIN_L + 10, yl, oln, size=7.4, color=C_MUTED)
            yl += 9.5

    # Bloque Derecho: Resumen de Totales
    cv.rect(right_x, y, right_w, bloque_resumen_h, fill=C_WHITE, stroke=C_BORDER, lw=0.8)
    yr = y + 9
    for lbl, val_s, col in filas_tot:
        cv.text(right_x + 10, yr, lbl, size=8.2, color=C_MUTED)
        cv.text(right_x + right_w - 10, yr, val_s, size=8.3, bold=True, color=col, align="right")
        yr += 14.0

    # Caja destacada de TOTAL A PAGAR (Bs. + US$)
    tot_y = y + bloque_resumen_h - 44.0
    cv.rect(right_x, tot_y, right_w, 44.0, fill=C_DARK)
    cv.text(right_x + 10, tot_y + 7, "TOTAL A PAGAR (Bs.)", size=7.5, bold=True, color=C_CYAN)
    cv.text(
        right_x + right_w - 10,
        tot_y + 6,
        f"Bs. {_fmt_ve(total_bs)}",
        size=12.0,
        bold=True,
        color=C_WHITE,
        align="right",
    )
    cv.text(right_x + 10, tot_y + 26, f"Equivalente ({divisa_ref} BCV):", size=7.8, color=(0.75, 0.82, 0.90))
    cv.text(
        right_x + right_w - 10,
        tot_y + 25,
        f"US$ {_fmt_ve(total_div)}",
        size=9.5,
        bold=True,
        color=C_CYAN,
        align="right",
    )

    # Constancia 100% Digital de Despacho (sin requerir impresión ni firma física)
    y_const = y + bloque_resumen_h + 14.0
    const_h = 44.0
    cv.rect(MARGIN_L, y_const, CONTENT_W, const_h, fill=C_CARD_BG, stroke=C_BORDER, lw=0.7)
    cv.rect(MARGIN_L, y_const, 4.0, const_h, fill=C_CYAN)
    cv.text(
        MARGIN_L + 14,
        y_const + 8,
        "CONSTANCIA DIGITAL DE DESPACHO (100% SIN PAPEL)",
        size=7.6,
        bold=True,
        color=C_CYAN,
    )
    tel_txt = f" · Contacto: {emisor_tel}" if emisor_tel else ""
    cv.text(
        MARGIN_L + 14,
        y_const + 20,
        f"Comprobante digital emitido por {emisor_nom} ({emisor_rif}) el {fecha_em}{tel_txt}.",
        size=7.8,
        color=C_DARK_SOFT,
        max_w=CONTENT_W - 26,
    )
    cv.text(
        MARGIN_L + 14,
        y_const + 31,
        "No requiere impresión ni firma manuscrita. Para conformidad o soporte, responda directamente por WhatsApp o correo al emisor.",
        size=7.3,
        color=C_MUTED,
        max_w=CONTENT_W - 26,
    )

    # Pies de página numerados (Adia solo de forma discreta)
    total_pags = len(pages)
    for idx_p, p in enumerate(pages, start=1):
        p.line(MARGIN_L, PAGE_H - 36, PAGE_W - MARGIN_R, PAGE_H - 36, color=C_BORDER, lw=0.5)
        p.text(
            MARGIN_L,
            PAGE_H - 29,
            "Emitido con Adia · Documento operativo de entrega (Sin crédito fiscal)",
            size=7.4,
            color=C_MUTED,
        )
        p.text(
            PAGE_W - MARGIN_R,
            PAGE_H - 29,
            f"Página {idx_p} de {total_pags}",
            size=7.4,
            color=C_MUTED,
            align="right",
        )

    return _compilar_pdf(pages, logo_img), filename
