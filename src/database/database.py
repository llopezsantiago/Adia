# src/database/database.py
import os
import re
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime

# Ruta absoluta canónica compatible con Android (FLET_APP_STORAGE_DATA) y escritorio
def obtener_ruta_bd() -> str:
  storage_app = (os.environ.get("FLET_APP_STORAGE_DATA") or "").strip()
  if storage_app:
    try:
      os.makedirs(storage_app, exist_ok=True)
      if os.path.isdir(storage_app) and os.access(storage_app, os.W_OK):
        return os.path.join(storage_app, "transacciones_local.db")
    except Exception:
      pass
  db_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
  if os.path.isdir(db_dir) and os.access(db_dir, os.W_OK):
    return os.path.join(db_dir, "transacciones_local.db")
  return os.path.join(tempfile.gettempdir(), "transacciones_local.db")

DB_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DEFAULT_DB_PATH_INIT = obtener_ruta_bd()
DB_PATH = _DEFAULT_DB_PATH_INIT

_bd_inicializada = False

# Billeteras maestras sembradas por defecto en el módulo de Tesorería
DEFAULT_WALLETS = [
    {
        "id": "e1280414-e6b7-532d-b0d8-ab52a56aa8bb",
        "name": "Caja Efectivo USD",
        "type": "cash_usd",
        "currency": "USD",
        "balance": 0.0,
    },
    {
        "id": "ca708537-134f-5183-b432-a16281087f11",
        "name": "Zelle / Digital",
        "type": "digital_usd",
        "currency": "USD",
        "balance": 0.0,
    },
    {
        "id": "4087c3c5-917c-5da1-b3a1-16c12094f031",
        "name": "Bancos Pago Móvil",
        "type": "bank_ves",
        "currency": "VES",
        "balance": 0.0,
    },
]


def sembrar_billeteras_default(cursor: sqlite3.Cursor):
  """Siembra de forma segura e idempotente las 3 billeteras maestras de tesorería si no existen."""
  ahora_iso = datetime.now().isoformat()
  for w in DEFAULT_WALLETS:
    cursor.execute(
        "SELECT id FROM wallets WHERE (type = ? OR id = ?) AND (negocio_id IS NULL OR negocio_id = 1)",
        (w["type"], w["id"]),
    )
    if not cursor.fetchone():
      cursor.execute(
          """INSERT OR IGNORE INTO wallets (id, name, type, currency, balance, updated_at, negocio_id)
             VALUES (?, ?, ?, ?, ?, ?, 1)""",
          (w["id"], w["name"], w["type"], w["currency"], w["balance"], ahora_iso),
      )


def _resolver_negocio_id_activo(cursor: sqlite3.Cursor = None) -> int | None:
  """Resuelve el negocio_id de la sesión activa local sin abrir otra conexión si ya hay cursor."""
  try:
    if cursor is not None:
      cursor.execute("SELECT negocio_id FROM sesion_activa LIMIT 1")
      row = cursor.fetchone()
      if row:
        val = row[0] if not isinstance(row, sqlite3.Row) else row["negocio_id"]
        return int(val) if val is not None else None
      return None
    conn = obtener_conexion_bd()
    try:
      c = conn.cursor()
      c.execute("SELECT negocio_id FROM sesion_activa LIMIT 1")
      row = c.fetchone()
      return int(row[0]) if row and row[0] is not None else None
    finally:
      conn.close()
  except Exception:
    return None


def _condicion_negocio_sql(negocio_id: int | None, alias: str = "") -> tuple[str, list]:
  """Genera cláusula SQL y parámetros de aislamiento multi-tenant (compatible con negocio 1 / legacy NULL)."""
  pref = f"{alias}." if alias else ""
  if negocio_id is None or int(negocio_id) <= 1:
    return f"({pref}negocio_id IS NULL OR {pref}negocio_id = 1)", []
  return f"{pref}negocio_id = ?", [int(negocio_id)]


def asegurar_billeteras_negocio(cursor: sqlite3.Cursor, negocio_id: int | None) -> bool:
  """Garantiza que existan las 3 billeteras maestras para el negocio indicado."""
  if negocio_id is None or int(negocio_id) <= 1:
    sembrar_billeteras_default(cursor)
    return False

  neg_int = int(negocio_id)
  ahora_iso = datetime.now().isoformat()
  creadas = False
  for w in DEFAULT_WALLETS:
    cursor.execute(
        "SELECT id FROM wallets WHERE type = ? AND negocio_id = ? LIMIT 1",
        (w["type"], neg_int),
    )
    if not cursor.fetchone():
      w_id_neg = f"{w['id']}-neg-{neg_int}"
      cursor.execute(
          """INSERT OR IGNORE INTO wallets (id, name, type, currency, balance, updated_at, negocio_id)
             VALUES (?, ?, ?, ?, 0.0, ?, ?)""",
          (w_id_neg, w["name"], w["type"], w["currency"], ahora_iso, neg_int),
      )
      creadas = True
  return creadas



def obtener_conexion_bd(row_factory: bool = False) -> sqlite3.Connection:
  """Crea una conexión SQLite segura con timeout extendido (30s), modo WAL y claves foráneas activas."""
  ruta_bd = DB_PATH if DB_PATH != _DEFAULT_DB_PATH_INIT else obtener_ruta_bd()
  conn = sqlite3.connect(ruta_bd, timeout=30.0)
  if row_factory:
    conn.row_factory = sqlite3.Row
  conn.execute("PRAGMA journal_mode = WAL;")
  conn.execute("PRAGMA synchronous = NORMAL;")
  conn.execute("PRAGMA foreign_keys = ON;")
  conn.execute("PRAGMA cache_size = -8000;")
  conn.execute("PRAGMA temp_store = MEMORY;")
  return conn


def limpiar_monto(valor) -> float:
  """Normaliza de forma estricta cualquier representación numérica o monetaria a float."""
  if valor is None:
    return 0.0
  if isinstance(valor, (int, float)):
    return float(valor)
  s = str(valor).strip()
  if not s:
    return 0.0

  for token in ["Bs.", "Bs", "US$", "$", "€", "EUR", "USD", "VES", "VEF"]:
    s = s.replace(token, "")
  s = s.strip()

  es_negativo = False
  if s.startswith("(") and s.endswith(")"):
    es_negativo = True
    s = s[1:-1].strip()
  elif s.endswith("-"):
    es_negativo = True
    s = s[:-1].strip()
  elif s.startswith("-"):
    es_negativo = True
    s = s[1:].strip()

  if "." in s and "," in s:
    if s.rfind(",") > s.rfind("."):
      # Formato venezolano: 1.250,50 -> 1250.50
      s = s.replace(".", "").replace(",", ".")
    else:
      # Formato americano: 1,250.50 -> 1250.50
      s = s.replace(",", "")
  elif "," in s:
    s = s.replace(",", ".")

  s = re.sub(r"[^\d.]", "", s)
  try:
    num = float(s)
    return -num if es_negativo else num
  except ValueError:
    return 0.0


# Alias descriptivo para análisis numérico local de montos y tasas
parse_monto_local = limpiar_monto


def extraer_sufijo_referencia(referencia: str, longitud: int = 6) -> str:
  """Extrae los últimos dígitos de la referencia para matching por sufijo."""
  if not referencia:
    return ""
  s = str(referencia).strip()
  if s.endswith(".0"):
    s = s[:-2]
  solo_digitos = re.sub(r"\D", "", s)
  if not solo_digitos:
    return ""
  return (
      solo_digitos[-longitud:] if len(solo_digitos) >= longitud else solo_digitos
  )


