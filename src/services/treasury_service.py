# src/services/treasury_service.py
"""Servicio de Tesorería y Operaciones Cambiarias (FX) para Adia Mobile.

Gestiona las cuentas/billeteras locales (USD Efectivo, USD Digital, Bancos VES)
y las transacciones atómicas de compra y venta de divisas en arquitectura local-first.
"""

from datetime import datetime
import os
import sqlite3
import threading
from typing import Any
import uuid
from src.database.database import (
    DB_PATH,
    _condicion_negocio_sql,
    _normalizar_wallet_key,
    _resolver_negocio_id_activo,
    asegurar_billeteras_negocio,
    inicializar_bd,
    obtener_billetera_por_id,
    obtener_conexion_bd,
    obtener_todas_las_billeteras,
    obtener_transacciones_fx,
)


# ==========================================
# EXCEPCIONES ESPECÍFICAS DE TESORERÍA
# ==========================================

class TreasuryError(Exception):
  """Excepción base para errores en el módulo de tesorería."""
  pass


class InsufficientFundsError(TreasuryError, ValueError):
  """Se lanza cuando una billetera no tiene fondos suficientes para una salida."""
  pass


class WalletNotFoundError(TreasuryError, KeyError):
  """Se lanza cuando se referencia una billetera inexistente."""
  pass


class InvalidOperationError(TreasuryError, ValueError):
  """Se lanza cuando los parámetros de la operación cambiaria o montos son inválidos."""
  pass


# ==========================================
# ESTRUCTURAS DE DATOS DE TESORERÍA
# ==========================================

class WalletsSummaryList(list):
  """Lista de billeteras que expone atributos consolidados de totales por moneda."""

  def __init__(self, wallets: list[dict[str, Any]], total_usd: float, total_ves: float):
    super().__init__(wallets)
    self.total_usd = round(float(total_usd), 2)
    self.total_ves = round(float(total_ves), 2)
    self.totals = {
        "total_usd": self.total_usd,
        "total_ves": self.total_ves,
    }

  def to_dict(self) -> dict[str, Any]:
    return {
        "wallets": list(self),
        "total_usd": self.total_usd,
        "total_ves": self.total_ves,
        "totals": self.totals,
    }


# ==========================================
# MÉTODOS PÚBLICOS DEL SERVICIO
# ==========================================

def _tiene_jwt_activo() -> bool:
  try:
    from src.core.session import SessionManager
    return bool(SessionManager.obtener_access_token())
  except Exception:
    return False


def _asegurar_tabla_sync_billeteras(cursor) -> None:
  """Crea la cola persistente de movimientos de billetera pendientes por sincronizar."""
  cursor.execute(
      """
      CREATE TABLE IF NOT EXISTS pending_wallet_sync (
          idempotency_key TEXT PRIMARY KEY,
          negocio_id INTEGER NOT NULL DEFAULT 1,
          wallet_type TEXT NOT NULL,
          tipo_movimiento TEXT NOT NULL,
          monto REAL NOT NULL,
          notas TEXT DEFAULT '',
          permitir_negativo INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL
      )
      """
  )


def _encolar_movimiento_pendiente(
    *,
    idempotency_key: str,
    negocio_id: int,
    wallet_type: str,
    tipo_movimiento: str,
    monto: float,
    notas: str = "",
    permitir_negativo: bool = False,
) -> None:
  try:
    inicializar_bd()
    conn = obtener_conexion_bd()
    try:
      cur = conn.cursor()
      _asegurar_tabla_sync_billeteras(cur)
      cur.execute(
          """
          INSERT OR IGNORE INTO pending_wallet_sync (
              idempotency_key, negocio_id, wallet_type, tipo_movimiento,
              monto, notas, permitir_negativo, created_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
          """,
          (
              idempotency_key,
              int(negocio_id or 1),
              wallet_type,
              tipo_movimiento,
              round(float(monto), 2),
              str(notas or "")[:240],
              1 if permitir_negativo else 0,
              datetime.now().isoformat(),
          ),
      )
      conn.commit()
    finally:
      conn.close()
  except Exception as exc:
    print(f"⚠️ Error encolando movimiento pendiente de billetera: {exc}")


