# src/services/bank_adapters/bdv_adapter.py
"""Adaptador especializado para extractos bancarios del Banco de Venezuela (0102)."""
import re
from datetime import datetime
from .base_adapter import BaseBankAdapter


class BDVAdapter(BaseBankAdapter):
  """Adaptador para extractos bancarios del Banco de Venezuela (BDV)."""

  def puede_procesar(self, filas: list[list[str]], texto_completo: str) -> bool:
    t = (texto_completo or "").lower()
    if not t and filas:
      t = " ".join(" ".join(str(c) for c in r) for r in filas[:30]).lower()

    if "mercantil" in t or "banesco" in t or "bnc" in t:
      return False

    tokens_bdv = [
        "0102",
        "banco de venezuela",
        "bdv",
        "venezuela en linea",
        "pago movil bdv",
        "banco venezuela",
    ]
    return any(k in t for k in tokens_bdv)

  def parsear(self, filas: list[list[str]]) -> tuple[list[dict], float | None]:
    saldo_certificado = None
    fila_cabecera = -1
    mapeo = {"fecha": -1, "concepto": -1, "referencia": -1, "credito": -1, "debito": -1, "monto": -1, "saldo": -1}

    for idx, fila in enumerate(filas[:30]):
      fila_join = " ".join(str(c).lower() for c in fila)
      if "referencia" in fila_join and ("fecha" in fila_join or "concepto" in fila_join):
        fila_cabecera = idx
        for c_idx, cell in enumerate(fila):
          c_txt = str(cell).lower().strip()
          if "fecha" in c_txt or "f. valor" in c_txt:
            mapeo["fecha"] = c_idx
          elif "concepto" in c_txt or "descripcion" in c_txt or "detalle" in c_txt:
            mapeo["concepto"] = c_idx
          elif "referencia" in c_txt or "secuencia" in c_txt or "nro" in c_txt:
            mapeo["referencia"] = c_idx
          elif "credito" in c_txt or "abono" in c_txt or "haber" in c_txt:
            mapeo["credito"] = c_idx
          elif "debito" in c_txt or "cargo" in c_txt or "debe" in c_txt:
            mapeo["debito"] = c_idx
          elif "monto" in c_txt or "importe" in c_txt:
            mapeo["monto"] = c_idx
          elif "saldo" in c_txt:
            mapeo["saldo"] = c_idx
        break

    if fila_cabecera == -1:
      return [], None

    movimientos = []
    for fila in filas[fila_cabecera + 1:]:
      if len(fila) <= max(mapeo["fecha"], mapeo["referencia"]):
        continue

      raw_fecha = str(fila[mapeo["fecha"]]).strip() if mapeo["fecha"] != -1 and len(fila) > mapeo["fecha"] else ""
      fecha_norm = self.normalizar_fecha_iso(raw_fecha)
      if not fecha_norm:
        continue

      concepto = str(fila[mapeo["concepto"]]).strip() if mapeo["concepto"] != -1 and len(fila) > mapeo["concepto"] else ""
      referencia = str(fila[mapeo["referencia"]]).strip() if mapeo["referencia"] != -1 and len(fila) > mapeo["referencia"] else ""

      monto = 0.0
      tipo = "CREDITO"

      if mapeo["credito"] != -1 and len(fila) > mapeo["credito"]:
        v_c = self.limpiar_monto_estandar(fila[mapeo["credito"]])
        if v_c > 0:
          monto = v_c
          tipo = "CREDITO"

      if monto == 0.0 and mapeo["debito"] != -1 and len(fila) > mapeo["debito"]:
        v_d = self.limpiar_monto_estandar(fila[mapeo["debito"]])
        if v_d > 0:
          monto = v_d
          tipo = "DEBITO"

      if monto == 0.0 and mapeo["monto"] != -1 and len(fila) > mapeo["monto"]:
        v_m = self.limpiar_monto_estandar(fila[mapeo["monto"]])
        monto = abs(v_m)
        tipo = "DEBITO" if v_m < 0 or "-" in str(fila[mapeo["monto"]]) else "CREDITO"

      if monto <= 0:
        continue

      saldo_fila = None
      if mapeo["saldo"] != -1 and len(fila) > mapeo["saldo"]:
        v_s = self.limpiar_monto_estandar(fila[mapeo["saldo"]])
        if v_s > 0:
          saldo_fila = v_s
          if saldo_certificado is None:
            saldo_certificado = v_s

      sufijo = self.extraer_sufijo_seguro(referencia)

      movimientos.append({
          "fecha": fecha_norm,
          "referencia": referencia or f"BDV-{len(movimientos) + 1}",
          "referencia_sufijo": sufijo,
          "descripcion": concepto or f"Movimiento {tipo} Banco de Venezuela",
          "monto_bs": monto,
          "tipo": tipo,
          "banco": "Banco de Venezuela",
          "saldo_posterior": saldo_fila,
          "es_comision": self.es_comision_bancaria(concepto),
      })

    return movimientos, saldo_certificado
