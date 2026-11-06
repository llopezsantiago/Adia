# src/services/bank_adapters/mercantil_adapter.py
import re
from .base_adapter import BaseBankAdapter


class MercantilAdapter(BaseBankAdapter):
  """Adaptador especializado para extractos bancarios del Banco Mercantil (0105)."""

  def puede_procesar(self, filas: list[list[str]], texto_completo: str) -> bool:
    t = (texto_completo or "").lower()
    if not t and filas:
      t = " ".join(" ".join(str(c) for c in r) for r in filas[:30]).lower()

    # Si contiene explícitamente la marca de otro banco, descartar
    if "banesco" in t or "bnc" in t:
      return False

    tokens_mercantil = [
        "0105",
        "mercantil",
        "disponible bs",
        "saldo final bs",
        "saldo inicial bs",
        "diferido bs",
        "bloqueado bs",
    ]
    return any(k in t for k in tokens_mercantil)

  def parsear(self, filas: list[list[str]]) -> tuple[list[dict], float | None]:
    saldo_certificado = None
    fila_cabecera = -1

    # 1. Extraer Saldo Certificado desde las filas previas a la cabecera y ubicar la cabecera
    for idx, fila in enumerate(filas[:30]):
      fila_join = " ".join([str(c).lower() for c in fila])

      # Buscar saldo disponible o saldo final certificado en la cabecera previa
      if any(term in fila_join for term in ["disponible bs", "saldo final bs", "saldo disponible"]):
        # Intento A: Dentro del mismo texto con regex
        m = re.search(
            r"(?:disponible\s*bs\.?|saldo\s*final\s*bs\.?|saldo\s*disponible)[:\s]*([0-9.,]+)",
            fila_join,
        )
        if m:
          val = abs(self.limpiar_monto_estandar(m.group(1)))
          if val > 0:
            saldo_certificado = val
        else:
          # Intento B: Celda contigua a la etiqueta
          for c_idx, cell in enumerate(fila):
            c_text = str(cell).lower()
            if any(term in c_text for term in ["disponible", "saldo final"]):
              if c_idx + 1 < len(fila):
                val = abs(self.limpiar_monto_estandar(fila[c_idx + 1]))
                if val > 0:
                  saldo_certificado = val
                  break

      # Detectar fila de cabecera de movimientos
      if "referencia" in fila_join and ("tipo" in fila_join or "fecha" in fila_join) and ("monto" in fila_join or "importe" in fila_join or "concepto" in fila_join or "descrip" in fila_join):
        fila_cabecera = idx

    if fila_cabecera == -1:
      # Búsqueda de respaldo para cabecera si las palabras están en columnas separadas
      for idx, fila in enumerate(filas[:30]):
        f_str = " ".join(str(c).lower() for c in fila)
        if "referencia" in f_str and ("monto" in f_str or "concepto" in f_str or "descrip" in f_str or "detalle" in f_str):
          fila_cabecera = idx
          break

    if fila_cabecera == -1:
      return [], saldo_certificado

    # 2. Mapeo dinámico de columnas según la cabecera
    cabecera = [str(c).strip().lower() for c in filas[fila_cabecera]]
    col_tipo = -1
    col_fecha = -1
    col_ref = -1
    col_concepto = -1
    col_monto = -1

    for c_idx, col_name in enumerate(cabecera):
      if "tipo" in col_name and col_tipo == -1:
        col_tipo = c_idx
      elif ("fecha" in col_name or "f." in col_name) and col_fecha == -1:
        col_fecha = c_idx
      elif ("ref" in col_name or "secuencia" in col_name) and col_ref == -1:
        col_ref = c_idx
      elif any(k in col_name for k in ["concepto", "descrip", "detalle"]) and col_concepto == -1:
        col_concepto = c_idx
      elif any(k in col_name for k in ["monto", "importe"]) and col_monto == -1:
        col_monto = c_idx

    # Valores por defecto para Mercantil estándar (Tipo, Fecha, Referencia, Concepto/Descripción, Monto)
    if col_tipo == -1:
      col_tipo = 0
    if col_fecha == -1:
      col_fecha = 1
    if col_ref == -1:
      col_ref = 2
    if col_concepto == -1:
      col_concepto = 3
    if col_monto == -1:
      col_monto = 4

    movimientos = []
    palabras_comision = [
        "uso de canal electronico",
        "canal electronico",
        "comision",
        "comisión",
        "tarifa",
        "mantenimiento",
        "igtf",
        "com p2c",
        "com. p2c",
    ]

    # 3. Recorrer la tabla de movimientos
    for idx in range(fila_cabecera + 1, len(filas)):
      row = filas[idx]
      if len(row) <= max(col_fecha, col_ref, col_concepto, col_monto):
        continue

      tipo_doc = str(row[col_tipo]).strip().upper() if col_tipo < len(row) else ""
      fecha_raw = str(row[col_fecha]).strip() if col_fecha < len(row) else ""
      ref_raw = str(row[col_ref]).strip() if col_ref < len(row) else ""
      concepto = str(row[col_concepto]).strip() if col_concepto < len(row) else ""
      monto_raw = str(row[col_monto]).strip() if col_monto < len(row) else ""

      c_norm = concepto.lower()

      # FILTRO ESTRICTO ANTI-FALSOS ABONOS:
      # Omitir estrictamente filas de "SALDO INICIAL", "SALDO FINAL", "SALDO ANTERIOR"
      if "saldo inicial" in c_norm or "saldo final" in c_norm or "saldo anterior" in c_norm:
        if "saldo final" in c_norm and saldo_certificado is None:
          val_final = abs(self.limpiar_monto_estandar(monto_raw))
          if val_final > 0:
            saldo_certificado = val_final
        continue

      monto_limpio = self.limpiar_monto_estandar(monto_raw)
      monto = abs(monto_limpio)
      if monto <= 0:
        continue

      # Clasificación Débito vs Crédito
      es_debito = (
          tipo_doc in ["ND", "CH", "DEB", "DEBITO"]
          or str(monto_raw).startswith("-")
          or "(" in str(monto_raw)
          or monto_limpio < 0
      )
      tipo_mov = "DEBITO" if es_debito else "CREDITO"

      # Clasificación de Comisión
      es_comision = es_debito and any(k in c_norm for k in palabras_comision)

      # Normalización de Referencia mediante método base
      ref_limpia = self.sanitizar_referencia(
          ref_raw=ref_raw,
          descripcion=concepto,
          fallback_prefix="MER",
          fallback_idx=idx,
      )

      movimientos.append({
          "fecha": self.normalizar_fecha_iso(fecha_raw),
          "referencia": ref_limpia,
          "referencia_sufijo": self.extraer_sufijo(ref_limpia, 6),
          "descripcion": concepto or f"Movimiento Mercantil {tipo_mov}",
          "monto_bs": monto,
          "tipo": tipo_mov,
          "banco": "Banco Mercantil",
          "saldo_posterior": saldo_certificado,
          "es_comision": es_comision,
      })

    return movimientos, saldo_certificado
