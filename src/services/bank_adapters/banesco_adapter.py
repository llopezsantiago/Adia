# src/services/bank_adapters/banesco_adapter.py
import re
from .base_adapter import BaseBankAdapter


class BanescoAdapter(BaseBankAdapter):
  """Adaptador especializado en estados de cuenta de Banesco Banco Universal (0134)."""

  def puede_procesar(self, filas: list[list[str]], texto_completo: str) -> bool:
    t = (texto_completo or "").lower()
    if not t and filas:
      t = " ".join(" ".join(str(c) for c in r) for r in filas[:30]).lower()

    tokens_banesco = [
        "0134",
        "banesco",
        "banesco pago movil",
        "pago movil cce",
        "com pago movil cce",
        "com banesco pago movil",
        "trfmb 0134",
        "trf cr inm 0105",
    ]
    return any(k in t for k in tokens_banesco) or (
        "referencia" in t and ("monto" in t or "balance" in t) and ("banesco" in t or "pago movil" in t)
    )

  def parsear(self, filas: list[list[str]]) -> tuple[list[dict], float | None]:
    fila_cabecera = -1
    col_fecha = -1
    col_ref = -1
    col_desc = -1
    col_monto = -1
    col_saldo = -1

    # 1. Localizar cabecera Banesco en las primeras 25 filas
    for idx, row in enumerate(filas[:25]):
      row_norm = [str(c).strip().lower() for c in row]
      fila_join = " ".join(row_norm)

      if "fecha" in fila_join and "referencia" in fila_join and ("monto" in fila_join or "importe" in fila_join):
        fila_cabecera = idx
        for c_idx, val in enumerate(row_norm):
          if "fecha" in val and col_fecha == -1:
            col_fecha = c_idx
          elif any(k in val for k in ["referencia", "ref", "secuencia"]) and col_ref == -1:
            col_ref = c_idx
          elif any(k in val for k in ["descripci", "concepto", "detalle"]) and col_desc == -1:
            col_desc = c_idx
          elif any(k in val for k in ["monto", "importe"]) and col_monto == -1:
            col_monto = c_idx
          elif any(k in val for k in ["balance", "saldo"]) and col_saldo == -1:
            col_saldo = c_idx
        break

    if fila_cabecera == -1:
      return [], None

    # Defaults si no se identificaron todas las columnas (Fecha, Referencia, Descripción, Monto, Balance)
    if col_fecha == -1:
      col_fecha = 0
    if col_ref == -1:
      col_ref = 1
    if col_desc == -1:
      col_desc = 2
    if col_monto == -1:
      col_monto = 3
    if col_saldo == -1:
      col_saldo = 4

    movimientos = []
    saldo_certificado = None

    palabras_comision = [
        "com pago movil",
        "com banesco pago movil",
        "comisión",
        "comision",
        "com.",
        "tarifa",
        "uso de canal electronico",
        "mantenimiento",
        "igtf",
    ]

    # 2. Recorrer movimientos (en Banesco vienen en orden cronológico ascendente)
    for idx in range(fila_cabecera + 1, len(filas)):
      row = filas[idx]
      if len(row) <= max(col_fecha, col_ref, col_desc, col_monto):
        continue

      fecha_raw = str(row[col_fecha]).strip() if col_fecha != -1 and col_fecha < len(row) else ""
      ref_raw = str(row[col_ref]).strip() if col_ref != -1 and col_ref < len(row) else ""
      desc = str(row[col_desc]).strip() if col_desc != -1 and col_desc < len(row) else ""
      monto_raw = str(row[col_monto]).strip() if col_monto != -1 and col_monto < len(row) else ""

      desc_lower = desc.lower()

      # Validar que la fila contenga una fecha reconocible
      if not re.search(r"\d{2,4}[/-]\d{1,2}", fecha_raw):
        continue

      monto_limpio = self.limpiar_monto_estandar(monto_raw)
      monto = abs(monto_limpio)
      if monto <= 0:
        continue

      # Clasificación Débito vs Crédito
      es_debito = (
          monto_limpio < 0
          or str(monto_raw).startswith("-")
          or "(" in str(monto_raw)
      )
      tipo_mov = "DEBITO" if es_debito else "CREDITO"

      # Identificar comisiones bancarias
      es_comision = es_debito and (
          any(k in desc_lower for k in palabras_comision)
          or desc_lower.startswith("com ")
      )

      # Saldo disponible (en Banesco, el balance de la última fila es el saldo final más reciente)
      saldo_fila = None
      if col_saldo != -1 and col_saldo < len(row):
        val_saldo = abs(self.limpiar_monto_estandar(row[col_saldo]))
        if val_saldo > 0:
          saldo_fila = val_saldo
          saldo_certificado = val_saldo

      # Normalización de Referencia mediante método base
      ref_limpia = self.sanitizar_referencia(
          ref_raw=ref_raw,
          descripcion=desc,
          fallback_prefix="BAN",
          fallback_idx=idx,
      )

      movimientos.append({
          "fecha": self.normalizar_fecha_iso(fecha_raw),
          "referencia": ref_limpia,
          "referencia_sufijo": self.extraer_sufijo(ref_limpia, 6),
          "descripcion": desc or f"Movimiento Banesco {tipo_mov}",
          "monto_bs": monto,
          "tipo": tipo_mov,
          "banco": "Banesco",
          "saldo_posterior": saldo_fila if saldo_fila is not None else saldo_certificado,
          "es_comision": es_comision,
      })

    return movimientos, saldo_certificado

