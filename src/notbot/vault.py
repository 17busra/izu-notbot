"""Çoklu kullanıcı kayıtlarını AES-256-GCM ile şifreleyerek saklayan kasa (Vault).

Özellikler:
- WhatsApp ve Telegram üzerinden bota e-posta/şifre yazarak kayıt olan kullanıcıların
  kimlik bilgilerini ve son bilinen not tablolarını tek bir şifreli kasada (vault.enc) tutar.
- Thread-safe (eşzamanlı mesaj dinleyici ve 5 dakikalık arka plan kontrolcüsü ile uyumlu).
- Bulut konteynerleri (Hugging Face Spaces / Render) yeniden başlatıldığında kayıtların
  silinmemesi için şifreli kasayı isteğe bağlı olarak gizli bir GitHub Gist üzerinde yedekler.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from notbot.models import GradeSnapshot
from notbot.storage import (
    NONCE_BYTES,
    SALT_BYTES,
    StorageError,
    _AESGCM,
    _HAS_CRYPTOGRAPHY,
    _InvalidTag,
    _derive_key,
    _stdlib_etm_decrypt,
    _stdlib_etm_encrypt,
)

logger = logging.getLogger("notbot.vault")

GIST_VAULT_FILENAME = "izu_notbot_vault.enc.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class RegisteredUser:
    """Bota sohbet üzerinden kayıt olmuş tek bir öğrencinin şifreli profil kaydı."""

    user_id: str  # Örn: "whatsapp:905326275012" veya "telegram:123456789"
    platform: str  # "whatsapp" | "telegram"
    recipient_id: str  # WhatsApp için "905326275012", Telegram için chat_id
    izu_email: str
    izu_password: str
    registered_at: str = field(default_factory=_utc_now_iso)
    last_checked_at: str | None = None
    last_user_message_at: str | None = field(default_factory=_utc_now_iso)
    consecutive_auth_failures: int = 0
    paused_due_to_auth: bool = False
    pending_action: str = ""  # "" | "verify" | "refresh"
    snapshot: GradeSnapshot | None = None

    def is_within_24h_window(self) -> bool:
        """Meta WhatsApp Cloud API 24 saatlik ücretsiz metin penceresi açık mı?"""
        if not self.last_user_message_at:
            return False
        try:
            last_dt = datetime.fromisoformat(self.last_user_message_at)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            elapsed_hours = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600.0
            # Güvenli marj: 23.5 saat içinde serbest metin, sonrasında şablon (template) kullan
            return elapsed_hours < 23.5
        except ValueError:
            return False

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "platform": self.platform,
            "recipient_id": self.recipient_id,
            "izu_email": self.izu_email,
            "izu_password": self.izu_password,
            "registered_at": self.registered_at,
            "last_checked_at": self.last_checked_at,
            "last_user_message_at": self.last_user_message_at,
            "consecutive_auth_failures": self.consecutive_auth_failures,
            "paused_due_to_auth": self.paused_due_to_auth,
            "pending_action": self.pending_action,
            "snapshot": self.snapshot.to_dict() if self.snapshot is not None else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RegisteredUser:
        snap_raw = data.get("snapshot")
        return cls(
            user_id=str(data["user_id"]),
            platform=str(data["platform"]),
            recipient_id=str(data["recipient_id"]),
            izu_email=str(data["izu_email"]),
            izu_password=str(data["izu_password"]),
            registered_at=str(data.get("registered_at") or _utc_now_iso()),
            last_checked_at=data.get("last_checked_at"),
            last_user_message_at=data.get("last_user_message_at"),
            consecutive_auth_failures=int(data.get("consecutive_auth_failures", 0)),
            paused_due_to_auth=bool(data.get("paused_due_to_auth", False)),
            pending_action=str(data.get("pending_action", "")),
            snapshot=GradeSnapshot.from_dict(snap_raw) if isinstance(snap_raw, dict) else None,
        )


class EncryptedUserVault:
    """Tüm kullanıcı kayıtlarını AES-256-GCM şifreli olarak diskte ve opsiyonel Gist'te yönetir."""

    def __init__(
        self,
        path: Path,
        secret: str,
        *,
        gist_id: str = "",
        gist_token: str = "",
        http_session: requests.Session | None = None,
    ) -> None:
        if not secret or len(secret.strip()) < 8:
            raise StorageError(
                "VAULT_SECRET en az 8 karakter uzunluğunda güçlü bir parola olmalıdır."
            )
        self.path = Path(path)
        self._secret = secret.strip()
        self._gist_id = gist_id.strip()
        self._gist_token = gist_token.strip()
        self._http = http_session or requests.Session()
        self._lock = threading.RLock()
        self._users: dict[str, RegisteredUser] = {}
        self._pending_emails: dict[str, str] = {}
        self._loaded = False

    @property
    def cloud_backup_enabled(self) -> bool:
        return bool(self._gist_id and self._gist_token)

    def _encrypt_payload(self, payload_obj: dict[str, Any]) -> str:
        salt = os.urandom(SALT_BYTES)
        nonce = os.urandom(NONCE_BYTES)
        saved_at = _utc_now_iso()
        plaintext = json.dumps(
            payload_obj, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        aad = f"notbot-vault-v1:{saved_at}".encode("utf-8")

        if _HAS_CRYPTOGRAPHY and _AESGCM is not None:
            cipher_name = "aes-256-gcm"
            key = _derive_key(self._secret, salt, dklen=32)
            ciphertext = _AESGCM(key).encrypt(nonce, plaintext, aad)
        else:
            cipher_name = "pbkdf2-shake256-hmac-etm"
            key64 = _derive_key(self._secret, salt, dklen=64)
            ciphertext = _stdlib_etm_encrypt(key64, nonce, plaintext, aad)

        envelope = {
            "version": 1,
            "cipher": cipher_name,
            "saved_at": saved_at,
            "salt": base64.b64encode(salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }
        return json.dumps(envelope, indent=2)

    def _decrypt_payload(self, raw_envelope: str) -> dict[str, Any]:
        try:
            envelope = json.loads(raw_envelope)
            cipher_name = str(envelope.get("cipher", "aes-256-gcm"))
            saved_at = str(envelope["saved_at"])
            salt = base64.b64decode(envelope["salt"])
            nonce = base64.b64decode(envelope["nonce"])
            ciphertext = base64.b64decode(envelope["ciphertext"])
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            raise StorageError("Şifreli kullanıcı kasası zarfı bozuk.") from exc

        aad = f"notbot-vault-v1:{saved_at}".encode("utf-8")
        try:
            if cipher_name == "aes-256-gcm":
                if not _HAS_CRYPTOGRAPHY or _AESGCM is None:
                    raise StorageError(
                        "AES-256-GCM kasasını çözmek için 'cryptography' paketi gereklidir."
                    )
                key = _derive_key(self._secret, salt, dklen=32)
                plaintext = _AESGCM(key).decrypt(nonce, ciphertext, aad)
            elif cipher_name == "pbkdf2-shake256-hmac-etm":
                key64 = _derive_key(self._secret, salt, dklen=64)
                plaintext = _stdlib_etm_decrypt(key64, nonce, ciphertext, aad)
            else:
                raise StorageError(f"Bilinmeyen şifreleme algoritması: {cipher_name}")
            return json.loads(plaintext.decode("utf-8"))
        except StorageError:
            raise
        except (_InvalidTag, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StorageError(
                "Kullanıcı kasası şifresi çözülemedi (VAULT_SECRET uyuşmuyor)."
            ) from exc

    def _pull_from_gist(self) -> str | None:
        if not self.cloud_backup_enabled:
            return None
        try:
            resp = self._http.get(
                f"https://api.github.com/gists/{self._gist_id}",
                headers={
                    "Authorization": f"Bearer {self._gist_token}",
                    "Accept": "application/vnd.github+json",
                },
                timeout=15,
            )
            if resp.status_code >= 400:
                logger.warning("Bulut Gist yedeği okunamadı (HTTP %d).", resp.status_code)
                return None
            files = resp.json().get("files", {}) or {}
            file_obj = files.get(GIST_VAULT_FILENAME)
            if isinstance(file_obj, dict) and file_obj.get("content"):
                content = str(file_obj["content"]).strip()
                if content.startswith("{") and "ciphertext" in content:
                    return content
        except Exception as exc:
            logger.warning("Bulut Gist bağlantı uyarısı: %s", exc)
        return None

    def _push_to_gist(self, encrypted_json: str) -> None:
        if not self.cloud_backup_enabled:
            return
        try:
            resp = self._http.patch(
                f"https://api.github.com/gists/{self._gist_id}",
                headers={
                    "Authorization": f"Bearer {self._gist_token}",
                    "Accept": "application/vnd.github+json",
                },
                json={
                    "files": {
                        GIST_VAULT_FILENAME: {
                            "content": encrypted_json,
                        }
                    }
                },
                timeout=15,
            )
            if resp.status_code >= 400:
                logger.warning("Bulut Gist yedeği güncellenemedi (HTTP %d).", resp.status_code)
        except Exception as exc:
            logger.warning("Bulut Gist yazma uyarısı: %s", exc)

    def load(self) -> None:
        """Kasayı yerel diskten veya (konteyner sıfırlandıysa) şifreli bulut Gist yedeğinden yükler."""
        with self._lock:
            raw_text: str | None = None
            if self.path.is_file():
                raw_text = self.path.read_text(encoding="utf-8")
            else:
                raw_text = self._pull_from_gist()
                if raw_text:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self.path.write_text(raw_text, encoding="utf-8")
                    logger.info("☁️ Şifreli kullanıcı kasası bulut yedeğinden geri yüklendi.")

            if not raw_text:
                self._users = {}
                self._pending_emails = {}
                self._loaded = True
                return

            payload = self._decrypt_payload(raw_text)
            users_raw = payload.get("users", {}) or {}
            self._users = {
                uid: RegisteredUser.from_dict(udata)
                for uid, udata in users_raw.items()
                if isinstance(udata, dict)
            }
            pending_raw = payload.get("pending_emails", {}) or {}
            self._pending_emails = {
                str(k): str(v) for k, v in pending_raw.items() if k and v
            }
            self._loaded = True

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()

    def _persist_locked(self) -> None:
        payload = {
            "users": {uid: user.to_dict() for uid, user in self._users.items()},
            "pending_emails": dict(self._pending_emails),
        }
        encrypted_json = self._encrypt_payload(payload)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(encrypted_json, encoding="utf-8")
        tmp_path.replace(self.path)
        self._push_to_gist(encrypted_json)

    def upsert_user(self, user: RegisteredUser) -> None:
        """Kullanıcıyı ekler veya günceller ve şifreli kasayı kaydeder."""
        with self._lock:
            self._ensure_loaded()
            self._users[user.user_id] = user
            self._persist_locked()

    def remove_user(self, user_id: str) -> bool:
        """Kullanıcı kaydını ve şifresini kasadan kalıcı olarak siler."""
        with self._lock:
            self._ensure_loaded()
            if user_id not in self._users:
                return False
            del self._users[user_id]
            self._persist_locked()
            return True

    def get_user(self, user_id: str) -> RegisteredUser | None:
        with self._lock:
            self._ensure_loaded()
            return self._users.get(user_id)

    def touch_user_message_time(self, user_id: str) -> None:
        """Kullanıcıdan yeni mesaj geldiğinde 24 saatlik pencere zamanını günceller."""
        with self._lock:
            self._ensure_loaded()
            user = self._users.get(user_id)
            if user is not None:
                user.last_user_message_at = _utc_now_iso()
                self._persist_locked()

    def set_pending_email(self, user_id: str, email: str) -> None:
        with self._lock:
            self._ensure_loaded()
            self._pending_emails[user_id] = email
            self._persist_locked()

    def pop_pending_email(self, user_id: str) -> str | None:
        with self._lock:
            self._ensure_loaded()
            email = self._pending_emails.pop(user_id, None)
            if email is not None:
                self._persist_locked()
            return email

    def list_active_users(self) -> list[RegisteredUser]:
        with self._lock:
            self._ensure_loaded()
            return [u for u in self._users.values() if not u.paused_due_to_auth]

    def total_users_count(self) -> int:
        with self._lock:
            self._ensure_loaded()
            return len(self._users)
