# src/services/auth_service.py
"""Servicio central de Autenticación, Registro y Sesiones para Adia Mobile.

Controla los flujos de Dueño de Negocio (Email + Contraseña) y Empleado/Operador (Código de Negocio + PIN).
"""

from datetime import datetime
import re
from typing import Any
from src.core.security import (
    hash_password,
    verify_password,
    hash_pin,
    verify_pin,
    generar_codigo_negocio,
    generar_token_sesion,
    normalizar_texto,
)
from src.core.session import SessionManager
from src.database.database import (
    crear_negocio_db,
    obtener_negocio_por_codigo,
    obtener_negocio_por_id,
    crear_usuario_admin_db,
    obtener_admin_por_email,
    obtener_admin_por_id,
    actualizar_password_admin_db,
    crear_empleado_db,
    obtener_empleado_por_nombre,
    listar_empleados_negocio,
    actualizar_ultimo_acceso_admin_db,
    actualizar_ultimo_acceso_empleado_db,
    obtener_empleado_por_id,
    actualizar_pin_empleado_db,
    guardar_configuracion,
    obtener_configuracion,
    actualizar_estado_empleado_db,
)
import src.services.cloud_sync_service as cloud_sync


def validar_email(email: str) -> bool:
    """Valida sintaxis básica de correo electrónico."""
    patron = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    return bool(re.match(patron, str(email).strip().lower()))


def validar_pin(pin: str) -> bool:
    """Valida que el PIN sea estrictamente de 4 dígitos numéricos."""
    s = str(pin).strip()
    return s.isdigit() and len(s) == 4


def registrar_dueno(
    nombre_comercio: str,
    rif: str,
    nombre_dueno: str,
    email: str,
    password: str,
    direccion: str = "",
    telefono: str = "",
) -> tuple[bool, str, dict[str, Any] | None]:
    """Registra una nueva empresa y a su Dueño (Admin), iniciando sesión automáticamente."""
    nombre_c = str(nombre_comercio).strip()
    rif_limpio = str(rif).strip().upper()
    nombre_d = str(nombre_dueno).strip()
    email_limpio = str(email).strip().lower()
    pass_limpia = str(password).strip()

    if len(nombre_c) < 3:
        return False, "⚠️ El nombre del negocio debe tener al menos 3 caracteres.", None

    if len(rif_limpio) < 5:
        return False, "⚠️ Ingrese un RIF o documento fiscal válido (ej: J-12345678-0).", None

    if len(nombre_d) < 2:
        return False, "⚠️ Ingrese el nombre del titular o responsable.", None

    if not validar_email(email_limpio):
        return False, "⚠️ Ingrese un formato de correo electrónico válido.", None

    if len(pass_limpia) < 6:
        return False, "⚠️ La contraseña maestra debe tener al menos 6 caracteres.", None

    # Verificar si el correo ya existe
    if obtener_admin_por_email(email_limpio):
        return False, "⚠️ Este correo electrónico ya está registrado.", None

    # Generar código de vinculación único que no colisione
    codigo_negocio = None
    for _ in range(10):
        c_cand = generar_codigo_negocio()
        if not obtener_negocio_por_codigo(c_cand):
            codigo_negocio = c_cand
            break

    if not codigo_negocio:
        codigo_negocio = generar_codigo_negocio(longitud_aleatoria=5)

    # 1. Crear Negocio en BD
    negocio_id = crear_negocio_db(
        nombre_comercio=nombre_c,
        rif=rif_limpio,
        codigo_vinculacion=codigo_negocio,
        direccion=direccion.strip(),
        telefono=telefono.strip(),
    )
    if not negocio_id:
        return False, "⚠️ Error al registrar el negocio en la base de datos (RIF posiblemente duplicado).", None

    # 2. Hashear contraseña y crear usuario Admin
    pwd_hash = hash_password(pass_limpia)
    admin_id = crear_usuario_admin_db(
        negocio_id=negocio_id,
        nombre=nombre_d,
        email=email_limpio,
        password_hash=pwd_hash,
    )
    if not admin_id:
        return False, "⚠️ Error al crear la cuenta de administrador.", None

    # Sincronizar compatibilidad con configuración legacy
    guardar_configuracion("nombre_negocio", nombre_c)
    guardar_configuracion("rif_negocio", rif_limpio)

    # 3. Sincronizar negocio en la nube para disponibilidad multi-dispositivo
    try:
        cloud_sync.sincronizar_negocio_cloud({
            "codigo_vinculacion": codigo_negocio,
            "nombre_comercio": nombre_c,
            "rif": rif_limpio,
            "direccion": direccion.strip(),
            "telefono": telefono.strip(),
        })
    except Exception as e_s:
        print(f"⚠️ Aviso al sincronizar negocio a la nube: {e_s}")

    # 4. Establecer sesión activa inmediata
    token = generar_token_sesion()
    sesion = {
        "token_sesion": token,
        "tipo_usuario": "ADMIN",
        "usuario_id": admin_id,
        "negocio_id": negocio_id,
        "nombre_usuario": nombre_d,
        "email_o_alias": email_limpio,
        "codigo_negocio": codigo_negocio,
        "nombre_negocio": nombre_c,
        "rol": "ADMIN",
        "fecha_inicio": datetime.now().isoformat(),
    }
    SessionManager.guardar_sesion(sesion)
    return True, f"✅ Negocio '{nombre_c}' registrado con éxito. Código: {codigo_negocio}", sesion


