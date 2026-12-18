"""DublajTube FastAPI ana uygulama giriş noktası."""

from pathlib import Path

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import get_settings
from app.routers import (
    admin_routes,
    auth_routes,
    media_routes,
    page_routes,
    user_routes,
    video_routes,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app() -> FastAPI:
    """FastAPI uygulama örneğini oluşturur ve tüm rotaları bağlar."""
    settings = get_settings()

    # Yerel depolama klasörünü hazırla (mevcut veritabanını asla sıfırlamaz)
    Path(settings.LOCAL_STORAGE_DIR).mkdir(parents=True, exist_ok=True)

    app = FastAPI(
        title=settings.APP_NAME,
        description="DublajTube Video Paylaşım Platformu",
        version="1.0.0",
        docs_url="/api/docs" if settings.DEBUG else None,
        redoc_url=None,
    )

    # Güvenlik başlıkları ara yazılımı
    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    # Doğrulama hatalarını kullanıcı dostu Türkçe mesajlara çevir
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError):
        errors = exc.errors()
        first_msg = "Girdiğiniz bilgiler geçersiz. Lütfen alanları kontrol edin."
        if errors:
            err = errors[0]
            loc = ".".join(str(x) for x in err.get("loc", []) if x != "body")
            msg = err.get("msg", "")
            if "email" in loc.lower():
                first_msg = "Lütfen geçerli bir e-posta adresi girin."
            elif "password" in loc.lower() and "at least" in msg.lower():
                first_msg = "Parola en az 8 karakter uzunluğunda olmalıdır."
            elif "username" in loc.lower():
                first_msg = "Kullanıcı adı 3 ile 30 karakter arasında olmalıdır."
            elif msg:
                first_msg = msg
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": first_msg},
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
            )
        # HTML sayfaları için hata şablonu
        return page_routes.templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "request": request,
                "app_name": settings.APP_NAME,
                "current_user": None,
                "csrf_token": "",
                "csrf_cookie_name": settings.CSRF_COOKIE_NAME,
                "categories": [],
                "language_pairs": [],
                "google_oauth_enabled": settings.google_oauth_enabled,
                "active_nav": "",
                "search_query": "",
                "error_title": f"Hata ({exc.status_code})",
                "error_message": str(exc.detail or "İstenen sayfa yüklenemedi."),
            },
            status_code=exc.status_code,
        )

    # Statik dosyalar
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # Rotaları kaydet
    app.include_router(auth_routes.router)
    app.include_router(user_routes.router)
    app.include_router(video_routes.router)
    app.include_router(admin_routes.router)
    app.include_router(media_routes.router)
    app.include_router(page_routes.router)

    @app.get("/api/health", tags=["Sistem"])
    def health_check():
        return {"status": "ok", "app": settings.APP_NAME}

    return app


app = create_app()
