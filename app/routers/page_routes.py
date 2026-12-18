"""Jinja2 HTML sayfa rotaları."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload

from app.auth import get_current_user_optional, get_or_prepare_csrf
from app.config import get_settings
from app.constants import LANGUAGE_PAIRS, VIDEO_CATEGORIES
from app.database import get_db
from app.models import Comment, Subscription, User, Video, VideoLike, WatchHistory
from app.services.video_service import (
    format_relative_time_tr,
    get_recommended_videos,
    get_related_videos,
    get_video_stats,
    query_videos,
    serialize_video_card,
)
from app.storage import get_storage

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(include_in_schema=False)


def _base_context(request: Request, current_user: User | None, active_nav: str = "home") -> tuple[dict, str, bool]:
    """Tüm HTML sayfaları için ortak şablon bağlamını oluşturur."""
    settings = get_settings()
    storage = get_storage()
    csrf_token, needs_csrf_cookie = get_or_prepare_csrf(request)

    user_dict = None
    if current_user:
        user_dict = {
            "id": current_user.id,
            "username": current_user.username,
            "email": current_user.email,
            "role": current_user.role,
            "bio": current_user.bio,
            "avatar_url": storage.get_media_url(current_user.avatar_path),
        }

    ctx = {
        "request": request,
        "app_name": settings.APP_NAME,
        "current_user": user_dict,
        "csrf_token": csrf_token,
        "csrf_cookie_name": settings.CSRF_COOKIE_NAME,
        "categories": VIDEO_CATEGORIES,
        "language_pairs": LANGUAGE_PAIRS,
        "google_oauth_enabled": settings.google_oauth_enabled,
        "app_settings": settings,
        "active_nav": active_nav,
        "search_query": request.query_params.get("q", ""),
    }
    return ctx, csrf_token, needs_csrf_cookie


def _render(template_name: str, ctx: dict, csrf_token: str, needs_cookie: bool, status_code: int = 200):
    """Şablonu render eder ve gerekirse CSRF çerezini yanıt başlığına ekler."""
    settings = get_settings()
    response = templates.TemplateResponse(request=ctx["request"], name=template_name, context=ctx, status_code=status_code)
    if needs_cookie:
        response.set_cookie(
            key=settings.CSRF_COOKIE_NAME,
            value=csrf_token,
            httponly=False,
            samesite="lax",
            secure=settings.COOKIE_SECURE,
            max_age=settings.SESSION_EXPIRE_DAYS * 86400,
            path="/",
        )
    return response


@router.get("/")
def home_page(
    request: Request,
    q: str | None = Query(default=None),
    kategori: str | None = Query(default=None),
    dil: str | None = Query(default=None),
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Ana sayfa: arama, kategori filtreleri, önerilen videolar ve son yüklenenler."""
    storage = get_storage()
    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="home")

    selected_category = kategori if kategori in VIDEO_CATEGORIES else "Tümü"
    selected_lang = dil if dil in LANGUAGE_PAIRS else "Tümü"
    is_filtered = bool((q and q.strip()) or selected_category != "Tümü" or selected_lang != "Tümü")

    latest_videos = query_videos(
        db=db,
        storage=storage,
        search=q,
        category=selected_category,
        language_pair=selected_lang,
        sort="latest",
        limit=24,
    )
    recommended_videos = [] if is_filtered else get_recommended_videos(db=db, storage=storage, limit=8)

    ctx.update(
        {
            "selected_category": selected_category,
            "selected_lang": selected_lang,
            "is_filtered": is_filtered,
            "recommended_videos": recommended_videos,
            "latest_videos": latest_videos,
        }
    )
    return _render("index.html", ctx, csrf_token, needs_cookie)


@router.get("/kesfet")
def explore_page(
    request: Request,
    kategori: str | None = Query(default=None),
    dil: str | None = Query(default=None),
    sirala: str = Query(default="popular"),
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Keşfet sayfası: popüler ve filtrelenmiş videolar."""
    storage = get_storage()
    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="explore")
    selected_category = kategori if kategori in VIDEO_CATEGORIES else "Tümü"
    selected_lang = dil if dil in LANGUAGE_PAIRS else "Tümü"
    sort_mode = "latest" if sirala == "latest" else "popular"

    videos = query_videos(
        db=db,
        storage=storage,
        category=selected_category,
        language_pair=selected_lang,
        sort=sort_mode,
        limit=36,
    )
    ctx.update(
        {
            "selected_category": selected_category,
            "selected_lang": selected_lang,
            "sort_mode": sort_mode,
            "videos": videos,
        }
    )
    return _render("explore.html", ctx, csrf_token, needs_cookie)


@router.get("/abonelikler")
def subscriptions_page(
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Abonelikler sayfası."""
    if not current_user:
        return RedirectResponse(url="/giris?sonraki=/abonelikler", status_code=status.HTTP_302_FOUND)

    storage = get_storage()
    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="subscriptions")

    subs = db.scalars(
        select(Subscription)
        .options(joinedload(Subscription.channel))
        .where(Subscription.subscriber_id == current_user.id)
        .order_by(desc(Subscription.created_at))
    ).all()

    channels = []
    channel_ids = []
    for sub in subs:
        ch = sub.channel
        if ch.is_blocked:
            continue
        channel_ids.append(ch.id)
        sub_cnt = db.scalar(select(func.count(Subscription.id)).where(Subscription.channel_id == ch.id)) or 0
        channels.append(
            {
                "id": ch.id,
                "username": ch.username,
                "bio": ch.bio,
                "avatar_url": storage.get_media_url(ch.avatar_path),
                "subscriber_count": sub_cnt,
            }
        )

    feed_videos = []
    if channel_ids:
        vids = db.scalars(
            select(Video)
            .options(joinedload(Video.owner))
            .where(Video.owner_id.in_(channel_ids))
            .order_by(desc(Video.created_at))
            .limit(36)
        ).all()
        feed_videos = [serialize_video_card(v, storage) for v in vids]

    ctx.update({"channels": channels, "videos": feed_videos})
    return _render("subscriptions.html", ctx, csrf_token, needs_cookie)


