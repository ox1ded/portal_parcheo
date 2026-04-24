import json
import os

try:
    import keyring
    _KEYRING_OK = True
except Exception:
    _KEYRING_OK = False


# Archivo fallback usado SOLO para desarrollo cuando keyring no está disponible.
# En producción SIEMPRE debe usarse keyring (Windows Credential Manager / macOS Keychain / etc.)
_FALLBACK_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".dev_credentials.json",
)


def _load_fallback():
    if not os.path.exists(_FALLBACK_PATH):
        return {}
    try:
        with open(_FALLBACK_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_fallback(data):
    with open(_FALLBACK_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f)


def save_credential(service: str, username: str, password: str) -> bool:
    if _KEYRING_OK:
        try:
            keyring.set_password(service, username, password)
            return True
        except Exception:
            pass
    data = _load_fallback()
    data[f"{service}::{username}"] = password
    _save_fallback(data)
    return True


def get_credential(service: str, username: str):
    if _KEYRING_OK:
        try:
            value = keyring.get_password(service, username)
            if value is not None:
                return value
        except Exception:
            pass
    data = _load_fallback()
    return data.get(f"{service}::{username}")


def delete_credential(service: str, username: str) -> bool:
    if _KEYRING_OK:
        try:
            keyring.delete_password(service, username)
            return True
        except Exception:
            pass
    data = _load_fallback()
    key = f"{service}::{username}"
    if key in data:
        del data[key]
        _save_fallback(data)
    return True