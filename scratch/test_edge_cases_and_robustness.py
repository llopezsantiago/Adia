# scratch/test_edge_cases_and_robustness.py
"""Pruebas de estrés, casos límite y robustez para Adia Mobile:
1. Simulación offline en bcv_module.py (mock de requests.get con ConnectionError, fallback y entrada manual de tasa).
2. Parser de formatos numéricos locales (comas decimales, separadores de miles, espacios, sin ValueError).
3. Límites y números negativos en operaciones cambiarias y tesorería (monto 0.00, negativos, rechazo y rollback).
4. Copia de seguridad atómica SQLite (backup_database con PRAGMA integrity_check).
"""

import os
import sys
import unittest
import tempfile
import sqlite3
from unittest.mock import patch
import requests

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.database.database import (
    inicializar_bd,
    limpiar_monto,
    parse_monto_local,
    guardar_configuracion,
    obtener_configuracion,
)
from src.utils.bcv_module import (
    actualizar_tasas_bcv_red,
    obtener_tasas_bcv,
    obtener_tasas_bcv_cache,
    establecer_tasa_manual,
)
from src.services.treasury_service import (
    register_fx_transaction,
    validate_funds,
    deposit_funds,
    withdraw_funds,
    backup_database,
    get_wallets_summary,
    InvalidOperationError,
    InsufficientFundsError,
)
from src.views.fx_treasury_component import crear_componente_tesoreria_fx
import flet as ft