@router.get("/gecmis")
def history_page(
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """İzleme geçmişi sayfası."""
    if not current_user:
        return RedirectResponse(url="/giris?sonraki=/gecmis", status_code=status.HTTP_302_FOUND)

    storage = get_storage()
    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="history")

    items = db.scalars(
        select(WatchHistory)
        .options(joinedload(WatchHistory.video).joinedload(Video.owner))
        .where(WatchHistory.user_id == current_user.id)
        .order_by(desc(WatchHistory.watched_at))
    ).all()

    history_videos = [
        {
            **serialize_video_card(item.video, storage),
            "watched_at_relative": format_relative_time_tr(item.watched_at),
        }
        for item in items
        if item.video and not item.video.owner.is_blocked
    ]

    ctx.update({"videos": history_videos})
    return _render("history.html", ctx, csrf_token, needs_cookie)


@router.get("/begenilenler")
def liked_videos_page(
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Beğenilen videolar sayfası."""
    if not current_user:
        return RedirectResponse(url="/giris?sonraki=/begenilenler", status_code=status.HTTP_302_FOUND)

    storage = get_storage()
    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="liked")

    likes = db.scalars(
        select(VideoLike)
        .options(joinedload(VideoLike.video).joinedload(Video.owner))
        .where(VideoLike.user_id == current_user.id)
        .order_by(desc(VideoLike.created_at))
    ).all()

    videos = [
        serialize_video_card(like.video, storage)
        for like in likes
        if like.video and not like.video.owner.is_blocked
    ]
    ctx.update({"videos": videos})
    return _render("liked.html", ctx, csrf_token, needs_cookie)


@router.get("/kanalim")
def my_channel_redirect(current_user: User | None = Depends(get_current_user_optional)):
    """Kullanıcının kendi kanal sayfasına yönlendirir."""
    if not current_user:
        return RedirectResponse(url="/giris?sonraki=/kanalim", status_code=status.HTTP_302_FOUND)
    return RedirectResponse(url=f"/kanal/{current_user.username}", status_code=status.HTTP_302_FOUND)


@router.get("/kanal/{username}")
def channel_page(
    username: str,
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Kanal / kullanıcı profil sayfası."""
    storage = get_storage()
    channel = db.scalar(select(User).where(func.lower(User.username) == username.strip().lower()))
    if not channel or channel.is_blocked:
        ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="channel")
        ctx.update({"error_title": "Kanal Bulunamadı", "error_message": "Aradığınız kanal mevcut değil veya engellenmiş."})
        return _render("error.html", ctx, csrf_token, needs_cookie, status_code=404)

    is_owner = bool(current_user and current_user.id == channel.id)
    ctx, csrf_token, needs_cookie = _base_context(
        request,
        current_user,
        active_nav="channel" if is_owner else "",
    )

    subscriber_count = db.scalar(
        select(func.count(Subscription.id)).where(Subscription.channel_id == channel.id)
    ) or 0
    subscription_count = db.scalar(
        select(func.count(Subscription.id)).where(Subscription.subscriber_id == channel.id)
    ) or 0

    is_subscribed = False
    if current_user and not is_owner:
        is_subscribed = (
            db.scalar(
                select(Subscription.id).where(
                    Subscription.subscriber_id == current_user.id,
                    Subscription.channel_id == channel.id,
                )
            )
            is not None
        )

    videos = db.scalars(
        select(Video)
        .options(joinedload(Video.owner))
        .where(Video.owner_id == channel.id)
        .order_by(desc(Video.created_at))
    ).all()

    subscribed_channels = []
    if is_owner:
        subs = db.scalars(
            select(Subscription)
            .options(joinedload(Subscription.channel))
            .where(Subscription.subscriber_id == channel.id)
            .order_by(desc(Subscription.created_at))
        ).all()
        subscribed_channels = [
            {
                "id": s.channel.id,
                "username": s.channel.username,
                "avatar_url": storage.get_media_url(s.channel.avatar_path),
            }
            for s in subs
            if not s.channel.is_blocked
        ]

    ctx.update(
        {
            "channel": {
                "id": channel.id,
                "username": channel.username,
                "bio": channel.bio,
                "avatar_url": storage.get_media_url(channel.avatar_path),
                "created_at_str": channel.created_at.strftime("%d.%m.%Y"),
                "subscriber_count": subscriber_count,
                "subscription_count": subscription_count,
                "video_count": len(videos),
                "is_subscribed": is_subscribed,
            },
            "is_owner": is_owner,
            "videos": [serialize_video_card(v, storage) for v in videos],
            "subscribed_channels": subscribed_channels,
        }
    )
    return _render("channel.html", ctx, csrf_token, needs_cookie)


