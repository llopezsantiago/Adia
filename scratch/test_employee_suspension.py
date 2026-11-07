"""
Test de verificación integral del ciclo de vida de suspensión de empleados
"""
import sys
import os

sys.path.insert(0, os.path.abspath("."))

from src.database.database import (
    inicializar_bd,
    obtener_conexion_bd,
    crear_negocio_db,
    crear_usuario_admin_db,
    crear_empleado_db,
    obtener_empleado_por_id,
    obtener_sesion_activa_db,
)
from src.core.security import hash_password, hash_pin
from src.core.session import SessionManager
from src.services.auth_service import vincular_o_login_empleado, validar_pin_desbloqueo
from src.services.employee_service import toggle_estado_empleado, eliminar_empleado

def test_suspension_flujo_completo():
    print("--- INICIANDO TEST DE SUSPENSIÓN DE EMPLEADOS ---")
    inicializar_bd()

    # 1. Crear entorno de prueba aislado
    conn = obtener_conexion_bd()
    cursor = conn.cursor()
    cursor.execute("SELECT id, codigo_vinculacion FROM negocios LIMIT 1")
    row = cursor.fetchone()
    if not row:
        negocio_id = crear_negocio_db("Comercio Test", "J-99999999-9", "ADIA-TEST")
        cod_negocio = "ADIA-TEST"
    else:
        negocio_id = row[0]
        cod_negocio = row[1]
    conn.close()

    # Limpiar sesiones previas
    SessionManager.cerrar_sesion()

    # 2. Registrar empleado de prueba
    pin_prueba = "4567"
    pin_h = hash_pin(pin_prueba)
    emp_nombre = "Carlos Rodriguez"
    
    # Asegurar que no existe previamente
    conn = obtener_conexion_bd()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM empleados WHERE nombre = ? AND negocio_id = ?", (emp_nombre, negocio_id))
    conn.commit()
    conn.close()

    emp_id = crear_empleado_db(negocio_id, emp_nombre, pin_h)
    assert emp_id is not None
    print(f"1. Operador '{emp_nombre}' creado con ID={emp_id}.")

    # 3. Iniciar sesión como empleado
    ok, msg, sesion = vincular_o_login_empleado(cod_negocio, emp_nombre, pin_prueba)
    assert ok is True, f"Fallo al iniciar sesión: {msg}"
    assert SessionManager.esta_autenticado() is True
    assert SessionManager.es_empleado() is True
    assert SessionManager.validar_sesion_vigente() is True
    print("2. Operador inició sesión exitosamente. Sesión vigente en memoria y DB: OK.")

    # 4. Simular que el Dueño suspende al empleado
    # Establecer temporalmente rol ADMIN para autorizar la acción
    sesion_admin = {"tipo_usuario": "ADMIN", "rol": "ADMIN", "usuario_id": 999, "negocio_id": negocio_id}
    SessionManager.guardar_sesion(sesion_admin)

    ok_susp, msg_susp = toggle_estado_empleado(emp_id, activo_actual=True)
    assert ok_susp is True, f"Fallo al suspender: {msg_susp}"
    print(f"3. Administrador suspendió al operador: {msg_susp}")

    # Verificar en DB que activo = 0
    emp_db = obtener_empleado_por_id(emp_id)
    assert emp_db["activo"] == 0, f"El estado en BD debería ser 0 pero es {emp_db['activo']}"
    print("   -> Estado en BD confirmado: activo = 0.")

    # 5. Comprobar que sesion_activa del empleado fue purgada
    ses_db = obtener_sesion_activa_db()
    if ses_db and ses_db.get("tipo_usuario") == "EMPLEADO":
        assert ses_db.get("usuario_id") != emp_id, "La sesión en SQLite aún persiste para el empleado suspendido!"
    print("   -> Sesión en SQLite de empleado suspendido: purgada.")

    # 6. Simular la app del empleado que tenía la sesión activa cargada
    sesion_empleado_restaurada = {
        "token_sesion": sesion["token_sesion"],
        "tipo_usuario": "EMPLEADO",
        "usuario_id": emp_id,
        "negocio_id": negocio_id,
        "nombre_usuario": emp_nombre,
        "rol": "EMPLEADO",
    }
    SessionManager.guardar_sesion(sesion_empleado_restaurada)
    assert SessionManager.esta_autenticado() is True

    # Comprobar que validar_sesion_vigente detecta la suspensión y purga la sesión
    es_valida = SessionManager.validar_sesion_vigente()
    assert es_valida is False, "validar_sesion_vigente() debió retornar False para el operador suspendido"
    assert SessionManager.esta_autenticado() is False, "La sesión en memoria debió ser eliminada automáticamente"
    print("4. Vigilante de sesión detectó la suspensión y cerró la sesión de la app: OK.")

    # 7. Intentar iniciar sesión como empleado suspendido (Con nombre exacto)
    ok_relogin, msg_relogin, _ = vincular_o_login_empleado(cod_negocio, emp_nombre, pin_prueba)
    assert ok_relogin is False, "El operador suspendido no debería poder iniciar sesión!"
    assert "suspendido" in msg_relogin.lower(), f"Mensaje inesperado: {msg_relogin}"
    print(f"5. Intento de login exacto rechazado correctamente: {msg_relogin}")

    # 8. Intentar iniciar sesión con variación de nombre (ej: sólo primer nombre 'Carlos' o sin acento)
    ok_alias, msg_alias, _ = vincular_o_login_empleado(cod_negocio, "carlos", pin_prueba)
    assert ok_alias is False, "El operador suspendido pudo evadir la suspensión con alias!"
    assert "suspendido" in msg_alias.lower(), f"Mensaje inesperado con alias: {msg_alias}"
    print(f"6. Intento de evasión con alias/primer nombre rechazado correctamente: {msg_alias}")

    # 9. Intentar desbloqueo por PIN en App Lock
    SessionManager.guardar_sesion(sesion_empleado_restaurada)
    ok_pin, msg_pin = validar_pin_desbloqueo(pin_prueba)
    assert ok_pin is False, "Desbloqueo por PIN debió ser rechazado para operador suspendido!"
    assert SessionManager.esta_autenticado() is False, "Sesión debió cerrarse tras intento de desbloqueo"
    print(f"7. Desbloqueo por PIN en pantalla de bloqueo rechazado y expulsado: {msg_pin}")

    # 10. Reactivar al operador
    SessionManager.guardar_sesion(sesion_admin)
    ok_react, msg_react = toggle_estado_empleado(emp_id, activo_actual=False)
    assert ok_react is True
    emp_db_react = obtener_empleado_por_id(emp_id)
    assert emp_db_react["activo"] == 1
    print(f"8. Administrador reactivó al operador: {msg_react}")

    # Comprobar que ahora sí puede iniciar sesión
    SessionManager.cerrar_sesion()
    ok_login_react, _, _ = vincular_o_login_empleado(cod_negocio, emp_nombre, pin_prueba)
    assert ok_login_react is True, "El operador reactivado debió poder iniciar sesión!"
    assert SessionManager.validar_sesion_vigente() is True
    print("9. Operador reactivado inició sesión con normalidad: OK.")

    # 11. Eliminar operador como Administrador y verificar limpieza
    SessionManager.guardar_sesion(sesion_admin)
    ok_del, msg_del = eliminar_empleado(emp_id)
    assert ok_del is True, f"Fallo al eliminar: {msg_del}"
    assert obtener_empleado_por_id(emp_id) is None
    print("10. Operador de prueba eliminado y limpiado con éxito.")

    print("\n¡TODAS LAS PRUEBAS DE SUSPENSIÓN PASARON SATISFACTORIAMENTE!")

if __name__ == "__main__":
    test_suspension_flujo_completo()
