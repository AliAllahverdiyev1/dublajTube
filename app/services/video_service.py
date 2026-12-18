"""Video sorgulama, biçimlendirme ve izlenme sayacı iş mantığı."""

from datetime import datetime, timezone
import threading
import time

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.models import Comment, Subscription, User, Video, VideoLike, utc_now
from app.storage import StorageBackend

# Kısa sürede tekrarlanan izlenme isteklerini engellemek için bellek içi soğuma süresi (saniye)
VIEW_COOLDOWN_SECONDS = 1800  # 30 dakika
_view_lock = threading.Lock()
_recent_views: dict[str, float] = {}


def should_count_view(viewer_key: str, video_id: int) -> bool:
    """Aynı izleyicinin aynı videoyu kısa sürede tekrar izlenme olarak saymasını önler."""
    now = time.monotonic()
    composite = f"{viewer_key}:{video_id}"
    with _view_lock:
        # Bellek şişmesini önlemek için eski kayıtları temizle
        if len(_recent_views) > 10000:
            cutoff = now - VIEW_COOLDOWN_SECONDS
            expired = [k for k, ts in _recent_views.items() if ts < cutoff]
            for k in expired:
                _recent_views.pop(k, None)

        last_seen = _recent_views.get(composite)
        if last_seen is not None and (now - last_seen) < VIEW_COOLDOWN_SECONDS:
            return False
        _recent_views[composite] = now
        return True


def reset_view_cooldowns() -> None:
    """Testlerde izlenme önbelleğini sıfırlar."""
    with _view_lock:
        _recent_views.clear()


def format_duration(seconds: int | None) -> str | None:
    """Saniye cinsinden süreyi SS:DD veya DD:SS biçimine çevirir."""
    if seconds is None or seconds < 0:
        return None
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_views_tr(count: int) -> str:
    """İzlenme sayısını Türkçe okunaklı biçime dönüştürür."""
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}".replace(".", ",") + " Mn"
    if count >= 1_000:
        return f"{count / 1_000:.1f}".replace(".", ",") + " B"
    return str(count)


