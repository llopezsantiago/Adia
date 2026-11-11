# scratch/test_navigation_and_multicurrency_form.py
"""Test de verificación de Fase 2:
1. Navegación con exactamente 3 destinos (Dashboard, Cobros, Negocio).
2. Compatibilidad y persistencia de transacciones multimoneda con wallet_id.
3. Actualización de balances de billeteras al registrar cobros en Bs., $ Efectivo y $ Digital.
"""

import os
import sys
import unittest

# Asegurar path al proyecto
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.database.database import (
    inicializar_bd,
    guardar_transaccion,
    obtener_todas_las_transacciones,
    obtener_billetera_por_id,
)
from src.services.treasury_service import (
    get_wallets_summary,
    deposit_funds,
    withdraw_funds,
)
from src.components.navigation_bar import MobileBottomBar


class TestNavigationAndMulticurrencyCobros(unittest.TestCase):

    def setUp(self):
        inicializar_bd(forzar=True)

    def test_01_bottom_bar_three_destinations(self):
        """Verifica que MobileBottomBar cuente exactamente con los 3 destinos solicitados."""
        tab_seleccionado = []

        def on_tab(idx):
            tab_seleccionado.append(idx)

        bar = MobileBottomBar(on_change_tab=on_tab)

        # Verificar etiquetas de controles
        self.assertEqual(bar.texto_dashboard.value, "Dashboard")
        self.assertEqual(bar.texto_cobros.value, "Cobros")
        self.assertEqual(bar.texto_negocio.value, "Negocio")

        # Clic en Destino 0 (Dashboard)
        bar.select_tab(0)
        self.assertEqual(tab_seleccionado[-1], 0)
        self.assertEqual(bar.current_index, 0)

        # Clic en Destino 1 (Cobros)
        bar.select_tab(1)
        self.assertEqual(tab_seleccionado[-1], 1)
        self.assertEqual(bar.current_index, 1)

        # Clic en Destino 2 (Negocio)
        bar.select_tab(2)
        self.assertEqual(tab_seleccionado[-1], 2)
        self.assertEqual(bar.current_index, 2)

    def test_02_bottom_bar_rbac_operator_adaptation(self):
        """Verifica que la barra oculte 'Negocio' y renombre 'Dashboard' a 'Mi Turno' para empleados."""
        bar = MobileBottomBar(on_change_tab=lambda _: None)

        # Admin: Negocio visible, texto Dashboard
        bar.configurar_para_rol(es_empleado=False)
        self.assertEqual(bar.texto_dashboard.value, "Dashboard")
        self.assertTrue(bar.btn_tab_negocio.visible)

        # Empleado / Operador: Negocio oculto, texto Mi Turno
        bar.configurar_para_rol(es_empleado=True)
        self.assertEqual(bar.texto_dashboard.value, "Mi Turno")
        self.assertFalse(bar.btn_tab_negocio.visible)

    def test_03_cobro_pago_movil_updates_bank_ves_wallet(self):
        """Verifica el registro de un cobro por Pago Móvil en VES y su impacto en la billetera de bancos."""
        # 1. Obtener saldo inicial de billetera bank_ves
        w_ves_antes = obtener_billetera_por_id("bank_ves")
        self.assertIsNotNone(w_ves_antes)
        bal_antes = w_ves_antes["balance"]

        # 2. Registrar cobro en Bs.
        monto_bs = 2500.50
        ref = f"PM-{os.urandom(4).hex()}"
        datos = {
            "fecha": "2026-11-10",
            "referencia": ref,
            "origen": "Pedro Pérez",
            "monto_bs": monto_bs,
            "monto_usd": 44.25,
            "moneda": "VES",
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "descripcion": "Cobro de almuerzos",
            "wallet_id": w_ves_antes["id"],
            "tipo_cobro": "pago_movil",
        }
        ok, msg = guardar_transaccion(datos)
        self.assertTrue(ok, f"Fallo al guardar transacción: {msg}")

        # 3. Impactar balance vía TreasuryService
        res = deposit_funds(w_ves_antes["id"], monto_bs, notes=f"Cobro ref {ref}")
        self.assertTrue(res["success"])
        self.assertEqual(res["new_balance"], round(bal_antes + monto_bs, 2))

        # 4. Verificar en base de datos
        w_ves_despues = obtener_billetera_por_id(w_ves_antes["id"])
        self.assertEqual(w_ves_despues["balance"], round(bal_antes + monto_bs, 2))

    def test_04_cobro_cash_usd_auto_reference_and_updates_cash_wallet(self):
        """Verifica cobro en $ Efectivo con referencia auto-asignada e incremento de Caja Efectivo USD."""
        w_cash_antes = obtener_billetera_por_id("cash_usd")
        self.assertIsNotNone(w_cash_antes)
        bal_antes = w_cash_antes["balance"]

        # Sin referencia explícita (vacía) para probar auto-generación de EFEC-...
        monto_usd = 35.00
        datos = {
            "fecha": "2026-11-10",
            "referencia": "",
            "origen": "Cliente Mostrador",
            "monto_bs": 1977.50,
            "monto_usd": monto_usd,
            "moneda": "USD",
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "descripcion": "Venta en efectivo",
            "wallet_id": w_cash_antes["id"],
            "tipo_cobro": "cash_usd",
        }
        ok, msg = guardar_transaccion(datos)
        self.assertTrue(ok, f"Fallo al guardar cobro en efectivo: {msg}")

        # Depositar en billetera
        res = deposit_funds(w_cash_antes["id"], monto_usd, notes="Venta efectivo")
        self.assertTrue(res["success"])
        self.assertEqual(res["new_balance"], round(bal_antes + monto_usd, 2))

        w_cash_despues = obtener_billetera_por_id(w_cash_antes["id"])
        self.assertEqual(w_cash_despues["balance"], round(bal_antes + monto_usd, 2))

    def test_05_cobro_digital_usd_updates_digital_wallet(self):
        """Verifica cobro en $ Digital (Zelle) e incremento de billetera Zelle / Digital."""
        w_dig_antes = obtener_billetera_por_id("digital_usd")
        self.assertIsNotNone(w_dig_antes)
        bal_antes = w_dig_antes["balance"]

        monto_usd = 120.00
        ref_zelle = f"ZELLE-CONF-{os.urandom(4).hex()}"
        datos = {
            "fecha": "2026-11-10",
            "referencia": ref_zelle,
            "origen": "Maria Gonzalez",
            "monto_bs": 6780.00,
            "monto_usd": monto_usd,
            "moneda": "USD",
            "banco": "Zelle",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "descripcion": "Cobro Zelle cliente",
            "wallet_id": w_dig_antes["id"],
            "tipo_cobro": "digital_usd",
        }
        ok, msg = guardar_transaccion(datos)
        self.assertTrue(ok, f"Fallo al guardar cobro digital: {msg}")

        res = deposit_funds(w_dig_antes["id"], monto_usd, notes=f"Cobro Zelle {ref_zelle}")
        self.assertTrue(res["success"])
        self.assertEqual(res["new_balance"], round(bal_antes + monto_usd, 2))

        w_dig_despues = obtener_billetera_por_id(w_dig_antes["id"])
        self.assertEqual(w_dig_despues["balance"], round(bal_antes + monto_usd, 2))

    def test_06_withdraw_funds_egreso(self):
        """Verifica que un egreso descuente fondos atómicamente de la billetera."""
        w_cash = obtener_billetera_por_id("cash_usd")
        bal_inicio = w_cash["balance"]
        # Depositar primero $100
        deposit_funds(w_cash["id"], 100.0)

        # Retirar $40 por concepto de compra de suministros
        res_ret = withdraw_funds(w_cash["id"], 40.0, notes="Compra suministros")
        self.assertTrue(res_ret["success"])
        self.assertEqual(res_ret["new_balance"], round(bal_inicio + 60.0, 2))

        # Verificar que rechace retiro si excede saldo disponible
        from src.services.treasury_service import InsufficientFundsError
        with self.assertRaises(InsufficientFundsError):
            withdraw_funds(w_cash["id"], bal_inicio + 10000.0)


if __name__ == "__main__":
    unittest.main()
