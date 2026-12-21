import base64
import os
import unittest

from encryption import (
    ENCRYPTION_VERSION,
    EncryptionError,
    decrypt_data,
    encrypt_data,
    generate_encryption_key_b64,
    validate_encryption_key,
)


class EncryptionTests(unittest.TestCase):
    def setUp(self):
        self.key = base64.b64encode(os.urandom(32)).decode("ascii")
        self.other_key = base64.b64encode(os.urandom(32)).decode("ascii")

    def test_valid_plaintext_encrypts_and_decrypts(self):
        payload = encrypt_data("hello world", self.key, aad="report:v1|owner:1|report_id:2026-12-20")
        self.assertEqual(payload.version, ENCRYPTION_VERSION)
        self.assertTrue(payload.ciphertext_b64)
        self.assertTrue(payload.nonce_b64)

        plaintext = decrypt_data(
            payload.ciphertext_b64,
            self.key,
            nonce_b64=payload.nonce_b64,
            aad="report:v1|owner:1|report_id:2026-12-20",
            version=payload.version,
        )
        self.assertEqual(plaintext, "hello world")

    def test_different_encryptions_generate_different_nonces_and_ciphertext(self):
        p1 = encrypt_data("same message", self.key, aad="aad")
        p2 = encrypt_data("same message", self.key, aad="aad")
        self.assertNotEqual(p1.nonce_b64, p2.nonce_b64)
        self.assertNotEqual(p1.ciphertext_b64, p2.ciphertext_b64)

    def test_incorrect_key_fails_decryption(self):
        payload = encrypt_data("secret", self.key, aad="aad")
        with self.assertRaises(EncryptionError) as ctx:
            decrypt_data(payload.ciphertext_b64, self.other_key, nonce_b64=payload.nonce_b64, aad="aad")
        self.assertNotIn("secret", str(ctx.exception))
        self.assertNotIn(self.key, str(ctx.exception))

    def test_modified_ciphertext_fails_authentication(self):
        payload = encrypt_data("secret", self.key, aad="aad")
        raw = bytearray(base64.b64decode(payload.ciphertext_b64))
        raw[0] ^= 0x01
        tampered = base64.b64encode(bytes(raw)).decode("ascii")
        with self.assertRaises(EncryptionError):
            decrypt_data(tampered, self.key, nonce_b64=payload.nonce_b64, aad="aad")

    def test_modified_nonce_fails_authentication(self):
        payload = encrypt_data("secret", self.key, aad="aad")
        raw = bytearray(base64.b64decode(payload.nonce_b64))
        raw[0] ^= 0x01
        tampered_nonce = base64.b64encode(bytes(raw)).decode("ascii")
        with self.assertRaises(EncryptionError):
            decrypt_data(payload.ciphertext_b64, self.key, nonce_b64=tampered_nonce, aad="aad")

    def test_modified_aad_fails_authentication(self):
        payload = encrypt_data("secret", self.key, aad="owner:1")
        with self.assertRaises(EncryptionError):
            decrypt_data(payload.ciphertext_b64, self.key, nonce_b64=payload.nonce_b64, aad="owner:2")

    def test_invalid_key_length_is_rejected(self):
        short_key = base64.b64encode(os.urandom(16)).decode("ascii")
        long_key = base64.b64encode(os.urandom(64)).decode("ascii")
        with self.assertRaises(EncryptionError):
            validate_encryption_key(short_key)
        with self.assertRaises(EncryptionError):
            validate_encryption_key(long_key)

    def test_invalid_key_encoding_is_rejected(self):
        with self.assertRaises(EncryptionError):
            validate_encryption_key("not-base64!!!")

    def test_empty_or_invalid_input_is_handled_safely(self):
        with self.assertRaises(EncryptionError):
            encrypt_data("", self.key)
        with self.assertRaises(EncryptionError):
            encrypt_data("ok", "")
        with self.assertRaises(EncryptionError):
            decrypt_data("", self.key, nonce_b64="abc")
        with self.assertRaises(EncryptionError):
            decrypt_data("abc", self.key, nonce_b64="")

    def test_generate_encryption_key_b64_returns_valid_32_byte_key(self):
        key = generate_encryption_key_b64()
        raw = validate_encryption_key(key)
        self.assertEqual(len(raw), 32)


if __name__ == "__main__":
    unittest.main()
