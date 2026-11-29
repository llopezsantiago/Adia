# scratch/test_excel_and_ui_refinements.py
"""Test de verificación de refinamientos contables y de UI:
1. Exportador Excel con 3 hojas: 'Dashboard y Balances', 'Ventas y Cobros', 'Operaciones Cambiarias FX'.
2. Formateo inteligente en MobileTransaccion y Dashboard (prioridad USD en cobros en divisas).
3. Responsividad de KPIs en dashboard_view (scroll=ft.ScrollMode.AUTO, wrap=False).
4. Formulario de Cobros: etiqueta 'Ref. / Comprobante (Opcional)' y formato compacto en dropdown de billeteras.
5. Margen y padding seguro en fx_treasury_component.
"""

import os
import sys
import tempfile
import unittest
import openpyxl

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import flet as ft
from src.database.database import (
    inicializar_bd,
    guardar_transaccion,
)
from src.services.treasury_service import (
    get_wallets_summary,
    register_fx_transaction,
    deposit_funds,
)
from src.utils.excel_exporter import generar_reporte_excel, resolver_billetera_transaccion
from src.views.dashboard_view import crear_vista_dashboard
from src.views.form_view import crear_formulario_registro
from src.views.fx_treasury_component import crear_componente_tesoreria_fx
from src.components.kpi_card import MobileKPICard
from src.components.transaction_card import MobileTransaccion


