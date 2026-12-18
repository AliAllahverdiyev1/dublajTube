# DublajTube Üretim Dağıtım (Deployment) Kılavuzu

Bu doküman, DublajTube platformunun herkesin internetten erişebileceği canlı bir sunucuya taşınması için adım adım rehber sunar.

---

## Seçenek 1: GitHub + Bulut Platformu (Render veya Railway) + Cloudflare R2

Bulut konteynerlerinde sunucu yeniden başladığında yerel disk sıfırlanır. Bu yüzden veriler **PostgreSQL** veritabanında, videolar ise **Cloudflare R2** nesne depolamada saklanmalıdır.

### Adım 1: Projeyi GitHub'a Yükleyin
1. GitHub hesabınızda yeni bir **Private** veya **Public** depo (repository) oluşturun (ör. `dublajtube`).
2. `C:\Users\user\.gemini\antigravity\scratch\dublajtube` klasörünü GitHub'a yükleyin (Git kurduktan sonra `git init`, `git add .`, `git commit`, `git push` veya GitHub Desktop / GitHub web üzerinden yükleme ile).
   > **Not:** `.gitignore` dosyası `.env`, `data/`, `storage/` ve `.venv/` klasörlerini otomatik olarak hariç tutar; gizli anahtarlarınız GitHub'a yüklenmez.

### Adım 2: Cloudflare R2 Depolama Oluşturun (Ücretsiz Başlangıç Kotası Vardır)
1. Cloudflare hesabınıza girin > **R2 Object Storage** > **Create bucket** (ör. `dublajtube-media`).
2. Bucket ayarlarından **Public Access (r2.dev subdomain)** veya özel alan adınızı açın ve adresini kopyalayın (`https://pub-xxxx.r2.dev`).
3. **Manage R2 API Tokens** bölümünden **Object Read & Write** yetkili bir API token oluşturup `Account ID`, `Access Key ID` ve `Secret Access Key` değerlerini kaydedin.

### Adım 3: Render.com Üzerinden Ücretsiz Yayınlayın (Kart Gerektirmez)
Projede hazır `Dockerfile`, `start.sh` ve ücretsiz plana ayarlı `render.yaml` dosyaları mevcuttur:
- **Render.com için:**
  1. [Render](https://render.com/) hesabınıza GitHub ile giriş yapın.
  2. **New + > Blueprint** seçin ve GitHub'daki `dublajtube` deponuzu bağlayın.
  3. **Apply** butonuna basın; Render ücretsiz PostgreSQL veritabanını ve ücretsiz web servisini otomatik kuracaktır.
  4. İlk yönetici hesabını oluşturmak için Render panelinde servisinizin **Environment** sekmesine şu 3 değişkeni ekleyin:
     - `INITIAL_ADMIN_USERNAME` (ör. `ali_admin`)
     - `INITIAL_ADMIN_EMAIL`
     - `INITIAL_ADMIN_PASSWORD` (en az 8 karakter, harf + rakam)
  5. İleride kullanıcılar arttığında videoların sunucu yeniden başlatmalarında silinmemesi için **Environment** sekmesinde `STORAGE_BACKEND=r2` yapıp `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_PUBLIC_BASE_URL` değerlerini eklemeniz yeterlidir.
  *(Not: Render'ın ücretsiz web servisi 15 dakika işlem olmazsa uyku moduna geçer, ilk giren kişide ~30-50 saniyede uyanır. Ücretsiz Render PostgreSQL süresi dolarsa veritabanını ücretsiz Neon/Supabase PostgreSQL'e `DATABASE_URL` değiştirerek kolayca taşıyabilirsiniz.)*

Konteyner başlarken `start.sh` otomatik olarak `alembic upgrade head` çalıştırır ve sunucuyu başlatır.

---

## Seçenek 2: Tek Bir Linux VPS Sunucusunda Yayın (Docker veya Doğrudan)

Hetzner, DigitalOcean veya Contabo gibi bir Ubuntu VPS sunucunuz varsa, hem veritabanı hem de videolar sunucunun kalıcı diskinde güvenle saklanabilir:

1. Sunucuya projeyi klonlayın ve `.env.example` dosyasını `.env` olarak kopyalayın.
2. `.env` içinde:
   - `APP_ENV=production`
   - `DEBUG=false`
   - `COOKIE_SECURE=true`
   - `BASE_URL=https://alanadiniz.com`
   - `SECRET_KEY` (rastgele en az 32 karakter)
   - `DATABASE_URL=postgresql+psycopg://kullanici:sifre@localhost:5432/dublajtube`
3. Veritabanı tablolarını ve ilk yöneticiyi oluşturun:
   ```bash
   alembic upgrade head
   python -m app.cli create-admin
   ```
4. Caddy ile otomatik ücretsiz HTTPS sertifikası bağlayın:
   ```caddy
   alanadiniz.com {
       reverse_proxy 127.0.0.1:8000
   }
   ```

## Veritabanı Yedekleme (PostgreSQL)

```bash
pg_dump -Fc "$DATABASE_URL" > /backups/dublajtube_$(date +%F).dump
```
