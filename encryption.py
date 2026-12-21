"""Encryption utilities for Report Manager (Phase 3).

Implements AES-256-GCM authenticated encryption for sensitive report content.
This module must never log or expose keys, plaintext, ciphertext, or nonces.
"""

from __future__ import annotations

import base64
import binascii
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# AES-256 key size in bytes.
KEY_SIZE_BYTES = 32
# AES-GCM standard nonce size in bytes.
NONCE_SIZE_BYTES = 12
# Version tag stored with encrypted records for future key-rotation support.
ENCRYPTION_VERSION = "v1"


class EncryptionError(ValueError):
    """Raised for safe encryption/decryption/validation failures."""


@dataclass(frozen=True)
class EncryptedPayload:
    """Structured encrypted payload for storage."""

    ciphertext_b64: str
    nonce_b64: str
    version: str = ENCRYPTION_VERSION


def _decode_base64_field(value: str, *, field_name: str) -> bytes:
    """Decode a base64-encoded field into bytes with safe errors."""

    if not isinstance(value, str) or not value.strip():
        raise EncryptionError(f"{field_name} is required.")

    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise EncryptionError(f"{field_name} must be valid base64.") from exc

    if not decoded:
        raise EncryptionError(f"{field_name} must not be empty.")
    return decoded


def validate_encryption_key(key: str | bytes | bytearray) -> bytes:
    """Validate and normalize an AES-256 encryption key.

    Accepts raw bytes (length 32) or a base64-encoded string that decodes to
    32 bytes. Returns the raw key bytes.
    """

    if isinstance(key, (bytes, bytearray)):
        raw = bytes(key)
    elif isinstance(key, str):
        raw = _decode_base64_field(key, field_name="ENCRYPTION_KEY")
    else:
        raise EncryptionError("ENCRYPTION_KEY must be bytes or a base64-encoded string.")

    if len(raw) != KEY_SIZE_BYTES:
        raise EncryptionError("ENCRYPTION_KEY must decode to exactly 32 bytes (AES-256).")

    return raw


def _normalize_aad(aad: str | bytes | None) -> bytes | None:
    if aad is None:
        return None
    if isinstance(aad, bytes):
        return aad
    if isinstance(aad, str):
        return aad.encode("utf-8")
    raise EncryptionError("Associated data must be a string, bytes, or None.")


def encrypt_data(
    plaintext: str,
    key: str | bytes | bytearray,
    *,
    aad: str | bytes | None = None,
) -> EncryptedPayload:
    """Encrypt plaintext using AES-256-GCM.

    A cryptographically secure random nonce is generated for every call.
    """

    if not isinstance(plaintext, str):
        raise EncryptionError("Plaintext must be a string.")
    if plaintext == "":
        raise EncryptionError("Plaintext must not be empty.")

    key_bytes = validate_encryption_key(key)
    nonce = os.urandom(NONCE_SIZE_BYTES)
    aad_bytes = _normalize_aad(aad)

    try:
        ciphertext = AESGCM(key_bytes).encrypt(nonce, plaintext.encode("utf-8"), aad_bytes)
    except Exception as exc:  # pragma: no cover - defensive
        raise EncryptionError("Failed to encrypt data.") from exc

    return EncryptedPayload(
        ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
        nonce_b64=base64.b64encode(nonce).decode("ascii"),
        version=ENCRYPTION_VERSION,
    )


def decrypt_data(
    ciphertext_b64: str,
    key: str | bytes | bytearray,
    *,
    nonce_b64: str,
    aad: str | bytes | None = None,
    version: str | None = ENCRYPTION_VERSION,
) -> str:
    """Decrypt AES-256-GCM ciphertext and return plaintext.

    Authentication is enforced by AES-GCM; modified ciphertext/nonce/AAD fails.
    """

    if version not in (None, ENCRYPTION_VERSION):
        raise EncryptionError("Unsupported encryption version.")

    key_bytes = validate_encryption_key(key)
    ciphertext = _decode_base64_field(ciphertext_b64, field_name="Ciphertext")
    nonce = _decode_base64_field(nonce_b64, field_name="Nonce")

    if len(nonce) != NONCE_SIZE_BYTES:
        raise EncryptionError("Nonce must decode to exactly 12 bytes (AES-GCM).")

    aad_bytes = _normalize_aad(aad)

    try:
        plaintext_bytes = AESGCM(key_bytes).decrypt(nonce, ciphertext, aad_bytes)
    except InvalidTag as exc:
        # Wrong key, modified ciphertext/nonce, or wrong AAD.
        raise EncryptionError("Encrypted data could not be authenticated.") from exc
    except Exception as exc:  # pragma: no cover - defensive
        raise EncryptionError("Failed to decrypt data.") from exc

    try:
        return plaintext_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EncryptionError("Decrypted data is not valid UTF-8 text.") from exc


def generate_encryption_key_b64() -> str:
    """Generate a new random 32-byte AES-256 key encoded as base64.

    This helper is for local setup/documentation workflows; it does not print
    or persist the key automatically.
    """

    return base64.b64encode(os.urandom(KEY_SIZE_BYTES)).decode("ascii")
