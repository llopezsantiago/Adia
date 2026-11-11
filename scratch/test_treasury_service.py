# scratch/test_treasury_service.py
"""Suite de pruebas unitarias para el módulo de Tesorería y FX (Compra/Venta de Divisas)."""

import os
import sys
import unittest

# Asegurar que el directorio raíz del proyecto esté en sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.database.database import (
    DB_PATH,
    inicializar_bd,
    obtener_todas_las_billeteras,
    obtener_billetera_por_id,
    obtener_transacciones_fx,
)
from src.services.treasury_service import (
    get_wallets_summary,
    get_treasury_summary,
    get_wallet_by_id,
    validate_funds,
    register_fx_transaction,
    deposit_funds,
    list_fx_transactions,
    TreasuryError,
    InsufficientFundsError,
    WalletNotFoundError,
    InvalidOperationError,
)


class TestTreasuryService(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    # Inicializar la base de datos
    inicializar_bd(forzar=True)

  def test_01_default_wallets_seeded(self):
    """Verifica que las 3 billeteras maestras se siembren correctamente."""
    wallets = obtener_todas_las_billeteras()
    self.assertGreaterEqual(len(wallets), 3)

    tipos = {w["type"]: w for w in wallets}
    self.assertIn("cash_usd", tipos)
    self.assertIn("digital_usd", tipos)
    self.assertIn("bank_ves", tipos)

    # Validar monedas
    self.assertEqual(tipos["cash_usd"]["currency"], "USD")
    self.assertEqual(tipos["digital_usd"]["currency"], "USD")
    self.assertEqual(tipos["bank_ves"]["currency"], "VES")

    # Validar nombres
    self.assertEqual(tipos["cash_usd"]["name"], "Caja Efectivo USD")
    self.assertEqual(tipos["digital_usd"]["name"], "Zelle / Digital")
    self.assertEqual(tipos["bank_ves"]["name"], "Bancos Pago Móvil")

  def test_02_get_wallets_summary(self):
    """Verifica el resumen de billeteras y totales consolidados."""
    summary = get_wallets_summary()
    self.assertIsInstance(summary, list)
    self.assertGreaterEqual(len(summary), 3)

    # Validar atributos de consolidación
    self.assertTrue(hasattr(summary, "total_usd"))
    self.assertTrue(hasattr(summary, "total_ves"))
    self.assertIsInstance(summary.total_usd, float)
    self.assertIsInstance(summary.total_ves, float)

    # Validar to_dict()
    summary_dict = summary.to_dict()
    self.assertIn("wallets", summary_dict)
    self.assertIn("total_usd", summary_dict)
    self.assertIn("total_ves", summary_dict)

  def test_03_validate_funds(self):
    """Verifica la validación de disponibilidad de fondos."""
    # Billetera inexistente
    ok, msg = validate_funds("inexistente_id_999", 10.0)
    self.assertFalse(ok)
    self.assertIn("no encontrada", msg)

    # Monto inválido
    ok, msg = validate_funds("bank_ves", -5.0)
    self.assertFalse(ok)
    self.assertIn("mayor a 0", msg)

    # Saldo insuficiente
    ok, msg = validate_funds("bank_ves", 99999999.0)
    self.assertFalse(ok)
    self.assertIn("Fondos insuficientes", msg)

  def test_04_deposit_and_validate_funds(self):
    """Verifica el depósito de fondos y validación exitosa."""
    # Depositar 5,000 Bs en bank_ves
    res = deposit_funds("bank_ves", 5000.0, notes="Aporte inicial para pruebas")
    self.assertTrue(res["success"])
    self.assertGreaterEqual(res["new_balance"], 5000.0)

    # Validar fondos disponibles
    ok, msg = validate_funds("bank_ves", 2000.0)
    self.assertTrue(ok)
    self.assertIn("Fondos suficientes", msg)

  def test_05_register_fx_buy_usd(self):
    """Verifica la operación BUY_USD (Compra de divisas: Paga VES, recibe USD)."""
    # 1. Asegurar saldo suficiente en VES (source: bank_ves)
    deposit_funds("bank_ves", 10000.0)
    billetera_ves = get_wallet_by_id("bank_ves")
    billetera_usd = get_wallet_by_id("cash_usd")

    saldo_inicial_ves = billetera_ves["balance"]
    saldo_inicial_usd = billetera_usd["balance"]

    # 2. Comprar 100 USD a tasa de 50.00 VES/USD (Total: 5,000 VES)
    res = register_fx_transaction(
        operation_type="BUY_USD",
        usd_amount=100.0,
        exchange_rate=50.0,
        source_wallet_id="bank_ves",
        target_wallet_id="cash_usd",
        notes="Compra de 100 USD en efectivo",
        reference_pago_movil="PM-987654",
    )

    self.assertTrue(res["success"])
    self.assertEqual(res["operation_type"], "BUY_USD")
    self.assertEqual(res["usd_amount"], 100.0)
    self.assertEqual(res["exchange_rate"], 50.0)
    self.assertEqual(res["ves_amount"], 5000.0)
    self.assertEqual(res["reference_pago_movil"], "PM-987654")

    # 3. Comprobar que los saldos se actualizaron atómicamente
    self.assertEqual(res["source_new_balance"], round(saldo_inicial_ves - 5000.0, 2))
    self.assertEqual(res["target_new_balance"], round(saldo_inicial_usd + 100.0, 2))

    # 4. Verificar que se grabó en fx_transactions
    historial = list_fx_transactions(limit=5)
    tx_ids = [tx["id"] for tx in historial]
    self.assertIn(res["id"], tx_ids)

  def test_06_register_fx_sell_usd(self):
    """Verifica la operación SELL_USD (Venta de divisas: Entrega USD, recibe VES)."""
    # 1. Asegurar saldo en USD (source: cash_usd)
    deposit_funds("cash_usd", 200.0)
    billetera_usd = get_wallet_by_id("cash_usd")
    billetera_ves = get_wallet_by_id("bank_ves")

    saldo_inicial_usd = billetera_usd["balance"]
    saldo_inicial_ves = billetera_ves["balance"]

    # 2. Vender 50 USD a tasa de 52.50 VES/USD (Total: 2,625 VES)
    res = register_fx_transaction(
        operation_type="SELL_USD",
        usd_amount=50.0,
        exchange_rate=52.50,
        source_wallet_id="cash_usd",
        target_wallet_id="bank_ves",
        notes="Venta de 50 USD por Pago Móvil",
    )

    self.assertTrue(res["success"])
    self.assertEqual(res["operation_type"], "SELL_USD")
    self.assertEqual(res["usd_amount"], 50.0)
    self.assertEqual(res["ves_amount"], 2625.0)

    # 3. Validar actualización atómica de saldos
    self.assertEqual(res["source_new_balance"], round(saldo_inicial_usd - 50.0, 2))
    self.assertEqual(res["target_new_balance"], round(saldo_inicial_ves + 2625.0, 2))

  def test_07_insufficient_funds_rollback(self):
    """Verifica que saldos insuficientes lancen InsufficientFundsError y hagan ROLLBACK."""
    billetera_usd = get_wallet_by_id("cash_usd")
    saldo_actual_usd = billetera_usd["balance"]

    # Intentar vender más USD de los que existen
    monto_excesivo = saldo_actual_usd + 50000.0

    with self.assertRaises(InsufficientFundsError):
      register_fx_transaction(
          operation_type="SELL_USD",
          usd_amount=monto_excesivo,
          exchange_rate=50.0,
          source_wallet_id="cash_usd",
          target_wallet_id="bank_ves",
      )

    # Verificar que el saldo de USD no cambió (Rollback efectivo)
    billetera_usd_despues = get_wallet_by_id("cash_usd")
    self.assertEqual(billetera_usd_despues["balance"], saldo_actual_usd)

  def test_08_invalid_currency_pair_fails(self):
    """Verifica que no se permitan operaciones con pares de monedas erróneos."""
    # Intentar BUY_USD usando una billetera origen en USD (incoherente)
    with self.assertRaises(InvalidOperationError):
      register_fx_transaction(
          operation_type="BUY_USD",
          usd_amount=10.0,
          exchange_rate=50.0,
          source_wallet_id="cash_usd",  # USD origen para comprar USD
          target_wallet_id="digital_usd",
      )

    # Intentar transferir a la misma billetera
    with self.assertRaises(InvalidOperationError):
      register_fx_transaction(
          operation_type="BUY_USD",
          usd_amount=10.0,
          exchange_rate=50.0,
          source_wallet_id="bank_ves",
          target_wallet_id="bank_ves",
      )


if __name__ == "__main__":
  suite = unittest.TestLoader().loadTestsFromTestCase(TestTreasuryService)
  runner = unittest.TextTestRunner(verbosity=2)
  res = runner.run(suite)
  sys.exit(0 if res.wasSuccessful() else 1)
