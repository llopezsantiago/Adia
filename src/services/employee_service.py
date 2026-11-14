# src/services/employee_service.py
"""Servicio de gestión de personal, operadores y administración del Código de Negocio.

Permite al Administrador (Dueño) ver el código único de vinculación, regenerarlo,
listar a los operadores vinculados, suspender o revocar accesos y añadir personal manualmente.
"""

import threading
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
    actualizar_pin_empleado_db,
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

        # Republicar el negocio y sus operadores activos bajo el nuevo código en segundo plano
        def _republicar_bajo_nuevo_codigo():
            try:
                info_n = obtener_negocio_por_id(negocio_id)
                if info_n:
                    cloud_sync.sincronizar_negocio_cloud({
                        "codigo_vinculacion": nuevo_codigo,
                        "nombre_comercio": info_n.get("nombre_comercio", "Negocio"),
                        "rif": info_n.get("rif", ""),
                        "direccion": info_n.get("direccion", ""),
                        "telefono": info_n.get("telefono", ""),
                    })
                locales = listar_empleados_negocio(negocio_id)
                for loc in locales:
                    emp_full = obtener_empleado_por_id(loc["id"])
                    if emp_full:
                        cloud_sync.sincronizar_empleado_cloud(nuevo_codigo, {
                            "nombre": emp_full["nombre"],
                            "pin_hash": emp_full.get("pin_hash", ""),
                            "rol": emp_full.get("rol", "EMPLEADO"),
                            "activo": bool(emp_full.get("activo", 1)),
                        })
            except Exception as e_rep:
                print(f"⚠️ Aviso al republicar bajo nuevo código: {e_rep}")

        threading.Thread(target=_republicar_bajo_nuevo_codigo, daemon=True).start()
        return True, nuevo_codigo
    return False, "⚠️ No se pudo actualizar el código en la base de datos."


def listar_empleados(negocio_id: int) -> list[dict[str, Any]]:
    """Retorna la lista de empleados u operadores registrados para el negocio."""
    return listar_empleados_negocio(negocio_id)


