import os
import time
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SUPABASE_URL = os.getenv(
    "ADIA_SUPABASE_URL", "https://fangonakxtwmjozcfrhp.supabase.co"
).strip()
SUPABASE_ANON_KEY = os.getenv(
    "ADIA_SUPABASE_ANON_KEY", "sb_publishable_7KdInWRzZ1oYu7Eyu9vJJw_HhOW35vD"
).strip()

# Caché en memoria de la URL del túnel para evitar saturar Supabase con miles de peticiones idénticas
_cache_url = {
    "url": None,
    "timestamp": 0.0,
    "ttl": 300.0,  # 5 minutos de validez
}

# Pool de conexiones HTTP persistentes (Keep-Alive) para alta concurrencia
_session = requests.Session()
_retries = Retry(total=2, backoff_factor=0.3, status_forcelist=[502, 503, 504])
_adapter = HTTPAdapter(pool_connections=50, pool_maxsize=100, max_retries=_retries)
_session.mount("https://", _adapter)
_session.mount("http://", _adapter)


def obtener_url_servidor(forzar_refresco: bool = False, max_intentos: int = 3, espera_seg: float = 1.5) -> str | None:
  """Consulta la URL activa del servidor OCR en Supabase utilizando caché con TTL de 5 min."""
  global _cache_url

  # Normalización defensiva de argumentos (evita TypeError si se pasan argumentos desordenados o floats)
  if isinstance(forzar_refresco, (int, float)) and not isinstance(forzar_refresco, bool):
    if isinstance(max_intentos, (int, float)):
      espera_seg = float(max_intentos)
    max_intentos = int(forzar_refresco)
    forzar_refresco = True
  else:
    forzar_refresco = bool(forzar_refresco)
    try:
      max_intentos = int(max_intentos)
    except (ValueError, TypeError):
      max_intentos = 3
    try:
      espera_seg = float(espera_seg)
    except (ValueError, TypeError):
      espera_seg = 1.5

  ahora = time.time()
  # Retorno inmediato desde caché (0ms de latencia de red)
  if not forzar_refresco and _cache_url["url"] and (ahora - _cache_url["timestamp"] < _cache_url["ttl"]):
    return _cache_url["url"]

  headers = {
      "apikey": SUPABASE_ANON_KEY,
      "Authorization": f"Bearer {SUPABASE_ANON_KEY}",
  }
  endpoint = f"{SUPABASE_URL}/rest/v1/config_sistema?id=eq.1&select=url_activa"

  for intento in range(1, max_intentos + 1):
    try:
      response = _session.get(endpoint, headers=headers, timeout=5)

      if response.status_code == 200:
        data = response.json()
        if data and len(data) > 0:
          url_remota = data[0].get("url_activa")
          if url_remota:
            url_limpia = url_remota.strip().rstrip("/")
            if not url_limpia.endswith("/api/escanear"):
              url_limpia = f"{url_limpia}/api/escanear"

            # Actualizar caché local
            _cache_url["url"] = url_limpia
            _cache_url["timestamp"] = time.time()
            return url_limpia

      print(
          f"⚠️ Intento {intento}/{max_intentos}: No se obtuvo URL válida de Supabase."
      )
    except requests.exceptions.Timeout:
      print(
          f"⚠️ Intento {intento}/{max_intentos}: Tiempo de espera agotado al consultar Supabase."
      )
    except Exception as e:
      print(
          f"⚠️ Intento {intento}/{max_intentos}: Error al conectar con Supabase: {e}"
      )

    if intento < max_intentos:
      time.sleep(espera_seg)

  return None if forzar_refresco else _cache_url["url"]


def obtener_url_en_cache() -> str | None:
  """Devuelve la última URL conocida en caché sin realizar peticiones de red."""
  return _cache_url.get("url")


def obtener_base_url_backend(forzar_refresco: bool = False) -> str | None:
  """Retorna la URL raíz del backend Ubuntu (sin '/api/escanear') para endpoints /api/v1.

  Si existe la variable de entorno ADIA_BACKEND_URL (ej. http://127.0.0.1:8000 o LAN),
  tiene prioridad para pruebas locales o red interna sin túnel Cloudflare.
  """
  override = os.getenv("ADIA_BACKEND_URL", "").strip().rstrip("/")
  if override:
    return override.removesuffix("/api/escanear").rstrip("/")

  url_ocr = obtener_url_servidor(forzar_refresco=forzar_refresco)
  if not url_ocr:
    return None
  return url_ocr.removesuffix("/api/escanear").rstrip("/")


