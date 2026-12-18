#!/usr/bin/env sh
set -eu

# Veritabanı tablolarını güncelle (hata alsa bile sunucunun çökmemesini sağla veya logla)
echo "Alembic veritabanı migrasyonları kontrol ediliyor..."
alembic upgrade head || echo "Uyarı: Alembic migration başarısız oldu veya veritabanı henüz hazır değil."

# INITIAL_ADMIN_* ortam değişkenleri verilmişse ve henüz yönetici yoksa oluştur
python -m app.cli create-admin-if-configured || true

# Sunucuyu ters vekil (HTTPS proxy) başlıklarıyla başlat
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips="*"

