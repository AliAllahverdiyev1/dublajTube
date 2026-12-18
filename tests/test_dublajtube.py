"""DublajTube uçtan uca iş akışı ve güvenlik testleri."""

from pathlib import Path
import shutil

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.database import Base, create_db_engine, get_db
from app.main import create_app
from app.models import User
from app.rate_limit import rate_limiter
from app.security import hash_password
from app.services.video_service import reset_view_cooldowns


# Geçerli minimal MP4 (ftyp kutusu) ve PNG başlık baytları
SAMPLE_MP4_BYTES = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41" + b"\x00" * 128
SAMPLE_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 64


@pytest.fixture()
def test_env(tmp_path: Path, monkeypatch):
    """Her test için izole SQLite veritabanı ve depolama dizini hazırlar."""
    db_file = tmp_path / "test_dublajtube.db"
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    get_settings.cache_clear()
    rate_limiter.reset()
    reset_view_cooldowns()

    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)

    app = create_app()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    yield app, TestingSessionLocal, storage_dir

    app.dependency_overrides.clear()
    engine.dispose()
    shutil.rmtree(storage_dir, ignore_errors=True)
    get_settings.cache_clear()


def _csrf_headers(client: TestClient) -> dict[str, str]:
    """İstemcinin ana sayfayı açarak CSRF çerezi almasını sağlar."""
    if not client.cookies.get("dublajtube_csrf"):
        client.get("/")
    token = client.cookies.get("dublajtube_csrf", "")
    return {"X-CSRF-Token": token}


def _register_and_login(client: TestClient, username: str, email: str, password: str = "GucluSifre123"):
    headers = _csrf_headers(client)
    resp = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "email": email,
            "password": password,
            "password_confirm": password,
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_1_2_3_register_login_logout_and_csrf(test_env):
    app, _SessionLocal, _storage = test_env
    client = TestClient(app)

    # CSRF olmadan POST reddedilmeli
    no_csrf = client.post(
        "/api/auth/register",
        json={
            "username": "deneme1",
            "email": "deneme1@example.com",
            "password": "GucluSifre123",
            "password_confirm": "GucluSifre123",
        },
    )
    assert no_csrf.status_code == 403

    # Başarılı kayıt
    _register_and_login(client, "ahmet_dublaj", "ahmet@example.com")
    
    # recovery_pin olmadan (varsayılan "000000" ile) kayıt testi
    headers = _csrf_headers(client)
    res_pinless = client.post(
        "/api/auth/register",
        json={
            "username": "pinless_user",
            "email": "pinless@example.com",
            "password": "GucluSifre123",
            "password_confirm": "GucluSifre123",
        },
        headers=headers,
    )
    assert res_pinless.status_code in (200, 201)
    
    # pinless_user çıkış yapar
    logout_resp = client.post("/api/auth/logout", headers=_csrf_headers(client))
    assert logout_resp.status_code == 200

    # Ahmet tekrar giriş yap
    ok_login = client.post(
        "/api/auth/login",
        json={"email": "ahmet@example.com", "password": "GucluSifre123"},
        headers=_csrf_headers(client),
    )
    assert ok_login.status_code == 200

    me = client.get("/api/auth/me").json()
    assert me["authenticated"] is True
    assert me["user"]["username"] == "ahmet_dublaj"

    # Çıkış yap
    logout_resp = client.post("/api/auth/logout", headers=_csrf_headers(client))
    assert logout_resp.status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is False

    # Yanlış parola ile giriş başarısız
    bad_login = client.post(
        "/api/auth/login",
        json={"email": "ahmet@example.com", "password": "YanlisSifre1"},
        headers=_csrf_headers(client),
    )
    assert bad_login.status_code == 401

    # Doğru parola ile giriş başarılı
    ok_login = client.post(
        "/api/auth/login",
        json={"email": "ahmet@example.com", "password": "GucluSifre123"},
        headers=_csrf_headers(client),
    )
    assert ok_login.status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is True


