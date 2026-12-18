"""DublajTube platform sabitleri (kategoriler, dil çiftleri, izin verilen dosya türleri)."""

VIDEO_CATEGORIES: list[str] = [
    "Dublaj",
    "Film ve Dizi",
    "Animasyon",
    "Oyun",
    "Eğitim",
    "Teknoloji",
    "Belgesel",
    "Komedi",
    "Müzik",
    "Podcast",
    "Diğer",
]

LANGUAGE_PAIRS: list[str] = [
    "İngilizce → Türkçe",
    "Japonca → Türkçe",
    "Korece → Türkçe",
    "İspanyolca → Türkçe",
    "Almanca → Türkçe",
    "Fransızca → Türkçe",
    "Rusça → Türkçe",
    "Türkçe → İngilizce",
    "Türkçe (Orijinal)",
    "Diğer",
]

ALLOWED_VIDEO_EXTENSIONS: dict[str, set[str]] = {
    ".mp4": {"video/mp4", "application/mp4"},
    ".webm": {"video/webm"},
    ".mov": {"video/quicktime", "video/mp4"},
}

ALLOWED_IMAGE_EXTENSIONS: dict[str, set[str]] = {
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".png": {"image/png"},
    ".webp": {"image/webp"},
}