def login_dueno(email: str, password: str) -> tuple[bool, str, dict[str, Any] | None]:
    """Inicia sesión para Dueño / Administrador mediante Email y Contraseña."""
    email_limpio = str(email).strip().lower()
    pass_limpia = str(password).strip()

    if not email_limpio or not pass_limpia:
        return False, "⚠️ Complete el correo y la contraseña.", None

    admin = obtener_admin_por_email(email_limpio)
    if not admin:
        return False, "⚠️ Credenciales inválidas. Verifique correo y contraseña.", None

    if not admin.get("activo", 1):
        return False, "⚠️ Esta cuenta de administrador se encuentra suspendida.", None

    if not verify_password(pass_limpia, admin["password_hash"]):
        return False, "⚠️ Contraseña incorrecta.", None

    # Actualizar última fecha de acceso
    actualizar_ultimo_acceso_admin_db(admin["id"])

    # Sincronizar compatibilidad con configuración legacy
    guardar_configuracion("nombre_negocio", admin.get("nombre_comercio", "Negocio"))
    guardar_configuracion("rif_negocio", admin.get("rif", "J-00000000-0"))

    # Sincronizar negocio en la nube para disponibilidad multi-dispositivo
    try:
        if admin.get("codigo_vinculacion"):
            cloud_sync.sincronizar_negocio_cloud({
                "codigo_vinculacion": admin.get("codigo_vinculacion", ""),
                "nombre_comercio": admin.get("nombre_comercio", "Negocio"),
                "rif": admin.get("rif", ""),
            })
    except Exception:
        pass

    token = generar_token_sesion()
    sesion = {
        "token_sesion": token,
        "tipo_usuario": "ADMIN",
        "usuario_id": admin["id"],
        "negocio_id": admin["negocio_id"],
        "nombre_usuario": admin["nombre"],
        "email_o_alias": admin["email"],
        "codigo_negocio": admin.get("codigo_vinculacion", ""),
        "nombre_negocio": admin.get("nombre_comercio", "Negocio"),
        "rol": "ADMIN",
        "fecha_inicio": datetime.now().isoformat(),
    }
    SessionManager.guardar_sesion(sesion)
    return True, f"Bienvenido de nuevo, {admin['nombre']}", sesion


