# src/services/bank_adapters/bnc_adapter.py
import re
from .base_adapter import BaseBankAdapter


class BNCAdapter(BaseBankAdapter):
  """Adaptador especializado en estados de cuenta del Banco Nacional de Crédito (BNC - 0191)."""

  def puede_procesar(self, filas: list[list[str]], texto_completo: str) -> bool:
    t = (texto_completo or "").lower()
    if not t and filas:
      t = " ".join(" ".join(str(c) for c in r) for r in filas[:35]).lower()

    # Si el extracto pertenece explícitamente a Banesco o Mercantil, descartar
    if "banesco" in t or "mercantil" in t:
      return False

    tokens_bnc = [
        "bnc",
        "nacional de credito",
        "debitmc",
        "biopago",
        "pago movil bnc",
        "ultimos movimientos hasta el",
        "últimos movimientos hasta el",
    ]
    if any(k in t for k in tokens_bnc):
      return True

    return bool(re.search(r"\b0191\b|cuenta[^\d]*0191|0191-", t))

  def parsear(self, filas: list[list[str]]) -> tuple[list[dict], float | None]:
    fila_cabecera = -1
    col_fecha = -1
    col_desc = -1
    col_ref = -1
    col_debe = -1
    col_haber = -1
    col_saldo = -1

    # 1. Localizar la cabecera de movimientos del BNC en las primeras 35 filas
    for idx, row in enumerate(filas[:35]):
      row_norm = [str(c).strip().lower() for c in row]
      fila_join = " ".join(row_norm)

      if "fecha" in fila_join and ("debe" in fila_join or "cargo" in fila_join) and ("haber" in fila_join or "abono" in fila_join):
        fila_cabecera = idx
        for c_idx, val in enumerate(row_norm):
          if "fecha" in val and col_fecha == -1:
            col_fecha = c_idx
          elif any(k in val for k in ["descripci", "concepto", "detalle"]) and col_desc == -1:
            col_desc = c_idx
          elif any(k in val for k in ["referencia", "ref", "secuencia"]) and col_ref == -1:
            col_ref = c_idx
          elif ("debe" in val or "cargo" in val) and col_debe == -1:
            col_debe = c_idx
          elif ("haber" in val or "abono" in val) and col_haber == -1:
            col_haber = c_idx
          elif ("saldo" in val or "balance" in val) and col_saldo == -1:
            col_saldo = c_idx
        break

    if fila_cabecera == -1:
      return [], None

    movimientos = []
    saldo_certificado = None

    palabras_comision = [
        "comisión pago movil",
        "comision pago movil",
        "comisión mantenimiento cuenta",
        "comision mantenimiento cuenta",
        "mantenimiento cuenta",
        "mantenimiento de cuenta",
        "comisión",
        "comision",
        "tarifa",
        "igtf",
        "biopago comision",
    ]

    # 2. Recorrer movimientos post-cabecera
    # En BNC, los movimientos vienen ordenados cronológicamente inverso (la primera fila es la más reciente)
    for idx in range(fila_cabecera + 1, len(filas)):
      row = filas[idx]
      if len(row) <= max(col_fecha, col_debe, col_haber):
        continue

      fecha_raw = str(row[col_fecha]).strip() if col_fecha != -1 and col_fecha < len(row) else ""
      desc = str(row[col_desc]).strip() if col_desc != -1 and col_desc < len(row) else ""
      ref_raw = str(row[col_ref]).strip() if col_ref != -1 and col_ref < len(row) else ""

      desc_lower = desc.lower()
      fila_join = " ".join(str(c).lower() for c in row)

      # FILTRO ESTRICTO: Omitir fila de Totales o filas sin formato de fecha válido
      if "totales" in fila_join or not re.search(r"\d{1,2}[/-]\d{1,2}", fecha_raw):
        continue

      debe_val = abs(self.limpiar_monto_estandar(row[col_debe])) if col_debe != -1 and col_debe < len(row) else 0.0
      haber_val = abs(self.limpiar_monto_estandar(row[col_haber])) if col_haber != -1 and col_haber < len(row) else 0.0

      # Saldo disponible: la primera fila post-cabecera contiene el saldo certificado más reciente
      saldo_fila = None
      if col_saldo != -1 and col_saldo < len(row):
        val_saldo = abs(self.limpiar_monto_estandar(row[col_saldo]))
        if val_saldo > 0:
          saldo_fila = val_saldo
          if saldo_certificado is None:
            saldo_certificado = val_saldo

      # Determinación de tipo y monto
      if haber_val > 0:
        monto_bs = haber_val
        tipo_mov = "CREDITO"
      elif debe_val > 0:
        monto_bs = debe_val
        tipo_mov = "DEBITO"
      else:
        continue

      # Identificar débitos de comisión bancaria
      es_comision = (tipo_mov == "DEBITO") and any(w in desc_lower for w in palabras_comision)

      # Normalización de Referencia mediante método base
      ref_limpia = self.sanitizar_referencia(
          ref_raw=ref_raw,
          descripcion=desc,
          fallback_prefix="BNC",
          fallback_idx=idx,
      )

      movimientos.append({
          "fecha": self.normalizar_fecha_iso(fecha_raw),
          "referencia": ref_limpia,
          "referencia_sufijo": self.extraer_sufijo(ref_limpia, 6),
          "descripcion": desc or f"Movimiento BNC {tipo_mov}",
          "monto_bs": monto_bs,
          "tipo": tipo_mov,
          "banco": "BNC",
          "saldo_posterior": saldo_fila if saldo_fila is not None else saldo_certificado,
          "es_comision": es_comision,
      })

    return movimientos, saldo_certificado
