# src/services/bank_adapters/__init__.py
from .banesco_adapter import BanescoAdapter
from .base_adapter import BaseBankAdapter
from .bdv_adapter import BDVAdapter
from .bnc_adapter import BNCAdapter
from .generic_adapter import GenericBankAdapter
from .mercantil_adapter import MercantilAdapter

# Registro de adaptadores disponibles en orden de prioridad
ADAPTADORES: list[BaseBankAdapter] = [
    MercantilAdapter(),
    BNCAdapter(),
    BanescoAdapter(),
    BDVAdapter(),
    GenericBankAdapter(),
]


def procesar_extracto_con_adaptador(
    ruta_archivo: str, banco_hint: str = None
) -> tuple[bool, list[dict], str]:
  """Despachador central que selecciona y ejecuta el adaptador correspondiente para el extracto bancario.

  Retorna: (éxito: bool, lista_movimientos: list[dict], mensaje_resultado: str)
  """
  from ..bank_parser import _leer_archivo_como_filas

  filas, texto_completo = _leer_archivo_como_filas(ruta_archivo)
  if not filas:
    return False, [], "El archivo no contiene filas o no pudo ser leído."

  adaptador_seleccionado = None

  # 1. Intentar seleccionar por indicación explícita (hint)
  if banco_hint and banco_hint != "Autodetectar":
    hint_lower = banco_hint.lower()
    for adp in ADAPTADORES:
      nombre_clase = adp.__class__.__name__.lower()
      if "mercantil" in hint_lower and "mercantil" in nombre_clase:
        adaptador_seleccionado = adp
        break
      elif "bnc" in hint_lower and "bnc" in nombre_clase:
        adaptador_seleccionado = adp
        break
      elif "banesco" in hint_lower and "banesco" in nombre_clase:
        adaptador_seleccionado = adp
        break
      elif ("venezuela" in hint_lower or "bdv" in hint_lower) and "bdv" in nombre_clase:
        adaptador_seleccionado = adp
        break

  # 2. Si no hubo coincidencia o es 'Autodetectar', autodetectar por contenido
  if not adaptador_seleccionado:
    for adp in ADAPTADORES:
      if adp.puede_procesar(filas, texto_completo):
        adaptador_seleccionado = adp
        break

  if not adaptador_seleccionado:
    return (
        False,
        [],
        "No se encontró un adaptador compatible para el formato de este extracto.",
    )

  movimientos, saldo_real = adaptador_seleccionado.parsear(filas)
  if not movimientos:
    return (
        False,
        [],
        "El adaptador reconoció el banco pero no extrajo movimientos válidos.",
    )

  banco_nombre = adaptador_seleccionado.__class__.__name__.replace("Adapter", "")
  if banco_nombre == "Mercantil":
    banco_nombre = "Banco Mercantil"
  elif banco_nombre == "BNC":
    banco_nombre = "BNC"
  elif banco_nombre == "Banesco":
    banco_nombre = "Banesco"

  creditos_cnt = sum(1 for m in movimientos if m.get("tipo") == "CREDITO")
  debitos_cnt = sum(1 for m in movimientos if m.get("tipo") == "DEBITO")
  comisiones_cnt = sum(1 for m in movimientos if m.get("es_comision"))

  msg = (
      f"Extracto de {banco_nombre} procesado con éxito: {len(movimientos)}"
      f" movimientos ({creditos_cnt} abonos, {debitos_cnt} cargos -"
      f" {comisiones_cnt} comisiones)."
  )
  if saldo_real is not None:
    msg += f" Saldo certificado: {saldo_real:,.2f} Bs."

  return True, movimientos, msg
