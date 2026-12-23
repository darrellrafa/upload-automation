# Dualtime / IDWX Upload Automation, Multi-Store Sync & WhatsApp Bot

Sistem otomasi terintegrasi untuk katalog jam tangan mewah (*luxury watches*), sinkronisasi inventaris multi-platform (**Blogspot**, **Shopify Multi-Store**, **Google Sheets**, dan **YouTube Shorts**), sinkronisasi real-time antar toko Shopify berbasis webhook (**IDWX → Omniluxe, Oneluxe, Preownedwatch**), serta controller operasional real-time via **WhatsApp Bot (Green-API)** yang didukung oleh **Google Gemini Multimodal Vision**.

---

## 1. Ringkasan Arsitektur Sistem (System Architecture)

Sistem terdiri dari empat subsistem utama yang saling terhubung secara terdistribusi:

```mermaid
flowchart TD
    subgraph Ingestion ["1. Ingestion Engine"]
        BP[("Blogger / Blogspot<br/>(dualtime.id)")]
        UA["upload_automation.py<br/>(Continuous Monitor + Crash Recovery)"]
        GD[("Google Drive<br/>Video Assets")]
    end

    subgraph Core ["2. Store & Sales Platforms"]
        SP[("Shopify Source Store<br/>(IDWX Master Catalog)")]
        YT[("YouTube Channel<br/>(Shorts Unlisted)")]
        GS[("Google Sheets<br/>(Consignment & Slow Moving)")]
    end

    subgraph MultiStore ["3. Real-Time Multi-Store Product Sync (Standalone)"]
        SY["shopify_sync_app.py + shopify_sync.py<br/>(HMAC Webhook + fcntl.flock)"]
        D1[("Omniluxe<br/>(omniluxe.id)")]
        D2[("Oneluxe<br/>(oneluxe.id)")]
        D3[("Preownedwatch<br/>(preownedwatch-id.com)")]
    end

    subgraph Controller ["4. Live Webhook Controller (Admin Internal)"]
        WA["WhatsApp Group / Private Chat<br/>(Green-API)"]
        FA["flask_app.py<br/>(PythonAnywhere Server)"]
        GV["Gemini Multimodal AI<br/>(Visual Watch ID)"]
    end

    subgraph CS_Service ["5. Customer Service AI Concierge (Kanal Publik)"]
        IG["Instagram DM (Meta Graph API)<br/>& WhatsApp CS Publik"]
        CS["cs_app.py<br/>(Dedicated CS Flask Server)"]
        GC["Gemini 2.0 Flash<br/>(Luxury Concierge AI)"]
    end

    BP -->|"Scan Post 5 Menit"| UA
    UA -->|"1. Upload Produk & Foto"| SP
    UA -->|"2. Tambah 'SKU Shopify' jika -1/-2"| BP
    UA -->|"3. Antrean Video & Audio Mix"| YT
    UA -->|"4. Update Status Baru"| GS
    GD -->|"Download Video Mentah"| UA

    SP -->|"Webhooks: create / update / delete / inventory"| SY
    SY -->|"Paralel (Hanya Consignment PS + Featured)"| D1
    SY -->|"Paralel (Hanya Consignment PS + Featured)"| D2
    SY -->|"Paralel (Hanya Consignment PS + Featured)"| D3

    WA <-->|"Perintah SOLD, REPRICE, TAKEDOWN, REPOST, IDENTIFIKASI, FOTO (Japri)"| FA
    FA <-->|"Update Status, Stok, Compare Price"| SP
    FA <-->|"Update Teks Harga, Coret, & Last Post"| BP
    FA <-->|"Update Status, Notes, Form, Owner, Sales"| GS
    FA <-->|"Analisis Foto Jam & Verifikasi Visual"| GV

    IG <-->|"Chat Tanya Jam, Budget, Rekomendasi"| CS
    CS <-->|"Query HANYA Produk ACTIVE & Stok > 0"| SP
    CS <-->|"Generate Respon Ramah & Berkelas"| GC
    CS -.->|"ISOLASI TOTAL (Zero-Access: Tidak Terhubung)"| GS
```

1. **`upload_automation.py` (Ingestion & Upload Engine)**:  
   Memonitor postingan baru di Blogger secara otomatis setiap 5 menit, mengklasifikasikan jenis produk (`NOTSYNC`, `TWP`, `PHOTO STUDIO`, `PHOTO OWNER`), mengekstrak data katalog (judul, SKU, harga, tahun, foto resolusi tinggi), mengunggahnya ke Shopify dengan proteksi *crash-recovery* (`upload_checkpoints.json`) dan cek handle live, mengunggah video ke YouTube Shorts, serta melakukan sinkronisasi balik (*reverse-sync*) penulisan `SKU Shopify: [SKU]` pada artikel Blogspot jika SKU bertanda strip (`-1`, `-2`).
2. **`shopify_sync.py` & `shopify_sync_app.py` (Real-Time Multi-Store Product Sync — Standalone Web App)**:  
   Layanan webhook Flask mandiri (terpisah dari Bot WA) yang menyinkronkan produk **Consignment Photo Studio & Featured (Watches)** secara real-time dan paralel dari Shopify sumber (**IDWX**) ke 3 toko Shopify tujuan (**Omniluxe**, **Oneluxe**, **Preownedwatch**) sebagai pengganti plugin berbayar `multi-store-inventory-sync`. Dilengkapi verifikasi HMAC-SHA256 (*fail-closed*), kunci file lintas-worker (`fcntl.flock`), *live source refresh*, *self-healing inventory*, dan resolusi bentrok handle `-1` tanpa tambahan RAM.
3. **`flask_app.py` (WhatsApp Bot Controller & Webhook Server - Operasional Internal)**:  
   Berjalan sebagai layanan web real-time (dihosting di PythonAnywhere) yang menerima webhook WhatsApp via Green-API (terproteksi token header `Authorization`) untuk perintah staf toko (`REPRICE`, `HARGA BARU`, `SOLD`, `ON HOLD`, `TAKEDOWN`, `REPOST`, `FOTO` khusus japri, dan `IDENTIFIKASI` jam tangan visual via Gemini AI), mencari produk dengan sistem pemeringkatan cerdas (*Multi-Candidate Ranking*), dan melakukan pembaruan serentak ke Shopify, Blogspot, dan Google Sheets.