def drenar_cola_billeteras_pendientes(negocio_id: int | None = None) -> int:
  """Reintenta subir a PostgreSQL los movimientos de billetera encolados. Retorna cuántos siguen pendientes."""
  if not _tiene_jwt_activo():
    return 0
  try:
    from src.api import facturacion_client as api_fact
    inicializar_bd()
    conn = obtener_conexion_bd(row_factory=True)
    try:
      cur = conn.cursor()
      _asegurar_tabla_sync_billeteras(cur)
      neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cur)
      cur.execute(
          "SELECT * FROM pending_wallet_sync WHERE negocio_id = ? ORDER BY created_at ASC",
          (int(neg_activo or 1),),
      )
      pendientes = [dict(r) for r in cur.fetchall()]
    finally:
      conn.close()

    if not pendientes:
      return 0

    restantes = 0
    for item in pendientes:
      ikey = str(item["idempotency_key"])
      try:
        res = api_fact.registrar_movimiento_billetera_remoto(
            wallet_type=str(item["wallet_type"]),
            tipo_movimiento=str(item["tipo_movimiento"]),
            monto=f"{float(item['monto']):.2f}",
            notas=str(item.get("notas") or ""),
            permitir_negativo=bool(item.get("permitir_negativo")),
            idempotency_key=ikey,
        )
        status_c = int(res.get("status_code") or 0)
        if res.get("ok") or status_c in (400, 422):
          conn_d = obtener_conexion_bd()
          try:
            conn_d.execute("DELETE FROM pending_wallet_sync WHERE idempotency_key = ?", (ikey,))
            conn_d.commit()
          finally:
            conn_d.close()
        else:
          restantes += 1
      except Exception:
        restantes += 1
    return restantes
  except Exception as exc:
    print(f"⚠️ Aviso drenando cola de billeteras: {exc}")
    return 1


def _sync_movimiento_remoto_bg(
    wallet_type: str,
    tipo_movimiento: str,
    monto: float,
    notas: str = "",
    *,
    negocio_id: int | None = None,
    permitir_negativo: bool = False,
) -> None:
  """Encola el movimiento en SQLite y lo replica a `/api/v1/tesoreria/movimiento` en segundo plano."""
  if not _tiene_jwt_activo():
    return
  ikey = str(uuid.uuid4())
  try:
    from src.core.session import SessionManager
    ses = SessionManager.obtener_sesion() or {}
    neg_id = negocio_id if negocio_id is not None else int(ses.get("negocio_id") or 1)
  except Exception:
    neg_id = negocio_id or 1

  _encolar_movimiento_pendiente(
      idempotency_key=ikey,
      negocio_id=int(neg_id or 1),
      wallet_type=wallet_type,
      tipo_movimiento=tipo_movimiento,
      monto=monto,
      notas=notas,
      permitir_negativo=permitir_negativo,
  )

  def _run():
    drenar_cola_billeteras_pendientes(negocio_id=int(neg_id or 1))

  threading.Thread(target=_run, daemon=True).start()


