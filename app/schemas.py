"""Pydantic doğrulama ve yanıt şemaları."""

from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.constants import LANGUAGE_PAIRS, VIDEO_CATEGORIES


class RegisterRequest(BaseModel):
    """Yeni kullanıcı kayıt isteği."""

    username: str = Field(..., min_length=3, max_length=30)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    password_confirm: str = Field(..., min_length=8, max_length=128)
    recovery_pin: str = Field("000000", min_length=6, max_length=6, pattern="^[0-9]{6}$")


class LoginRequest(BaseModel):
    """E-posta ve parola ile giriş isteği."""

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
    """Şifre sıfırlama (Şifremi Unutdum) isteği."""

    username_or_email: str = Field(..., min_length=2, max_length=255)
    recovery_pin: str = Field(..., min_length=6, max_length=6, pattern="^[0-9]{6}$")
    new_password: str = Field(..., min_length=8, max_length=128)
    new_password_confirm: str = Field(..., min_length=8, max_length=128)


class AdminResetPasswordRequest(BaseModel):
    """Yönetici tarafından kullanıcı şifresini manuel değiştirme isteği."""

    new_password: str = Field(..., min_length=8, max_length=128)


class ProfileUpdateRequest(BaseModel):
    """Profil bilgilerini güncelleme isteği."""

    username: str = Field(..., min_length=3, max_length=30)
    bio: str = Field(default="", max_length=500)


class VideoUpdateRequest(BaseModel):
    """Video meta verilerini güncelleme isteği."""

    title: str = Field(..., min_length=2, max_length=150)
    description: str = Field(default="", max_length=5000)
    category: str = Field(..., min_length=2, max_length=50)
    language_pair: str = Field(..., min_length=2, max_length=60)

    @field_validator("category")
    @classmethod
    def check_category(cls, value: str) -> str:
        if value not in VIDEO_CATEGORIES:
            raise ValueError("Geçersiz video kategorisi.")
        return value

    @field_validator("language_pair")
    @classmethod
    def check_language_pair(cls, value: str) -> str:
        if value not in LANGUAGE_PAIRS:
            raise ValueError("Geçersiz dil çifti.")
        return value


class CommentCreateRequest(BaseModel):
    """Yeni yorum ekleme isteği."""

    content: str = Field(..., min_length=1, max_length=1000)

    @field_validator("content")
    @classmethod
    def strip_and_validate(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Yorum metni boş olamaz.")
        return cleaned


class AdminRoleUpdateRequest(BaseModel):
    """Yönetici rol güncelleme isteği."""

    role: str = Field(..., pattern="^(user|admin)$")


class AdminBlockUpdateRequest(BaseModel):
    """Yönetici kullanıcı engelleme/açma isteği."""

    is_blocked: bool


class UserPublicOut(BaseModel):
    """Genel kullanıcı/kanal özeti."""

    id: int
    username: str
    role: str
    bio: str
    avatar_url: str | None = None
    created_at: datetime


class CommentOut(BaseModel):
    """Yorum yanıt şeması."""

    id: int
    video_id: int
    user_id: int
    username: str
    avatar_url: str | None = None
    content: str
    created_at: datetime
    can_delete: bool = False