4. **`cs_app.py` (Customer Service AI Concierge Server - Instagram DM & WhatsApp CS)**:  
   Aplikasi Flask mandiri terpisah khusus untuk melayani calon pembeli 24/7 di Instagram Direct Message dan WhatsApp CS publik. Dilengkapi arsitektur keamanan nol kebocoran data (*Zero-Leakage Privacy*) yang memblokir total akses ke Google Sheets dan memotong SKU/tags internal sebelum dianalisis oleh Gemini AI. Menampilkan kartu geser interaktif (*Carousel Cards*) beresolusi tinggi dengan tombol CTA ke website dan kontak sales.

---

## 2. Fitur Utama

- **Pencarian & Ekstraksi Katalog Otomatis**: Pengambilan postingan Blogger API v3 dengan penyaringan tanggal terbit, klasifikasi format label, serta pembersihan teks HTML.
- **Dual-Layer Regex Safeguard**: Mencegah teks harga ritel (`Retail Price:`) salah diambil sebagai harga jual toko.
- **Generator SKU Unik Counter Suffix (`-1`, `-2`)**: Menangani SKU berulang di Shopify secara otomatis dengan penambahan nomor counter.
- **Reverse-Sync Idempoten ke Blogspot**: Menyisipkan baris `SKU Shopify: [SKU]` pada postingan Blogspot tanpa merusak styling HTML aslinya.
- **Otomasi YouTube Shorts**: Mengunduh video mentah dari Google Drive, menggabungkan audio BGM acak via FFMPEG, dan mengunggah ke YouTube sebagai *Unlisted Shorts*.
- **WhatsApp Webhook Bot Real-time**: Mendukung perintah cepat dengan pemisah fleksibel (`/`, `:`, `-`, atau spasi) untuk perintah `REPRICE`, `SOLD`, `ON HOLD`, `TAKEDOWN`, dan `REPOST`.
- **Identifikasi Jam Tangan Visual (Gemini Multimodal Vision)**: Kirim foto jam tangan dengan caption `identifikasi` untuk mendeteksi merek, seri, tahun, harga Shopify, lokasi ketersediaan (*Ready di Toko* / *Ready in Bali*), baris Spreadsheet, data formulir konsinyasi (Kolom D), Owner (Kolom E), dan Sales (Kolom F).
- **Algoritma Pemeringkatan Cerdas ($S_{\text{score}}$)**: Memilih produk Shopify yang paling relevan saat ada multi-kandidat SKU berulang.
- **Pembaruan Serentak 3 Database**: Eksekusi serentak pada Shopify (status & stok), Blogspot (pindah ke Sampah / perbarui harga), dan Google Sheets (tab `PHOTO STUDIO`, `PHOTO OWNER`, atau `ALL STOCK`).
- **Real-Time Shopify Multi-Store Product Sync (`shopify_sync.py` & `shopify_sync_app.py`)**: Sinkronisasi real-time paralel 1-arah dari Shopify IDWX ke 3 toko tujuan (`omniluxe.id`, `oneluxe.id`, `preownedwatch-id.com`) untuk produk **Consignment Photo Studio & Featured (Watches)**, mendukung status `ACTIVE` & `DRAFT`, verifikasi HMAC-SHA256, *cross-process file lock* (`fcntl.flock`), *self-healing stock*, dan resolusi handle `-1`.
- **Crash-Recovery & Anti-Duplikat Restart (`upload_automation.py`)**: Dilengkapi *write-ahead checkpoint* (`upload_checkpoints.json`), *live Shopify recovery guard* agar server down/restart tidak membuat SKU `-1` ganda, *proactive rate-limit pacing* untuk 10.000+ produk, cek handle live sebelum upload, dan *single-instance lock*.
- **Kontrol Akses Per Grup & Zero-Disk Photo Fetch (`flask_app.py`)**: Perintah `REPRICE/REPOST` dan `SOLD/TAKEDOWN/ON HOLD` dibatasi per grup via `.env`, perintah `FOTO` dinonaktifkan di seluruh grup (khusus private chat / japri) dan mengirim URL foto HD asli (`/s0/`) langsung tanpa menulis file ke disk server.
- **Keandalan Ekstrim (Fail-Safe)**: Dilengkapi verifikasi status pengiriman Green-API, cadangan foto CDN Shopify, serta fallback otomatis ke format teks biasa agar laporan transaksi tidak pernah hilang.

---

## 3. Bedah Teknis Subsistem

### 3.1. Ingestion Engine (`upload_automation.py`)

#### A. Alur Kerja (Workflow)
Script berjalan dalam loop pemantauan berkala (setiap 300 detik / 5 menit):
1. **Pengambilan Tautan Artikel**: Memanggil Blogger API v3 (`status='LIVE'`), menyaring artikel hari ini dan kemarin (WIB), serta mengecek cache `processed_urls.json`.
2. **Verifikasi Label & SKU**: Wajib memiliki label `NEW ARRIVAL`. Mengekstrak SKU dasar dari teks `Code: ...` dan memvalidasi terhadap `processed_skus.json`.
3. **Klasifikasi Format Katalog**:
   - `PHOTO STUDIO`: Memiliki label `CONSIGNMENT_PS` atau `FEATURED`.
   - `PHOTO OWNER`: Memiliki label `CONSIGNMENT_PO` atau SKU berawalan `CPO`.
   - `NOTSYNC`: Memiliki label `NOTSYNC`.
   - `TWP`: Memiliki label `TWP`.

#### B. Fitur Proteksi Kritis
- **Dual-Layer Regex Safeguard**:
  ```python
  price_match = re.search(r'(?m)^\s*Price\s*:\s*([^\n]+)', body_text, re.IGNORECASE)
  if not price_match:
      price_match = re.search(r'(?<!retail\s)\bPrice\s*:\s*([^\n]+)', body_text, re.IGNORECASE)
  ```
- **Generator SKU Counter Suffix**:
  ```python
  if sku in EXISTING_SKUS:
      counter = 1
      while f"{base_sku}-{counter}" in EXISTING_SKUS:
          counter += 1
      sku = f"{base_sku}-{counter}"
  EXISTING_SKUS.add(sku)
  ```
