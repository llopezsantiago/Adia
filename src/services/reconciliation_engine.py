# src/services/reconciliation_engine.py
from collections import defaultdict
from datetime import datetime
import re
import sqlite3
from src.database.database import (
    _condicion_negocio_sql,
    _resolver_negocio_id_activo,
    asegurar_billeteras_negocio,
    extraer_sufijo_referencia,
    inicializar_bd,
    limpiar_monto,
    obtener_conexion_bd,
)


def son_montos_iguales(m1: float, m2: float, tolerancia: float = 0.001) -> bool:
  """Compara dos importes monetarios con tolerancia estricta (< 0.001) para evitar falsos matches por centavos."""
  try:
    return abs(float(m1) - float(m2)) < tolerancia
  except (ValueError, TypeError):
    return False


def normalizar_referencia_digitos(ref: str) -> str:
  """Extrae únicamente dígitos eliminando caracteres no numéricos."""
  if not ref:
    return ""
  return re.sub(r"\D", "", str(ref).strip())


def estan_en_ventana_temporal(
    fecha_str1: str, fecha_str2: str, max_dias: int = 5
) -> bool:
  """Valida que dos fechas no difieran en más de N días para evitar colisiones históricas."""
  if not fecha_str1 or not fecha_str2:
    return True
  try:
    f1 = datetime.strptime(str(fecha_str1)[:10], "%Y-%m-%d")
    f2 = datetime.strptime(str(fecha_str2)[:10], "%Y-%m-%d")
    return abs((f1 - f2).days) <= max_dias
  except Exception:
    return True


def son_referencias_match_nivel1(ref_ocr: str, ref_banco: str) -> bool:
  """Match exacto de referencias completas normalizadas."""
  d1 = normalizar_referencia_digitos(ref_ocr)
  d2 = normalizar_referencia_digitos(ref_banco)
  return bool(d1 and d2 and d1 == d2)


def son_referencias_match_nivel2(
    suf_ocr: str, suf_banco: str, ref_ocr_full: str, ref_banco_full: str
) -> bool:
  """Match por sufijo o contención de los últimos 4 a 6 dígitos."""
  s1 = normalizar_referencia_digitos(suf_ocr)
  s2 = normalizar_referencia_digitos(suf_banco)
  d1 = normalizar_referencia_digitos(ref_ocr_full)
  d2 = normalizar_referencia_digitos(ref_banco_full)

  if len(s1) >= 4 and len(s2) >= 4 and s1 == s2:
    return True
  if len(s1) >= 4 and len(d2) >= 4 and s1 in d2:
    return True
  if len(s2) >= 4 and len(d1) >= 4 and s2 in d1:
    return True
  return False


def evaluar_coincidencia_candidato(
    t: dict,
    b: dict,
    nivel: int,
) -> bool:
  """Función unificada para evaluar compatibilidad entre transacción OCR y movimiento bancario."""
  t_monto = limpiar_monto(t.get("monto_bs", 0))
  b_monto = limpiar_monto(b.get("monto_bs", 0))

  if not son_montos_iguales(t_monto, b_monto):
    return False

  t_ref = t.get("referencia", "")
  b_ref = b.get("referencia", "")

  if nivel == 1:
    return son_referencias_match_nivel1(t_ref, b_ref)

  if nivel == 2:
    t_fecha = t.get("fecha", "")
    b_fecha = b.get("fecha", "")
    if not estan_en_ventana_temporal(t_fecha, b_fecha, max_dias=5):
      return False

    t_suf = t.get("referencia_sufijo") or extraer_sufijo_referencia(t_ref)
    b_suf = b.get("referencia_sufijo") or extraer_sufijo_referencia(b_ref)
    return son_referencias_match_nivel2(t_suf, b_suf, t_ref, b_ref)

  return False