def inicializar_bd(forzar: bool = False):
  """Ejecuta las migraciones DDL una sola vez en el ciclo de vida de la aplicación."""
  global _bd_inicializada
  if _bd_inicializada and not forzar:
    return

  conn = None
  try:
    conn = obtener_conexion_bd()
    cursor = conn.cursor()

    # 1. Tabla de comprobantes / transacciones (Vía A)
    cursor.execute("""
            CREATE TABLE IF NOT EXISTS transacciones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha TEXT,
                referencia TEXT,
                referencia_sufijo TEXT DEFAULT '',
                origen TEXT,
                monto_bs REAL,
                monto_usd REAL,
                banco TEXT,
                tipo TEXT,
                categoria TEXT,
                moneda TEXT DEFAULT 'USD',
                descripcion TEXT DEFAULT '',
                estado_conciliacion TEXT DEFAULT 'PENDIENTE',
                banco_movimiento_id INTEGER,
                fecha_conciliado TEXT,
                wallet_id TEXT DEFAULT NULL,
                tipo_cobro TEXT DEFAULT 'pago_movil'
            )
        """)

    # 2. Tabla de configuración persistente
    cursor.execute("""
            CREATE TABLE IF NOT EXISTS configuracion (
                clave TEXT PRIMARY KEY,
                valor TEXT
            )
        """)

    # 3. Tabla de movimientos bancarios oficiales (Vía B)
    cursor.execute("""
            CREATE TABLE IF NOT EXISTS movimientos_banco (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha TEXT,
                referencia TEXT,
                referencia_sufijo TEXT DEFAULT '',
                descripcion TEXT DEFAULT '',
                monto_bs REAL,
                tipo TEXT,
                banco TEXT,
                saldo_posterior REAL DEFAULT NULL,
                es_comision INTEGER DEFAULT 0,
                conciliado INTEGER DEFAULT 0,
                transaccion_id INTEGER,
                fecha_carga TEXT,
                FOREIGN KEY (transaccion_id) REFERENCES transacciones(id)
            )
        """)

    # Migraciones para columnas nuevas en movimientos_banco
    cursor.execute("PRAGMA table_info(movimientos_banco)")
    cols_mb = [col[1] for col in cursor.fetchall()]
    if "saldo_posterior" not in cols_mb:
      cursor.execute(
          "ALTER TABLE movimientos_banco ADD COLUMN saldo_posterior REAL DEFAULT NULL"
      )
    if "es_comision" not in cols_mb:
      cursor.execute(
          "ALTER TABLE movimientos_banco ADD COLUMN es_comision INTEGER DEFAULT 0"
      )
    if "negocio_id" not in cols_mb:
      cursor.execute(
          "ALTER TABLE movimientos_banco ADD COLUMN negocio_id INTEGER DEFAULT NULL"
      )
    if "fx_transaction_id" not in cols_mb:
      cursor.execute(
          "ALTER TABLE movimientos_banco ADD COLUMN fx_transaction_id TEXT DEFAULT NULL"
      )
    if "aplicado_tesoreria" not in cols_mb:
      cursor.execute(
          "ALTER TABLE movimientos_banco ADD COLUMN aplicado_tesoreria INTEGER DEFAULT 0"
      )

    # Migraciones para tabla transacciones
    cursor.execute("PRAGMA table_info(transacciones)")
    cols_t = [col[1] for col in cursor.fetchall()]
    if "referencia_sufijo" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN referencia_sufijo TEXT DEFAULT ''"
      )
    if "estado_conciliacion" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN estado_conciliacion TEXT DEFAULT 'PENDIENTE'"
      )
    if "banco_movimiento_id" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN banco_movimiento_id INTEGER"
      )
    if "fecha_conciliado" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN fecha_conciliado TEXT"
      )
    if "negocio_id" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN negocio_id INTEGER DEFAULT NULL"
      )
    if "creado_por_id" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN creado_por_id INTEGER DEFAULT NULL"
      )
    if "creado_por_rol" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN creado_por_rol TEXT DEFAULT 'ADMIN'"
      )
    if "fecha_registro" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN fecha_registro TEXT DEFAULT ''"
      )
    cursor.execute(
        "UPDATE transacciones SET fecha_registro = fecha WHERE fecha_registro IS NULL OR fecha_registro = ''"
    )
    if "wallet_id" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN wallet_id TEXT DEFAULT NULL"
      )
    if "tipo_cobro" not in cols_t:
      cursor.execute(
          "ALTER TABLE transacciones ADD COLUMN tipo_cobro TEXT DEFAULT 'pago_movil'"
      )
    cursor.execute("""
        UPDATE transacciones 
        SET tipo_cobro = CASE
            WHEN wallet_id = 'cash_usd' OR LOWER(banco) LIKE '%efectivo%' OR (moneda = 'USD' AND LOWER(banco) LIKE '%caja%') THEN 'cash_usd'
            WHEN wallet_id = 'digital_usd' OR LOWER(banco) LIKE '%zelle%' OR LOWER(banco) LIKE '%paypal%' OR LOWER(banco) LIKE '%binance%' OR LOWER(banco) LIKE '%zinli%' THEN 'digital_usd'
            ELSE 'pago_movil'
        END
        WHERE tipo_cobro IS NULL OR tipo_cobro = ''
    """)

    # 4. Tabla de negocios / comercios
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS negocios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre_comercio TEXT NOT NULL,
            rif TEXT NOT NULL UNIQUE,
            codigo_vinculacion TEXT NOT NULL UNIQUE,
            direccion TEXT DEFAULT '',
            telefono TEXT DEFAULT '',
            creado_en TEXT NOT NULL
        )
    """)

    # 5. Tabla de administradores / dueños de negocio
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS usuarios_admin (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            negocio_id INTEGER NOT NULL,
            nombre TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            rol TEXT NOT NULL DEFAULT 'ADMIN',
            activo INTEGER DEFAULT 1,
            creado_en TEXT NOT NULL,
            ultimo_acceso TEXT,
            FOREIGN KEY (negocio_id) REFERENCES negocios(id) ON DELETE CASCADE
        )
    """)

    # 6. Tabla de empleados / operadores
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS empleados (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            negocio_id INTEGER NOT NULL,
            nombre TEXT NOT NULL,
            pin_hash TEXT NOT NULL,
            rol TEXT NOT NULL DEFAULT 'EMPLEADO',
            activo INTEGER DEFAULT 1,
            creado_en TEXT NOT NULL,
            ultimo_acceso TEXT,
            FOREIGN KEY (negocio_id) REFERENCES negocios(id) ON DELETE CASCADE
        )
    """)

    # 7. Tabla de sesión activa persistente local (Singleton)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sesion_activa (
            token_sesion TEXT PRIMARY KEY,
            tipo_usuario TEXT NOT NULL,
            usuario_id INTEGER NOT NULL,
            negocio_id INTEGER NOT NULL,
            nombre_usuario TEXT NOT NULL,
            email_o_alias TEXT,
            codigo_negocio TEXT NOT NULL,
            nombre_negocio TEXT NOT NULL,
            rol TEXT NOT NULL,
            fecha_inicio TEXT NOT NULL,
            fecha_expiracion TEXT,
            access_token TEXT DEFAULT '',
            refresh_token TEXT DEFAULT '',
            FOREIGN KEY (negocio_id) REFERENCES negocios(id) ON DELETE CASCADE
        )
    """)
    for _col_ses in ("access_token", "refresh_token"):
      try:
        cursor.execute(f"ALTER TABLE sesion_activa ADD COLUMN {_col_ses} TEXT DEFAULT ''")
      except sqlite3.OperationalError:
        pass

    # 8. Tabla de billeteras / cuentas de tesorería
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS wallets (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('cash_usd', 'digital_usd', 'bank_ves')),
            currency TEXT NOT NULL CHECK(currency IN ('USD', 'VES')),
            balance REAL DEFAULT 0.0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            negocio_id INTEGER DEFAULT NULL
        )
    """)
    cursor.execute("PRAGMA table_info(wallets)")
    cols_w = [col[1] for col in cursor.fetchall()]
    if "negocio_id" not in cols_w:
      cursor.execute(
          "ALTER TABLE wallets ADD COLUMN negocio_id INTEGER DEFAULT NULL"
      )

    # 9. Tabla de transacciones cambiarias / compra-venta de divisas (FX)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS fx_transactions (
            id TEXT PRIMARY KEY,
            operation_type TEXT NOT NULL CHECK(operation_type IN ('BUY_USD', 'SELL_USD')),
            usd_amount REAL NOT NULL,
            exchange_rate REAL NOT NULL,
            ves_amount REAL NOT NULL,
            source_wallet_id TEXT REFERENCES wallets(id),
            target_wallet_id TEXT REFERENCES wallets(id),
            reference_pago_movil TEXT NULL,
            notes TEXT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            negocio_id INTEGER DEFAULT NULL
        )
    """)
    cursor.execute("PRAGMA table_info(fx_transactions)")
    cols_fx = [col[1] for col in cursor.fetchall()]
    if "negocio_id" not in cols_fx:
      cursor.execute(
          "ALTER TABLE fx_transactions ADD COLUMN negocio_id INTEGER DEFAULT NULL"
      )

    # Índices optimizados
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_ref_neg ON transacciones(referencia, negocio_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_neg_id ON transacciones(negocio_id, id DESC)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_banco_ref_monto ON movimientos_banco(referencia, monto_bs, fecha)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_sufijo ON transacciones(referencia_sufijo)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_monto ON transacciones(monto_bs)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_fecha ON transacciones(fecha)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_negocio ON transacciones(negocio_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_creador ON transacciones(creado_por_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_fecha_reg ON transacciones(fecha_registro)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_banco_sufijo ON movimientos_banco(referencia_sufijo)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_banco_monto ON movimientos_banco(monto_bs)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_banco_fecha ON movimientos_banco(fecha)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_banco_inst ON movimientos_banco(banco)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_negocios_cod ON negocios(codigo_vinculacion)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_admin_email ON usuarios_admin(email)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_empleados_neg ON empleados(negocio_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trans_wallet_id ON transacciones(wallet_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_wallets_type ON wallets(type)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_wallets_currency ON wallets(currency)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_fx_created_at ON fx_transactions(created_at)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_fx_source_wallet ON fx_transactions(source_wallet_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_fx_target_wallet ON fx_transactions(target_wallet_id)"
    )

    # Migración de sembrado de billeteras maestras por defecto si no existen
    sembrar_billeteras_default(cursor)

    conn.commit()
    _bd_inicializada = True
  except Exception as e:
    print(f"⚠️ Error al inicializar BD: {e}")
  finally:
    if conn:
      conn.close()


def obtener_configuracion(clave: str, default: str = "") -> str:
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute("SELECT valor FROM configuracion WHERE clave = ?", (clave,))
    fila = cursor.fetchone()
    return fila[0] if fila else default
  except Exception:
    return default
  finally:
    conn.close()


def guardar_configuracion(clave: str, valor: str) -> bool:
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        """
        INSERT INTO configuracion (clave, valor) VALUES (?, ?)
        ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor
    """,
        (clave, str(valor)),
    )
    conn.commit()
    return True
  except Exception as e:
    conn.rollback()
    print(f"⚠️ Error al guardar configuración: {e}")
    return False
  finally:
    conn.close()


def verificar_duplicado_transaccion(datos: dict) -> tuple[bool, str]:
  """Pre-valida en solo lectura si una transacción sería rechazada por duplicado en SQLite.

  Permite abortar ANTES de conciliar en el servidor fiscal y evitar descuadres caja vs. factura.
  Retorna `(es_duplicada, mensaje_error)`.
  """
  inicializar_bd()
  ref_ingresada = str(datos.get("referencia", "")).strip()
  if not ref_ingresada:
    return False, ""
  monto_bs = limpiar_monto(datos.get("monto_bs", 0))
  monto_usd = limpiar_monto(datos.get("monto_usd", 0))
  banco = str(datos.get("banco", "Banco de Venezuela")).strip()
  fecha = str(datos.get("fecha") or "").strip() or datetime.now().strftime("%Y-%m-%d")
  tipo = str(datos.get("tipo", "Ingreso")).strip()
  descripcion = str(datos.get("descripcion", "")).strip()

  ref_digits = re.sub(r"\D", "", ref_ingresada)
  es_prefijo_auto = ref_ingresada.upper().startswith(("EFEC-", "DIG-"))
  es_ref_significativa = bool(
      ref_digits
      and not es_prefijo_auto
      and set(ref_digits) != {"0"}
      and ref_ingresada not in ["0", "-", "N/A", "S/R", "000000000000000"]
  )
  negocio_id = datos.get("negocio_id")
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    if negocio_id is None:
      negocio_id = _resolver_negocio_id_activo(cursor)
    cond_neg, params_neg = _condicion_negocio_sql(negocio_id)
    if es_ref_significativa:
      cursor.execute(
          f"""SELECT id FROM transacciones
             WHERE referencia = ? AND (banco = ? OR (abs(monto_bs - ?) < 0.001 AND abs(monto_usd - ?) < 0.001 AND fecha = ?))
             AND {cond_neg}""",
          [ref_ingresada, banco, monto_bs, monto_usd, fecha, *params_neg],
      )
      if cursor.fetchone():
        return (
            True,
            f"⚠️ ¡Rechazado! La referencia '{ref_ingresada}' de {banco} ya fue registrada"
            " previamente para este comprobante.",
        )
    elif not es_prefijo_auto:
      cursor.execute(
          f"""SELECT id FROM transacciones
             WHERE abs(monto_bs - ?) < 0.001 AND abs(monto_usd - ?) < 0.001 AND fecha = ? AND descripcion = ? AND tipo = ?
             AND {cond_neg}""",
          [monto_bs, monto_usd, fecha, descripcion, tipo, *params_neg],
      )
      if cursor.fetchone():
        monto_txt = f"Bs. {monto_bs:,.2f}" if monto_bs > 0 else f"${monto_usd:,.2f}"
        return (
            True,
            f"⚠️ ¡Rechazado! Ya existe un registro de {tipo} por {monto_txt} en fecha {fecha} con la misma descripción.",
        )
    return False, ""
  finally:
    conn.close()


def guardar_transaccion(datos: dict) -> tuple[bool, str]:
  """Inserta un comprobante o transacción con validación financiera de duplicados blindada."""
  inicializar_bd()
  ref_ingresada = str(datos.get("referencia", "")).strip()
  monto_bs = limpiar_monto(datos.get("monto_bs", 0))
  monto_usd = limpiar_monto(datos.get("monto_usd", 0))
  moneda = str(datos.get("moneda", "USD")).upper().strip()
  banco = str(datos.get("banco", "Banco de Venezuela")).strip()
  wallet_id = str(datos.get("wallet_id") or "").strip() or None
  tipo_cobro = str(datos.get("tipo_cobro") or "").strip()
  if not tipo_cobro:
    if moneda == "USD" or "efectivo" in banco.lower() or wallet_id == "cash_usd":
      tipo_cobro = "cash_usd"
    elif "zelle" in banco.lower() or wallet_id == "digital_usd":
      tipo_cobro = "digital_usd"
    else:
      tipo_cobro = "pago_movil"

  if not ref_ingresada:
    if moneda == "USD" or tipo_cobro in ("cash_usd", "digital_usd") or "efectivo" in banco.lower() or "zelle" in banco.lower():
      prefijo = "EFEC" if (tipo_cobro == "cash_usd" or "efectivo" in banco.lower()) else "DIG"
      ref_ingresada = f"{prefijo}-{datetime.now().strftime('%y%m%d%H%M%S')}"
    else:
      return False, "⚠️ La referencia no puede estar vacía."

  if monto_bs <= 0 and monto_usd <= 0:
    return False, "⚠️ El monto debe ser mayor a cero."

  fecha = (
      str(datos.get("fecha") or "").strip()
      or datetime.now().strftime("%Y-%m-%d")
  )
  tipo = str(datos.get("tipo", "Ingreso")).strip()
  categoria = str(datos.get("categoria", "General")).strip()
  descripcion = str(datos.get("descripcion", "")).strip()
  origen = str(datos.get("origen", "No especificado")).strip()
  sufijo = extraer_sufijo_referencia(ref_ingresada)

  # Criterio financiero de unicidad:
  # Solo validar unicidad estricta si la referencia es un número significativo y no un prefijo autogenerado
  ref_digits = re.sub(r"\D", "", ref_ingresada)
  es_prefijo_auto = ref_ingresada.upper().startswith(("EFEC-", "DIG-"))
  es_ref_significativa = bool(
      ref_digits
      and not es_prefijo_auto
      and set(ref_digits) != {"0"}
      and ref_ingresada not in ["0", "-", "N/A", "S/R", "000000000000000"]
  )

  negocio_id = datos.get("negocio_id")
  creado_por_id = datos.get("creado_por_id")
  creado_por_rol = str(datos.get("creado_por_rol", "ADMIN")).strip().upper()
  fecha_reg = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    if negocio_id is None:
      negocio_id = _resolver_negocio_id_activo(cursor)
    cond_neg, params_neg = _condicion_negocio_sql(negocio_id)

    if es_ref_significativa:
      # Si tiene dígitos significativos, verificar si ya fue registrada para el mismo banco y negocio
      # o si coincide exactamente en referencia, monto, fecha y negocio
      cursor.execute(
          f"""SELECT id FROM transacciones 
             WHERE referencia = ? AND (banco = ? OR (abs(monto_bs - ?) < 0.001 AND abs(monto_usd - ?) < 0.001 AND fecha = ?))
             AND {cond_neg}""",
          [ref_ingresada, banco, monto_bs, monto_usd, fecha, *params_neg],
      )
      if cursor.fetchone():
        return (
            False,
            f"⚠️ ¡Rechazado! La referencia '{ref_ingresada}' de {banco} ya fue registrada"
            " previamente para este comprobante.",
        )
    elif not es_prefijo_auto:
      # Para referencias genéricas (efectivo sin ref, ceros), evitar duplicados por colisión exacta de concepto, fecha, monto y negocio
      cursor.execute(
          f"""SELECT id FROM transacciones 
             WHERE abs(monto_bs - ?) < 0.001 AND abs(monto_usd - ?) < 0.001 AND fecha = ? AND descripcion = ? AND tipo = ?
             AND {cond_neg}""",
          [monto_bs, monto_usd, fecha, descripcion, tipo, *params_neg],
      )
      if cursor.fetchone():
        monto_txt = f"Bs. {monto_bs:,.2f}" if monto_bs > 0 else f"${monto_usd:,.2f}"
        return (
            False,
            f"⚠️ ¡Rechazado! Ya existe un registro de {tipo} por {monto_txt} en fecha {fecha} con la misma descripción.",
        )

    cursor.execute(
        """
            INSERT INTO transacciones (
                fecha, referencia, referencia_sufijo, origen, monto_bs, monto_usd,
                banco, tipo, categoria, moneda, descripcion, estado_conciliacion,
                negocio_id, creado_por_id, creado_por_rol, fecha_registro, wallet_id,
                tipo_cobro
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDIENTE', ?, ?, ?, ?, ?, ?)
        """,
        (
            fecha,
            ref_ingresada,
            sufijo,
            origen,
            monto_bs,
            monto_usd,
            banco,
            tipo,
            categoria,
            moneda,
            descripcion,
            negocio_id,
            creado_por_id,
            creado_por_rol,
            fecha_reg,
            wallet_id,
            tipo_cobro,
        ),
    )
    conn.commit()

    # Replicar en segundo plano a la nube para que el Dueño u otros dispositivos la vean sin bloquear la UI
    try:
      from src.core.session import SessionManager
      sesion = SessionManager.obtener_sesion() or {}
      codigo_negocio = datos.get("codigo_negocio") or sesion.get("codigo_negocio")
      if not codigo_negocio and negocio_id:
        info_n = obtener_negocio_por_id(negocio_id)
        if info_n:
          codigo_negocio = info_n.get("codigo_vinculacion")
      if codigo_negocio:
        cloud_payload = {
            "codigo_negocio": codigo_negocio,
            "fecha": fecha,
            "referencia": ref_ingresada,
            "referencia_sufijo": sufijo,
            "origen": origen,
            "monto_bs": monto_bs,
            "monto_usd": monto_usd,
            "moneda": moneda,
            "banco": banco,
            "tipo": tipo,
            "categoria": categoria,
            "descripcion": descripcion,
            "estado_conciliacion": "PENDIENTE",
            "creado_por_nombre": sesion.get("nombre_usuario", "Operador"),
            "creado_por_rol": creado_por_rol,
            "wallet_id": wallet_id,
            "tipo_cobro": tipo_cobro,
        }
        def _sync_tx_bg(pl):
          try:
            import src.services.cloud_sync_service as cloud_sync
            cloud_sync.sincronizar_transaccion_cloud(pl)
          except Exception as e_c:
            print(f"⚠️ Aviso al sincronizar transacción con la nube: {e_c}")

        threading.Thread(target=_sync_tx_bg, args=(cloud_payload,), daemon=True).start()
    except Exception as e_cloud:
      print(f"⚠️ Aviso al preparar sincronización en la nube: {e_cloud}")

    return True, "✅ Transacción guardada con éxito."
  except Exception as e:
    conn.rollback()
    return False, f"⚠️ Error al guardar en BD: {e}"
  finally:
    conn.close()


def eliminar_transaccion_por_referencia(
    referencia: str, banco: str = None, negocio_id: int | None = None
) -> bool:
  """Elimina una transacción (utilizado para reversión compensatoria si falla el impacto en tesorería)."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    sql = "DELETE FROM transacciones WHERE referencia = ?"
    params = [referencia]
    if banco:
      sql += " AND banco = ?"
      params.append(banco)
    if negocio_id is not None:
      cond_neg, params_neg = _condicion_negocio_sql(negocio_id)
      sql += f" AND {cond_neg}"
      params.extend(params_neg)
    cursor.execute(sql, params)
    conn.commit()
    return cursor.rowcount > 0
  except Exception as e:
    conn.rollback()
    print(f"⚠️ Error al revertir transacción '{referencia}': {e}")
    return False
  finally:
    conn.close()


def obtener_todas_las_transacciones(negocio_id: int | None = None):
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    if negocio_id is not None:
      cond_neg, params_neg = _condicion_negocio_sql(negocio_id)
      cursor.execute(
          f"SELECT * FROM transacciones WHERE {cond_neg} ORDER BY id DESC",
          params_neg,
      )
    else:
      cursor.execute("SELECT * FROM transacciones ORDER BY id DESC")
    return [dict(f) for f in cursor.fetchall()]
  except Exception as e:
    print(f"⚠️ Error al consultar transacciones: {e}")
    return []
  finally:
    conn.close()


def insertar_movimientos_banco_lote(movimientos: list, negocio_id: int | None = None) -> int:
  """Inserta una lista de movimientos bancarios evitando duplicados de forma estricta,
  aislando por negocio_id y descontando comisiones bancarias de la billetera bank_ves."""
  if not movimientos:
    return 0
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  nuevos = 0
  fecha_actual = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
  ahora_iso = datetime.now().isoformat()

  try:
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)

    for m in movimientos:
      ref = str(m.get("referencia", "")).strip()
      monto = limpiar_monto(m.get("monto_bs", 0))
      fecha = str(m.get("fecha", "")).strip()
      banco = str(m.get("banco", "")).strip()
      tipo = str(m.get("tipo", "CREDITO")).upper()
      desc = str(m.get("descripcion", "")).strip()
      suf = m.get("referencia_sufijo") or extraer_sufijo_referencia(ref)
      saldo_post = m.get("saldo_posterior")
      es_com = 1 if m.get("es_comision") else 0
      m_neg_id = m.get("negocio_id") if m.get("negocio_id") is not None else (neg_activo or 1)

      if monto <= 0:
        continue

      cond_neg, params_neg = _condicion_negocio_sql(m_neg_id)

      # FILTRO ANTI-DUPLICADOS BLINDADO POR NEGOCIO:
      ref_digits = re.sub(r"\D", "", ref)
      es_significativa = bool(
          ref
          and ref_digits
          and set(ref_digits) != {"0"}
          and ref not in ["0", "000000000000000", "-", "N/A"]
      )

      if es_significativa:
        cursor.execute(
            f"""SELECT id FROM movimientos_banco
               WHERE referencia = ? AND abs(monto_bs - ?) < 0.001 AND fecha = ? AND {cond_neg}""",
            [ref, monto, fecha, *params_neg],
        )
      else:
        cursor.execute(
            f"""SELECT id FROM movimientos_banco
               WHERE abs(monto_bs - ?) < 0.001 AND fecha = ? AND descripcion = ? AND {cond_neg}""",
            [monto, fecha, desc, *params_neg],
        )

      if cursor.fetchone():
        continue

      cursor.execute(
          """INSERT INTO movimientos_banco (
              fecha, referencia, referencia_sufijo, descripcion, monto_bs, tipo, banco,
              saldo_posterior, es_comision, conciliado, fecha_carga, negocio_id, aplicado_tesoreria
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
          (fecha, ref, suf, desc, monto, tipo, banco, saldo_post, es_com, 1 if es_com == 1 else 0, fecha_actual, m_neg_id),
      )
      nuevos += 1

    # Aplicar comisiones bancarias pendientes una sola vez de forma unificada por negocio
    aplicar_comisiones_bancarias_pendientes(cursor, neg_activo or 1)

    conn.commit()
    return nuevos
  except Exception as e:
    conn.rollback()
    print(f"⚠️ Error al insertar extracto en lote: {e}")
    return 0
  finally:
    conn.close()


def aplicar_comisiones_bancarias_pendientes(cursor, negocio_id: int | None = None) -> int:
  """Descuenta de la billetera bank_ves las comisiones bancarias certificadas aún no aplicadas."""
  neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
  cond_neg, params_neg = _condicion_negocio_sql(neg_activo)
  cursor.execute(
      f"""SELECT id, monto_bs FROM movimientos_banco
          WHERE es_comision = 1 AND (aplicado_tesoreria = 0 OR aplicado_tesoreria IS NULL)
            AND {cond_neg}""",
      params_neg,
  )
  comisiones_pend = cursor.fetchall()
  if not comisiones_pend:
    return 0

  asegurar_billeteras_negocio(cursor, neg_activo)
  cursor.execute(
      f"SELECT id, balance FROM wallets WHERE type = 'bank_ves' AND {cond_neg} LIMIT 1",
      params_neg,
  )
  row_w = cursor.fetchone()
  if not row_w:
    return 0

  w_id_ves = row_w[0]
  bal_ves = float(row_w[1] or 0.0)
  aplicadas = 0
  ahora_iso = datetime.now().isoformat()
  for com_row in comisiones_pend:
    com_id = com_row[0]
    m_com = float(com_row[1] or 0.0)
    if bal_ves >= m_com and m_com > 0:
      bal_ves = round(bal_ves - m_com, 2)
      cursor.execute(
          "UPDATE movimientos_banco SET aplicado_tesoreria = 1, conciliado = 1 WHERE id = ?",
          (com_id,),
      )
      aplicadas += 1

  if aplicadas > 0:
    cursor.execute(
        "UPDATE wallets SET balance = ?, updated_at = ? WHERE id = ?",
        (bal_ves, ahora_iso, w_id_ves),
    )
  return aplicadas


def purgar_movimientos_banco_duplicados() -> int:
  """Elimina registros duplicados existentes en movimientos_banco conservando el registro conciliado o el id más antiguo."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    # 1. Borra duplicados no conciliados que compartan negocio, banco, tipo, referencia válida, fecha y monto
    cursor.execute("""
        DELETE FROM movimientos_banco
        WHERE COALESCE(conciliado, 0) = 0
          AND id NOT IN (
              SELECT COALESCE(
                  MIN(CASE WHEN COALESCE(conciliado, 0) = 1 THEN id END),
                  MIN(id)
              )
              FROM movimientos_banco
              WHERE COALESCE(referencia, '') NOT IN ('', '0', '000000000000000', '-', 'N/A')
                AND TRIM(REPLACE(REPLACE(COALESCE(referencia, ''), '0', ''), '-', '')) != ''
              GROUP BY COALESCE(negocio_id, 1), COALESCE(banco, ''), COALESCE(tipo, ''), referencia, monto_bs, fecha
          )
          AND COALESCE(referencia, '') NOT IN ('', '0', '000000000000000', '-', 'N/A')
          AND TRIM(REPLACE(REPLACE(COALESCE(referencia, ''), '0', ''), '-', '')) != ''
    """)
    eliminados_ref = cursor.rowcount

    # 2. Borra duplicados de saldo o sin referencia no conciliados que tengan mismo negocio, banco, tipo, fecha, monto y descripción
    cursor.execute("""
        DELETE FROM movimientos_banco
        WHERE COALESCE(conciliado, 0) = 0
          AND id NOT IN (
              SELECT COALESCE(
                  MIN(CASE WHEN COALESCE(conciliado, 0) = 1 THEN id END),
                  MIN(id)
              )
              FROM movimientos_banco
              WHERE COALESCE(referencia, '') IN ('', '0', '000000000000000', '-', 'N/A')
                 OR TRIM(REPLACE(REPLACE(COALESCE(referencia, ''), '0', ''), '-', '')) = ''
              GROUP BY COALESCE(negocio_id, 1), COALESCE(banco, ''), COALESCE(tipo, ''), fecha, monto_bs, descripcion
          )
          AND (
              COALESCE(referencia, '') IN ('', '0', '000000000000000', '-', 'N/A')
              OR TRIM(REPLACE(REPLACE(COALESCE(referencia, ''), '0', ''), '-', '')) = ''
          )
    """)
    eliminados_desc = cursor.rowcount

    conn.commit()
    return max(0, eliminados_ref) + max(0, eliminados_desc)
  except Exception as e:
    conn.rollback()
    print(f"⚠️ Error al purgar duplicados: {e}")
    return 0
  finally:
    conn.close()


def compactar_y_limpiar_base_datos() -> bool:
  """Ejecuta VACUUM en la base de datos SQLite para defragmentar y liberar espacio físico en disco."""
  try:
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.isolation_level = None
    conn.execute("VACUUM")
    conn.close()
    return True
  except Exception as e:
    print(f"⚠️ Error al compactar base de datos: {e}")
    return False


def obtener_detalles_conciliacion_todos(banco_filtro: str = None, negocio_id: int | None = None) -> dict:
  """Obtiene comprobantes conciliados, no acreditados y créditos huérfanos, con soporte para filtro por banco y negocio."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    cond_t, params_t = _condicion_negocio_sql(neg_activo, alias="t")
    cond_raw, params_raw = _condicion_negocio_sql(neg_activo)
    cond_b, params_b = _condicion_negocio_sql(neg_activo, alias="b")

    filtrar_banco = bool(
        banco_filtro and banco_filtro not in ["Autodetectar", "Todos", "Todos los Bancos", ""]
    )

    query_conc = f"""
        SELECT t.id, t.fecha, t.referencia, t.referencia_sufijo, t.origen, t.monto_bs, t.banco,
               t.tipo, t.categoria, t.descripcion, t.estado_conciliacion, t.fecha_conciliado,
               b.id as b_id, b.fecha as b_fecha, b.referencia as b_ref, b.banco as b_banco,
               b.descripcion as b_desc, b.monto_bs as b_monto
        FROM transacciones t
        LEFT JOIN movimientos_banco b ON t.banco_movimiento_id = b.id
        WHERE t.estado_conciliacion = 'CONCILIADO' AND {cond_t}
    """
    params_conc = list(params_t)
    if filtrar_banco:
      query_conc += " AND (t.banco = ? OR b.banco = ?)"
      params_conc.extend([banco_filtro, banco_filtro])
    query_conc += " ORDER BY t.fecha_conciliado DESC, t.id DESC"
    cursor.execute(query_conc, params_conc)
    conciliados = [dict(r) for r in cursor.fetchall()]

    # Incluir operaciones cambiarias (FX) conciliadas contra extracto bancario
    query_fx_conc = f"""
        SELECT b.id as b_id, b.fecha as b_fecha, b.referencia as b_ref, b.banco as b_banco,
               b.descripcion as b_desc, b.monto_bs as b_monto, b.fecha_carga as fecha_conciliado,
               fx.id as fx_id, fx.operation_type, fx.usd_amount, fx.ves_amount,
               fx.reference_pago_movil, fx.notes, fx.created_at
        FROM movimientos_banco b
        JOIN fx_transactions fx ON b.fx_transaction_id = fx.id
        WHERE b.conciliado = 1 AND {cond_b}
    """
    params_fx_conc = list(params_b)
    if filtrar_banco:
      query_fx_conc += " AND b.banco = ?"
      params_fx_conc.append(banco_filtro)
    cursor.execute(query_fx_conc, params_fx_conc)
    for r_fx in cursor.fetchall():
      d_fx = dict(r_fx)
      es_compra_fx = str(d_fx.get("operation_type", "")).upper() == "BUY_USD"
      op_lbl = "Compra Divisas FX" if es_compra_fx else "Venta Divisas FX"
      conciliados.append({
          "id": d_fx.get("fx_id"),
          "fecha": str(d_fx.get("created_at", ""))[:10] or d_fx.get("b_fecha", ""),
          "referencia": d_fx.get("reference_pago_movil") or d_fx.get("b_ref", ""),
          "referencia_sufijo": extraer_sufijo_referencia(d_fx.get("reference_pago_movil") or d_fx.get("b_ref", "")),
          "origen": op_lbl,
          "monto_bs": float(d_fx.get("ves_amount") or d_fx.get("b_monto") or 0.0),
          "banco": d_fx.get("b_banco", "Banco VES"),
          "tipo": "Egreso" if es_compra_fx else "Ingreso",
          "categoria": "Tesorería FX",
          "descripcion": d_fx.get("notes") or op_lbl,
          "estado_conciliacion": "CONCILIADO",
          "fecha_conciliado": d_fx.get("fecha_conciliado", ""),
          "b_id": d_fx.get("b_id"),
          "b_fecha": d_fx.get("b_fecha"),
          "b_ref": d_fx.get("b_ref"),
          "b_banco": d_fx.get("b_banco"),
          "b_desc": d_fx.get("b_desc"),
          "b_monto": d_fx.get("b_monto"),
      })

    query_no_acred = f"""
        SELECT * FROM transacciones
        WHERE (estado_conciliacion IN ('NO_ACREDITADO', 'PENDIENTE') OR estado_conciliacion IS NULL)
          AND (moneda = 'VES' OR wallet_id = 'bank_ves' OR tipo_cobro = 'pago_movil')
          AND {cond_raw}
    """
    params_no_acred = list(params_raw)
    if filtrar_banco:
      query_no_acred += " AND banco = ?"
      params_no_acred.append(banco_filtro)
    query_no_acred += " ORDER BY fecha DESC, id DESC"
    cursor.execute(query_no_acred, params_no_acred)
    no_acreditados = [dict(r) for r in cursor.fetchall()]

    query_huerfanos = f"""
        SELECT * FROM movimientos_banco
        WHERE (conciliado = 0 OR conciliado IS NULL)
          AND (es_comision = 0 OR es_comision IS NULL)
          AND tipo = 'CREDITO' AND {cond_raw}
    """
    params_huerfanos = list(params_raw)
    if filtrar_banco:
      query_huerfanos += " AND banco = ?"
      params_huerfanos.append(banco_filtro)
    query_huerfanos += " ORDER BY fecha DESC, id DESC"
    cursor.execute(query_huerfanos, params_huerfanos)
    abonos_huerfanos = [dict(r) for r in cursor.fetchall()]

    return {
        "conciliados": conciliados,
        "no_acreditados": no_acreditados,
        "abonos_huerfanos": abonos_huerfanos,
    }
  except Exception as e:
    print(f"⚠️ Error al obtener detalles de conciliación: {e}")
    return {"conciliados": [], "no_acreditados": [], "abonos_huerfanos": []}
  finally:
    conn.close()


def obtener_balance_bancario_y_comisiones(banco_filtro: str = None, negocio_id: int | None = None) -> dict:
  """Calcula comisiones reales, débitos, créditos y saldo final certificado, soportando filtro por banco y negocio."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    cond_raw, params_raw = _condicion_negocio_sql(neg_activo)

    filtrar_banco = bool(
        banco_filtro and banco_filtro not in ["Autodetectar", "Todos", "Todos los Bancos", ""]
    )

    # 1. Total Comisiones Reales Débitadas
    query_com = f"SELECT COALESCE(SUM(monto_bs), 0.0), COUNT(*) FROM movimientos_banco WHERE es_comision = 1 AND {cond_raw}"
    params_com = list(params_raw)
    if filtrar_banco:
      query_com += " AND banco = ?"
      params_com.append(banco_filtro)
    cursor.execute(query_com, params_com)
    total_comisiones, cant_comisiones = cursor.fetchone()

    # 2. Total Otros Débitos / Egresos bancarios (no comisiones)
    query_deb = f"SELECT COALESCE(SUM(monto_bs), 0.0) FROM movimientos_banco WHERE tipo = 'DEBITO' AND es_comision = 0 AND {cond_raw}"
    params_deb = list(params_raw)
    if filtrar_banco:
      query_deb += " AND banco = ?"
      params_deb.append(banco_filtro)
    cursor.execute(query_deb, params_deb)
    total_otros_debitos = cursor.fetchone()[0]

    # 3. Total Créditos que entraron a la cuenta
    query_cred = f"SELECT COALESCE(SUM(monto_bs), 0.0) FROM movimientos_banco WHERE tipo = 'CREDITO' AND {cond_raw}"
    params_cred = list(params_raw)
    if filtrar_banco:
      query_cred += " AND banco = ?"
      params_cred.append(banco_filtro)
    cursor.execute(query_cred, params_cred)
    total_creditos_banco = cursor.fetchone()[0]

    # 4. Saldo Final Certificado del último movimiento con saldo (específico por banco si hay filtro)
    query_saldo = f"SELECT saldo_posterior FROM movimientos_banco WHERE saldo_posterior IS NOT NULL AND {cond_raw}"
    params_saldo = list(params_raw)
    if filtrar_banco:
      query_saldo += " AND banco = ?"
      params_saldo.append(banco_filtro)
    query_saldo += " ORDER BY fecha DESC, id DESC LIMIT 1"
    cursor.execute(query_saldo, params_saldo)
    fila_saldo = cursor.fetchone()
    saldo_banco_real = float(fila_saldo[0]) if fila_saldo and fila_saldo[0] is not None else None

    # 5. Comprobantes conciliados (Transacciones comerciales + FX conciliados)
    query_conc = f"SELECT COALESCE(SUM(monto_bs), 0.0), COUNT(*) FROM transacciones WHERE estado_conciliacion = 'CONCILIADO' AND {cond_raw}"
    params_conc = list(params_raw)
    if filtrar_banco:
      query_conc += " AND banco = ?"
      params_conc.append(banco_filtro)
    cursor.execute(query_conc, params_conc)
    monto_conc_t, cant_conc_t = cursor.fetchone()

    query_conc_fx = f"SELECT COALESCE(SUM(monto_bs), 0.0), COUNT(*) FROM movimientos_banco WHERE conciliado = 1 AND fx_transaction_id IS NOT NULL AND {cond_raw}"
    params_conc_fx = list(params_raw)
    if filtrar_banco:
      query_conc_fx += " AND banco = ?"
      params_conc_fx.append(banco_filtro)
    cursor.execute(query_conc_fx, params_conc_fx)
    monto_conc_fx, cant_conc_fx = cursor.fetchone()

    monto_conc = float(monto_conc_t or 0.0) + float(monto_conc_fx or 0.0)
    cant_conc = int(cant_conc_t or 0) + int(cant_conc_fx or 0)

    # 6. Comprobantes No Acreditados (incluye PENDIENTE recién registrados)
    query_no_acred = f"""
        SELECT COALESCE(SUM(monto_bs), 0.0), COUNT(*) 
        FROM transacciones 
        WHERE (estado_conciliacion IN ('NO_ACREDITADO', 'PENDIENTE') OR estado_conciliacion IS NULL) 
          AND (moneda = 'VES' OR wallet_id = 'bank_ves' OR tipo_cobro = 'pago_movil')
          AND {cond_raw}
    """
    params_no_acred = list(params_raw)
    if filtrar_banco:
      query_no_acred += " AND banco = ?"
      params_no_acred.append(banco_filtro)
    cursor.execute(query_no_acred, params_no_acred)
    monto_no_acred, cant_no_acred = cursor.fetchone()

    # 7. Abonos sin soporte (Huérfanos)
    query_huerfanos = f"SELECT COALESCE(SUM(monto_bs), 0.0), COUNT(*) FROM movimientos_banco WHERE (conciliado = 0 OR conciliado IS NULL) AND (es_comision = 0 OR es_comision IS NULL) AND tipo = 'CREDITO' AND {cond_raw}"
    params_huerfanos = list(params_raw)
    if filtrar_banco:
      query_huerfanos += " AND banco = ?"
      params_huerfanos.append(banco_filtro)
    cursor.execute(query_huerfanos, params_huerfanos)
    monto_huerfanos, cant_huerfanos = cursor.fetchone()

    return {
        "total_comisiones": float(total_comisiones),
        "cant_comisiones": cant_comisiones,
        "total_otros_debitos": float(total_otros_debitos),
        "total_creditos_banco": float(total_creditos_banco),
        "saldo_banco_real": saldo_banco_real,
        "monto_conciliado": float(monto_conc),
        "cant_conciliado": cant_conc,
        "monto_no_acreditado": float(monto_no_acred),
        "cant_no_acreditado": cant_no_acred,
        "monto_huerfanos": float(monto_huerfanos),
        "cant_huerfanos": cant_huerfanos,
    }
  except Exception as e:
    print(f"⚠️ Error al calcular balances bancarios: {e}")
    return {
        "total_comisiones": 0.0,
        "cant_comisiones": 0,
        "total_otros_debitos": 0.0,
        "total_creditos_banco": 0.0,
        "saldo_banco_real": None,
        "monto_conciliado": 0.0,
        "cant_conciliado": 0,
        "monto_no_acreditado": 0.0,
        "cant_no_acreditado": 0,
        "monto_huerfanos": 0.0,
        "cant_huerfanos": 0,
    }
  finally:
    conn.close()


def obtener_metricas_conciliacion(banco_filtro: str = None) -> dict:
  """Función de compatibilidad que mapea al nuevo cálculo consolidado."""
  b = obtener_balance_bancario_y_comisiones(banco_filtro)
  return {
      "conciliados_count": b["cant_conciliado"],
      "conciliados_monto": b["monto_conciliado"],
      "no_acreditados_count": b["cant_no_acreditado"],
      "no_acreditados_monto": b["monto_no_acreditado"],
      "abonos_huerfanos_count": b["cant_huerfanos"],
      "abonos_huerfanos_monto": b["monto_huerfanos"],
      "total_comisiones": b["total_comisiones"],
      "saldo_banco_real": b["saldo_banco_real"],
  }


# ==============================================================================
# SUBSISTEMA DE NEGOCIOS, AUTENTICACIÓN Y SESIONES RBAC
# ==============================================================================

def guardar_sesion_activa_db(sesion_datos: dict) -> bool:
  """Inserta o reemplaza la única sesión activa en SQLite (Singleton local)."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute("DELETE FROM sesion_activa")
    cursor.execute(
        """
        INSERT INTO sesion_activa (
            token_sesion, tipo_usuario, usuario_id, negocio_id,
            nombre_usuario, email_o_alias, codigo_negocio, nombre_negocio,
            rol, fecha_inicio, fecha_expiracion, access_token, refresh_token
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            sesion_datos.get("token_sesion", ""),
            sesion_datos.get("tipo_usuario", "ADMIN"),
            sesion_datos.get("usuario_id", 0),
            sesion_datos.get("negocio_id", 0),
            sesion_datos.get("nombre_usuario", ""),
            sesion_datos.get("email_o_alias", ""),
            sesion_datos.get("codigo_negocio", ""),
            sesion_datos.get("nombre_negocio", ""),
            sesion_datos.get("rol", "ADMIN"),
            sesion_datos.get("fecha_inicio", datetime.now().isoformat()),
            sesion_datos.get("fecha_expiracion"),
            sesion_datos.get("access_token", "") or "",
            sesion_datos.get("refresh_token", "") or "",
        ),
    )
    conn.commit()
    return True
  except Exception as e:
    print(f"⚠️ Error al guardar sesión activa en BD: {e}")
    return False
  finally:
    conn.close()


def actualizar_tokens_sesion_db(access_token: str, refresh_token: str = "") -> bool:
  """Actualiza los JWT (access/refresh) de la sesión activa sin alterar el resto de campos."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    if refresh_token:
      cursor.execute(
          "UPDATE sesion_activa SET access_token = ?, refresh_token = ?",
          (access_token or "", refresh_token),
      )
    else:
      cursor.execute(
          "UPDATE sesion_activa SET access_token = ?",
          (access_token or "",),
      )
    conn.commit()
    return True
  except Exception as e:
    print(f"⚠️ Error actualizando tokens JWT locales: {e}")
    return False
  finally:
    conn.close()


def obtener_sesion_activa_db() -> dict | None:
  """Recupera la sesión activa actual desde SQLite."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    cursor.execute("SELECT * FROM sesion_activa LIMIT 1")
    row = cursor.fetchone()
    return dict(row) if row else None
  except Exception as e:
    print(f"⚠️ Error al consultar sesión activa: {e}")
    return None
  finally:
    conn.close()


def eliminar_sesion_activa_db() -> bool:
  """Elimina la sesión activa de la BD (Logout local) y limpia la caché en memoria."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute("DELETE FROM sesion_activa")
    conn.commit()
    try:
      from src.core.session import SessionManager
      SessionManager._sesion_actual = None
      SessionManager._cargado_desde_bd = False
    except Exception:
      pass
    return True
  except Exception as e:
    print(f"⚠️ Error al eliminar sesión activa: {e}")
    return False
  finally:
    conn.close()


def crear_negocio_db(
    nombre_comercio: str,
    rif: str,
    codigo_vinculacion: str,
    direccion: str = "",
    telefono: str = "",
) -> int | None:
  """Crea una nueva entidad de Negocio y retorna su ID."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        """
        INSERT INTO negocios (
            nombre_comercio, rif, codigo_vinculacion, direccion, telefono, creado_en
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            nombre_comercio.strip(),
            rif.strip(),
            codigo_vinculacion.strip().upper(),
            direccion.strip(),
            telefono.strip(),
            datetime.now().isoformat(),
        ),
    )
    conn.commit()
    return cursor.lastrowid
  except Exception as e:
    print(f"⚠️ Error al crear negocio en BD: {e}")
    return None
  finally:
    conn.close()


def obtener_negocio_por_codigo(codigo: str) -> dict | None:
  """Busca un negocio por su código único de vinculación (ej: ADIA-XXXX)."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    cursor.execute(
        "SELECT * FROM negocios WHERE codigo_vinculacion = ? COLLATE NOCASE",
        (codigo.strip().upper(),),
    )
    row = cursor.fetchone()
    return dict(row) if row else None
  except Exception as e:
    print(f"⚠️ Error al buscar negocio por código: {e}")
    return None
  finally:
    conn.close()


def obtener_negocio_por_id(negocio_id: int) -> dict | None:
  """Busca un negocio por su ID primario."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    cursor.execute("SELECT * FROM negocios WHERE id = ?", (negocio_id,))
    row = cursor.fetchone()
    return dict(row) if row else None
  except Exception as e:
    print(f"⚠️ Error al buscar negocio por ID: {e}")
    return None
  finally:
    conn.close()


def actualizar_datos_negocio_db(
    negocio_id: int,
    nombre_comercio: str,
    rif: str,
    direccion: str | None = None,
    telefono: str | None = None,
) -> bool:
  """Actualiza nombre, RIF y opcionalmente domicilio fiscal/teléfono del negocio."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  nombre_limpio = str(nombre_comercio or "").strip()
  rif_limpio = str(rif or "").strip().upper()
  try:
    if negocio_id:
      if direccion is not None and telefono is not None:
        cursor.execute(
            "UPDATE negocios SET nombre_comercio = ?, rif = ?, direccion = ?, telefono = ? WHERE id = ?",
            (nombre_limpio, rif_limpio, str(direccion).strip(), str(telefono).strip(), int(negocio_id)),
        )
      elif direccion is not None:
        cursor.execute(
            "UPDATE negocios SET nombre_comercio = ?, rif = ?, direccion = ? WHERE id = ?",
            (nombre_limpio, rif_limpio, str(direccion).strip(), int(negocio_id)),
        )
      else:
        cursor.execute(
            "UPDATE negocios SET nombre_comercio = ?, rif = ? WHERE id = ?",
            (nombre_limpio, rif_limpio, int(negocio_id)),
        )
      cursor.execute(
          "UPDATE sesion_activa SET nombre_negocio = ? WHERE negocio_id = ?",
          (nombre_limpio, int(negocio_id)),
      )
    else:
      cursor.execute(
          "UPDATE sesion_activa SET nombre_negocio = ?",
          (nombre_limpio,),
      )
    cursor.execute(
        "INSERT OR REPLACE INTO configuracion (clave, valor) VALUES ('nombre_negocio', ?)",
        (nombre_limpio,),
    )
    cursor.execute(
        "INSERT OR REPLACE INTO configuracion (clave, valor) VALUES ('rif_negocio', ?)",
        (rif_limpio,),
    )
    conn.commit()
    try:
      from src.core.session import SessionManager
      SessionManager._cargado_desde_bd = False
      if isinstance(SessionManager._sesion_actual, dict):
        SessionManager._sesion_actual["nombre_negocio"] = nombre_limpio
    except Exception:
      pass
    return True
  except Exception as e:
    conn.rollback()
    print(f"⚠️ Error al actualizar datos del negocio: {e}")
    return False
  finally:
    conn.close()


def actualizar_codigo_negocio_db(negocio_id: int, nuevo_codigo: str) -> bool:
  """Actualiza el código de vinculación de un negocio y sincroniza la sesión activa."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        "UPDATE negocios SET codigo_vinculacion = ? WHERE id = ?",
        (nuevo_codigo.strip().upper(), negocio_id),
    )
    cursor.execute(
        "UPDATE sesion_activa SET codigo_negocio = ? WHERE negocio_id = ?",
        (nuevo_codigo.strip().upper(), negocio_id),
    )
    conn.commit()
    try:
      from src.core.session import SessionManager
      SessionManager._cargado_desde_bd = False
      if isinstance(SessionManager._sesion_actual, dict):
        SessionManager._sesion_actual["codigo_negocio"] = nuevo_codigo.strip().upper()
    except Exception:
      pass
    return True
  except Exception as e:
    print(f"⚠️ Error al actualizar código de negocio: {e}")
    return False
  finally:
    conn.close()


def crear_usuario_admin_db(
    negocio_id: int,
    nombre: str,
    email: str,
    password_hash: str,
) -> int | None:
  """Crea una cuenta de Dueño / Admin asociada a un negocio."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        """
        INSERT INTO usuarios_admin (
            negocio_id, nombre, email, password_hash, rol, activo, creado_en
        ) VALUES (?, ?, ?, ?, 'ADMIN', 1, ?)
        """,
        (negocio_id, nombre.strip(), email.strip().lower(), password_hash, datetime.now().isoformat()),
    )
    conn.commit()
    return cursor.lastrowid
  except Exception as e:
    print(f"⚠️ Error al crear usuario admin: {e}")
    return None
  finally:
    conn.close()


def obtener_admin_por_email(email: str) -> dict | None:
  """Busca un administrador por correo electrónico con datos de su negocio."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    cursor.execute(
        """
        SELECT u.*, n.nombre_comercio, n.rif, n.codigo_vinculacion
        FROM usuarios_admin u
        JOIN negocios n ON u.negocio_id = n.id
        WHERE u.email = ? COLLATE NOCASE
        """,
        (email.strip().lower(),),
    )
    row = cursor.fetchone()
    return dict(row) if row else None
  except Exception as e:
    print(f"⚠️ Error al consultar admin por email: {e}")
    return None
  finally:
    conn.close()


def obtener_admin_por_id(admin_id: int | None = None, negocio_id: int | None = None) -> dict | None:
  """Busca un administrador por su ID primario o por el negocio_id asociado."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    if admin_id:
      cursor.execute("SELECT * FROM usuarios_admin WHERE id = ?", (int(admin_id),))
      row = cursor.fetchone()
      if row:
        return dict(row)
    if negocio_id:
      cursor.execute("SELECT * FROM usuarios_admin WHERE negocio_id = ? LIMIT 1", (int(negocio_id),))
      row = cursor.fetchone()
      if row:
        return dict(row)
    return None
  except Exception as e:
    print(f"⚠️ Error al consultar admin por ID: {e}")
    return None
  finally:
    conn.close()


def actualizar_password_admin_db(admin_id: int, nuevo_password_hash: str) -> bool:
  """Actualiza el hash de la contraseña maestra de un administrador en usuarios_admin."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        "UPDATE usuarios_admin SET password_hash = ? WHERE id = ?",
        (nuevo_password_hash, int(admin_id)),
    )
    conn.commit()
    return cursor.rowcount > 0
  except Exception as e:
    conn.rollback()
    print(f"⚠️ Error al actualizar contraseña de admin: {e}")
    return False
  finally:
    conn.close()


def actualizar_ultimo_acceso_admin_db(admin_id: int) -> bool:
  """Actualiza la marca de tiempo de último acceso de un administrador."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        "UPDATE usuarios_admin SET ultimo_acceso = ? WHERE id = ?",
        (datetime.now().isoformat(), admin_id),
    )
    conn.commit()
    return True
  except Exception as e:
    print(f"⚠️ Error al actualizar último acceso de admin: {e}")
    return False
  finally:
    conn.close()


def actualizar_ultimo_acceso_empleado_db(empleado_id: int) -> bool:
  """Actualiza la marca de tiempo de último acceso de un empleado."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        "UPDATE empleados SET ultimo_acceso = ? WHERE id = ?",
        (datetime.now().isoformat(), empleado_id),
    )
    conn.commit()
    return True
  except Exception as e:
    print(f"⚠️ Error al actualizar último acceso de empleado: {e}")
    return False
  finally:
    conn.close()