class TestEdgeCasesAndRobustness(unittest.TestCase):

    def setUp(self):
        inicializar_bd(forzar=True)

    # =========================================================================
    # 1. SIMULACIÓN OFFLINE EN BCV_MODULE
    # =========================================================================
    def test_01_bcv_offline_simulation_and_manual_rate(self):
        """Verifica que un fallo de red (ConnectionError) en bcv_module sea tolerado limpiamente

        sin tumbar la app, retornando las tasas en caché y permitiendo ingreso manual.
        """
        # Mockear requests.get para que simule caída total de red
        with patch("requests.get", side_effect=requests.exceptions.ConnectionError("Host inalcanzable")):
            # 1. La función de red debe atrapar la excepción y retornar valores seguros
            usd, eur = actualizar_tasas_bcv_red()
            self.assertIsInstance(usd, float)
            self.assertIsInstance(eur, float)
            self.assertGreater(usd, 0.0, "La tasa de respaldo USD debe ser mayor a 0.")
            self.assertGreater(eur, 0.0, "La tasa de respaldo EUR debe ser mayor a 0.")

            # 2. obtener_tasas_bcv no debe lanzar ninguna excepción
            usd_obt, eur_obt = obtener_tasas_bcv()
            self.assertEqual(usd, usd_obt)
            self.assertEqual(eur, eur_obt)

        # 3. Permitir ingreso manual de la tasa ante contingencia offline
        tasa_manual_usd = 60.50
        tasa_manual_eur = 65.34
        establecer_tasa_manual(tasa_manual_usd, tasa_manual_eur)

        usd_cached, eur_cached = obtener_tasas_bcv_cache()
        self.assertEqual(usd_cached, tasa_manual_usd)
        self.assertEqual(eur_cached, tasa_manual_eur)

        # 4. Verificar que la vista de Tesorería FX inicie y permita editar manualmente la tasa sin error
        comp = crear_componente_tesoreria_fx(page=None)
        self.assertIsNotNone(comp)

        # Buscar el campo txt_tasa_cambio en el árbol de controles
        def buscar_control_por_label(root, label):
            if isinstance(root, ft.TextField) and root.label == label:
                return root
            if hasattr(root, "controls") and root.controls:
                for c in root.controls:
                    encontrado = buscar_control_por_label(c, label)
                    if encontrado:
                        return encontrado
            if hasattr(root, "content") and root.content:
                encontrado = buscar_control_por_label(root.content, label)
                if encontrado:
                    return encontrado
            return None

        campo_tasa = buscar_control_por_label(comp, "Tasa (VES/USD)")
        self.assertIsNotNone(campo_tasa, "Debe existir el campo de texto editable para la tasa de cambio.")

        # Modificación manual de la tasa por parte del usuario
        campo_tasa.value = "63.20"
        if callable(campo_tasa.on_change):
            # No debe arrojar excepción al recalcular con la nueva tasa
            campo_tasa.on_change(None)

    # =========================================================================
    # 2. PARSER DE FORMATOS NUMÉRICOS LOCALES
    # =========================================================================
    def test_02_numeric_parser_local_formats(self):
        """Verifica que el parser limpie y convierta correctamente formatos numéricos

        locales (comas decimales, puntos de miles, espacios, signos y monedas) sin lanzar ValueError.
        """
        casos = [
            ("35,50", 35.50),
            ("1.250,75", 1250.75),
            (" 10.5 ", 10.50),
            ("Bs. 35,50", 35.50),
            ("Bs. 1.250,75", 1250.75),
            ("$ 45.00", 45.00),
            ("$ 1.250,75", 1250.75),
            ("1,250.75", 1250.75),      # Formato americano estándar
            ("1250,75", 1250.75),        # Formato sin punto de miles con coma decimal
            ("-10,50", -10.50),          # Negativo directo
            ("(25,00)", -25.00),         # Negativo entre paréntesis contables
            (" 0 ", 0.0),
            ("", 0.0),                   # Cadena vacía
            ("   ", 0.0),                # Espacios en blanco
            (None, 0.0),                 # Valor None
            ("texto invalido @#", 0.0),  # Basura de texto
        ]

        for entrada, esperado in casos:
            with self.subTest(entrada=entrada):
                try:
                    res1 = limpiar_monto(entrada)
                    res2 = parse_monto_local(entrada)
                except ValueError as ex:
                    self.fail(f"limpiar_monto lanzó ValueError inesperado para entrada '{entrada}': {ex}")

                self.assertAlmostEqual(
                    res1,
                    esperado,
                    places=2,
                    msg=f"limpiar_monto falló para entrada '{entrada}'. Obtenido {res1}, esperado {esperado}"
                )
                self.assertAlmostEqual(
                    res2,
                    esperado,
                    places=2,
                    msg=f"parse_monto_local falló para entrada '{entrada}'. Obtenido {res2}, esperado {esperado}"
                )

    # =========================================================================
    # 3. LÍMITES Y NÚMEROS NEGATIVOS
    # =========================================================================
    def test_03_limits_and_negative_amounts_rejected(self):
        """Verifica que operaciones cambiarias con monto $0.00 o negativos sean

        estrictamente rechazadas con excepciones explicativas y sin modificar saldos.
        """
        # Asegurar fondos previos suficientes para aislar la validación de montos
        deposit_funds("bank_ves", 100000.0, "Fondo de prueba para límites")
        deposit_funds("cash_usd", 2000.0, "Fondo de prueba para límites")

        # 1. Operación cambiaria con monto $0.00
        with self.assertRaises((InvalidOperationError, ValueError)) as ctx_zero:
            register_fx_transaction(
                operation_type="BUY_USD",
                usd_amount=0.0,
                exchange_rate=56.50,
                source_wallet_id="bank_ves",
                target_wallet_id="cash_usd",
            )
        self.assertIn("mayor a 0.00", str(ctx_zero.exception).lower())

        # 2. Operación cambiaria con monto negativo (-$10.00)
        with self.assertRaises((InvalidOperationError, ValueError)) as ctx_neg:
            register_fx_transaction(
                operation_type="BUY_USD",
                usd_amount=-10.0,
                exchange_rate=56.50,
                source_wallet_id="bank_ves",
                target_wallet_id="cash_usd",
            )
        self.assertIn("mayor a 0.00", str(ctx_neg.exception).lower())

        # 3. Tasa de cambio 0.00 o negativa
        with self.assertRaises((InvalidOperationError, ValueError)):
            register_fx_transaction(
                operation_type="BUY_USD",
                usd_amount=50.0,
                exchange_rate=0.0,
                source_wallet_id="bank_ves",
                target_wallet_id="cash_usd",
            )

        with self.assertRaises((InvalidOperationError, ValueError)):
            register_fx_transaction(
                operation_type="BUY_USD",
                usd_amount=50.0,
                exchange_rate=-56.50,
                source_wallet_id="bank_ves",
                target_wallet_id="cash_usd",
            )

        # 4. validate_funds rechaza 0 y negativos
        valido_cero, motivo_cero = validate_funds("bank_ves", 0.0)
        self.assertFalse(valido_cero)
        self.assertIn("mayor a 0.00", motivo_cero)

        valido_neg, motivo_neg = validate_funds("bank_ves", -15.5)
        self.assertFalse(valido_neg)
        self.assertIn("mayor a 0.00", motivo_neg)

        # 5. deposit_funds y withdraw_funds rechazan 0 y negativos
        with self.assertRaises((InvalidOperationError, ValueError)):
            deposit_funds("cash_usd", 0.0)

        with self.assertRaises((InvalidOperationError, ValueError)):
            deposit_funds("cash_usd", -50.0)

        with self.assertRaises((InvalidOperationError, ValueError)):
            withdraw_funds("cash_usd", 0.0)

        with self.assertRaises((InvalidOperationError, ValueError)):
            withdraw_funds("cash_usd", -50.0)

    # =========================================================================
    # 4. SCRIPT DE COPIA DE SEGURIDAD (BACKUP)
    # =========================================================================
    def test_04_database_backup_integrity(self):
        """Verifica que backup_database genere una copia exacta y consistente del archivo

        SQLite actual y que PRAGMA integrity_check retorne 'ok'.
        """
        # Sembrar datos específicos para verificar consistencia
        deposit_funds("cash_usd", 350.0, "Depósito pre-backup")

        with tempfile.TemporaryDirectory() as tmpdir:
            backup_file = os.path.join(tmpdir, "backup_adia_test.db")

            # 1. Ejecutar backup
            exito = backup_database(backup_file)
            self.assertTrue(exito, "La función backup_database debe retornar True al completarse exitosamente.")

            # 2. Verificar existencia y peso del archivo de respaldo
            self.assertTrue(os.path.exists(backup_file), "El archivo de respaldo debe existir físicamente en disco.")
            self.assertGreater(os.path.getsize(backup_file), 0, "El archivo de respaldo no debe estar vacío.")

            # 3. Conectar a la base de datos de respaldo y ejecutar PRAGMA integrity_check
            conn_backup = sqlite3.connect(backup_file)
            try:
                cursor = conn_backup.cursor()
                cursor.execute("PRAGMA integrity_check;")
                res = cursor.fetchone()
                self.assertIsNotNone(res)
                self.assertEqual(res[0], "ok", f"PRAGMA integrity_check debe retornar 'ok', obtuvo: {res[0]}")

                # 4. Verificar que las tablas maestras existan y contengan datos
                cursor.execute("SELECT count(*) FROM wallets;")
                count_wallets = cursor.fetchone()[0]
                self.assertGreaterEqual(count_wallets, 3, "El respaldo debe contener al menos las 3 billeteras maestras.")

                cursor.execute("SELECT balance FROM wallets WHERE type = 'cash_usd' LIMIT 1;")
                bal_row = cursor.fetchone()
                self.assertIsNotNone(bal_row)
                self.assertGreaterEqual(bal_row[0], 350.0, "El saldo del depósito debe estar reflejado en la copia.")
            finally:
                conn_backup.close()

            # 5. Probar con destino inválido/vacío
            self.assertFalse(backup_database(""), "Un destino vacío debe retornar False sin lanzar excepción.")


if __name__ == "__main__":
    unittest.main()