def test_4_google_oauth_unconfigured_behavior(test_env):
    app, _SessionLocal, _storage = test_env
    client = TestClient(app)

    status_resp = client.get("/api/auth/google/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["enabled"] is False
    assert "GOOGLE_CLIENT_ID" in status_resp.json()["required_env_vars"]

    login_resp = client.get("/api/auth/google/login")
    assert login_resp.status_code == 503


def test_5_6_7_8_9_10_11_12_14_full_video_social_and_authz_flows(test_env):
    app, _SessionLocal, _storage = test_env
    owner_client = TestClient(app)
    viewer_client = TestClient(app)

    _register_and_login(owner_client, "kanal_sahibi", "sahip@example.com")
    _register_and_login(viewer_client, "izleyici_uye", "izleyici@example.com")

    # Geçersiz uzantılı dosya yükleme reddedilmeli
    bad_upload = owner_client.post(
        "/api/videos",
        data={
            "title": "Geçersiz Dosya",
            "description": "Test",
            "category": "Dublaj",
            "language_pair": "İngilizce → Türkçe",
        },
        files={"video_file": ("zararli.exe", b"MZ\x90\x00", "application/octet-stream")},
        headers=_csrf_headers(owner_client),
    )
    assert bad_upload.status_code == 400

    # Geçerli MP4 + PNG küçük resim yükleme
    upload_resp = owner_client.post(
        "/api/videos",
        data={
            "title": "Kısa Anime Dublajı",
            "description": "Türkçe seslendirme denemesi.",
            "category": "Animasyon",
            "language_pair": "Japonca → Türkçe",
            "duration_seconds": "95",
        },
        files={
            "video_file": ("sahne.mp4", SAMPLE_MP4_BYTES, "video/mp4"),
            "thumbnail_file": ("kapak.png", SAMPLE_PNG_BYTES, "image/png"),
        },
        headers=_csrf_headers(owner_client),
    )
    assert upload_resp.status_code == 201, upload_resp.text
    video = upload_resp.json()["video"]
    video_id = video["id"]
    owner_id = video["owner"]["id"]
    assert video["duration_formatted"] == "1:35"

    # Medya akışı (normal ve Range 206)
    media_full = viewer_client.get(video["video_url"])
    assert media_full.status_code == 200
    media_range = viewer_client.get(video["video_url"], headers={"Range": "bytes=0-15"})
    assert media_range.status_code == 206
    assert media_range.headers["content-range"].startswith("bytes 0-15/")

    # Arama ve kategori filtreleme
    search_resp = viewer_client.get("/api/videos?q=Anime&category=Animasyon")
    assert search_resp.status_code == 200
    assert search_resp.json()["count"] == 1

    # İzleme sayfası + akıllı izlenme sayacı (tekrar istekte çift saymaz)
    watch_html = viewer_client.get(f"/izle/{video_id}")
    assert watch_html.status_code == 200
    assert "Kısa Anime Dublajı" in watch_html.text

    v1 = viewer_client.post(f"/api/videos/{video_id}/view", headers=_csrf_headers(viewer_client)).json()
    v2 = viewer_client.post(f"/api/videos/{video_id}/view", headers=_csrf_headers(viewer_client)).json()
    assert v1["counted"] is True and v1["view_count"] == 1
    assert v2["counted"] is False and v2["view_count"] == 1

    # İzleme geçmişi kaydı ve kaldırma
    hist = viewer_client.get("/api/users/me/history").json()
    assert len(hist["items"]) == 1
    del_hist = viewer_client.delete(f"/api/users/me/history/{video_id}", headers=_csrf_headers(viewer_client))
    assert del_hist.status_code == 200
    assert len(viewer_client.get("/api/users/me/history").json()["items"]) == 0

    # Beğeni ve beğeniyi geri çekme
    like1 = viewer_client.post(f"/api/videos/{video_id}/like", headers=_csrf_headers(viewer_client)).json()
    assert like1["liked"] is True and like1["like_count"] == 1
    like2 = viewer_client.post(f"/api/videos/{video_id}/like", headers=_csrf_headers(viewer_client)).json()
    assert like2["liked"] is False and like2["like_count"] == 0

    # Yorum ekleme, XSS güvenli çıktı kontrolü ve silme
    xss_payload = '<script>alert("xss")</script>'
    c_resp = viewer_client.post(
        f"/api/videos/{video_id}/comments",
        json={"content": f"Harika iş! {xss_payload}"},
        headers=_csrf_headers(viewer_client),
    )
    assert c_resp.status_code == 201
    comment_id = c_resp.json()["comment"]["id"]

    # HTML sayfasında ham <script> etiketi kaçışlı (escaped) olmalı
    page_after_comment = viewer_client.get(f"/izle/{video_id}").text
    assert "<script>alert(\"xss\")</script>" not in page_after_comment
    assert "&lt;script&gt;alert" in page_after_comment

    # Başkası başkasının yorumunu silemez
    unauth_del_comment = owner_client.delete(
        f"/api/comments/{comment_id}",
        headers=_csrf_headers(owner_client),
    )
    assert unauth_del_comment.status_code == 403

    # Yorum sahibi kendi yorumunu silebilir
    ok_del_comment = viewer_client.delete(
        f"/api/comments/{comment_id}",
        headers=_csrf_headers(viewer_client),
    )
    assert ok_del_comment.status_code == 200

    # Abone olma / çıkma ve kendine abone olmayı engelleme
    self_sub = owner_client.post(f"/api/users/{owner_id}/subscribe", headers=_csrf_headers(owner_client))
    assert self_sub.status_code == 400

    sub1 = viewer_client.post(f"/api/users/{owner_id}/subscribe", headers=_csrf_headers(viewer_client)).json()
    assert sub1["subscribed"] is True and sub1["subscriber_count"] == 1
    sub2 = viewer_client.post(f"/api/users/{owner_id}/subscribe", headers=_csrf_headers(viewer_client)).json()
    assert sub2["subscribed"] is False and sub2["subscriber_count"] == 0

    # Profil düzenleme ve profil fotoğrafı yükleme
    prof_resp = viewer_client.put(
        "/api/users/me/profile",
        json={"username": "izleyici_yeni", "bio": "Dublaj tutkunu"},
        headers=_csrf_headers(viewer_client),
    )
    assert prof_resp.status_code == 200
    avatar_resp = viewer_client.post(
        "/api/users/me/avatar",
        files={"avatar_file": ("avatar.png", SAMPLE_PNG_BYTES, "image/png")},
        headers=_csrf_headers(viewer_client),
    )
    assert avatar_resp.status_code == 200

    # Yetkisiz video silme ve düzenleme engellenmeli
    unauth_edit = viewer_client.put(
        f"/api/videos/{video_id}",
        json={
            "title": "Yetkisiz",
            "description": "",
            "category": "Dublaj",
            "language_pair": "İngilizce → Türkçe",
        },
        headers=_csrf_headers(viewer_client),
    )
    assert unauth_edit.status_code == 403

    unauth_del = viewer_client.delete(f"/api/videos/{video_id}", headers=_csrf_headers(viewer_client))
    assert unauth_del.status_code == 403

    # Sahibi kendi videosunu düzenleyebilir ve silebilir
    ok_edit = owner_client.put(
        f"/api/videos/{video_id}",
        json={
            "title": "Güncellenmiş Dublaj Başlığı",
            "description": "Yeni açıklama",
            "category": "Dublaj",
            "language_pair": "İngilizce → Türkçe",
        },
        headers=_csrf_headers(owner_client),
    )
    assert ok_edit.status_code == 200

    ok_del = owner_client.delete(f"/api/videos/{video_id}", headers=_csrf_headers(owner_client))
    assert ok_del.status_code == 200
    assert owner_client.get(f"/api/videos/{video_id}").status_code == 404


def test_13_admin_moderation_and_rbac(test_env):
    app, SessionLocal, _storage = test_env
    user_client = TestClient(app)
    admin_client = TestClient(app)

    _register_and_login(user_client, "normal_uye", "normal@example.com")

    # Doğrudan veritabanında yönetici kullanıcı oluştur
    with SessionLocal() as db:
        admin = User(
            username="yonetici",
            email="admin@example.com",
            password_hash=hash_password("AdminSifre123"),
            role="admin",
        )
        db.add(admin)
        db.commit()
        normal_user = db.scalar(select(User).where(User.username == "normal_uye"))
        normal_id = normal_user.id

    # Normal kullanıcı yönetim API'sine ve sayfasına erişemez
    assert user_client.get("/api/admin/stats").status_code == 403
    assert user_client.get("/yonetim").status_code == 403

    # Yönetici girişi
    login_admin = admin_client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": "AdminSifre123"},
        headers=_csrf_headers(admin_client),
    )
    assert login_admin.status_code == 200
    assert admin_client.get("/yonetim").status_code == 200

    # Normal kullanıcı bir video ve yorum yüklesin
    up = user_client.post(
        "/api/videos",
        data={
            "title": "Moderasyon Test Videosu",
            "description": "",
            "category": "Diğer",
            "language_pair": "Türkçe (Orijinal)",
        },
        files={"video_file": ("test.mp4", SAMPLE_MP4_BYTES, "video/mp4")},
        headers=_csrf_headers(user_client),
    ).json()
    vid_id = up["video"]["id"]

    cm = user_client.post(
        f"/api/videos/{vid_id}/comments",
        json={"content": "Kural dışı yorum"},
        headers=_csrf_headers(user_client),
    ).json()
    cm_id = cm["comment"]["id"]

    # Yönetici istatistikleri görür, yorumu ve videoyu siler, kullanıcıyı engeller
    stats = admin_client.get("/api/admin/stats").json()
    assert stats["total_users"] == 2
    assert stats["total_videos"] == 1

    assert admin_client.delete(f"/api/admin/comments/{cm_id}", headers=_csrf_headers(admin_client)).status_code == 200
    assert admin_client.delete(f"/api/admin/videos/{vid_id}", headers=_csrf_headers(admin_client)).status_code == 200

    blk = admin_client.patch(
        f"/api/admin/users/{normal_id}/block",
        json={"is_blocked": True},
        headers=_csrf_headers(admin_client),
    )
    assert blk.status_code == 200 and blk.json()["is_blocked"] is True

    # Engellenen kullanıcının mevcut oturumu sonlandırılmış olmalı
    assert user_client.get("/api/auth/me").json()["authenticated"] is False