def crear_empleado_db(negocio_id: int, nombre: str, pin_hash: str) -> int | None:
  """Registra o vincula a un operador/empleado con su PIN."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        """
        INSERT INTO empleados (
            negocio_id, nombre, pin_hash, rol, activo, creado_en, ultimo_acceso
        ) VALUES (?, ?, ?, 'EMPLEADO', 1, ?, ?)
        """,
        (
            negocio_id,
            nombre.strip(),
            pin_hash,
            datetime.now().isoformat(),
            datetime.now().isoformat(),
        ),
    )
    conn.commit()
    return cursor.lastrowid
  except Exception as e:
    print(f"⚠️ Error al registrar empleado: {e}")
    return None
  finally:
    conn.close()


def obtener_empleado_por_nombre(negocio_id: int, nombre: str) -> dict | None:
  """Busca a un empleado por nombre dentro del negocio dado."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    cursor.execute(
        "SELECT * FROM empleados WHERE negocio_id = ? AND nombre = ? COLLATE NOCASE",
        (negocio_id, nombre.strip()),
    )
    row = cursor.fetchone()
    return dict(row) if row else None
  except Exception as e:
    print(f"⚠️ Error al buscar empleado por nombre: {e}")
    return None
  finally:
    conn.close()


def obtener_empleado_por_id(empleado_id: int) -> dict | None:
  """Busca a un empleado por su ID primario."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    cursor.execute("SELECT * FROM empleados WHERE id = ?", (empleado_id,))
    row = cursor.fetchone()
    return dict(row) if row else None
  except Exception as e:
    print(f"⚠️ Error al buscar empleado por ID: {e}")
    return None
  finally:
    conn.close()


def actualizar_pin_empleado_db(empleado_id: int, nuevo_pin_hash: str) -> bool:
  """Actualiza el hash del PIN numérico de un operador/empleado."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        "UPDATE empleados SET pin_hash = ? WHERE id = ?",
        (nuevo_pin_hash, empleado_id),
    )
    conn.commit()
    return True
  except Exception as e:
    print(f"⚠️ Error al actualizar PIN de empleado: {e}")
    return False
  finally:
    conn.close()


