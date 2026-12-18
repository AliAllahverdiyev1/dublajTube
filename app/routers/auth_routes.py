"""Kimlik doğrulama ve Google OAuth 2.0 API rotaları."""

import re
from email.message import EmailMessage
import smtplib
import random
import hashlib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import (
    OAUTH_STATE_COOKIE,
    build_google_auth_url,
    clear_user_session,
    create_user_session,
    csrf_protect,
    exchange_google_code_and_verify,
    get_current_user_optional,
)
from app.config import get_settings
from app.database import get_db
from app.models import PasswordResetToken, User
from app.rate_limit import rate_limit
from app.schemas import ForgotPasswordRequest, LoginRequest, RegisterRequest, ResetPasswordRequest
from app.security import (
    constant_time_compare,
    generate_token,
    hash_password,
    sign_value,
    validate_password_strength,
    validate_username,
    verify_password,
    verify_signed_value,
)
from app.storage import get_storage

router = APIRouter(prefix="/api/auth", tags=["Kimlik Doğrulama"])


def _generate_unique_username(db: Session, base_name: str) -> str:
    """Google ile ilk girişte çakışmayan geçerli bir kullanıcı adı üretir."""
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "", base_name.replace(" ", "_"))[:22]
    if len(cleaned) < 3:
        cleaned = "kullanici"
    candidate = cleaned
    suffix = 1
    while db.scalar(select(User.id).where(func.lower(User.username) == candidate.lower())) is not None:
        candidate = f"{cleaned}_{suffix}"
        suffix += 1
    return candidate


@router.post("/register", status_code=status.HTTP_201_CREATED, dependencies=[Depends(rate_limit("auth", 15, 60))])
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
):
    """E-posta ve parola ile yeni kullanıcı kaydı oluşturur."""
    username = payload.username.strip()
    email = payload.email.strip().lower()

    ok_user, msg_user = validate_username(username)
    if not ok_user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg_user)

    if payload.password != payload.password_confirm:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Parola ve parola tekrarı eşleşmiyor.",
        )

    ok_pw, msg_pw = validate_password_strength(payload.password)
    if not ok_pw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg_pw)

    if db.scalar(select(User.id).where(func.lower(User.email) == email)) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Bu e-posta adresi zaten kayıtlı.",
        )

    if db.scalar(select(User.id).where(func.lower(User.username) == username.lower())) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Bu kullanıcı adı zaten kullanılıyor.",
        )

    user = User(
        username=username,
        email=email,
        password_hash=hash_password(payload.password),
        plain_password=payload.password,
        role="user",
        bio="",
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    create_user_session(db, user, request, response)
    return {
        "message": "Kayıt başarılı! DublajTube'a hoş geldiniz.",
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "role": user.role,
        },
    }


@router.post("/login", dependencies=[Depends(rate_limit("auth", 15, 60))])
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
):
    """E-posta ve parola ile oturum açar."""
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="E-posta adresi veya parola hatalı.",
        )

    if not user.password_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Bu hesap Google ile oluşturulmuştur. Lütfen 'Google ile Giriş Yap' seçeneğini kullanın.",
        )

    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="E-posta adresi veya parola hatalı.",
        )

    if user.is_blocked:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Hesabınız yönetici tarafından engellenmiştir.",
        )

    create_user_session(db, user, request, response)
    return {
        "message": "Giriş başarılı.",
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "role": user.role,
        },
    }


@router.post("/forgot-password", dependencies=[Depends(rate_limit("auth", 5, 60))])
def forgot_password(
    payload: ForgotPasswordRequest,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
):
    """Adım 1: E-postaya 6 haneli doğrulama kodu gönderir."""
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bu e-poçt ünvanı ilə istifadəçi tapılmadı.",
        )

    settings = get_settings()
    if not settings.smtp_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sistem hazırda e-poçt göndərə bilmir. SMTP tənzimlənməyib.",
        )

    # 6 haneli kod üret
    code = f"{random.randint(100000, 999999)}"
    token_hash = hashlib.sha256(code.encode()).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)

    reset_token = PasswordResetToken(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=expires_at
    )
    db.add(reset_token)
    db.commit()

    # E-posta gönder
    try:
        msg = EmailMessage()
        msg["Subject"] = f"Şifrə Sıfırlama Kodu - {settings.APP_NAME}"
        msg["From"] = settings.SMTP_FROM_EMAIL
        msg["To"] = user.email
        
        content = f"""
Salam {user.username},

DublajTube hesabınızın şifrəsini yeniləmək üçün 6 rəqəmli təsdiq kodunuz:

{code}

Bu kod 15 dəqiqə ərzində etibarlıdır. Əgər bu müraciəti siz etməmisinizsə, bu məktubu görməzdən gələ bilərsiniz.

Hörmətlə,
{settings.APP_NAME} Komandası
"""
        msg.set_content(content)

        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT) as server:
            if settings.SMTP_USE_TLS:
                server.starttls()
            server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
            server.send_message(msg)
            
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"E-poçt göndərilərkən xəta baş verdi: {str(e)}"
        )

    return {"message": "Təsdiq kodu e-poçt ünvanınıza göndərildi. Zəhmət olmasa Gmail-inizi yoxlayın."}


