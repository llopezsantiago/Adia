# src/core/security.py
"""Módulo de seguridad criptográfica y hashing para autenticación y RBAC en Adia Mobile.

Utiliza exclusivamente la biblioteca estándar de Python (hashlib, hmac, secrets)
para garantizar compatibilidad total sin dependencias compiladas (C/C++) en entornos
de escritorio y empaquetado móvil Android (APK).
"""

import hashlib
import hmac
import secrets

# Iteraciones recomendadas por OWASP para PBKDF2-HMAC-SHA256
_ITERACIONES_PBKDF2 = 100_000
_ALFABETO_CODIGO = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # Sin 0, O, 1, I para evitar ambigüedades


def hash_secret(secret: str, salt: str | None = None) -> str:
    """Genera un hash seguro utilizando PBKDF2-HMAC-SHA256 con sal aleatoria.

    Retorna una cadena en formato: '{salt}${hash_hex}'
    """
    if not secret:
        raise ValueError("El secreto a hashear no puede estar vacío.")

    if not salt:
        salt = secrets.token_hex(16)

    dk = hashlib.pbkdf2_hmac(
        "sha256",
        secret.encode("utf-8"),
        salt.encode("utf-8"),
        _ITERACIONES_PBKDF2,
    )
    return f"{salt}${dk.hex()}"


def verify_secret(secret: str, stored_hash: str) -> bool:
    """Verifica si un secreto coincide con el hash almacenado usando comparación en tiempo constante."""
    if not secret or not stored_hash or "$" not in stored_hash:
        return False

    try:
        salt, expected_hash = stored_hash.split("$", 1)
        actual_hash = hashlib.pbkdf2_hmac(
            "sha256",
            secret.encode("utf-8"),
            salt.encode("utf-8"),
            _ITERACIONES_PBKDF2,
        ).hex()
        return hmac.compare_digest(actual_hash, expected_hash)
    except Exception:
        return False


def hash_password(password: str) -> str:
    """Hashea una contraseña de administrador."""
    return hash_secret(password.strip())


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifica la contraseña de administrador."""
    return verify_secret(password.strip(), stored_hash)


def hash_pin(pin: str) -> str:
    """Hashea un PIN de operador/empleado (normalmente 4 dígitos numéricos)."""
    return hash_secret(str(pin).strip())


def verify_pin(pin: str, stored_hash: str) -> bool:
    """Verifica el PIN de un empleado."""
    return verify_secret(str(pin).strip(), stored_hash)


def generar_codigo_negocio(prefijo: str = "ADIA", longitud_aleatoria: int = 4) -> str:
    """Genera un código único y legible para vinculación de personal.

    Ejemplo: 'ADIA-7K8M'
    """
    aleatorio = "".join(secrets.choice(_ALFABETO_CODIGO) for _ in range(longitud_aleatoria))
    return f"{prefijo}-{aleatorio}"


def generar_token_sesion() -> str:
    """Genera un token seguro y único de sesión local (32 bytes urlsafe)."""
    return secrets.token_urlsafe(32)


def normalizar_texto(texto: str) -> str:
    """Elimina acentos, diacríticos, espacios duplicados y convierte a minúsculas para matching tolerante."""
    import unicodedata
    if not texto:
        return ""
    t = unicodedata.normalize("NFKD", str(texto).strip().lower())
    return "".join(c for c in t if not unicodedata.combining(c))

