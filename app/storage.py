"""Medya depolama soyutlama katmanı.

Yerel geliştirme için LocalStorageBackend kullanır; üretimde
Cloudflare R2 (S3 uyumlu) depolama için R2StorageBackend sağlar.
"""

from abc import ABC, abstractmethod
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
import uuid

from fastapi import HTTPException, UploadFile, status

from app.config import get_settings


class StorageBackend(ABC):
    """Tüm depolama sürücüleri için ortak arayüz."""

    @abstractmethod
    async def save_upload(
        self,
        upload_file: UploadFile,
        folder: str,
        extension: str,
        max_bytes: int,
    ) -> tuple[str, int, bytes]:
        """Yüklenen dosyayı kaydeder; (anahtar, boyut_bayt, ilk_baytlar) döndürür."""

    @abstractmethod
    def delete_file(self, key: str | None) -> None:
        """Verilen anahtardaki dosyayı siler."""

    @abstractmethod
    def get_local_path(self, key: str) -> Path | None:
        """Yerel depolama için güvenli dosya yolunu döndürür."""

    @abstractmethod
    def get_media_url(self, key: str | None) -> str | None:
        """İstemcinin dosyaya erişebileceği URL'yi döndürür."""


async def _read_upload_bounded(upload_file: UploadFile, max_bytes: int) -> tuple[BytesIO, int, bytes]:
    """Yüklenen dosyayı boyut sınırını aşmadan belleğe alır."""
    buf = BytesIO()
    total_bytes = 0
    header_bytes = bytearray()
    chunk_size = 1024 * 1024  # 1 MB

    while True:
        chunk = await upload_file.read(chunk_size)
        if not chunk:
            break
        total_bytes += len(chunk)
        if len(header_bytes) < 64:
            needed = 64 - len(header_bytes)
            header_bytes.extend(chunk[:needed])
        if total_bytes > max_bytes:
            limit_mb = max_bytes // (1024 * 1024)
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Dosya boyutu izin verilen sınırı ({limit_mb} MB) aşıyor.",
            )
        buf.write(chunk)

    if total_bytes == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Boş dosya yüklenemez.",
        )

    buf.seek(0)
    return buf, total_bytes, bytes(header_bytes)