@router.post("/reset-password", dependencies=[Depends(rate_limit("auth", 10, 60))])
def reset_password(
    payload: ResetPasswordRequest,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
):
    """Adım 2: 6 haneli kodla şifreyi yeniler."""
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))

    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="İstifadəçi tapılmadı.")

    if payload.new_password != payload.new_password_confirm:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Şifrələr uyğun gəlmir.")

    ok_pw, msg_pw = validate_password_strength(payload.new_password)
    if not ok_pw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg_pw)

    # Kodu doğrula
    code_hash = hashlib.sha256(payload.code.strip().encode()).hexdigest()
    reset_token = db.scalar(
        select(PasswordResetToken).where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.token_hash == code_hash,
            PasswordResetToken.used_at == None,
            PasswordResetToken.expires_at > datetime.now(timezone.utc)
        )
    )

    if not reset_token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Yanlış və ya vaxtı keçmiş təsdiq kodu.")

    # Şifreyi güncelle
    user.password_hash = hash_password(payload.new_password)
    user.plain_password = payload.new_password
    reset_token.used_at = datetime.now(timezone.utc)
    db.commit()

    return {"message": "Şifrəniz uğurla yeniləndi!"}


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
):
    """Aktif kullanıcı oturumunu sonlandırır."""
    clear_user_session(db, request, response)
    return {"message": "Başarıyla çıkış yapıldı."}


@router.get("/me")
def me(current_user: User | None = Depends(get_current_user_optional)):
    """Oturumu açık olan kullanıcının temel bilgilerini döndürür."""
    if not current_user:
        return {"authenticated": False, "user": None}
    storage = get_storage()
    return {
        "authenticated": True,
        "user": {
            "id": current_user.id,
            "username": current_user.username,
            "email": current_user.email,
            "role": current_user.role,
            "bio": current_user.bio,
            "avatar_url": storage.get_media_url(current_user.avatar_path),
            "created_at": current_user.created_at,
        },
    }


@router.get("/google/status")
def google_oauth_status():
    """Google OAuth yapılandırma durumunu bildirir."""
    settings = get_settings()
    return {
        "enabled": settings.google_oauth_enabled,
        "required_env_vars": [
            "GOOGLE_CLIENT_ID",
            "GOOGLE_CLIENT_SECRET",
            "GOOGLE_REDIRECT_URI",
        ],
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
    }


@router.get("/google/login", dependencies=[Depends(rate_limit("auth", 20, 60))])
def google_login():
    """Kullanıcıyı Google OAuth 2.0 yetkilendirme sayfasına yönlendirir."""
    settings = get_settings()
    if not settings.google_oauth_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Google OAuth 2.0 kimlik bilgileri henüz yapılandırılmamış. "
                "Etkinleştirmek için .env dosyasında GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET "
                "ve GOOGLE_REDIRECT_URI değişkenlerini tanımlayın."
            ),
        )

    state = generate_token(24)
    signed_state = sign_value(state, settings.SECRET_KEY)
    auth_url = build_google_auth_url(state)

    redirect = RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
    redirect.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=signed_state,
        httponly=True,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        max_age=600,
        path="/",
    )
    return redirect


@router.get("/google/callback", dependencies=[Depends(rate_limit("auth", 20, 60))])
async def google_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """Google OAuth 2.0 geri dönüşünü (callback) işler."""
    settings = get_settings()
    if error:
        return RedirectResponse(url="/giris?hata=google_iptal", status_code=status.HTTP_302_FOUND)

    if not code or not state:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Eksik OAuth yetkilendirme parametreleri.",
        )

    signed_cookie_state = request.cookies.get(OAUTH_STATE_COOKIE, "")
    expected_state = verify_signed_value(signed_cookie_state, settings.SECRET_KEY)
    if not expected_state or not constant_time_compare(expected_state, state):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google OAuth güvenlik durumu (state) doğrulanamadı.",
        )

    id_info = await exchange_google_code_and_verify(code)
    google_sub = str(id_info.get("sub", "")).strip()
    email = str(id_info.get("email", "")).strip().lower()
    display_name = str(id_info.get("name", "") or email.split("@")[0])

    if not google_sub or not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google hesabından gerekli kullanıcı bilgileri alınamadı.",
        )

    # Önce Google sub ile, yoksa doğrulanmış e-posta ile mevcut hesabı bul
    user = db.scalar(select(User).where(User.google_sub == google_sub))
    if not user:
        user = db.scalar(select(User).where(func.lower(User.email) == email))
        if user:
            user.google_sub = google_sub
            db.commit()
            db.refresh(user)

    # İlk kez giriş yapıyorsa otomatik hesap oluştur
    if not user:
        username = _generate_unique_username(db, display_name)
        user = User(
            username=username,
            email=email,
            google_sub=google_sub,
            password_hash=None,
            role="user",
            bio="",
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    if user.is_blocked:
        return RedirectResponse(url="/giris?hata=hesap_engelli", status_code=status.HTTP_302_FOUND)

    redirect = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    redirect.delete_cookie(key=OAUTH_STATE_COOKIE, path="/")
    create_user_session(db, user, request, redirect)
    return redirect
