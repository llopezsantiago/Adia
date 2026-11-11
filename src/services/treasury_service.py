# src/services/treasury_service.py
"""Servicio de Tesorería y Operaciones Cambiarias (FX) para Adia Mobile.

Gestiona las cuentas/billeteras locales (USD Efectivo, USD Digital, Bancos VES)
y las transacciones atómicas de compra y venta de divisas en arquitectura local-first.
"""

from datetime import datetime
import os
import sqlite3
from typing import Any
import uuid
from src.database.database import (
    DB_PATH,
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

def get_wallets_summary() -> WalletsSummaryList:
  """Retorna la lista de billeteras con sus balances y total consolidado por moneda.

  Retorna un objeto `list` enriquecido (WalletsSummaryList) compatible con iteraciones
  estándar (`for w in summary: ...`), con atributos `.total_usd`, `.total_ves` y método `.to_dict()`.
  """
  inicializar_bd()
  wallets_raw = obtener_todas_las_billeteras()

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


def get_treasury_summary() -> dict[str, Any]:
  """Retorna un diccionario estructurado con las billeteras y los totales consolidados."""
  return get_wallets_summary().to_dict()


def get_wallet_by_id(wallet_id: str) -> dict[str, Any] | None:
  """Busca una billetera por su ID (UUID) o por su tipo único (ej. 'cash_usd')."""
  if not wallet_id:
    return None
  return obtener_billetera_por_id(str(wallet_id).strip())


def validate_funds(wallet_id: str, amount: float) -> tuple[bool, str]:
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

  wallet = get_wallet_by_id(wallet_id)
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

  # 2. Conexión SQLite con control atómico explícito
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  conn.isolation_level = None  # Permitir control manual de transacciones (BEGIN IMMEDIATE)
  cursor = conn.cursor()

  try:
    cursor.execute("BEGIN IMMEDIATE;")

    # Obtener billetera de origen
    cursor.execute(
        "SELECT * FROM wallets WHERE id = ? OR type = ? LIMIT 1",
        (src_id_raw, src_id_raw),
    )
    row_src = cursor.fetchone()
    if not row_src:
      cursor.execute("ROLLBACK;")
      raise WalletNotFoundError(f"Billetera de origen '{source_wallet_id}' no encontrada.")

    # Obtener billetera de destino
    cursor.execute(
        "SELECT * FROM wallets WHERE id = ? OR type = ? LIMIT 1",
        (tgt_id_raw, tgt_id_raw),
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
            notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    cursor.execute(
        "SELECT * FROM wallets WHERE id = ? OR type = ? LIMIT 1",
        (str(wallet_id).strip(), str(wallet_id).strip()),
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
    cursor.execute(
        "SELECT * FROM wallets WHERE id = ? OR type = ? LIMIT 1",
        (str(wallet_id).strip(), str(wallet_id).strip()),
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


def list_fx_transactions(limit: int = 50) -> list[dict[str, Any]]:
  """Retorna el historial de transacciones cambiarias."""
  return obtener_transacciones_fx(limite=limit)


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