def format_relative_time_tr(dt: datetime) -> str:
    """Tarihi Türkçe göreceli zaman ifadesine çevirir."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = utc_now() - dt
    secs = max(0, int(delta.total_seconds()))
    if secs < 60:
        return "Az önce"
    mins = secs // 60
    if mins < 60:
        return f"{mins} dakika önce"
    hours = mins // 60
    if hours < 24:
        return f"{hours} saat önce"
    days = hours // 24
    if days < 30:
        return f"{days} gün önce"
    months = days // 30
    if months < 12:
        return f"{months} ay önce"
    years = days // 365
    return f"{years} yıl önce"


def serialize_video_card(video: Video, storage: StorageBackend) -> dict:
    """Şablonlar ve API yanıtları için video kartı sözlüğü üretir."""
    owner = video.owner
    return {
        "id": video.id,
        "title": video.title,
        "description": video.description,
        "category": video.category,
        "language_pair": video.language_pair,
        "video_url": storage.get_media_url(video.video_path),
        "thumbnail_url": storage.get_media_url(video.thumbnail_path),
        "duration_seconds": video.duration_seconds,
        "duration_formatted": format_duration(video.duration_seconds),
        "view_count": video.view_count,
        "view_count_formatted": format_views_tr(video.view_count),
        "created_at": video.created_at,
        "created_at_relative": format_relative_time_tr(video.created_at),
        "owner": {
            "id": owner.id,
            "username": owner.username,
            "avatar_url": storage.get_media_url(owner.avatar_path),
        },
    }


def query_videos(
    db: Session,
    storage: StorageBackend,
    search: str | None = None,
    category: str | None = None,
    language_pair: str | None = None,
    sort: str = "latest",
    limit: int = 24,
    offset: int = 0,
) -> list[dict]:
    """Arama, kategori, dil çifti ve sıralama filtreleriyle videoları getirir."""
    stmt = (
        select(Video)
        .join(User, Video.owner_id == User.id)
        .options(joinedload(Video.owner))
        .where(User.is_blocked.is_(False))
    )

    if search and search.strip():
        term = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                Video.title.ilike(term),
                Video.description.ilike(term),
                Video.language_pair.ilike(term),
                User.username.ilike(term),
            )
        )

    if category and category != "Tümü":
        stmt = stmt.where(Video.category == category)

    if language_pair and language_pair != "Tümü":
        stmt = stmt.where(Video.language_pair == language_pair)

    if sort == "popular":
        stmt = stmt.order_by(desc(Video.view_count), desc(Video.created_at))
    else:
        stmt = stmt.order_by(desc(Video.created_at))

    stmt = stmt.offset(offset).limit(limit)
    videos = db.scalars(stmt).all()
    return [serialize_video_card(v, storage) for v in videos]


def get_recommended_videos(
    db: Session,
    storage: StorageBackend,
    limit: int = 8,
    exclude_video_id: int | None = None,
) -> list[dict]:
    """Önerilen videoları (izlenme + beğeni ağırlıklı) döndürür."""
    like_counts = (
        select(VideoLike.video_id, func.count(VideoLike.id).label("like_cnt"))
        .group_by(VideoLike.video_id)
        .subquery()
    )
    stmt = (
        select(Video)
        .join(User, Video.owner_id == User.id)
        .outerjoin(like_counts, Video.id == like_counts.c.video_id)
        .options(joinedload(Video.owner))
        .where(User.is_blocked.is_(False))
    )
    if exclude_video_id is not None:
        stmt = stmt.where(Video.id != exclude_video_id)

    stmt = stmt.order_by(
        desc(Video.view_count + func.coalesce(like_counts.c.like_cnt, 0) * 5),
        desc(Video.created_at),
    ).limit(limit)

    videos = db.scalars(stmt).all()
    return [serialize_video_card(v, storage) for v in videos]


def get_related_videos(
    db: Session,
    storage: StorageBackend,
    video: Video,
    limit: int = 10,
) -> list[dict]:
    """Aynı kategori veya dil çiftindeki ilgili videoları getirir."""
    stmt = (
        select(Video)
        .join(User, Video.owner_id == User.id)
        .options(joinedload(Video.owner))
        .where(User.is_blocked.is_(False), Video.id != video.id)
        .order_by(
            desc(Video.category == video.category),
            desc(Video.language_pair == video.language_pair),
            desc(Video.view_count),
            desc(Video.created_at),
        )
        .limit(limit)
    )
    videos = db.scalars(stmt).all()
    return [serialize_video_card(v, storage) for v in videos]


def get_video_stats(
    db: Session,
    video_id: int,
    channel_id: int,
    current_user_id: int | None,
) -> dict:
    """Video izleme sayfası için beğeni, abonelik ve yorum sayacı bilgilerini getirir."""
    like_count = db.scalar(
        select(func.count(VideoLike.id)).where(VideoLike.video_id == video_id)
    ) or 0
    comment_count = db.scalar(
        select(func.count(Comment.id)).where(Comment.video_id == video_id)
    ) or 0
    subscriber_count = db.scalar(
        select(func.count(Subscription.id)).where(Subscription.channel_id == channel_id)
    ) or 0

    is_liked = False
    is_subscribed = False
    if current_user_id is not None:
        is_liked = (
            db.scalar(
                select(VideoLike.id).where(
                    VideoLike.video_id == video_id,
                    VideoLike.user_id == current_user_id,
                )
            )
            is not None
        )
        is_subscribed = (
            db.scalar(
                select(Subscription.id).where(
                    Subscription.subscriber_id == current_user_id,
                    Subscription.channel_id == channel_id,
                )
            )
            is not None
        )

    return {
        "like_count": like_count,
        "comment_count": comment_count,
        "subscriber_count": subscriber_count,
        "is_liked": is_liked,
        "is_subscribed": is_subscribed,
    }