- **Reverse-Sync ke Blogspot (`insert_shopify_sku_html`)**:
  Menyisipkan `SKU Shopify: ABC12345-1` tepat di bawah `Code: ABC12345` pada postingan Blogger dengan mempertahankan styling inline (`font-family`, `style`, warna).
- **Crash-Recovery & Atomic State (`upload_checkpoints.json`)**: Mencatat status `in_progress` → `created_on_shopify` (`shopify_product_id`) → `completed` secara atomik (`tmp + fsync + os.replace`) dan mengecek live Shopify GraphQL (≤ 24 jam) saat restart agar server down di tengah upload otomatis **resume** produk asli tanpa membuat duplikat `-1`.
- **Proactive Rate-Limit Pacing & Live Handle Check**: `get_existing_data()` memantau header `X-Shopify-Shop-Api-Call-Limit` dan auto-retry `429`/`5xx` agar 10.000+ produk termuat utuh, sementara `buat_handle_url()` mengecek live ke Shopify sebelum memilih handle agar akhiran selalu konsisten `-1`, `-2` (tidak dinaikkan tahunnya oleh Shopify).
- **Single-Instance Lock (`upload_automation.lock`)**: Memakai `fcntl.flock` non-blocking agar tidak ada 2 proses `upload_automation.py` berjalan bersamaan pada server yang sama.
- **Otomasi YouTube Shorts**: Mengunduh video dari folder Google Drive, menggabungkan lagu acak dari direktori BGM via `ffmpeg`, lalu mengunggah video ke YouTube channel sebagai *Unlisted Shorts* dan menyisipkan tautan embed ke deskripsi Shopify.

---

### 3.2. WhatsApp Bot & Webhook Server (`flask_app.py`)

#### A. Alur Eksekusi Perintah WhatsApp

```mermaid
sequenceDiagram
    autonumber
    actor Staff as Staf Toko (WA)
    participant GreenAPI as Green-API Gateway
    participant Flask as flask_app.py (PythonAnywhere)
    participant Gemini as Gemini Vision AI
    participant Shop as Shopify Admin API
    participant Blog as Blogger API
    participant Sheet as Google Sheets (Apps Script)

    Staff->>GreenAPI: Kirim Perintah (misal: "SOLD abcd123" atau foto + "identifikasi")
    GreenAPI->>Flask: POST /wa-webhook (JSON Payload)
    
    Flask->>Flask: Fast-Path Filter & Deduplikasi Pesan (LRU Cache)
    
    alt Jika Perintah Identifikasi Visual (Foto + "identifikasi")
        Flask->>Gemini: Analisis Visual Dial, Merek, Seri, Tahun, Lokasi
        Gemini-->>Flask: Metadata Jam Tangan
        Flask->>Shop: Cari Jam Aktif di Shopify
        Shop-->>Flask: Produk Cocok
        Flask->>Sheet: Query Baris, Form (Kolom D), Owner (Kolom E), Sales (Kolom F)
        Sheet-->>Flask: Detail Spreadsheet
        Flask->>GreenAPI: Kirim Feedback Identifikasi Lengkap + Aksi Cepat
    else Jika Perintah Transaksi (SOLD / REPRICE / TAKEDOWN / REPOST)
        Flask->>Shop: Cari & Update Status/Stok Shopify
        Flask->>Blog: Pindahkan ke Trash / Perbarui Harga Blogspot
        Flask->>Sheet: Update Status di Spreadsheet (PS/PO/Slow Moving)
        Flask->>GreenAPI: Kirim Konfirmasi Laporan Transaksi + Foto Jam
    end
    
    GreenAPI->>Staff: Notifikasi Masuk ke WhatsApp Group
```

#### B. Daftar Perintah Chat Lengkap

| Perintah | Contoh Format Fleksibel | Efek pada Shopify | Efek pada Blogspot | Efek pada Google Sheets |
|---|---|---|---|---|
| **`IDENTIFIKASI`** | Foto jam + `identifikasi` | Hanya baca (mencari jam AKTIF yang cocok di etalase) | Hanya baca | Menampilkan Tab, Baris, Form (Kolom D), Owner (Kolom E), Sales (Kolom F) |
| **`REPRICE`** | `REPRICE abcd123 150JT`<br>`REPRICE / abcd123 / 150.000.000` | Ubah `price` varian, pasang harga lama di `compare_at_price` | Coret harga lama (`<strike>`), pasang `Reprice: [harga]`, update `Last Post` | Ubah status ke `Reprice/post`, centang jadwal berikutnya |
| **`HARGA BARU`** | `HARGA BARU: abcd123 150JT` | Ubah `price` varian, kosongkan `compare_at_price` | Timpa langsung nilai `Price:` tanpa coret | Sama dengan Reprice |
| **`SOLD`** | `SOLD abcd123`<br>`SOLD / abcd123` | Ubah status ke `DRAFT`, set stok ke `0` | Pindahkan postingan ke Sampah (*Trash*) | Ubah status ke `Sold`, catat `SOLD (tgl)` di Kolom Notes |
| **`ON HOLD`** | `ON HOLD abcd123`<br>`HOLD: abcd123` | Ubah status ke `DRAFT`, set stok ke `0` | Pindahkan postingan ke Sampah (*Trash*) | Ubah status ke `On Hold`, catat `ON HOLD (tgl)` di Kolom Notes |
| **`TAKEDOWN`** | `TAKEDOWN abcd123` | Ubah status ke `DRAFT`, set stok ke `0` | Pindahkan postingan ke Sampah (*Trash*) | Ubah status ke `Takedown`, catat `TAKEDOWN (tgl)` di Kolom Notes |
| **`REPOST`** | `REPOST abcd123` | **Tidak ada perubahan** (tetap seperti semula) | **Postingan harus masih aktif**: perbarui tgl publish ke sekarang, pasang label `REPOST` | Ubah status ke `Reprice/post` |
| **`FOTO`** *(Japri Only)* | `FOTO abcd123`<br>`DOWNLOAD FOTO abcd123` | Tidak ada perubahan (hanya read) | Tidak ada perubahan (hanya read) | **Khusus Private Chat (dinonaktifkan di semua grup)**: mengirim seluruh foto resolusi asli (`/s0/`) langsung via URL tanpa simpan ke disk |

