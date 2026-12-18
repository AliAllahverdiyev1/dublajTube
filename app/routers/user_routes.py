"""Kullanıcı profilleri, abonelikler ve izleme geçmişi API rotaları."""

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import delete, desc, func, select
from sqlalchemy.orm import Session, joinedload

from app.auth import csrf_protect, get_current_user, get_current_user_optional
from app.config import get_settings
from app.constants import ALLOWED_IMAGE_EXTENSIONS
from app.database import get_db
from app.models import Subscription, User, Video, WatchHistory
from app.rate_limit import rate_limit
from app.schemas import ProfileUpdateRequest
from app.security import sanitize_extension, validate_image_magic, validate_username
from app.services.video_service import serialize_video_card
from app.storage import get_storage

router = APIRouter(prefix="/api/users", tags=["Kullanıcılar ve Kanallar"])


@router.put("/me/profile", dependencies=[Depends(csrf_protect), Depends(rate_limit("api", 30, 60))])
def update_my_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Oturumdaki kullanıcının kullanıcı adını ve biyografisini günceller."""
    new_username = payload.username.strip()
    ok_user, msg_user = validate_username(new_username)
    if not ok_user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg_user)

    if new_username.lower() != current_user.username.lower():
        conflict = db.scalar(
            select(User.id).where(
                func.lower(User.username) == new_username.lower(),
                User.id != current_user.id,
            )
        )
        if conflict is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Bu kullanıcı adı başka bir kullanıcı tarafından kullanılıyor.",
            )

    current_user.username = new_username
    current_user.bio = payload.bio.strip()
    db.commit()
    db.refresh(current_user)

    return {
        "message": "Profil bilgileriniz güncellendi.",
        "user": {
            "id": current_user.id,
            "username": current_user.username,
            "bio": current_user.bio,
        },
    }


@router.post("/me/avatar", dependencies=[Depends(csrf_protect), Depends(rate_limit("upload", 15, 60))])
async def upload_my_avatar(
    avatar_file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Kullanıcı profil fotoğrafını güvenli biçimde günceller."""
    settings = get_settings()
    storage = get_storage()

    if not avatar_file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Görsel dosyası seçilmedi.")

    ext = sanitize_extension(avatar_file.filename)
    allowed_mimes = ALLOWED_IMAGE_EXTENSIONS.get(ext)
    if not allowed_mimes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Desteklenmeyen görsel formatı. İzin verilenler: JPG, JPEG, PNG, WebP.",
        )

    content_type = (avatar_file.content_type or "").lower()
    if content_type not in allowed_mimes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Görsel dosyasının MIME türü geçersiz.",
        )

    rel_key, _size, header = await storage.save_upload(
        avatar_file,
        folder="avatars",
        extension=ext,
        max_bytes=settings.max_avatar_bytes,
    )

    if not validate_image_magic(header, ext):
        storage.delete_file(rel_key)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Yüklenen dosya geçerli bir görsel içeriğine sahip değil.",
        )

    old_avatar = current_user.avatar_path
    current_user.avatar_path = rel_key
    db.commit()
    if old_avatar and old_avatar != rel_key:
        storage.delete_file(old_avatar)

    return {
        "message": "Profil fotoğrafı başarıyla güncellendi.",
        "avatar_url": storage.get_media_url(rel_key),
    }


