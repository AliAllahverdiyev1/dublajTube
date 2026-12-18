"""Medya dosyalarını (video, küçük resim, profil fotoğrafı) güvenli sunma ve HTTP Range akışı."""

import mimetypes
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import FileResponse, StreamingResponse

from app.storage import LocalStorageBackend, get_storage

router = APIRouter(tags=["Medya Akışı"])

EXTRA_MIME_TYPES = {
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def _iter_file_range(path: Path, start: int, end: int, chunk_size: int = 65536):
    """Belirtilen bayt aralığını parça parça okur."""
    with open(path, "rb") as f:
        f.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            read_len = min(chunk_size, remaining)
            data = f.read(read_len)
            if not data:
                break
            remaining -= len(data)
            yield data


@router.get("/media/{file_path:path}")
def serve_media(file_path: str, request: Request):
    """Yerel depolamadaki medya dosyalarını HTTP Range desteğiyle güvenli biçimde sunar."""
    storage = get_storage()
    if not isinstance(storage, LocalStorageBackend):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Yerel medya sunucusu aktif değil.",
        )

    local_path = storage.get_local_path(file_path)
    if not local_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Medya dosyası bulunamadı.")

    ext = local_path.suffix.lower()
    content_type = EXTRA_MIME_TYPES.get(ext) or mimetypes.guess_type(str(local_path))[0] or "application/octet-stream"
    file_size = local_path.stat().st_size

    range_header = request.headers.get("range")
    if range_header and range_header.startswith("bytes="):
        byte_spec = range_header.replace("bytes=", "", 1).split(",")[0].strip()
        parts = byte_spec.split("-")
        try:
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE) from exc

        if start < 0 or start >= file_size or end < start:
            raise HTTPException(
                status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE,
                headers={"Content-Range": f"bytes */{file_size}"},
            )

        end = min(end, file_size - 1)
        content_length = end - start + 1
        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(content_length),
            "X-Content-Type-Options": "nosniff",
        }
        return StreamingResponse(
            _iter_file_range(local_path, start, end),
            status_code=status.HTTP_206_PARTIAL_CONTENT,
            media_type=content_type,
            headers=headers,
        )

    return FileResponse(
        path=local_path,
        media_type=content_type,
        headers={
            "Accept-Ranges": "bytes",
            "X-Content-Type-Options": "nosniff",
        },
    )