def diagnosticar_enlace_remoto(timeout_supabase: float = 4.0, timeout_ocr: float = 4.0) -> dict:
  """Realiza un diagnóstico integral del estado del enlace OCR y Supabase.

  1. Consulta directa a Supabase (obtención de URL activa).
  2. Prueba de conectividad HTTP hacia el túnel Cloudflare del servidor OCR.

  Retorna un dict con:
  - ok: bool
  - etapa: str ("conectado", "tunel_inactivo", "sin_url", "supabase_error", "timeout", "error")
  - mensaje: str
  - detalle: str
  - url: str | None
  - latencia_ms: int | None
  """
  global _cache_url

  headers = {
      "apikey": SUPABASE_ANON_KEY,
      "Authorization": f"Bearer {SUPABASE_ANON_KEY}",
  }
  endpoint = f"{SUPABASE_URL}/rest/v1/config_sistema?id=eq.1&select=url_activa"

  # Paso 1: Consultar Supabase
  t0 = time.time()
  try:
    response = _session.get(endpoint, headers=headers, timeout=timeout_supabase)
    if response.status_code != 200:
      return {
          "ok": False,
          "etapa": "supabase_error",
          "mensaje": f"Supabase devolvió HTTP {response.status_code}",
          "detalle": "Error al consultar la tabla config_sistema.",
          "url": None,
          "latencia_ms": None,
      }

    data = response.json()
    if not data or len(data) == 0:
      return {
          "ok": False,
          "etapa": "sin_url",
          "mensaje": "Sin registros en Supabase.",
          "detalle": "No hay filas en la tabla config_sistema.",
          "url": None,
          "latencia_ms": int((time.time() - t0) * 1000),
      }

    url_remota = data[0].get("url_activa")
    if not url_remota or not str(url_remota).strip():
      return {
          "ok": False,
          "etapa": "sin_url",
          "mensaje": "URL activa vacía en Supabase.",
          "detalle": "El servidor en PC aún no ha publicado la URL del túnel.",
          "url": None,
          "latencia_ms": int((time.time() - t0) * 1000),
      }

    url_limpia = str(url_remota).strip().rstrip("/")
    if not url_limpia.endswith("/api/escanear"):
      url_limpia = f"{url_limpia}/api/escanear"

    # Actualizar caché
    _cache_url["url"] = url_limpia
    _cache_url["timestamp"] = time.time()
    latencia_supa = int((time.time() - t0) * 1000)

  except requests.exceptions.Timeout:
    return {
        "ok": False,
        "etapa": "timeout",
        "mensaje": "Tiempo de espera agotado con Supabase.",
        "detalle": "Verifique la conexión a internet de este dispositivo.",
        "url": None,
        "latencia_ms": None,
    }
  except requests.exceptions.ConnectionError:
    return {
        "ok": False,
        "etapa": "supabase_error",
        "mensaje": "Sin conexión a internet o Supabase caído.",
        "detalle": "No se pudo resolver el host de Supabase (DNS / Red).",
        "url": None,
        "latencia_ms": None,
    }
  except Exception as e:
    return {
        "ok": False,
        "etapa": "error",
        "mensaje": "Error de conexión con Supabase.",
        "detalle": str(e),
        "url": None,
        "latencia_ms": None,
    }

  # Paso 2: Verificar respuesta del servidor OCR vía túnel Cloudflare
  t_ping = time.time()
  try:
    resp_ocr = _session.get(url_limpia, timeout=timeout_ocr)
    latencia_ocr = int((time.time() - t_ping) * 1000)

    # 405 Method Not Allowed indica que FastAPI está corriendo y rechaza GET porque espera POST
    if resp_ocr.status_code in (200, 204, 400, 404, 405, 422):
      return {
          "ok": True,
          "etapa": "conectado",
          "mensaje": f"OCR en línea ({latencia_ocr} ms)",
          "detalle": f"Supabase ({latencia_supa} ms) y túnel PC activos.",
          "url": url_limpia,
          "latencia_ms": latencia_ocr,
      }
    elif resp_ocr.status_code in (502, 503, 504, 530):
      return {
          "ok": False,
          "etapa": "tunel_inactivo",
          "mensaje": f"Túnel caído (HTTP {resp_ocr.status_code}).",
          "detalle": "La URL existe en Supabase pero el servidor en la PC no está ejecutándose.",
          "url": url_limpia,
          "latencia_ms": latencia_ocr,
      }
    else:
      return {
          "ok": False,
          "etapa": "error_http",
          "mensaje": f"Servidor respondió con código HTTP {resp_ocr.status_code}",
          "detalle": f"Respuesta inesperada: {resp_ocr.text[:80]}",
          "url": url_limpia,
          "latencia_ms": latencia_ocr,
      }
  except requests.exceptions.Timeout:
    return {
        "ok": False,
        "etapa": "timeout",
        "mensaje": "Túnel no responde (Timeout).",
        "detalle": f"Supabase OK ({latencia_supa} ms), pero el servidor OCR tardó más de {timeout_ocr}s.",
        "url": url_limpia,
        "latencia_ms": None,
    }
  except requests.exceptions.ConnectionError:
    return {
        "ok": False,
        "etapa": "tunel_inactivo",
        "mensaje": "No se pudo conectar con el túnel OCR.",
        "detalle": "El túnel Cloudflare fue cerrado o la URL expiró.",
        "url": url_limpia,
        "latencia_ms": None,
    }
  except Exception as e:
    return {
        "ok": False,
        "etapa": "error",
        "mensaje": "Error al verificar el túnel OCR.",
        "detalle": str(e),
        "url": url_limpia,
        "latencia_ms": None,
    }