@router.get("/yukle")
def upload_page(
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
):
    """Video yükleme sayfası."""
    if not current_user:
        return RedirectResponse(url="/giris?sonraki=/yukle", status_code=status.HTTP_302_FOUND)

    settings = get_settings()
    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="upload")
    ctx.update(
        {
            "max_video_mb": settings.MAX_VIDEO_SIZE_MB,
            "max_thumbnail_mb": settings.MAX_THUMBNAIL_SIZE_MB,
        }
    )
    return _render("upload.html", ctx, csrf_token, needs_cookie)


@router.get("/izle/{video_id}")
def watch_page(
    video_id: int,
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Video izleme sayfası."""
    storage = get_storage()
    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="")

    video = db.scalar(
        select(Video).options(joinedload(Video.owner)).where(Video.id == video_id)
    )
    if not video or video.owner.is_blocked:
        ctx.update({"error_title": "Video Bulunamadı", "error_message": "İstediğiniz video silinmiş veya mevcut değil."})
        return _render("error.html", ctx, csrf_token, needs_cookie, status_code=404)

    stats = get_video_stats(
        db=db,
        video_id=video.id,
        channel_id=video.owner_id,
        current_user_id=current_user.id if current_user else None,
    )
    related_videos = get_related_videos(db=db, storage=storage, video=video, limit=10)

    comments_rows = db.scalars(
        select(Comment)
        .options(joinedload(Comment.author))
        .where(Comment.video_id == video.id)
        .order_by(desc(Comment.created_at))
    ).all()

    comments = [
        {
            "id": c.id,
            "user_id": c.user_id,
            "username": c.author.username,
            "avatar_url": storage.get_media_url(c.author.avatar_path),
            "content": c.content,
            "created_at_relative": format_relative_time_tr(c.created_at),
            "can_delete": bool(current_user and (current_user.id == c.user_id or current_user.role == "admin")),
        }
        for c in comments_rows
        if not c.author.is_blocked
    ]

    can_manage_video = bool(
        current_user and (current_user.id == video.owner_id or current_user.role == "admin")
    )
    is_own_channel = bool(current_user and current_user.id == video.owner_id)

    ctx.update(
        {
            "video": serialize_video_card(video, storage),
            "video_mime": video.mime_type,
            "created_at_full": video.created_at.strftime("%d.%m.%Y %H:%M"),
            "stats": stats,
            "related_videos": related_videos,
            "comments": comments,
            "can_manage_video": can_manage_video,
            "is_own_channel": is_own_channel,
        }
    )
    return _render("watch.html", ctx, csrf_token, needs_cookie)


@router.get("/giris")
def login_page(
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
):
    """Giriş yap sayfası."""
    if current_user:
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)

    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="")
    ctx.update(
        {
            "next_url": request.query_params.get("sonraki", "/"),
            "oauth_error": request.query_params.get("hata", ""),
            "reset_success": request.query_params.get("reset", "") == "success",
        }
    )
    return _render("login.html", ctx, csrf_token, needs_cookie)


@router.get("/forgot-password")
@router.get("/sifremi-unutdum")
def forgot_password_page(
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
):
    """Şifrəni unutdum (Şifremi Unuttum) sayfası."""
    if current_user:
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)

    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="")
    return _render("forgot_password.html", ctx, csrf_token, needs_cookie)


@router.get("/kayit")
def register_page(
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
):
    """Kayıt ol sayfası."""
    if current_user:
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)

    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="")
    return _render("register.html", ctx, csrf_token, needs_cookie)


@router.get("/yonetim")
def admin_dashboard_page(
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
):
    """Yönetici paneli sayfası (sunucu tarafı yetki kontrolü)."""
    if not current_user:
        return RedirectResponse(url="/giris?sonraki=/yonetim", status_code=status.HTTP_302_FOUND)

    if current_user.role != "admin":
        ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="")
        ctx.update(
            {
                "error_title": "Erişim Engellendi (403)",
                "error_message": "Bu sayfayı görüntülemek için yönetici yetkisine sahip olmanız gerekir.",
            }
        )
        return _render("error.html", ctx, csrf_token, needs_cookie, status_code=403)

    ctx, csrf_token, needs_cookie = _base_context(request, current_user, active_nav="admin")
    return _render("admin.html", ctx, csrf_token, needs_cookie)