def sincronizar_tesoreria_desde_nube(limit_fx: int = 50, negocio_id: int | None = None) -> bool:
  """Descarga saldos de billeteras e historial FX desde `/api/v1/tesoreria/resumen` y los refleja en SQLite local."""
  if not _tiene_jwt_activo():
    return False
  try:
    # 1. Subir primero cualquier movimiento local pendiente para no pisar saldo offline
    pendientes_sin_subir = drenar_cola_billeteras_pendientes(negocio_id=negocio_id)
    if pendientes_sin_subir > 0:
      return False

    from src.api import facturacion_client as api_fact
    res = api_fact.obtener_resumen_tesoreria_remoto(limit_fx=limit_fx)
    if not res.get("ok") or not isinstance(res.get("data"), dict):
      return False
    data = res["data"]
    wallets_rem = data.get("wallets") or []
    fx_rem = data.get("fx_transactions") or []

    inicializar_bd()
    conn = obtener_conexion_bd(row_factory=True)
    conn.isolation_level = None
    cursor = conn.cursor()
    try:
      cursor.execute("BEGIN IMMEDIATE;")
      neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
      asegurar_billeteras_negocio(cursor, neg_activo)
      cond_w, params_w = _condicion_negocio_sql(neg_activo)

      # Mapear tipo -> id local de billetera y sincronizar saldos desde la nube
      cursor.execute(f"SELECT id, type FROM wallets WHERE {cond_w}", params_w)
      tipo_a_id = {str(r["type"]): str(r["id"]) for r in cursor.fetchall()}
      ahora_iso = datetime.now().isoformat()

      for w in wallets_rem:
        w_tipo = str(w.get("type") or "").strip()
        w_bal = round(float(w.get("balance") or 0.0), 2)
        if w_tipo in tipo_a_id:
          cursor.execute(
              "UPDATE wallets SET balance = ?, updated_at = ? WHERE id = ?",
              (w_bal, ahora_iso, tipo_a_id[w_tipo]),
          )
        elif w_tipo:
          nuevo_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"adia:{neg_activo or 1}:{w_tipo}"))
          cursor.execute(
              """INSERT OR REPLACE INTO wallets (id, name, type, currency, balance, updated_at, negocio_id)
                 VALUES (?, ?, ?, ?, ?, ?, ?)""",
              (
                  nuevo_id,
                  str(w.get("name") or w_tipo),
                  w_tipo,
                  str(w.get("currency") or "VES"),
                  w_bal,
                  ahora_iso,
                  neg_activo or 1,
              ),
          )
          tipo_a_id[w_tipo] = nuevo_id

      # Upsert del historial FX remoto en SQLite local (evita duplicados gracias a id UUID)
      for tx in fx_rem:
        tx_id = str(tx.get("id") or "").strip()
        if not tx_id:
          continue
        src_tipo = str(tx.get("source_wallet_type") or tx.get("source_wallet_id") or "")
        tgt_tipo = str(tx.get("target_wallet_type") or tx.get("target_wallet_id") or "")
        src_loc = tipo_a_id.get(src_tipo, src_tipo)
        tgt_loc = tipo_a_id.get(tgt_tipo, tgt_tipo)
        cursor.execute(
            """
            INSERT OR REPLACE INTO fx_transactions (
                id, operation_type, usd_amount, exchange_rate, ves_amount,
                source_wallet_id, target_wallet_id, reference_pago_movil,
                notes, created_at, negocio_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tx_id,
                str(tx.get("operation_type") or "BUY_USD"),
                round(float(tx.get("usd_amount") or 0.0), 2),
                float(tx.get("exchange_rate") or 0.0),
                round(float(tx.get("ves_amount") or 0.0), 2),
                src_loc,
                tgt_loc,
                str(tx.get("reference_pago_movil") or "") or None,
                str(tx.get("notes") or "") or None,
                str(tx.get("created_at") or ahora_iso),
                neg_activo or 1,
            ),
        )

      cursor.execute("COMMIT;")
      return True
    except Exception:
      try:
        cursor.execute("ROLLBACK;")
      except Exception:
        pass
      return False
    finally:
      conn.close()
  except Exception as exc:
    print(f"⚠️ Aviso al sincronizar tesorería desde la nube: {exc}")
    return False


def get_wallets_summary(negocio_id: int | None = None) -> WalletsSummaryList:
  """Retorna la lista de billeteras con sus balances y total consolidado por moneda.

  Retorna un objeto `list` enriquecido (WalletsSummaryList) compatible con iteraciones
  estándar (`for w in summary: ...`), con atributos `.total_usd`, `.total_ves` y método `.to_dict()`.
  """
  inicializar_bd()
  wallets_raw = obtener_todas_las_billeteras(negocio_id=negocio_id)

  total_usd = 0.0
  total_ves = 0.0

  for w in wallets_raw:
    bal = round(float(w.get("balance", 0.0) or 0.0), 2)
    w["balance"] = bal
    if w.get("currency") == "USD":
      total_usd += bal
    elif w.get("currency") == "VES":
      total_ves += bal

  total_usd = round(total_usd, 2)
  total_ves = round(total_ves, 2)

  for w in wallets_raw:
    w["total_consolidated_currency"] = (
        total_usd if w.get("currency") == "USD" else total_ves
    )

  return WalletsSummaryList(wallets_raw, total_usd=total_usd, total_ves=total_ves)


def get_treasury_summary(negocio_id: int | None = None) -> dict[str, Any]:
  """Retorna un diccionario estructurado con las billeteras y los totales consolidados."""
  return get_wallets_summary(negocio_id=negocio_id).to_dict()


def get_wallet_by_id(wallet_id: str, negocio_id: int | None = None) -> dict[str, Any] | None:
  """Busca una billetera por su ID (UUID) o por su tipo único (ej. 'cash_usd')."""
  if not wallet_id:
    return None
  return obtener_billetera_por_id(str(wallet_id).strip(), negocio_id=negocio_id)


def validate_funds(wallet_id: str, amount: float, negocio_id: int | None = None) -> tuple[bool, str]:
  """Valida si una billetera existe y dispone de saldo suficiente para un egreso.

  Retorna:
      (True, "Mensaje explicativo") si hay fondos suficientes.
      (False, "Motivo del rechazo") si el saldo es insuficiente o hay error.
  """
  if not wallet_id:
    return False, "Debe especificar un identificador de billetera."

  try:
    monto_flt = round(float(amount), 2)
  except (ValueError, TypeError):
    return False, "El monto a validar debe ser un valor numérico válido."

  if monto_flt <= 0:
    return False, "El monto a validar debe ser mayor a 0.00."

  wallet = get_wallet_by_id(wallet_id, negocio_id=negocio_id)
  if not wallet:
    return False, f"Billetera con identificador '{wallet_id}' no encontrada."

  balance = round(float(wallet.get("balance", 0.0) or 0.0), 2)
  currency = wallet.get("currency", "")
  nombre = wallet.get("name", "Billetera")

  if balance < monto_flt:
    return (
        False,
        f"Fondos insuficientes en '{nombre}'. Saldo disponible: {balance:,.2f} {currency}, requerido: {monto_flt:,.2f} {currency}.",
    )

  return (
      True,
      f"Fondos suficientes en '{nombre}'. Saldo disponible: {balance:,.2f} {currency}.",
  )


def register_fx_transaction(
    operation_type: str,
    usd_amount: float,
    exchange_rate: float,
    source_wallet_id: str,
    target_wallet_id: str,
    notes: str | None = None,
    reference_pago_movil: str | None = None,
    negocio_id: int | None = None,
) -> dict[str, Any]:
  """Ejecuta una operación cambiaria de Compra o Venta de Divisas de forma atómica.

  Reglas de negocio:
  - BUY_USD: Compra de USD. La empresa entrega VES (`source_wallet`) y recibe USD (`target_wallet`).
  - SELL_USD: Venta de USD. La empresa entrega USD (`source_wallet`) y recibe VES (`target_wallet`).

  Garantías ACID:
  - Se ejecuta en una transacción inmediata SQLite (`BEGIN IMMEDIATE ... COMMIT`).
  - Valida disponibilidad estricta de fondos en la billetera de origen antes de debitar.
  - Actualiza atómicamente el saldo de origen (débito) y destino (crédito).
  - Inserta el asiento contable inmutable en `fx_transactions`.
  - Si alguna verificación falla o ocurre un error, revierte la transacción (`ROLLBACK`)
    y lanza una excepción explicativa (`InsufficientFundsError`, `WalletNotFoundError`, etc.).
  """
  # 1. Normalización y validación de tipos
  op_tipo = str(operation_type or "").strip().upper()
  if op_tipo not in ("BUY_USD", "SELL_USD"):
    raise InvalidOperationError(
        f"Tipo de operación inválido: '{operation_type}'. Debe ser 'BUY_USD' o 'SELL_USD'."
    )

  try:
    usd_val = round(float(usd_amount), 2)
  except (ValueError, TypeError):
    raise InvalidOperationError("El monto en USD debe ser un número válido.")

  try:
    tasa_val = float(exchange_rate)
  except (ValueError, TypeError):
    raise InvalidOperationError("La tasa de cambio (exchange_rate) debe ser un número válido.")

  if usd_val <= 0:
    raise InvalidOperationError("El monto en USD debe ser estrictamente mayor a 0.00.")

  if tasa_val <= 0:
    raise InvalidOperationError("La tasa de cambio debe ser estrictamente mayor a 0.00.")

  ves_val = round(usd_val * tasa_val, 2)
  if ves_val <= 0:
    raise InvalidOperationError("El monto resultante en VES debe ser mayor a 0.00.")

  src_id_raw = str(source_wallet_id or "").strip()
  tgt_id_raw = str(target_wallet_id or "").strip()

  if not src_id_raw or not tgt_id_raw:
    raise InvalidOperationError("Debe indicar tanto la billetera de origen como la de destino.")

  # 1.5. Si hay sesión JWT activa, ejecutar primero en el servidor PostgreSQL (fuente multi-dispositivo)
  if _tiene_jwt_activo():
    try:
      from src.api import facturacion_client as api_fact
      _, src_tipo_api = _normalizar_wallet_key(src_id_raw)
      _, tgt_tipo_api = _normalizar_wallet_key(tgt_id_raw)
      res_rem = api_fact.registrar_fx_remoto(
          operation_type=op_tipo,
          usd_amount=f"{usd_val:.2f}",
          exchange_rate=f"{tasa_val:.6f}",
          source_wallet_type=src_tipo_api,
          target_wallet_type=tgt_tipo_api,
          notes=str(notes or "").strip(),
          reference_pago_movil=str(reference_pago_movil or "").strip(),
      )
      if res_rem.get("ok") and isinstance(res_rem.get("data"), dict):
        tx_srv = res_rem["data"]
        sincronizar_tesoreria_desde_nube(negocio_id=negocio_id)
        return {
            "success": True,
            "id": str(tx_srv.get("id") or ""),
            "transaction_id": str(tx_srv.get("id") or ""),
            "operation_type": op_tipo,
            "usd_amount": round(float(tx_srv.get("usd_amount") or usd_val), 2),
            "exchange_rate": float(tx_srv.get("exchange_rate") or tasa_val),
            "ves_amount": round(float(tx_srv.get("ves_amount") or ves_val), 2),
            "source_wallet_id": str(tx_srv.get("source_wallet_type") or src_tipo_api),
            "source_wallet_name": str(tx_srv.get("source_wallet_name") or src_tipo_api),
            "target_wallet_id": str(tx_srv.get("target_wallet_type") or tgt_tipo_api),
            "target_wallet_name": str(tx_srv.get("target_wallet_name") or tgt_tipo_api),
            "reference_pago_movil": tx_srv.get("reference_pago_movil") or reference_pago_movil,
            "notes": tx_srv.get("notes") or notes,
            "created_at": str(tx_srv.get("created_at") or datetime.now().isoformat()),
            "negocio_id": negocio_id or 1,
        }
      status_rem = int(res_rem.get("status_code") or 0)
      if status_rem in (400, 403, 409, 422):
        err_rem = str(res_rem.get("error") or "Operación FX rechazada por el servidor.")
        if "insuficient" in err_rem.lower() or "saldo" in err_rem.lower():
          raise InsufficientFundsError(err_rem)
        raise InvalidOperationError(err_rem)
    except (InsufficientFundsError, InvalidOperationError):
      raise
    except Exception as exc_fx_rem:
      print(f"⚠️ Fallback local en operación FX (sin enlace al servidor): {exc_fx_rem}")

  # 2. Conexión SQLite con control atómico explícito
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  conn.isolation_level = None  # Permitir control manual de transacciones (BEGIN IMMEDIATE)
  cursor = conn.cursor()

  try:
    cursor.execute("BEGIN IMMEDIATE;")

    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    asegurar_billeteras_negocio(cursor, neg_activo)
    cond_w, params_w = _condicion_negocio_sql(neg_activo)
    src_raw, src_type = _normalizar_wallet_key(src_id_raw)
    tgt_raw, tgt_type = _normalizar_wallet_key(tgt_id_raw)

    # Obtener billetera de origen
    cursor.execute(
        f"SELECT * FROM wallets WHERE (id = ? OR type = ?) AND {cond_w} LIMIT 1",
        [src_raw, src_type, *params_w],
    )
    row_src = cursor.fetchone()
    if not row_src:
      cursor.execute("ROLLBACK;")
      raise WalletNotFoundError(f"Billetera de origen '{source_wallet_id}' no encontrada.")

    # Obtener billetera de destino
    cursor.execute(
        f"SELECT * FROM wallets WHERE (id = ? OR type = ?) AND {cond_w} LIMIT 1",
        [tgt_raw, tgt_type, *params_w],
    )
    row_tgt = cursor.fetchone()
    if not row_tgt:
      cursor.execute("ROLLBACK;")
      raise WalletNotFoundError(f"Billetera de destino '{target_wallet_id}' no encontrada.")

    src_id = str(row_src["id"])
    tgt_id = str(row_tgt["id"])

    if src_id == tgt_id:
      cursor.execute("ROLLBACK;")
      raise InvalidOperationError(
          "La billetera de origen y destino no pueden ser la misma cuenta."
      )

    src_curr = str(row_src["currency"]).upper()
    tgt_curr = str(row_tgt["currency"]).upper()
    src_name = str(row_src["name"])
    tgt_name = str(row_tgt["name"])

    # 3. Validación de monedas según la operación
    if op_tipo == "BUY_USD":
      # Compra de USD: Se pagan VES y se reciben USD
      if src_curr != "VES":
        cursor.execute("ROLLBACK;")
        raise InvalidOperationError(
            f"Operación 'BUY_USD' inválida: la billetera de origen debe ser en VES "
            f"(para pagar Bs. {ves_val:,.2f}), pero '{src_name}' opera en {src_curr}."
        )
      if tgt_curr != "USD":
        cursor.execute("ROLLBACK;")
        raise InvalidOperationError(
            f"Operación 'BUY_USD' inválida: la billetera de destino debe ser en USD "
            f"(para recibir ${usd_val:,.2f}), pero '{tgt_name}' opera en {tgt_curr}."
        )
      debit_amount = ves_val
      credit_amount = usd_val
      debit_curr = "VES"
      credit_curr = "USD"

    else:  # SELL_USD
      # Venta de USD: Se entregan USD y se reciben VES
      if src_curr != "USD":
        cursor.execute("ROLLBACK;")
        raise InvalidOperationError(
            f"Operación 'SELL_USD' inválida: la billetera de origen debe ser en USD "
            f"(para entregar ${usd_val:,.2f}), pero '{src_name}' opera en {src_curr}."
        )
      if tgt_curr != "VES":
        cursor.execute("ROLLBACK;")
        raise InvalidOperationError(
            f"Operación 'SELL_USD' inválida: la billetera de destino debe ser en VES "
            f"(para recibir Bs. {ves_val:,.2f}), pero '{tgt_name}' opera en {tgt_curr}."
        )
      debit_amount = usd_val
      credit_amount = ves_val
      debit_curr = "USD"
      credit_curr = "VES"

    # 4. Validación de fondos disponibles en origen
    src_balance = round(float(row_src["balance"] or 0.0), 2)
    if src_balance < debit_amount:
      cursor.execute("ROLLBACK;")
      raise InsufficientFundsError(
          f"Fondos insuficientes en '{src_name}'. "
          f"Saldo disponible: {src_balance:,.2f} {debit_curr}, "
          f"monto requerido: {debit_amount:,.2f} {debit_curr}."
      )

    # 5. Ejecución atómica de débitos y créditos
    ahora_iso = datetime.now().isoformat()
    new_src_balance = round(src_balance - debit_amount, 2)
    tgt_balance = round(float(row_tgt["balance"] or 0.0), 2)
    new_tgt_balance = round(tgt_balance + credit_amount, 2)

    cursor.execute(
        "UPDATE wallets SET balance = ?, updated_at = ? WHERE id = ?",
        (new_src_balance, ahora_iso, src_id),
    )
    cursor.execute(
        "UPDATE wallets SET balance = ?, updated_at = ? WHERE id = ?",
        (new_tgt_balance, ahora_iso, tgt_id),
    )

    # 6. Registro de la transacción cambiaria inmutable
    tx_id = str(uuid.uuid4())
    ref_pm = str(reference_pago_movil).strip() if reference_pago_movil else None
    notas_limpias = str(notes).strip() if notes else None

    cursor.execute(
        """
        INSERT INTO fx_transactions (
            id, operation_type, usd_amount, exchange_rate, ves_amount,
            source_wallet_id, target_wallet_id, reference_pago_movil,
            notes, created_at, negocio_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            tx_id,
            op_tipo,
            usd_val,
            tasa_val,
            ves_val,
            src_id,
            tgt_id,
            ref_pm,
            notas_limpias,
            ahora_iso,
            neg_activo or 1,
        ),
    )

    cursor.execute("COMMIT;")

    return {
        "success": True,
        "id": tx_id,
        "transaction_id": tx_id,
        "operation_type": op_tipo,
        "usd_amount": usd_val,
        "exchange_rate": tasa_val,
        "ves_amount": ves_val,
        "source_wallet_id": src_id,
        "source_wallet_name": src_name,
        "source_currency": src_curr,
        "source_previous_balance": src_balance,
        "source_new_balance": new_src_balance,
        "target_wallet_id": tgt_id,
        "target_wallet_name": tgt_name,
        "target_currency": tgt_curr,
        "target_previous_balance": tgt_balance,
        "target_new_balance": new_tgt_balance,
        "reference_pago_movil": ref_pm,
        "notes": notas_limpias,
        "created_at": ahora_iso,
        "negocio_id": neg_activo or 1,
    }

  except (TreasuryError, ValueError):
    # Ya gestionaron su propio ROLLBACK
    raise
  except Exception as ex:
    try:
      cursor.execute("ROLLBACK;")
    except Exception:
      pass
    raise TreasuryError(f"Fallo crítico al registrar operación cambiaria FX: {ex}") from ex
  finally:
    conn.close()