#### C. Algoritma Pemeringkatan Cerdas (`score_shopify_candidate`)
Mengatasi masalah SKU berulang pada jam yang datang kembali (misal `XYZ98765` vs `XYZ98765-1`):

$$\text{Total Skor} = S_{\text{status}} + S_{\text{stok}} + S_{\text{base}} + S_{\text{counter}} + S_{\text{recency}} + S_{\text{blogger}}$$

- **Status Produk ($S_{\text{status}}$)**: `ACTIVE` ($+10.000$), `DRAFT` ($+0$), `ARCHIVED` ($-2.000$).
- **Counter Suffix ($S_{\text{counter}}$)**: Varian counter (`-1`, `-2`, `-3`) otomatis diprioritaskan mengalahkan produk lama:
  $$S_{\text{counter}} = +8.000 + (\text{counter\_val} \times 1.000)$$
  Jika staf mengetik eksplisit `XYZ98765-1`, kecocokan eksak mendapat bonus mutlak $+50.000$.
- **Bobot Kebaruan ($S_{\text{recency}}$)**: $\text{days\_num} \times 10$ sehingga listing tahun 2026 unggul atas arsip lama.
- **Korelasi Data Blogspot ($S_{\text{blogger}}$)**: Kesesuaian tanggal publikasi ($+4.000$) dan kemiripan judul ($+2.000$).

---

### 3.3. Customer Service AI Concierge Server (`cs_app.py`)

Aplikasi Flask terpisah khusus untuk melayani calon pembeli jam tangan mewah 24/7 di **Instagram Direct Message (DM)** dan **WhatsApp CS Publik**.

> [!NOTE]
> Dokumentasi perencanaan arsitektur, kalkulasi biaya token, dan blueprint keamanan lengkap dapat dibaca pada:  
> 📄 **[Rancangan_Chatbot_Customer_Service_dan_Arsitektur_Keamanan.md](Rancangan_Chatbot_Customer_Service_dan_Arsitektur_Keamanan.md)**

#### A. Alur Kerja Chatbot Customer Service

```mermaid
sequenceDiagram
    autonumber
    actor Customer as Calon Pembeli (IG DM / WA)
    participant Webhook as cs_app.py (/instagram-webhook)
    participant Gemini as Gemini 2.0 Flash
    participant Shopify as Shopify GraphQL API (Catalog)
    actor Sales as Tim Sales Specialist IDWX

    Customer->>Webhook: "Min, ada Rolex budget 150jt - 200jt yang ready?"
    
    Note over Webhook,Gemini: 1. Ekstraksi Niat & Parameter (parse_cs_inquiry_with_gemini)
    Webhook->>Gemini: Parse Parameter -> Brand: "Rolex", Min: 150jt, Max: 200jt
    Gemini-->>Webhook: Filter JSON (vendor: "Rolex", min_price: 150jt, max_price: 200jt)
    
    Note over Webhook,Shopify: 2. Query Real-Time Shopify (Hanya Status ACTIVE & Stok > 0)
    Webhook->>Shopify: Query products(status: ACTIVE, vendor: "Rolex")
    Shopify-->>Webhook: List Produk Raw
    
    Note over Webhook: 3. Sanitasi Ketat (DTO Stripper: Buang SKU & Tags)
    Webhook->>Webhook: sanitize_watch_for_customer()
    
    Note over Webhook,Gemini: 4. Rangkai Rekomendasi Elegan (generate_cs_response_with_gemini)
    Webhook->>Gemini: Persona Concierge + Produk Bersih (Title, Price, Web URL, Image)
    Gemini-->>Webhook: Jawaban Ramah, Elegan, & Persuasif
    
    Note over Webhook: 5. Saringan Redaction Regex (Lapis 4)
    Webhook->>Webhook: redact_sensitive_output()
    
    alt Jika Instagram DM
        Webhook->>Customer: Kirim Teks Ramah + Carousel Cards (Foto, Judul, Harga, Tombol Web & WA)
    else Jika WhatsApp CS
        Webhook->>Customer: Kirim Teks Terformat Elegan + Foto Jam Utama
    end
    
    opt Jika Customer Tertarik Transaksi / Nego / COD
        Customer->>Webhook: Klik tombol "Chat Specialist"
        Webhook->>Customer: Membuka link WhatsApp Sales Toko
        Customer->>Sales: Lanjut negosiasi pembayaran & pengiriman
    end
```

#### B. Arsitektur Keamanan Nol Kebocoran (*Zero-Leakage Privacy*)
Untuk mencegah kebocoran data internal toko (identitas pemilik konsinyasi, nama sales, nomor form titip, dan SKU internal brankas), `cs_app.py` menerapkan **4 Lapis Pertahanan Teknis (*Defense-in-Depth*)**:

1. **Lapis 1 (Isolasi File & Database Total)**:  
   `cs_app.py` terpisah dari `flask_app.py` dan sama sekali **tidak memiliki koneksi/kredensial ke Google Sheets**. Data sensitif pemilik barang secara fisik tidak pernah dimuat ke memori proses server CS.
2. **Lapis 2 (Data Whitelisting / DTO Stripper)**:  
   Fungsi `sanitize_watch_for_customer()` **membuang 100% atribut internal**: field `sku`, `tags` konsinyasi (`TitipIDWX`, `__label2:Consignment`), dan ID varian dihapus. Gemini hanya menerima data publik: Judul, Harga Jual, URL Website Resmi, dan Foto.
3. **Lapis 3 (Guardrail Prompt & Persona Luxury Concierge)**:  
   Instruksi sistem melarang keras membahas kode gudang atau pemilik pribadi, dan secara elegan mengarahkan negosiasi harga atau jadwal kunjungan showroom ke nomor WhatsApp Sales Specialist.
4. **Lapis 4 (Outbound Regex Redaction Filter)**:  
   Fungsi `redact_sensitive_output()` memindai ulang seluruh teks keluar dengan regex sebelum dikirim ke pengguna publik untuk memastikan tidak ada informasi internal yang lolos.

#### C. Estimasi Biaya Token Gemini AI
- **100 – 250 Customer / Hari**: **Rp 0 / bulan (100% GRATIS)** menggunakan batas kuota gratis Google AI Studio (1.500 Request Per Day).
- **1.000 Customer / Hari**: **~ Rp 288.000 / bulan** (~$18 USD) pada tarif pay-as-you-go Gemini 2.0 Flash.

