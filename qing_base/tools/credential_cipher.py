"""Encrypt credentials with a service-specific key ring supplied by the host."""
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class CredentialCipherError(ValueError):
    """A key ring is missing or the ciphertext cannot be decrypted."""


class CredentialCipher:
    def __init__(self, key_env):
        value = os.environ.get(key_env, '').strip()
        try:
            if not value and (key_file := os.environ.get(f'{key_env}_FILE')):
                value = Path(key_file).read_text(encoding='ascii')
            self._cipher = MultiFernet([Fernet(key.strip()) for key in value.split(',') if key.strip()])
        except (OSError, UnicodeError, TypeError, ValueError):
            raise CredentialCipherError('Invalid or missing credential key ring') from None

    def encrypt(self, value):
        return 'fernet:' + self._cipher.encrypt(value.encode()).decode('ascii')

    def decrypt(self, value):
        if not value or not value.startswith('fernet:'):
            raise CredentialCipherError('Invalid encrypted credential')
        try:
            return self._cipher.decrypt(value.removeprefix('fernet:').encode('ascii')).decode()
        except (InvalidToken, UnicodeError):
            raise CredentialCipherError('Credential cannot be decrypted with the configured key ring') from None
