# src/services/employee_service.py
"""Servicio de gestión de personal, operadores y administración del Código de Negocio.

Permite al Administrador (Dueño) ver el código único de vinculación, regenerarlo,
listar a los operadores vinculados, suspender o revocar accesos y añadir personal manualmente.
"""

from typing import Any
from src.core.security import generar_codigo_negocio, hash_pin
from src.core.session import SessionManager
from src.database.database import (
    obtener_negocio_por_id,
    obtener_negocio_por_codigo,
    actualizar_codigo_negocio_db,
    listar_empleados_negocio,
    obtener_empleado_por_nombre,
    obtener_empleado_por_id,
    crear_empleado_db,
    actualizar_estado_empleado_db,
    eliminar_empleado_db,
    eliminar_sesion_activa_de_empleado_db,
    obtener_resumen_turno_empleado,
)
import src.services.cloud_sync_service as cloud_sync


def obtener_info_negocio(negocio_id: int) -> dict[str, Any] | None:
    """Obtiene los datos completos de la empresa, incluyendo su código de vinculación."""
    return obtener_negocio_por_id(negocio_id)


def regenerar_codigo_vinculacion(negocio_id: int) -> tuple[bool, str]:
    """Genera y asigna un nuevo Código de Negocio único (ej. ADIA-XXXX)."""
    if not SessionManager.es_admin():
        return False, "⚠️ Solo el Administrador puede regenerar el código de negocio."

    nuevo_codigo = None
    for _ in range(10):
        cand = generar_codigo_negocio()
        if not obtener_negocio_por_codigo(cand):
            nuevo_codigo = cand
            break

    if not nuevo_codigo:
        nuevo_codigo = generar_codigo_negocio(longitud_aleatoria=5)

    exito = actualizar_codigo_negocio_db(negocio_id, nuevo_codigo)
    if exito:
        # Sincronizar en sesión activa en memoria
        s = SessionManager.obtener_sesion()
        if s and s.get("negocio_id") == negocio_id:
            s["codigo_negocio"] = nuevo_codigo
            SessionManager.guardar_sesion(s)
        return True, nuevo_codigo
    return False, "⚠️ No se pudo actualizar el código en la base de datos."


def listar_empleados(negocio_id: int) -> list[dict[str, Any]]:
    """Retorna la lista de empleados u operadores registrados para el negocio."""
    return listar_empleados_negocio(negocio_id)


def crear_empleado_manual(
    negocio_id: int, nombre: str, pin: str
) -> tuple[bool, str, dict[str, Any] | None]:
    """Permite al Dueño pre-registrar un empleado con su PIN numérico de 4 dígitos."""
    if not SessionManager.es_admin():
        return False, "⚠️ Solo el Administrador puede agregar operadores manualmente.", None

    nombre_limpio = str(nombre).strip()
    pin_limpio = str(pin).strip()

    if len(nombre_limpio) < 2:
        return False, "⚠️ El nombre del operador debe tener al menos 2 caracteres.", None

    if not pin_limpio.isdigit() or len(pin_limpio) != 4:
        return False, "⚠️ El PIN debe constar exactamente de 4 dígitos numéricos.", None

    if obtener_empleado_por_nombre(negocio_id, nombre_limpio):
        return False, "⚠️ Ya existe un operador con ese nombre en este negocio.", None

    pin_h = hash_pin(pin_limpio)
    emp_id = crear_empleado_db(negocio_id, nombre_limpio, pin_h)
    if emp_id:
        # Sincronizar operador con la nube para que esté disponible en otros teléfonos
        try:
            info_n = obtener_negocio_por_id(negocio_id)
            cod = info_n.get("codigo_vinculacion") if info_n else SessionManager.obtener_codigo_negocio()
            if cod:
                cloud_sync.sincronizar_empleado_cloud(cod, {
                    "nombre": nombre_limpio,
                    "pin_hash": pin_h,
                    "rol": "EMPLEADO",
                    "activo": True,
                })
        except Exception as e_s:
            print(f"⚠️ Aviso al sincronizar empleado a la nube: {e_s}")

        return True, f"✓ Operador '{nombre_limpio}' registrado con éxito.", {
            "id": emp_id,
            "nombre": nombre_limpio,
            "rol": "EMPLEADO",
            "activo": 1,
        }
    return False, "⚠️ Error al guardar el operador en la base de datos.", None


def toggle_estado_empleado(empleado_id: int, activo_actual: bool) -> tuple[bool, str]:
    """Suspende o reactiva a un operador. Si se suspende, cierra de inmediato cualquier sesión activa."""
    if not SessionManager.es_admin():
        return False, "⚠️ Solo el Administrador puede cambiar el estado de los operadores."

    nuevo_estado = not activo_actual
    emp_info = obtener_empleado_por_id(empleado_id)
    exito = actualizar_estado_empleado_db(empleado_id, nuevo_estado)
    if exito:
        if not nuevo_estado:
            # 1. Eliminar sesión activa de este empleado en SQLite
            eliminar_sesion_activa_de_empleado_db(empleado_id)
            # 2. Si la sesión en memoria local pertenecía a este operador, cerrarla
            s = SessionManager.obtener_sesion()
            if s and s.get("tipo_usuario") == "EMPLEADO" and s.get("usuario_id") == empleado_id:
                SessionManager.cerrar_sesion()

        # Replicar cambio de estado en la nube para expulsar de inmediato al operador en su teléfono
        try:
            if emp_info:
                info_n = obtener_negocio_por_id(emp_info["negocio_id"])
                cod = info_n.get("codigo_vinculacion") if info_n else SessionManager.obtener_codigo_negocio()
                if cod:
                    cloud_sync.cambiar_estado_empleado_cloud(cod, emp_info["nombre"], nuevo_estado)
        except Exception as e_s:
            print(f"⚠️ Aviso al cambiar estado en la nube: {e_s}")

        msg = "✓ Operador reactivado exitosamente." if nuevo_estado else "⚠️ Operador suspendido. Acceso revocado de inmediato."
        return True, msg
    return False, "⚠️ No se pudo actualizar el estado del operador."


def eliminar_empleado(empleado_id: int) -> tuple[bool, str]:
    """Elimina permanentemente el registro de un empleado y purga sus sesiones."""
    if not SessionManager.es_admin():
        return False, "⚠️ Solo el Administrador puede eliminar operadores."

    emp_info = obtener_empleado_por_id(empleado_id)
    eliminar_sesion_activa_de_empleado_db(empleado_id)
    exito = eliminar_empleado_db(empleado_id)
    if exito:
        s = SessionManager.obtener_sesion()
        if s and s.get("tipo_usuario") == "EMPLEADO" and s.get("usuario_id") == empleado_id:
            SessionManager.cerrar_sesion()

        # Eliminar también de la nube
        try:
            if emp_info:
                info_n = obtener_negocio_por_id(emp_info["negocio_id"])
                cod = info_n.get("codigo_vinculacion") if info_n else SessionManager.obtener_codigo_negocio()
                if cod:
                    cloud_sync.eliminar_empleado_cloud(cod, emp_info["nombre"])
        except Exception:
            pass

        return True, "✓ Operador eliminado del sistema."
    return False, "⚠️ Error al eliminar operador de la base de datos."


def consultar_resumen_turno(empleado_id: int, fecha: str | None = None) -> dict[str, Any]:
    """Obtiene las métricas de comprobantes y montos procesados por el operador en su turno."""
    return obtener_resumen_turno_empleado(empleado_id, fecha)
