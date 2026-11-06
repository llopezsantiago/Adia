# src/services/bank_adapters/base_adapter.py
from abc import ABC, abstractmethod
from datetime import datetime
import re


class BaseBankAdapter(ABC):
  """Interfaz base abstracta para adaptadores de extractos bancarios."""

  @abstractmethod
  def puede_procesar(self, filas: list[list[str]], texto_completo: str) -> bool:
    """Determina si este adaptador reconoce el formato o institución bancaria del archivo."""
    pass

  @abstractmethod
  def parsear(self, filas: list[list[str]]) -> tuple[list[dict], float | None]:
    """Extrae movimientos normalizados y el saldo final certificado (si está disponible).

    Retorna:
        - Lista de diccionarios con las claves normalizadas.
        - Saldo final disponible certificado (o None si no se encontró).
    """
    pass

  @staticmethod
  def limpiar_monto_estandar(valor) -> float:
    """Normaliza cadenas de texto numéricas con comas o puntos a float."""
    if valor is None:
      return 0.0
    if isinstance(valor, (int, float)):
      return float(valor)
    s = str(valor).strip()
    for token in ["Bs.", "Bs", "VEF", "VES", "USD", "$"]:
      s = s.replace(token, "")
    s = s.strip()

    es_negativo = False
    if s.startswith("(") and s.endswith(")"):
      es_negativo = True
      s = s[1:-1].strip()
    elif s.endswith("-"):
      es_negativo = True
      s = s[:-1].strip()
    elif s.startswith("-"):
      es_negativo = True
      s = s[1:].strip()

    if "." in s and "," in s:
      if s.rfind(",") > s.rfind("."):
        # Formato venezolano/europeo: 1.250,50 -> 1250.50
        s = s.replace(".", "").replace(",", ".")
      else:
        # Formato americano: 1,250.50 -> 1250.50
        s = s.replace(",", "")
    elif "," in s:
      s = s.replace(",", ".")

    s = re.sub(r"[^\d.]", "", s)
    try:
      num = float(s)
      return -num if es_negativo else num
    except ValueError:
      return 0.0

  @staticmethod
  def normalizar_fecha_iso(fecha_str) -> str:
    """Convierte de forma estricta fechas bancarias a formato ISO 'YYYY-MM-DD'."""
    if isinstance(fecha_str, datetime):
      return fecha_str.strftime("%Y-%m-%d")
    s = str(fecha_str or "").strip()
    if not s:
      return datetime.now().strftime("%Y-%m-%d")

    # Formato DD/MM/YYYY o DD-MM-YYYY
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", s)
    if m:
      d, m_val, y = m.groups()
      if len(y) == 2:
        y = f"20{y}"
      return f"{y}-{int(m_val):02d}-{int(d):02d}"

    # Formato YYYY-MM-DD o YYYY/MM/DD
    m_iso = re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})", s)
    if m_iso:
      y, m_val, d = m_iso.groups()
      return f"{y}-{int(m_val):02d}-{int(d):02d}"

    return datetime.now().strftime("%Y-%m-%d")

  @staticmethod
  def extraer_sufijo(referencia: str, longitud: int = 6) -> str:
    """Extrae los últimos dígitos de la referencia para conciliación por sufijo."""
    digitos = re.sub(r"\D", "", str(referencia or ""))
    return digitos[-longitud:] if len(digitos) >= longitud else digitos

  @staticmethod
  def sanitizar_referencia(
      ref_raw: str,
      descripcion: str = "",
      fallback_prefix: str = "MOV",
      fallback_idx: int = 0,
  ) -> str:
    """Normaliza y extrae la referencia bancaria limpia.

    Resuelve artefactos de exportación en Excel (como .0 en flotantes)
    y busca referencias embebidas en la descripción si la columna está vacía o en cero.
    """
    desc_str = str(descripcion or "")
    desc_lower = desc_str.lower()

    # 1. Si la descripción contiene una etiqueta explícita 'ref:' o 'referencia:', priorizarla
    match_ref = re.search(r"(?:ref|referencia)[:\s-]*(\d+)", desc_lower)
    if match_ref:
      return match_ref.group(1)

    # 2. Analizar el valor de la columna de referencia
    s_ref = str(ref_raw or "").strip()
    if s_ref.endswith(".0"):
      s_ref = s_ref[:-2]
    elif re.match(r"^\d+\.0+$", s_ref):
      s_ref = s_ref.split(".")[0]

    ref_digits = re.sub(r"\D", "", s_ref)
    if ref_digits and set(ref_digits) != {"0"} and s_ref not in ["-", "N/A", "000000000000000"]:
      return ref_digits

    # 3. Si la columna estaba vacía o en cero, buscar números de 6 a 16 dígitos en la descripción
    match_num = re.search(r"\b\d{6,16}\b", desc_str)
    if match_num:
      return match_num.group(0)

    # 4. Fallback sintético no colisionante
    return f"{fallback_prefix}-{fallback_idx}"
