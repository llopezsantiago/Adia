import gc
import io
from typing import Any
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from src.services.treasury_service import get_wallets_summary, list_fx_transactions
from src.utils.bcv_module import obtener_tasas_bcv_cache


def resolver_billetera_transaccion(t: dict) -> str:
    """Resuelve el nombre descriptivo de la billetera receptora o canal según la transacción."""
    if t.get("wallet_name"):
        return str(t["wallet_name"])

    w_id = str(t.get("wallet_id", "")).lower()
    if "cash" in w_id:
        return "Caja Efectivo USD"
    if "digital" in w_id or "zelle" in w_id:
        return "Zelle / Digital"
    if "bank" in w_id or "ves" in w_id:
        return "Bancos Pago Móvil"

    banco_str = str(t.get("banco", "")).lower()
    moneda_str = str(t.get("moneda", "USD")).upper()
    tipo_cobro = str(t.get("tipo_cobro", "")).lower()

    if tipo_cobro == "cash_usd" or "efectivo" in banco_str or (moneda_str == "USD" and "caja" in banco_str):
        return "Caja Efectivo USD"
    if tipo_cobro == "digital_usd" or any(k in banco_str for k in ["zelle", "paypal", "binance", "zinli", "digital", "panamá", "wally"]):
        return "Zelle / Digital"
    if moneda_str == "USD":
        return "Zelle / Digital"
    return "Bancos Pago Móvil"