def vincular_o_login_empleado(
    codigo_negocio: str,
    nombre_empleado: str,
    pin: str,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Valida el Código de Negocio e inicia el turno del Operador con su PIN (o lo vincula si es nuevo)."""
    cod_limpio = str(codigo_negocio).strip().upper()
    nombre_limpio = str(nombre_empleado).strip()
    pin_limpio = str(pin).strip()

    if not cod_limpio:
        return False, "⚠️ Ingrese el Código de Negocio (ej: ADIA-XXXX).", None

    if len(nombre_limpio) < 2:
        return False, "⚠️ Ingrese su nombre de operador (mínimo 2 letras).", None

    if not validar_pin(pin_limpio):
        return False, "⚠️ El PIN debe constar exactamente de 4 dígitos numéricos.", None

    # 1. Validar existencia del negocio (Local SQLite + Cloud Multi-Dispositivo)
    negocio = obtener_negocio_por_codigo(cod_limpio)
    if not negocio:
        # Resolver desde la nube si la empresa fue creada en otro teléfono
        negocio_cloud = cloud_sync.buscar_negocio_cloud(cod_limpio)
        if negocio_cloud:
            crear_negocio_db(
                nombre_comercio=negocio_cloud.get("nombre_comercio", "Negocio"),
                rif=negocio_cloud.get("rif", "J-00000000-0"),
                codigo_vinculacion=cod_limpio,
                direccion=negocio_cloud.get("direccion", ""),
                telefono=negocio_cloud.get("telefono", ""),
            )
            negocio = obtener_negocio_por_codigo(cod_limpio)

    if not negocio:
        return False, "⚠️ El código de negocio no existe. Verifique con su supervisor.", None

    negocio_id = negocio["id"]

    # Sincronizar operadores registrados en la nube por el supervisor/dueño
    try:
        ops_cloud = cloud_sync.obtener_empleados_cloud(cod_limpio)
        for op_c in ops_cloud:
            nom_c = str(op_c.get("nombre", "")).strip()
            pin_h_c = str(op_c.get("pin_hash", "")).strip()
            act_c = bool(op_c.get("activo", True))
            if nom_c:
                existente = obtener_empleado_por_nombre(negocio_id, nom_c)
                if not existente:
                    crear_empleado_db(negocio_id, nom_c, pin_h_c)
                    if not act_c:
                        emp_n = obtener_empleado_por_nombre(negocio_id, nom_c)
                        if emp_n:
                            actualizar_estado_empleado_db(emp_n["id"], False)
                else:
                    if bool(existente.get("activo", 1)) != act_c:
                        actualizar_estado_empleado_db(existente["id"], act_c)
    except Exception as e_s:
        print(f"⚠️ Aviso al sincronizar operadores de la nube: {e_s}")

    # 2. Búsqueda inteligente y normalizada de operadores en este negocio
    nombre_norm = normalizar_texto(nombre_limpio)
    todos_operadores = listar_empleados_negocio(negocio_id)

    matched_op = None

    # Coincidencia 1: Nombre idéntico normalizado (ej: 'emmily lopez' == 'Emmily López')
    for op in todos_operadores:
        if normalizar_texto(op.get("nombre", "")) == nombre_norm:
            matched_op = op
            break

    # Coincidencia 2: Subconjunto de palabras o tokens (ej: 'Emmily' coincide con 'emmily lopez')
    if not matched_op:
        palabras_in = [p for p in nombre_norm.split() if len(p) >= 2]
        for op in todos_operadores:
            op_norm = normalizar_texto(op.get("nombre", ""))
            palabras_op = op_norm.split()
            if palabras_in and all(p in palabras_op or any(p in w for w in palabras_op) for p in palabras_in):
                matched_op = op
                break

    # Cargar datos completos con hash de seguridad
    empleado = obtener_empleado_por_id(matched_op["id"]) if matched_op else None

    # Validación de seguridad: Si no coincidió por nombre, verificar que el PIN no pertenezca a otro operador
    if not empleado:
        for op in todos_operadores:
            op_full = obtener_empleado_por_id(op["id"])
            if op_full and verify_pin(pin_limpio, op_full.get("pin_hash", "")):
                if not bool(op_full.get("activo", 1)):
                    return (
                        False,
                        f"⚠️ El operador '{op_full.get('nombre')}' está SUSPENDIDO por la administración. No puede iniciar sesión.",
                        None,
                    )
                else:
                    return (
                        False,
                        f"⚠️ El PIN ingresado ya pertenece a otro operador ('{op_full.get('nombre')}'). Ingrese con su nombre registrado o elija un PIN diferente.",
                        None,
                    )

    if empleado:
        # ¡VERIFICACIÓN CRÍTICA DE SUSPENSIÓN!
        if not bool(empleado.get("activo", 1)):
            return False, f"⚠️ El operador '{empleado.get('nombre')}' está SUSPENDIDO por la administración. No puede iniciar sesión.", None

        if not verify_pin(pin_limpio, empleado["pin_hash"]):
            return False, "⚠️ PIN de acceso incorrecto para este operador.", None

        emp_id = empleado["id"]
        nombre_final = empleado.get("nombre")
        actualizar_ultimo_acceso_empleado_db(emp_id)
        mensaje = f"✓ Turno iniciado con éxito. Bienvenido, {nombre_final}."
    else:
        # Nuevo empleado auto-vinculado con el Código de Negocio
        pin_h = hash_pin(pin_limpio)
        emp_id = crear_empleado_db(negocio_id, nombre_limpio, pin_h)
        if not emp_id:
            return False, "⚠️ Error al registrar operador en la base de datos.", None

        # Sincronizar nuevo operador con la nube para que el Dueño lo vea en su teléfono
        try:
            cloud_sync.sincronizar_empleado_cloud(cod_limpio, {
                "nombre": nombre_limpio,
                "pin_hash": pin_h,
                "rol": "EMPLEADO",
                "activo": True,
            })
        except Exception:
            pass

        mensaje = f"✓ Operador '{nombre_limpio}' vinculado exitosamente a '{negocio['nombre_comercio']}'."
        nombre_final = nombre_limpio

    # 3. Registrar sesión activa
    token = generar_token_sesion()
    sesion = {
        "token_sesion": token,
        "tipo_usuario": "EMPLEADO",
        "usuario_id": emp_id,
        "negocio_id": negocio_id,
        "nombre_usuario": nombre_final,
        "email_o_alias": f"PIN-{nombre_final[:10]}",
        "codigo_negocio": negocio["codigo_vinculacion"],
        "nombre_negocio": negocio["nombre_comercio"],
        "rol": "EMPLEADO",
        "fecha_inicio": datetime.now().isoformat(),
    }
    SessionManager.guardar_sesion(sesion)
    return True, mensaje, sesion


def cerrar_sesion_activa() -> bool:
    """Cierra la sesión activa actual."""
    return SessionManager.cerrar_sesion()


def validar_pin_desbloqueo(pin: str) -> tuple[bool, str]:
    """Valida el PIN de 4 dígitos para desbloquear la aplicación según el rol activo."""
    pin_limpio = str(pin).strip()
    if not pin_limpio or len(pin_limpio) != 4 or not pin_limpio.isdigit():
        return False, "⚠️ Ingrese un PIN numérico de 4 dígitos."

    sesion = SessionManager.obtener_sesion()
    if not sesion:
        return False, "⚠️ No hay una sesión activa registrada."

    rol = sesion.get("rol", "ADMIN")

    if rol == "EMPLEADO":
        emp_id = sesion.get("usuario_id")
        emp = obtener_empleado_por_id(emp_id)
        if not emp:
            SessionManager.cerrar_sesion()
            return False, "⚠️ Operador no encontrado en el sistema."
        if not bool(emp.get("activo", 1)):
            SessionManager.cerrar_sesion()
            return False, "⚠️ Tu cuenta de operador se encuentra SUSPENDIDA por la administración."
        if not verify_pin(pin_limpio, emp["pin_hash"]):
            return False, "⚠️ PIN de operador incorrecto."

        SessionManager.desbloquear()
        actualizar_ultimo_acceso_empleado_db(emp_id)
        return True, "✓ Acceso concedido."

    # Rol ADMIN (Dueño de negocio)
    pin_admin_hash = obtener_configuracion("app_lock_pin_hash", "")
    if pin_admin_hash:
        if not verify_pin(pin_limpio, pin_admin_hash):
            return False, "⚠️ PIN de administrador incorrecto."
    else:
        # Si no tiene un PIN específico asignado al App Lock, registrarlo
        guardar_configuracion("app_lock_pin_hash", hash_pin(pin_limpio))

    SessionManager.desbloquear()
    return True, "✓ Acceso concedido."


def cambiar_password_dueno(
    password_actual: str,
    nueva_password: str,
    admin_id: int | None = None,
    negocio_id: int | None = None,
) -> tuple[bool, str]:
    """Valida la contraseña maestra actual del Administrador y actualiza usuarios_admin.password_hash."""
    pass_act = str(password_actual or "").strip()
    pass_nue = str(nueva_password or "").strip()

    if not pass_act or not pass_nue:
        return False, "⚠️ Ingrese la contraseña actual y la nueva contraseña."

    if len(pass_nue) < 6:
        return False, "⚠️ La nueva contraseña maestra debe tener al menos 6 caracteres."

    sesion = SessionManager.obtener_sesion() or {}
    id_busqueda = admin_id if admin_id is not None else sesion.get("usuario_id")
    neg_busqueda = negocio_id if negocio_id is not None else sesion.get("negocio_id")
    email_busqueda = sesion.get("email_o_alias")

    admin = obtener_admin_por_id(admin_id=id_busqueda, negocio_id=neg_busqueda)
    if not admin and email_busqueda and "@" in str(email_busqueda):
        admin = obtener_admin_por_email(str(email_busqueda))

    if admin:
        if not verify_password(pass_act, admin["password_hash"]):
            return False, "⚠️ La contraseña maestra actual es incorrecta."

        nuevo_hash = hash_password(pass_nue)
        if not actualizar_password_admin_db(admin["id"], nuevo_hash):
            return False, "⚠️ Error al actualizar la contraseña en la base de datos."

        guardar_configuracion("clave_caja", nuevo_hash)
        return True, "✅ Contraseña maestra actualizada correctamente."

    # Fallback para entornos de prueba sin fila en usuarios_admin
    clave_legacy = obtener_configuracion("clave_caja", "")
    if clave_legacy:
        valido = (pass_act == clave_legacy) if "$" not in clave_legacy else verify_password(pass_act, clave_legacy)
        if not valido:
            return False, "⚠️ La contraseña actual es incorrecta."
    guardar_configuracion("clave_caja", hash_password(pass_nue))
    return True, "✅ Contraseña maestra actualizada correctamente."


def cambiar_pin_empleado(
    empleado_id: int, pin_actual: str, nuevo_pin: str
) -> tuple[bool, str]:
    """Permite al operador actualizar su PIN numérico de 4 dígitos."""
    pin_act_limpio = str(pin_actual).strip()
    pin_nue_limpio = str(nuevo_pin).strip()

    if not pin_act_limpio or not pin_nue_limpio:
        return False, "⚠️ Todos los campos son obligatorios."

    if len(pin_nue_limpio) != 4 or not pin_nue_limpio.isdigit():
        return False, "⚠️ El nuevo PIN debe ser exactamente de 4 dígitos numéricos."

    emp = obtener_empleado_por_id(empleado_id)
    if not emp:
        return False, "⚠️ Operador no encontrado."

    if not verify_pin(pin_act_limpio, emp["pin_hash"]):
        return False, "⚠️ El PIN actual ingresado es incorrecto."

    nuevo_hash = hash_pin(pin_nue_limpio)
    if actualizar_pin_empleado_db(empleado_id, nuevo_hash):
        # Replicar el nuevo PIN en la nube para disponibilidad multi-dispositivo
        try:
            info_n = obtener_negocio_por_id(emp["negocio_id"])
            cod = info_n.get("codigo_vinculacion") if info_n else SessionManager.obtener_codigo_negocio()
            if cod:
                cloud_sync.sincronizar_empleado_cloud(cod, {
                    "nombre": emp["nombre"],
                    "pin_hash": nuevo_hash,
                    "rol": emp.get("rol", "EMPLEADO"),
                    "activo": bool(emp.get("activo", 1)),
                })
        except Exception as e_p:
            print(f"⚠️ Aviso al actualizar PIN en la nube: {e_p}")
        return True, "✅ PIN de operador actualizado correctamente."
    return False, "⚠️ Error al guardar el nuevo PIN en la base de datos."


def cambiar_pin_admin_app_lock(nuevo_pin: str) -> tuple[bool, str]:
    """Permite al Dueño/Admin actualizar su PIN de desbloqueo rápido."""
    pin_limpio = str(nuevo_pin).strip()
    if len(pin_limpio) != 4 or not pin_limpio.isdigit():
        return False, "⚠️ El PIN debe constar exactamente de 4 dígitos numéricos."

    guardar_configuracion("app_lock_pin_hash", hash_pin(pin_limpio))
    return True, "✅ PIN de desbloqueo de administrador actualizado con éxito."
