"""Kimlik doğrulama, oturum yönetimi, CSRF koruması ve Google OAuth 2.0."""

from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from fastapi import Depends, HTTPException, Request, Response, status
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import User, UserSession, utc_now
from app.rate_limit import get_client_ip
from app.security import (
    constant_time_compare,
    generate_token,
    hash_token,
    sign_value,
    verify_signed_value,
)

GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
OAUTH_STATE_COOKIE = "dublajtube_oauth_state"


def _ensure_aware(dt: datetime) -> datetime:
    """SQLite'tan gelen naive datetime değerlerini UTC aware hale getirir."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def issue_csrf_cookie(response: Response, raw_csrf: str | None = None) -> str:
    """İmzalı CSRF çerezini ayarlar ve imzalı token değerini döndürür."""
    settings = get_settings()
    token = raw_csrf or generate_token(24)
    signed = sign_value(token, settings.SECRET_KEY)
    response.set_cookie(
        key=settings.CSRF_COOKIE_NAME,
        value=signed,
        httponly=False,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        max_age=settings.SESSION_EXPIRE_DAYS * 86400,
        path="/",
    )
    return signed


def get_or_prepare_csrf(request: Request) -> tuple[str, bool]:
    """İstekten geçerli CSRF tokenını okur veya yeni bir tane üretir.

    Dönüş: (imzalı_csrf_değeri, çerezin_yeniden_yazılması_gerekiyor_mu)
    """
    settings = get_settings()
    existing = request.cookies.get(settings.CSRF_COOKIE_NAME, "")
    if existing and verify_signed_value(existing, settings.SECRET_KEY):
        return existing, False
    new_signed = sign_value(generate_token(24), settings.SECRET_KEY)
    return new_signed, True


def create_user_session(
    db: Session,
    user: User,
    request: Request,
    response: Response,
) -> UserSession:
    """Veritabanında yeni bir oturum kaydı oluşturur ve güvenli çerezleri ayarlar."""
    settings = get_settings()
    raw_session_token = generate_token(32)
    raw_csrf = generate_token(24)
    expires_at = utc_now() + timedelta(days=settings.SESSION_EXPIRE_DAYS)

    user_session = UserSession(
        user_id=user.id,
        token_hash=hash_token(raw_session_token),
        csrf_token=raw_csrf,
        user_agent=(request.headers.get("user-agent") or "")[:500],
        ip_address=get_client_ip(request)[:64],
        expires_at=expires_at,
    )
    db.add(user_session)
    db.commit()
    db.refresh(user_session)

    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=raw_session_token,
        httponly=True,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        max_age=settings.SESSION_EXPIRE_DAYS * 86400,
        path="/",
    )
    issue_csrf_cookie(response, raw_csrf=raw_csrf)
    return user_session


def clear_user_session(
    db: Session,
    request: Request,
    response: Response,
) -> None:
    """Mevcut oturumu veritabanından siler ve oturum çerezini temizler."""
    settings = get_settings()
    raw_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    if raw_token:
        token_digest = hash_token(raw_token)
        db.execute(delete(UserSession).where(UserSession.token_hash == token_digest))
        db.commit()

    response.delete_cookie(key=settings.SESSION_COOKIE_NAME, path="/")
    issue_csrf_cookie(response)


def get_session_and_user(
    request: Request,
    db: Session = Depends(get_db),
) -> tuple[UserSession | None, User | None]:
    """İstek çerezinden aktif oturumu ve kullanıcıyı çözer."""
    settings = get_settings()
    raw_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    if not raw_token:
        return None, None

    token_digest = hash_token(raw_token)
    session_row = db.scalar(
        select(UserSession).where(UserSession.token_hash == token_digest)
    )
    if not session_row:
        return None, None

    if _ensure_aware(session_row.expires_at) < utc_now():
        db.delete(session_row)
        db.commit()
        return None, None

    user = db.get(User, session_row.user_id)
    if not user:
        db.delete(session_row)
        db.commit()
        return None, None

    return session_row, user


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db),
) -> User | None:
    """Giriş yapmış kullanıcıyı (engelli değilse) döndürür, yoksa None verir."""
    _, user = get_session_and_user(request, db)
    if user and user.is_blocked:
        return None
    return user


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    """Kimliği doğrulanmış ve engellenmemiş aktif kullanıcıyı zorunlu kılar."""
    _, user = get_session_and_user(request, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bu işlem için giriş yapmanız gerekiyor.",
        )
    if user.is_blocked:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Hesabınız yönetici tarafından engellenmiştir.",
        )
    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """Sadece yönetici (admin) rolüne sahip kullanıcılara izin verir."""
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu alana erişim için yönetici yetkisi gereklidir.",
        )
    return current_user


def verify_csrf_request(
    request: Request,
    form_csrf_token: str | None = None,
    db: Session | None = None,
) -> None:
    """Durum değiştiren isteklerde CSRF tokenını doğrular."""
    settings = get_settings()
    cookie_signed = request.cookies.get(settings.CSRF_COOKIE_NAME, "")
    header_signed = request.headers.get("X-CSRF-Token") or form_csrf_token or ""

    if not cookie_signed or not header_signed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Güvenlik doğrulaması (CSRF) başarısız oldu. Sayfayı yenileyip tekrar deneyin.",
        )

    raw_cookie_val = verify_signed_value(cookie_signed, settings.SECRET_KEY)
    if not raw_cookie_val:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Geçersiz CSRF güvenlik belirteci.",
        )

    if not constant_time_compare(cookie_signed, header_signed):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF belirteçleri eşleşmiyor.",
        )

    # Kullanıcı oturumu varsa oturuma bağlı CSRF tokenı ile de karşılaştır
    if db is not None:
        session_row, _ = get_session_and_user(request, db)
        if session_row and not constant_time_compare(raw_cookie_val, session_row.csrf_token):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Oturum güvenlik belirteci geçersiz. Lütfen sayfayı yenileyin.",
            )


async def csrf_protect(
    request: Request,
    db: Session = Depends(get_db),
) -> None:
    """JSON/XHR uç noktaları için FastAPI CSRF koruma bağımlılığı."""
    verify_csrf_request(request=request, db=db)


def build_google_auth_url(state: str) -> str:
    """Google OAuth 2.0 yetkilendirme URL'sini oluşturur."""
    settings = get_settings()
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "access_type": "online",
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_ENDPOINT}?{urlencode(params)}"


async def exchange_google_code_and_verify(code: str) -> dict:
    """Google OAuth yetkilendirme kodunu token ile değiştirir ve ID tokenı doğrular."""
    settings = get_settings()
    if not settings.google_oauth_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google ile giriş şu anda yapılandırılmamış.",
        )

    async with httpx.AsyncClient(timeout=15.0) as client:
        token_resp = await client.post(
            GOOGLE_TOKEN_ENDPOINT,
            data={
                "code": code,
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "redirect_uri": settings.GOOGLE_REDIRECT_URI,
                "grant_type": "authorization_code",
            },
        )

    if token_resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google kimlik doğrulama kodu doğrulanamadı.",
        )

    token_data = token_resp.json()
    raw_id_token = token_data.get("id_token")
    if not raw_id_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google yanıtında ID token bulunamadı.",
        )

    try:
        id_info = google_id_token.verify_oauth2_token(
            raw_id_token,
            google_requests.Request(),
            settings.GOOGLE_CLIENT_ID,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google ID token imzası doğrulanamadı.",
        ) from exc

    if id_info.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Geçersiz Google token yayıncısı.",
        )

    if not id_info.get("email_verified", False):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google hesabınızın e-posta adresi doğrulanmamış.",
        )

    return id_info