def deposit_funds(
    wallet_id: str,
    amount: float,
    notes: str | None = None,
    negocio_id: int | None = None,
) -> dict[str, Any]:
  """Ingresa fondos a una billetera (por ejemplo, cobro de comprobante o apertura de caja)."""
  if not wallet_id:
    raise InvalidOperationError("Debe indicar la billetera receptora.")

  try:
    monto_flt = round(float(amount), 2)
  except (ValueError, TypeError):
    raise InvalidOperationError("El monto a depositar debe ser numérico.")

  if monto_flt <= 0:
    raise InvalidOperationError("El monto a depositar debe ser mayor a 0.00.")

  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  conn.isolation_level = None
  cursor = conn.cursor()

  try:
    cursor.execute("BEGIN IMMEDIATE;")
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    asegurar_billeteras_negocio(cursor, neg_activo)
    cond_w, params_w = _condicion_negocio_sql(neg_activo)
    raw_id, tipo_eq = _normalizar_wallet_key(wallet_id)

    cursor.execute(
        f"SELECT * FROM wallets WHERE (id = ? OR type = ?) AND {cond_w} LIMIT 1",
        [raw_id, tipo_eq, *params_w],
    )
    row = cursor.fetchone()
    if not row:
      cursor.execute("ROLLBACK;")
      raise WalletNotFoundError(f"Billetera '{wallet_id}' no encontrada.")

    w_id = str(row["id"])
    prev_bal = round(float(row["balance"] or 0.0), 2)
    new_bal = round(prev_bal + monto_flt, 2)
    ahora_iso = datetime.now().isoformat()

    cursor.execute(
        "UPDATE wallets SET balance = ?, updated_at = ? WHERE id = ?",
        (new_bal, ahora_iso, w_id),
    )
    cursor.execute("COMMIT;")
    _sync_movimiento_remoto_bg(
        str(row["type"]),
        "DEPOSIT",
        monto_flt,
        str(notes or ""),
        negocio_id=neg_activo,
    )

    return {
        "success": True,
        "wallet_id": w_id,
        "wallet_name": row["name"],
        "currency": row["currency"],
        "previous_balance": prev_bal,
        "deposited_amount": monto_flt,
        "new_balance": new_bal,
        "notes": notes,
        "updated_at": ahora_iso,
    }
  except Exception:
    try:
      cursor.execute("ROLLBACK;")
    except Exception:
      pass
    raise
  finally:
    conn.close()