def listar_empleados_negocio(negocio_id: int) -> list[dict]:
  """Retorna la lista de empleados/operadores vinculados a un negocio."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    cursor.execute(
        """
        SELECT id, negocio_id, nombre, pin_hash, rol, activo, creado_en, ultimo_acceso
        FROM empleados
        WHERE negocio_id = ?
        ORDER BY activo DESC, nombre ASC
        """,
        (negocio_id,),
    )
    return [dict(r) for r in cursor.fetchall()]
  except Exception as e:
    print(f"⚠️ Error al listar empleados: {e}")
    return []
  finally:
    conn.close()


def _invalidar_cache_sesion_empleado(empleado_id: int):
  """Sincroniza SessionManager en memoria si la sesión invalidada correspondía a este empleado."""
  try:
    from src.core.session import SessionManager
    ses = SessionManager._sesion_actual
    if isinstance(ses, dict) and ses.get("tipo_usuario") == "EMPLEADO" and ses.get("usuario_id") == empleado_id:
      SessionManager._sesion_actual = None
    SessionManager._cargado_desde_bd = False
  except Exception:
    pass


def actualizar_estado_empleado_db(empleado_id: int, activo: bool) -> bool:
  """Activa o desactiva el acceso de un operador. Si se suspende, invalida inmediatamente su sesión activa."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        "UPDATE empleados SET activo = ? WHERE id = ?",
        (1 if activo else 0, empleado_id),
    )
    if not activo:
      cursor.execute(
          "DELETE FROM sesion_activa WHERE tipo_usuario = 'EMPLEADO' AND usuario_id = ?",
          (empleado_id,),
      )
    conn.commit()
    if not activo:
      _invalidar_cache_sesion_empleado(empleado_id)
    return True
  except Exception as e:
    print(f"⚠️ Error al actualizar estado de empleado: {e}")
    return False
  finally:
    conn.close()


