"""Video yükleme, düzenleme, silme, izlenme, beğeni ve yorum API rotaları."""

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload

from app.auth import csrf_protect, get_current_user, get_current_user_optional
from app.config import get_settings
from app.constants import (
    ALLOWED_IMAGE_EXTENSIONS,
    ALLOWED_VIDEO_EXTENSIONS,
    LANGUAGE_PAIRS,
    VIDEO_CATEGORIES,
)
from app.database import get_db
from app.models import Comment, User, Video, VideoLike, WatchHistory, utc_now
from app.rate_limit import get_client_ip, rate_limit
from app.schemas import CommentCreateRequest, VideoUpdateRequest
from app.security import (
    sanitize_extension,
    validate_image_magic,
    validate_video_magic,
)
from app.services.video_service import (
    format_relative_time_tr,
    get_video_stats,
    query_videos,
    serialize_video_card,
    should_count_view,
)
from app.storage import get_storage

router = APIRouter(prefix="/api", tags=["Videolar ve Etkileşimler"])


@router.get("/videos")
def list_videos(
    q: str | None = Query(default=None, max_length=120),
    category: str | None = Query(default=None, max_length=50),
    language_pair: str | None = Query(default=None, max_length=60),
    sort: str = Query(default="latest", pattern="^(latest|popular)$"),
    limit: int = Query(default=24, ge=1, le=60),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """Arama, kategori ve dil çiftine göre videoları listeler."""
    storage = get_storage()
    videos = query_videos(
        db=db,
        storage=storage,
        search=q,
        category=category,
        language_pair=language_pair,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return {"videos": videos, "count": len(videos)}


@router.post("/videos", status_code=status.HTTP_201_CREATED, dependencies=[Depends(csrf_protect), Depends(rate_limit("upload", 10, 60))])
async def upload_video(
    title: str = Form(..., min_length=2, max_length=150),
    description: str = Form(default="", max_length=5000),
    category: str = Form(...),
    language_pair: str = Form(...),
    duration_seconds: int | None = Form(default=None),
    video_file: UploadFile = File(...),
    thumbnail_file: UploadFile | None = File(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Yeni bir video ve isteğe bağlı küçük resim (thumbnail) yükler."""
    settings = get_settings()
    storage = get_storage()

    cleaned_title = title.strip()
    if len(cleaned_title) < 2:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Video başlığı en az 2 karakter olmalıdır.")

    if category not in VIDEO_CATEGORIES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Geçersiz video kategorisi.")

    if language_pair not in LANGUAGE_PAIRS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Geçersiz dil çifti seçimi.")

    if not video_file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Lütfen bir video dosyası seçin.")

    video_ext = sanitize_extension(video_file.filename)
    allowed_video_mimes = ALLOWED_VIDEO_EXTENSIONS.get(video_ext)
    if not allowed_video_mimes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Desteklenmeyen video formatı. İzin verilen formatlar: MP4, WebM, MOV.",
        )

    video_mime = (video_file.content_type or "").lower()
    if video_mime not in allowed_video_mimes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Video dosyasının MIME türü uzantısı ile uyuşmuyor.",
        )

    video_key, video_size, video_header = await storage.save_upload(
        video_file,
        folder="videos",
        extension=video_ext,
        max_bytes=settings.max_video_bytes,
    )

    if not validate_video_magic(video_header, video_ext):
        storage.delete_file(video_key)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Yüklenen dosya geçerli bir MP4, WebM veya MOV video içeriğine sahip değil.",
        )

    thumb_key: str | None = None
    if thumbnail_file and thumbnail_file.filename:
        thumb_ext = sanitize_extension(thumbnail_file.filename)
        allowed_thumb_mimes = ALLOWED_IMAGE_EXTENSIONS.get(thumb_ext)
        if not allowed_thumb_mimes:
            storage.delete_file(video_key)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Desteklenmeyen küçük resim formatı. İzin verilenler: JPG, JPEG, PNG, WebP.",
            )

        thumb_mime = (thumbnail_file.content_type or "").lower()
        if thumb_mime not in allowed_thumb_mimes:
            storage.delete_file(video_key)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Küçük resim dosyasının MIME türü geçersiz.",
            )

        try:
            thumb_key, _thumb_size, thumb_header = await storage.save_upload(
                thumbnail_file,
                folder="thumbnails",
                extension=thumb_ext,
                max_bytes=settings.max_thumbnail_bytes,
            )
            if not validate_image_magic(thumb_header, thumb_ext):
                storage.delete_file(thumb_key)
                storage.delete_file(video_key)
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Yüklenen küçük resim geçerli bir görsel dosyası değil.",
                )
        except HTTPException:
            storage.delete_file(video_key)
            raise

    safe_duration = duration_seconds if (duration_seconds is not None and 0 <= duration_seconds <= 86400) else None

    video = Video(
        owner_id=current_user.id,
        title=cleaned_title,
        description=description.strip(),
        category=category,
        language_pair=language_pair,
        video_path=video_key,
        thumbnail_path=thumb_key,
        duration_seconds=safe_duration,
        file_size_bytes=video_size,
        mime_type=video_mime or "video/mp4",
    )
    db.add(video)
    db.commit()
    db.refresh(video)

    # Sahip ilişkisini yükle
    video.owner = current_user
    return {
        "message": "Video başarıyla yüklendi!",
        "video": serialize_video_card(video, storage),
    }


@router.get("/videos/{video_id}")
def get_video_detail(
    video_id: int,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Tek bir videonun tüm detaylarını ve etkileşim durumunu döndürür."""
    storage = get_storage()
    video = db.scalar(
        select(Video).options(joinedload(Video.owner)).where(Video.id == video_id)
    )
    if not video or video.owner.is_blocked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video bulunamadı.")

    stats = get_video_stats(
        db=db,
        video_id=video.id,
        channel_id=video.owner_id,
        current_user_id=current_user.id if current_user else None,
    )
    return {
        "video": serialize_video_card(video, storage),
        "stats": stats,
    }


@router.put("/videos/{video_id}", dependencies=[Depends(csrf_protect), Depends(rate_limit("api", 30, 60))])
def update_video(
    video_id: int,
    payload: VideoUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Video bilgilerini düzenler (sadece video sahibi veya yönetici)."""
    video = db.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video bulunamadı.")

    if video.owner_id != current_user.id and current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu videoyu düzenleme yetkiniz yok.",
        )

    video.title = payload.title.strip()
    video.description = payload.description.strip()
    video.category = payload.category
    video.language_pair = payload.language_pair
    db.commit()
    db.refresh(video)

    return {
        "message": "Video bilgileri güncellendi.",
        "video": {
            "id": video.id,
            "title": video.title,
            "description": video.description,
            "category": video.category,
            "language_pair": video.language_pair,
        },
    }


@router.delete("/videos/{video_id}", dependencies=[Depends(csrf_protect), Depends(rate_limit("api", 30, 60))])
def delete_video(
    video_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Videoyu ve ilişkili medya dosyalarını siler (sadece video sahibi veya yönetici)."""
    storage = get_storage()
    video = db.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video bulunamadı.")

    if video.owner_id != current_user.id and current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu videoyu silme yetkiniz yok.",
        )

    video_key = video.video_path
    thumb_key = video.thumbnail_path
    db.delete(video)
    db.commit()

    storage.delete_file(video_key)
    storage.delete_file(thumb_key)

    return {"message": "Video başarıyla silindi."}


@router.post("/videos/{video_id}/view", dependencies=[Depends(csrf_protect), Depends(rate_limit("api", 90, 60))])
def register_video_view(
    video_id: int,
    request: Request,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """İzlenme sayacını akıllı biçimde artırır ve giriş yapmış kullanıcı için geçmişi günceller."""
    video = db.scalar(
        select(Video).options(joinedload(Video.owner)).where(Video.id == video_id)
    )
    if not video or video.owner.is_blocked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video bulunamadı.")

    viewer_key = f"u:{current_user.id}" if current_user else f"ip:{get_client_ip(request)}"
    counted = False
    if should_count_view(viewer_key, video_id):
        video.view_count += 1
        counted = True

    if current_user:
        history_entry = db.scalar(
            select(WatchHistory).where(
                WatchHistory.user_id == current_user.id,
                WatchHistory.video_id == video_id,
            )
        )
        if history_entry:
            history_entry.watched_at = utc_now()
        else:
            db.add(WatchHistory(user_id=current_user.id, video_id=video_id, watched_at=utc_now()))

    db.commit()
    db.refresh(video)
    return {"counted": counted, "view_count": video.view_count}


@router.post("/videos/{video_id}/like", dependencies=[Depends(csrf_protect), Depends(rate_limit("api", 60, 60))])
def toggle_video_like(
    video_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Videoyu beğenir veya beğeniyi geri çeker."""
    video = db.scalar(select(Video).options(joinedload(Video.owner)).where(Video.id == video_id))
    if not video or video.owner.is_blocked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video bulunamadı.")

    existing = db.scalar(
        select(VideoLike).where(
            VideoLike.video_id == video_id,
            VideoLike.user_id == current_user.id,
        )
    )
    if existing:
        db.delete(existing)
        db.commit()
        liked = False
        message = "Beğeni kaldırıldı."
    else:
        db.add(VideoLike(video_id=video_id, user_id=current_user.id))
        db.commit()
        liked = True
        message = "Video beğenildi."

    like_count = db.scalar(
        select(func.count(VideoLike.id)).where(VideoLike.video_id == video_id)
    ) or 0

    return {"liked": liked, "like_count": like_count, "message": message}


@router.get("/videos/{video_id}/comments")
def list_video_comments(
    video_id: int,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Videoya ait yorumları kronolojik (yeniden eskiye) listeler."""
    storage = get_storage()
    video = db.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video bulunamadı.")

    comments = db.scalars(
        select(Comment)
        .options(joinedload(Comment.author))
        .where(Comment.video_id == video_id)
        .order_by(desc(Comment.created_at))
    ).all()

    return {
        "comments": [
            {
                "id": c.id,
                "video_id": c.video_id,
                "user_id": c.user_id,
                "username": c.author.username,
                "avatar_url": storage.get_media_url(c.author.avatar_path),
                "content": c.content,
                "created_at": c.created_at,
                "created_at_relative": format_relative_time_tr(c.created_at),
                "can_delete": bool(
                    current_user
                    and (current_user.id == c.user_id or current_user.role == "admin")
                ),
            }
            for c in comments
            if not c.author.is_blocked
        ]
    }


@router.post("/videos/{video_id}/comments", status_code=status.HTTP_201_CREATED, dependencies=[Depends(csrf_protect), Depends(rate_limit("comment", 20, 60))])
def create_comment(
    video_id: int,
    payload: CommentCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Videoya yeni bir yorum ekler (sadece giriş yapmış kullanıcılar)."""
    storage = get_storage()
    video = db.scalar(select(Video).options(joinedload(Video.owner)).where(Video.id == video_id))
    if not video or video.owner.is_blocked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video bulunamadı.")

    comment = Comment(
        video_id=video_id,
        user_id=current_user.id,
        content=payload.content,
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)

    return {
        "message": "Yorumunuz eklendi.",
        "comment": {
            "id": comment.id,
            "video_id": comment.video_id,
            "user_id": current_user.id,
            "username": current_user.username,
            "avatar_url": storage.get_media_url(current_user.avatar_path),
            "content": comment.content,
            "created_at": comment.created_at,
            "created_at_relative": "Az önce",
            "can_delete": True,
        },
    }


@router.delete("/comments/{comment_id}", dependencies=[Depends(csrf_protect), Depends(rate_limit("api", 40, 60))])
def delete_comment(
    comment_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Yorumu siler (yorum sahibi veya yönetici)."""
    comment = db.get(Comment, comment_id)
    if not comment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Yorum bulunamadı.")

    if comment.user_id != current_user.id and current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu yorumu silme yetkiniz yok.",
        )

    db.delete(comment)
    db.commit()
    return {"message": "Yorum silindi."}