def generar_reporte_excel_bytes(
    transacciones: list,
    wallets_summary: list = None,
    fx_transactions: list = None,
) -> tuple[bool, bytes | None, str]:
    """Genera un libro Excel contable y de auditoría bancaria en memoria (bytes) con 3 hojas:

    1. 'Dashboard y Balances': KPIs de ingresos/egresos, arqueo de billeteras y patrimonio total en USD.
    2. 'Ventas y Cobros': Movimientos comerciales con desglose de moneda original y billetera receptora.
    3. 'Operaciones Cambiarias FX': Historial completo de compra y venta de divisas.

    Compatible con FilePicker.save_file(..., src_bytes=...) en Android, iOS, Web y Escritorio.
    """
    if transacciones is None:
        transacciones = []

    # Cargar balances y operaciones FX si no fueron inyectados
    if wallets_summary is None:
        try:
            wallets_summary = get_wallets_summary()
        except Exception as ex:
            print(f"⚠️ Error cargando wallets para Excel: {ex}")
            wallets_summary = []

    if fx_transactions is None:
        try:
            fx_transactions = list_fx_transactions(limit=1000)
        except Exception as ex:
            print(f"⚠️ Error cargando transacciones FX para Excel: {ex}")
            fx_transactions = []

    if not transacciones and not fx_transactions and not wallets_summary:
        return False, None, "No hay transacciones ni saldos para exportar."

    wb = None
    try:
        wb = openpyxl.Workbook()

        # Paleta institucional Neobanco
        NAVY_HEADER = "1A365D"
        NAVY_SUBHEADER = "2A4365"
        GREEN_INGRESOS = "2E7D32"
        RED_EGRESOS = "C62828"
        BLUE_BALANCE = "1565C0"
        LIGHT_GREEN_FILL = "E8F5E9"
        LIGHT_RED_FILL = "FFEBEE"
        LIGHT_BLUE_FILL = "E3F2FD"
        LIGHT_GRAY_FILL = "F8FAFC"
        BORDER_COLOR = "D1D5DB"

        font_title = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
        font_section_header = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        font_card_title = Font(name="Calibri", size=10, bold=True, color="4B5563")
        font_kpi_usd = Font(name="Calibri", size=11, bold=True, color=GREEN_INGRESOS)
        font_header = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        font_bold = Font(name="Calibri", size=10, bold=True, color="1F2937")
        font_regular = Font(name="Calibri", size=10, color="1F2937")
        font_muted = Font(name="Calibri", size=9, italic=True, color="6B7280")

        align_center = Alignment(horizontal="center", vertical="center")
        align_right = Alignment(horizontal="right", vertical="center")
        align_left = Alignment(horizontal="left", vertical="center")

        thin_side = Side(border_style="thin", color=BORDER_COLOR)
        border_all = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        # ==========================================
        # 1. HOJA 1: "Dashboard y Balances"
        # ==========================================
        ws_dash = wb.active
        ws_dash.title = "Dashboard y Balances"
        ws_dash.views.sheetView[0].showGridLines = True

        ws_dash.merge_cells("A1:F2")
        cell_title = ws_dash["A1"]
        cell_title.value = "REPORTE GERENCIAL, ARQUEO DE TESORERÍA Y AUDITORÍA BANCARIA"
        cell_title.font = font_title
        cell_title.fill = PatternFill(start_color=NAVY_HEADER, end_color=NAVY_HEADER, fill_type="solid")
        cell_title.alignment = align_center

        # KPI 1: Ingresos de Ventas y Cobros
        ws_dash.merge_cells("A4:B4")
        ws_dash["A4"] = "TOTAL INGRESOS"
        ws_dash["A4"].font = font_card_title
        ws_dash["A4"].alignment = align_center
        ws_dash.merge_cells("A5:B5")
        ws_dash["A5"] = '=SUMIF(\'Ventas y Cobros\'!F:F, "Ingreso", \'Ventas y Cobros\'!D:D)'
        ws_dash["A5"].font = Font(name="Calibri", size=14, bold=True, color=GREEN_INGRESOS)
        ws_dash["A5"].number_format = '"Bs. "#,##0.00'
        ws_dash["A5"].alignment = align_center
        ws_dash.merge_cells("A6:B6")
        ws_dash["A6"] = '=SUMIF(\'Ventas y Cobros\'!F:F, "Ingreso", \'Ventas y Cobros\'!E:E)'
        ws_dash["A6"].font = font_kpi_usd
        ws_dash["A6"].number_format = '"US$ "#,##0.00'
        ws_dash["A6"].alignment = align_center
        for row in ws_dash["A4:B6"]:
            for cell in row:
                cell.fill = PatternFill(start_color=LIGHT_GREEN_FILL, end_color=LIGHT_GREEN_FILL, fill_type="solid")
                cell.border = border_all

        # KPI 2: Egresos
        ws_dash.merge_cells("C4:D4")
        ws_dash["C4"] = "TOTAL EGRESOS"
        ws_dash["C4"].font = font_card_title
        ws_dash["C4"].alignment = align_center
        ws_dash.merge_cells("C5:D5")
        ws_dash["C5"] = '=SUMIF(\'Ventas y Cobros\'!F:F, "Egreso", \'Ventas y Cobros\'!D:D)'
        ws_dash["C5"].font = Font(name="Calibri", size=14, bold=True, color=RED_EGRESOS)
        ws_dash["C5"].number_format = '"Bs. "#,##0.00'
        ws_dash["C5"].alignment = align_center
        ws_dash.merge_cells("C6:D6")
        ws_dash["C6"] = '=SUMIF(\'Ventas y Cobros\'!F:F, "Egreso", \'Ventas y Cobros\'!E:E)'
        ws_dash["C6"].font = font_kpi_usd
        ws_dash["C6"].number_format = '"US$ "#,##0.00'
        ws_dash["C6"].alignment = align_center
        for row in ws_dash["C4:D6"]:
            for cell in row:
                cell.fill = PatternFill(start_color=LIGHT_RED_FILL, end_color=LIGHT_RED_FILL, fill_type="solid")
                cell.border = border_all

        # KPI 3: Balance Neto de Operaciones
        ws_dash.merge_cells("E4:F4")
        ws_dash["E4"] = "BALANCE NETO COMERCIAL"
        ws_dash["E4"].font = font_card_title
        ws_dash["E4"].alignment = align_center
        ws_dash.merge_cells("E5:F5")
        ws_dash["E5"] = "=A5-C5"
        ws_dash["E5"].font = Font(name="Calibri", size=14, bold=True, color=BLUE_BALANCE)
        ws_dash["E5"].number_format = '"Bs. "#,##0.00'
        ws_dash["E5"].alignment = align_center
        ws_dash.merge_cells("E6:F6")
        ws_dash["E6"] = "=A6-C6"
        ws_dash["E6"].font = Font(name="Calibri", size=11, bold=True, color=BLUE_BALANCE)
        ws_dash["E6"].number_format = '"US$ "#,##0.00'
        ws_dash["E6"].alignment = align_center
        for row in ws_dash["E4:F6"]:
            for cell in row:
                cell.fill = PatternFill(start_color=LIGHT_BLUE_FILL, end_color=LIGHT_BLUE_FILL, fill_type="solid")
                cell.border = border_all

        # --- SECCIÓN: ARQUEO DE SALDOS REALES Y BILLETERAS ---
        ws_dash.merge_cells("A8:F8")
        cell_sec_w = ws_dash["A8"]
        cell_sec_w.value = "ARQUEO DE LIQUIDEZ Y BILLETERAS DE TESORERÍA"
        cell_sec_w.font = font_section_header
        cell_sec_w.fill = PatternFill(start_color=NAVY_HEADER, end_color=NAVY_HEADER, fill_type="solid")
        cell_sec_w.alignment = align_center

        headers_wallets = [
            "Billetera / Cuenta",
            "Tipo de Billetera",
            "Moneda",
            "Saldo Disponible",
            "Equivalente USD",
            "% Patrimonio",
        ]
        for col_i, h_text in enumerate(headers_wallets, 1):
            c = ws_dash.cell(row=9, column=col_i, value=h_text)
            c.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
            c.fill = PatternFill(start_color=NAVY_SUBHEADER, end_color=NAVY_SUBHEADER, fill_type="solid")
            c.alignment = align_center
            c.border = border_all

        # Tasa BCV para consolidación
        tasa_usd_bcv, tasa_eur_bcv = obtener_tasas_bcv_cache()
        if tasa_usd_bcv <= 0:
            tasa_usd_bcv = 56.50
        if tasa_eur_bcv <= 0:
            tasa_eur_bcv = round(tasa_usd_bcv * 1.08, 2)

        # Cálculo de patrimonio total para los porcentajes
        total_eq_usd = 0.0
        for w in wallets_summary:
            bal = float(w.get("balance", 0.0) or 0.0)
            curr = str(w.get("currency", "USD")).upper()
            if curr == "USD":
                total_eq_usd += bal
            else:
                total_eq_usd += (bal / tasa_usd_bcv) if tasa_usd_bcv > 0 else 0.0
        total_eq_usd = round(total_eq_usd, 2)

        start_row_w = 10
        cur_row = start_row_w
        for w in wallets_summary:
            w_name = str(w.get("name", "Billetera"))
            w_type = str(w.get("type", ""))
            tipo_desc = "Efectivo USD" if w_type == "cash_usd" else ("Digital (Zelle/etc)" if w_type == "digital_usd" else "Banco Pago Móvil")
            curr = str(w.get("currency", "USD")).upper()
            bal = float(w.get("balance", 0.0) or 0.0)
            eq_usd = bal if curr == "USD" else ((bal / tasa_usd_bcv) if tasa_usd_bcv > 0 else 0.0)
            pct = (eq_usd / total_eq_usd) if total_eq_usd > 0 else 0.0

            c_name = ws_dash.cell(row=cur_row, column=1, value=w_name)
            c_name.font = font_bold
            c_name.border = border_all

            c_type = ws_dash.cell(row=cur_row, column=2, value=tipo_desc)
            c_type.font = font_regular
            c_type.border = border_all

            c_curr = ws_dash.cell(row=cur_row, column=3, value=curr)
            c_curr.font = font_regular
            c_curr.alignment = align_center
            c_curr.border = border_all

            c_bal = ws_dash.cell(row=cur_row, column=4, value=bal)
            c_bal.font = font_bold
            c_bal.alignment = align_right
            c_bal.number_format = '"US$ "#,##0.00' if curr == "USD" else '"Bs. "#,##0.00'
            c_bal.border = border_all

            c_eq = ws_dash.cell(row=cur_row, column=5, value=round(eq_usd, 2))
            c_eq.font = font_regular
            c_eq.alignment = align_right
            c_eq.number_format = '"US$ "#,##0.00'
            c_eq.border = border_all

            c_pct = ws_dash.cell(row=cur_row, column=6, value=pct)
            c_pct.font = font_regular
            c_pct.alignment = align_right
            c_pct.number_format = "0.0%"
            c_pct.border = border_all

            cur_row += 1

        # Fila de Totales de Billeteras / Patrimonio Consolidado
        ws_dash.merge_cells(f"A{cur_row}:D{cur_row}")
        c_tot_label = ws_dash[f"A{cur_row}"]
        c_tot_label.value = "PATRIMONIO TOTAL CONSOLIDADO EN USD"
        c_tot_label.font = Font(name="Calibri", size=10, bold=True, color="1F2937")
        c_tot_label.alignment = align_right
        for c in ws_dash[f"A{cur_row}:D{cur_row}"][0]:
            c.fill = PatternFill(start_color=LIGHT_GREEN_FILL, end_color=LIGHT_GREEN_FILL, fill_type="solid")
            c.border = border_all

        c_tot_usd = ws_dash.cell(row=cur_row, column=5, value=total_eq_usd)
        c_tot_usd.font = Font(name="Calibri", size=11, bold=True, color=GREEN_INGRESOS)
        c_tot_usd.number_format = '"US$ "#,##0.00'
        c_tot_usd.alignment = align_right
        c_tot_usd.fill = PatternFill(start_color=LIGHT_GREEN_FILL, end_color=LIGHT_GREEN_FILL, fill_type="solid")
        c_tot_usd.border = border_all

        c_tot_pct = ws_dash.cell(row=cur_row, column=6, value=1.0 if total_eq_usd > 0 else 0.0)
        c_tot_pct.font = font_bold
        c_tot_pct.number_format = "0.0%"
        c_tot_pct.alignment = align_right
        c_tot_pct.fill = PatternFill(start_color=LIGHT_GREEN_FILL, end_color=LIGHT_GREEN_FILL, fill_type="solid")
        c_tot_pct.border = border_all

        # Nota al pie de tasa de cambio utilizada
        cur_row += 2
        ws_dash.merge_cells(f"A{cur_row}:F{cur_row}")
        c_nota = ws_dash[f"A{cur_row}"]
        c_nota.value = f"* Nota: Equivalentes en divisas calculados con Tasa Oficial BCV de referencia: Bs. {tasa_usd_bcv:,.2f} / USD"
        c_nota.font = font_muted

        # ==========================================
        # 2. HOJA 2: "Ventas y Cobros"
        # ==========================================
        ws_mov = wb.create_sheet(title="Ventas y Cobros")
        ws_mov.views.sheetView[0].showGridLines = True
        headers_mov = [
            "Fecha",
            "Referencia",
            "Banco / Canal",
            "Monto (Bs)",
            "Monto (USD)",
            "Tipo",
            "Moneda Original",
            "Billetera Receptora",
            "Origen / Emisor",
            "Categoría",
            "Conciliación Bancaria",
            "Descripción",
        ]

        for col_idx, text in enumerate(headers_mov, 1):
            cell = ws_mov.cell(row=1, column=col_idx, value=text)
            cell.font = font_header
            cell.fill = PatternFill(start_color=NAVY_HEADER, end_color=NAVY_HEADER, fill_type="solid")
            cell.alignment = align_center

        for r_idx, t in enumerate(transacciones, 2):
            ws_mov.cell(row=r_idx, column=1, value=str(t.get("fecha", "")))
            ws_mov.cell(row=r_idx, column=2, value=str(t.get("referencia", "")))
            ws_mov.cell(row=r_idx, column=3, value=str(t.get("banco", "")))

            moneda_t = str(t.get("moneda", "USD")).upper()
            m_bs_raw = float(t.get("monto_bs", 0) or 0.0)
            m_usd_raw = float(t.get("monto_usd", 0) or 0.0)

            # Normalizar contravalores para que las fórmulas SUMIF de la Hoja 1 sumen monedas homogéneas
            if m_bs_raw <= 0 and m_usd_raw > 0:
                tasa_ref = tasa_eur_bcv if moneda_t == "EUR" else tasa_usd_bcv
                m_bs_norm = round(m_usd_raw * tasa_ref, 2)
            else:
                m_bs_norm = round(m_bs_raw, 2)

            if moneda_t == "EUR":
                if m_usd_raw > 0 and tasa_usd_bcv > 0:
                    m_usd_norm = round((m_usd_raw * tasa_eur_bcv) / tasa_usd_bcv, 2)
                elif m_bs_norm > 0 and tasa_usd_bcv > 0:
                    m_usd_norm = round(m_bs_norm / tasa_usd_bcv, 2)
                else:
                    m_usd_norm = 0.0
            elif m_usd_raw <= 0 and m_bs_norm > 0 and tasa_usd_bcv > 0:
                m_usd_norm = round(m_bs_norm / tasa_usd_bcv, 2)
            else:
                m_usd_norm = round(m_usd_raw, 2)

            tipo_raw = str(t.get("tipo", "Ingreso")).strip().capitalize()
            es_egreso_fila = tipo_raw == "Egreso"
            tipo_norm = "Egreso" if es_egreso_fila else "Ingreso"

            c_bs = ws_mov.cell(row=r_idx, column=4, value=m_bs_norm)
            c_bs.number_format = '"Bs. "#,##0.00'
            if es_egreso_fila:
                c_bs.font = Font(name="Calibri", size=10, bold=True, color=RED_EGRESOS)

            c_usd = ws_mov.cell(row=r_idx, column=5, value=m_usd_norm)
            c_usd.number_format = '"US$ "#,##0.00'
            if es_egreso_fila:
                c_usd.font = Font(name="Calibri", size=10, bold=True, color=RED_EGRESOS)

            c_tipo = ws_mov.cell(row=r_idx, column=6, value=tipo_norm)
            c_tipo.alignment = align_center
            c_tipo.font = Font(
                name="Calibri",
                size=10,
                bold=True,
                color=RED_EGRESOS if es_egreso_fila else GREEN_INGRESOS,
            )

            # Moneda original explícita y billetera receptora
            ws_mov.cell(row=r_idx, column=7, value=moneda_t).alignment = align_center
            ws_mov.cell(row=r_idx, column=8, value=resolver_billetera_transaccion(t))

            ws_mov.cell(row=r_idx, column=9, value=str(t.get("origen", "")))
            ws_mov.cell(row=r_idx, column=10, value=str(t.get("categoria", "")))

            # Estatus de Conciliación con formato condicional visual
            estado_conc = str(t.get("estado_conciliacion", "PENDIENTE")).upper()
            c_conc = ws_mov.cell(row=r_idx, column=11, value=estado_conc)
            c_conc.alignment = align_center
            if estado_conc == "CONCILIADO":
                c_conc.font = Font(name="Calibri", size=10, bold=True, color=GREEN_INGRESOS)
            elif estado_conc == "NO_ACREDITADO":
                c_conc.font = Font(name="Calibri", size=10, bold=True, color=RED_EGRESOS)

            ws_mov.cell(row=r_idx, column=12, value=str(t.get("descripcion", "")))

        # ==========================================
        # 3. HOJA 3: "Operaciones Cambiarias FX"
        # ==========================================
        ws_fx = wb.create_sheet(title="Operaciones Cambiarias FX")
        ws_fx.views.sheetView[0].showGridLines = True
        headers_fx = [
            "Fecha y Hora",
            "Operación",
            "Monto USD",
            "Tasa de Cambio (VES/USD)",
            "Contravalor en Bs.",
            "Billetera Origen",
            "Billetera Destino",
            "Ref. Comprobante",
            "Notas / Detalle",
        ]

        for col_idx, text in enumerate(headers_fx, 1):
            cell = ws_fx.cell(row=1, column=col_idx, value=text)
            cell.font = font_header
            cell.fill = PatternFill(start_color=NAVY_HEADER, end_color=NAVY_HEADER, fill_type="solid")
            cell.alignment = align_center

        if not fx_transactions:
            ws_fx.merge_cells("A2:I2")
            cell_vacia = ws_fx["A2"]
            cell_vacia.value = "No se registran operaciones cambiarias (FX) en el período seleccionado."
            cell_vacia.font = font_muted
            cell_vacia.alignment = align_center
        else:
            for r_idx, fx in enumerate(fx_transactions, 2):
                ws_fx.cell(row=r_idx, column=1, value=str(fx.get("created_at", "")))

                op_tipo = str(fx.get("operation_type", "")).upper()
                op_desc = "COMPRA USD" if op_tipo == "BUY_USD" else "VENTA USD"
                c_op = ws_fx.cell(row=r_idx, column=2, value=op_desc)
                c_op.alignment = align_center
                if op_tipo == "BUY_USD":
                    c_op.font = Font(name="Calibri", size=10, bold=True, color=GREEN_INGRESOS)
                else:
                    c_op.font = Font(name="Calibri", size=10, bold=True, color=BLUE_BALANCE)

                c_usd = ws_fx.cell(row=r_idx, column=3, value=float(fx.get("usd_amount", 0.0) or 0.0))
                c_usd.number_format = '"US$ "#,##0.00'
                c_usd.alignment = align_right

                c_rate = ws_fx.cell(row=r_idx, column=4, value=float(fx.get("exchange_rate", 0.0) or 0.0))
                c_rate.number_format = '#,##0.00'
                c_rate.alignment = align_right

                c_ves = ws_fx.cell(row=r_idx, column=5, value=float(fx.get("ves_amount", 0.0) or 0.0))
                c_ves.number_format = '"Bs. "#,##0.00'
                c_ves.alignment = align_right

                src_name = str(fx.get("source_wallet_name") or fx.get("source_wallet_id") or "")
                tgt_name = str(fx.get("target_wallet_name") or fx.get("target_wallet_id") or "")
                ws_fx.cell(row=r_idx, column=6, value=src_name)
                ws_fx.cell(row=r_idx, column=7, value=tgt_name)

                ref_pm = str(fx.get("reference_pago_movil") or "")
                ws_fx.cell(row=r_idx, column=8, value=ref_pm)

                notas_val = str(fx.get("notes") or "")
                ws_fx.cell(row=r_idx, column=9, value=notas_val)

        # Ajuste inteligente de anchos de columna para todas las hojas
        for ws in [ws_dash, ws_mov, ws_fx]:
            for col in ws.columns:
                max_len = 0
                for cell in col:
                    val_str = str(cell.value or "")
                    if cell.coordinate in ws.merged_cells:
                        continue
                    max_len = max(max_len, len(val_str))
                col_letter = get_column_letter(col[0].column)
                ws.column_dimensions[col_letter].width = max(max_len + 4, 15)

        buffer = io.BytesIO()
        wb.save(buffer)
        excel_bytes = buffer.getvalue()
        buffer.close()
        return True, excel_bytes, "Reporte Excel generado con éxito."

    except Exception as ex:
        return False, None, f"Error al exportar Excel: {str(ex)}"
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass
            del wb
        gc.collect()


def generar_reporte_excel(
    transacciones: list,
    ruta_guardado: str,
    wallets_summary: list = None,
    fx_transactions: list = None,
) -> tuple[bool, str]:
    """Genera y guarda el reporte Excel contable en la ruta indicada del sistema de archivos."""
    exito, excel_bytes, msg = generar_reporte_excel_bytes(
        transacciones,
        wallets_summary=wallets_summary,
        fx_transactions=fx_transactions,
    )
    if not exito or not excel_bytes:
        return False, msg

    try:
        with open(ruta_guardado, "wb") as f:
            f.write(excel_bytes)
        return True, "Reporte Excel guardado con éxito."
    except Exception as ex:
        return False, f"Error al guardar Excel: {str(ex)}"