class LocalStorageBackend(StorageBackend):
    """Yerel disk tabanlı güvenli depolama sürücüsü."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _safe_resolve(self, key: str) -> Path:
        """Yol geçişi (path traversal) saldırılarını engeller."""
        clean_key = key.lstrip("/\\")
        target = (self.root_dir / clean_key).resolve()
        if not target.is_relative_to(self.root_dir):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Geçersiz dosya yolu.",
            )
        return target

    async def save_upload(
        self,
        upload_file: UploadFile,
        folder: str,
        extension: str,
        max_bytes: int,
    ) -> tuple[str, int, bytes]:
        safe_folder = folder.strip("/\\")
        target_dir = self._safe_resolve(safe_folder)
        target_dir.mkdir(parents=True, exist_ok=True)

        unique_name = f"{uuid.uuid4().hex}{extension}"
        relative_key = f"{safe_folder}/{unique_name}"
        target_path = self._safe_resolve(relative_key)

        total_bytes = 0
        header_bytes = bytearray()
        chunk_size = 1024 * 1024  # 1 MB parçalarla bellek dostu yazım

        try:
            with open(target_path, "wb") as out_file:
                while True:
                    chunk = await upload_file.read(chunk_size)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if len(header_bytes) < 64:
                        needed = 64 - len(header_bytes)
                        header_bytes.extend(chunk[:needed])
                    if total_bytes > max_bytes:
                        out_file.close()
                        target_path.unlink(missing_ok=True)
                        limit_mb = max_bytes // (1024 * 1024)
                        raise HTTPException(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"Dosya boyutu izin verilen sınırı ({limit_mb} MB) aşıyor.",
                        )
                    out_file.write(chunk)
        except HTTPException:
            raise
        except Exception as exc:
            target_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Dosya kaydedilirken beklenmeyen bir hata oluştu.",
            ) from exc

        if total_bytes == 0:
            target_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Boş dosya yüklenemez.",
            )

        return relative_key, total_bytes, bytes(header_bytes)

    def save_bytes(self, content: BinaryIO, folder: str, extension: str) -> str:
        """Sunucu tarafında üretilen baytları kaydeder."""
        safe_folder = folder.strip("/\\")
        target_dir = self._safe_resolve(safe_folder)
        target_dir.mkdir(parents=True, exist_ok=True)
        relative_key = f"{safe_folder}/{uuid.uuid4().hex}{extension}"
        target_path = self._safe_resolve(relative_key)
        with open(target_path, "wb") as out_file:
            out_file.write(content.read())
        return relative_key

    def delete_file(self, key: str | None) -> None:
        if not key:
            return
        try:
            target = self._safe_resolve(key)
            if target.is_file():
                target.unlink(missing_ok=True)
        except HTTPException:
            pass

    def get_local_path(self, key: str) -> Path | None:
        target = self._safe_resolve(key)
        return target if target.is_file() else None

    def get_media_url(self, key: str | None) -> str | None:
        if not key:
            return None
        return f"/media/{key.lstrip('/')}"


class R2StorageBackend(StorageBackend):
    """Cloudflare R2 (S3 uyumlu) nesne depolama sürücüsü."""

    def __init__(
        self,
        account_id: str,
        access_key_id: str,
        secret_access_key: str,
        bucket_name: str,
        public_base_url: str,
        client=None,
    ) -> None:
        self.account_id = account_id.strip()
        self.access_key_id = access_key_id.strip()
        self.secret_access_key = secret_access_key.strip()
        self.bucket_name = bucket_name.strip()
        self.public_base_url = public_base_url.strip().rstrip("/")
        self._client = client

    def _get_client(self):
        if self._client is not None:
            return self._client
        if not (self.account_id and self.access_key_id and self.secret_access_key and self.bucket_name):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Cloudflare R2 kimlik bilgileri eksik. Lütfen .env ayarlarını kontrol edin.",
            )
        import boto3

        self._client = boto3.client(
            "s3",
            endpoint_url=f"https://{self.account_id}.r2.cloudflarestorage.com",
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
            region_name="auto",
        )
        return self._client

    async def save_upload(
        self,
        upload_file: UploadFile,
        folder: str,
        extension: str,
        max_bytes: int,
    ) -> tuple[str, int, bytes]:
        safe_folder = folder.strip("/\\")
        relative_key = f"{safe_folder}/{uuid.uuid4().hex}{extension}"
        buf, total_bytes, header_bytes = await _read_upload_bounded(upload_file, max_bytes)

        client = self._get_client()
        extra_args = {}
        if upload_file.content_type:
            extra_args["ContentType"] = upload_file.content_type

        try:
            client.upload_fileobj(buf, self.bucket_name, relative_key, ExtraArgs=extra_args)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Medya dosyası Cloudflare R2 depolamaya yüklenemedi.",
            ) from exc

        return relative_key, total_bytes, header_bytes

    def delete_file(self, key: str | None) -> None:
        if not key:
            return
        try:
            client = self._get_client()
            client.delete_object(Bucket=self.bucket_name, Key=key.lstrip("/"))
        except Exception:
            pass

    def get_local_path(self, key: str) -> Path | None:
        return None

    def get_media_url(self, key: str | None) -> str | None:
        if not key:
            return None
        clean_key = key.lstrip("/")
        if self.public_base_url:
            return f"{self.public_base_url}/{clean_key}"
        try:
            client = self._get_client()
            return client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket_name, "Key": clean_key},
                ExpiresIn=3600,
            )
        except Exception:
            return None


def get_storage() -> StorageBackend:
    """Yapılandırmaya uygun depolama sürücüsünü döndürür."""
    settings = get_settings()
    if settings.STORAGE_BACKEND == "r2":
        return R2StorageBackend(
            account_id=settings.R2_ACCOUNT_ID,
            access_key_id=settings.R2_ACCESS_KEY_ID,
            secret_access_key=settings.R2_SECRET_ACCESS_KEY,
            bucket_name=settings.R2_BUCKET_NAME,
            public_base_url=settings.R2_PUBLIC_BASE_URL,
        )
    return LocalStorageBackend(settings.LOCAL_STORAGE_DIR)
