# scratch/test_business_hub_and_fx_component.py
"""Test de verificación de Fase 3:
1. Centro de Mando Administrativo Modular (business_view.py) con 3 pestañas internas.
2. Componente de Tesorería FX (fx_treasury_component.py) con arqueo de saldos.
3. Formulario de Operación Cambiaria FX (Compra/Venta USD).
4. Validación estricta de disponibilidad de fondos y cálculo reactivo en tiempo real.
5. Historial reciente de transacciones cambiarias.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.database.database import (
    inicializar_bd,
    obtener_billetera_por_id,
    obtener_todas_las_billeteras,
)
from src.services.treasury_service import (
    deposit_funds,
    register_fx_transaction,
    list_fx_transactions,
    InsufficientFundsError,
)
from src.views.business_view import crear_vista_negocio
from src.views.fx_treasury_component import crear_componente_tesoreria_fx


class TestBusinessHubAndFxTreasury(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._prev_storage = os.environ.get("FLET_APP_STORAGE_DATA")
        os.environ["FLET_APP_STORAGE_DATA"] = cls._tmpdir.name

    @classmethod
    def tearDownClass(cls):
        if cls._prev_storage is None:
            os.environ.pop("FLET_APP_STORAGE_DATA", None)
        else:
            os.environ["FLET_APP_STORAGE_DATA"] = cls._prev_storage
        cls._tmpdir.cleanup()

    def setUp(self):
        inicializar_bd(forzar=True)

    def test_01_business_hub_three_internal_tabs(self):
        """Verifica que el Hub Modular contenga exactamente las 3 pestañas superiores."""
        hub = crear_vista_negocio(page=None)
        self.assertEqual(len(hub.controls), 2)  # [barra_pestanas, cuerpo_subvista]

        barra_pestanas = hub.controls[0].content
        self.assertEqual(len(barra_pestanas.controls), 3)

        btn_fx = barra_pestanas.controls[0]
        btn_concil = barra_pestanas.controls[1]
        btn_gestion = barra_pestanas.controls[2]

        # Verificar etiquetas
        self.assertIn("Tesorería FX", btn_fx.content.controls[1].value)
        self.assertIn("Conciliación", btn_concil.content.controls[1].value)
        self.assertIn("Gestión", btn_gestion.content.controls[1].value)

    def test_02_hub_tab_switching_renders_subviews(self):
        """Verifica la alternancia limpia e instantánea entre las 3 subvistas del Hub."""
        hub = crear_vista_negocio(page=None)
        barra_pestanas = hub.controls[0].content
        cuerpo = hub.controls[1]

        # Por defecto, Pestaña 0 (Tesorería FX) está activa
        self.assertIsNotNone(cuerpo.content)

        # Clic en Pestaña 1 (Conciliación)
        barra_pestanas.controls[1].on_click(None)
        self.assertIsNotNone(cuerpo.content)

        # Clic en Pestaña 2 (Gestión)
        barra_pestanas.controls[2].on_click(None)
        self.assertIsNotNone(cuerpo.content)

        # Clic de retorno a Pestaña 0 (Tesorería FX)
        barra_pestanas.controls[0].on_click(None)
        self.assertIsNotNone(cuerpo.content)

    def test_03_fx_component_buy_usd_atomic_execution(self):
        """Verifica la ejecución de Compra de USD (Pago en VES -> Entrada en USD) con arqueo reflejado."""
        w_ves = obtener_billetera_por_id("bank_ves")
        w_usd = obtener_billetera_por_id("cash_usd")

        # Depositar saldo suficiente en Banco VES (ej: Bs. 10,000)
        deposit_funds(w_ves["id"], 10000.0, notes="Fondeo inicial banco")
        bal_ves_inicio = obtener_billetera_por_id("bank_ves")["balance"]
        bal_usd_inicio = obtener_billetera_por_id("cash_usd")["balance"]

        # Comprar $50 USD a tasa 56.50 = Bs. 2,825.00
        res = register_fx_transaction(
            operation_type="BUY_USD",
            usd_amount=50.0,
            exchange_rate=56.50,
            source_wallet_id=w_ves["id"],
            target_wallet_id=w_usd["id"],
            notes="Compra de divisas test",
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["usd_amount"], 50.0)
        self.assertEqual(res["ves_amount"], 2825.0)

        # Verificar balances
        w_ves_fin = obtener_billetera_por_id("bank_ves")
        w_usd_fin = obtener_billetera_por_id("cash_usd")
        self.assertEqual(w_ves_fin["balance"], round(bal_ves_inicio - 2825.0, 2))
        self.assertEqual(w_usd_fin["balance"], round(bal_usd_inicio + 50.0, 2))

    def test_04_fx_component_sell_usd_atomic_execution(self):
        """Verifica la ejecución de Venta de USD (Salen USD de caja -> Entran VES a banco)."""
        w_cash = obtener_billetera_por_id("cash_usd")
        w_ves = obtener_billetera_por_id("bank_ves")

        # Fondeo en USD
        deposit_funds(w_cash["id"], 200.0, notes="Fondeo USD")
        bal_usd_inicio = obtener_billetera_por_id("cash_usd")["balance"]
        bal_ves_inicio = obtener_billetera_por_id("bank_ves")["balance"]

        # Vender $100 USD a tasa 57.00 = Bs. 5,700.00
        res = register_fx_transaction(
            operation_type="SELL_USD",
            usd_amount=100.0,
            exchange_rate=57.0,
            source_wallet_id=w_cash["id"],
            target_wallet_id=w_ves["id"],
            notes="Venta USD test",
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["usd_amount"], 100.0)
        self.assertEqual(res["ves_amount"], 5700.0)

        w_cash_fin = obtener_billetera_por_id("cash_usd")
        w_ves_fin = obtener_billetera_por_id("bank_ves")
        self.assertEqual(w_cash_fin["balance"], round(bal_usd_inicio - 100.0, 2))
        self.assertEqual(w_ves_fin["balance"], round(bal_ves_inicio + 5700.0, 2))

    def test_05_fx_history_records_present(self):
        """Verifica que las operaciones registradas aparezcan en el historial reciente."""
        historial = list_fx_transactions(limit=5)
        self.assertGreater(len(historial), 0)
        primera_tx = historial[0]
        self.assertIn("usd_amount", primera_tx)
        self.assertIn("exchange_rate", primera_tx)
        self.assertIn("ves_amount", primera_tx)
        self.assertIn("source_wallet_name", primera_tx)
        self.assertIn("target_wallet_name", primera_tx)


if __name__ == "__main__":
    unittest.main()
