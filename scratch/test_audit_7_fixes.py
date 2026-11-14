# scratch/test_audit_7_fixes.py
"""Suite de pruebas para verificar la corrección de los 7 puntos de auditoría técnica:
1. Sin deadlock SQLite y actualización efectiva de billeteras al sincronizar transacciones remotas.
2. Refresco de tarjetas KPI en reconciliation_view (inicial y asíncrono).
3. Visibilidad inmediata de transacciones 'PENDIENTE' en Conciliación Bancaria (Sin Acreditar).
4. Conciliación de operaciones cambiarias FX, egresos bancarios y deducción de comisiones en bank_ves.
5. Normalización de contravalores multimoneda (USD/EUR/VES) en exportación Excel.
6. Aislamiento Multi-Tenant (negocio_id) en Billeteras, Historial FX y Movimientos Bancarios.
7. Sincronización real al editar Datos de la Empresa (RIF vs Código de Vinculación y sesión activa).
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch
import openpyxl
import flet as ft

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.database.database import (
    inicializar_bd,
    obtener_conexion_bd,
    guardar_transaccion,
    sincronizar_transacciones_remotas_a_local,
    insertar_movimientos_banco_lote,
    obtener_detalles_conciliacion_todos,
    obtener_balance_bancario_y_comisiones,
    crear_negocio_db,
    obtener_negocio_por_id,
    actualizar_datos_negocio_db,
    actualizar_saldo_billetera,
)
from src.core.session import SessionManager
from src.services.treasury_service import (
    get_wallets_summary,
    get_wallet_by_id,
    deposit_funds,
    register_fx_transaction,
    list_fx_transactions,
)
from src.services.reconciliation_engine import ejecutar_conciliacion_completa
from src.utils.excel_exporter import generar_reporte_excel
from src.views.reconciliation_view import crear_vista_conciliacion
from src.views.business_view import crear_vista_negocio


class TestAudit7Fixes(unittest.TestCase):

    def setUp(self):
        self.p1 = patch("src.services.cloud_sync_service.sincronizar_transaccion_cloud", return_value=True)
        self.p2 = patch("src.services.cloud_sync_service.sincronizar_negocio_cloud", return_value=True)
        self.p1.start()
        self.p2.start()

        inicializar_bd(forzar=True)
        conn = obtener_conexion_bd()
        c = conn.cursor()
        c.execute("PRAGMA foreign_keys = OFF")
        c.execute("DELETE FROM movimientos_banco")
        c.execute("DELETE FROM transacciones")
        c.execute("DELETE FROM fx_transactions")
        c.execute("DELETE FROM sesion_activa")
        c.execute("DELETE FROM empleados")
        c.execute("DELETE FROM usuarios_admin")
        c.execute("DELETE FROM negocios")
        c.execute("DELETE FROM wallets WHERE negocio_id IS NOT NULL AND negocio_id > 1")
        c.execute("UPDATE wallets SET balance = 0.0")
        c.execute("PRAGMA foreign_keys = ON")
        conn.commit()
        conn.close()
        SessionManager.cerrar_sesion()

    def tearDown(self):
        self.p1.stop()
        self.p2.stop()

    def test_01_remote_sync_no_deadlock_and_updates_wallets(self):
        """Punto 1: Verifica que sincronizar_transacciones_remotas_a_local no bloquee SQLite y acredite/debite billeteras."""
        remotas_mock = [
            {
                "fecha": "2026-11-13",
                "referencia": "SYNC-USD-001",
                "origen": "Cliente Remoto USD",
                "monto_bs": 5650.0,
                "monto_usd": 100.0,
                "moneda": "USD",
                "banco": "Caja Efectivo USD",
                "tipo": "Ingreso",
                "tipo_cobro": "cash_usd",
                "wallet_id": "cash_usd",
            },
            {
                "fecha": "2026-11-13",
                "referencia": "SYNC-EGR-002",
                "origen": "Gasto Remoto USD",
                "monto_bs": 1130.0,
                "monto_usd": 20.0,
                "moneda": "USD",
                "banco": "Caja Efectivo USD",
                "tipo": "Egreso",
                "tipo_cobro": "cash_usd",
                "wallet_id": "cash_usd",
            },
        ]
        with patch("src.services.cloud_sync_service.obtener_transacciones_cloud", return_value=remotas_mock):
            insertadas = sincronizar_transacciones_remotas_a_local(1, "ADIA-SYNC")
            self.assertEqual(insertadas, 2)

        w_cash = get_wallet_by_id("cash_usd", negocio_id=1)
        self.assertAlmostEqual(w_cash["balance"], 80.0, places=2)

    def test_02_and_03_pending_state_visible_and_reconciliation_kpis_populated(self):
        """Puntos 2 y 3: Verifica que un cobro recién registrado ('PENDIENTE') sea visible en Sin Acreditar y actualice KPIs."""
        guardar_transaccion({
            "fecha": "2026-11-13",
            "referencia": "PM-PEND-778899",
            "monto_bs": 3450.0,
            "monto_usd": 61.06,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "tipo_cobro": "pago_movil",
            "wallet_id": "bank_ves",
        })

        detalles = obtener_detalles_conciliacion_todos()
        refs_no_acred = [t["referencia"] for t in detalles["no_acreditados"]]
        self.assertIn("PM-PEND-778899", refs_no_acred)

        bal = obtener_balance_bancario_y_comisiones()
        self.assertAlmostEqual(bal["monto_no_acreditado"], 3450.0, places=2)
        self.assertEqual(bal["cant_no_acreditado"], 1)

        # Verificar que crear_vista_conciliacion pueble el KPI de Sin Acreditar desde el inicio
        vista_conc = crear_vista_conciliacion(page=None)
        textos = []
        def extraer(ctrl):
            if isinstance(ctrl, ft.Text):
                textos.append(ctrl.value or "")
            if hasattr(ctrl, "controls") and ctrl.controls:
                for sub in ctrl.controls:
                    extraer(sub)
            if hasattr(ctrl, "content") and ctrl.content:
                extraer(ctrl.content)
        extraer(vista_conc)
        self.assertTrue(any("3,450.00" in t for t in textos), f"El KPI debe mostrar Bs. 3,450.00. Textos: {textos}")

    def test_04_fx_and_expenses_reconciliation_and_commissions_deduction(self):
        """Punto 4: Verifica conciliación de SELL_USD, Egresos bancarios y deducción de comisiones en bank_ves."""
        # 1. Fondear cash_usd y bank_ves
        deposit_funds("cash_usd", 100.0, negocio_id=1)
        deposit_funds("bank_ves", 5000.0, negocio_id=1)

        # 2. Registrar venta de divisas SELL_USD ($50 @ 60 = Bs. 3,000) con ref Pago Móvil
        res_fx = register_fx_transaction(
            operation_type="SELL_USD",
            usd_amount=50.0,
            exchange_rate=60.0,
            source_wallet_id="cash_usd",
            target_wallet_id="bank_ves",
            reference_pago_movil="00998877",
            notes="Venta de 50 USD",
            negocio_id=1,
        )
        self.assertTrue(res_fx["success"])
        # Saldo bank_ves tras SELL_USD: 5000 + 3000 = 8000 Bs
        self.assertAlmostEqual(get_wallet_by_id("bank_ves", negocio_id=1)["balance"], 8000.0, places=2)

        # 3. Registrar un Egreso comercial por banco (Bs. 1,200)
        guardar_transaccion({
            "fecha": "2026-11-13",
            "referencia": "EGR-BANC-554433",
            "monto_bs": 1200.0,
            "monto_usd": 20.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Egreso",
            "tipo_cobro": "pago_movil",
            "wallet_id": "bank_ves",
        })

        # 4. Cargar extracto bancario con:
        #    - Abono de Bs. 3,000 de la venta FX (ref 00998877)
        #    - Débito de Bs. 1,200 del egreso comercial (ref EGR-BANC-554433)
        #    - Comisión bancaria de Bs. 15.00 (es_comision = 1)
        hoy_str = res_fx["created_at"][:10]
        insertar_movimientos_banco_lote([
            {
                "fecha": hoy_str,
                "referencia": "00998877",
                "monto_bs": 3000.0,
                "banco": "Banco de Venezuela",
                "tipo": "CREDITO",
                "descripcion": "Abono Pago Movil FX",
            },
            {
                "fecha": "2026-11-13",
                "referencia": "EGR-BANC-554433",
                "monto_bs": 1200.0,
                "banco": "Banco de Venezuela",
                "tipo": "DEBITO",
                "descripcion": "Pago Proveedor",
            },
            {
                "fecha": hoy_str,
                "referencia": "COM-001",
                "monto_bs": 15.0,
                "banco": "Banco de Venezuela",
                "tipo": "DEBITO",
                "es_comision": 1,
                "descripcion": "Comision Pago Movil",
            },
        ], negocio_id=1)

        # La comisión bancaria de Bs. 15.00 debió descontarse automáticamente de bank_ves (8000 - 15 = 7985)
        self.assertAlmostEqual(get_wallet_by_id("bank_ves", negocio_id=1)["balance"], 7985.0, places=2)

        # 5. Ejecutar conciliación completa
        res_conc = ejecutar_conciliacion_completa(negocio_id=1)
        self.assertEqual(res_conc["conciliados_nuevos"], 2)  # 1 Egreso + 1 FX SELL_USD
        self.assertEqual(res_conc["abonos_huerfanos_total"], 0)  # El abono de SELL_USD NO queda huérfano

    def test_05_excel_exporter_normalizes_multicurrency_rows(self):
        """Punto 5: Verifica que el exportador Excel normalice contravalores cuando monto_bs=0 en ventas USD o EUR."""
        txs = [
            {
                "fecha": "2026-11-13",
                "referencia": "USD-ONLY-01",
                "banco": "Caja Efectivo USD",
                "monto_bs": 0.0,
                "monto_usd": 100.0,
                "moneda": "USD",
                "tipo": "Ingreso",
                "tipo_cobro": "cash_usd",
                "wallet_id": "cash_usd",
            },
            {
                "fecha": "2026-11-13",
                "referencia": "EUR-SALE-02",
                "banco": "Efectivo EUR",
                "monto_bs": 0.0,
                "monto_usd": 50.0,
                "moneda": "EUR",
                "tipo": "Ingreso",
                "tipo_cobro": "cash_usd",
                "wallet_id": "cash_usd",
            },
        ]
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            ok, msg = generar_reporte_excel(txs, tmp_path)
            self.assertTrue(ok, msg)
            wb = openpyxl.load_workbook(tmp_path, data_only=False)
            ws_mov = wb["Ventas y Cobros"]
            # Fila 2 (USD-ONLY-01): Columna 4 (Monto Bs) debe ser > 0 (calculado con tasa BCV)
            self.assertGreater(float(ws_mov.cell(row=2, column=4).value or 0.0), 0.0)
            self.assertAlmostEqual(float(ws_mov.cell(row=2, column=5).value or 0.0), 100.0, places=2)
            # Fila 3 (EUR-SALE-02): Columna 5 (Monto USD) debe haberse convertido de EUR a USD (> 50.0)
            self.assertGreater(float(ws_mov.cell(row=3, column=5).value or 0.0), 50.0)
            self.assertEqual(ws_mov.cell(row=3, column=7).value, "EUR")
            wb.close()
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def test_06_multi_tenant_isolation_wallets_fx_and_reconciliation(self):
        """Punto 6: Verifica aislamiento estricto por negocio_id entre Negocio 1 y Negocio 2."""
        neg1 = crear_negocio_db("Negocio Uno", "J-11111111-1", "ADIA-NEG1")
        neg2 = crear_negocio_db("Negocio Dos", "J-22222222-2", "ADIA-NEG2")

        deposit_funds("cash_usd", 500.0, negocio_id=neg1)
        deposit_funds("cash_usd", 120.0, negocio_id=neg2)

        sum1 = get_wallets_summary(negocio_id=neg1)
        sum2 = get_wallets_summary(negocio_id=neg2)

        self.assertAlmostEqual(sum1.total_usd, 500.0, places=2)
        self.assertAlmostEqual(sum2.total_usd, 120.0, places=2)

        # Operación FX en Negocio 1 no debe aparecer en Negocio 2
        register_fx_transaction("SELL_USD", 50.0, 55.0, "cash_usd", "bank_ves", negocio_id=neg1)
        self.assertEqual(len(list_fx_transactions(negocio_id=neg1)), 1)
        self.assertEqual(len(list_fx_transactions(negocio_id=neg2)), 0)

    def test_07_business_identity_update_and_rif_separation(self):
        """Punto 7: Verifica que business_view muestre el RIF real (no el código ADIA-XXXX) y persista cambios en negocios y sesión."""
        neg_id = crear_negocio_db("Inversiones Original", "J-30405060-9", "ADIA-ORIG")
        SessionManager.guardar_sesion({
            "token_sesion": "tok-test-07",
            "tipo_usuario": "ADMIN",
            "usuario_id": 1,
            "negocio_id": neg_id,
            "nombre_usuario": "Santi Admin",
            "email_o_alias": "santi@test.com",
            "codigo_negocio": "ADIA-ORIG",
            "nombre_negocio": "Inversiones Original",
            "rol": "ADMIN",
            "fecha_inicio": "2026-11-13T10:00:00",
        })

        vista_neg = crear_vista_negocio(page=None, subpestana_inicial=2)
        textos = []
        def extraer(ctrl):
            if isinstance(ctrl, ft.Text):
                textos.append(ctrl.value or "")
            if hasattr(ctrl, "controls") and ctrl.controls:
                for sub in ctrl.controls:
                    extraer(sub)
            if hasattr(ctrl, "content") and ctrl.content:
                extraer(ctrl.content)
        extraer(vista_neg)

        # Debe mostrar el RIF real J-30405060-9 y no el código ADIA-ORIG en la línea de RIF
        self.assertTrue(any("J-30405060-9" in t for t in textos), f"Debe mostrar el RIF real. Textos: {textos}")

        # Actualizar datos del negocio y verificar persistencia en negocios y sesion_activa
        ok = actualizar_datos_negocio_db(neg_id, "Corporación Nueva C.A.", "J-99887766-1")
        self.assertTrue(ok)

        neg_db = obtener_negocio_por_id(neg_id)
        self.assertEqual(neg_db["nombre_comercio"], "Corporación Nueva C.A.")
        self.assertEqual(neg_db["rif"], "J-99887766-1")

        sesion_act = SessionManager.obtener_sesion()
        self.assertEqual(sesion_act["nombre_negocio"], "Corporación Nueva C.A.")

    def test_08_admin_master_password_change_updates_db_and_login(self):
        """Punto 8: Verifica que cambiar_password_dueno valide la clave actual y actualice usuarios_admin.password_hash."""
        from src.services.auth_service import registrar_dueno, login_dueno, cambiar_password_dueno

        ok_reg, msg_reg, sesion = registrar_dueno(
            nombre_comercio="Farmacia Central",
            rif="J-40506070-1",
            nombre_dueno="Santi Dueño",
            email="admin_master@adia.com",
            password="claveVieja123",
        )
        self.assertTrue(ok_reg, msg_reg)

        # 1. Intento con contraseña actual incorrecta debe ser rechazado
        ok_bad, msg_bad = cambiar_password_dueno("claveErronea", "claveNueva789")
        self.assertFalse(ok_bad)
        self.assertIn("incorrecta", msg_bad)

        # 2. Intento con nueva contraseña muy corta (< 6 caracteres) debe ser rechazado
        ok_short, msg_short = cambiar_password_dueno("claveVieja123", "1234")
        self.assertFalse(ok_short)
        self.assertIn("6 caracteres", msg_short)

        # 3. Cambio válido de contraseña maestra
        ok_chg, msg_chg = cambiar_password_dueno("claveVieja123", "claveNueva789")
        self.assertTrue(ok_chg, msg_chg)

        # 4. Login con contraseña vieja debe fallar y con la nueva debe tener éxito
        ok_login_old, _, _ = login_dueno("admin_master@adia.com", "claveVieja123")
        self.assertFalse(ok_login_old)

        ok_login_new, _, _ = login_dueno("admin_master@adia.com", "claveNueva789")
        self.assertTrue(ok_login_new)

    def test_09_dashboard_date_filter_and_excel_export_count(self):
        """Verifica que el filtro de fecha en Dashboard filtre por día específico y actualice el contador de exportación Excel."""
        from src.views.dashboard_view import crear_vista_dashboard

        guardar_transaccion({
            "fecha": "2026-11-10",
            "referencia": "DIA10-REF1",
            "monto_bs": 1000.0,
            "monto_usd": 20.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "tipo_cobro": "pago_movil",
        })
        guardar_transaccion({
            "fecha": "2026-11-11",
            "referencia": "DIA11-REF2",
            "monto_bs": 2000.0,
            "monto_usd": 40.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "tipo_cobro": "pago_movil",
        })

        vista = crear_vista_dashboard(page=None)
        dropdowns = []
        icon_buttons = []
        textos = []

        def buscar_controles(ctrl):
            if isinstance(ctrl, ft.Dropdown):
                dropdowns.append(ctrl)
            elif isinstance(ctrl, ft.IconButton):
                icon_buttons.append(ctrl)
            elif isinstance(ctrl, ft.Text):
                textos.append(ctrl)
            if hasattr(ctrl, "controls") and ctrl.controls:
                for sub in ctrl.controls:
                    buscar_controles(sub)
            if hasattr(ctrl, "content") and ctrl.content:
                buscar_controles(ctrl.content)

        buscar_controles(vista)

        dd_fecha = next((d for d in dropdowns if d.label == "Fecha"), None)
        btn_cal = next((b for b in icon_buttons if b.icon == ft.Icons.CALENDAR_MONTH_ROUNDED), None)
        self.assertIsNotNone(dd_fecha, "Debe existir el dropdown de filtro por Fecha a ancho completo.")
        self.assertTrue(dd_fecha.expand, "El dropdown de Fecha debe tener expand=True.")
        self.assertIsNotNone(btn_cal, "Debe existir el botón de calendario junto al selector de Fecha.")

        # Seleccionar la fecha 2026-11-10
        dd_fecha.value = "2026-11-10"
        dd_fecha.on_change(None)

        # El botón de exportar Excel debe reflejar 1 registro filtrado
        textos_actualizados = []
        def extraer_txts(ctrl):
            if isinstance(ctrl, ft.Text):
                textos_actualizados.append(ctrl.value or "")
            if hasattr(ctrl, "controls") and ctrl.controls:
                for sub in ctrl.controls:
                    extraer_txts(sub)
            if hasattr(ctrl, "content") and ctrl.content:
                extraer_txts(ctrl.content)

        extraer_txts(vista)
        self.assertTrue(
            any("EXPORTAR FILTRADOS A EXCEL (1)" in t for t in textos_actualizados),
            f"El botón de Excel debe indicar 1 registro filtrado. Textos: {textos_actualizados}",
        )

    def test_10_multi_device_operator_sync_and_shift_summary(self):
        """Verifica sincronización nube -> local de operadores vinculados desde otro teléfono y resumen de turno con egresos."""
        from unittest.mock import patch
        from src.services.employee_service import (
            sincronizar_empleados_remotos_a_local,
            listar_empleados,
        )
        from src.database.database import obtener_resumen_turno_empleado

        neg_id = crear_negocio_db("Comercio Multi-Teléfonos", "J-50607080-1", "ADIA-SYNC")

        # Simular que en Supabase existe un operador 'Carlos Teléfono' vinculado desde otro dispositivo
        empleados_nube_mock = [
            {
                "nombre_empleado": "Carlos Teléfono",
                "pin_hash": "hash_remoto_123",
                "rol": "OPERADOR",
                "activo": True,
            }
        ]
        with patch("src.services.employee_service.cloud_sync") as mock_cloud:
            mock_cloud.esta_configurado.return_value = True
            mock_cloud.obtener_empleados_cloud.return_value = empleados_nube_mock

            descargados = sincronizar_empleados_remotos_a_local(neg_id, "ADIA-SYNC")
            self.assertEqual(descargados, 1)

        lista_local = listar_empleados(neg_id)
        self.assertEqual(len(lista_local), 1)
        self.assertEqual(lista_local[0]["nombre"], "Carlos Teléfono")
        emp_id = lista_local[0]["id"]

        # Registrar 2 cobros (Ingreso) y 1 salida (Egreso) en el turno del empleado
        guardar_transaccion({
            "fecha": "2026-11-14",
            "referencia": "TURNO-ING-1",
            "monto_bs": 1000.0,
            "monto_usd": 20.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "negocio_id": neg_id,
            "creado_por_id": emp_id,
            "creado_por_rol": "OPERADOR",
        })
        guardar_transaccion({
            "fecha": "2026-11-14",
            "referencia": "TURNO-EGR-1",
            "monto_bs": 200.0,
            "monto_usd": 4.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Egreso",
            "negocio_id": neg_id,
            "creado_por_id": emp_id,
            "creado_por_rol": "OPERADOR",
        })

        resumen = obtener_resumen_turno_empleado(emp_id, fecha="2026-11-14", negocio_id=neg_id)
        self.assertEqual(resumen["total_comprobantes"], 2)
        self.assertEqual(resumen["cant_ingresos"], 1)
        self.assertEqual(resumen["cant_egresos"], 1)
        self.assertAlmostEqual(resumen["total_bs"], 800.0, places=2)
        self.assertAlmostEqual(resumen["total_usd"], 16.0, places=2)

    def test_11_security_and_business_logic_hardening(self):
        """Verifica sanitización PostgREST, bloqueo contra bypass de App Lock Admin y sync remoto en EUR."""
        from src.services.cloud_sync_service import _sanitizar_param_postgrest
        from src.services.auth_service import validar_pin_desbloqueo
        from src.database.database import purgar_movimientos_banco_duplicados

        # 1. Sanitización de parámetros PostgREST
        sanitizado = _sanitizar_param_postgrest("Pedro,()%*&activo=eq.true")
        self.assertNotIn(",", sanitizado)
        self.assertNotIn("(", sanitizado)
        self.assertNotIn("*", sanitizado)
        self.assertIn("%26", sanitizado)

        # 2. Prevención de bypass en App Lock para Admin sin PIN configurado
        neg_id = crear_negocio_db("Empresa Segura", "J-70809010-2", "ADIA-SAFE")
        SessionManager.guardar_sesion({
            "token_sesion": "tok-sec-11",
            "tipo_usuario": "ADMIN",
            "usuario_id": 1,
            "negocio_id": neg_id,
            "nombre_usuario": "Admin Seguro",
            "email_o_alias": "sec@adia.com",
            "codigo_negocio": "ADIA-SAFE",
            "nombre_negocio": "Empresa Segura",
            "rol": "ADMIN",
        })
        conn = obtener_conexion_bd()
        conn.execute("DELETE FROM configuracion WHERE clave LIKE 'app_lock%'")
        conn.commit()
        conn.close()

        ok_unlock, _ = validar_pin_desbloqueo("9999")
        self.assertFalse(ok_unlock, "No debe permitir desbloquear ni registrar un PIN arbitrario si no había PIN configurado.")

        # 3. Sincronización remota de cobro en EUR hacia cash_usd convierte a USD equivalente (no deposita Bs.)
        remotas_eur = [
            {
                "fecha": "2026-11-14",
                "referencia": "EUR-REMOTO-01",
                "origen": "Cliente Euro",
                "monto_bs": 5650.0,
                "monto_usd": 92.32,  # 92.32 EUR
                "moneda": "EUR",
                "banco": "Caja Efectivo USD",
                "tipo": "Ingreso",
                "tipo_cobro": "cash_usd",
                "wallet_id": "cash_usd",
            }
        ]
        with patch("src.services.cloud_sync_service.obtener_transacciones_cloud", return_value=remotas_eur), \
             patch("src.utils.bcv_module.obtener_tasas_bcv_cache", return_value=(56.50, 61.20)):
            ins = sincronizar_transacciones_remotas_a_local(neg_id, "ADIA-SAFE")
            self.assertEqual(ins, 1)

        w_cash = get_wallet_by_id("cash_usd", negocio_id=neg_id)
        # 5650 Bs / 56.50 (tasa USD) = 100.00 USD (y no 5650.00 USD)
        self.assertAlmostEqual(w_cash["balance"], 100.0, places=2)

    def test_12_third_audit_idor_and_multitenant_transactions(self):
        """Verifica aislamiento multi-tenant de transacciones, protección IDOR en empleados e importación de validate_funds."""
        from src.database.database import obtener_todas_las_transacciones, crear_empleado_db
        from src.services.employee_service import toggle_estado_empleado, eliminar_empleado
        import src.views.form_view as fv

        # 1. Verificar que validate_funds está importado en form_view (previene NameError en Egreso)
        self.assertTrue(hasattr(fv, "validate_funds"), "form_view debe importar validate_funds")

        # 2. Aislamiento estricto de transacciones entre Negocio 1 (incluyendo NULL legacy) y Negocio 2
        neg1 = crear_negocio_db("Negocio Base", "J-10101010-1", "ADIA-NB01")
        neg2 = crear_negocio_db("Negocio Aislado", "J-20202020-2", "ADIA-NA02")

        guardar_transaccion({
            "fecha": "2026-11-14",
            "referencia": "TX-NEG1-ONLY",
            "monto_bs": 500.0,
            "monto_usd": 10.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "negocio_id": neg1,
        })
        # El Negocio 2 NO debe ver las transacciones del Negocio 1
        txs_neg2 = obtener_todas_las_transacciones(negocio_id=neg2)
        self.assertEqual(len(txs_neg2), 0, "Negocio 2 no debe ver transacciones del Negocio 1 ni NULL legacy")

        # El Negocio 2 debe poder usar la misma referencia bancaria sin colisionar con el Negocio 1
        ok_same_ref = guardar_transaccion({
            "fecha": "2026-11-14",
            "referencia": "TX-NEG1-ONLY",
            "monto_bs": 900.0,
            "monto_usd": 18.0,
            "moneda": "VES",
            "banco": "Banesco",
            "tipo": "Ingreso",
            "negocio_id": neg2,
        })
        self.assertTrue(ok_same_ref, "Negocio 2 debe poder registrar una referencia ya usada en Negocio 1")

        # 3. Protección IDOR: Admin del Negocio 2 no puede suspender ni eliminar un operador del Negocio 1
        emp_neg1 = crear_empleado_db(neg1, "Operador Neg1", "hash_op1")
        SessionManager.guardar_sesion({
            "token_sesion": "tok-admin-neg2",
            "tipo_usuario": "ADMIN",
            "usuario_id": 2,
            "negocio_id": neg2,
            "nombre_usuario": "Admin Neg2",
            "email_o_alias": "admin2@adia.com",
            "codigo_negocio": "ADIA-NA02",
            "nombre_negocio": "Negocio Aislado",
            "rol": "ADMIN",
        })

        ok_toggle, msg_toggle = toggle_estado_empleado(emp_neg1, False)
        self.assertFalse(ok_toggle, "IDOR: Admin de Negocio 2 no debe poder suspender operador de Negocio 1")
        self.assertIn("otra empresa", msg_toggle)

        ok_del, msg_del = eliminar_empleado(emp_neg1)
        self.assertFalse(ok_del, "IDOR: Admin de Negocio 2 no debe poder eliminar operador de Negocio 1")
        self.assertIn("otra empresa", msg_del)

    def test_13_fourth_audit_reconciliation_types_idor_and_session_cache(self):
        """Verifica tipo Egreso en conciliados, protección IDOR en reintento de matching y limpieza de caché SessionManager."""
        from src.services.reconciliation_engine import reintentar_matching_individual
        from src.database.database import (
            crear_empleado_db,
            eliminar_sesion_activa_de_empleado_db,
            listar_empleados_negocio,
            obtener_todas_las_transacciones,
        )

        neg1 = crear_negocio_db("Empresa Uno", "J-11122233-1", "ADIA-EU01")
        neg2 = crear_negocio_db("Empresa Dos", "J-44455566-2", "ADIA-ED02")

        # 1. Registrar Egreso comercial y Compra FX (BUY_USD) en Negocio 1 y conciliarlos
        deposit_funds("bank_ves", 10000.0, negocio_id=neg1)
        guardar_transaccion({
            "fecha": "2026-11-14",
            "referencia": "EGR-CONC-99",
            "monto_bs": 1500.0,
            "monto_usd": 25.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Egreso",
            "negocio_id": neg1,
        })
        register_fx_transaction(
            "BUY_USD", 50.0, 56.0, "bank_ves", "cash_usd",
            reference_pago_movil="FX-BUY-88", negocio_id=neg1,
        )
        insertar_movimientos_banco_lote([
            {
                "fecha": "2026-11-14",
                "referencia": "EGR-CONC-99",
                "monto_bs": 1500.0,
                "banco": "Banco de Venezuela",
                "tipo": "DEBITO",
                "descripcion": "Pago Proveedor",
            },
            {
                "fecha": "2026-11-14",
                "referencia": "FX-BUY-88",
                "monto_bs": 2800.0,
                "banco": "Banco de Venezuela",
                "tipo": "DEBITO",
                "descripcion": "Compra Divisas",
            },
        ], negocio_id=neg1)

        ejecutar_conciliacion_completa(negocio_id=neg1)
        detalles = obtener_detalles_conciliacion_todos(negocio_id=neg1)
        conciliados = detalles["conciliados"]
        self.assertEqual(len(conciliados), 2)
        for item_c in conciliados:
            self.assertEqual(item_c.get("tipo"), "Egreso", f"Tanto el egreso como BUY_USD deben tener tipo='Egreso': {item_c}")

        # 2. Protección IDOR en reintentar_matching_individual: Negocio 2 no puede alterar transacción de Negocio 1
        tx_neg1_id = obtener_todas_las_transacciones(negocio_id=neg1)[0]["id"]
        ok_retry, msg_retry, _ = reintentar_matching_individual(tx_neg1_id, "999999", negocio_id=neg2)
        self.assertFalse(ok_retry)
        self.assertIn("otra empresa", msg_retry)

        # 3. Invalidación de caché en memoria de SessionManager al purgar sesión de empleado en BD
        emp_id = crear_empleado_db(neg1, "Cajero Turno", "hash_pin_cajero")
        emps_lista = listar_empleados_negocio(neg1)
        self.assertIn("pin_hash", emps_lista[0], "listar_empleados_negocio debe incluir pin_hash para evitar N+1")

        SessionManager.guardar_sesion({
            "token_sesion": "tok-emp-cache",
            "tipo_usuario": "EMPLEADO",
            "usuario_id": emp_id,
            "negocio_id": neg1,
            "nombre_usuario": "Cajero Turno",
            "rol": "EMPLEADO",
        })
        self.assertIsNotNone(SessionManager.obtener_sesion())
        eliminar_sesion_activa_de_empleado_db(emp_id)
        self.assertIsNone(
            SessionManager.obtener_sesion(),
            "SessionManager debe limpiar su caché en memoria al eliminar la sesión del empleado en BD",
        )


if __name__ == "__main__":
    unittest.main()
