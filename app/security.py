"""Güvenlik yardımcıları: Argon2id parola özetleme, CSRF, token ve dosya doğrulama."""

import hashlib
import hmac
import re
import secrets
from pathlib import Path

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerifyMismatchError

# Argon2id yapılandırması (OWASP önerilerine uygun dengeli parametreler)
_password_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{3,30}$")
RESERVED_USERNAMES = {
    "admin",
    "administrator",
    "yonetim",
    "root",
    "system",
    "dublajtube",
    "api",
    "static",
    "media",
    "auth",
    "giris",
    "kayit",
    "yukle",
    "kesfet",
    "abonelikler",
    "gecmis",
    "begenilenler",
    "kanalim",
}


def hash_password(plain_password: str) -> str:
    """Parolayı Argon2id algoritması ile güvenli biçimde özetler."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str | None) -> bool:
    """Düz metin parolayı saklanan Argon2id özetiyle doğrular."""
    if not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def generate_token(num_bytes: int = 32) -> str:
    """Kriptografik olarak güvenli rastgele URL-uyumlu token üretir."""
    return secrets.token_urlsafe(num_bytes)


def hash_token(raw_token: str) -> str:
    """Oturum tokenını veritabanında saklamak için SHA-256 ile özetler."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def sign_value(value: str, secret_key: str) -> str:
    """Bir değeri HMAC-SHA256 ile imzalar."""
    sig = hmac.new(
        secret_key.encode("utf-8"),
        value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{value}.{sig}"


def verify_signed_value(signed_value: str, secret_key: str) -> str | None:
    """HMAC-SHA256 imzalı değeri doğrular ve ham değeri döndürür."""
    if not signed_value or "." not in signed_value:
        return None
    value, sig = signed_value.rsplit(".", 1)
    expected_sig = hmac.new(
        secret_key.encode("utf-8"),
        value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if secrets.compare_digest(sig, expected_sig):
        return value
    return None


def constant_time_compare(val_a: str, val_b: str) -> bool:
    """Zamanlama saldırılarına karşı sabit süreli karşılaştırma."""
    return secrets.compare_digest(val_a.encode("utf-8"), val_b.encode("utf-8"))


def validate_username(username: str) -> tuple[bool, str]:
    """Kullanıcı adı kurallarını doğrular."""
    cleaned = username.strip()
    if not USERNAME_PATTERN.match(cleaned):
        return (
            False,
            "Kullanıcı adı 3-30 karakter olmalı ve sadece harf, rakam, alt çizgi (_), tire (-) veya nokta (.) içermelidir.",
        )
    if cleaned.lower() in RESERVED_USERNAMES:
        return False, "Bu kullanıcı adı sistem tarafından ayrılmıştır."
    return True, ""


def validate_password_strength(password: str) -> tuple[bool, str]:
    """Parola güvenlik kurallarını kontrol eder."""
    if len(password) < 8:
        return False, "Parola en az 8 karakter uzunluğunda olmalıdır."
    if len(password) > 128:
        return False, "Parola en fazla 128 karakter olabilir."
    if not any(ch.isalpha() for ch in password):
        return False, "Parola en az bir harf içermelidir."
    if not any(ch.isdigit() for ch in password):
        return False, "Parola en az bir rakam içermelidir."
    return True, ""


def sanitize_extension(filename: str) -> str:
    """Dosya uzantısını güvenli biçimde küçük harf olarak ayıklar."""
    return Path(filename).suffix.lower().strip()


def validate_video_magic(header: bytes, extension: str) -> bool:
    """Video dosyasının başlık baytlarını (magic bytes) kontrol eder."""
    if len(header) < 12:
        return False
    if extension in {".mp4", ".mov"}:
        # ISO Base Media File Format (MP4 / QuickTime MOV) kutu imzaları
        box_type = header[4:8]
        return box_type in {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"}
    if extension == ".webm":
        # EBML / Matroska / WebM başlığı
        return header.startswith(b"\x1a\x45\xdf\xa3")
    return False


def validate_image_magic(header: bytes, extension: str) -> bool:
    """Görsel dosyasının başlık baytlarını (magic bytes) kontrol eder."""
    if len(header) < 12:
        return False
    if extension in {".jpg", ".jpeg"}:
        return header.startswith(b"\xff\xd8\xff")
    if extension == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if extension == ".webp":
        return header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    return False