def ejecutar_conciliacion_completa(banco_filtro: str = None, negocio_id: int | None = None) -> dict:
  """Motor de conciliación en cascada optimizado O(N + M) indexado por importe monetario.
  Cruza Ingresos, Egresos bancarios y Operaciones Cambiarias FX contra el extracto oficial."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()

  try:
    from src.core.session import SessionManager
    if negocio_id is None:
      negocio_id = SessionManager.obtener_negocio_id() or _resolver_negocio_id_activo(cursor)

    cond_neg, params_neg = _condicion_negocio_sql(negocio_id)

    query_t = f"""
      SELECT * FROM transacciones
      WHERE (estado_conciliacion != 'CONCILIADO' OR estado_conciliacion IS NULL)
        AND (moneda = 'VES' OR wallet_id = 'bank_ves' OR tipo_cobro = 'pago_movil')
        AND {cond_neg}
      ORDER BY fecha ASC, id ASC
    """
    cursor.execute(query_t, params_neg)
    transacciones = [dict(r) for r in cursor.fetchall()]

    query_banco = f"""
      SELECT * FROM movimientos_banco
      WHERE (conciliado = 0 OR conciliado IS NULL)
        AND (es_comision = 0 OR es_comision IS NULL)
        AND {cond_neg}
    """
    params_banco = list(params_neg)
    if banco_filtro and banco_filtro not in [
        "Autodetectar",
        "Todos",
        "Todos los Bancos",
    ]:
      query_banco += " AND banco = ?"
      params_banco.append(banco_filtro)
    query_banco += " ORDER BY fecha ASC, id ASC"

    cursor.execute(query_banco, params_banco)
    movimientos_banco = [dict(r) for r in cursor.fetchall()]

    # Indexación O(M) por (tipo_banco, importe redondeado) para evitar bucle cuadrático O(N x M)
    banco_por_tipo_monto: dict[tuple[str, float], list[dict]] = defaultdict(list)
    for b in movimientos_banco:
      b_tipo = str(b.get("tipo", "CREDITO")).upper()
      monto_clave = round(limpiar_monto(b.get("monto_bs", 0)), 2)
      banco_por_tipo_monto[(b_tipo, monto_clave)].append(b)

    matched_pairs = []
    used_bank_ids = set()
    used_trans_ids = set()
    nivel_1_cnt = 0
    nivel_2_cnt = 0

    # PASADA 1: Match Exacto (Monto idéntico + Referencia completa)
    for t in transacciones:
      t_id = t["id"]
      if t_id in used_trans_ids:
        continue

      tipo_b_esperado = "DEBITO" if str(t.get("tipo", "Ingreso")) == "Egreso" else "CREDITO"
      monto_k = round(limpiar_monto(t.get("monto_bs", 0)), 2)
      for b in banco_por_tipo_monto.get((tipo_b_esperado, monto_k), []):
        b_id = b["id"]
        if b_id in used_bank_ids:
          continue

        if evaluar_coincidencia_candidato(t, b, nivel=1):
          matched_pairs.append((t_id, b_id, "NIVEL_1_EXACTO"))
          used_bank_ids.add(b_id)
          used_trans_ids.add(t_id)
          nivel_1_cnt += 1
          break

    # PASADA 2: Match por Sufijo BLINDADO (Monto + Sufijo + Ventana <= 5 días)
    for t in transacciones:
      t_id = t["id"]
      if t_id in used_trans_ids:
        continue

      tipo_b_esperado = "DEBITO" if str(t.get("tipo", "Ingreso")) == "Egreso" else "CREDITO"
      monto_k = round(limpiar_monto(t.get("monto_bs", 0)), 2)
      for b in banco_por_tipo_monto.get((tipo_b_esperado, monto_k), []):
        b_id = b["id"]
        if b_id in used_bank_ids:
          continue

        if evaluar_coincidencia_candidato(t, b, nivel=2):
          matched_pairs.append((t_id, b_id, "NIVEL_2_SUFIJO"))
          used_bank_ids.add(b_id)
          used_trans_ids.add(t_id)
          nivel_2_cnt += 1
          break

    # PASADA 3: Conciliación de Operaciones Cambiarias (FX: SELL_USD -> CREDITO, BUY_USD -> DEBITO)
    cursor.execute(
        f"""SELECT fx.* FROM fx_transactions fx
            WHERE {cond_neg}
              AND fx.id NOT IN (
                  SELECT COALESCE(fx_transaction_id, '') FROM movimientos_banco WHERE fx_transaction_id IS NOT NULL
              )
            ORDER BY fx.created_at ASC""",
        params_neg,
    )
    fx_pendientes = [dict(r) for r in cursor.fetchall()]
    matched_fx_pairs = []

    for fx in fx_pendientes:
      ref_fx = str(fx.get("reference_pago_movil") or "").strip()
      if not ref_fx:
        continue
      op_type = str(fx.get("operation_type", "")).upper()
      tipo_b_fx = "CREDITO" if op_type == "SELL_USD" else "DEBITO"
      monto_fx = round(limpiar_monto(fx.get("ves_amount", 0)), 2)
      fx_cand = {
          "fecha": str(fx.get("created_at", ""))[:10],
          "referencia": ref_fx,
          "referencia_sufijo": extraer_sufijo_referencia(ref_fx, 6),
          "monto_bs": monto_fx,
      }
      for nivel_eval in (1, 2):
        encontrado = False
        for b in banco_por_tipo_monto.get((tipo_b_fx, monto_fx), []):
          b_id = b["id"]
          if b_id in used_bank_ids:
            continue
          if evaluar_coincidencia_candidato(fx_cand, b, nivel=nivel_eval):
            matched_fx_pairs.append((fx["id"], b_id))
            used_bank_ids.add(b_id)
            if nivel_eval == 1:
              nivel_1_cnt += 1
            else:
              nivel_2_cnt += 1
            encontrado = True
            break
        if encontrado:
          break

    # Actualizaciones atómicas en SQLite
    fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ahora_iso = datetime.now().isoformat()

    for t_id, b_id, _ in matched_pairs:
      cursor.execute(
          """UPDATE transacciones
             SET estado_conciliacion = 'CONCILIADO', banco_movimiento_id = ?, fecha_conciliado = ?
             WHERE id = ?""",
          (b_id, fecha_ahora, t_id),
      )
      cursor.execute(
          """UPDATE movimientos_banco
             SET conciliado = 1, transaccion_id = ?
             WHERE id = ?""",
          (t_id, b_id),
      )

    for fx_id, b_id in matched_fx_pairs:
      cursor.execute(
          """UPDATE movimientos_banco
             SET conciliado = 1, fx_transaction_id = ?
             WHERE id = ?""",
          (fx_id, b_id),
      )

    # Sincronizar comisiones bancarias pendientes con la billetera bank_ves
    cursor.execute(
        f"""SELECT id, monto_bs FROM movimientos_banco
            WHERE es_comision = 1 AND (aplicado_tesoreria = 0 OR aplicado_tesoreria IS NULL)
              AND {cond_neg}""",
        params_neg,
    )
    comisiones_pend = cursor.fetchall()
    if comisiones_pend:
      asegurar_billeteras_negocio(cursor, negocio_id)
      cursor.execute(
          f"SELECT id, balance FROM wallets WHERE type = 'bank_ves' AND {cond_neg} LIMIT 1",
          params_neg,
      )
      row_w = cursor.fetchone()
      if row_w:
        w_id_ves = row_w["id"]
        bal_ves = float(row_w["balance"] or 0.0)
        for com_row in comisiones_pend:
          m_com = float(com_row["monto_bs"] or 0.0)
          if bal_ves >= m_com and m_com > 0:
            bal_ves = round(bal_ves - m_com, 2)
            cursor.execute(
                "UPDATE movimientos_banco SET aplicado_tesoreria = 1, conciliado = 1 WHERE id = ?",
                (com_row["id"],),
            )
        cursor.execute(
            "UPDATE wallets SET balance = ?, updated_at = ? WHERE id = ?",
            (bal_ves, ahora_iso, w_id_ves),
        )

    # Actualizar no acreditados
    for t in transacciones:
      if t["id"] not in used_trans_ids:
        cursor.execute(
            """UPDATE transacciones
               SET estado_conciliacion = 'NO_ACREDITADO'
               WHERE id = ? AND (estado_conciliacion = 'PENDIENTE' OR estado_conciliacion IS NULL)""",
            (t["id"],),
        )

    conn.commit()

    cursor.execute(
        f"""SELECT COUNT(*) FROM transacciones
            WHERE (estado_conciliacion IN ('NO_ACREDITADO', 'PENDIENTE') OR estado_conciliacion IS NULL)
              AND (moneda = 'VES' OR wallet_id = 'bank_ves' OR tipo_cobro = 'pago_movil')
              AND {cond_neg}""",
        params_neg,
    )
    no_acred_cnt = cursor.fetchone()[0]

    cursor.execute(
        f"""SELECT COUNT(*) FROM movimientos_banco
            WHERE (conciliado = 0 OR conciliado IS NULL) AND tipo = 'CREDITO'
              AND {cond_neg}""",
        params_neg,
    )
    huerfanos_cnt = cursor.fetchone()[0]

    return {
        "conciliados_nuevos": len(matched_pairs) + len(matched_fx_pairs),
        "nivel_1_exacto": nivel_1_cnt,
        "nivel_2_sufijo": nivel_2_cnt,
        "no_acreditados_total": no_acred_cnt,
        "abonos_huerfanos_total": huerfanos_cnt,
    }

  except Exception as e:
    conn.rollback()
    print(f"⚠️ Error en conciliación: {e}")
    return {"conciliados_nuevos": 0, "error": str(e)}
  finally:
    conn.close()


def reintentar_matching_individual(
    transaccion_id: int, nueva_referencia: str
) -> tuple[bool, str, dict | None]:
  """Reintenta el emparejamiento de una transacción individual contra movimientos bancarios huérfanos."""
  ref_limpia = str(nueva_referencia or "").strip()
  if not ref_limpia:
    return False, "La nueva referencia no puede estar vacía.", None

  sufijo = extraer_sufijo_referencia(ref_limpia, 6)
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()

  try:
    cursor.execute(
        "UPDATE transacciones SET referencia = ?, referencia_sufijo = ? WHERE"
        " id = ?",
        (ref_limpia, sufijo, transaccion_id),
    )
    cursor.execute("SELECT * FROM transacciones WHERE id = ?", (transaccion_id,))
    fila_t = cursor.fetchone()
    if not fila_t:
      return False, "Transacción no encontrada.", None

    t = dict(fila_t)
    t_monto = round(limpiar_monto(t.get("monto_bs", 0)), 2)
    t_neg_id = t.get("negocio_id") or _resolver_negocio_id_activo(cursor)
    cond_neg, params_neg = _condicion_negocio_sql(t_neg_id)
    tipo_b_esperado = "DEBITO" if str(t.get("tipo", "Ingreso")) == "Egreso" else "CREDITO"

    cursor.execute(
        f"""SELECT * FROM movimientos_banco
            WHERE (conciliado = 0 OR conciliado IS NULL)
              AND tipo = ?
              AND {cond_neg}""",
        [tipo_b_esperado, *params_neg],
    )
    banco_movs = [dict(r) for r in cursor.fetchall()]

    # Filtrar solo candidatos del mismo monto para acelerar búsqueda
    candidatos = [
        b
        for b in banco_movs
        if round(limpiar_monto(b.get("monto_bs", 0)), 2) == t_monto
    ]

    matched_b = None
    nivel_encontrado = None

    # Intentar Nivel 1
    for b in candidatos:
      if evaluar_coincidencia_candidato(t, b, nivel=1):
        matched_b = b
        nivel_encontrado = "Nivel 1 (Exacto)"
        break

    # Intentar Nivel 2
    if not matched_b:
      for b in candidatos:
        if evaluar_coincidencia_candidato(t, b, nivel=2):
          matched_b = b
          nivel_encontrado = "Nivel 2 (Sufijo)"
          break

    fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if matched_b:
      b_id = matched_b["id"]
      cursor.execute(
          """UPDATE transacciones
             SET estado_conciliacion = 'CONCILIADO', banco_movimiento_id = ?, fecha_conciliado = ?
             WHERE id = ?""",
          (b_id, fecha_ahora, transaccion_id),
      )
      cursor.execute(
          """UPDATE movimientos_banco
             SET conciliado = 1, transaccion_id = ?
             WHERE id = ?""",
          (transaccion_id, b_id),
      )
      conn.commit()
      return (
          True,
          f"✅ ¡Conciliado con éxito ({nivel_encontrado})! Emparejado con {matched_b['banco']} (Ref:"
          f" {matched_b['referencia']}, Bs. {matched_b['monto_bs']:,.2f}).",
          matched_b,
      )
    else:
      cursor.execute(
          "UPDATE transacciones SET estado_conciliacion = 'NO_ACREDITADO' WHERE"
          " id = ?",
          (transaccion_id,),
      )
      conn.commit()
      return (
          False,
          f"⚠️ Referencia actualizada a '{ref_limpia}', pero no se encontró"
          f" ningún abono por Bs. {t_monto:,.2f} dentro del rango de fechas."
          " Permanece No Acreditado.",
          None,
      )
  except Exception as e:
    conn.rollback()
    return False, f"Error en BD: {e}", None
  finally:
    conn.close()
