"""Veritabanı motoru ve oturum yönetimi.

Hem yerel geliştirmede SQLite hem de gelecekte üretim ortamında
PostgreSQL ile uyumlu çalışacak şekilde yapılandırılmıştır.
"""

from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Tüm SQLAlchemy modelleri için temel sınıf."""


def normalize_database_url(database_url: str) -> str:
    """Render/Railway gibi platformlardan gelen postgres:// adreslerini psycopg3 uyumlu hale getirir."""
    if database_url.startswith("postgres://"):
        return "postgresql+psycopg://" + database_url[len("postgres://") :]
    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url[len("postgresql://") :]
    return database_url


def ensure_users_columns_exist(engine: Engine) -> None:
    """users tablosunda recovery_pin ve plain_password kolonlarının var olduğundan emin olur.

    Render PostgreSQL veya diğer üretim/geliştirme ortamlarında eksik kolonlardan
    kaynaklanan SQLAlchemy ProgrammingError hatalarını önlemek için otomatik ALTER TABLE çalıştırır.
    """
    try:
        inspector = inspect(engine)
        if "users" not in inspector.get_table_names():
            return

        existing_columns = {col["name"] for col in inspector.get_columns("users")}

        with engine.begin() as conn:
            if "plain_password" not in existing_columns:
                try:
                    conn.execute(text("ALTER TABLE users ADD COLUMN plain_password VARCHAR(255)"))
                except Exception:
                    pass

            if "recovery_pin" not in existing_columns:
                try:
                    conn.execute(text("ALTER TABLE users ADD COLUMN recovery_pin VARCHAR(20) DEFAULT '000000'"))
                except Exception:
                    pass
    except Exception:
        # Veritabanı henüz hazır değilse veya bağlantı hatası varsa sessizce geç
        pass


def create_db_engine(database_url: str) -> Engine:
    """Verilen bağlantı adresine uygun SQLAlchemy Engine oluşturur."""
    database_url = normalize_database_url(database_url)
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}

    if is_sqlite and database_url != "sqlite:///:memory:":
        # SQLite dosya dizininin var olduğundan emin ol
        raw_path = database_url.replace("sqlite:///", "", 1)
        Path(raw_path).parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(
        database_url,
        connect_args=connect_args,
        pool_pre_ping=True,
        future=True,
    )

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _enable_sqlite_foreign_keys(dbapi_conn, _connection_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    # Otomatik şema kontrolü ve eksik kolon migrasyonu
    ensure_users_columns_exist(engine)

    return engine


settings = get_settings()
engine = create_db_engine(settings.DATABASE_URL)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI bağımlılığı olarak veritabanı oturumu sağlar."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

