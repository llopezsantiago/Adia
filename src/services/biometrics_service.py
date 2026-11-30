# src/services/biometrics_service.py
"""Servicio de autenticación biométrica (Huella Dactilar / Face Unlock) para Adia Mobile.

Permite verificar la identidad del usuario activo utilizando el sensor biométrico del
dispositivo con fallback automático y seguro a PIN numérico.
"""

from typing import Tuple
from src.core.session import SessionManager


def es_biometria_soportada() -> bool:
    """Verifica si la autenticación biométrica nativa está disponible en el build actual."""
    # Mientras no se empaquete el plugin nativo local_auth de Flutter,
    # se reporta False para no mostrar botones de huella inactivos en el APK.
    return False


def autenticar_biometria() -> Tuple[bool, str]:
    """Ejecuta la validación biométrica contra el hardware del dispositivo o servicio seguro.

    Retorna una tupla (exito: bool, mensaje: str).
    """
    if not SessionManager.es_huella_habilitada():
        return False, "⚠️ La biometría se encuentra desactivada en los ajustes."

    sesion = SessionManager.obtener_sesion()
    if not sesion:
        return False, "⚠️ No hay una sesión activa para autenticar."

    # Por seguridad, mientras no se integre el plugin nativo de hardware local_auth de Flutter,
    # se exige el PIN numérico de 4 dígitos para evitar accesos no autorizados por bypass.
    return False, "⚠️ Sensor biométrico en espera. Ingrese su PIN de 4 dígitos."
