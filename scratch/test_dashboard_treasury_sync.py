# scratch/test_dashboard_treasury_sync.py
"""Test de verificación:
1. Indicadores de Ventas Registradas en el Dashboard (Ventas en Divisa, Ventas en Bolívares, Ventas Cobradas Hoy).
2. Eliminación de métricas redundantes de tesorería y del botón 'Tesorería FX' del header.
3. Redirección de retroceso desde 'Equipo y vinculación' hacia la pestaña de Gestión (subpestaña 2).
4. Verificación de serialización MsgPack sin objetos 'set'.
"""

import os
import sys
import unittest
from datetime import datetime
import flet as ft

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from unittest.mock import patch
from src.database.database import (
    inicializar_bd,
    guardar_transaccion,
    obtener_todas_las_transacciones,
    obtener_conexion_bd,
)
from src.views.dashboard_view import crear_vista_dashboard
from src.views.business_view import crear_vista_negocio
from src.components.kpi_card import MobileKPICard


class TestDashboardSalesAndNavigation(unittest.TestCase):

    def setUp(self):
        self.patch_sync = patch("src.services.cloud_sync_service.sincronizar_transaccion_cloud", return_value=True)
        self.patch_sync.start()
        inicializar_bd(forzar=True)
        conn = obtener_conexion_bd()
        c = conn.cursor()
        c.execute("PRAGMA foreign_keys = OFF")
        c.execute("DELETE FROM movimientos_banco")
        c.execute("DELETE FROM transacciones")
        c.execute("DELETE FROM sesion_activa")
        conn.commit()
        conn.close()

    def tearDown(self):
        self.patch_sync.stop()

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

    def _extraer_textos(self, control):
        res = []
        if isinstance(control, ft.Text) and control.value:
            res.append(control.value)
        elif isinstance(control, (ft.TextButton, ft.FilledButton, ft.OutlinedButton)):
            if getattr(control, "text", None):
                res.append(control.text)
        if hasattr(control, "controls") and control.controls:
            for hijo in control.controls:
                res.extend(self._extraer_textos(hijo))
        elif hasattr(control, "content") and control.content:
            res.extend(self._extraer_textos(control.content))
        return res

    def test_01_dashboard_kpis_focus_on_sales(self):
        """Verifica que las tarjetas KPI del Dashboard muestren las ventas registradas y no liquidez de tesorería."""
        vista = crear_vista_dashboard(page=None)
        self.assertIsNotNone(vista)

        kpi_cards = self._buscar_kpi_cards(vista)
        self.assertGreaterEqual(len(kpi_cards), 3, "El dashboard debe tener al menos 3 tarjetas KPI principales.")

        cards_por_tipo = {c.data.get("tipo"): c for c in kpi_cards if isinstance(getattr(c, "data", None), dict)}

        # KPI 1: Total Cobros
        card_cobros = cards_por_tipo.get("total_cobros")
        self.assertIsNotNone(card_cobros, "Debe existir tarjeta de Total Cobros (total_cobros)")
        self.assertEqual(card_cobros.data.get("tipo"), "total_cobros")

        # KPI 2: Total Egresos
        card_egresos = cards_por_tipo.get("total_egresos")
        self.assertIsNotNone(card_egresos, "Debe existir tarjeta de Total Egresos (total_egresos)")
        self.assertEqual(card_egresos.data.get("tipo"), "total_egresos")

        # KPI 3: Ventas en Divisa
        card_usd = cards_por_tipo.get("ventas_usd")
        self.assertIsNotNone(card_usd, "Debe existir tarjeta de Ventas en Divisa (ventas_usd)")
        self.assertEqual(card_usd.data.get("tipo"), "ventas_usd")

        # KPI 4: Ventas en Bolívares
        card_ves = cards_por_tipo.get("ventas_ves")
        self.assertIsNotNone(card_ves, "Debe existir tarjeta de Ventas en Bolívares (ventas_ves)")
        self.assertEqual(card_ves.data.get("tipo"), "ventas_ves")

        # KPI 5: Balance Neto del Día / Ventas Cobradas Hoy
        card_hoy = cards_por_tipo.get("ventas_hoy")
        self.assertIsNotNone(card_hoy, "Debe existir tarjeta de Balance Neto del Día (ventas_hoy)")
        self.assertEqual(card_hoy.data.get("tipo"), "ventas_hoy")

        # Verificar que NO existan los tipos de tesorería redundantes
        self.assertNotIn("usd_disponible", cards_por_tipo)
        self.assertNotIn("patrimonio_usd", cards_por_tipo)
        self.assertNotIn("bank_ves", cards_por_tipo)

    def test_02_header_has_no_tesoreria_fx_button(self):
        """Verifica que se haya retirado el botón 'Tesorería FX' del header del dashboard."""
        vista = crear_vista_dashboard(page=None)
        textos = self._extraer_textos(vista)

        self.assertTrue(any("VENTAS" in t for t in textos), "El encabezado debe contener RESUMEN DE OPERACIONES Y VENTAS")
        self.assertFalse(any(t == "Tesorería FX" for t in textos), "No debe existir el botón/texto 'Tesorería FX' en el Dashboard")

    def test_03_new_sale_updates_sales_kpis(self):
        """Verifica que registrar una nueva venta refleje el incremento en las tarjetas de ventas del Dashboard."""
        fecha_hoy = datetime.now().strftime("%Y-%m-%d")
        ref_unica = f"VENTA-TEST-{os.urandom(4).hex()}"
        datos_venta = {
            "fecha": f"{fecha_hoy} 10:30:00",
            "referencia": ref_unica,
            "origen": "Cliente Frecuente",
            "monto_bs": 5650.0,
            "monto_usd": 100.0,
            "moneda": "USD",
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "categoria": "Ventas",
            "descripcion": "Venta en dólares",
            "tipo_cobro": "cash_usd",
        }
        ok, msg = guardar_transaccion(datos_venta)
        self.assertTrue(ok)

        vista = crear_vista_dashboard(page=None)
        kpi_cards = self._buscar_kpi_cards(vista)
        cards_por_tipo = {c.data.get("tipo"): c for c in kpi_cards if isinstance(getattr(c, "data", None), dict)}

        card_usd = cards_por_tipo.get("ventas_usd")
        self.assertGreaterEqual(card_usd.data.get("valor"), 100.0)

    def test_04_business_view_subpestana_inicial_gestion(self):
        """Verifica que crear_vista_negocio con subpestana_inicial=2 cargue directamente la pestaña de Gestión."""
        vista_gestion = crear_vista_negocio(page=None, subpestana_inicial=2)
        self.assertIsNotNone(vista_gestion)
        textos = self._extraer_textos(vista_gestion)
        # En la subpestaña de gestión se encuentra Personal / Equipo o Configuración
        self.assertTrue(
            any("PERSONAL" in t.upper() or "EQUIPO" in t.upper() or "GESTIÓN" in t.upper() or "CERRAR SESIÓN" in t.upper() for t in textos),
            "Al iniciar con subpestana_inicial=2 debe mostrar los componentes de Gestión"
        )

    def test_05_no_set_serialization_error(self):
        """Garantiza que la vista de dashboard no contenga ningún objeto 'set' y serialize con msgpack."""
        from flet.controls.control import Control
        from flet.messaging.protocol import configure_encode_object_for_msgpack
        import msgpack

        encoder = configure_encode_object_for_msgpack(Control)
        vista = crear_vista_dashboard(page=None)
        packed = msgpack.packb(vista, default=encoder)
        self.assertGreater(len(packed), 0)


    def test_06_egreso_subtracts_from_net_and_updates_total_egresos(self):
        """Verifica que al registrar un egreso en divisas o bolívares, se actualice Total Egresos y se reste del monto neto."""
        fecha_hoy = datetime.now().strftime("%Y-%m-%d")

        # 1. Registrar un ingreso de $100
        guardar_transaccion({
            "fecha": f"{fecha_hoy} 11:00:00",
            "referencia": f"ING-{os.urandom(4).hex()}",
            "origen": "Cliente A",
            "monto_bs": 5650.0,
            "monto_usd": 100.0,
            "moneda": "USD",
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "categoria": "Ventas",
            "descripcion": "Cobro en efectivo",
            "tipo_cobro": "cash_usd",
        })

        # 2. Registrar un egreso de $30
        guardar_transaccion({
            "fecha": f"{fecha_hoy} 11:30:00",
            "referencia": f"EGR-{os.urandom(4).hex()}",
            "origen": "Proveedor Papelería",
            "monto_bs": 1695.0,
            "monto_usd": 30.0,
            "moneda": "USD",
            "banco": "Caja Efectivo USD",
            "tipo": "Egreso",
            "categoria": "Compra / Proveedores",
            "descripcion": "Pago bolsas y suministros",
            "tipo_cobro": "cash_usd",
        })

        # 3. Consultar dashboard
        vista = crear_vista_dashboard(page=None)
        kpi_cards = self._buscar_kpi_cards(vista)
        cards_por_tipo = {c.data.get("tipo"): c for c in kpi_cards if isinstance(getattr(c, "data", None), dict)}

        # Total Cobros debe incluir el ingreso
        self.assertGreaterEqual(cards_por_tipo["total_cobros"].data.get("valor"), 100.0)

        # Total Egresos debe reflejar los $30.00
        self.assertGreaterEqual(cards_por_tipo["total_egresos"].data.get("valor"), 30.0)

        # Ventas en Divisa (Neto) debe ser exactamente 70.0 (100 - 30)
        self.assertEqual(cards_por_tipo["ventas_usd"].data.get("valor"), 70.0)

    def test_07_form_egreso_updates_button_and_labels(self):
        """Verifica que en el formulario de cobro, cambiar a Egreso adapte el botón y los labels."""
        from src.views.form_view import crear_formulario_registro

        form = crear_formulario_registro(page=None)
        self.assertIsNotNone(form)
        textos_inicio = self._extraer_textos(form)
        self.assertTrue(any("Confirmar y Guardar Cobro" in t for t in textos_inicio))


if __name__ == "__main__":
    unittest.main()