def withdraw_funds(
    wallet_id: str,
    amount: float,
    notes: str | None = None,
    negocio_id: int | None = None,
) -> dict[str, Any]:
  """Retira fondos de una billetera (por ejemplo, egreso o pago de proveedor)."""
  if not wallet_id:
    raise InvalidOperationError("Debe indicar la billetera de origen.")

  try:
    monto_flt = round(float(amount), 2)
  except (ValueError, TypeError):
    raise InvalidOperationError("El monto a retirar debe ser numérico.")

  if monto_flt <= 0:
    raise InvalidOperationError("El monto a retirar debe ser mayor a 0.00.")

  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  conn.isolation_level = None
  cursor = conn.cursor()

  try:
    cursor.execute("BEGIN IMMEDIATE;")
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    asegurar_billeteras_negocio(cursor, neg_activo)
    cond_w, params_w = _condicion_negocio_sql(neg_activo)
    raw_id, tipo_eq = _normalizar_wallet_key(wallet_id)

    cursor.execute(
        f"SELECT * FROM wallets WHERE (id = ? OR type = ?) AND {cond_w} LIMIT 1",
        [raw_id, tipo_eq, *params_w],
    )
    row = cursor.fetchone()
    if not row:
      cursor.execute("ROLLBACK;")
      raise WalletNotFoundError(f"Billetera '{wallet_id}' no encontrada.")

    w_id = str(row["id"])
    prev_bal = round(float(row["balance"] or 0.0), 2)
    if prev_bal < monto_flt:
      cursor.execute("ROLLBACK;")
      raise InsufficientFundsError(
          f"Fondos insuficientes en '{row['name']}'. Saldo: {prev_bal:,.2f} {row['currency']}, requerido: {monto_flt:,.2f}."
      )
    new_bal = round(prev_bal - monto_flt, 2)
    ahora_iso = datetime.now().isoformat()

    cursor.execute(
        "UPDATE wallets SET balance = ?, updated_at = ? WHERE id = ?",
        (new_bal, ahora_iso, w_id),
    )
    cursor.execute("COMMIT;")
    _sync_movimiento_remoto_bg(
        str(row["type"]),
        "WITHDRAW",
        monto_flt,
        str(notes or ""),
        negocio_id=neg_activo,
    )

    return {
        "success": True,
        "wallet_id": w_id,
        "wallet_name": row["name"],
        "currency": row["currency"],
        "previous_balance": prev_bal,
        "withdrawn_amount": monto_flt,
        "new_balance": new_bal,
        "notes": notes,
        "updated_at": ahora_iso,
    }
  except Exception:
    try:
      cursor.execute("ROLLBACK;")
    except Exception:
      pass
    raise
  finally:
    conn.close()