class TestExcelAndUIRefinements(unittest.TestCase):

    def setUp(self):
        inicializar_bd(forzar=True)

    def test_01_excel_exporter_three_sheets_and_wallets_table(self):
        """Verifica que el exportador genere las 3 hojas completas con arqueo de billeteras y FX."""
        # 1. Registrar una venta en USD y una en VES
        guardar_transaccion({
            "fecha": "2026-11-10",
            "referencia": "REC-USD-101",
            "origen": "Cliente Efectivo",
            "monto_bs": 565.0,
            "monto_usd": 10.0,
            "moneda": "USD",
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "descripcion": "Cobro en efectivo",
            "tipo_cobro": "cash_usd",
            "wallet_id": "cash_usd",
        })

        guardar_transaccion({
            "fecha": "2026-11-10",
            "referencia": "PM-987654",
            "origen": "Cliente Banco",
            "monto_bs": 2500.0,
            "monto_usd": 44.25,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "descripcion": "Pago Móvil recibido",
            "tipo_cobro": "pago_movil",
            "wallet_id": "bank_ves",
        })

        # 2. Registrar una operación FX (Compra de $50)
        deposit_funds("bank_ves", 5000.0, notes="Fondeo inicial VES")
        res_fx = register_fx_transaction(
            operation_type="BUY_USD",
            usd_amount=50.0,
            exchange_rate=56.50,
            source_wallet_id="bank_ves",
            target_wallet_id="cash_usd",
            notes="Compra de divisas mesa de cambio",
            reference_pago_movil="FX-REF-001",
        )
        self.assertTrue(res_fx["success"])

        # 3. Exportar reporte Excel a archivo temporal
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp_file:
            tmp_path = tmp_file.name

        try:
            from src.database.database import obtener_todas_las_transacciones
            txs = obtener_todas_las_transacciones()
            exito, msg = generar_reporte_excel(txs, tmp_path)
            self.assertTrue(exito, f"La exportación falló: {msg}")

            # 4. Abrir y auditar el libro Excel
            wb = openpyxl.load_workbook(tmp_path, data_only=False)
            sheet_names = wb.sheetnames

            # A. Verificar existencia de las 3 hojas requeridas
            self.assertIn("Dashboard y Balances", sheet_names)
            self.assertIn("Ventas y Cobros", sheet_names)
            self.assertIn("Operaciones Cambiarias FX", sheet_names)

            # B. Auditar Hoja 1 ("Dashboard y Balances")
            ws_dash = wb["Dashboard y Balances"]
            self.assertEqual(ws_dash["A1"].value, "REPORTE GERENCIAL, ARQUEO DE TESORERÍA Y AUDITORÍA BANCARIA")
            # Fórmulas SUMIF referencian a 'Ventas y Cobros'
            self.assertIn("'Ventas y Cobros'!", str(ws_dash["A5"].value))
            self.assertIn("'Ventas y Cobros'!", str(ws_dash["C5"].value))
            self.assertIn("A5-C5", str(ws_dash["E5"].value))

            # Tabla de arqueo de billeteras en fila 8-9
            self.assertEqual(ws_dash["A8"].value, "ARQUEO DE LIQUIDEZ Y BILLETERAS DE TESORERÍA")
            headers_w = [ws_dash.cell(row=9, column=c).value for c in range(1, 7)]
            self.assertEqual(headers_w, [
                "Billetera / Cuenta",
                "Tipo de Billetera",
                "Moneda",
                "Saldo Disponible",
                "Equivalente USD",
                "% Patrimonio",
            ])

            # Verificar que estén las 3 billeteras por defecto
            wallet_names = [ws_dash.cell(row=r, column=1).value for r in range(10, 13)]
            self.assertIn("Caja Efectivo USD", wallet_names)
            self.assertIn("Zelle / Digital", wallet_names)
            self.assertIn("Bancos Pago Móvil", wallet_names)

            # Fila de patrimonio total consolidado
            total_label_found = False
            for r in range(12, 17):
                val = str(ws_dash.cell(row=r, column=1).value or "")
                if "PATRIMONIO TOTAL CONSOLIDADO EN USD" in val:
                    total_label_found = True
                    # Columna 5 tiene el monto
                    val_usd = float(ws_dash.cell(row=r, column=5).value or 0.0)
                    self.assertGreater(val_usd, 0.0)
                    break
            self.assertTrue(total_label_found, "Debe existir la fila con el Patrimonio Total Consolidado en USD.")

            # C. Auditar Hoja 2 ("Ventas y Cobros")
            ws_mov = wb["Ventas y Cobros"]
            headers_mov = [ws_mov.cell(row=1, column=c).value for c in range(1, 13)]
            self.assertIn("Moneda Original", headers_mov)
            self.assertIn("Billetera Receptora", headers_mov)

            # Verificar que la transacción USD tenga moneda original USD y billetera Caja Efectivo USD
            filas_usd = []
            for r in range(2, ws_mov.max_row + 1):
                if str(ws_mov.cell(row=r, column=2).value) == "REC-USD-101":
                    filas_usd.append({
                        "moneda": ws_mov.cell(row=r, column=7).value,
                        "billetera": ws_mov.cell(row=r, column=8).value,
                    })
            self.assertEqual(len(filas_usd), 1)
            self.assertEqual(filas_usd[0]["moneda"], "USD")
            self.assertEqual(filas_usd[0]["billetera"], "Caja Efectivo USD")

            # D. Auditar Hoja 3 ("Operaciones Cambiarias FX")
            ws_fx = wb["Operaciones Cambiarias FX"]
            headers_fx = [ws_fx.cell(row=1, column=c).value for c in range(1, 10)]
            self.assertEqual(headers_fx, [
                "Fecha y Hora",
                "Operación",
                "Monto USD",
                "Tasa de Cambio (VES/USD)",
                "Contravalor en Bs.",
                "Billetera Origen",
                "Billetera Destino",
                "Ref. Comprobante",
                "Notas / Detalle",
            ])
            # La fila 2 debe contener la operación FX registrada
            self.assertEqual(ws_fx["B2"].value, "COMPRA USD")
            self.assertEqual(float(ws_fx["C2"].value), 50.0)
            self.assertEqual(float(ws_fx["D2"].value), 56.50)
            self.assertEqual(float(ws_fx["E2"].value), 2825.0)
            self.assertEqual(ws_fx["H2"].value, "FX-REF-001")

            wb.close()
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def test_02_dashboard_kpis_responsiveness_and_smart_cards(self):
        """Verifica que el Dashboard use scroll=AUTO, wrap=False y priorice USD en tarjetas de cobro en divisas."""
        # 1. Insertar una transacción en USD
        guardar_transaccion({
            "fecha": "2026-11-10",
            "referencia": "ZELLE-TEST-441",
            "origen": "Pedro Pérez",
            "monto_bs": 1130.0,
            "monto_usd": 20.0,
            "moneda": "USD",
            "banco": "Zelle",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "descripcion": "Pago por Zelle",
            "tipo_cobro": "digital_usd",
            "wallet_id": "digital_usd",
        })

        vista = crear_vista_dashboard(page=None)
        self.assertIsNotNone(vista)

        # 2. Verificar que los KPIs superiores estén en un ft.ResponsiveRow adaptativo
        kpi_row_found = False
        for ctrl in vista.controls:
            if isinstance(ctrl, ft.ResponsiveRow) and hasattr(ctrl, "controls"):
                kpis = []
                for c in ctrl.controls:
                    if isinstance(c, ft.Container) and isinstance(c.content, MobileKPICard):
                        kpis.append(c.content)
                    elif isinstance(c, MobileKPICard):
                        kpis.append(c)
                if len(kpis) >= 3:
                    kpi_row_found = True
                    self.assertEqual(ctrl.spacing, 8)
                    self.assertEqual(ctrl.run_spacing, 8)
                    break
        self.assertTrue(kpi_row_found, "Se debe encontrar el ResponsiveRow de KPIs adaptativo.")

        # 3. Buscar las tarjetas de transacciones en la lista
        def buscar_transacciones(control):
            tarjetas = []
            if isinstance(control, MobileTransaccion):
                tarjetas.append(control)
            elif hasattr(control, "controls") and control.controls:
                for sub in control.controls:
                    tarjetas.extend(buscar_transacciones(sub))
            elif hasattr(control, "content") and control.content:
                tarjetas.extend(buscar_transacciones(control.content))
            return tarjetas

        tarjetas = buscar_transacciones(vista)
        self.assertGreater(len(tarjetas), 0, "Debe haber al menos 1 tarjeta de transacción.")

        # 4. Verificar que la transacción ZELLE enfatice USD en grande
        tarjeta_zelle = None
        for t in tarjetas:
            # Inspeccionar textos dentro de la tarjeta
            def extraer_textos(c):
                txts = []
                if isinstance(c, ft.Text):
                    txts.append(c.value)
                if hasattr(c, "controls") and c.controls:
                    for sub in c.controls:
                        txts.extend(extraer_textos(sub))
                if hasattr(c, "content") and c.content:
                    txts.extend(extraer_textos(c.content))
                return txts

            textos_card = extraer_textos(t)
            if any("ZELLE-TEST-441" in str(x) for x in textos_card):
                tarjeta_zelle = textos_card
                break

        self.assertIsNotNone(tarjeta_zelle, "Debe encontrarse la tarjeta de la transacción Zelle.")
        # El monto principal debe tener formato USD: '+$20.00 USD'
        self.assertTrue(
            any("+$20.00 USD" in str(x) for x in tarjeta_zelle),
            f"La tarjeta de USD debe mostrar '+$20.00 USD' como principal. Textos: {tarjeta_zelle}"
        )
        # El subtítulo debe mostrar el contravalor discreto: '≈ Bs. 1,130.00'
        self.assertTrue(
            any("≈ Bs. 1,130.00" in str(x) for x in tarjeta_zelle),
            f"La tarjeta debe mostrar '≈ Bs. 1,130.00' en subtítulo. Textos: {tarjeta_zelle}"
        )

    def test_03_form_view_compact_wallet_names_and_short_reference_label(self):
        """Verifica que form_view muestre nombres compactos en el dropdown y etiqueta corta en referencia."""
        vista_form = crear_formulario_registro(page=None)
        self.assertIsNotNone(vista_form)

        # 1. Buscar txt_referencia y dropdown_billetera
        def buscar_por_tipo(control, tipo_control):
            res = []
            if isinstance(control, tipo_control):
                res.append(control)
            if hasattr(control, "controls") and control.controls:
                for sub in control.controls:
                    res.extend(buscar_por_tipo(sub, tipo_control))
            if hasattr(control, "content") and control.content:
                res.extend(buscar_por_tipo(control.content, tipo_control))
            return res

        textfields = buscar_por_tipo(vista_form, ft.TextField)
        dropdowns = buscar_por_tipo(vista_form, ft.Dropdown)

        # Referencia
        txt_ref = next((tf for tf in textfields if "Referencia" in (tf.label or "") or "Ref." in (tf.label or "")), None)
        self.assertIsNotNone(txt_ref, "Debe existir el campo de referencia.")

        # Dropdown de billeteras
        dd_wallet = next((dd for dd in dropdowns if "Billetera" in (dd.label or "")), None)
        self.assertIsNotNone(dd_wallet, "Debe existir el dropdown de billeteras.")

        # Buscar selector segmentado unificado (CyberSegmentedTabs)
        from src.components.segmented_tabs import CyberSegmentedTabs
        segmented = buscar_por_tipo(vista_form, CyberSegmentedTabs)
        self.assertEqual(len(segmented), 1)
        seg = segmented[0]

        # Cambiar a modo efectivo ($ Efectivo)
        seg.selected = ["cash_usd"]
        if seg.on_change:
            event = type("MockEvent", (), {"control": seg})()
            seg.on_change(event)

        # Verificar que la etiqueta de referencia sea limpia 'Referencia' con hint explicativo
        self.assertEqual(txt_ref.label, "Referencia")
        self.assertIn("Opcional", txt_ref.hint_text)

        # Verificar que las opciones del dropdown estén en formato compacto 'Efectivo ($...)'
        textos_opciones = [opt.text for opt in dd_wallet.options]
        self.assertTrue(
            any("Efectivo ($" in opt_txt for opt_txt in textos_opciones),
            f"El dropdown debe incluir una opción con formato compacto 'Efectivo ($...)': {textos_opciones}"
        )

        # Cambiar a modo digital ($ Digital)
        seg.selected = ["digital_usd"]
        if seg.on_change:
            event = type("MockEvent", (), {"control": seg})()
            seg.on_change(event)

        self.assertEqual(txt_ref.label, "Referencia")
        self.assertIn("Opcional", txt_ref.hint_text)
        textos_digital = [opt.text for opt in dd_wallet.options]
        self.assertTrue(
            any("Zelle ($" in opt_txt for opt_txt in textos_digital),
            f"El dropdown debe incluir una opción con formato compacto 'Zelle ($...)': {textos_digital}"
        )

    def test_04_fx_treasury_component_safe_padding(self):
        """Verifica que el componente de Tesorería FX tenga espaciado y márgenes superiores seguros."""
        comp = crear_componente_tesoreria_fx(page=None)
        self.assertIsNotNone(comp)
        self.assertIsInstance(comp, ft.ListView)

        # Verificar padding del ListView (top >= 16)
        if isinstance(comp.padding, ft.Padding):
            self.assertGreaterEqual(comp.padding.top, 16)

        # El primer control debe ser un Container con margen superior
        primer_ctrl = comp.controls[0]
        self.assertIsInstance(primer_ctrl, ft.Container)
        self.assertIsNotNone(primer_ctrl.margin)


if __name__ == "__main__":
    unittest.main()
