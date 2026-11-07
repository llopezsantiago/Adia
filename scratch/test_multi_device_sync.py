"""
Test de verificación del flujo Multi-Dispositivo (iPhone Dueño <-> Android Operador)
"""
import sys
import os

sys.path.insert(0, os.path.abspath("."))

from src.database.database import (
    inicializar_bd,
    obtener_conexion_bd,
    crear_negocio_db,
    obtener_negocio_por_codigo,
    obtener_empleado_por_nombre,
    obtener_empleado_por_id,
    actualizar_estado_empleado_db,
)
from src.core.security import hash_pin
from src.core.session import SessionManager
from src.services.auth_service import vincular_o_login_empleado
from src.services.employee_service import crear_empleado_manual, toggle_estado_empleado
import src.services.cloud_sync_service as cloud_sync

def test_multi_dispositivo_simulado():
    print("=== INICIANDO TEST MULTI-DISPOSITIVO (DOS TELÉFONOS DISTINTOS) ===")
    inicializar_bd()

    # Limpiar cualquier dato previo del test
    conn = obtener_conexion_bd()
    c = conn.cursor()
    c.execute("DELETE FROM empleados WHERE nombre = 'V30330479'")
    c.execute("DELETE FROM negocios WHERE codigo_vinculacion = 'ADIA-RLVW'")
    c.execute("DELETE FROM sesion_activa")
    conn.commit()
    conn.close()
    SessionManager.cerrar_sesion()

    # --- SIMULACIÓN DE NUBE (Mock en memoria para verificar lógica cliente-servidor) ---
    almacen_cloud_negocios = {}
    almacen_cloud_empleados = {}
    almacen_cloud_transacciones = {}

    def mock_sincronizar_negocio(datos):
        cod = datos["codigo_vinculacion"].strip().upper()
        almacen_cloud_negocios[cod] = dict(datos)
        return True

    def mock_buscar_negocio(cod):
        return almacen_cloud_negocios.get(cod.strip().upper())

    def mock_sincronizar_empleado(cod, emp):
        cod = cod.strip().upper()
        if cod not in almacen_cloud_empleados:
            almacen_cloud_empleados[cod] = []
        # Reemplazar o insertar
        almacen_cloud_empleados[cod] = [e for e in almacen_cloud_empleados[cod] if e["nombre"].lower() != emp["nombre"].lower()]
        almacen_cloud_empleados[cod].append(dict(emp))
        return True

    def mock_obtener_empleados(cod):
        return almacen_cloud_empleados.get(cod.strip().upper(), [])

    def mock_cambiar_estado(cod, nom, act):
        cod = cod.strip().upper()
        for e in almacen_cloud_empleados.get(cod, []):
            if e["nombre"].lower() == nom.lower():
                e["activo"] = act
                return True
        return False

    def mock_verificar_estado(cod, nom):
        cod = cod.strip().upper()
        for e in almacen_cloud_empleados.get(cod, []):
            if e["nombre"].lower() == nom.lower():
                return bool(e["activo"])
        return None

    def mock_sincronizar_transaccion(t):
        cod = t.get("codigo_negocio", "").strip().upper()
        if cod not in almacen_cloud_transacciones:
            almacen_cloud_transacciones[cod] = []
        almacen_cloud_transacciones[cod].append(dict(t))
        return True

    def mock_obtener_transacciones(cod, limite=300):
        return almacen_cloud_transacciones.get(cod.strip().upper(), [])

    # Inyectar mocks en cloud_sync
    cloud_sync.sincronizar_negocio_cloud = mock_sincronizar_negocio
    cloud_sync.buscar_negocio_cloud = mock_buscar_negocio
    cloud_sync.sincronizar_empleado_cloud = mock_sincronizar_empleado
    cloud_sync.obtener_empleados_cloud = mock_obtener_empleados
    cloud_sync.cambiar_estado_empleado_cloud = mock_cambiar_estado
    cloud_sync.verificar_estado_empleado_cloud = mock_verificar_estado
    cloud_sync.sincronizar_transaccion_cloud = mock_sincronizar_transaccion
    cloud_sync.obtener_transacciones_cloud = mock_obtener_transacciones

    # =========================================================================
    # PASO 1: TELÉFONO 1 (iPhone de Dueño) crea Negocio y Operador
    # =========================================================================
    print("\n--- PASO 1: TELÉFONO 1 (iPhone Dueño) ---")
    codigo_negocio = "ADIA-RLVW"
    nombre_empresa = "Inversiones Elástica S"
    nombre_operador = "V30330479"
    pin_operador = "1234"

    # En el iPhone se registra el negocio en su SQLite y se sube a la nube
    negocio_id_1 = crear_negocio_db(nombre_empresa, "J-55555555-5", codigo_negocio)
    assert negocio_id_1 is not None
    cloud_sync.sincronizar_negocio_cloud({
        "codigo_vinculacion": codigo_negocio,
        "nombre_comercio": nombre_empresa,
        "rif": "J-55555555-5",
    })
    print(f"✓ iPhone registró empresa '{nombre_empresa}' con código '{codigo_negocio}'.")

    # Dueño crea el operador en el iPhone
    SessionManager.guardar_sesion({"rol": "ADMIN", "negocio_id": negocio_id_1, "codigo_negocio": codigo_negocio})
    ok_emp, msg_emp, _ = crear_empleado_manual(negocio_id_1, nombre_operador, pin_operador)
    assert ok_emp is True
    print(f"✓ iPhone agregó operador '{nombre_operador}' con PIN '{pin_operador}'.")
    assert codigo_negocio in almacen_cloud_negocios
    assert len(almacen_cloud_empleados[codigo_negocio]) == 1

    # =========================================================================
    # PASO 2: TELÉFONO 2 (Android Operador) - Base de datos local aislada
    # =========================================================================
    print("\n--- PASO 2: TELÉFONO 2 (Android Operador) ---")
    # Para simular que el teléfono 2 tiene una base de datos SQLite aislada donde
    # 'ADIA-RLVW' NO EXISTÍA previamente, borramos el registro local de SQLite:
    conn = obtener_conexion_bd()
    c = conn.cursor()
    c.execute("DELETE FROM empleados WHERE nombre = ?", (nombre_operador,))
    c.execute("DELETE FROM negocios WHERE codigo_vinculacion = ?", (codigo_negocio,))
    c.execute("DELETE FROM sesion_activa")
    conn.commit()
    conn.close()
    SessionManager.cerrar_sesion()

    # Comprobar que en el teléfono 2 la BD local NO tiene el negocio ni el operador
    assert obtener_negocio_por_codigo(codigo_negocio) is None
    print("✓ Simulado Teléfono 2 con BD local vacía (sin negocio ni operador).")

    # Operador intenta iniciar sesión en Teléfono 2 ingresando ADIA-RLVW, V30330479, 1234
    ok_login, msg_login, sesion_op = vincular_o_login_empleado(codigo_negocio, nombre_operador, pin_operador)
    assert ok_login is True, f"Fallo al sincronizar e iniciar sesión: {msg_login}"
    print(f"✓ Teléfono 2 resolvió desde la nube e inició turno con éxito: {msg_login}")

    # Verificar que el Teléfono 2 ahora tiene la empresa y el operador en su SQLite local
    neg_local_2 = obtener_negocio_por_codigo(codigo_negocio)
    assert neg_local_2 is not None
    assert neg_local_2["nombre_comercio"] == nombre_empresa
    emp_local_2 = obtener_empleado_por_nombre(neg_local_2["id"], nombre_operador)
    assert emp_local_2 is not None
    print("✓ Teléfono 2 replicó la empresa y el operador en su caché local.")

    # =========================================================================
    # PASO 3: TELÉFONO 1 (iPhone Dueño) SUSPENDE al operador V30330479
    # =========================================================================
    print("\n--- PASO 3: TELÉFONO 1 SUSPENDE AL OPERADOR EN LA NUBE ---")
    cloud_sync.cambiar_estado_empleado_cloud(codigo_negocio, nombre_operador, False)
    assert almacen_cloud_empleados[codigo_negocio][0]["activo"] is False
    print("✓ iPhone marcó al operador 'V30330479' como SUSPENDIDO en la nube.")

    # =========================================================================
    # PASO 4: TELÉFONO 2 (Android Operador) detecta la suspensión en tiempo real
    # =========================================================================
    print("\n--- PASO 4: TELÉFONO 2 DETECTA SUSPENSIÓN Y EXPULSA LA SESIÓN ---")
    # Restaurar la sesión del operador en Teléfono 2
    SessionManager.guardar_sesion(sesion_op)
    assert SessionManager.esta_autenticado() is True

    # El vigilante de Teléfono 2 valida la sesión
    es_valida = SessionManager.validar_sesion_vigente()
    assert es_valida is False, "validar_sesion_vigente() debió detectar la suspensión remota y retornar False"
    assert SessionManager.esta_autenticado() is False, "La sesión activa en Teléfono 2 debió ser purgada"
    print("✓ Vigilante en Teléfono 2 detectó suspensión en la nube y cerró la sesión.")

    # =========================================================================
    # PASO 5: TELÉFONO 2 intenta volver a iniciar sesión
    # =========================================================================
    print("\n--- PASO 5: TELÉFONO 2 INTENTA RE-LOGIN COMO OPERADOR SUSPENDIDO ---")
    ok_reintent, msg_reintent, _ = vincular_o_login_empleado(codigo_negocio, nombre_operador, pin_operador)
    assert ok_reintent is False, "El operador suspendido no debió poder entrar"
    assert "suspendido" in msg_reintent.lower()
    print(f"✓ Re-login rechazado con advertencia de suspensión: {msg_reintent}")

    # =========================================================================
    # PASO 6: REACTIVACIÓN Y REGISTRO DE TRANSACCIÓN POR OPERADOR
    # =========================================================================
    print("\n--- PASO 6: TELÉFONO 1 REACTIVA AL OPERADOR Y ÉSTE REGISTRA VENTA ---")
    cloud_sync.cambiar_estado_empleado_cloud(codigo_negocio, nombre_operador, True)
    ok_relogin, _, sesion_activa_op = vincular_o_login_empleado(codigo_negocio, nombre_operador, pin_operador)
    assert ok_relogin is True
    SessionManager.guardar_sesion(sesion_activa_op)

    # Operador guarda una venta en Teléfono 2
    from src.database.database import (
        guardar_transaccion,
        obtener_transacciones_turno,
        obtener_resumen_turno_empleado,
        obtener_todas_las_transacciones,
        sincronizar_transacciones_remotas_a_local,
    )
    ok_tx, msg_tx = guardar_transaccion({
        "fecha": "2026-11-07",
        "referencia": "REF-998877",
        "monto_bs": 1500.50,
        "monto_usd": 27.28,
        "banco": "Banco de Venezuela",
        "tipo": "Ingreso",
        "categoria": "Ventas / Facturación",
        "negocio_id": neg_local_2["id"],
        "creado_por_id": emp_local_2["id"],
        "creado_por_rol": "EMPLEADO",
        "codigo_negocio": codigo_negocio,
    })
    assert ok_tx is True
    print(f"✓ Operador registró comprobante en Teléfono 2: {msg_tx}")

    # Verificar que el operador solo ve sus propios movimientos de turno
    tx_turno = obtener_transacciones_turno(emp_local_2["id"], negocio_id=neg_local_2["id"])
    assert len(tx_turno) == 1
    assert tx_turno[0]["referencia"] == "REF-998877"
    resumen_op = obtener_resumen_turno_empleado(emp_local_2["id"], negocio_id=neg_local_2["id"])
    assert resumen_op["total_comprobantes"] == 1
    assert abs(resumen_op["total_bs"] - 1500.50) < 0.01
    print("✓ Teléfono 2: 'Mi Turno' muestra exclusivamente sus propios comprobantes aislados del Dueño.")

    # Verificar que la transacción se subió a la nube
    assert codigo_negocio in almacen_cloud_transacciones
    assert len(almacen_cloud_transacciones[codigo_negocio]) == 1
    print("✓ Transacción se subió exitosamente a la nube.")

    # =========================================================================
    # PASO 7: TELÉFONO 1 (Dueño) sincroniza y visualiza la venta del empleado
    # =========================================================================
    print("\n--- PASO 7: TELÉFONO 1 (Dueño) SINCRONIZA Y VISUALIZA LA VENTA ---")
    SessionManager.cerrar_sesion()
    # Simular que en Teléfono 1 (Dueño) la transacción del empleado aún no estaba en su SQLite
    conn = obtener_conexion_bd()
    c = conn.cursor()
    c.execute("DELETE FROM transacciones WHERE referencia = 'REF-998877'")
    conn.commit()
    conn.close()

    # El Dueño en Teléfono 1 entra a su pantalla de Movimientos
    SessionManager.guardar_sesion({"rol": "ADMIN", "negocio_id": neg_local_2["id"], "codigo_negocio": codigo_negocio})
    nuevas_descargadas = sincronizar_transacciones_remotas_a_local(neg_local_2["id"], codigo_negocio)
    assert nuevas_descargadas == 1
    print(f"✓ Teléfono 1 (Dueño) sincronizó {nuevas_descargadas} transacción(es) desde la nube.")

    txs_dueno = obtener_todas_las_transacciones(neg_local_2["id"])
    refs_dueno = [t["referencia"] for t in txs_dueno]
    assert "REF-998877" in refs_dueno
    print("✓ Teléfono 1 (Dueño) ahora ve la venta registrada por el cajero en tiempo real.")

    print("\n🎉 ¡TODAS LAS PRUEBAS DE SINCRONIZACIÓN MULTI-DISPOSITIVO PASARON CON ÉXITO! 🎉")

if __name__ == "__main__":
    test_multi_dispositivo_simulado()