def eliminar_sesion_activa_de_empleado_db(empleado_id: int) -> bool:
  """Purga de la base de datos cualquier sesión activa perteneciente a un operador específico."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        "DELETE FROM sesion_activa WHERE tipo_usuario = 'EMPLEADO' AND usuario_id = ?",
        (empleado_id,),
    )
    conn.commit()
    _invalidar_cache_sesion_empleado(empleado_id)
    return True
  except Exception as e:
    print(f"⚠️ Error al purgar sesión activa de empleado: {e}")
    return False
  finally:
    conn.close()


def eliminar_empleado_db(empleado_id: int) -> bool:
  """Elimina permanentemente a un empleado y sus sesiones activas."""
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  try:
    cursor.execute(
        "DELETE FROM sesion_activa WHERE tipo_usuario = 'EMPLEADO' AND usuario_id = ?",
        (empleado_id,),
    )
    cursor.execute("DELETE FROM empleados WHERE id = ?", (empleado_id,))
    conn.commit()
    _invalidar_cache_sesion_empleado(empleado_id)
    return True
  except Exception as e:
    print(f"⚠️ Error al eliminar empleado: {e}")
    return False
  finally:
    conn.close()


def obtener_resumen_turno_empleado(
    empleado_id: int, fecha: str | None = None, negocio_id: int | None = None
) -> dict:
  """Calcula las métricas de turno exclusivamente para un operador (aislado de los registros de Administradores)."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    sql = """
        SELECT
            COUNT(*) as total_comprobantes,
            COUNT(CASE WHEN tipo = 'Ingreso' THEN 1 END) as cant_ingresos,
            COUNT(CASE WHEN tipo = 'Egreso' THEN 1 END) as cant_egresos,
            COALESCE(SUM(CASE WHEN tipo = 'Ingreso' THEN monto_bs ELSE -monto_bs END), 0.0) as total_bs,
            COALESCE(SUM(CASE WHEN tipo = 'Ingreso' THEN monto_usd ELSE -monto_usd END), 0.0) as total_usd,
            COALESCE(SUM(CASE WHEN tipo = 'Ingreso' THEN monto_bs ELSE 0 END), 0.0) as total_ingresos_bs,
            COALESCE(SUM(CASE WHEN tipo = 'Egreso' THEN monto_bs ELSE 0 END), 0.0) as total_egresos_bs,
            COALESCE(SUM(CASE WHEN tipo = 'Ingreso' THEN monto_usd ELSE 0 END), 0.0) as total_ingresos_usd,
            COALESCE(SUM(CASE WHEN tipo = 'Egreso' THEN monto_usd ELSE 0 END), 0.0) as total_egresos_usd
        FROM transacciones
        WHERE creado_por_id = ? AND creado_por_rol IN ('EMPLEADO', 'OPERADOR')
    """
    params = [empleado_id]
    if negocio_id is not None:
      sql += " AND negocio_id = ?"
      params.append(negocio_id)
    if fecha:
      sql += " AND (fecha LIKE ? OR fecha_registro LIKE ?)"
      params.extend([f"{fecha}%", f"{fecha}%"])

    cursor.execute(sql, params)
    row = cursor.fetchone()
    return dict(row) if row else {
        "total_comprobantes": 0,
        "cant_ingresos": 0,
        "cant_egresos": 0,
        "total_bs": 0.0,
        "total_usd": 0.0,
    }
  except Exception as e:
    print(f"⚠️ Error al consultar resumen de turno: {e}")
    return {
        "total_comprobantes": 0,
        "cant_ingresos": 0,
        "cant_egresos": 0,
        "total_bs": 0.0,
        "total_usd": 0.0,
    }
  finally:
    conn.close()


def obtener_transacciones_turno(
    empleado_id: int, fecha: str | None = None, negocio_id: int | None = None
) -> list[dict]:
  """Obtiene las transacciones registradas exclusivamente por el operador en su turno (aislado del Dueño)."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    sql = """
        SELECT * FROM transacciones
        WHERE creado_por_id = ? AND creado_por_rol IN ('EMPLEADO', 'OPERADOR')
    """
    params = [empleado_id]
    if negocio_id is not None:
      sql += " AND negocio_id = ?"
      params.append(negocio_id)
    if fecha:
      sql += " AND (fecha LIKE ? OR fecha_registro LIKE ?)"
      params.extend([f"{fecha}%", f"{fecha}%"])

    sql += " ORDER BY id DESC"
    cursor.execute(sql, params)
    return [dict(r) for r in cursor.fetchall()]
  except Exception as e:
    print(f"⚠️ Error al consultar transacciones de turno: {e}")
    return []
  finally:
    conn.close()


def sincronizar_transacciones_remotas_a_local(negocio_id: int, codigo_negocio: str) -> int:
  """Descarga las transacciones del negocio desde la nube y las fusiona en el SQLite local.
  Retorna la cantidad de transacciones nuevas sincronizadas.
  """
  if not codigo_negocio:
    return 0
  import src.services.cloud_sync_service as cloud_sync

  conn = None
  try:
    remotas = cloud_sync.obtener_transacciones_cloud(codigo_negocio)
    if not remotas:
      return 0

    inicializar_bd()
    conn = obtener_conexion_bd(row_factory=True)
    cursor = conn.cursor()
    insertadas = 0
    ajustes_billetera: list[tuple[str, float, str, str]] = []

    cond_neg_sync, params_neg_sync = _condicion_negocio_sql(negocio_id)

    for t in remotas:
      ref = str(t.get("referencia", "")).strip()
      banco = str(t.get("banco", "Banco de Venezuela")).strip()
      if not ref:
        continue

      cursor.execute(
          f"SELECT id FROM transacciones WHERE referencia = ? AND banco = ? AND {cond_neg_sync}",
          [ref, banco, *params_neg_sync],
      )
      if not cursor.fetchone():
        moneda_t = str(t.get("moneda", "USD")).upper()
        t_cobro = t.get("tipo_cobro")
        if not t_cobro:
          if "efectivo" in banco.lower() or (moneda_t == "USD" and "caja" in banco.lower()):
            t_cobro = "cash_usd"
          elif any(k in banco.lower() for k in ["zelle", "paypal", "binance", "zinli", "digital"]):
            t_cobro = "digital_usd"
          else:
            t_cobro = "pago_movil"

        w_id = t.get("wallet_id")
        if not w_id:
          w_id = "cash_usd" if t_cobro == "cash_usd" else ("digital_usd" if t_cobro == "digital_usd" else "bank_ves")

        tipo_flujo = t.get("tipo", "Ingreso")
        cursor.execute(
            """
            INSERT INTO transacciones (
                fecha, referencia, referencia_sufijo, origen, monto_bs, monto_usd,
                banco, tipo, categoria, moneda, descripcion, estado_conciliacion,
                negocio_id, creado_por_id, creado_por_rol, fecha_registro, wallet_id,
                tipo_cobro
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)
            """,
            (
                t.get("fecha", ""),
                ref,
                t.get("referencia_sufijo") or extraer_sufijo_referencia(ref),
                t.get("origen", "No especificado"),
                float(t.get("monto_bs", 0.0)),
                float(t.get("monto_usd", 0.0)),
                banco,
                tipo_flujo,
                t.get("categoria", "General"),
                moneda_t,
                t.get("descripcion", ""),
                t.get("estado_conciliacion", "PENDIENTE"),
                negocio_id,
                t.get("creado_por_rol", "EMPLEADO"),
                t.get("fecha_registro", t.get("fecha", "")),
                w_id,
                t_cobro,
            ),
        )
        insertadas += 1

        m_bs_val = float(t.get("monto_bs", 0.0) or 0.0)
        m_usd_val = float(t.get("monto_usd", 0.0) or 0.0)
        if w_id in ("cash_usd", "digital_usd") or moneda_t in ("USD", "EUR"):
          if moneda_t == "EUR" and m_bs_val > 0:
            from src.utils.bcv_module import obtener_tasas_bcv_cache
            t_usd_bcv, _ = obtener_tasas_bcv_cache()
            m_op = round(m_bs_val / t_usd_bcv, 2) if t_usd_bcv > 0 else m_usd_val
          else:
            m_op = m_usd_val
        else:
          m_op = m_bs_val
        if m_op > 0:
          ajustes_billetera.append((w_id, m_op, tipo_flujo, ref))

    # 1. Confirmar y liberar el bloqueo de escritura SQLite ANTES de invocar treasury_service
    if insertadas > 0:
      conn.commit()
    conn.close()
    conn = None

    # 2. Actualizar saldos de billeteras sin contención de bloqueo SQLite
    if ajustes_billetera:
      from src.services.treasury_service import deposit_funds, withdraw_funds
      for w_id, m_op, tipo_flujo, ref in ajustes_billetera:
        try:
          if tipo_flujo == "Ingreso":
            deposit_funds(w_id, m_op, notes=f"Sync remoto ref {ref}", negocio_id=negocio_id)
          else:
            withdraw_funds(w_id, m_op, notes=f"Sync remoto egreso ref {ref}", negocio_id=negocio_id)
        except Exception as e_w:
          print(f"⚠️ Aviso al ajustar billetera '{w_id}' en sync remoto (ref {ref}): {e_w}")

    return insertadas
  except Exception as e:
    print(f"⚠️ Aviso al sincronizar transacciones remotas: {e}")
    return 0
  finally:
    if conn is not None:
      try:
        conn.close()
      except Exception:
        pass


# ==========================================
# GESTIÓN DE TESORERÍA Y BILLETERAS (WALLETS)
# ==========================================

_DEFAULT_UUID_TO_TYPE = {w["id"]: w["type"] for w in DEFAULT_WALLETS}


def _normalizar_wallet_key(wallet_id: str) -> tuple[str, str]:
  """Retorna (id_limpio, tipo_equivalente) para resolver billeteras por ID o por tipo en multi-tenancy."""
  raw = str(wallet_id or "").strip()
  tipo_eq = _DEFAULT_UUID_TO_TYPE.get(raw, raw)
  return raw, tipo_eq


def obtener_todas_las_billeteras(negocio_id: int | None = None) -> list[dict]:
  """Retorna las billeteras registradas en el módulo de Tesorería para el negocio activo."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    if asegurar_billeteras_negocio(cursor, neg_activo):
      conn.commit()
    cond_w, params_w = _condicion_negocio_sql(neg_activo)
    cursor.execute(
        f"SELECT * FROM wallets WHERE {cond_w} ORDER BY currency DESC, name ASC",
        params_w,
    )
    return [dict(r) for r in cursor.fetchall()]
  except Exception as e:
    print(f"⚠️ Error al obtener billeteras: {e}")
    return []
  finally:
    conn.close()