def reversar_cobro_en_caja_local(
    *,
    payment_id: str,
    payment_method: str,
    currency: str,
    amount_bs: float | str,
    amount_currency: float | str,
    reference: str = "",
    bank_or_channel: str = "",
    reason: str = "",
    negocio_id: int | None = None,
) -> tuple[bool, str]:
  """Registra el egreso compensatorio y descuenta la billetera local SQLite al reversar un cobro remoto.

  Nunca lanza excepción para no interrumpir un reverso ya confirmado en el servidor fiscal.
  """
  try:
    from src.core.session import SessionManager
    from src.database.database import guardar_transaccion

    from src.utils.bcv_module import obtener_tasas_bcv_cache
    from src.utils.currency_input import formatear_monto_ve

    pm = str(payment_method or "pago_movil").strip().lower()
    curr = str(currency or "VES").strip().upper()
    m_bs = round(float(amount_bs or 0), 2)
    m_curr = round(float(amount_currency or 0), 2)
    t_usd_bcv, _ = obtener_tasas_bcv_cache()
    m_usd_equiv = (
        round(m_bs / t_usd_bcv, 2)
        if (curr == "EUR" and m_bs > 0 and t_usd_bcv > 0)
        else (m_curr if m_curr > 0 else (round(m_bs / t_usd_bcv, 2) if t_usd_bcv > 0 else m_bs))
    )

    if pm in ("cash_usd", "efectivo_usd", "efectivo_eur") or (curr != "VES" and "efectivo" in pm):
      wallet_id = "cash_usd"
      moneda_tx = "USD"
      monto_retiro = m_usd_equiv
      banco_tx = bank_or_channel.strip() or "Efectivo USD"
    elif pm in ("digital_usd", "zelle", "binance", "paypal") or (curr != "VES"):
      wallet_id = "digital_usd"
      moneda_tx = "USD"
      monto_retiro = m_usd_equiv
      banco_tx = bank_or_channel.strip() or "Zelle / Digital USD"
    elif pm in ("cash_ves", "efectivo_bs", "efectivo_ves"):
      wallet_id = "cash_ves"
      moneda_tx = "VES"
      monto_retiro = m_bs
      banco_tx = bank_or_channel.strip() or "Efectivo Bs."
    else:
      wallet_id = "bank_ves"
      moneda_tx = "VES"
      monto_retiro = m_bs
      banco_tx = bank_or_channel.strip() or "Banco / Pago Móvil"

    if monto_retiro <= 0:
      return False, "monto en cero"

    sesion = SessionManager.obtener_sesion() or {}
    neg_id = negocio_id if negocio_id is not None else sesion.get("negocio_id")
    ref_rev = f"REV-{str(payment_id or '').replace('-', '')[:10].upper()}"
    desc_rev = f"Reverso de cobro ({reference or 'S/R'}) · {reason.strip()}".strip()

    res_w = withdraw_funds(
        wallet_id=wallet_id,
        amount=monto_retiro,
        notes=desc_rev[:120],
        negocio_id=neg_id,
    )
    guardar_transaccion({
        "fecha": datetime.now().strftime("%Y-%m-%d"),
        "referencia": ref_rev,
        "origen": "Reverso Facturación",
        "monto_bs": m_bs,
        "monto_usd": m_curr if moneda_tx == "USD" else 0.0,
        "moneda": moneda_tx,
        "banco": banco_tx,
        "tipo": "Egreso",
        "categoria": "Reverso de Cobro",
        "descripcion": desc_rev[:180],
        "negocio_id": neg_id,
        "creado_por_id": sesion.get("usuario_id"),
        "creado_por_rol": sesion.get("rol", "ADMIN"),
        "wallet_id": wallet_id,
        "tipo_cobro": pm,
    })
    simb = "$" if res_w.get("currency") == "USD" else "Bs."
    return True, f"Caja {res_w.get('wallet_name', wallet_id)} ajustada ({simb} {formatear_monto_ve(res_w.get('new_balance', 0))})"
  except InsufficientFundsError as exc_f:
    return False, f"Caja local sin saldo suficiente para descontar automáticamente ({exc_f})"
  except Exception as exc:
    return False, f"Ajuste manual sugerido en caja local ({exc})"


