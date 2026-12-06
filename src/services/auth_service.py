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
    actualizar_codigo_negocio_db,
    actualizar_datos_negocio_db,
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
from src.api import auth_client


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

    # 1. Registrar primero en el Backend (JWT + usuarios_admin en la nube) para detectar
    #    correos duplicados (409) o rechazos antes de crear cuentas locales huérfanas.
    access_jwt = ""
    refresh_jwt = ""
    aviso_remoto = ""
    try:
        res_auth = auth_client.registrar_dueno_remoto(
            nombre_comercio=nombre_c,
            rif=rif_limpio,
            codigo_vinculacion=codigo_negocio,
            direccion=direccion.strip(),
            telefono=telefono.strip(),
            nombre_dueno=nombre_d,
            email=email_limpio,
            password=pass_limpia,
        )
        if res_auth.get("ok") and isinstance(res_auth.get("data"), dict):
            access_jwt = str(res_auth["data"].get("access_token") or "")
            refresh_jwt = str(res_auth["data"].get("refresh_token") or "")
            neg_srv = res_auth["data"].get("negocio") or {}
            if neg_srv.get("codigo_vinculacion"):
                codigo_negocio = str(neg_srv["codigo_vinculacion"]).strip().upper()
        elif res_auth.get("status_code") == 409 and res_auth.get("error_code") == "BUSINESS_CODE_TAKEN":
            # Colisión aleatoria de código: generar uno nuevo y reintentar una vez
            codigo_negocio = generar_codigo_negocio(longitud_aleatoria=5)
            res_auth_2 = auth_client.registrar_dueno_remoto(
                nombre_comercio=nombre_c,
                rif=rif_limpio,
                codigo_vinculacion=codigo_negocio,
                direccion=direccion.strip(),
                telefono=telefono.strip(),
                nombre_dueno=nombre_d,
                email=email_limpio,
                password=pass_limpia,
            )
            if res_auth_2.get("ok") and isinstance(res_auth_2.get("data"), dict):
                access_jwt = str(res_auth_2["data"].get("access_token") or "")
                refresh_jwt = str(res_auth_2["data"].get("refresh_token") or "")
            else:
                return False, f"⚠️ {res_auth_2.get('error', 'No se pudo registrar la cuenta en el servidor.')}", None
        elif res_auth.get("status_code") in (400, 409, 422, 429):
            return False, f"⚠️ {res_auth.get('error', 'No se pudo registrar la cuenta en el servidor.')}", None
        else:
            aviso_remoto = " (sin conexión al servidor; inicia sesión nuevamente con internet para activar JWT)"
    except Exception as e_a:
        print(f"⚠️ Aviso al registrar Dueño JWT en servidor: {e_a}")
        aviso_remoto = " (sin conexión al servidor; inicia sesión nuevamente con internet para activar JWT)"

    # 2. Crear Negocio en BD local
    negocio_id = crear_negocio_db(
        nombre_comercio=nombre_c,
        rif=rif_limpio,
        codigo_vinculacion=codigo_negocio,
        direccion=direccion.strip(),
        telefono=telefono.strip(),
    )
    if not negocio_id:
        return False, "⚠️ Error al registrar el negocio en la base de datos (RIF posiblemente duplicado).", None

    # 3. Hashear contraseña y crear usuario Admin local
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

    # 4. Establecer sesión activa inmediata (ANTES de sync cloud para enviar Bearer JWT)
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
        "access_token": access_jwt,
        "refresh_token": refresh_jwt,
    }
    SessionManager.guardar_sesion(sesion)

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

    return True, f"✅ Negocio '{nombre_c}' registrado con éxito. Código: {codigo_negocio}{aviso_remoto}", sesion


