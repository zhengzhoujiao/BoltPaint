"""One-way password hashing, with verification support for legacy accounts."""
import base64
import hashlib
import hmac
import re

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken

from app.config import settings

_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, type=Type.ID)


def _decrypt_legacy(stored_hash: str) -> bytes:
    if not settings.password_encryption_key:
        raise ValueError("Legacy password key is not configured")
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.password_encryption_key.encode()).digest())
    return Fernet(key).decrypt(stored_hash.encode())


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("Password must not be empty")
    return _hasher.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    if not isinstance(stored_hash, str) or not stored_hash or not password:
        return False
    if stored_hash.startswith("$argon2"):
        try:
            return _hasher.verify(stored_hash, password)
        except (VerificationError, InvalidHashError):
            return False
    if re.fullmatch(r"[a-fA-F0-9]{64}", stored_hash):
        return hmac.compare_digest(hashlib.sha256(password.encode()).hexdigest(), stored_hash.lower())
    # Read-only compatibility: new credentials are never encrypted with Fernet.
    if not settings.password_encryption_key:
        return False
    try:
        plain = _decrypt_legacy(stored_hash)
        return hmac.compare_digest(plain, password.encode())
    except (InvalidToken, ValueError, UnicodeError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    if not stored_hash.startswith("$argon2"):
        return True
    return _hasher.check_needs_rehash(stored_hash)


def migrate_legacy_hash(stored_hash: str) -> str:
    """Convert a Fernet credential without returning or logging its plaintext."""
    return hash_password(_decrypt_legacy(stored_hash).decode())
