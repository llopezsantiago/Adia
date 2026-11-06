import csv
from datetime import datetime
import gc
import io
import os
import re
import struct
import openpyxl
from src.database.database import extraer_sufijo_referencia, limpiar_monto


def _normalizar_texto(texto: str) -> str:
  if not texto:
    return ""
  s = str(texto).strip().lower()
  reemplazos = {
      "á": "a",
      "é": "e",
      "í": "i",
      "ó": "o",
      "ú": "u",
      "ü": "u",
      "ñ": "n",
  }
  for a, b in reemplazos.items():
    s = s.replace(a, b)
  return s


def _normalizar_fecha(fecha_str: str) -> str:
  if not fecha_str:
    return ""
  s = str(fecha_str).strip()
  if re.match(r"^\d{4}-\d{2}-\d{2}", s):
    return s[:10]
  m = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", s)
  if m:
    dia, mes, anio = m.groups()
    if len(anio) == 2:
      anio = f"20{anio}"
    return f"{anio}-{int(mes):02d}-{int(dia):02d}"
  return s


# En src/services/bank_parser.py -> _detectar_banco_en_texto:

def _detectar_banco_en_texto(texto_completo: str) -> str:
    t = _normalizar_texto(texto_completo)
    # 1. Códigos bancarios venezolanos en cuentas o rutas
    if "0105" in t or "mercantil" in t or "cuenta corriente" in t and "disponible bs" in t:
        return "Banco Mercantil"
    if "0191" in t or "bnc" in t or "nacional de credito" in t or "debitmc" in t:
        return "BNC"
    if "0134" in t or "banesco" in t:
        return "Banesco"
    if "0108" in t or "provincial" in t or "bbva" in t:
        return "BBVA Banco Provincial"
    if "0102" in t or "venezuela" in t or "bdv" in t:
        return "Banco de Venezuela"
    return "Banco Mercantil"


def _parse_biff_rk(rk_val: int) -> float:
  """Decodifica un número entero o de punto flotante empaquetado en formato RK de BIFF."""
  if rk_val & 0x02:
    val = float(rk_val >> 2)
  else:
    val = struct.unpack(">d", struct.pack(">II", rk_val & 0xFFFFFFFC, 0))[0]
  if rk_val & 0x01:
    val /= 100.0
  return val