def sincronizar_empleados_remotos_a_local(
    negocio_id: int, codigo_negocio: str | None = None
) -> int:
    """Descarga los operadores vinculados en la nube (Supabase / Servidor PC) y los fusiona en SQLite local.
    Retorna la cantidad de operadores nuevos o actualizados localmente.
    """
    cod = str(codigo_negocio or "").strip().upper()
    if not cod and negocio_id:
        info_n = obtener_negocio_por_id(negocio_id)
        if info_n:
            cod = str(info_n.get("codigo_vinculacion") or "").strip().upper()
    if not cod:
        cod = SessionManager.obtener_codigo_negocio().strip().upper()
    if not cod:
        return 0

    cambios = 0
    try:
        ops_cloud = cloud_sync.obtener_empleados_cloud(cod)
        nombres_remotos = set()
        for op_c in ops_cloud or []:
            nom_c = str(op_c.get("nombre") or op_c.get("nombre_empleado") or "").strip()
            pin_h_c = str(op_c.get("pin_hash", "")).strip()
            act_c = bool(op_c.get("activo", True))
            if not nom_c:
                continue
            nombres_remotos.add(nom_c.lower())
            existente = obtener_empleado_por_nombre(negocio_id, nom_c)
            if not existente:
                nuevo_id = crear_empleado_db(negocio_id, nom_c, pin_h_c or hash_pin("0000"))
                if nuevo_id:
                    if not act_c:
                        actualizar_estado_empleado_db(nuevo_id, False)
                    cambios += 1
            else:
                if bool(existente.get("activo", 1)) != act_c:
                    actualizar_estado_empleado_db(existente["id"], act_c)
                    cambios += 1
                if pin_h_c and existente.get("pin_hash") != pin_h_c:
                    actualizar_pin_empleado_db(existente["id"], pin_h_c)
                    cambios += 1

        # Publicar en la nube cualquier operador local que aún no esté arriba
        locales = listar_empleados_negocio(negocio_id)
        for loc in locales:
            nom_l = str(loc.get("nombre", "")).strip()
            if nom_l and nom_l.lower() not in nombres_remotos:
                emp_full = obtener_empleado_por_id(loc["id"])
                if emp_full:
                    cloud_sync.sincronizar_empleado_cloud(cod, {
                        "nombre": nom_l,
                        "pin_hash": emp_full.get("pin_hash", ""),
                        "rol": emp_full.get("rol", "EMPLEADO"),
                        "activo": bool(emp_full.get("activo", 1)),
                    })
    except Exception as e_sync:
        print(f"⚠️ Aviso al sincronizar operadores remotos: {e_sync}")

    return cambios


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
        # Sincronizar operador con la nube en segundo plano para no bloquear el hilo UI
        def _sync_nuevo_emp():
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

        threading.Thread(target=_sync_nuevo_emp, daemon=True).start()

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

    emp_info = obtener_empleado_por_id(empleado_id)
    if not emp_info:
        return False, "⚠️ Operador no encontrado."

    neg_sesion = SessionManager.obtener_negocio_id()
    if neg_sesion and emp_info.get("negocio_id") != neg_sesion:
        return False, "⚠️ No tienes permisos para modificar un operador de otra empresa."

    nuevo_estado = not activo_actual
    exito = actualizar_estado_empleado_db(empleado_id, nuevo_estado)
    if exito:
        if not nuevo_estado:
            # Si la sesión en memoria local pertenecía a este operador, cerrarla
            s = SessionManager.obtener_sesion()
            if s and s.get("tipo_usuario") == "EMPLEADO" and s.get("usuario_id") == empleado_id:
                SessionManager.cerrar_sesion()

        # Replicar cambio de estado en la nube en segundo plano para expulsar al operador en su teléfono
        def _sync_estado_emp():
            try:
                info_n = obtener_negocio_por_id(emp_info["negocio_id"])
                cod = info_n.get("codigo_vinculacion") if info_n else SessionManager.obtener_codigo_negocio()
                if cod:
                    cloud_sync.cambiar_estado_empleado_cloud(cod, emp_info["nombre"], nuevo_estado)
            except Exception as e_s:
                print(f"⚠️ Aviso al cambiar estado en la nube: {e_s}")

        threading.Thread(target=_sync_estado_emp, daemon=True).start()

        msg = "✓ Operador reactivado exitosamente." if nuevo_estado else "⚠️ Operador suspendido. Acceso revocado de inmediato."
        return True, msg
    return False, "⚠️ No se pudo actualizar el estado del operador."


def eliminar_empleado(empleado_id: int) -> tuple[bool, str]:
    """Elimina permanentemente el registro de un empleado y purga sus sesiones."""
    if not SessionManager.es_admin():
        return False, "⚠️ Solo el Administrador puede eliminar operadores."

    emp_info = obtener_empleado_por_id(empleado_id)
    if not emp_info:
        return False, "⚠️ Operador no encontrado."

    neg_sesion = SessionManager.obtener_negocio_id()
    if neg_sesion and emp_info.get("negocio_id") != neg_sesion:
        return False, "⚠️ No tienes permisos para eliminar un operador de otra empresa."

    eliminar_sesion_activa_de_empleado_db(empleado_id)
    exito = eliminar_empleado_db(empleado_id)
    if exito:
        s = SessionManager.obtener_sesion()
        if s and s.get("tipo_usuario") == "EMPLEADO" and s.get("usuario_id") == empleado_id:
            SessionManager.cerrar_sesion()

        # Eliminar también de la nube en segundo plano
        def _sync_del_emp():
            try:
                info_n = obtener_negocio_por_id(emp_info["negocio_id"])
                cod = info_n.get("codigo_vinculacion") if info_n else SessionManager.obtener_codigo_negocio()
                if cod:
                    cloud_sync.eliminar_empleado_cloud(cod, emp_info["nombre"])
            except Exception:
                pass

        threading.Thread(target=_sync_del_emp, daemon=True).start()

        return True, "✓ Operador eliminado del sistema."
    return False, "⚠️ Error al eliminar operador de la base de datos."


def consultar_resumen_turno(empleado_id: int, fecha: str | None = None) -> dict[str, Any]:
    """Obtiene las métricas de comprobantes y montos procesados por el operador en su turno."""
    return obtener_resumen_turno_empleado(empleado_id, fecha)