def obtener_billetera_por_id(wallet_id: str, negocio_id: int | None = None) -> dict | None:
  """Busca una billetera por su ID único o por su clave de tipo (ej: 'cash_usd') aislada por negocio."""
  if not wallet_id:
    return None
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    if asegurar_billeteras_negocio(cursor, neg_activo):
      conn.commit()
    cond_w, params_w = _condicion_negocio_sql(neg_activo)
    raw_id, tipo_eq = _normalizar_wallet_key(wallet_id)
    cursor.execute(
        f"SELECT * FROM wallets WHERE (id = ? OR type = ?) AND {cond_w} LIMIT 1",
        [raw_id, tipo_eq, *params_w],
    )
    row = cursor.fetchone()
    return dict(row) if row else None
  except Exception as e:
    print(f"⚠️ Error al buscar billetera '{wallet_id}': {e}")
    return None
  finally:
    conn.close()


def actualizar_saldo_billetera(wallet_id: str, nuevo_saldo: float, negocio_id: int | None = None) -> bool:
  """Actualiza de forma directa el saldo y marca de tiempo de una billetera aislada por negocio."""
  if not wallet_id:
    return False
  inicializar_bd()
  conn = obtener_conexion_bd()
  cursor = conn.cursor()
  ahora_iso = datetime.now().isoformat()
  try:
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    asegurar_billeteras_negocio(cursor, neg_activo)
    cond_w, params_w = _condicion_negocio_sql(neg_activo)
    raw_id, tipo_eq = _normalizar_wallet_key(wallet_id)
    cursor.execute(
        f"UPDATE wallets SET balance = ?, updated_at = ? WHERE (id = ? OR type = ?) AND {cond_w}",
        [round(float(nuevo_saldo), 2), ahora_iso, raw_id, tipo_eq, *params_w],
    )
    conn.commit()
    return cursor.rowcount > 0
  except Exception as e:
    print(f"⚠️ Error al actualizar saldo de billetera '{wallet_id}': {e}")
    return False
  finally:
    conn.close()


def obtener_transacciones_fx(limite: int = 50, negocio_id: int | None = None) -> list[dict]:
  """Retorna el historial reciente de operaciones cambiarias (FX) aislado por negocio."""
  inicializar_bd()
  conn = obtener_conexion_bd(row_factory=True)
  cursor = conn.cursor()
  try:
    neg_activo = negocio_id if negocio_id is not None else _resolver_negocio_id_activo(cursor)
    cond_fx, params_fx = _condicion_negocio_sql(neg_activo, alias="fx")
    cursor.execute(
        f"""SELECT fx.*,
                  sw.name as source_wallet_name, sw.currency as source_currency,
                  tw.name as target_wallet_name, tw.currency as target_currency
           FROM fx_transactions fx
           LEFT JOIN wallets sw ON fx.source_wallet_id = sw.id
           LEFT JOIN wallets tw ON fx.target_wallet_id = tw.id
           WHERE {cond_fx}
           ORDER BY fx.created_at DESC, fx.id DESC
           LIMIT ?""",
        [*params_fx, max(1, int(limite))],
    )
    return [dict(r) for r in cursor.fetchall()]
  except Exception as e:
    print(f"⚠️ Error al obtener transacciones FX: {e}")
    return []
  finally:
    conn.close()


