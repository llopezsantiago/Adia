import unittest
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.database.database import (
    inicializar_bd,
    obtener_conexion_bd,
    guardar_transaccion,
    obtener_todas_las_transacciones,
    eliminar_transaccion_por_referencia,
    obtener_resumen_turno_empleado,
    obtener_detalles_conciliacion_todos,
    obtener_balance_bancario_y_comisiones,
    crear_negocio_db,
    crear_empleado_db,
    insertar_movimientos_banco_lote,
)
from src.services.reconciliation_engine import ejecutar_conciliacion_completa
from src.services.auth_service import vincular_o_login_empleado
from src.services.employee_service import toggle_estado_empleado
from src.services.bank_parser import _detectar_banco_en_texto
from src.views.staff_manage_view import crear_vista_gestion_personal
import flet as ft


from unittest.mock import patch


class TestInconsistenciesFixes(unittest.TestCase):

    def setUp(self):
        self.patch_sync1 = patch("src.services.cloud_sync_service.sincronizar_transaccion_cloud", return_value=True)
        self.patch_sync2 = patch("src.services.cloud_sync_service.obtener_empleados_cloud", return_value=[])
        self.patch_sync3 = patch("src.services.cloud_sync_service.buscar_negocio_cloud", return_value=None)
        self.patch_sync4 = patch("src.services.cloud_sync_service.sincronizar_negocio_cloud", return_value=True)
        self.patch_sync1.start()
        self.patch_sync2.start()
        self.patch_sync3.start()
        self.patch_sync4.start()

        inicializar_bd(forzar=True)
        # Limpiar datos previos respetando integridad referencial
        conn = obtener_conexion_bd()
        c = conn.cursor()
        c.execute("PRAGMA foreign_keys = OFF")
        c.execute("DELETE FROM movimientos_banco")
        c.execute("DELETE FROM transacciones")
        c.execute("DELETE FROM sesion_activa")
        c.execute("DELETE FROM empleados")
        c.execute("DELETE FROM usuarios_admin")
        c.execute("DELETE FROM negocios")
        c.execute("PRAGMA foreign_keys = ON")
        conn.commit()
        conn.close()

    def tearDown(self):
        self.patch_sync1.stop()
        self.patch_sync2.stop()
        self.patch_sync3.stop()
        self.patch_sync4.stop()

    def test_01_tipo_cobro_schema_and_persistence(self):
        """Verifica que la columna tipo_cobro exista y se guarde correctamente en SQLite."""
        datos_cash = {
            "fecha": "2026-11-12",
            "referencia": "EFEC-001122",
            "monto_bs": 2600.0,
            "monto_usd": 50.0,
            "moneda": "USD",
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "tipo_cobro": "cash_usd",
            "wallet_id": "cash_usd",
        }
        ok, msg = guardar_transaccion(datos_cash)
        self.assertTrue(ok, f"Error al guardar: {msg}")

        txs = obtener_todas_las_transacciones()
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0].get("tipo_cobro"), "cash_usd")
        self.assertEqual(txs[0].get("wallet_id"), "cash_usd")

    def test_02_reversion_compensatoria_transaccion(self):
        """Verifica que eliminar_transaccion_por_referencia elimine el asiento si falla tesorería."""
        datos = {
            "fecha": "2026-11-12",
            "referencia": "FAIL-999888",
            "monto_bs": 1000.0,
            "monto_usd": 20.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "tipo_cobro": "pago_movil",
            "wallet_id": "bank_ves",
        }
        ok, _ = guardar_transaccion(datos)
        self.assertTrue(ok)
        self.assertEqual(len(obtener_todas_las_transacciones()), 1)

        # Simular reversión compensatoria
        revertido = eliminar_transaccion_por_referencia("FAIL-999888")
        self.assertTrue(revertido)
        self.assertEqual(len(obtener_todas_las_transacciones()), 0)

    def test_03_reconciliation_ignores_usd_cash_transactions(self):
        """Verifica que el motor de conciliación en Bs no procese ventas en USD efectivo

        ni las marque erróneamente como NO_ACREDITADO.
        """
        # 1. Registrar una venta en USD Efectivo
        guardar_transaccion({
            "fecha": "2026-11-12",
            "referencia": "EFEC-USD-01",
            "monto_bs": 5200.0,
            "monto_usd": 100.0,
            "moneda": "USD",
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "tipo_cobro": "cash_usd",
            "wallet_id": "cash_usd",
        })

        # 2. Registrar una venta en Bs Pago Móvil
        guardar_transaccion({
            "fecha": "2026-11-12",
            "referencia": "PM-VES-02",
            "monto_bs": 1500.0,
            "monto_usd": 28.8,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "tipo_cobro": "pago_movil",
            "wallet_id": "bank_ves",
        })

        # 3. Cargar un extracto que solo tiene el pago móvil
        insertar_movimientos_banco_lote([{
            "fecha": "2026-11-12",
            "referencia": "PM-VES-02",
            "monto_bs": 1500.0,
            "banco": "Banco de Venezuela",
            "tipo": "CREDITO",
            "descripcion": "Pago Movil Recibido",
        }])

        # Ejecutar conciliación
        res = ejecutar_conciliacion_completa()
        self.assertEqual(res["conciliados_nuevos"], 1)

        # Verificar que la transacción en USD NO quedó marcada como NO_ACREDITADO
        conn = obtener_conexion_bd(row_factory=True)
        c = conn.cursor()
        c.execute("SELECT estado_conciliacion FROM transacciones WHERE referencia = 'EFEC-USD-01'")
        row_usd = c.fetchone()
        conn.close()

        # Debe permanecer PENDIENTE o no ser tocada por el motor de extracto bancario en Bs
        self.assertNotEqual(row_usd["estado_conciliacion"], "NO_ACREDITADO")

        # Verificar que los detalles de conciliación tampoco listen la venta USD como no acreditada
        detalles = obtener_detalles_conciliacion_todos()
        refs_no_acred = [t["referencia"] for t in detalles["no_acreditados"]]
        self.assertNotIn("EFEC-USD-01", refs_no_acred)

    def test_04_employee_shift_metrics_date_and_expenses(self):
        """Verifica que el resumen de turno calcule ingresos menos egresos y filtre por fecha."""
        negocio_id = crear_negocio_db("Mi Tienda", "J-12345678-0", "ADIA-TEST", "", "")
        from src.core.security import hash_pin
        emp_id = crear_empleado_db(negocio_id, "Juan Cajero", hash_pin("1234"))

        # Venta de hoy (Ingreso)
        guardar_transaccion({
            "fecha": "2026-11-12",
            "referencia": "VENTA-01",
            "monto_bs": 3000.0,
            "monto_usd": 60.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "tipo_cobro": "pago_movil",
            "negocio_id": negocio_id,
            "creado_por_id": emp_id,
            "creado_por_rol": "EMPLEADO",
        })

        # Egreso de hoy
        guardar_transaccion({
            "fecha": "2026-11-12",
            "referencia": "GASTO-01",
            "monto_bs": 500.0,
            "monto_usd": 10.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Egreso",
            "tipo_cobro": "pago_movil",
            "negocio_id": negocio_id,
            "creado_por_id": emp_id,
            "creado_por_rol": "EMPLEADO",
        })

        # Venta de ayer
        guardar_transaccion({
            "fecha": "2026-11-11",
            "referencia": "VENTA-AYER",
            "monto_bs": 10000.0,
            "monto_usd": 200.0,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "tipo_cobro": "pago_movil",
            "negocio_id": negocio_id,
            "creado_por_id": emp_id,
            "creado_por_rol": "EMPLEADO",
        })

        # Resumen solo de hoy
        res_hoy = obtener_resumen_turno_empleado(emp_id, fecha="2026-11-12", negocio_id=negocio_id)
        self.assertEqual(res_hoy["total_comprobantes"], 2)  # 1 ingreso + 1 egreso del turno
        self.assertEqual(res_hoy["cant_ingresos"], 1)
        self.assertEqual(res_hoy["cant_egresos"], 1)
        self.assertAlmostEqual(res_hoy["total_bs"], 2500.0, places=2)  # 3000 - 500
        self.assertAlmostEqual(res_hoy["total_usd"], 50.0, places=2)   # 60 - 10

    def test_05_auth_employee_rejects_identity_hijacking(self):
        """Verifica que si un nuevo operador ingresa con un nombre no registrado pero con el PIN

        de un operador existente, el sistema NO lo loguee con la identidad ajena.
        """
        negocio_id = crear_negocio_db("Farmacia Central", "J-98765432-1", "ADIA-FARM", "", "")
        from src.core.security import hash_pin
        crear_empleado_db(negocio_id, "Carlos Rodriguez", hash_pin("4321"))

        # Intento de login como "Pedro Perez" usando el PIN "4321" de Carlos
        ok, msg, sesion = vincular_o_login_empleado("ADIA-FARM", "Pedro Perez", "4321")
        self.assertFalse(ok)
        self.assertIn("ya pertenece a otro operador", msg)
        self.assertIsNone(sesion)

    def test_06_bank_parser_unrecognized_returns_generic(self):
        """Verifica que textos no reconocidos no fuercen erróneamente 'Banco Mercantil'."""
        texto_desconocido = "Extracto de cuenta Coop Saldo total 100.00"
        banco = _detectar_banco_en_texto(texto_desconocido)
        self.assertEqual(banco, "Generico")

    def test_07_staff_manage_view_has_back_button_when_callback_provided(self):
        """Verifica que la vista de gestión de personal incluya el botón de regreso si on_volver está definido."""
        volver_llamado = False
        def al_volver():
            nonlocal volver_llamado
            volver_llamado = True

        vista = crear_vista_gestion_personal(page=None, on_volver=al_volver)
        icon_buttons = []
        def buscar_icon_buttons(node):
            if isinstance(node, ft.IconButton):
                icon_buttons.append(node)
            if hasattr(node, "controls") and node.controls:
                for c in node.controls:
                    buscar_icon_buttons(c)
            if hasattr(node, "content") and node.content:
                buscar_icon_buttons(node.content)

        buscar_icon_buttons(vista)
        btn_regreso = next((b for b in icon_buttons if b.tooltip == "Volver a Empresa"), None)
        self.assertIsNotNone(btn_regreso)
        btn_regreso.on_click(None)
        self.assertTrue(volver_llamado)


if __name__ == "__main__":
    unittest.main()
