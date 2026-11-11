# scratch/test_mobile_density_and_form_redesign.py
"""Test de verificación de rediseño ergonómico móvil:
1. Formulario de Cobros (form_view):
   - 3 secciones visuales claras ("MONTO Y DESTINO", "DATOS DEL PAGO", "CLASIFICACIÓN (OPCIONAL)").
   - Eliminación de filas apretadas de dos columnas; todos los campos a 100% de ancho.
   - Campo monto grande (height=52, text_size=16, bold).
   - Labels concisos (<= 18 caracteres), dense=True y content_padding=14.
   - Tarjeta compacta de cálculo para divisas con tasa BCV.
2. Modales de PIN (business_view / staff_manage_view):
   - Envoltura con ScrollMode.ADAPTIVE y width=340 para tolerancia a teclado Android.
   - Labels cortos: "PIN (4 dígitos)", "Confirmar PIN".
3. Conciliación (reconciliation_view):
   - Filas verticales apiladas para Comisiones y Abonos en tarjeta de saldo certificado.
   - Tarjetas KPI en ft.ResponsiveRow con col=4 para evitar corte lateral en teléfonos.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import flet as ft
from src.database.database import inicializar_bd
from src.views.form_view import crear_formulario_registro
from src.views.reconciliation_view import crear_vista_conciliacion
from src.views.business_view import crear_vista_negocio


class TestMobileDensityAndFormRedesign(unittest.TestCase):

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
        if hasattr(root, "trailing") and root.trailing:
            encontrados.extend(self._buscar_controles(root.trailing, tipo))
        if hasattr(root, "leading") and root.leading:
            encontrados.extend(self._buscar_controles(root.leading, tipo))
        if hasattr(root, "title") and root.title:
            encontrados.extend(self._buscar_controles(root.title, tipo))
        if hasattr(root, "subtitle") and root.subtitle:
            encontrados.extend(self._buscar_controles(root.subtitle, tipo))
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

    # =========================================================================
    # 1. FORMULARIO DE COBROS (form_view.py)
    # =========================================================================
    def test_01_form_view_three_visual_sections_and_no_cramped_rows(self):
        """Verifica que el formulario esté estructurado en las 3 secciones visuales

        y que los campos principales no compartan filas horizontales comprimidas.
        """
        vista = crear_formulario_registro(page=None)
        self.assertIsNotNone(vista)

        textos = self._extraer_textos(vista)
        self.assertTrue(any("MONTO Y DESTINO" in t for t in textos), "Debe contener sección 'MONTO Y DESTINO'.")
        self.assertTrue(any("DATOS DEL PAGO" in t for t in textos), "Debe contener sección 'DATOS DEL PAGO'.")
        self.assertTrue(any("CLASIFICACIÓN" in t for t in textos), "Debe contener sección 'CLASIFICACIÓN (OPCIONAL)'.")

    def test_02_form_view_fields_density_padding_and_concise_labels(self):
        """Verifica que todos los TextFields tengan dense=True, content_padding=14

        y que sus etiquetas no excedan 18 caracteres para evitar desbordes.
        """
        vista = crear_formulario_registro(page=None)
        campos = self._buscar_controles(vista, ft.TextField)
        self.assertGreaterEqual(len(campos), 4)

        for campo in campos:
            lbl = campo.label or ""
            if lbl:
                self.assertLessEqual(
                    len(lbl), 18,
                    f"La etiqueta '{lbl}' excede los 18 caracteres recomendados para móviles ({len(lbl)} chars)."
                )
            self.assertTrue(getattr(campo, "dense", False), f"El campo '{lbl}' debe tener dense=True.")
            self.assertEqual(getattr(campo, "content_padding", None), 14, f"El campo '{lbl}' debe tener content_padding=14.")

        # Verificar campo de monto grande en Bs.
        campo_monto_bs = next((c for c in campos if "Monto (Bs.)" in (c.label or "")), None)
        self.assertIsNotNone(campo_monto_bs)
        self.assertEqual(campo_monto_bs.height, 52)
        self.assertGreaterEqual(campo_monto_bs.text_size, 16)

    def test_03_form_view_multicurrency_mode_switching(self):
        """Verifica que al alternar entre modos (Pago Móvil, $ Efectivo, $ Digital)

        se activen los campos correctos y la tarjeta compacta de cálculo con tasa BCV.
        """
        vista = crear_formulario_registro(page=None)
        seg_buttons = self._buscar_controles(vista, ft.SegmentedButton)
        self.assertEqual(len(seg_buttons), 1)
        seg = seg_buttons[0]

        # 1. Estado inicial por defecto: Pago Móvil
        campos = self._buscar_controles(vista, ft.TextField)
        monto_bs = next(c for c in campos if "Monto (Bs.)" in (c.label or ""))
        monto_usd = next(c for c in campos if "Monto ($)" in (c.label or ""))
        self.assertTrue(monto_bs.visible)
        self.assertFalse(monto_usd.visible)

        # 2. Cambiar a $ Efectivo
        seg.selected = ["cash_usd"]
        if callable(seg.on_change):
            seg.on_change(None)

        self.assertFalse(monto_bs.visible)
        self.assertTrue(monto_usd.visible)
        textos_cash = self._extraer_textos(vista)
        self.assertTrue(any("Tasa Oficial BCV" in t for t in textos_cash), "Debe mostrar tarjeta de cálculo con tasa BCV.")

        # 3. Cambiar a $ Digital
        seg.selected = ["digital_usd"]
        if callable(seg.on_change):
            seg.on_change(None)

        self.assertTrue(monto_usd.visible)
        dropdowns = self._buscar_controles(vista, ft.Dropdown)
        dd_plat = next((d for d in dropdowns if "Plataforma" in (d.label or "")), None)
        self.assertIsNotNone(dd_plat, "Debe mostrar dropdown de Plataforma en $ Digital.")
        self.assertTrue(dd_plat.visible)

    # =========================================================================
    # 2. MODALES CON TECLADO ACTIVO (business_view.py)
    # =========================================================================
    def test_04_app_lock_modal_scrollable_container_and_concise_labels(self):
        """Verifica que el diálogo de Bloqueo de Aplicación envuelva su contenido

        en un Container scrollable con width=340 y use labels concisos 'PIN (4 dígitos)' y 'Confirmar PIN'.
        """
        dialogos_abiertos = []

        class MockPage:
            def __init__(self):
                self.window = type("Window", (), {"width": 390, "height": 844})()
            def show_dialog(self, dlg):
                dialogos_abiertos.append(dlg)
            def open(self, dlg):
                dialogos_abiertos.append(dlg)
            def update(self):
                pass

        page_mock = MockPage()
        vista = crear_vista_negocio(page=page_mock)

        # Buscar el Switch de Bloqueo de App en la sub-pestaña de Gestión (Tab 2)
        btns_tabs = self._buscar_controles(vista, ft.Container)
        btn_gestion = next(
            (b for b in btns_tabs if callable(getattr(b, "on_click", None)) and any("Gestión" in t for t in self._extraer_textos(b))),
            None
        )
        self.assertIsNotNone(btn_gestion, "Debe existir el botón de la pestaña Gestión.")
        btn_gestion.on_click(None)

        # Buscar switch de Bloqueo de Aplicación
        switches = self._buscar_controles(vista, ft.Switch)
        self.assertGreater(len(switches), 0)

        # Abrir el modal de configuración de PIN
        switches[0].on_change(None)
        self.assertGreater(len(dialogos_abiertos), 0, "Debe haberse abierto el modal_lock.")
        dlg = dialogos_abiertos[-1]

        # Verificar contenedor scrollable con width=340
        self.assertIsInstance(dlg.content, ft.Container)
        self.assertEqual(dlg.content.width, 340)
        self.assertIsInstance(dlg.content.content, ft.Column)
        self.assertEqual(dlg.content.content.scroll, ft.ScrollMode.ADAPTIVE)

        # Verificar etiquetas concisas en los campos de PIN
        campos_pin = self._buscar_controles(dlg.content, ft.TextField)
        labels_pin = [c.label for c in campos_pin]
        self.assertIn("PIN (4 dígitos)", labels_pin)
        self.assertIn("Confirmar PIN", labels_pin)

    # =========================================================================
    # 3. CONCILIACIÓN RESPONSIVA (reconciliation_view.py)
    # =========================================================================
    def test_05_reconciliation_stacked_metrics_and_responsive_kpis(self):
        """Verifica que en Saldo Real Certificado las Comisiones y Abonos estén apilados verticalmente

        y que las tarjetas de KPIs inferiores se ubiquen en un ResponsiveRow con col=4.
        """
        vista = crear_vista_conciliacion(page=None)
        self.assertIsNotNone(vista)

        # 1. Comprobar que en la tarjeta de Saldo Real las comisiones y abonos estén apilados
        textos = self._extraer_textos(vista)
        self.assertTrue(any("Comisiones:" in t for t in textos), "Debe contener etiqueta apilada 'Comisiones:'.")
        self.assertTrue(any("Abonos Banco:" in t for t in textos), "Debe contener etiqueta apilada 'Abonos Banco:'.")

        # 2. Verificar que los KPIs de conciliación usen ResponsiveRow
        resp_rows = self._buscar_controles(vista, ft.ResponsiveRow)
        self.assertGreater(len(resp_rows), 0, "Debe existir al menos un ft.ResponsiveRow en la vista.")

        # Buscar el ResponsiveRow que contiene las 3 tarjetas mini KPI
        kpi_row = None
        for rr in resp_rows:
            txts_rr = self._extraer_textos(rr)
            if any("Conciliados" in t for t in txts_rr) and any("Sin Acreditar" in t for t in txts_rr):
                kpi_row = rr
                break

        self.assertIsNotNone(kpi_row, "Debe encontrarse el ResponsiveRow con los 3 KPIs.")
        self.assertEqual(len(kpi_row.controls), 3)

        for card in kpi_row.controls:
            col_cfg = getattr(card, "col", None)
            self.assertIsNotNone(col_cfg, "Cada tarjeta KPI debe tener configuración 'col'.")
            if isinstance(col_cfg, dict):
                self.assertEqual(col_cfg.get("xs"), 4, "Cada tarjeta KPI debe tener col['xs'] == 4 para ancho tercio.")


if __name__ == "__main__":
    unittest.main()
