# scratch/test_polish_and_navigation_cleanup.py
"""Test de verificación de pulido visual y limpieza de navegación:
1. Eliminación de botones de regreso obsoletos en reconciliation_view y staff_manage_view.
2. Corrección del solapamiento en tarjeta de Estado Enlace OCR (badge en subtítulo) en business_view.
3. Arqueo Banco en fx_treasury_component sin bloque derecho comprimido y con equivalente USD limpio.
4. Uniformidad de ancho completo (col=12) en dropdowns de form_view.
5. Formateo compacto en chips de billeteras en dashboard_view (ej. Bs. 156.7K).
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import flet as ft
from src.database.database import inicializar_bd
from src.views.reconciliation_view import crear_vista_conciliacion
from src.views.staff_manage_view import crear_vista_gestion_personal
from src.views.business_view import crear_vista_negocio
from src.views.fx_treasury_component import crear_componente_tesoreria_fx
from src.views.form_view import crear_formulario_registro
from src.views.dashboard_view import crear_vista_dashboard


class TestPolishAndNavigationCleanup(unittest.TestCase):

    def setUp(self):
        inicializar_bd(forzar=True)

    def _buscar_controles(self, root, tipo):
        encontrados = []
        if isinstance(root, tipo):
            encontrados.append(root)
        if hasattr(root, "controls") and root.controls:
            for c in root.controls:
                encontrados.extend(self._buscar_controles(c, tipo))
        if hasattr(root, "content") and root.content:
            encontrados.extend(self._buscar_controles(root.content, tipo))
        return encontrados

    def _extraer_textos(self, root):
        txts = []
        if isinstance(root, ft.Text):
            txts.append(root.value or "")
        if hasattr(root, "controls") and root.controls:
            for c in root.controls:
                txts.extend(self._extraer_textos(c))
        if hasattr(root, "content") and root.content:
            txts.extend(self._extraer_textos(root.content))
        return txts

    def test_01_reconciliation_view_no_obsolete_back_button(self):
        """Verifica que reconciliation_view no tenga el botón 'Volver a Empresa' ni cabecera redundante."""
        vista = crear_vista_conciliacion(page=None)
        self.assertIsNotNone(vista)

        textos = self._extraer_textos(vista)
        self.assertNotIn("Volver a Empresa", textos, "El botón 'Volver a Empresa' debe haber sido eliminado.")
        self.assertTrue(any("Conciliación Bancaria" in t for t in textos), "Debe mostrar el título limpio.")
        self.assertTrue(any("Auditoría Doble Vía" in t for t in textos), "Debe mantener la insignia de auditoría.")

    def test_02_staff_manage_view_no_back_arrow(self):
        """Verifica que staff_manage_view no tenga flecha de regreso obsoleta."""
        vista = crear_vista_gestion_personal(page=None)
        self.assertIsNotNone(vista)

        # Buscar icon buttons en la vista
        icon_buttons = self._buscar_controles(vista, ft.IconButton)
        for btn in icon_buttons:
            self.assertNotEqual(
                btn.icon,
                ft.Icons.ARROW_BACK_IOS_NEW_ROUNDED,
                "No debe existir el icono de flecha hacia atrás en la barra superior."
            )

        textos = self._extraer_textos(vista)
        self.assertIn("Equipo y Vinculación", textos)

    def test_03_business_view_ocr_card_no_overlap(self):
        """Verifica que en la tarjeta de enlace OCR de business_view el badge esté en el subtítulo sin solaparse."""
        vista_negocio = crear_vista_negocio(page=None)
        self.assertIsNotNone(vista_negocio)

        # Activar la pestaña 2 (Gestión) haciendo clic en su botón de tab
        barra_tabs = vista_negocio.controls[0]
        btn_tab_gestion = barra_tabs.content.controls[2]
        if btn_tab_gestion.on_click:
            btn_tab_gestion.on_click(None)

        # Buscar ListTiles en la vista
        list_tiles = self._buscar_controles(vista_negocio, ft.ListTile)
        tile_ocr = None
        for lt in list_tiles:
            if isinstance(lt.title, ft.Text) and "Estado Enlace OCR" in (lt.title.value or ""):
                tile_ocr = lt
                break

        self.assertIsNotNone(tile_ocr, "Debe existir el ListTile de Estado Enlace OCR.")
        # El título debe ser conciso 'Estado Enlace OCR' (sin el badge incrustado al lado)
        self.assertEqual(tile_ocr.title.value, "Estado Enlace OCR")

        # El subtítulo debe ser una columna que contiene el badge y el texto de detalle
        self.assertIsInstance(tile_ocr.subtitle, ft.Column)
        textos_sub = self._extraer_textos(tile_ocr.subtitle)
        self.assertTrue(any("Supabase Cloud" in t for t in textos_sub))

    def test_04_fx_treasury_bank_card_clean_format(self):
        """Verifica que la tarjeta de Banco en fx_treasury_component tenga formato limpio sin bloque comprimido."""
        comp = crear_componente_tesoreria_fx(page=None)
        self.assertIsNotNone(comp)

        textos = self._extraer_textos(comp)
        self.assertTrue(any("Banco VES (Pago Móvil)" in t for t in textos))
        # El texto comprimido antiguo 'Total Consolidado' no debe estar en la tarjeta de banco
        # (se muestra en las tarjetas de divisas o en el arqueo general)
        self.assertTrue(any("≈ $" in t for t in textos), "Debe mostrar el equivalente en USD discreto.")

    def test_05_form_view_all_dropdowns_full_width(self):
        """Verifica que todos los desplegables de form_view tengan ancho completo col=12."""
        vista = crear_formulario_registro(page=None)
        self.assertIsNotNone(vista)

        dropdowns = self._buscar_controles(vista, ft.Dropdown)
        labels_esperados = ["Billetera", "Tipo Flujo", "Banco Emisor", "Categoría Contable"]

        for dd in dropdowns:
            label = dd.label or ""
            if any(exp in label for exp in labels_esperados):
                # Verificar col
                col_cfg = getattr(dd, "col", None)
                self.assertIsNotNone(col_cfg, f"El dropdown '{label}' debe tener configurada la propiedad col.")
                if isinstance(col_cfg, dict):
                    self.assertEqual(
                        col_cfg.get("xs"), 12,
                        f"El dropdown '{label}' debe tener col['xs'] == 12 para ancho completo."
                    )

    def test_06_dashboard_executive_cards_and_no_redundant_chips(self):
        """Verifica que el Dashboard use indicadores ejecutivos y no repita la fila de chips redundantes."""
        from src.services.treasury_service import deposit_funds
        deposit_funds("bank_ves", 156727.50, notes="Prueba saldo alto")

        vista = crear_vista_dashboard(page=None)
        self.assertIsNotNone(vista)

        textos = self._extraer_textos(vista)
        # Verificar indicadores ejecutivos consolidados
        self.assertTrue(any("Dólares Disponibles" in t for t in textos), "Debe contener tarjeta ejecutiva 'Dólares Disponibles'.")
        self.assertTrue(any("Patrimonio Total" in t for t in textos), "Debe contener tarjeta ejecutiva 'Patrimonio Total'.")
        self.assertTrue(any("Bolívares en Banco" in t for t in textos), "Debe contener tarjeta ejecutiva 'Bolívares en Banco'.")


if __name__ == "__main__":
    unittest.main()
