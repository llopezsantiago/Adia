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
)


class SessionManager:
    """Singleton para administración de sesión y autorización RBAC."""

    _instancia = None
    _sesion_actual: dict[str, Any] | None = None
    _cargado_desde_bd: bool = False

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
        return eliminar_sesion_activa_db()

    @classmethod
    def esta_autenticado(cls) -> bool:
        """Retorna True si hay una sesión válida activa."""
        return cls.obtener_sesion() is not None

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