def enviar_comprobante_remoto(
    image_path: str | None = None,
    *,
    image_bytes: bytes | None = None,
    filename: str | None = None,
) -> dict:
  """Envía la imagen del comprobante al servidor FastAPI vía túnel Cloudflare optimizado con Keep-Alive.

  Soporta tanto ruta en disco (`image_path`) como bytes en memoria (`image_bytes`) para
  compatibilidad total con Android 11+ Scoped Storage / Photo Picker.
  """
  global _cache_url
  url_base = obtener_url_servidor()
  if not url_base:
    return {
        "exito": False,
        "error": (
            "No se pudo conectar con el servidor OCR en Supabase. "
            "Verifique que el servidor en la PC esté encendido y tenga internet."
        ),
    }

  try:
    nombre_base = filename or (os.path.basename(image_path) if image_path else "") or "comprobante.jpg"
    nombre_archivo = nombre_base
    if not any(nombre_archivo.lower().endswith(ext) for ext in [".jpg", ".jpeg", ".png"]):
      nombre_archivo = f"{nombre_archivo}.jpg"

    if image_bytes is not None and len(image_bytes) > 0:
      img_bytes = bytes(image_bytes)
    elif image_path:
      with open(image_path, "rb") as f:
        img_bytes = f.read()
    else:
      return {"exito": False, "error": "No se pudo leer el archivo de imagen seleccionado."}

    for intento_envio in range(2):
      try:
        files = {"file": (nombre_archivo, img_bytes, "image/jpeg")}
        headers_ocr: dict[str, str] = {}
        try:
          from src.core.session import SessionManager
          jwt_tok = SessionManager.obtener_access_token()
          if jwt_tok:
            headers_ocr["Authorization"] = f"Bearer {jwt_tok}"
        except Exception:
          pass
        sync_tok = os.getenv("ADIA_SYNC_TOKEN", os.getenv("SYNC_SECRET_TOKEN", "")).strip()
        if sync_tok:
          headers_ocr["X-Sync-Token"] = sync_tok
        response = _session.post(url_base, files=files, headers=headers_ocr or None, timeout=(4.0, 18.0))

        if response.status_code == 200:
          return response.json()

        if response.status_code in [404, 502, 503, 504, 530]:
          _cache_url["url"] = None
          if intento_envio == 0:
            nueva_url = obtener_url_servidor(forzar_refresco=True, max_intentos=1)
            if nueva_url and nueva_url != url_base:
              url_base = nueva_url
              continue

        msg_detalle = ""
        try:
          err_json = response.json()
          if isinstance(err_json, dict) and "error" in err_json:
            msg_detalle = f": {err_json['error']}"
          elif isinstance(err_json, dict) and "detail" in err_json:
            msg_detalle = f": {err_json['detail']}"
        except Exception:
          msg_detalle = f" ({response.text[:100]})" if response.text else ""

        return {
            "exito": False,
            "error": f"Error del servidor HTTP {response.status_code}{msg_detalle}",
        }
      except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc_net:
        _cache_url["url"] = None
        if intento_envio == 0:
          nueva_url = obtener_url_servidor(forzar_refresco=True, max_intentos=1)
          if nueva_url and nueva_url != url_base:
            url_base = nueva_url
            continue
        if isinstance(exc_net, requests.exceptions.Timeout):
          return {
              "exito": False,
              "error": (
                  "Tiempo de espera agotado al contactar el servidor OCR. "
                  "Verifique que el servidor OCR y el túnel Cloudflare estén encendidos."
              ),
          }
        return {
            "exito": False,
            "error": "No se pudo conectar con el túnel Cloudflare del servidor OCR.",
        }
  except Exception as e:
    return {"exito": False, "error": f"Fallo al enviar comprobante: {str(e)}"}