---

### 3.4. Real-Time Shopify Multi-Store Product Sync (`shopify_sync.py` & `shopify_sync_app.py`)

Subsistem Flask mandiri (terpisah dari `flask_app.py`) yang menggantikan plugin berbayar `multi-store-inventory-sync` dengan sinkronisasi real-time berbasis **Shopify Admin Webhooks (1-arah: IDWX → 3 Toko Tujuan)**.

- **`shopify_sync.py`**: *Core sync engine* + utilitas CLI (`check`, `link-existing`, `sync-one`, `backfill`, `register-webhooks`, `list-webhooks`).
- **`shopify_sync_app.py`**: Wrapper Web App Flask mandiri untuk deployment terpisah di PythonAnywhere (WSGI entry point).

#### A. Alur Eksekusi Webhook Product Sync

```mermaid
sequenceDiagram
    autonumber
    participant IDWX as Shopify IDWX (Sumber)
    participant WH as shopify_sync_app.py (/shopify-sync-webhook)
    participant Lock as Cross-Process Locks (state/)
    participant Engine as ShopifySyncEngine (shopify_sync.py)
    participant Dest as 3 Toko Tujuan (Omniluxe, Oneluxe, Preownedwatch)

    IDWX->>WH: POST /shopify-sync-webhook (X-Shopify-Hmac-Sha256, X-Shopify-Topic, X-Shopify-Webhook-Id)
    WH->>WH: 1. Verifikasi HMAC-SHA256 (Fail-Closed -> 401 jika tidak valid)
    WH->>Lock: 2. Cek Deduplikasi Webhook ID (state/shopify_sync_webhook_ids.json)
    alt Webhook ID sudah diproses (Retry Shopify > 5s)
        WH-->>IDWX: 200 OK (ignored: Duplicate webhook delivery)
    else Event baru
        Engine->>Lock: 3. Acquire fcntl.flock(state/locks/product_<id>.lock)
        Engine->>IDWX: 4. Refresh data produk LIVE di dalam lock (anti stale snapshot)
        Engine->>Engine: 5. Filter Scope: HANYA Consignment PS + Featured (Watches)
        par Fan-Out Paralel (ThreadPoolExecutor, Fault-Isolated per Toko)
            Engine->>Dest: Cek Mapping -> GraphQL SKU -> REST Handle
            alt Belum ada di toko tujuan (CREATE)
                Engine->>Dest: Resolusi bentrok handle (-1 jika terpakai SKU lain) + POST products.json
                Engine->>Lock: Simpan dest_product_id segera ke state/shopify_sync_map.json
                Engine->>Dest: Set Stok (auto-connect & retry 422) + Category Watches + Sales Channels
            else Sudah ada di toko tujuan (UPDATE)
                Engine->>Dest: Skip jika identik (termasuk cek stok & harga aktual) / PUT + Sync Stok
            end
        end
        Engine->>Lock: 6. Update state/shopify_sync_map.json & Release Lock
        WH-->>IDWX: 200 OK (JSON status per toko)
    end
```

#### B. Cakupan Filter Produk & Aturan Sinkronisasi
- **Lolos Sinkronisasi**:
  - **Consignment Photo Studio** (tag `TitipIDWX` atau `__label2:Consignment`, tipe jam).
  - **Featured Watches** (`product_type == "Watches"` tanpa tag/SKU pengecualian).
- **Ditolak Otomatis** *(tidak disentuh di toko tujuan; jika sudah terlanjur ter-map lalu diubah jadi ineligible maka otomatis diubah `DRAFT` & stok `0`)*:
  - **Photo Owner** (`TitipOwner`, template `consign`, atau SKU berawalan `CPO`).
  - **TWP** (tag `SG` atau SKU berawalan `TWP`).
  - **NotSync** (tag `NotSync`) dan produk non-jam (*Accessories, Bags, Clothing, Shoes, Slab, Jewellery*).
- **Status Produk**:
  - `ACTIVE` & `DRAFT` (eligible) disinkronkan penuh (judul, deskripsi, harga, `compare_at_price`, tags, varian, foto jika berubah, serta stok aktual).
  - `ARCHIVED` atau event `products/delete` → diubah ke `DRAFT` & stok `0` (mode default aman `SHOPIFY_SYNC_DELETE_MODE=draft`).
- **Arah Sinkronisasi**: **1-arah (IDWX → 3 toko tujuan)**. Perubahan harga/stok selalu dilakukan di IDWX (langsung di Admin Shopify IDWX atau via Bot WA `REPRICE`/`SOLD`), lalu otomatis menyebar ke Omniluxe, Oneluxe, dan Preownedwatch.

#### C. Endpoint Web App & Utilitas CLI

| Jenis | Endpoint / Perintah | Fungsi |
|---|---|---|
| **Web Endpoint** | `GET /` | Status ringkas layanan standalone |
| **Web Endpoint** | `GET /shopify-sync-health` | Healthcheck status konfigurasi IDWX, HMAC, dan 3 toko tujuan |
| **Web Endpoint** | `POST /shopify-sync-webhook` | Receiver real-time webhook Shopify (`products/create`, `products/update`, `products/delete`, `inventory_levels/update`) |
| **Web Endpoint** | `POST /api/shopify-sync/sync-one` | Trigger sinkronisasi manual 1 SKU/Product ID (terproteksi `Authorization` / `X-API-Key`) |
| **CLI** | `python3 shopify_sync.py check` | Verifikasi koneksi token & lokasi aktif IDWX + 3 toko tujuan |
| **CLI** | `python3 shopify_sync.py link-existing` | Migrasi awal **100% read-only** untuk menautkan katalog lama ke `state/shopify_sync_map.json` tanpa duplikat |
| **CLI** | `python3 shopify_sync.py sync-one <SKU> [--dry-run]` | Uji atau paksa sinkronisasi 1 produk tertentu |
| **CLI** | `python3 shopify_sync.py backfill [--target ...] [--dry-run]` | Sinkronisasi massal seluruh produk aktif eligible |
| **CLI** | `python3 shopify_sync.py register-webhooks` | Mendaftarkan ke-4 topik webhook otomatis pada toko sumber IDWX |
| **CLI** | `python3 shopify_sync.py list-webhooks` | Menampilkan daftar webhook aktif pada toko sumber IDWX |

