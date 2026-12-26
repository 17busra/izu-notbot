"""AES-256-GCM şifreli durum saklama katmanı.

GitHub Actions üzerinde Public (herkese açık) bir repo kullanıldığında dahi
öğrencinin sınav notlarının dışarıdan okunamaması için diskteki/cache'teki durum
dosyası PBKDF2-HMAC-SHA256 + AES-256-GCM ile şifrelenir.
(Eğer yerel ortamda `cryptography` henüz kurulmamışsa Python standart kütüphanesiyle
PBKDF2-HMAC-SHA256 + SHAKE-256 + HMAC-SHA256 Encrypt-then-MAC yedek şifrelemesini kullanır.)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from notbot.models import GradeSnapshot

try:
    from cryptography.exceptions import InvalidTag as _InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _AESGCM

    _HAS_CRYPTOGRAPHY = True
except ModuleNotFoundError:  # pragma: no cover
    _AESGCM = None  # type: ignore[assignment]
    _InvalidTag = Exception  # type: ignore[assignment]
    _HAS_CRYPTOGRAPHY = False


PBKDF2_ITERATIONS = 200_000
SALT_BYTES = 16
NONCE_BYTES = 12


class StorageError(RuntimeError):
    """Şifreli durum dosyası okunamadığında veya çözülemediğinde fırlatılır."""


@dataclass
class LoadedState:
    """Diskten çözülen durum ve önbellek yaşı bilgisi."""

    snapshot: GradeSnapshot
    saved_at: datetime

    def is_older_than_hours(self, hours: int) -> bool:
        now = datetime.now(timezone.utc)
        saved = (
            self.saved_at
            if self.saved_at.tzinfo is not None
            else self.saved_at.replace(tzinfo=timezone.utc)
        )
        elapsed_hours = (now - saved).total_seconds() / 3600.0
        return elapsed_hours >= hours


def _derive_key(secret: str, salt: bytes, dklen: int = 32) -> bytes:
    if not secret:
        raise StorageError("Şifreleme anahtarı (secret) boş olamaz.")
    return hashlib.pbkdf2_hmac(
        "sha256",
        secret.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
        dklen=dklen,
    )


def _stdlib_etm_encrypt(
    key64: bytes, nonce: bytes, plaintext: bytes, aad: bytes
) -> bytes:
    """Standart kütüphane tabanlı kimlik doğrulamalı şifreleme (Encrypt-then-MAC)."""
    enc_key, mac_key = key64[:32], key64[32:]
    keystream = hashlib.shake_256(enc_key + b":stream:" + nonce).digest(len(plaintext))
    body = bytes(a ^ b for a, b in zip(plaintext, keystream))
    tag = hmac.new(mac_key, aad + nonce + body, hashlib.sha256).digest()
    return body + tag


def _stdlib_etm_decrypt(
    key64: bytes, nonce: bytes, ciphertext: bytes, aad: bytes
) -> bytes:
    if len(ciphertext) < 32:
        raise StorageError("Şifreli veri bozuk (etiket eksik).")
    enc_key, mac_key = key64[:32], key64[32:]
    body, tag = ciphertext[:-32], ciphertext[-32:]
    expected_tag = hmac.new(mac_key, aad + nonce + body, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise StorageError("Şifre çözme doğrulaması başarısız (anahtar yanlış veya veri bozulmuş).")
    keystream = hashlib.shake_256(enc_key + b":stream:" + nonce).digest(len(body))
    return bytes(a ^ b for a, b in zip(body, keystream))


class EncryptedStateStore:
    """Not geçmişini kimlik doğrulamalı şifrelemeyle kaydeder ve geri yükler."""

    def __init__(self, path: Path, secret: str) -> None:
        self.path = Path(path)
        self._secret = secret

    def exists(self) -> bool:
        return self.path.is_file()

    def save(self, snapshot: GradeSnapshot) -> None:
        """Anlık not görüntüsünü şifreleyerek atomik biçimde dosyaya yazar."""
        self.path.parent.mkdir(parents=True, exist_ok=True)

        salt = os.urandom(SALT_BYTES)
        nonce = os.urandom(NONCE_BYTES)
        saved_at = datetime.now(timezone.utc).isoformat()
        plaintext = json.dumps(
            snapshot.to_dict(), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        associated_data = f"notbot-v1:{saved_at}".encode("utf-8")

        if _HAS_CRYPTOGRAPHY and _AESGCM is not None:
            cipher_name = "aes-256-gcm"
            key = _derive_key(self._secret, salt, dklen=32)
            ciphertext = _AESGCM(key).encrypt(nonce, plaintext, associated_data)
        else:
            cipher_name = "pbkdf2-shake256-hmac-etm"
            key64 = _derive_key(self._secret, salt, dklen=64)
            ciphertext = _stdlib_etm_encrypt(key64, nonce, plaintext, associated_data)

        envelope = {
            "version": 1,
            "cipher": cipher_name,
            "saved_at": saved_at,
            "salt": base64.b64encode(salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }

        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        tmp_path.replace(self.path)

    def load(self) -> LoadedState | None:
        """Şifreli durum dosyasını çözer. Dosya yoksa None döner."""
        if not self.exists():
            return None

        try:
            raw_text = self.path.read_text(encoding="utf-8")
            envelope = json.loads(raw_text)
            cipher_name = str(envelope.get("cipher", "aes-256-gcm"))
            saved_at_str = str(envelope["saved_at"])
            salt = base64.b64decode(envelope["salt"])
            nonce = base64.b64decode(envelope["nonce"])
            ciphertext = base64.b64decode(envelope["ciphertext"])
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise StorageError(f"Durum dosyası bozuk veya okunamadı: {self.path}") from exc

        associated_data = f"notbot-v1:{saved_at_str}".encode("utf-8")

        try:
            if cipher_name == "aes-256-gcm":
                if not _HAS_CRYPTOGRAPHY or _AESGCM is None:
                    raise StorageError(
                        "AES-256-GCM durum dosyasını çözmek için 'cryptography' paketi gereklidir."
                    )
                key = _derive_key(self._secret, salt, dklen=32)
                plaintext = _AESGCM(key).decrypt(nonce, ciphertext, associated_data)
            elif cipher_name == "pbkdf2-shake256-hmac-etm":
                key64 = _derive_key(self._secret, salt, dklen=64)
                plaintext = _stdlib_etm_decrypt(
                    key64, nonce, ciphertext, associated_data
                )
            else:
                raise StorageError(f"Desteklenmeyen şifreleme biçimi: {cipher_name}")

            payload = json.loads(plaintext.decode("utf-8"))
        except StorageError:
            raise
        except (_InvalidTag, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StorageError(
                "Durum dosyasının şifresi çözülemedi (şifre değişmiş veya dosya bozulmuş olabilir)."
            ) from exc

        try:
            saved_at = datetime.fromisoformat(saved_at_str)
        except ValueError:
            saved_at = datetime.now(timezone.utc)

        return LoadedState(
            snapshot=GradeSnapshot.from_dict(payload),
            saved_at=saved_at,
        )