def test_15_security_path_traversal_rate_limit_and_pages(test_env, monkeypatch):
    app, _SessionLocal, _storage = test_env
    client = TestClient(app)

    # Yol geçişi (path traversal) engellenmeli
    trav = client.get("/media/../../app/config.py")
    assert trav.status_code in {400, 404}

    # Tüm genel sayfalar 200 döndürmeli
    for path in ["/", "/kesfet", "/giris", "/kayit", "/api/health"]:
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} beklenmeyen durum: {resp.status_code}"

    # Giriş gerektiren sayfalar oturumsuzken /giris'e yönlendirmeli
    for path in ["/abonelikler", "/gecmis", "/begenilenler", "/kanalim", "/yukle", "/yonetim"]:
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 302
        assert "/giris" in resp.headers["location"]

    # Hız sınırlama (rate limit) aktifken aşırı istek 429 vermeli
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    get_settings.cache_clear()
    rate_limiter.reset()

    headers = _csrf_headers(client)
    statuses = []
    for _ in range(17):
        r = client.post(
            "/api/auth/login",
            json={"email": "olmayan@example.com", "password": "TestSifre123"},
            headers=headers,
        )
        statuses.append(r.status_code)
    assert 429 in statuses


def test_16_deployment_helpers_postgres_url_and_r2_storage():
    import asyncio
    from io import BytesIO
    from fastapi import UploadFile
    from app.database import normalize_database_url
    from app.storage import R2StorageBackend

    # Render/Railway postgres:// şeması psycopg3'e dönüştürülmeli
    assert normalize_database_url("postgres://u:p@host:5432/db").startswith("postgresql+psycopg://")
    assert normalize_database_url("postgresql://u:p@host:5432/db").startswith("postgresql+psycopg://")

    # Mock S3 istemcisi ile R2StorageBackend testi
    class DummyS3Client:
        def __init__(self):
            self.uploaded = {}
            self.deleted = []

        def upload_fileobj(self, fileobj, bucket, key, ExtraArgs=None):
            self.uploaded[(bucket, key)] = (fileobj.read(), ExtraArgs)

        def delete_object(self, Bucket, Key):
            self.deleted.append((Bucket, Key))

    dummy = DummyS3Client()
    r2 = R2StorageBackend(
        account_id="acc123",
        access_key_id="ak",
        secret_access_key="sk",
        bucket_name="dublaj-bucket",
        public_base_url="https://cdn.dublajtube.example",
        client=dummy,
    )

    upload = UploadFile(filename="clip.mp4", file=BytesIO(SAMPLE_MP4_BYTES))
    rel_key, size_bytes, header = asyncio.run(
        r2.save_upload(upload, folder="videos", extension=".mp4", max_bytes=1024 * 1024)
    )
    assert rel_key.startswith("videos/") and rel_key.endswith(".mp4")
    assert size_bytes == len(SAMPLE_MP4_BYTES)
    assert header.startswith(SAMPLE_MP4_BYTES[:12])
    assert r2.get_media_url(rel_key) == f"https://cdn.dublajtube.example/{rel_key}"

    r2.delete_file(rel_key)
    assert ("dublaj-bucket", rel_key) in dummy.deleted


