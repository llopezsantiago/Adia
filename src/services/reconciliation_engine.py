# src/services/reconciliation_engine.py
from collections import defaultdict
from datetime import datetime
import re
import sqlite3
from src.database.database import (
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
  """Motor de conciliación en cascada optimizado O(N + M) indexado por importe monetario."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()

  try:
    from src.core.session import SessionManager
    if negocio_id is None:
      negocio_id = SessionManager.obtener_negocio_id()

    query_t = """
      SELECT * FROM transacciones
      WHERE tipo = 'Ingreso' 
        AND (estado_conciliacion != 'CONCILIADO' OR estado_conciliacion IS NULL)
        AND (moneda = 'VES' OR wallet_id = 'bank_ves' OR tipo_cobro = 'pago_movil')
    """
    params_t = []
    if negocio_id is not None:
      query_t += " AND (negocio_id = ? OR negocio_id IS NULL)"
      params_t.append(negocio_id)
    query_t += " ORDER BY fecha ASC, id ASC"

    cursor.execute(query_t, params_t)
    transacciones = [dict(r) for r in cursor.fetchall()]

    query_banco = (
        "SELECT * FROM movimientos_banco WHERE (conciliado = 0 OR conciliado IS"
        " NULL) AND tipo = 'CREDITO'"
    )
    params_banco = []
    if negocio_id is not None:
      query_banco += " AND (negocio_id = ? OR negocio_id IS NULL)"
      params_banco.append(negocio_id)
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

    # Indexación O(M) por importe redondeado para evitar bucle cuadrático O(N x M)
    banco_por_monto: dict[float, list[dict]] = defaultdict(list)
    for b in movimientos_banco:
      monto_clave = round(limpiar_monto(b.get("monto_bs", 0)), 2)
      banco_por_monto[monto_clave].append(b)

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

      monto_k = round(limpiar_monto(t.get("monto_bs", 0)), 2)
      for b in banco_por_monto.get(monto_k, []):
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

      monto_k = round(limpiar_monto(t.get("monto_bs", 0)), 2)
      for b in banco_por_monto.get(monto_k, []):
        b_id = b["id"]
        if b_id in used_bank_ids:
          continue

        if evaluar_coincidencia_candidato(t, b, nivel=2):
          matched_pairs.append((t_id, b_id, "NIVEL_2_SUFIJO"))
          used_bank_ids.add(b_id)
          used_trans_ids.add(t_id)
          nivel_2_cnt += 1
          break

    # Actualizaciones atómicas en SQLite
    fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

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
        "SELECT COUNT(*) FROM transacciones WHERE estado_conciliacion ="
        " 'NO_ACREDITADO' AND tipo = 'Ingreso'"
        " AND (moneda = 'VES' OR wallet_id = 'bank_ves' OR tipo_cobro = 'pago_movil')"
    )
    no_acred_cnt = cursor.fetchone()[0]

    cursor.execute(
        "SELECT COUNT(*) FROM movimientos_banco WHERE (conciliado = 0 OR"
        " conciliado IS NULL) AND tipo = 'CREDITO'"
    )
    huerfanos_cnt = cursor.fetchone()[0]

    return {
        "conciliados_nuevos": len(matched_pairs),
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

    cursor.execute(
        "SELECT * FROM movimientos_banco WHERE (conciliado = 0 OR conciliado IS"
        " NULL) AND tipo = 'CREDITO'"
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
