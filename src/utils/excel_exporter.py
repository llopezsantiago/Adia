import gc
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


def generar_reporte_excel(transacciones: list, ruta_guardado: str) -> tuple[bool, str]:
    if not transacciones:
        return False, "No hay transacciones para exportar."

    wb = None
    try:
        wb = openpyxl.Workbook()

        NAVY_HEADER = "1A365D"
        GREEN_INGRESOS = "2E7D32"
        RED_EGRESOS = "C62828"
        LIGHT_GREEN_FILL = "E8F5E9"
        LIGHT_RED_FILL = "FFEBEE"
        LIGHT_BLUE_FILL = "E3F2FD"
        BORDER_COLOR = "D1D5DB"

        font_title = Font(name="Calibri", size=15, bold=True, color="FFFFFF")
        font_card_title = Font(name="Calibri", size=10, bold=True, color="4B5563")
        font_kpi_usd = Font(name="Calibri", size=11, bold=True, color="2E7D32")
        font_header = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        align_center = Alignment(horizontal="center", vertical="center")
        thin_side = Side(border_style="thin", color=BORDER_COLOR)
        border_all = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        # 1. Dashboard
        ws_dash = wb.active
        ws_dash.title = "Dashboard"
        ws_dash.views.sheetView[0].showGridLines = True

        ws_dash.merge_cells("A1:F2")
        cell_title = ws_dash["A1"]
        cell_title.value = "REPORTE GERENCIAL Y AUDITORÍA BANCARIA"
        cell_title.font = font_title
        cell_title.fill = PatternFill(start_color=NAVY_HEADER, end_color=NAVY_HEADER, fill_type="solid")
        cell_title.alignment = align_center

        # KPI Ingresos
        ws_dash.merge_cells("A4:B4")
        ws_dash["A4"] = "TOTAL INGRESOS"
        ws_dash["A4"].font = font_card_title
        ws_dash["A4"].alignment = align_center
        ws_dash.merge_cells("A5:B5")
        ws_dash["A5"] = '=SUMIF(Movimientos!F:F, "Ingreso", Movimientos!D:D)'
        ws_dash["A5"].font = Font(name="Calibri", size=15, bold=True, color=GREEN_INGRESOS)
        ws_dash["A5"].number_format = '"Bs. "#,##0.00'
        ws_dash["A5"].alignment = align_center
        ws_dash.merge_cells("A6:B6")
        ws_dash["A6"] = '=SUMIF(Movimientos!F:F, "Ingreso", Movimientos!E:E)'
        ws_dash["A6"].font = font_kpi_usd
        ws_dash["A6"].number_format = '"US$ "#,##0.00'
        ws_dash["A6"].alignment = align_center
        for row in ws_dash["A4:B6"]:
            for cell in row:
                cell.fill = PatternFill(start_color=LIGHT_GREEN_FILL, end_color=LIGHT_GREEN_FILL, fill_type="solid")
                cell.border = border_all

        # KPI Egresos
        ws_dash.merge_cells("C4:D4")
        ws_dash["C4"] = "TOTAL EGRESOS"
        ws_dash["C4"].font = font_card_title
        ws_dash["C4"].alignment = align_center
        ws_dash.merge_cells("C5:D5")
        ws_dash["C5"] = '=SUMIF(Movimientos!F:F, "Egreso", Movimientos!D:D)'
        ws_dash["C5"].font = Font(name="Calibri", size=15, bold=True, color=RED_EGRESOS)
        ws_dash["C5"].number_format = '"Bs. "#,##0.00'
        ws_dash["C5"].alignment = align_center
        ws_dash.merge_cells("C6:D6")
        ws_dash["C6"] = '=SUMIF(Movimientos!F:F, "Egreso", Movimientos!E:E)'
        ws_dash["C6"].font = font_kpi_usd
        ws_dash["C6"].number_format = '"US$ "#,##0.00'
        ws_dash["C6"].alignment = align_center
        for row in ws_dash["C4:D6"]:
            for cell in row:
                cell.fill = PatternFill(start_color=LIGHT_RED_FILL, end_color=LIGHT_RED_FILL, fill_type="solid")
                cell.border = border_all

        # KPI Balance
        ws_dash.merge_cells("E4:F4")
        ws_dash["E4"] = "BALANCE NETO"
        ws_dash["E4"].font = font_card_title
        ws_dash["E4"].alignment = align_center
        ws_dash.merge_cells("E5:F5")
        ws_dash["E5"] = "=A5-C5"
        ws_dash["E5"].font = Font(name="Calibri", size=15, bold=True, color="1565C0")
        ws_dash["E5"].number_format = '"Bs. "#,##0.00'
        ws_dash["E5"].alignment = align_center
        ws_dash.merge_cells("E6:F6")
        ws_dash["E6"] = "=A6-C6"
        ws_dash["E6"].font = Font(name="Calibri", size=15, bold=True, color="1565C0")
        ws_dash["E6"].number_format = '"US$ "#,##0.00'
        ws_dash["E6"].alignment = align_center
        for row in ws_dash["E4:F6"]:
            for cell in row:
                cell.fill = PatternFill(start_color=LIGHT_BLUE_FILL, end_color=LIGHT_BLUE_FILL, fill_type="solid")
                cell.border = border_all

        # 2. Pestaña Movimientos con soporte de auditoría
        ws_mov = wb.create_sheet(title="Movimientos")
        ws_mov.views.sheetView[0].showGridLines = True
        headers_mov = [
            "Fecha",
            "Referencia",
            "Banco",
            "Monto (Bs)",
            "Monto (USD)",
            "Tipo",
            "Origen / Emisor",
            "Categoría",
            "Conciliación Bancaria",  # ✅ Columna 10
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

            c_bs = ws_mov.cell(row=r_idx, column=4, value=float(t.get("monto_bs", 0)))
            c_bs.number_format = '"Bs. "#,##0.00'

            moneda_t = str(t.get("moneda", "USD")).upper()
            c_usd = ws_mov.cell(row=r_idx, column=5, value=float(t.get("monto_usd", 0)))
            c_usd.number_format = '"€ "#,##0.00' if moneda_t == "EUR" else '"US$ "#,##0.00'

            ws_mov.cell(row=r_idx, column=6, value=str(t.get("tipo", "")))
            ws_mov.cell(row=r_idx, column=7, value=str(t.get("origen", "")))
            ws_mov.cell(row=r_idx, column=8, value=str(t.get("categoria", "")))

            # Estatus de Conciliación con formato condicional visual
            estado_conc = str(t.get("estado_conciliacion", "PENDIENTE")).upper()
            c_conc = ws_mov.cell(row=r_idx, column=9, value=estado_conc)
            c_conc.alignment = align_center
            if estado_conc == "CONCILIADO":
                c_conc.font = Font(name="Calibri", size=10, bold=True, color="2E7D32")
            elif estado_conc == "NO_ACREDITADO":
                c_conc.font = Font(name="Calibri", size=10, bold=True, color="C62828")

            ws_mov.cell(row=r_idx, column=10, value=str(t.get("descripcion", "")))

        for ws in [ws_dash, ws_mov]:
            for col in ws.columns:
                max_len = max(len(str(cell.value or "")) for cell in col)
                col_letter = get_column_letter(col[0].column)
                ws.column_dimensions[col_letter].width = max(max_len + 4, 15)

        wb.save(ruta_guardado)
        return True, "Reporte Excel guardado con éxito."

    except Exception as ex:
        return False, f"Error al exportar Excel: {str(ex)}"
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass
            del wb
        gc.collect()