# src/core/session.py
"""Gestor de sesión activa local y RBAC para Adia Mobile.

Mantiene el estado de la sesión en memoria para acceso sincrónico instantáneo (0ms)
y lo persiste en la tabla 'sesion_activa' de SQLite para sobrevivir al reinicio de la app.
"""

from typing import Any
from src.database.database import (
    guardar_sesion_activa_db,
    obtener_sesion_activa_db,
    eliminar_sesion_activa_db,
    actualizar_tokens_sesion_db,
    obtener_configuracion,
    guardar_configuracion,
    obtener_empleado_por_id,
)


class SessionManager:
    """Singleton para administración de sesión y autorización RBAC."""

    _instancia = None
    _sesion_actual: dict[str, Any] | None = None
    _cargado_desde_bd: bool = False
    _bloqueada: bool = True

    def __new__(cls):
        if cls._instancia is None:
            cls._instancia = super(SessionManager, cls).__new__(cls)
        return cls._instancia

    @classmethod
    def obtener_sesion(cls, forzar_recarga: bool = False) -> dict[str, Any] | None:
        """Obtiene los datos de la sesión activa (en memoria o recuperada de SQLite)."""
        if not cls._cargado_desde_bd or forzar_recarga:
            cls._sesion_actual = obtener_sesion_activa_db()
            cls._cargado_desde_bd = True
        return cls._sesion_actual

    @classmethod
    def guardar_sesion(cls, datos: dict[str, Any]) -> dict[str, Any]:
        """Establece una nueva sesión activa en memoria y la persiste en SQLite."""
        guardar_sesion_activa_db(datos)
        cls._sesion_actual = dict(datos)
        cls._cargado_desde_bd = True
        return cls._sesion_actual

    @classmethod
    def cerrar_sesion(cls) -> bool:
        """Limpia la sesión activa tanto en memoria como en SQLite (Logout)."""
        cls._sesion_actual = None
        cls._cargado_desde_bd = True
        cls._bloqueada = True
        return eliminar_sesion_activa_db()

    @classmethod
    def validar_sesion_vigente_local(cls) -> bool:
        """Verifica en SQLite de forma instantánea (0 ms, sin bloquear la red) si la sesión sigue activa."""
        sesion = cls.obtener_sesion()
        if not sesion:
            return False

        # 1. Comprobar que el registro de sesión sigue existiendo en SQLite local
        sesion_db = obtener_sesion_activa_db()
        if not sesion_db:
            cls.cerrar_sesion()
            return False

        # 2. Si el token no coincide, la sesión fue invalidada
        if sesion_db.get("token_sesion") != sesion.get("token_sesion"):
            cls.cerrar_sesion()
            return False

        tipo = sesion.get("tipo_usuario", sesion.get("rol", "ADMIN"))
        usuario_id = sesion.get("usuario_id")

        # 3. Si es operador/empleado, verificar su estado en la tabla 'empleados' local
        if tipo == "EMPLEADO":
            emp = obtener_empleado_por_id(usuario_id)
            if not emp or not bool(emp.get("activo", 1)):
                cls.cerrar_sesion()
                return False

        return True

    @classmethod
    def validar_sesion_vigente(cls) -> bool:
        """Verifica en SQLite y en la nube si la sesión activa actual sigue siendo válida y no ha sido suspendida.

        Si el operador fue suspendido o eliminado, purga la sesión de memoria y base de datos,
        retornando False para forzar la expulsión inmediata.
        """
        # Validación local primero (0 ms)
        if not cls.validar_sesion_vigente_local():
            return False

        sesion = cls.obtener_sesion()
        if not sesion:
            return False

        tipo = sesion.get("tipo_usuario", sesion.get("rol", "ADMIN"))
        usuario_id = sesion.get("usuario_id")

        # 4. Comprobación de estado en la nube (para vigilante asíncrono)
        if tipo == "EMPLEADO":
            try:
                import src.services.cloud_sync_service as cloud_sync
                cod_neg = sesion.get("codigo_negocio", "")
                nom_usu = sesion.get("nombre_usuario", "")
                if cod_neg and nom_usu:
                    estado_cloud = cloud_sync.verificar_estado_empleado_cloud(cod_neg, nom_usu)
                    if estado_cloud is False:
                        from src.database.database import actualizar_estado_empleado_db
                        actualizar_estado_empleado_db(usuario_id, False)
                        cls.cerrar_sesion()
                        return False
            except Exception:
                pass

        return True

    @classmethod
    def esta_autenticado(cls) -> bool:
        """Retorna True si hay una sesión válida activa."""
        return cls.obtener_sesion() is not None

    @classmethod
    def requiere_desbloqueo(cls) -> bool:
        """Determina si la sesión activa actual requiere validación por App Lock."""
        if not cls.esta_autenticado():
            return False
        return cls.es_bloqueo_habilitado() and cls._bloqueada

    @classmethod
    def esta_bloqueada(cls) -> bool:
        """Indica si la app se encuentra en estado bloqueado."""
        return cls._bloqueada and cls.es_bloqueo_habilitado()

    @classmethod
    def bloquear(cls) -> None:
        """Bloquea manualmente la sesión activa."""
        cls._bloqueada = True

    @classmethod
    def desbloquear(cls) -> None:
        """Desbloquea la sesión activa tras validación exitosa."""
        cls._bloqueada = False

    @classmethod
    def _clave_config_negocio(cls, base_key: str) -> str:
        neg_id = cls.obtener_negocio_id()
        return f"{base_key}_{neg_id}" if neg_id else base_key

    @classmethod
    def obtener_pin_admin_hash(cls) -> str:
        """Recupera el hash del PIN de App Lock del administrador aislado por negocio (con fallback legacy)."""
        clave_tenant = cls._clave_config_negocio("app_lock_pin_hash")
        val = obtener_configuracion(clave_tenant, "")
        if not val:
            val = obtener_configuracion("app_lock_pin_hash", "")
        return val

    @classmethod
    def es_bloqueo_habilitado(cls) -> bool:
        """Retorna True si la directiva de bloqueo de pantalla está activa y existe un PIN válido configurado."""
        clave_tenant = cls._clave_config_negocio("app_lock_habilitado")
        hab = obtener_configuracion(clave_tenant, "")
        if not hab:
            hab = obtener_configuracion("app_lock_habilitado", "0")
        if hab != "1":
            return False
        if cls.es_admin() and not cls.obtener_pin_admin_hash():
            return False
        return True

    @classmethod
    def establecer_bloqueo_habilitado(
        cls, habilitado: bool, pin_admin: str | None = None
    ) -> bool:
        """Activa o desactiva la directiva de bloqueo de pantalla aislada por negocio."""
        valor_str = "1" if habilitado else "0"
        clave_hab = cls._clave_config_negocio("app_lock_habilitado")
        ok = guardar_configuracion(clave_hab, valor_str)
        guardar_configuracion("app_lock_habilitado", valor_str)
        if pin_admin:
            from src.core.security import hash_pin
            h_pin = hash_pin(pin_admin.strip())
            guardar_configuracion(cls._clave_config_negocio("app_lock_pin_hash"), h_pin)
            guardar_configuracion("app_lock_pin_hash", h_pin)
        if not habilitado:
            cls._bloqueada = False
        return ok

    @classmethod
    def es_huella_habilitada(cls) -> bool:
        """Retorna True si la autenticación biométrica está permitida en este dispositivo."""
        return obtener_configuracion("app_lock_huella_habilitada", "1") == "1"

    @classmethod
    def establecer_huella_habilitada(cls, habilitada: bool) -> bool:
        """Habilita o deshabilita la biometría como acelerador de desbloqueo."""
        return guardar_configuracion("app_lock_huella_habilitada", "1" if habilitada else "0")

    @classmethod
    def es_admin(cls) -> bool:
        """Retorna True si el usuario autenticado tiene rol de Dueño / Admin."""
        s = cls.obtener_sesion()
        return bool(s and s.get("rol") == "ADMIN")

    @classmethod
    def es_empleado(cls) -> bool:
        """Retorna True si el usuario autenticado tiene rol de Operador / Empleado."""
        s = cls.obtener_sesion()
        return bool(s and s.get("rol") == "EMPLEADO")

    @classmethod
    def obtener_usuario_actual(cls) -> dict[str, Any]:
        """Retorna los datos del usuario logueado o un diccionario vacío."""
        return cls.obtener_sesion() or {}

    @classmethod
    def obtener_negocio_id(cls) -> int | None:
        """Retorna el ID del negocio asociado a la sesión activa."""
        s = cls.obtener_sesion()
        return s.get("negocio_id") if s else None

    @classmethod
    def obtener_codigo_negocio(cls) -> str:
        """Retorna el código de vinculación de la empresa actual (ej: ADIA-XXXX)."""
        s = cls.obtener_sesion()
        return s.get("codigo_negocio", "") if s else ""

    @classmethod
    def obtener_access_token(cls) -> str:
        """Retorna el JWT de acceso de la sesión activa (si existe)."""
        s = cls.obtener_sesion()
        return str((s or {}).get("access_token") or "").strip()

    @classmethod
    def obtener_refresh_token(cls) -> str:
        """Retorna el JWT de renovación de la sesión activa (si existe)."""
        s = cls.obtener_sesion()
        return str((s or {}).get("refresh_token") or "").strip()

    @classmethod
    def actualizar_tokens(cls, access_token: str, refresh_token: str = "") -> bool:
        """Actualiza los JWT en memoria y SQLite tras un refresh exitoso."""
        at = str(access_token or "").strip()
        rt = str(refresh_token or "").strip()
        if cls._sesion_actual is not None:
            cls._sesion_actual["access_token"] = at
            if rt:
                cls._sesion_actual["refresh_token"] = rt
        return actualizar_tokens_sesion_db(at, rt)
