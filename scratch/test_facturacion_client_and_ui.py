# scratch/test_facturacion_client_and_ui.py
"""Pruebas de integración del cliente delgado de Facturación Digital en Adia Mobile:
1. Resolución de URL base del backend (override ADIA_BACKEND_URL y derivación desde túnel OCR).
2. Headers RBAC automáticos desde SessionManager e idempotency_key preservada ante reintento de túnel.
3. Barra inferior MobileBottomBar con 4 destinos (Opción A) y adaptación RBAC para Empleados.
4. Renderizado limpio de billing_view, form_view (dropdown documento) y business_view (IGTF/Auditoría).
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch
import flet as ft

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from decimal import Decimal
from src.api import config_remoto, facturacion_client
from src.components.navigation_bar import MobileBottomBar
from src.utils.currency_input import (
    decimal_a_mascara_ve,
    formatear_centavos_rtl,
    formatear_monto_ve,
    parsear_monto_ve,
    vincular_mascara_moneda,
)
from src.views.billing_view import calcular_preview_fiscal, crear_vista_facturacion
from src.views.form_view import crear_formulario_registro
from src.views.business_view import crear_vista_negocio


def _extraer_textos(control) -> list[str]:
    res = []
    if isinstance(control, ft.Text) and control.value:
        res.append(str(control.value))
    if isinstance(control, ft.Dropdown) and control.label:
        res.append(str(control.label))
    if hasattr(control, "title") and isinstance(control.title, ft.Control):
        res.extend(_extraer_textos(control.title))
    if hasattr(control, "controls") and control.controls:
        for c in control.controls:
            res.extend(_extraer_textos(c))
    if hasattr(control, "content") and isinstance(control.content, ft.Control):
        res.extend(_extraer_textos(control.content))
    return res


class TestFacturacionClientAndUI(unittest.TestCase):

    def test_01_base_url_derivation_and_override(self):
        with patch.dict(os.environ, {"ADIA_BACKEND_URL": "http://127.0.0.1:8000/"}):
            self.assertEqual(config_remoto.obtener_base_url_backend(), "http://127.0.0.1:8000")

        with patch.dict(os.environ, {"ADIA_BACKEND_URL": ""}):
            with patch.object(
                config_remoto,
                "obtener_url_servidor",
                return_value="https://demo-adia.trycloudflare.com/api/escanear",
            ):
                self.assertEqual(
                    config_remoto.obtener_base_url_backend(),
                    "https://demo-adia.trycloudflare.com",
                )

    def test_02_headers_rbac_e_idempotencia_en_reintento_tunel(self):
        sesion_mock = {
            "negocio_id": 3,
            "codigo_negocio": "ADIA-9X2K",
            "usuario_id": 12,
            "nombre_usuario": "Cajero Uno",
            "rol": "EMPLEADO",
        }
        resp_502 = MagicMock(status_code=502, text="Bad Gateway")
        resp_502.json.side_effect = ValueError("not json")

        resp_201 = MagicMock(status_code=201)
        resp_201.json.return_value = {"id": "doc-1", "numero_documento": "FAC-A-00000001"}

        urls_usadas = []
        headers_capturados = []

        def fake_request(method, url, headers=None, json=None, params=None, timeout=None):
            urls_usadas.append(url)
            headers_capturados.append(dict(headers or {}))
            return resp_502 if len(urls_usadas) == 1 else resp_201

        with patch("src.api.facturacion_client.SessionManager.obtener_sesion", return_value=sesion_mock):
            with patch(
                "src.api.facturacion_client.obtener_base_url_backend",
                side_effect=["https://tunel-viejo.trycloudflare.com", "https://tunel-nuevo.trycloudflare.com"],
            ):
                with patch.object(facturacion_client._session, "request", side_effect=fake_request):
                    ikey = facturacion_client.generar_idempotency_key()
                    res = facturacion_client.crear_o_emitir_documento(
                        {"tipo_documento": "FACTURA", "cliente_id": 1, "tasa_cambio": "55.0", "items": []},
                        idempotency_key=ikey,
                    )

        self.assertTrue(res["ok"])
        self.assertEqual(len(urls_usadas), 2)
        self.assertEqual(urls_usadas[0], "https://tunel-viejo.trycloudflare.com/api/v1/documentos")
        self.assertEqual(urls_usadas[1], "https://tunel-nuevo.trycloudflare.com/api/v1/documentos")
        # Mismo Idempotency-Key en ambos intentos + headers RBAC exactos
        self.assertEqual(headers_capturados[0]["Idempotency-Key"], ikey)
        self.assertEqual(headers_capturados[1]["Idempotency-Key"], ikey)
        self.assertEqual(headers_capturados[0]["X-Codigo-Negocio"], "ADIA-9X2K")
        self.assertEqual(headers_capturados[0]["X-Usuario-Rol"], "EMPLEADO")

    def test_03_mobile_bottom_bar_cuatro_destinos_y_rbac(self):
        bar = MobileBottomBar(on_change_tab=lambda _i: None)
        self.assertEqual(len(bar.content.controls), 4)
        # Cobros debe ser uniforme sin círculo flotante
        self.assertFalse(hasattr(bar, "circulo_cobros"))
        self.assertEqual(bar.icono_cobros.size, bar.icono_dashboard.size)

        bar.configurar_para_rol(es_empleado=False)
        self.assertTrue(bar.btn_tab_facturas.visible)
        self.assertTrue(bar.btn_tab_negocio.visible)

        bar.configurar_para_rol(es_empleado=True)
        self.assertEqual(bar.texto_dashboard.value, "Mi Turno")
        self.assertTrue(bar.btn_tab_facturas.visible)
        self.assertFalse(bar.btn_tab_negocio.visible)

    def test_04_mascara_moneda_rtl_00_00_y_calculo_iva(self):
        # Desplazamiento derecha -> izquierda desde 00,00
        self.assertEqual(formatear_centavos_rtl(""), "00,00")
        self.assertEqual(formatear_centavos_rtl("00,005"), "00,05")
        self.assertEqual(formatear_centavos_rtl("00,055"), "00,55")
        self.assertEqual(formatear_centavos_rtl("00,557"), "05,57")
        self.assertEqual(formatear_centavos_rtl("05,571"), "55,71")
        self.assertEqual(formatear_centavos_rtl("125050"), "1.250,50")
        self.assertEqual(decimal_a_mascara_ve(Decimal("928.55")), "928,55")
        self.assertEqual(parsear_monto_ve("1.250,50"), Decimal("1250.50"))
        self.assertEqual(formatear_monto_ve("180028425.40"), "180.028.425,40")

        # Campo vinculado inicia en 00,00 y reformatea en on_change
        campo = vincular_mascara_moneda(ft.TextField(), valor_inicial=0)
        self.assertEqual(campo.value, "00,00")
        ev = MagicMock()
        ev.control = campo
        campo.value = "00,002"
        campo.on_change(ev)
        self.assertEqual(campo.value, "00,02")
        campo.value = "00,025"
        campo.on_change(ev)
        self.assertEqual(campo.value, "00,25")
        campo.value = "00,250"
        campo.on_change(ev)
        self.assertEqual(campo.value, "02,50")
        campo.value = "02,500"
        campo.on_change(ev)
        self.assertEqual(campo.value, "25,00")

        # Cálculo IVA exacto en preview (3 x $10 a Bs. 50 = Bs. 1.500 + 16% IVA Bs. 240 = Bs. 1.740)
        prev = calcular_preview_fiscal(
            [
                {"cantidad": "3", "precio_unitario": "10.00", "tipo_iva": "GENERAL"},
                {"cantidad": "1", "precio_unitario": "5.00", "tipo_iva": "EXENTO"},
            ],
            moneda_base="USD",
            tasa_cambio=Decimal("50.00"),
        )
        self.assertEqual(prev["base_gravada_bs"], Decimal("1500.00"))
        self.assertEqual(prev["exento_bs"], Decimal("250.00"))
        self.assertEqual(prev["total_iva_bs"], Decimal("240.00"))
        self.assertEqual(prev["total_bs"], Decimal("1990.00"))
        self.assertEqual(prev["total_divisa"], Decimal("39.80"))

    def test_05_vistas_billing_form_y_business_renderizan_ok(self):
        v_bill = crear_vista_facturacion(page=None)
        textos_bill = _extraer_textos(v_bill)
        self.assertIn("Documentos", textos_bill)
        self.assertIn("NE → Fac", textos_bill)
        self.assertIn("Clientes", textos_bill)

        v_form = crear_formulario_registro(page=None)
        textos_form = _extraer_textos(v_form)
        self.assertIn("DOCUMENTO A COBRAR (OBLIGATORIO)", textos_form)
        self.assertIn("Factura / Nota de Entrega", textos_form)
        self.assertNotIn("Aplicar a Factura / NE (Opcional)", textos_form)

        v_bus = crear_vista_negocio(page=None, subpestana_inicial=2)
        textos_bus = _extraer_textos(v_bus)
        self.assertIn("Imprenta Digital TFHKA (Nube)", textos_bus)
        self.assertNotIn("Régimen Fiscal e IGTF", textos_bus)
        self.assertIn("Auditoría Fiscal Inmutable", textos_bus)

    def test_06_cursor_rtl_igtf_preview_y_filtro_ne_pendientes(self):
        # 1. El cursor de la máscara RTL debe quedar anclado al final del texto
        campo = vincular_mascara_moneda(ft.TextField(), valor_inicial=0)
        ev = MagicMock()
        ev.control = campo
        campo.value = "00,007"
        campo.on_change(ev)
        self.assertEqual(campo.value, "00,07")
        self.assertIsNotNone(campo.selection)
        self.assertEqual(campo.selection.base_offset, len("00,07"))
        self.assertEqual(campo.selection.extent_offset, len("00,07"))

        # 2. Preview fiscal con SPE + IGTF (3%) en divisa
        prev_spe = calcular_preview_fiscal(
            [{"cantidad": "2", "precio_unitario": "10.00", "tipo_iva": "GENERAL"}],
            moneda_base="USD",
            tasa_cambio=Decimal("50.00"),
            config_fiscal={
                "es_sujeto_pasivo_especial": True,
                "alicuota_iva_general": "16.00",
                "alicuota_igtf": "3.00",
            },
            monto_pagado_divisa_bs=Decimal("1000.00"),
            es_fiscal=True,
        )
        # Base 1000 + IVA 160 = 1160; IGTF 3% sobre 1000 = 30; Total = 1190
        self.assertEqual(prev_spe["total_iva_bs"], Decimal("160.00"))
        self.assertEqual(prev_spe["monto_igtf_bs"], Decimal("30.00"))
        self.assertEqual(prev_spe["total_bs"], Decimal("1190.00"))

        # 3. Cliente envía solo_pendientes_facturar=true para la pestaña NE -> Fac
        capturado = {}
        resp_ok = MagicMock(status_code=200)
        resp_ok.json.return_value = []

        def fake_req(method, url, headers=None, json=None, params=None, timeout=None):
            capturado["params"] = dict(params or {})
            return resp_ok

        with patch("src.api.facturacion_client.obtener_base_url_backend", return_value="http://127.0.0.1:8000"):
            with patch.object(facturacion_client._session, "request", side_effect=fake_req):
                res = facturacion_client.listar_documentos(
                    tipo_documento="NOTA_ENTREGA",
                    estado_fiscal="EMITIDO",
                    solo_pendientes_facturar=True,
                )
        self.assertTrue(res["ok"])
        self.assertEqual(capturado["params"].get("solo_pendientes_facturar"), "true")

    def test_07_cobro_ingreso_exige_factura_o_ne_obligatoria(self):
        """Cada ingreso en Cobros debe tener una Factura o Nota de Entrega seleccionada."""
        alertas = []
        page_mock = MagicMock()
        page_mock.show_dialog = lambda d: alertas.append(d)
        page_mock.open = lambda d: alertas.append(d)
        page_mock.update = lambda: None

        v_form = crear_formulario_registro(page=page_mock)

        def _buscar(ctrl, cls, acc):
            if isinstance(ctrl, cls):
                acc.append(ctrl)
            for c in (getattr(ctrl, "controls", None) or []):
                _buscar(c, cls, acc)
            if getattr(ctrl, "content", None):
                _buscar(ctrl.content, cls, acc)

        tfs = []
        _buscar(v_form, ft.TextField, tfs)
        txt_monto_bs = next(t for t in tfs if t.label == "Monto (Bs.)")
        txt_ref = next(t for t in tfs if t.label == "Referencia")
        txt_monto_bs.value = "500.00"
        txt_ref.value = "123456"

        btns = []
        _buscar(v_form, ft.FilledButton, btns)
        btn_guardar = btns[0]

        with patch("src.views.form_view.guardar_transaccion") as mock_guardar:
            btn_guardar.on_click(None)
            mock_guardar.assert_not_called()

        self.assertEqual(len(alertas), 1)

    def test_08_pre_apk_android_storage_bytes_ocr_y_conciliacion_atomica(self):
        """Verifica fixes críticos pre-APK: creación de FLET_APP_STORAGE_DATA, OCR por bytes y no-guardado si servidor rechaza."""
        import tempfile
        from src.database.database import obtener_ruta_bd

        # 1. FLET_APP_STORAGE_DATA inexistente debe crearse automáticamente en primer arranque Android
        with tempfile.TemporaryDirectory() as tmp_root:
            sub_dir = os.path.join(tmp_root, "adia_android_data")
            self.assertFalse(os.path.exists(sub_dir))
            with patch.dict(os.environ, {"FLET_APP_STORAGE_DATA": sub_dir}):
                ruta = obtener_ruta_bd()
                self.assertTrue(os.path.isdir(sub_dir))
                self.assertEqual(ruta, os.path.join(sub_dir, "transacciones_local.db"))

        # 2. enviar_comprobante_remoto soporta bytes en memoria (Android Scoped Storage)
        resp_ocr = MagicMock(status_code=200)
        resp_ocr.json.return_value = {"exito": True, "monto_bs": 120.5, "referencia": "998877"}
        with patch.object(config_remoto, "obtener_url_servidor", return_value="https://demo.trycloudflare.com/api/escanear"):
            with patch.object(config_remoto._session, "post", return_value=resp_ocr) as mock_post:
                out = config_remoto.enviar_comprobante_remoto(
                    None, image_bytes=b"\xff\xd8\xff\xe0test", filename="captura.jpg"
                )
        self.assertTrue(out["exito"])
        self.assertEqual(mock_post.call_count, 1)

        # 3. Si el servidor rechaza la conciliación de un ingreso, NO se guarda en SQLite ni se suma a billetera
        alertas = []
        page_mock = MagicMock()
        page_mock.show_dialog = lambda d: alertas.append(d)
        page_mock.open = lambda d: alertas.append(d)
        page_mock.update = lambda: None
        del page_mock.run_task  # Forzar rama síncrona determinística para test

        v_form = crear_formulario_registro(page=page_mock)

        def _buscar(ctrl, cls, acc):
            if isinstance(ctrl, cls):
                acc.append(ctrl)
            for c in (getattr(ctrl, "controls", None) or []):
                _buscar(c, cls, acc)
            if getattr(ctrl, "content", None):
                _buscar(ctrl.content, cls, acc)

        dds = []
        _buscar(v_form, ft.Dropdown, dds)
        dd_doc = next(d for d in dds if d.label == "Factura / Nota de Entrega")
        dd_doc.options = [ft.dropdown.Option(key="doc-uuid-1", text="FAC-1")]
        dd_doc.value = "doc-uuid-1"

        tfs = []
        _buscar(v_form, ft.TextField, tfs)
        next(t for t in tfs if t.label == "Monto (Bs.)").value = "250.00"
        next(t for t in tfs if t.label == "Referencia").value = "776655"

        btns = []
        _buscar(v_form, ft.FilledButton, btns)
        btn_guardar = btns[0]

        with patch("src.views.form_view.api_fact.conciliar_pago", return_value={"ok": False, "error": "Saldo excedido"}):
            with patch("src.views.form_view.guardar_transaccion") as mock_guardar:
                btn_guardar.on_click(None)
                mock_guardar.assert_not_called()

        self.assertEqual(len(alertas), 1)


if __name__ == "__main__":
    unittest.main()
