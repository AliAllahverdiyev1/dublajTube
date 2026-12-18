"""DublajTube güvenli yönetim CLI araçları.

İlk yönetici hesabını üretim veya yerel ortamda güvenli şekilde oluşturmak için:
    python -m app.cli create-admin
"""

import argparse
import getpass
import sys

from sqlalchemy import func, select

from app.config import get_settings
from app.database import SessionLocal
from app.models import User
from app.security import hash_password, validate_password_strength, validate_username


def create_admin_command() -> int:
    """Ortam değişkenlerinden veya etkileşimli girişten ilk yöneticiyi oluşturur."""
    settings = get_settings()

    username = settings.INITIAL_ADMIN_USERNAME.strip()
    email = settings.INITIAL_ADMIN_EMAIL.strip().lower()
    password = settings.INITIAL_ADMIN_PASSWORD

    if not username:
        username = input("Yönetici kullanıcı adı: ").strip()
    if not email:
        email = input("Yönetici e-posta adresi: ").strip().lower()
    if not password:
        password = getpass.getpass("Yönetici parolası: ")
        password_confirm = getpass.getpass("Yönetici parolası (tekrar): ")
        if password != password_confirm:
            print("Hata: Parolalar eşleşmiyor.", file=sys.stderr)
            return 1

    ok_user, msg_user = validate_username(username)
    if not ok_user:
        print(f"Hata: {msg_user}", file=sys.stderr)
        return 1

    if "@" not in email or "." not in email:
        print("Hata: Geçerli bir e-posta adresi girin.", file=sys.stderr)
        return 1

    ok_pw, msg_pw = validate_password_strength(password)
    if not ok_pw:
        print(f"Hata: {msg_pw}", file=sys.stderr)
        return 1

    db = SessionLocal()
    try:
        existing_by_email = db.scalar(
            select(User).where(func.lower(User.email) == email)
        )
        if existing_by_email:
            existing_by_email.role = "admin"
            existing_by_email.is_blocked = False
            existing_by_email.password_hash = hash_password(password)
            db.commit()
            print(f"Mevcut kullanıcı '{existing_by_email.username}' yönetici yapıldı.")
            return 0

        existing_by_username = db.scalar(
            select(User).where(func.lower(User.username) == username.lower())
        )
        if existing_by_username:
            print("Hata: Bu kullanıcı adı zaten kullanımda.", file=sys.stderr)
            return 1

        admin_user = User(
            username=username,
            email=email,
            password_hash=hash_password(password),
            role="admin",
            bio="DublajTube Platform Yöneticisi",
        )
        db.add(admin_user)
        db.commit()
        print(f"Yönetici hesabı başarıyla oluşturuldu: {admin_user.username} ({admin_user.email})")
        return 0
    finally:
        db.close()


def create_admin_if_configured_command() -> int:
    """Ortam değişkenleri tanımlıysa ve yönetici yoksa ilk yöneticiyi oluşturur."""
    settings = get_settings()
    username = settings.INITIAL_ADMIN_USERNAME.strip()
    email = settings.INITIAL_ADMIN_EMAIL.strip().lower()
    password = settings.INITIAL_ADMIN_PASSWORD

    if not (username and email and password):
        return 0

    db = SessionLocal()
    try:
        existing_admin = db.scalar(select(User.id).where(User.role == "admin"))
        if existing_admin is not None:
            return 0
    finally:
        db.close()

    return create_admin_command()


def main() -> int:
    parser = argparse.ArgumentParser(description="DublajTube Yönetim CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("create-admin", help="Güvenli ilk yönetici hesabı oluşturur")
    subparsers.add_parser(
        "create-admin-if-configured",
        help="INITIAL_ADMIN_* değişkenleri tanımlıysa ve hiç yönetici yoksa yönetici oluşturur",
    )

    args = parser.parse_args()
    if args.command == "create-admin":
        return create_admin_command()
    if args.command == "create-admin-if-configured":
        return create_admin_if_configured_command()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