def _leer_ole_xls(ruta_archivo: str) -> tuple[list[list[str]], str]:
  """Lector nativo puro de archivos Excel binarios BIFF8 (.xls 97-2003) sin requerir xlrd."""
  try:
    with open(ruta_archivo, "rb") as f:
      data = f.read()

    if len(data) < 512 or data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
      return [], ""

    sector_shift = struct.unpack("<H", data[30:32])[0]
    sec_size = 1 << sector_shift

    # Localizar entrada 'Workbook' o 'Book' en el directorio OLE
    pos = 512
    wb_start_sec = None
    wb_size = 0
    while pos + 128 <= len(data):
      entry_name = (
          data[pos : pos + 64]
          .decode("utf-16le", errors="ignore")
          .split("\x00")[0]
      )
      if entry_name in ["Workbook", "Book"]:
        wb_start_sec = struct.unpack("<I", data[pos + 116 : pos + 120])[0]
        wb_size = struct.unpack("<I", data[pos + 120 : pos + 124])[0]
        break
      pos += 128

    if wb_start_sec is None or wb_size == 0:
      return [], ""

    # Leer SAT (Sector Allocation Table)
    sat = []
    for i in range(109):
      sec_idx = struct.unpack("<I", data[76 + i * 4 : 80 + i * 4])[0]
      if sec_idx in (0xFFFFFFFE, 0xFFFFFFFF):
        break
      sat_offset = (sec_idx + 1) * sec_size
      sat_data = data[sat_offset : sat_offset + sec_size]
      for j in range(sec_size // 4):
        sat.append(struct.unpack("<I", sat_data[j * 4 : (j + 1) * 4])[0])

    # Reensamblar stream de Workbook
    stream_bytes = bytearray()
    curr_sec = wb_start_sec
    while curr_sec < len(sat) and curr_sec not in (0xFFFFFFFE, 0xFFFFFFFF):
      sec_offset = (curr_sec + 1) * sec_size
      stream_bytes.extend(data[sec_offset : sec_offset + sec_size])
      if len(stream_bytes) >= wb_size:
        break
      curr_sec = sat[curr_sec]

    stream_data = bytes(stream_bytes[:wb_size])

    cells = {}
    pos = 0
    while pos + 4 <= len(stream_data):
      rtype, rlen = struct.unpack("<HH", stream_data[pos : pos + 4])
      pos += 4
      body = stream_data[pos : pos + rlen]
      pos += rlen

      if rtype == 0x0204:  # LABEL
        if len(body) >= 9:
          row, col, _ = struct.unpack("<HHH", body[:6])
          cch, flags = struct.unpack("<HB", body[6:9])
          raw = body[9:]
          is_u16 = bool(flags & 1)
          byte_cnt = cch * 2 if is_u16 else cch
          val = raw[:byte_cnt].decode(
              "utf-16le" if is_u16 else "latin-1", errors="ignore"
          )
          cells[(row, col)] = val.strip()

      elif rtype == 0x0203:  # NUMBER
        if len(body) >= 14:
          row, col, _ = struct.unpack("<HHH", body[:6])
          val = struct.unpack("<d", body[6:14])[0]
          cells[(row, col)] = str(val)

      elif rtype == 0x027E:  # RK
        if len(body) >= 10:
          row, col, _ = struct.unpack("<HHH", body[:6])
          rk = struct.unpack("<I", body[6:10])[0]
          cells[(row, col)] = str(_parse_biff_rk(rk))

      elif rtype == 0x00BD:  # MULRK
        if len(body) >= 6:
          row, col_first = struct.unpack("<HH", body[:4])
          col_last = struct.unpack("<H", body[-2:])[0]
          bpos = 4
          c = col_first
          while bpos + 6 <= len(body) - 2 and c <= col_last:
            _, rk = struct.unpack("<HI", body[bpos : bpos + 6])
            cells[(row, c)] = str(_parse_biff_rk(rk))
            bpos += 6
            c += 1

    if not cells:
      return [], ""

    max_r = max(r for r, c in cells.keys())
    max_c = max(c for r, c in cells.keys())

    filas = []
    texto_plano = ""
    for r in range(max_r + 1):
      row_vals = [str(cells.get((r, c), "")) for c in range(max_c + 1)]
      if any(row_vals):
        filas.append(row_vals)
        texto_plano += " ".join(row_vals) + "\n"

    return filas, texto_plano
  except Exception as e_ole:
    print(f"⚠️ Aviso al leer binario OLE XLS: {e_ole}")
    return [], ""


def _leer_archivo_como_filas(ruta_archivo: str) -> tuple[list[list[str]], str]:
  extension = os.path.splitext(ruta_archivo)[1].lower()
  filas = []
  texto_plano = ""

  if extension in [".xlsx", ".xls"]:
    wb = None
    try:
      wb = openpyxl.load_workbook(ruta_archivo, data_only=True, read_only=True)
      sheet = wb.active
      for row in sheet.iter_rows(values_only=True):
        fila = ["" if cell is None else str(cell).strip() for cell in row]
        if any(fila):
          filas.append(fila)
          texto_plano += " ".join(fila) + "\n"
    except Exception:
      pass
    finally:
      if wb is not None:
        try:
          wb.close()
        except Exception:
          pass
        del wb
      gc.collect()

    if filas:
      return filas, texto_plano

    # Si openpyxl no pudo leerlo (ej: binario BIFF8 .xls), probar con decodificador OLE nativo
    filas_ole, texto_ole = _leer_ole_xls(ruta_archivo)
    if filas_ole:
      return filas_ole, texto_ole

  codificaciones = ["utf-8-sig", "utf-8", "latin-1", "cp1252", "iso-8859-1"]
  contenido_raw = None
  for enc in codificaciones:
    try:
      with open(ruta_archivo, "r", encoding=enc) as f:
        contenido_raw = f.read()
        break
    except Exception:
      continue

  if contenido_raw is None:
    return [], ""

  texto_plano = contenido_raw

  # Tabla HTML disfrazada de .xls
  if "<table" in contenido_raw.lower() or "<tr" in contenido_raw.lower():
    tr_matches = re.findall(
        r"<tr[^>]*>(.*?)</tr>", contenido_raw, flags=re.IGNORECASE | re.DOTALL
    )
    for tr in tr_matches:
      td_matches = re.findall(
          r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.IGNORECASE | re.DOTALL
      )
      if td_matches:
        fila = [re.sub(r"<[^>]+>", "", td).strip() for td in td_matches]
        if any(fila):
          filas.append(fila)
    if filas:
      return filas, texto_plano

  primeras_lineas = [l for l in contenido_raw.splitlines()[:20] if l.strip()]
  muestra = "\n".join(primeras_lineas)
  delimitador = (
      ";" if muestra.count(";") > muestra.count(",") else ","
  )  # delimitador típico venezolano
  if muestra.count("\t") > muestra.count(delimitador):
    delimitador = "\t"

  reader = csv.reader(io.StringIO(contenido_raw), delimiter=delimitador)
  for row in reader:
    fila = [str(col).strip() for col in row]
    if any(fila):
      filas.append(fila)

  return filas, texto_plano


def parsear_extracto_bancario(
    ruta_archivo: str, banco_hint: str = None
) -> tuple[bool, list[dict], str]:
  if not ruta_archivo or not os.path.exists(ruta_archivo):
    return False, [], "El archivo no existe o la ruta es inválida."

  # 1. Intentar primero con la arquitectura modular de adaptadores
  try:
    from src.services.bank_adapters import procesar_extracto_con_adaptador
    exito_adp, movs_adp, msg_adp = procesar_extracto_con_adaptador(ruta_archivo, banco_hint)
    if exito_adp and movs_adp:
      return True, movs_adp, msg_adp
  except Exception as e_adp:
    print(f"⚠️ Aviso al procesar con adaptadores: {e_adp}")

  # 2. Respaldo heurístico monolítico para otros bancos
  filas, texto_completo = _leer_archivo_como_filas(ruta_archivo)
  if not filas:
    return False, [], "No se pudo leer contenido del archivo o está vacío."

  banco_final = (
      banco_hint
      if (banco_hint and banco_hint != "Autodetectar")
      else _detectar_banco_en_texto(texto_completo)
  )

  KW_FECHA = ["fecha", "f. valor", "f. operacion", "f.movimiento", "dia", "date"]
  KW_CONCEPTO = [
      "concepto",
      "descripcion",
      "detalle",
      "motivo",
      "operacion",
      "movimiento",
      "glosa",
  ]
  KW_REF = [
      "referencia",
      "secuencia",
      "nro. ref",
      "nro ref",
      "ref.",
      "ref",
      "comprobante",
      "documento",
  ]
  KW_MONTO = ["monto", "importe", "valor", "amount"]
  KW_CREDITO = [
      "credito",
      "abono",
      "deposito",
      "haber",
      "creditos",
      "abonos",
      "ingreso",
  ]
  KW_DEBITO = [
      "debito",
      "cargo",
      "retiro",
      "debe",
      "debitos",
      "cargos",
      "egreso",
  ]
  KW_SALDO = ["saldo", "balance", "saldo disponible", "saldo contable"]

  fila_cabecera_idx = -1
  mapeo_columnas = {
      "fecha": -1,
      "concepto": -1,
      "referencia": -1,
      "monto": -1,
      "credito": -1,
      "debito": -1,
      "saldo": -1,
  }

  for idx, row in enumerate(filas[:35]):
    row_norm = [_normalizar_texto(c) for c in row]
    col_fecha = -1
    col_concepto = -1
    col_ref = -1
    col_monto = -1
    col_credito = -1
    col_debito = -1
    col_saldo = -1

    for col_idx, col_name in enumerate(row_norm):
      if any(kw == col_name or kw in col_name for kw in KW_FECHA):
        col_fecha = col_idx
      elif any(kw == col_name or kw in col_name for kw in KW_SALDO):
        col_saldo = col_idx
      elif any(kw == col_name or kw in col_name for kw in KW_CONCEPTO):
        col_concepto = col_idx
      elif any(kw == col_name or kw in col_name for kw in KW_REF):
        col_ref = col_idx
      elif any(kw == col_name or kw in col_name for kw in KW_CREDITO):
        col_credito = col_idx
      elif any(kw == col_name or kw in col_name for kw in KW_DEBITO):
        col_debito = col_idx
      elif any(kw == col_name or kw in col_name for kw in KW_MONTO):
        col_monto = col_idx

    if col_fecha != -1 and (
        col_monto != -1 or col_credito != -1 or col_debito != -1
    ):
      fila_cabecera_idx = idx
      mapeo_columnas = {
          "fecha": col_fecha,
          "concepto": col_concepto,
          "referencia": col_ref,
          "monto": col_monto,
          "credito": col_credito,
          "debito": col_debito,
          "saldo": col_saldo,
      }
      break

  if fila_cabecera_idx == -1:
    return (
        False,
        [],
        "No se pudieron identificar las cabeceras bancarias (Fecha, Concepto,"
        " Monto) en el archivo.",
    )

  movimientos_extraidos = []

  for idx in range(fila_cabecera_idx + 1, len(filas)):
    row = filas[idx]
    if len(row) <= mapeo_columnas["fecha"]:
      continue

    fecha_val = _normalizar_fecha(row[mapeo_columnas["fecha"]])
    if not re.search(r"\d", fecha_val):
      continue

    concepto_val = (
        str(row[mapeo_columnas["concepto"]]).strip()
        if mapeo_columnas["concepto"] != -1
        and len(row) > mapeo_columnas["concepto"]
        else ""
    )
    ref_val = (
        str(row[mapeo_columnas["referencia"]]).strip()
        if mapeo_columnas["referencia"] != -1
        and len(row) > mapeo_columnas["referencia"]
        else ""
    )

    monto_bs = 0.0
    tipo_mov = "CREDITO"

    # 1. Separación Crédito / Débito
    if mapeo_columnas["credito"] != -1 and len(row) > mapeo_columnas["credito"]:
      val_c = limpiar_monto(row[mapeo_columnas["credito"]])
      if val_c > 0:
        monto_bs = val_c
        tipo_mov = "CREDITO"

    if (
        monto_bs == 0.0
        and mapeo_columnas["debito"] != -1
        and len(row) > mapeo_columnas["debito"]
    ):
      val_d = limpiar_monto(row[mapeo_columnas["debito"]])
      if val_d > 0:
        monto_bs = val_d
        tipo_mov = "DEBITO"

    if (
        monto_bs == 0.0
        and mapeo_columnas["monto"] != -1
        and len(row) > mapeo_columnas["monto"]
    ):
      raw_m = str(row[mapeo_columnas["monto"]]).strip()
      monto_bs = abs(limpiar_monto(raw_m))
      if raw_m.startswith("-") or "(" in raw_m:
        tipo_mov = "DEBITO"
      else:
        c_norm = _normalizar_texto(concepto_val)
        if any(
            w in c_norm
            for w in [
                "retiro",
                "cargo",
                "debito",
                "comision",
                "pago servicio",
                "compra pos",
            ]
        ):
          tipo_mov = "DEBITO"
        else:
          tipo_mov = "CREDITO"

    if monto_bs <= 0:
      continue

    # 2. Extracción de Referencia
    if not ref_val or ref_val in ["0", "-", "N/A", "None"]:
      match_ref = re.search(r"\b\d{6,12}\b", concepto_val)
      if match_ref:
        ref_val = match_ref.group(0)
      else:
        ref_val = re.sub(r"\D", "", concepto_val)[:10] or f"BNK-{idx}"

    # 3. Extracción de Saldo Posterior de la fila
    saldo_fila = None
    if mapeo_columnas["saldo"] != -1 and len(row) > mapeo_columnas["saldo"]:
      val_s = limpiar_monto(row[mapeo_columnas["saldo"]])
      if val_s > 0:
        saldo_fila = val_s

    # 4. Clasificación de Débitos por Comisión Bancaria
    c_norm = _normalizar_texto(concepto_val)
    es_comision = False
    if tipo_mov == "DEBITO":
      palabras_comision = [
          "comision",
          "tarifa",
          "com p2c",
          "com. p2c",
          "comision p2c",
          "comision pagomovil",
          "com pagomovil",
          "com. pagomovil",
          "igtf",
          "mantenimiento cta",
      ]
      es_comision = any(k in c_norm for k in palabras_comision)

    sufijo = extraer_sufijo_referencia(ref_val, 6)

    movimientos_extraidos.append({
        "fecha": fecha_val or datetime.now().strftime("%Y-%m-%d"),
        "referencia": ref_val,
        "referencia_sufijo": sufijo,
        "descripcion": concepto_val or f"Movimiento {tipo_mov} {banco_final}",
        "monto_bs": monto_bs,
        "tipo": tipo_mov,
        "banco": banco_final,
        "saldo_posterior": saldo_fila,
        "es_comision": es_comision,
    })

  if not movimientos_extraidos:
    return (
        False,
        [],
        "Se detectó la estructura pero no se encontraron filas de movimientos"
        " válidas.",
    )

  creditos_cnt = sum(
      1 for m in movimientos_extraidos if m["tipo"] == "CREDITO"
  )
  debitos_cnt = sum(1 for m in movimientos_extraidos if m["tipo"] == "DEBITO")
  comisiones_cnt = sum(1 for m in movimientos_extraidos if m["es_comision"])

  resumen = (
      f"Se extrajeron {len(movimientos_extraidos)} movimientos de {banco_final}"
      f" ({creditos_cnt} créditos, {debitos_cnt} débitos - {comisiones_cnt}"
      " comisiones identificadas)."
  )
  return True, movimientos_extraidos, resumen