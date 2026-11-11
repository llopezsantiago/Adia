# scratch/test_dashboard_treasury_sync.py
"""Test de verificación de Fase 4:
1. Sincronización exacta entre los KPIs de Liquidez del Dashboard y treasury_service.get_wallets_summary().
2. Separación entre saldos reales en billeteras y volumen de ventas cobradas del día.
3. Resumen rápido de billeteras (Efectivo, Zelle, Banco VES).
4. Verificación de serialización MsgPack sin objetos 'set'.
"""

import os
import sys
import unittest
import flet as ft

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.database.database import (
    inicializar_bd,
    obtener_billetera_por_id,
    guardar_transaccion,
)
from src.services.treasury_service import (
    get_wallets_summary,
    deposit_funds,
)
from src.views.dashboard_view import crear_vista_dashboard
from src.components.kpi_card import MobileKPICard


class TestDashboardTreasurySync(unittest.TestCase):

    def setUp(self):
        inicializar_bd(forzar=True)

    def _buscar_kpi_cards(self, control):
        cards = []
        if isinstance(control, MobileKPICard):
            cards.append(control)
        elif hasattr(control, "controls") and control.controls:
            for sub in control.controls:
                cards.extend(self._buscar_kpi_cards(sub))
        elif hasattr(control, "content") and control.content:
            cards.extend(self._buscar_kpi_cards(control.content))
        return cards

    def test_01_dashboard_kpis_match_treasury_summary(self):
        """Verifica que los valores numéricos de las tarjetas KPI del Dashboard coincidan con treasury_service."""
        # 1. Obtener saldos reales directos de treasury_service
        resumen_inicial = get_wallets_summary()
        sal_cash = next((w["balance"] for w in resumen_inicial if w["type"] == "cash_usd"), 0.0)
        sal_dig = next((w["balance"] for w in resumen_inicial if w["type"] == "digital_usd"), 0.0)
        sal_ves = next((w["balance"] for w in resumen_inicial if w["type"] == "bank_ves"), 0.0)
        total_usd_esperado = round(sal_cash + sal_dig, 2)

        # 2. Construir la vista del dashboard
        vista = crear_vista_dashboard(page=None)
        self.assertIsNotNone(vista)

        # 3. Buscar las tarjetas KPI en la vista
        kpi_cards = self._buscar_kpi_cards(vista)

        self.assertGreaterEqual(len(kpi_cards), 3, "El dashboard debe tener al menos 3 tarjetas KPI principales.")

        cards_por_tipo = {c.data.get("tipo"): c for c in kpi_cards if isinstance(getattr(c, "data", None), dict)}

        # KPI 1: Dólares Disponibles
        card_usd = cards_por_tipo.get("usd_disponible")
        self.assertIsNotNone(card_usd)
        self.assertEqual(card_usd.data.get("tipo"), "usd_disponible")
        self.assertEqual(card_usd.data.get("valor"), total_usd_esperado)
        self.assertTrue(
            f"${total_usd_esperado:,.2f}" in card_usd.lbl_bs.value
            or f"${total_usd_esperado:,.2f}" in card_usd.lbl_usd.value
        )

        # KPI 2: Bolívares en Banco
        card_ves = cards_por_tipo.get("bank_ves")
        self.assertIsNotNone(card_ves)
        self.assertEqual(card_ves.data.get("tipo"), "bank_ves")
        self.assertEqual(card_ves.data.get("valor"), sal_ves)
        self.assertIn(f"Bs. {sal_ves:,.2f}", card_ves.lbl_bs.value)

        # KPI 3: Patrimonio Consolidado
        card_patrimonio = cards_por_tipo.get("patrimonio_usd")
        self.assertIsNotNone(card_patrimonio)
        self.assertEqual(card_patrimonio.data.get("tipo"), "patrimonio_usd")
        self.assertGreaterEqual(card_patrimonio.data.get("valor"), total_usd_esperado)

    def test_02_deposit_updates_dashboard_values(self):
        """Verifica que al depositar fondos en una billetera, el nuevo dashboard refleje el balance incrementado."""
        w_cash = obtener_billetera_por_id("cash_usd")
        bal_inicio = w_cash["balance"]

        # Depositar $150.00 en efectivo
        monto_deposito = 150.00
        res_dep = deposit_funds(w_cash["id"], monto_deposito, notes="Fondeo test sync")
        self.assertTrue(res_dep["success"])

        # Re-construir dashboard y comprobar sincronización
        vista_nueva = crear_vista_dashboard(page=None)
        kpi_cards = self._buscar_kpi_cards(vista_nueva)

        card_usd = kpi_cards[0]
        nuevo_esperado = round(bal_inicio + monto_deposito + next(
            (w["balance"] for w in get_wallets_summary() if w["type"] == "digital_usd"), 0.0
        ), 2)
        self.assertEqual(card_usd.data.get("valor"), nuevo_esperado)

    def test_03_separation_between_wallet_balances_and_daily_sales(self):
        """Verifica que el dashboard distinga entre saldo acumulado en billeteras y ventas del día."""
        w_cash = obtener_billetera_por_id("cash_usd")
        saldo_billetera = w_cash["balance"]

        # Registrar una venta en fecha de hoy
        fecha_hoy = "2026-11-10"
        ref_venta = f"VENTA-TEST-{os.urandom(3).hex()}"
        datos_venta = {
            "fecha": fecha_hoy,
            "referencia": ref_venta,
            "origen": "Cliente A",
            "monto_bs": 565.0,
            "monto_usd": 10.0,
            "moneda": "USD",
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "descripcion": "Venta mostrador test",
            "wallet_id": w_cash["id"],
            "tipo_cobro": "cash_usd",
        }
        ok, msg = guardar_transaccion(datos_venta)
        self.assertTrue(ok)

        # Construir vista y verificar presencia de la sección de ventas del día
        vista = crear_vista_dashboard(page=None)
        
        def extraer_textos(control):
            res = []
            if isinstance(control, ft.Text) and control.value:
                res.append(control.value)
            if hasattr(control, "controls") and control.controls:
                for hijo in control.controls:
                    res.extend(extraer_textos(hijo))
            elif hasattr(control, "content") and control.content:
                res.extend(extraer_textos(control.content))
            return res

        textos_secciones = extraer_textos(vista)
        self.assertTrue(any("VENTAS" in t.upper() for t in textos_secciones), "Debe existir sección explícita de Ventas del Día.")
        self.assertTrue(any("BILLETERAS" in t.upper() for t in textos_secciones), "Debe existir sección explícita de Liquidez en Billeteras.")

    def test_04_no_set_serialization_error(self):
        """Garantiza que la vista de dashboard no contenga ningún objeto 'set' y serialize con msgpack."""
        from flet.controls.control import Control
        from flet.messaging.protocol import configure_encode_object_for_msgpack
        import msgpack

        encoder = configure_encode_object_for_msgpack(Control)
        vista = crear_vista_dashboard(page=None)
        packed = msgpack.packb(vista, default=encoder)
        self.assertGreater(len(packed), 0)


if __name__ == "__main__":
    import flet as ft
    unittest.main()