def list_fx_transactions(limit: int = 50, negocio_id: int | None = None) -> list[dict[str, Any]]:
  """Retorna el historial de transacciones cambiarias."""
  return obtener_transacciones_fx(limite=limit, negocio_id=negocio_id)


def backup_database(destination_path: str) -> bool:
  """Genera una copia de seguridad consistente de la base de datos SQLite actual.

  Utiliza la API online backup de SQLite (conn.backup), garantizando que las páginas
  en memoria y las transacciones activas en modo WAL se sincronicen de forma atómica.
  Valida que `PRAGMA integrity_check` retorne 'ok' en la base de datos resultante.
  """
  if not destination_path:
    return False

  try:
    inicializar_bd()
    dest_dir = os.path.dirname(os.path.abspath(destination_path))
    if dest_dir and not os.path.exists(dest_dir):
      os.makedirs(dest_dir, exist_ok=True)

    # 1. Conexión de origen y volcado de páginas WAL
    src_conn = obtener_conexion_bd()
    try:
      try:
        src_conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
      except Exception:
        pass

      # 2. Respaldo atómico a la conexión de destino
      dst_conn = sqlite3.connect(destination_path)
      try:
        src_conn.backup(dst_conn)
      finally:
        dst_conn.close()
    finally:
      src_conn.close()

    # 3. Verificación de integridad PRAGMA integrity_check
    check_conn = sqlite3.connect(destination_path)
    try:
      cursor = check_conn.cursor()
      cursor.execute("PRAGMA integrity_check;")
      res = cursor.fetchone()
      if res and res[0] == "ok":
        return True
    finally:
      check_conn.close()

    return False
  except Exception as ex:
    print(f"⚠️ Error al crear copia de seguridad de base de datos: {ex}")
    return False
