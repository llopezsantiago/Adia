# src/services/bank_adapters/generic_adapter.py
"""Adaptador genérico para extractos bancarios multiformato (CSV/XLS/XLSX)."""
from .base_adapter import BaseBankAdapter


class GenericBankAdapter(BaseBankAdapter):
  """Adaptador genérico que procesa extractos de cualquier institución bancaria por mapeo dinámico."""

  def puede_procesar(self, filas: list[list[str]], texto_completo: str) -> bool:
    # Se utiliza como último recurso cuando ningún adaptador especializado coincide
    return len(filas) >= 2

  def parsear(self, filas: list[list[str]]) -> tuple[list[dict], float | None]:
    if not filas:
      return [], None

    fila_cabecera = -1
    mapeo = {"fecha": -1, "concepto": -1, "referencia": -1, "credito": -1, "debito": -1, "monto": -1, "saldo": -1}

    for idx, fila in enumerate(filas[:25]):
      fila_join = " ".join(str(c).lower() for c in fila)
      if ("referencia" in fila_join or "ref" in fila_join or "secuencia" in fila_join) and ("fecha" in fila_join or "dia" in fila_join):
        fila_cabecera = idx
        for c_idx, cell in enumerate(fila):
          c_txt = str(cell).lower().strip()
          if any(k in c_txt for k in ["fecha", "f. valor", "date"]):
            mapeo["fecha"] = c_idx
          elif any(k in c_txt for k in ["concepto", "descripcion", "detalle"]):
            mapeo["concepto"] = c_idx
          elif any(k in c_txt for k in ["referencia", "ref", "secuencia", "comprobante"]):
            mapeo["referencia"] = c_idx
          elif any(k in c_txt for k in ["credito", "abono", "haber"]):
            mapeo["credito"] = c_idx
          elif any(k in c_txt for k in ["debito", "cargo", "debe"]):
            mapeo["debito"] = c_idx
          elif any(k in c_txt for k in ["monto", "importe"]):
            mapeo["monto"] = c_idx
          elif any(k in c_txt for k in ["saldo", "balance"]):
            mapeo["saldo"] = c_idx
        break

    if fila_cabecera == -1:
      return [], None

    movimientos = []
    saldo_certificado = None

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
          "referencia": referencia or f"GEN-{len(movimientos) + 1}",
          "referencia_sufijo": sufijo,
          "descripcion": concepto or f"Movimiento {tipo}",
          "monto_bs": monto,
          "tipo": tipo,
          "banco": "Banco General",
          "saldo_posterior": saldo_fila,
          "es_comision": self.es_comision_bancaria(concepto),
      })

    return movimientos, saldo_certificado
