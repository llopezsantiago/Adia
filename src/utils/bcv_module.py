# src/utils/bcv_module.py
from datetime import datetime
import re
import warnings
import requests
import urllib3
from src.database.database import guardar_configuracion, obtener_configuracion

_cache_tasa_bcv = {
    "tasa_usd": 0.0,
    "tasa_eur": 0.0,
    "fecha": "",
}


def _cargar_tasas_desde_db() -> tuple[float, float, str]:
  """Recupera la última tasa persistida en SQLite de forma síncrona inmediata."""
  try:
    s_usd = obtener_configuracion("tasa_bcv_usd", "")
    s_eur = obtener_configuracion("tasa_bcv_eur", "")
    s_fecha = obtener_configuracion("tasa_bcv_fecha", "")

    usd = float(s_usd) if s_usd else 0.0
    eur = float(s_eur) if s_eur else 0.0
    return usd, eur, s_fecha
  except Exception:
    return 0.0, 0.0, ""


def tiene_tasa_bcv_valida() -> bool:
  """Retorna True si existe una tasa BCV real en memoria o SQLite (no el respaldo estático)."""
  if _cache_tasa_bcv["tasa_usd"] > 0:
    return True
  usd, _, _ = _cargar_tasas_desde_db()
  return usd > 0


def obtener_tasas_bcv_cache() -> tuple[float, float]:
  """Retorna de inmediato (0ms) la tasa en memoria o SQLite sin bloquear con llamadas de red."""
  global _cache_tasa_bcv

  if _cache_tasa_bcv["tasa_usd"] > 0 and _cache_tasa_bcv["tasa_eur"] > 0:
    return _cache_tasa_bcv["tasa_usd"], _cache_tasa_bcv["tasa_eur"]

  # Cargar desde SQLite
  usd, eur, fecha = _cargar_tasas_desde_db()
  if usd > 0 and eur > 0:
    _cache_tasa_bcv["tasa_usd"] = usd
    _cache_tasa_bcv["tasa_eur"] = eur
    _cache_tasa_bcv["fecha"] = fecha
    return usd, eur

  # Valores de respaldo estáticos de seguridad
  return 56.50, 61.20


def actualizar_tasas_bcv_red() -> tuple[float, float]:
  """Consulta síncrona a la web del BCV (debe ejecutarse en un hilo secundario con asyncio.to_thread).

  Al obtener la tasa, la persiste atómicamente en SQLite y actualiza la caché en memoria.
  """
  global _cache_tasa_bcv
  hoy = datetime.now().strftime("%Y-%m-%d")

  try:
    url = "https://www.bcv.org.ve/"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            " (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
    }

    try:
      response = requests.get(url, headers=headers, timeout=4, verify=True)
    except requests.exceptions.SSLError:
      # Fallback localizado únicamente para el portal oficial del BCV cuando su cadena de certificados raíz falla
      with warnings.catch_warnings():
        warnings.simplefilter("ignore", urllib3.exceptions.InsecureRequestWarning)
        response = requests.get(url, headers=headers, timeout=4, verify=False)
    html_content = response.text

    # Buscar Dólar (USD)
    match_dolar = re.search(
        r"USD[^\d]*([0-9]{1,3}(?:\.[0-9]{3})*,\d+)",
        html_content,
        re.IGNORECASE | re.DOTALL,
    )
    if not match_dolar:
      match_dolar = re.search(
          r'<div\s+id="dolar"[^>]*>.*?([0-9]{1,3}(?:\.[0-9]{3})*,\d+)',
          html_content,
          re.DOTALL,
      )

    # Buscar Euro (EUR)
    match_euro = re.search(
        r"EUR[^\d]*([0-9]{1,3}(?:\.[0-9]{3})*,\d+)",
        html_content,
        re.IGNORECASE | re.DOTALL,
    )
    if not match_euro:
      match_euro = re.search(
          r'<div\s+id="euro"[^>]*>.*?([0-9]{1,3}(?:\.[0-9]{3})*,\d+)',
          html_content,
          re.DOTALL,
      )

    tasa_usd = 0.0
    tasa_eur = 0.0

    if match_dolar:
      tasa_usd = float(
          match_dolar.group(1).replace(".", "").replace(",", ".")
      )

    if match_euro:
      tasa_eur = float(match_euro.group(1).replace(".", "").replace(",", "."))

    if tasa_usd > 0 and tasa_eur > 0:
      _cache_tasa_bcv["tasa_usd"] = tasa_usd
      _cache_tasa_bcv["tasa_eur"] = tasa_eur
      _cache_tasa_bcv["fecha"] = hoy

      # Persistencia en SQLite
      guardar_configuracion("tasa_bcv_usd", str(tasa_usd))
      guardar_configuracion("tasa_bcv_eur", str(tasa_eur))
      guardar_configuracion("tasa_bcv_fecha", hoy)

      return tasa_usd, tasa_eur

  except Exception as e:
    print(f"⚠️ Aviso BCV: Error de conexión, usando valor guardado: {e}")

  return obtener_tasas_bcv_cache()


def obtener_tasas_bcv() -> tuple[float, float]:
  """Retorna tasas disponibles. Si hoy ya se consultaron, las devuelve de inmediato sin red."""
  global _cache_tasa_bcv
  hoy = datetime.now().strftime("%Y-%m-%d")

  # Si la caché en memoria ya es del día de hoy, evitar llamada de red
  if (
      _cache_tasa_bcv["fecha"] == hoy
      and _cache_tasa_bcv["tasa_usd"] > 0
      and _cache_tasa_bcv["tasa_eur"] > 0
  ):
    return _cache_tasa_bcv["tasa_usd"], _cache_tasa_bcv["tasa_eur"]

  # Si la DB tiene la fecha de hoy, retornar de inmediato
  usd_db, eur_db, fecha_db = _cargar_tasas_desde_db()
  if fecha_db == hoy and usd_db > 0 and eur_db > 0:
    _cache_tasa_bcv["tasa_usd"] = usd_db
    _cache_tasa_bcv["tasa_eur"] = eur_db
    _cache_tasa_bcv["fecha"] = fecha_db
    return usd_db, eur_db

  # Si no está actualizada para hoy, intentar refrescar (o retornar caché si falla)
  return actualizar_tasas_bcv_red()


def establecer_tasa_manual(tasa_usd: float, tasa_eur: float = 0.0) -> tuple[float, float]:
  """Permite fijar manualmente la tasa en memoria y SQLite (ej. ante contingencias o modo offline)."""
  global _cache_tasa_bcv
  hoy = datetime.now().strftime("%Y-%m-%d")
  usd_flt = round(float(tasa_usd), 2)
  eur_flt = round(float(tasa_eur), 2) if tasa_eur > 0 else round(usd_flt * 1.08, 2)

  _cache_tasa_bcv["tasa_usd"] = usd_flt
  _cache_tasa_bcv["tasa_eur"] = eur_flt
  _cache_tasa_bcv["fecha"] = hoy

  guardar_configuracion("tasa_bcv_usd", str(usd_flt))
  guardar_configuracion("tasa_bcv_eur", str(eur_flt))
  guardar_configuracion("tasa_bcv_fecha", hoy)

  return usd_flt, eur_flt