#### D. Mekanisme Keandalan & Keamanan
- **HMAC-SHA256 Fail-Closed**: Menolak seluruh request webhook tanpa tanda tangan `X-Shopify-Hmac-Sha256` valid (`HTTP 401`).
- **Anti Double-Upload Lintas-Worker (`fcntl.flock`)**: Mengunci sinkronisasi per `source_product_id` dan file `state/shopify_sync_map.json` lintas proses uWSGI.
- **Live Source Refresh & Self-Healing Stock**: Di dalam lock, selalu membaca data live terbaru dari IDWX (mencegah webhook basi `qty=0` menimpa `qty=1`), dilengkapi auto-`connect` lokasi + retry 3× saat `422`, serta pemeriksaan stok & harga aktual tujuan sebelum mengizinkan `unchanged_skipped`.
- **Zero-RAM Handle Conflict Resolver**: Jika handle IDWX kebetulan bentrok dengan SKU berbeda di toko tujuan, otomatis diberi akhiran `-1` secara live tanpa cache katalog di RAM.
- **Fault Isolation**: Jika 1 toko tujuan mengalami error sementara, 2 toko lainnya tetap berhasil tersinkronisasi.

---

## 4. Ringkasan Sinkronisasi Antar-Platform

| Kejadian / Event | Aksi di Blogspot | Aksi di Shopify | Aksi di Google Sheets | Aksi di WhatsApp |
|---|---|---|---|---|
| **Upload jam baru bertanda -1/-2** | Sisipkan `SKU Shopify: [SKU]` di bawah `Code:` | Upload produk `ACTIVE`, stok 1, foto lengkap | - | - |
| **Perintah `REPRICE [SKU] [Harga]`** | Coret harga lama, tulis Reprice, ubah tgl publish & `Last Post` | Ubah harga varian & pasang compare price | Status ubah ke `Reprice/post` | Balas laporan detail + foto jam tangan |
| **Perintah `SOLD [SKU]`** | Pindahkan artikel ke Sampah (*Trash*) | Ubah status `DRAFT`, set stok ke `0` | Status ubah ke `Sold`, catat `SOLD (tgl)` di Kolom Notes | Balas laporan `🏷️ SOLD` + foto jam tangan |
| **Perintah `ON HOLD [SKU]`** | Pindahkan artikel ke Sampah (*Trash*) | Ubah status `DRAFT`, set stok ke `0` | Status ubah ke `On Hold`, catat `ON HOLD (tgl)` di Kolom Notes | Balas laporan `⏸️ ON HOLD` + foto jam tangan |
| **Perintah `TAKEDOWN [SKU]`** | Pindahkan artikel ke Sampah (*Trash*) | Ubah status `DRAFT`, set stok ke `0` | Status ubah ke `Takedown`, catat `TAKEDOWN (tgl)` di Kolom Notes | Balas laporan `🗑️ TAKEDOWN` + foto jam tangan |
| **Perintah `REPOST [SKU]`** | Ubah tgl publish ke sekarang agar naik ke posisi teratas, pasang label `REPOST` & `Last Post` | **Tidak ada perubahan** | Status ubah ke `Reprice/post` | Balas laporan `🔁 REPOST` + foto jam tangan |
| **Foto + `identifikasi`** | Hanya membaca postingan | Cari produk aktif & stok > 0 yang cocok | Baca Form (Kolom D), Owner (Kolom E), Sales (Kolom F) | Kirim kartu identifikasi lengkap + Aksi Cepat |
| **Create / Update / Reprice / Sold di IDWX (PS + Featured)** | *(Jika lewat Bot WA / upload)* | Sumber kebenaran (*Master Catalog*) memicu Webhook Shopify | *(Jika lewat Bot WA / upload)* | **Multi-Store Sync (`shopify_sync.py`)** otomatis menyebarkan perubahan harga, status (`ACTIVE`/`DRAFT`), stok, tags, & foto ke **Omniluxe**, **Oneluxe**, dan **Preownedwatch** secara paralel |

---

## 5. Struktur Repository

```text
upload-automation/
├── upload_automation.py               # Ingestion & Upload Engine (Blogger -> Shopify -> YouTube) + Crash Recovery
├── shopify_sync.py                    # Real-Time Multi-Store Shopify Sync Engine & CLI (IDWX -> 3 Toko Tujuan)
├── shopify_sync_app.py                # Standalone Flask Web App untuk Webhook Shopify Multi-Store Sync
├── flask_app.py                       # WhatsApp Webhook Server & Controller - Operasional Internal (PythonAnywhere)
├── cs_app.py                          # Customer Service AI Concierge Server - IG DM & WhatsApp CS
├── Rancangan_Chatbot_Customer_Service_dan_Arsitektur_Keamanan.md # Dokumen perencanaan & arsitektur keamanan CS
├── requirements.txt                   # Daftar dependency Python
├── .env.example                       # Template konfigurasi environment variables
├── processed_urls.json                # Cache database tautan Blogger yang sudah diproses (atomic write)
├── processed_skus.json                # Cache database SKU yang sudah diproses harian (atomic write)
├── upload_checkpoints.json            # Write-ahead checkpoint crash recovery upload_automation.py (gitignored)
├── pending_youtube_queue.json         # Antrean pemrosesan video YouTube Shorts (atomic write)
├── state/                             # State operasional Shopify Multi-Store Sync (gitignored)
│   ├── shopify_sync_map.json          # Mapping source_product_id -> dest_product_id per toko tujuan
│   ├── shopify_sync_webhook_ids.json  # Deduplikasi X-Shopify-Webhook-Id lintas-worker
│   └── locks/                         # File lock fcntl.flock per source_product_id
├── scratch/                           # Script testing, simulasi, dan file Google Apps Script (.gs)
│   ├── Code.gs                        # Webhook Apps Script untuk Tab PHOTO STUDIO & PHOTO OWNER
│   ├── WEBHOOK_SLOW_MOVING_FEATURED.gs# Webhook Apps Script untuk Tab ALL STOCK
│   ├── test_shopify_sync.py           # Unit test suite Multi-Store Sync (concurrency, self-heal, handle -1)
│   ├── test_upload_crash_recovery.py  # Unit test suite crash recovery & live handle upload_automation.py
│   ├── test_cs_chatbot.py             # Unit test suite keamanan & alur Customer Service Bot
│   ├── test_watch_identification.py   # Unit test suite untuk fitur identifikasi jam visual
│   ├── test_webhook_flow_simulation.py# Simulasi lengkap alur webhook WA & aturan akses grup/japri
│   └── test_blogger_price_format.py   # Unit test regex harga & coret Blogger
├── Panduan_Penggunaan_*.html          # Dokumen panduan visual printable
└── README.md                          # Dokumentasi utama proyek
```