def login_dueno(email: str, password: str) -> tuple[bool, str, dict[str, Any] | None]:
    """Inicia sesión para Dueño / Administrador mediante Email y Contraseña (JWT + SQLite local)."""
    email_limpio = str(email).strip().lower()
    pass_limpia = str(password).strip()

    if not email_limpio or not pass_limpia:
        return False, "⚠️ Complete el correo y la contraseña.", None

    access_jwt = ""
    refresh_jwt = ""

    # 1. Intentar autenticación contra el servidor (permite login multi-dispositivo y emite JWT real)
    res_rem = auth_client.login_dueno_remoto(email=email_limpio, password=pass_limpia)
    if res_rem.get("ok") and isinstance(res_rem.get("data"), dict):
        d_rem = res_rem["data"]
        access_jwt = str(d_rem.get("access_token") or "")
        refresh_jwt = str(d_rem.get("refresh_token") or "")
        user_rem = d_rem.get("user") or {}
        neg_rem = d_rem.get("negocio") or {}

        # Hidratar SQLite local si es un dispositivo nuevo donde aún no existía este negocio/dueño
        admin = obtener_admin_por_email(email_limpio)
        if not admin:
            cod_r = str(neg_rem.get("codigo_vinculacion") or "").strip().upper()
            neg_loc = obtener_negocio_por_codigo(cod_r) if cod_r else None
            if not neg_loc:
                neg_id_loc = crear_negocio_db(
                    nombre_comercio=neg_rem.get("nombre_comercio") or "Negocio",
                    rif=neg_rem.get("rif") or "J-00000000-0",
                    codigo_vinculacion=cod_r or generar_codigo_negocio(),
                    direccion=neg_rem.get("direccion") or "",
                    telefono=neg_rem.get("telefono") or "",
                )
            else:
                neg_id_loc = neg_loc["id"]
            if neg_id_loc:
                crear_usuario_admin_db(
                    negocio_id=neg_id_loc,
                    nombre=user_rem.get("nombre") or "Administrador",
                    email=email_limpio,
                    password_hash=hash_password(pass_limpia),
                )
            admin = obtener_admin_por_email(email_limpio)
        else:
            # Mantener hash local sincronizado si cambió la clave en otro dispositivo
            if not verify_password(pass_limpia, admin["password_hash"]):
                actualizar_password_admin_db(admin["id"], hash_password(pass_limpia))
                admin = obtener_admin_por_email(email_limpio)
            # Asegurar que SQLite local y la sesión coincidan exactamente con el negocio del JWT del servidor
            if admin and neg_rem:
                admin = dict(admin)
                cod_srv = str(neg_rem.get("codigo_vinculacion") or "").strip().upper()
                nom_srv = str(neg_rem.get("nombre_comercio") or admin.get("nombre_comercio") or "Negocio").strip()
                rif_srv = str(neg_rem.get("rif") or admin.get("rif") or "J-00000000-0").strip().upper()
                dir_srv = neg_rem.get("direccion")
                tel_srv = neg_rem.get("telefono")
                if cod_srv:
                    admin["codigo_vinculacion"] = cod_srv
                    if admin.get("negocio_id"):
                        actualizar_codigo_negocio_db(int(admin["negocio_id"]), cod_srv)
                if nom_srv:
                    admin["nombre_comercio"] = nom_srv
                if rif_srv:
                    admin["rif"] = rif_srv
                if admin.get("negocio_id") and nom_srv:
                    actualizar_datos_negocio_db(
                        int(admin["negocio_id"]),
                        nom_srv,
                        rif_srv,
                        direccion=dir_srv if dir_srv is not None else None,
                        telefono=tel_srv if tel_srv is not None else None,
                    )
                if user_rem.get("nombre"):
                    admin["nombre"] = user_rem["nombre"]

        if not admin:
            # Fallback directo en memoria usando datos del servidor
            admin = {
                "id": int(user_rem.get("id") or 1),
                "negocio_id": int(neg_rem.get("id") or 1),
                "nombre": user_rem.get("nombre") or "Administrador",
                "email": email_limpio,
                "codigo_vinculacion": neg_rem.get("codigo_vinculacion") or "",
                "nombre_comercio": neg_rem.get("nombre_comercio") or "Negocio",
                "rif": neg_rem.get("rif") or "J-00000000-0",
                "activo": 1,
            }
    elif res_rem.get("status_code") in (401, 403, 429):
        return False, f"⚠️ {res_rem.get('error', 'Credenciales inválidas.')}", None
    else:
        # Servidor offline o dueño aún no migrado a `usuarios_admin` (404): validar contra SQLite local
        admin = obtener_admin_por_email(email_limpio)
        if not admin:
            return False, "⚠️ Credenciales inválidas. Verifique correo y contraseña.", None
        if not admin.get("activo", 1):
            return False, "⚠️ Esta cuenta de administrador se encuentra suspendida.", None
        if not verify_password(pass_limpia, admin["password_hash"]):
            return False, "⚠️ Contraseña incorrecta.", None

        # Si el servidor respondió 404 (OWNER_NOT_FOUND), migrar automáticamente a `usuarios_admin`
        # (Fase A vía /sync-owner, y si está en Fase B estricto, fallback público vía /register-owner)
        if res_rem.get("status_code") == 404:
            try:
                neg_info = obtener_negocio_por_id(admin["negocio_id"]) or {}
                cod_mig = admin.get("codigo_vinculacion") or neg_info.get("codigo_vinculacion") or ""
                nom_mig = admin.get("nombre_comercio") or neg_info.get("nombre_comercio") or "Negocio"
                rif_mig = admin.get("rif") or neg_info.get("rif") or "J-00000000-0"
                dir_mig = neg_info.get("direccion") or ""
                tel_mig = neg_info.get("telefono") or ""

                res_mig = auth_client.migrar_dueno_legacy_remoto(
                    codigo_vinculacion=cod_mig,
                    nombre_comercio=nom_mig,
                    rif=rif_mig,
                    direccion=dir_mig,
                    telefono=tel_mig,
                    nombre_dueno=admin["nombre"],
                    email=email_limpio,
                    password=pass_limpia,
                )
                if not res_mig.get("ok") and res_mig.get("status_code") in (401, 403):
                    res_mig = auth_client.registrar_dueno_remoto(
                        nombre_comercio=nom_mig,
                        rif=rif_mig,
                        codigo_vinculacion=cod_mig,
                        direccion=dir_mig,
                        telefono=tel_mig,
                        nombre_dueno=admin["nombre"],
                        email=email_limpio,
                        password=pass_limpia,
                    )
                if res_mig.get("ok") and isinstance(res_mig.get("data"), dict):
                    access_jwt = str(res_mig["data"].get("access_token") or "")
                    refresh_jwt = str(res_mig["data"].get("refresh_token") or "")
            except Exception as e_m:
                print(f"⚠️ Aviso al migrar Dueño a JWT: {e_m}")

    # Actualizar última fecha de acceso
    if admin.get("id"):
        actualizar_ultimo_acceso_admin_db(admin["id"])

    # Sincronizar compatibilidad con configuración legacy
    guardar_configuracion("nombre_negocio", admin.get("nombre_comercio", "Negocio"))
    guardar_configuracion("rif_negocio", admin.get("rif", "J-00000000-0"))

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
        "access_token": access_jwt,
        "refresh_token": refresh_jwt,
    }
    SessionManager.guardar_sesion(sesion)

    # Sincronizar negocio en la nube para disponibilidad multi-dispositivo (ya con JWT activo)
    try:
        if admin.get("codigo_vinculacion"):
            cloud_sync.sincronizar_negocio_cloud({
                "codigo_vinculacion": admin.get("codigo_vinculacion", ""),
                "nombre_comercio": admin.get("nombre_comercio", "Negocio"),
                "rif": admin.get("rif", ""),
            })
    except Exception:
        pass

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

    # 1. Autenticación remota prioritaria contra PostgreSQL/Supabase vía POST /auth/login-employee
    #    (nunca descarga listas de pin_hash ni consulta tablas públicas de Supabase).
    res_emp_jwt = None
    try:
        res_emp_jwt = auth_client.login_empleado_remoto(
            codigo_negocio=cod_limpio,
            nombre=nombre_limpio,
            pin=pin_limpio,
        )
    except Exception as e_ej:
        print(f"⚠️ Aviso al solicitar JWT de empleado: {e_ej}")
        res_emp_jwt = {"ok": False, "status_code": 0, "error": str(e_ej)}

    if isinstance(res_emp_jwt, dict) and res_emp_jwt.get("ok") and isinstance(res_emp_jwt.get("data"), dict):
        data_rem = res_emp_jwt["data"]
        neg_rem = data_rem.get("negocio") or {}
        usr_rem = data_rem.get("usuario") or {}
        cod_final = str(neg_rem.get("codigo_vinculacion") or cod_limpio).strip().upper()
        nom_comercio = str(neg_rem.get("nombre_comercio") or "Negocio").strip()
        rif_rem = str(neg_rem.get("rif") or "J-00000000-0").strip()
        nombre_final = str(usr_rem.get("nombre") or nombre_limpio).strip()

        negocio = obtener_negocio_por_codigo(cod_final)
        if not negocio:
            crear_negocio_db(
                nombre_comercio=nom_comercio,
                rif=rif_rem,
                codigo_vinculacion=cod_final,
                direccion=str(neg_rem.get("direccion") or ""),
                telefono=str(neg_rem.get("telefono") or ""),
            )
            negocio = obtener_negocio_por_codigo(cod_final)
        negocio_id = int(negocio["id"]) if negocio else 1

        # Sincronizar registro local del operador con PIN verificado por el servidor
        emp_local = None
        nombre_norm = normalizar_texto(nombre_final)
        for op in listar_empleados_negocio(negocio_id):
            if normalizar_texto(op.get("nombre", "")) == nombre_norm:
                emp_local = op
                break
        pin_h_local = hash_pin(pin_limpio)
        if emp_local:
            emp_id = int(emp_local["id"])
            actualizar_estado_empleado_db(emp_id, True)
            actualizar_pin_empleado_db(emp_id, pin_h_local)
            actualizar_ultimo_acceso_empleado_db(emp_id)
        else:
            emp_id = crear_empleado_db(negocio_id, nombre_final, pin_h_local) or int(usr_rem.get("id") or 0)

        token = generar_token_sesion()
        sesion = {
            "token_sesion": token,
            "tipo_usuario": "EMPLEADO",
            "usuario_id": emp_id,
            "negocio_id": negocio_id,
            "nombre_usuario": nombre_final,
            "email_o_alias": f"PIN-{nombre_final[:10]}",
            "codigo_negocio": cod_final,
            "nombre_negocio": nom_comercio,
            "rol": "EMPLEADO",
            "fecha_inicio": datetime.now().isoformat(),
            "access_token": str(data_rem.get("access_token") or ""),
            "refresh_token": str(data_rem.get("refresh_token") or ""),
        }
        SessionManager.guardar_sesion(sesion)
        return True, f"✓ Turno iniciado con éxito. Bienvenido, {nombre_final}.", sesion

    # Errores autoritativos del servidor (no hacer bypass local)
    st_rem = int((res_emp_jwt or {}).get("status_code") or 0)
    ec_rem = str((res_emp_jwt or {}).get("error_code") or "")
    if st_rem == 403 and ec_rem == "EMPLOYEE_SUSPENDED":
        neg_loc = obtener_negocio_por_codigo(cod_limpio)
        if neg_loc:
            for op in listar_empleados_negocio(neg_loc["id"]):
                if normalizar_texto(op.get("nombre", "")) == normalizar_texto(nombre_limpio):
                    actualizar_estado_empleado_db(op["id"], False)
        return False, f"⚠️ {res_emp_jwt.get('error', 'Operador suspendido por la administración.')}", None
    if st_rem == 401:
        return False, "⚠️ PIN de acceso incorrecto para este operador.", None
    if st_rem == 429:
        return False, f"⚠️ {res_emp_jwt.get('error', 'Demasiados intentos de PIN fallidos. Espera unos minutos.')}", None
    if st_rem == 404:
        if ec_rem == "EMPLOYEE_NOT_FOUND":
            return (
                False,
                "⚠️ Operador no registrado en este negocio. Pide al Administrador que te agregue en Gestión de Equipo.",
                None,
            )
        return False, "⚠️ El código de negocio no existe. Verifique con su supervisor.", None

    # 2. Fallback estrictamente offline (cuando el servidor no responde / sin internet)
    negocio = obtener_negocio_por_codigo(cod_limpio)
    if not negocio:
        return (
            False,
            "⚠️ No se pudo validar el código con el servidor y el negocio no existe en caché local. Verifica tu conexión.",
            None,
        )

    negocio_id = negocio["id"]
    nombre_norm = normalizar_texto(nombre_limpio)
    todos_operadores = listar_empleados_negocio(negocio_id)

    matched_op = None
    for op in todos_operadores:
        if normalizar_texto(op.get("nombre", "")) == nombre_norm:
            matched_op = op
            break
    if not matched_op:
        palabras_in = [p for p in nombre_norm.split() if len(p) >= 2]
        for op in todos_operadores:
            op_norm = normalizar_texto(op.get("nombre", ""))
            palabras_op = op_norm.split()
            if palabras_in and all(p in palabras_op or any(p in w for w in palabras_op) for p in palabras_in):
                matched_op = op
                break

    if not matched_op:
        return (
            False,
            "⚠️ Sin conexión al servidor y operador no encontrado localmente. Conéctate para iniciar turno.",
            None,
        )

    if not bool(matched_op.get("activo", 1)):
        return (
            False,
            f"⚠️ El operador '{matched_op.get('nombre')}' está SUSPENDIDO por la administración. No puede iniciar sesión.",
            None,
        )

    if not verify_pin(pin_limpio, matched_op["pin_hash"]):
        return False, "⚠️ PIN de acceso incorrecto para este operador.", None

    emp_id = matched_op["id"]
    nombre_final = matched_op.get("nombre")
    actualizar_ultimo_acceso_empleado_db(emp_id)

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
        "access_token": "",
        "refresh_token": "",
    }
    SessionManager.guardar_sesion(sesion)
    return True, f"✓ Turno iniciado (modo offline). Bienvenido, {nombre_final}.", sesion


