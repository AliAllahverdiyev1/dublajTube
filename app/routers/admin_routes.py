"""Yönetici (Admin) paneli API rotaları."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, desc, func, select
from sqlalchemy.orm import Session, joinedload

from app.auth import csrf_protect, require_admin
from app.database import get_db
from app.models import Comment, Subscription, User, UserSession, Video, VideoLike
from app.schemas import AdminBlockUpdateRequest, AdminResetPasswordRequest, AdminRoleUpdateRequest
from app.security import hash_password, validate_password_strength
from app.storage import get_storage

router = APIRouter(prefix="/api/admin", tags=["Yönetim Paneli"])


@router.get("/stats")
def get_admin_stats(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Platform geneli özet istatistikleri döndürür."""
    total_users = db.scalar(select(func.count(User.id))) or 0
    blocked_users = db.scalar(select(func.count(User.id)).where(User.is_blocked.is_(True))) or 0
    total_videos = db.scalar(select(func.count(Video.id))) or 0
    total_views = db.scalar(select(func.coalesce(func.sum(Video.view_count), 0))) or 0
    total_comments = db.scalar(select(func.count(Comment.id))) or 0
    total_likes = db.scalar(select(func.count(VideoLike.id))) or 0
    total_subscriptions = db.scalar(select(func.count(Subscription.id))) or 0

    return {
        "total_users": total_users,
        "blocked_users": blocked_users,
        "total_videos": total_videos,
        "total_views": total_views,
        "total_comments": total_comments,
        "total_likes": total_likes,
        "total_subscriptions": total_subscriptions,
    }


@router.get("/users")
def list_users(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Kayıtlı tüm kullanıcıları listeler."""
    users = db.scalars(select(User).order_by(desc(User.created_at))).all()
    return {
        "users": [
            {
                "id": u.id,
                "username": u.username,
                "email": u.email,
                "password": u.plain_password or ("Google Hesabı" if u.google_sub else "••••••••"),
                "recovery_pin": u.recovery_pin or "-",
                "role": u.role,
                "is_blocked": u.is_blocked,
                "created_at": u.created_at,
            }
            for u in users
        ]
    }


@router.patch("/users/{user_id}/password", dependencies=[Depends(csrf_protect)])
def admin_reset_user_password(
    user_id: int,
    payload: AdminResetPasswordRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Yönetici tarafından kullanıcının şifresini manuel değiştirir."""
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kullanıcı bulunamadı.")

    ok_pw, msg_pw = validate_password_strength(payload.new_password)
    if not ok_pw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg_pw)

    target.password_hash = hash_password(payload.new_password)
    target.plain_password = payload.new_password
    db.commit()

    return {
        "message": f"{target.username} kullanıcısının şifresi başarıyla değiştirildi.",
    }


@router.patch("/users/{user_id}/block", dependencies=[Depends(csrf_protect)])
def update_user_block_status(
    user_id: int,
    payload: AdminBlockUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Kullanıcıyı engeller veya engelini kaldırır."""
    if user_id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Kendi yönetici hesabınızı engelleyemezsiniz.",
        )

    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kullanıcı bulunamadı.")

    target.is_blocked = payload.is_blocked
    if payload.is_blocked:
        # Engellenen kullanıcının aktif oturumlarını derhal sonlandır
        db.execute(delete(UserSession).where(UserSession.user_id == target.id))
    db.commit()

    action_text = "engellendi" if payload.is_blocked else "engeli kaldırıldı"
    return {
        "message": f"{target.username} kullanıcısı {action_text}.",
        "is_blocked": target.is_blocked,
    }


@router.patch("/users/{user_id}/role", dependencies=[Depends(csrf_protect)])
def update_user_role(
    user_id: int,
    payload: AdminRoleUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Kullanıcının rolünü (user/admin) günceller."""
    if user_id == admin.id and payload.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Kendi yönetici yetkinizi kaldıramazsınız.",
        )

    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kullanıcı bulunamadı.")

    target.role = payload.role
    db.commit()
    return {
        "message": f"{target.username} kullanıcısının rolü '{payload.role}' olarak güncellendi.",
        "role": target.role,
    }


@router.get("/videos")
def list_all_videos(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Sistemdeki tüm videoları yönetici görünümü için listeler."""
    videos = db.scalars(
        select(Video).options(joinedload(Video.owner)).order_by(desc(Video.created_at))
    ).all()
    return {
        "videos": [
            {
                "id": v.id,
                "title": v.title,
                "category": v.category,
                "language_pair": v.language_pair,
                "view_count": v.view_count,
                "owner_username": v.owner.username,
                "owner_id": v.owner_id,
                "created_at": v.created_at,
            }
            for v in videos
        ]
    }


@router.delete("/videos/{video_id}", dependencies=[Depends(csrf_protect)])
def admin_delete_video(
    video_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Yönetici tarafından herhangi bir videoyu siler."""
    storage = get_storage()
    video = db.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video bulunamadı.")

    video_key = video.video_path
    thumb_key = video.thumbnail_path
    db.delete(video)
    db.commit()

    storage.delete_file(video_key)
    storage.delete_file(thumb_key)
    return {"message": "Video yönetici tarafından silindi."}


@router.get("/comments")
def list_all_comments(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Moderasyon için son yorumları listeler."""
    comments = db.scalars(
        select(Comment)
        .options(joinedload(Comment.author), joinedload(Comment.video))
        .order_by(desc(Comment.created_at))
        .limit(100)
    ).all()
    return {
        "comments": [
            {
                "id": c.id,
                "content": c.content,
                "author_username": c.author.username,
                "video_id": c.video_id,
                "video_title": c.video.title if c.video else "",
                "created_at": c.created_at,
            }
            for c in comments
        ]
    }


@router.delete("/comments/{comment_id}", dependencies=[Depends(csrf_protect)])
def admin_delete_comment(
    comment_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Yönetici moderasyonu ile yorumu siler."""
    comment = db.get(Comment, comment_id)
    if not comment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Yorum bulunamadı.")

    db.delete(comment)
    db.commit()
    return {"message": "Yorum yönetici tarafından kaldırıldı."}
