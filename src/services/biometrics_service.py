# src/services/biometrics_service.py
"""Servicio de autenticación biométrica (Huella Dactilar / Biometría) para Adia Mobile.

Integra la extensión oficial `flet-local-auth` (plugin nativo `local_auth` de Flutter)
para Android / iOS / macOS / Windows, con degradación limpia en Linux / Web y respaldo
siempre disponible mediante PIN numérico de 4 dígitos.
"""

from __future__ import annotations

import weakref
from typing import Tuple
import flet as ft

from src.core.session import SessionManager

try:
    import flet_local_auth as fla

    _HAS_LOCAL_AUTH = True
except Exception:
    fla = None  # type: ignore[assignment]
    _HAS_LOCAL_AUTH = False

_AUTH_SERVICES: "weakref.WeakKeyDictionary[ft.Page, object]" = weakref.WeakKeyDictionary()
_PLATAFORMAS_SOPORTADAS = {
    ft.PagePlatform.ANDROID,
    ft.PagePlatform.IOS,
    ft.PagePlatform.MACOS,
    ft.PagePlatform.WINDOWS,
}


def es_plataforma_biometrica(page: ft.Page | None) -> bool:
    """Retorna True solo si `flet-local-auth` está instalado y la plataforma soporta biometría."""
    if not _HAS_LOCAL_AUTH or page is None:
        return False
    if getattr(page, "web", False):
        return False
    plat = getattr(page, "platform", None)
    return plat in _PLATAFORMAS_SOPORTADAS


def es_biometria_soportada(page: ft.Page | None = None) -> bool:
    """Comprobación síncrona rápida de disponibilidad de plataforma biométrica."""
    return es_plataforma_biometrica(page)


def _obtener_servicio_local_auth(page: ft.Page):
    """Obtiene o registra una instancia única de LocalAuthentication asociada a la página."""
    if not es_plataforma_biometrica(page) or fla is None:
        return None
    try:
        svc = _AUTH_SERVICES.get(page)
    except TypeError:
        svc = getattr(page, "_adia_local_auth_service", None)
    if svc is not None:
        return svc

    svc = fla.LocalAuthentication()
    try:
        _AUTH_SERVICES[page] = svc
    except TypeError:
        setattr(page, "_adia_local_auth_service", svc)
    return svc


async def verificar_soporte_biometria_async(page: ft.Page | None) -> Tuple[bool, str]:
    """Consulta al hardware del dispositivo si tiene biometría disponible y huellas registradas."""
    if not _HAS_LOCAL_AUTH:
        return False, "Extensión biométrica no instalada en este entorno."
    if page is None or not es_plataforma_biometrica(page):
        return False, "Disponible en la app Android (APK) con sensor de huella."

    svc = _obtener_servicio_local_auth(page)
    if svc is None:
        return False, "Sensor biométrico no disponible."

    try:
        soportado = await svc.is_device_supported()
        if not soportado:
            return False, "Este dispositivo no admite autenticación biométrica."
        puede_bio = await svc.can_check_biometrics()
        if not puede_bio:
            return False, "No se detectó sensor biométrico activo."
        disponibles = await svc.get_available_biometrics()
        if not disponibles:
            return False, "Registra al menos una huella en los ajustes de Android."
        return True, "Sensor de huella listo y disponible."
    except Exception:
        return False, "No se pudo consultar el sensor biométrico."


async def autenticar_biometria_async(
    page: ft.Page | None,
    *,
    exigir_habilitada: bool = True,
    razon: str = "Verifica tu huella dactilar para acceder a Adia",
) -> Tuple[bool, str]:
    """Ejecuta el diálogo nativo biométrico de Android/iOS y retorna `(exito, mensaje)`."""
    if exigir_habilitada and not SessionManager.es_huella_habilitada():
        return False, "La huella dactilar está desactivada en los ajustes."

    sesion = SessionManager.obtener_sesion()
    if not sesion or not SessionManager.esta_autenticado():
        return False, "No hay una sesión activa para autenticar."

    if not SessionManager.validar_sesion_vigente_local():
        SessionManager.cerrar_sesion()
        return False, "Tu sesión fue suspendida o revocada. Inicia sesión nuevamente."

    svc = _obtener_servicio_local_auth(page) if page is not None else None
    if svc is None or fla is None:
        return False, "Usa tu PIN de 4 dígitos en este dispositivo."

    try:
        ok = await svc.authenticate(
            razon,
            biometric_only=True,
            sensitive_transaction=True,
            persist_across_backgrounding=True,
            android_messages=fla.AndroidAuthMessages(
                sign_in_title="Desbloquear Adia",
                sign_in_hint="Toca el sensor de huella dactilar",
                cancel_button="Usar PIN",
            ),
        )
        if ok:
            SessionManager.desbloquear()
            return True, "✓ Huella verificada · Desbloqueando..."
        return False, "No se pudo verificar tu huella. Usa tu PIN de 4 dígitos."
    except fla.LocalAuthException as ex:
        code = ex.code
        if code in (
            fla.LocalAuthErrorCode.USER_CANCELED,
            fla.LocalAuthErrorCode.USER_REQUESTED_FALLBACK,
            fla.LocalAuthErrorCode.SYSTEM_CANCELED,
        ):
            return False, "Ingresa tu PIN de 4 dígitos o toca el ícono de huella."
        if code == fla.LocalAuthErrorCode.NO_BIOMETRICS_ENROLLED:
            return False, "No hay huellas registradas en el teléfono. Usa tu PIN."
        if code in (
            fla.LocalAuthErrorCode.TEMPORARY_LOCKOUT,
            fla.LocalAuthErrorCode.BIOMETRIC_LOCKOUT,
        ):
            return False, "Sensor bloqueado temporalmente por intentos. Usa tu PIN."
        if code == fla.LocalAuthErrorCode.AUTH_IN_PROGRESS:
            return False, "Verificación biométrica en curso..."
        return False, "Sensor no disponible en este momento. Usa tu PIN de 4 dígitos."
    except Exception:
        return False, "No se pudo abrir el sensor biométrico. Usa tu PIN de 4 dígitos."


def autenticar_biometria() -> Tuple[bool, str]:
    """Envoltorio síncrono de compatibilidad; la validación nativa requiere `autenticar_biometria_async`."""
    return False, "Usa tu PIN de 4 dígitos."
