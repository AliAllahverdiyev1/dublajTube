#!/usr/bin/env sh
set -eu

# Veritabanı tablolarını güncelle (mevcut verileri silmez)
alembic upgrade head

# INITIAL_ADMIN_* ortam değişkenleri verilmişse ve henüz yönetici yoksa oluştur
python -m app.cli create-admin-if-configured

# Sunucuyu ters vekil (HTTPS proxy) başlıklarıyla başlat
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips="*"
