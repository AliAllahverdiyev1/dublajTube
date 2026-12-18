"""Uygulama yapılandırma ayarları.

Tüm gizli anahtarlar, veritabanı bağlantısı, depolama ve OAuth ayarları
ortam değişkenlerinden (.env) güvenli biçimde okunur.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


# Proje kök dizini
BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Pydantic tabanlı uygulama ayarları."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Uygulama ayarları
    APP_NAME: str = "DublajTube"
    APP_ENV: Literal["development", "production", "test"] = "development"
    DEBUG: bool = True
    BASE_URL: str = "http://127.0.0.1:8000"

    # Güvenlik ayarları
    SECRET_KEY: str = Field(
        default="dev-only-insecure-key-change-in-production-32chars",
        min_length=16,
    )
    SESSION_COOKIE_NAME: str = "dublajtube_session"
    CSRF_COOKIE_NAME: str = "dublajtube_csrf"
    SESSION_EXPIRE_DAYS: int = 14
    COOKIE_SECURE: bool = False

    # Veritabanı
    DATABASE_URL: str = f"sqlite:///{(BASE_DIR / 'data' / 'dublajtube.db').as_posix()}"

    # Depolama (local veya r2)
    STORAGE_BACKEND: Literal["local", "r2"] = "local"
    LOCAL_STORAGE_DIR: str = str(BASE_DIR / "storage")
    R2_ACCOUNT_ID: str = ""
    R2_ACCESS_KEY_ID: str = ""
    R2_SECRET_ACCESS_KEY: str = ""
    R2_BUCKET_NAME: str = "dublajtube-media"
    R2_PUBLIC_BASE_URL: str = ""

    # Yükleme limitleri (MB)
    MAX_VIDEO_SIZE_MB: int = 250
    MAX_THUMBNAIL_SIZE_MB: int = 5
    MAX_AVATAR_SIZE_MB: int = 3

    # Google OAuth 2.0
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = "http://127.0.0.1:8000/api/auth/google/callback"

    # İlk yönetici kurulumu (sadece CLI kurulum komutu için)
    INITIAL_ADMIN_USERNAME: str = ""
    INITIAL_ADMIN_EMAIL: str = ""
    INITIAL_ADMIN_PASSWORD: str = ""

    # E-posta (SMTP) Ayarları - Şifre sıfırlama e-postaları için
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = ""
    SMTP_USE_TLS: bool = True

    # Hız sınırlama
    RATE_LIMIT_ENABLED: bool = True

    @property
    def smtp_enabled(self) -> bool:
        """SMTP e-posta ayarlarının tanımlı olup olmadığını döndürür."""
        return bool(
            self.SMTP_HOST.strip()
            and self.SMTP_USERNAME.strip()
            and self.SMTP_PASSWORD.strip()
            and self.SMTP_FROM_EMAIL.strip()
        )

    @property
    def max_video_bytes(self) -> int:
        return self.MAX_VIDEO_SIZE_MB * 1024 * 1024

    @property
    def max_thumbnail_bytes(self) -> int:
        return self.MAX_THUMBNAIL_SIZE_MB * 1024 * 1024

    @property
    def max_avatar_bytes(self) -> int:
        return self.MAX_AVATAR_SIZE_MB * 1024 * 1024

    @property
    def google_oauth_enabled(self) -> bool:
        """Google OAuth kimlik bilgilerinin tanımlı olup olmadığını döndürür."""
        return bool(self.GOOGLE_CLIENT_ID.strip() and self.GOOGLE_CLIENT_SECRET.strip())

    @property
    def is_sqlite(self) -> bool:
        return self.DATABASE_URL.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    """Önbelleklenmiş ayar örneğini döndürür."""
    return Settings()