---

## 6. Tech Stack & Persyaratan Sistem

- **Bahasa & Framework**: Python 3.10+, Flask, Jinja2
- **AI & Computer Vision**: Google Gemini API (`gemini-2.0-flash`, `gemini-1.5-flash`)
- **API & Layanan Cloud**:
  - Shopify Admin API (GraphQL & REST)
  - Meta Graph API (Instagram Direct Message & Messenger API)
  - Google Blogger API v3
  - Google Drive API v3
  - YouTube Data API v3
  - Green-API (WhatsApp Gateway)
  - Google Apps Script (Spreadsheet Webhook)
- **Library Pendukung**: `beautifulsoup4`, `requests`, `google-api-python-client`, `google-auth-oauthlib`, `pillow`
- **Multimedia**: `ffmpeg` (penggabungan audio BGM dan video YouTube Shorts)

---

## 7. Panduan Instalasi Lokal

1. **Clone repository**:
   ```bash
   git clone https://github.com/darrellrafa/upload-automation.git
   cd upload-automation
   ```

2. **Buat environment virtual**:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate    # Di Linux / macOS
   # .venv\Scripts\activate     # Di Windows
   ```

3. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

4. **Konfigurasi file `.env`**:
   Salin `.env.example` menjadi `.env` lalu lengkapi kredensial Anda:
   ```bash
   cp .env.example .env
   ```

5. **Menjalankan Script**:
   - Menjalankan upload automation:
     ```bash
     python upload_automation.py
     ```
   - Menjalankan webhook server lokal:
     ```bash
     python flask_app.py
     ```

---

## 8. Panduan Setup & Deployment di PythonAnywhere

Panduan ini ditujukan untuk deployment di server PythonAnywhere (contoh domain: `<username>.pythonanywhere.com`).

### 8.1. Struktur Direktori di Server

```text
/home/<username>/
├── upload-automation/               <-- Root direktori Git repository
│   ├── .env                         <-- File environment berisi kredensial rahasia
│   ├── flask_app.py                 <-- Entry point aplikasi web
│   ├── upload_automation.py         <-- Script otomasi upload continuous
│   ├── requirements.txt             <-- Daftar dependency Python
│   └── ...
└── .virtualenvs/
    └── idwx_env/                    <-- Virtual environment Python 3.10
```

### 8.2. Langkah 1: Clone Repository & Buat Virtualenv
Buka **Bash Console** di dashboard PythonAnywhere:
```bash
# 1. Pindah ke direktori home
cd /home/<username>

# 2. Clone repository
git clone https://github.com/darrellrafa/upload-automation.git
cd upload-automation

# 3. Buat virtual environment dengan Python 3.10
mkvirtualenv idwx_env --python=python3.10

# 4. Install seluruh library yang dibutuhkan
pip install -r requirements.txt
```

### 8.3. Langkah 2: Konfigurasi File `.env`
Edit file `.env` di dalam folder server:
```bash
nano /home/<username>/upload-automation/.env
```
Isi konfigurasi berikut:
```env
# Google OAuth Kredensial (Blogger, Drive, YouTube)
GCP_CLIENT_ID="your_google_client_id.apps.googleusercontent.com"
GCP_CLIENT_SECRET="your_google_client_secret"
GCP_REFRESH_TOKEN="your_google_refresh_token"
BLOG_ID="your_blogger_blog_id"

# Shopify Admin API Kredensial
SHOPIFY_STORE_NAME="your_shopify_store_name"
SHOPIFY_CLIENT_ID="your_shopify_client_id"
SHOPIFY_CLIENT_SECRET="your_shopify_client_secret"

# WhatsApp Bot Gateway (Green-API)
GREEN_API_ID_INSTANCE="your_green_api_id_instance"
GREEN_API_API_TOKEN="your_green_api_api_token"
TARGET_GROUP_ID="your_target_group_ids"

# Google AI Studio (Gemini Vision Multimodal)
GEMINI_API_KEY="your_gemini_api_key"

# Webhook Google Apps Script Spreadsheet
WEBHOOK_CONSIGNMENT_LISTING="https://script.google.com/macros/s/.../exec"
WEBHOOK_SLOW_MOVING_FEATURED="https://script.google.com/macros/s/.../exec"
WEBHOOK_HISTORY_FOTO_STUDIO="https://script.google.com/macros/s/.../exec"

# YouTube BGM Library Folder di Google Drive
DRIVE_AUDIO_FOLDER_ID="your_drive_audio_folder_id"
```
Simpan dengan menekan `Ctrl + O` lalu keluar dengan `Ctrl + X`.

### 8.4. Langkah 3: Konfigurasi Web App di PythonAnywhere
1. Masuk ke tab **Web** di menu atas dashboard PythonAnywhere.
2. Klik **Add a new web app** (pilih **Manual configuration**, versi **Python 3.10**).
3. Atur path direktori:
   - **Source code**: `/home/<username>/upload-automation`
   - **Working directory**: `/home/<username>/upload-automation`
   - **Virtualenv**: `/home/<username>/.virtualenvs/idwx_env`
4. Buka **WSGI configuration file** (klik link `/var/www/<username>_pythonanywhere_com_wsgi.py`):
   Ganti seluruh isinya dengan:
   ```python
   import sys
   import os

   project_home = '/home/<username>/upload-automation'
   if project_home not in sys.path:
       sys.path.insert(0, project_home)

   from flask_app import load_env_file
   load_env_file(os.path.join(project_home, '.env'))

   from flask_app import app as application
   ```
5. Simpan file WSGI, lalu klik tombol hijau besar: **Reload <username>.pythonanywhere.com**.

### 8.5. Langkah 4: Hubungkan Webhook Green-API
1. Buka console instance Green-API Anda.
2. Masuk ke menu **Webhook Settings**:
   - **URL Webhook**: `https://<username>.pythonanywhere.com/wa-webhook`
   - **Incoming Webhook**: Centang `incomingMessageReceived`
   - **Status Webhook**: Non-aktifkan (atau biarkan, ditangani dalam <1ms oleh fast-path).