@router.post("/{channel_id}/subscribe", dependencies=[Depends(csrf_protect), Depends(rate_limit("api", 60, 60))])
def toggle_subscribe(
    channel_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Bir kanala abone olur veya abonelikten çıkar."""
    if channel_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Kendi kanalınıza abone olamazsınız.",
        )

    channel = db.get(User, channel_id)
    if not channel or channel.is_blocked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kanal bulunamadı.")

    existing = db.scalar(
        select(Subscription).where(
            Subscription.subscriber_id == current_user.id,
            Subscription.channel_id == channel_id,
        )
    )

    if existing:
        db.delete(existing)
        db.commit()
        subscribed = False
        message = f"{channel.username} kanalından abonelikten çıkıldı."
    else:
        db.add(Subscription(subscriber_id=current_user.id, channel_id=channel_id))
        db.commit()
        subscribed = True
        message = f"{channel.username} kanalına abone olundu."

    subscriber_count = db.scalar(
        select(func.count(Subscription.id)).where(Subscription.channel_id == channel_id)
    ) or 0

    return {
        "subscribed": subscribed,
        "subscriber_count": subscriber_count,
        "message": message,
    }


@router.get("/me/subscriptions")
def get_my_subscriptions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Oturumdaki kullanıcının abone olduğu kanalları listeler."""
    storage = get_storage()
    subs = db.scalars(
        select(Subscription)
        .options(joinedload(Subscription.channel))
        .where(Subscription.subscriber_id == current_user.id)
        .order_by(desc(Subscription.created_at))
    ).all()

    channels = []
    for sub in subs:
        ch = sub.channel
        if ch.is_blocked:
            continue
        sub_cnt = db.scalar(
            select(func.count(Subscription.id)).where(Subscription.channel_id == ch.id)
        ) or 0
        channels.append(
            {
                "id": ch.id,
                "username": ch.username,
                "bio": ch.bio,
                "avatar_url": storage.get_media_url(ch.avatar_path),
                "subscriber_count": sub_cnt,
            }
        )
    return {"channels": channels}


@router.get("/me/history")
def get_my_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Kullanıcının izleme geçmişini döndürür."""
    storage = get_storage()
    items = db.scalars(
        select(WatchHistory)
        .options(joinedload(WatchHistory.video).joinedload(Video.owner))
        .where(WatchHistory.user_id == current_user.id)
        .order_by(desc(WatchHistory.watched_at))
    ).all()

    return {
        "items": [
            {
                **serialize_video_card(item.video, storage),
                "watched_at": item.watched_at,
            }
            for item in items
            if item.video and not item.video.owner.is_blocked
        ]
    }


@router.delete("/me/history/{video_id}", dependencies=[Depends(csrf_protect)])
def delete_history_entry(
    video_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """İzleme geçmişinden tek bir video kaydını kaldırır."""
    result = db.execute(
        delete(WatchHistory).where(
            WatchHistory.user_id == current_user.id,
            WatchHistory.video_id == video_id,
        )
    )
    db.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Geçmiş kaydı bulunamadı.")
    return {"message": "Video izleme geçmişinden kaldırıldı."}


@router.delete("/me/history", dependencies=[Depends(csrf_protect)])
def clear_all_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Kullanıcının tüm izleme geçmişini temizler."""
    db.execute(delete(WatchHistory).where(WatchHistory.user_id == current_user.id))
    db.commit()
    return {"message": "Tüm izleme geçmişi temizlendi."}


@router.get("/{username}")
def get_channel_profile(
    username: str,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Herkese açık kanal profilini ve yüklenen videoları döndürür."""
    storage = get_storage()
    channel = db.scalar(select(User).where(func.lower(User.username) == username.strip().lower()))
    if not channel or channel.is_blocked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kanal bulunamadı.")

    subscriber_count = db.scalar(
        select(func.count(Subscription.id)).where(Subscription.channel_id == channel.id)
    ) or 0
    subscription_count = db.scalar(
        select(func.count(Subscription.id)).where(Subscription.subscriber_id == channel.id)
    ) or 0

    is_subscribed = False
    if current_user:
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

    return {
        "channel": {
            "id": channel.id,
            "username": channel.username,
            "bio": channel.bio,
            "avatar_url": storage.get_media_url(channel.avatar_path),
            "created_at": channel.created_at,
            "subscriber_count": subscriber_count,
            "subscription_count": subscription_count,
            "is_subscribed": is_subscribed,
        },
        "videos": [serialize_video_card(v, storage) for v in videos],
    }