def cerrar_sesion_activa() -> bool:
    """Cierra la sesión activa actual y revoca los JWT en el servidor (best-effort)."""
    try:
        from src.views.billing_view import invalidar_cache_facturacion
        invalidar_cache_facturacion()
    except Exception:
        pass
    try:
        auth_client.logout_remoto()
    except Exception:
        pass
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
    pin_admin_hash = SessionManager.obtener_pin_admin_hash()
    if not pin_admin_hash:
        return False, "⚠️ No hay un PIN de bloqueo configurado para este administrador. Cierre sesión e ingrese con su contraseña."
    if not verify_pin(pin_limpio, pin_admin_hash):
        return False, "⚠️ PIN de administrador incorrecto."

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
        try:
            auth_client.cambiar_password_dueno_remoto(
                password_actual=pass_act,
                nueva_password=pass_nue,
            )
        except Exception:
            pass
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
        # Replicar el nuevo PIN en PostgreSQL/Supabase mediante JWT propio (rota token_version)
        try:
            res_pin = cloud_sync.cambiar_pin_empleado_cloud(pin_act_limpio, pin_nue_limpio)
            if not res_pin.get("ok") and res_pin.get("status_code") in (401, 403):
                return False, f"⚠️ {res_pin.get('error', 'No se pudo actualizar el PIN en el servidor.')}"
        except Exception as e_p:
            print(f"⚠️ Aviso al actualizar PIN en la nube: {e_p}")
        return True, "✅ PIN de operador actualizado correctamente."
    return False, "⚠️ Error al guardar el nuevo PIN en la base de datos."


def cambiar_pin_admin_app_lock(nuevo_pin: str) -> tuple[bool, str]:
    """Permite al Dueño/Admin actualizar su PIN de desbloqueo rápido."""
    pin_limpio = str(nuevo_pin).strip()
    if len(pin_limpio) != 4 or not pin_limpio.isdigit():
        return False, "⚠️ El PIN debe constar exactamente de 4 dígitos numéricos."

    h_pin = hash_pin(pin_limpio)
    neg_id = SessionManager.obtener_negocio_id()
    if neg_id:
        guardar_configuracion(f"app_lock_pin_hash_{neg_id}", h_pin)
    guardar_configuracion("app_lock_pin_hash", h_pin)
    return True, "✅ PIN de desbloqueo de administrador actualizado con éxito."