3. Simpan pengaturan.

### 8.6. Langkah 5: Menjalankan `upload_automation.py` di Background
Di tab **Tasks** PythonAnywhere:
- **Opsi Always-on task**:
  ```bash
  /home/<username>/.virtualenvs/idwx_env/bin/python /home/<username>/upload-automation/upload_automation.py
  ```
- **Opsi Background via Bash Console**:
  ```bash
  workon idwx_env
  cd /home/<username>/upload-automation
  nohup python upload_automation.py > upload.log 2>&1 &
  ```

### 8.7. Prosedur Pembaruan Kode (SOP Update)
Setiap kali ada pembaruan kode:
- Jika memakai Git di server:
  ```bash
  cd /home/<username>/upload-automation
  git pull origin main
  touch /var/www/<username>_pythonanywhere_com_wsgi.py
  ```
- Jika update manual via tab **Files** PythonAnywhere: upload file yang berubah (`flask_app.py`, `upload_automation.py`, atau `shopify_sync.py`), lalu klik **Reload** pada Web App terkait (atau **Restart** Always-On Task untuk `upload_automation.py`).

---

### 8.8. Setup Standalone Web App Shopify Multi-Store Sync (`shopify_sync_app.py`)

Untuk memisahkan traffic webhook Shopify dari Bot WA (`flask_app.py`), layanan Multi-Store Sync dideploy pada folder dan Web App PythonAnywhere tersendiri (misal folder `~/product_sync/` dan domain `sync-<username>.pythonanywhere.com`).

1. **Siapkan file di folder `~/product_sync/`**:
   Upload `shopify_sync.py`, `shopify_sync_app.py`, dan buat file `.env`:
   ```env
   # Toko Sumber (IDWX)
   SHOPIFY_STORE_NAME="your_source_store_subdomain"
   SHOPIFY_CLIENT_ID="your_source_client_id"
   SHOPIFY_CLIENT_SECRET="your_source_client_secret"

   # Keamanan & URL Publik Web App Sync
   SHOPIFY_WEBHOOK_SECRET="your_shopify_webhook_or_client_secret"
   SHOPIFY_SYNC_ADMIN_TOKEN="your_random_admin_token"
   SHOPIFY_SYNC_PUBLIC_BASE_URL="https://sync-<username>.pythonanywhere.com"
   SHOPIFY_SYNC_ENABLED="true"
   SHOPIFY_SYNC_DELETE_MODE="draft"

   # Target 1: Omniluxe
   DEST_OMNILUXE_STORE_NAME="your_omniluxe_myshopify_subdomain"
   DEST_OMNILUXE_CLIENT_ID="your_omniluxe_client_id"
   DEST_OMNILUXE_CLIENT_SECRET="your_omniluxe_client_secret"
   DEST_OMNILUXE_LOCATION_NAME="Omniluxe"

   # Target 2: Oneluxe
   DEST_ONELUXE_STORE_NAME="your_oneluxe_myshopify_subdomain"
   DEST_ONELUXE_CLIENT_ID="your_oneluxe_client_id"
   DEST_ONELUXE_CLIENT_SECRET="your_oneluxe_client_secret"
   DEST_ONELUXE_LOCATION_NAME="Oneluxe - Lippo Mall Puri"

   # Target 3: Preownedwatch
   DEST_PREOWNEDWATCH_STORE_NAME="your_preownedwatch_myshopify_subdomain"
   DEST_PREOWNEDWATCH_CLIENT_ID="your_preownedwatch_client_id"
   DEST_PREOWNEDWATCH_CLIENT_SECRET="your_preownedwatch_client_secret"
   DEST_PREOWNEDWATCH_LOCATION_NAME="PreownedWatch Indonesia"
   ```
   *(Catatan: `DEST_*_STORE_NAME` diisi subdomain `.myshopify.com` masing-masing toko, bukan custom domain publik. Access scopes minimal di Custom App Shopify: `read_products`, `write_products`, `read_inventory`, `write_inventory`, `read_locations`, `read_publications`, `write_publications`.)*

2. **Konfigurasi WSGI Web App `sync-<username>.pythonanywhere.com`**:
   ```python
   import sys
   import os

   project_home = '/home/<username>/product_sync'
   if project_home not in sys.path:
       sys.path.insert(0, project_home)

   from shopify_sync import load_env_file
   load_env_file()

   from shopify_sync_app import app as application
   ```
   Simpan file WSGI lalu klik **Reload** pada Web App `sync-<username>.pythonanywhere.com`.

3. **Aktivasi & Migrasi Awal Aman (Bash Console di `~/product_sync`)**:
   ```bash
   # 1. Cek koneksi token & lokasi seluruh toko (Source + 3 Dest)
   python3 shopify_sync.py check

   # 2. Tautkan katalog aktif yang sudah ada (100% READ-ONLY, anti-duplikat)
   python3 shopify_sync.py link-existing

   # 3. Uji dry-run 1 SKU untuk memastikan action="update" (bukan "create")
   python3 shopify_sync.py sync-one <CONTOH_SKU> --dry-run

   # 4. Daftarkan 4 topik webhook real-time pada Shopify IDWX
   python3 shopify_sync.py register-webhooks
   ```
   Verifikasi healthcheck melalui browser/curl ke `https://sync-<username>.pythonanywhere.com/shopify-sync-health` hingga mengembalikan `"status": "ok"`.

---

## 9. Maintainer & Catatan Keamanan

- **Maintainer**: Darrell Rafa
- **Keamanan Kredensial**: File `.env` dilarang keras di-commit ke repository publik. Selalu gunakan `.env.example` sebagai referensi.
- **Integritas Database**: Semua perintah webhook WhatsApp melewati validasi ganda (identifikasi SKU ketat, verifikasi status stok, dan rekonsiliasi Blogspot-Shopify) demi mencegah salah ubah status atau salah hapus data.
