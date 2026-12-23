import os
import re
import json
import time
import threading
import base64
import hmac
import html
import ipaddress
import socket
from urllib.parse import urlparse, urljoin
from html.parser import HTMLParser
from collections import OrderedDict
import requests
from datetime import datetime, timezone, timedelta
from flask import Flask, request, jsonify
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from bs4 import BeautifulSoup

app = Flask(__name__)

# Zona Waktu Indonesia Barat (WIB)
WIB = timezone(timedelta(hours=7))

# ==============================================================================
# DAFTAR MEREK JAM MEWAH & HELPER DETEKSI KONFLIK MEREK (SAFETY GUARD)
# ==============================================================================
LUXURY_WATCH_BRANDS = [
    ("ROLEX", ["ROLEX"]),
    ("PATEK PHILIPPE", ["PATEK PHILIPPE", "PATEK", "NAUTILUS", "AQUANAUT", "CALATRAVA"]),
    ("AUDEMARS PIGUET", ["AUDEMARS PIGUET", "AUDEMARS", "ROYAL OAK", "OFFSHORE"]),
    ("HUBLOT", ["HUBLOT", "BIG BANG", "CLASSIC FUSION", "KING POWER"]),
    ("FRANCK MULLER", ["FRANCK MULLER", "FRANCK", "MULLER", "CONQUISTADOR", "VANGUARD", "CASABLANCA", "CRAZY HOURS", "CURVEX"]),
    ("RICHARD MILLE", ["RICHARD MILLE", "MILLE"]),
    ("SWATCH X OMEGA", ["SWATCH X OMEGA", "OMEGA X SWATCH", "MOONSWATCH"]),
    ("OMEGA", ["OMEGA", "SPEEDMASTER", "SEAMASTER", "CONSTELLATION", "DE VILLE"]),
    ("TUDOR", ["TUDOR", "BLACK BAY", "PELAGOS"]),
    ("CARTIER", ["CARTIER", "SANTOS", "TANK", "BALLON BLEU", "PANTHERE", "PASHA"]),
    ("IWC", ["IWC", "SCHAFFHAUSEN", "PORTUGIESER", "PILOT", "PORTOFINO", "INGENIEUR", "BIG PILOT", "TOP GUN", "SPITFIRE", "MARK XVIII", "MARK XX", "PETIT PRINCE", "LAKE TAHOE", "MOJAVE DESERT"]),
    ("PANERAI", ["PANERAI", "LUMINOR", "RADIOMIR", "SUBMERSIBLE"]),
    ("BREITLING", ["BREITLING", "NAVITIMER", "CHRONOMAT", "SUPEROCEAN", "AVENGER"]),
    ("TAG HEUER", ["TAG HEUER", "TAG", "CARRERA", "MONACO", "AQUARACER", "AUTAVIA"]),
    ("JAEGER-LECOULTRE", ["JAEGER-LECOULTRE", "JAEGER LECOULTRE", "JLC", "REVERSO", "POLARIS", "MASTER CONTROL"]),
    ("VACHERON CONSTANTIN", ["VACHERON CONSTANTIN", "VACHERON", "OVERSEAS", "HISTORIQUES"]),
    ("CHOPARD", ["CHOPARD", "MILLE MIGLIA", "HAPPY DIAMONDS", "ALPINE EAGLE"]),
    ("BULGARI", ["BULGARI", "BVLGARI", "OCTO", "OCTO FINISSIMO", "SERPENTI"]),
    ("ZENITH", ["ZENITH", "CHRONOMASTER", "DEFY", "EL PRIMERO"]),
    ("GIRARD-PERREGAUX", ["GIRARD-PERREGAUX", "GIRARD PERREGAUX", "GP", "LAUREATO"]),
    ("BLANCPAIN", ["BLANCPAIN", "FIFTY FATHOMS", "VILLERET"]),
    ("BELL & ROSS", ["BELL & ROSS", "BELL AND ROSS", "INSTRUMENTS"]),
    ("A. LANGE & SÖHNE", ["A. LANGE & SOHNE", "A. LANGE & SÖHNE", "LANGE & SOHNE", "LANGE 1", "LANGE"]),
    ("VENEZIANICO", ["VENEZIANICO", "NEREIDE", "REDENTORE"]),
    ("HAUTLENCE", ["HAUTLENCE"]),
    ("SEIKO", ["GRAND SEIKO", "SEIKO"])
]

class HTMLTextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.result = []
    def handle_data(self, d):
        self.result.append(d)
    def handle_starttag(self, tag, attrs):
        if tag in ['br', 'p', 'div', 'tr', 'li', 'h1', 'h2', 'h3', 'h4']:
            self.result.append('\n')
    def handle_endtag(self, tag):
        if tag in ['p', 'div', 'tr', 'li']:
            self.result.append('\n')
    def get_text(self):
        return "".join(self.result)

def strip_html_to_text(html_content):
    """Mengubah format HTML menjadi plain text bersih baris per baris tanpa tag."""
    if not html_content:
        return ""
    try:
        parser = HTMLTextExtractor()
        parser.feed(html_content)
        raw_text = parser.get_text()
    except Exception:
        raw_text = re.sub(r'<[^>]+>', ' ', html_content)
    return html.unescape(raw_text)

def detect_watch_brand(title):
    """Mendeteksi merek jam tangan mewah berdasarkan teks judul."""
    if not title:
        return None
    upper_title = re.sub(r'\[.*?\]', '', title).upper()
    upper_title = re.sub(r'[^A-Z0-9\s]', ' ', upper_title)
    words = upper_title.split()

    for canonical_brand, keywords in LUXURY_WATCH_BRANDS:
        for kw in keywords:
            kw_words = kw.split()
            if len(kw_words) == 1:
                if kw in words:
                    return canonical_brand
            else:
                if kw in upper_title:
                    return canonical_brand
    return None

def is_brand_conflict(title_a, title_b):
    """
    Memeriksa apakah ada kontradiksi merek jam tangan yang berlainan antara dua judul.
    Contoh: Hublot vs Franck Muller -> Conflict! (True, 'HUBLOT', 'FRANCK MULLER')
    """
    if not title_a or not title_b:
        return False, None, None
    brand_a = detect_watch_brand(title_a)
    brand_b = detect_watch_brand(title_b)
    if brand_a and brand_b and brand_a != brand_b:
        return True, brand_a, brand_b
    return False, brand_a, brand_b

# ==============================================================================
# 1. LOAD ENVIRONMENT VARIABLES (.env)
# ==============================================================================
def load_env_file():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip().strip("\"'")
                    if key and key not in os.environ:
                        os.environ[key] = value

load_env_file()

# Kredensial Google OAuth (Blogger API)
GCP_CLIENT_ID = os.getenv("GCP_CLIENT_ID", "")
GCP_CLIENT_SECRET = os.getenv("GCP_CLIENT_SECRET", "")
GCP_REFRESH_TOKEN = os.getenv("GCP_REFRESH_TOKEN", "")
BLOG_ID = os.getenv("BLOG_ID", "")

# Kredensial Shopify
SHOPIFY_STORE_NAME = os.getenv("SHOPIFY_STORE_NAME", "your_shopify_store_name")
SHOPIFY_CLIENT_ID = os.getenv("SHOPIFY_CLIENT_ID", "")
SHOPIFY_CLIENT_SECRET = os.getenv("SHOPIFY_CLIENT_SECRET", "")
API_VERSION = "2025-01"

# Webhooks Google Apps Script (3 Spreadsheet Target)
# 1. Spreadsheet Consignment Listing (Tab 'PHOTO STUDIO' & 'PHOTO OWNER')
APPS_SCRIPT_CONSIGNMENT_URL = os.getenv("WEBHOOK_CONSIGNMENT_LISTING", os.getenv("APPS_SCRIPT_CONSIGNMENT_URL", ""))
# 2. Spreadsheet History Foto Studio (Pencatatan Jam Baru / Draft WA)
APPS_SCRIPT_HISTORY_URL = os.getenv("WEBHOOK_HISTORY_FOTO_STUDIO", os.getenv("APPS_SCRIPT_HISTORY_URL", ""))
# 3. Spreadsheet Slow Moving Items (Featured Items Reprice & Stock Tracking)
APPS_SCRIPT_SLOW_MOVING_URL = os.getenv("WEBHOOK_SLOW_MOVING_FEATURED", os.getenv("APPS_SCRIPT_SLOW_MOVING_URL", ""))

# Green-API (WhatsApp Bot)
GREEN_API_ID_INSTANCE = os.getenv("GREEN_API_ID_INSTANCE", "")
GREEN_API_API_TOKEN = os.getenv("GREEN_API_API_TOKEN", "")
GREEN_API_WEBHOOK_TOKEN = os.getenv("GREEN_API_WEBHOOK_TOKEN", "").strip()
DOWNLOAD_API_TOKEN = os.getenv("DOWNLOAD_API_TOKEN", "").strip()
TARGET_GROUP_ID = os.getenv("TARGET_GROUP_ID", "")

# Batas ukuran maksimum unduhan gambar & domain media terpercaya (Proteksi SSRF / OOM)
MAX_IMAGE_DOWNLOAD_BYTES = int(os.getenv("MAX_IMAGE_DOWNLOAD_BYTES", str(15 * 1024 * 1024)))
_DEFAULT_MEDIA_HOST_SUFFIXES = (
    "green-api.com",
    "greenapi.com",
    "greenapi.net",
    "green-api.org",
    "digitaloceanspaces.com",
    "amazonaws.com",
    "storage.yandexcloud.net",
    "wasabisys.com",
    "backblazeb2.com",
    "cloudflarestorage.com",
    "whatsapp.net",
    "whatsapp.com",
    "googleusercontent.com",
    "blogspot.com",
    "blogger.com",
    "storage.googleapis.com",
    "cdn.shopify.com",
    "shopify.com",
    "idwx.co",
    "dualtime.id",
)
_EXTRA_MEDIA_HOSTS = tuple(
    h.strip().lower().lstrip(".")
    for h in os.getenv("EXTRA_ALLOWED_MEDIA_HOSTS", "").split(",")
    if h.strip()
)
ALLOWED_MEDIA_HOST_SUFFIXES = _DEFAULT_MEDIA_HOST_SUFFIXES + _EXTRA_MEDIA_HOSTS

# Group/Chat ID yang dikecualikan dari fitur Identifikasi Jam Tangan Otomatis (Gemini Vision)
EXCLUDED_IDENTIFICATION_TARGETS = [
    t.strip().lower() for t in os.getenv("EXCLUDED_IDENTIFICATION_TARGETS", "").split(",") if t.strip()
]

# Group/Chat ID yang diizinkan untuk input otomatis ke GS History Foto Studio (Jalur D)
HISTORY_FOTO_STUDIO_TARGETS = [
    t.strip().lower() for t in os.getenv("HISTORY_FOTO_STUDIO_GROUP_ID", "").split(",") if t.strip()
]

# Rules per Function (dikonfigurasi via .env agar tidak hardcode ID grup di repo):
# - REPRICE_REPOST_GROUP_ID: grup yang diizinkan menjalankan REPRICE / HARGA BARU / REPOST
# - SOLD_TAKEDOWN_HOLD_GROUP_ID: grup yang diizinkan menjalankan SOLD / TAKEDOWN / ON HOLD
# - REPRICE_FEEDBACK_EXTRA_GROUP_ID: grup tambahan yang ikut menerima salinan laporan REPRICE
REPRICE_REPOST_TARGETS = [
    t.strip().lower() for t in os.getenv("REPRICE_REPOST_GROUP_ID", "").split(",") if t.strip()
]
SOLD_TAKEDOWN_HOLD_TARGETS = [
    t.strip().lower() for t in os.getenv("SOLD_TAKEDOWN_HOLD_GROUP_ID", "").split(",") if t.strip()
]
REPRICE_FEEDBACK_EXTRA_TARGETS = [
    t.strip() for t in os.getenv("REPRICE_FEEDBACK_EXTRA_GROUP_ID", "").split(",") if t.strip()
]

# Identitas kontak Bot WhatsApp (opsional override via .env selain auto-detect dari instanceData.wid & getWaSettings)
BOT_WHATSAPP_IDENTIFIERS_ENV = [
    x.strip().lower()
    for x in (
        os.getenv("BOT_WHATSAPP_IDENTIFIERS", "").split(",")
        + os.getenv("BOT_WHATSAPP_NUMBER", "").split(",")
        + os.getenv("BOT_WHATSAPP_LID", "").split(",")
    )
    if x.strip()
]
BOT_MENTION_NAMES_ENV = [
    x.strip().lower()
    for x in os.getenv("BOT_MENTION_NAMES", "").split(",")
    if x.strip()
]
_BOT_WA_IDENTITY_CACHE = {"fetched": False, "jids": set(), "digits": set()}

# Gemini API Key & Vision Multimodal
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

# Penyimpanan Sesi Identifikasi Jam Tangan Bersama Lintas Worker (Multi-Worker Shared Session)
# Key: chat_id -> Value: dict {sku, title, formatted_price, numeric_price, sheet_info, timestamp}
MAX_ACTIVE_WATCHES = 100
IDENTIFIED_WATCH_TTL = 120  # 2 menit (120 detik)
EXPIRED_SESSION_TTL = 900   # 15 menit riwayat sesi kedaluwarsa

SESSION_LOCK = threading.RLock()
ACTIVE_SESSIONS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "active_identified_sessions.json")

def load_session_store_from_disk():
    """Membaca data sesi aktif dan kedaluwarsa dari file JSON bersama."""
    with SESSION_LOCK:
        if not os.path.exists(ACTIVE_SESSIONS_FILE):
            return {"active": {}, "expired": {}}
        try:
            with open(ACTIVE_SESSIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    if "active" not in data and "expired" not in data:
                        return {"active": data, "expired": {}}
                    return {
                        "active": data.get("active", {}),
                        "expired": data.get("expired", {})
                    }
                return {"active": {}, "expired": {}}
        except Exception as e:
            print(f"⚠️ Gagal membaca active_identified_sessions.json: {e}")
            return {"active": {}, "expired": {}}

def save_session_store_to_disk(store):
    """Menyimpan data sesi aktif dan kedaluwarsa ke file JSON bersama secara atomik."""
    with SESSION_LOCK:
        try:
            temp_file = ACTIVE_SESSIONS_FILE + f".tmp.{os.getpid()}"
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(store, f, indent=2, ensure_ascii=False)
            os.replace(temp_file, ACTIVE_SESSIONS_FILE)
        except Exception as e:
            print(f"⚠️ Gagal menyimpan active_identified_sessions.json: {e}")

class MultiWorkerSessionDict(OrderedDict):
    """
    Koleksi sesi identifikasi yang secara otomatis tersinkronisasi
    antara memori lokal dan file penyimpanan bersama di disk (active_identified_sessions.json)
    sehingga konsisten di seluruh worker proses PythonAnywhere.
    """
    def _sync_from_disk(self):
        if getattr(self, "_syncing", False):
            return
        self._syncing = True
        try:
            store = load_session_store_from_disk()
            active = store.get("active", {})
            now = time.time()
            for k, v in list(active.items()):
                if (now - v.get("timestamp", 0)) <= IDENTIFIED_WATCH_TTL:
                    super().__setitem__(k, v)
                else:
                    super().pop(k, None)
        finally:
            self._syncing = False

    def __contains__(self, key):
        if not getattr(self, "_syncing", False):
            self._sync_from_disk()
        return super().__contains__(key)

    def __getitem__(self, key):
        if not getattr(self, "_syncing", False):
            self._sync_from_disk()
        return super().__getitem__(key)

    def get(self, key, default=None):
        if not getattr(self, "_syncing", False):
            self._sync_from_disk()
        return super().get(key, default)

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if len(self) > MAX_ACTIVE_WATCHES:
            super().popitem(last=False)
        if not getattr(self, "_syncing", False):
            store = load_session_store_from_disk()
            store.setdefault("active", {})[key] = value
            save_session_store_to_disk(store)
            if isinstance(value, dict) and "timestamp" in value:
                schedule_session_auto_cancel(key, value["timestamp"], wait_seconds=IDENTIFIED_WATCH_TTL)

    def pop(self, key, default=None):
        val = super().pop(key, None)
        if not getattr(self, "_syncing", False):
            store = load_session_store_from_disk()
            disk_val = store.get("active", {}).pop(key, None)
            save_session_store_to_disk(store)
            return val if val is not None else (disk_val if disk_val is not None else default)
        return val if val is not None else default

    def clear(self):
        super().clear()
        save_session_store_to_disk({"active": {}, "expired": {}})

ACTIVE_IDENTIFIED_WATCHES = MultiWorkerSessionDict()

def get_identified_session(chat_id):
    """
    Mengambil sesi identifikasi untuk chat_id.
    Mengembalikan tuple: (active_session, expired_session)
    - Jika sesi aktif (<= IDENTIFIED_WATCH_TTL): mengembalikan (active_session, None)
    - Jika sesi aktif ada tapi kedaluwarsa (> IDENTIFIED_WATCH_TTL): dipindahkan ke expired, mengembalikan (None, expired_session)
    - Jika sudah ada di expired (<= EXPIRED_SESSION_TTL): mengembalikan (None, expired_session)
    - Jika tidak ada sama sekali: mengembalikan (None, None)
    """
    if not chat_id:
        return None, None
    store = load_session_store_from_disk()
    active_map = store.get("active", {})
    expired_map = store.get("expired", {})

    now = time.time()
    session = active_map.get(chat_id)
    if not session and chat_id in ACTIVE_IDENTIFIED_WATCHES:
        session = ACTIVE_IDENTIFIED_WATCHES.get(chat_id)

    if session:
        session_ts = session.get("timestamp", 0)
        if (now - session_ts) <= IDENTIFIED_WATCH_TTL:
            return session, None
        else:
            active_map.pop(chat_id, None)
            super(MultiWorkerSessionDict, ACTIVE_IDENTIFIED_WATCHES).pop(chat_id, None)
            session["expired_at"] = now
            expired_map[chat_id] = session
            clean_expired = {cid: s for cid, s in expired_map.items() if (now - s.get("expired_at", s.get("timestamp", 0))) <= EXPIRED_SESSION_TTL}
            save_session_store_to_disk({"active": active_map, "expired": clean_expired})
            return None, session

    exp_session = expired_map.get(chat_id)
    if exp_session:
        exp_ts = exp_session.get("expired_at", exp_session.get("timestamp", 0))
        if (now - exp_ts) <= EXPIRED_SESSION_TTL:
            return None, exp_session
        else:
            expired_map.pop(chat_id, None)
            save_session_store_to_disk({"active": active_map, "expired": expired_map})

    return None, None

def save_identified_session(chat_id, session_data):
    """Menyimpan sesi identifikasi baru ke memori dan disk serta mengaktifkan timer pembatalan otomatis 2 menit."""
    if not chat_id or not session_data:
        return
    ACTIVE_IDENTIFIED_WATCHES[chat_id] = session_data

def pop_identified_session(chat_id):
    """Menghapus dan mengembalikan sesi identifikasi dari disk dan memori."""
    if not chat_id:
        return None, None
    store = load_session_store_from_disk()
    active_map = store.get("active", {})
    expired_map = store.get("expired", {})

    now = time.time()
    session = active_map.pop(chat_id, None)
    mem_session = super(MultiWorkerSessionDict, ACTIVE_IDENTIFIED_WATCHES).pop(chat_id, None)
    sess_obj = session or mem_session

    if sess_obj:
        session_ts = sess_obj.get("timestamp", 0)
        is_expired = (now - session_ts) > IDENTIFIED_WATCH_TTL
        if is_expired:
            sess_obj["expired_at"] = now
            expired_map[chat_id] = sess_obj
            save_session_store_to_disk({"active": active_map, "expired": expired_map})
            return None, sess_obj
        else:
            save_session_store_to_disk({"active": active_map, "expired": expired_map})
            return sess_obj, None

    exp_session = expired_map.get(chat_id)
    if exp_session:
        exp_ts = exp_session.get("expired_at", exp_session.get("timestamp", 0))
        if (now - exp_ts) <= EXPIRED_SESSION_TTL:
            return None, exp_session
        else:
            expired_map.pop(chat_id, None)
            save_session_store_to_disk({"active": active_map, "expired": expired_map})

    return None, None

def clear_session_store():
    """Membersihkan seluruh sesi identifikasi aktif & kedaluwarsa (untuk testing & reset)."""
    with SESSION_LOCK:
        super(MultiWorkerSessionDict, ACTIVE_IDENTIFIED_WATCHES).clear()
        save_session_store_to_disk({"active": {}, "expired": {}})
        if os.path.exists(ACTIVE_SESSIONS_FILE):
            try:
                os.remove(ACTIVE_SESSIONS_FILE)
            except Exception:
                pass

def schedule_session_auto_cancel(chat_id, session_timestamp, wait_seconds=120):
    """
    Menjalankan timer di background thread selama wait_seconds (120 detik / 2 menit).
    Jika setelah 2 menit sesi belum diambil/dieksekusi, sesi dibatalkan otomatis dan mengirim notifikasi WA.
    """
    def _timer_worker():
        time.sleep(wait_seconds)
        store = load_session_store_from_disk()
        active_map = store.get("active", {})
        expired_map = store.get("expired", {})
        session = active_map.get(chat_id)

        # Pastikan sesi masih ada dan timestamp-nya cocok (artinya belum di-action dan belum ditimpa sesi baru)
        if session and session.get("timestamp") == session_timestamp:
            active_map.pop(chat_id, None)
            super(MultiWorkerSessionDict, ACTIVE_IDENTIFIED_WATCHES).pop(chat_id, None)
            now = time.time()
            session["expired_at"] = now
            expired_map[chat_id] = session
            save_session_store_to_disk({"active": active_map, "expired": expired_map})

            title = session.get("title", "Jam Tangan")
            sku = session.get("sku", "")
            sku_info = f" (`{sku}`)" if sku else ""
            print(f"⏱️ Sesi identifikasi untuk chat_id {chat_id} ({title}) otomatis dibatalkan karena tidak ada tindakan dalam {wait_seconds}s.")

            pesan_auto_cancel = (
                "⏱️ *SESI IDENTIFIKASI HABIS (2 MENIT)*\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"Sesi aksi cepat untuk *{title}*{sku_info} telah otomatis dibatalkan karena tidak ada tindakan yang dipilih dalam waktu 2 menit.\n\n"
                "Silakan kirim foto kembali jika ingin melakukan aksi cepat (sold, reprice, on hold, dll)."
            )
            kirim_balasan_wa(chat_id, pesan_auto_cancel)

    t = threading.Thread(target=_timer_worker, daemon=True)
    t.start()

# Cache Token Shopify
SHOPIFY_ACCESS_TOKEN = None
SHOPIFY_TOKEN_EXPIRY = 0

# Cache Blogger Service & Deduplikasi Pesan WhatsApp
BLOGGER_SERVICE = None
PROCESSED_MESSAGE_IDS = OrderedDict()
MAX_PROCESSED_IDS = 300

def register_sent_message_id(id_message):
    """
    Mencatat ID pesan yang dikirim oleh bot ke memori deduplikasi PROCESSED_MESSAGE_IDS
    agar event webhook echo / loopback tidak memproses ulang pesan yang berasal dari bot sendiri.
    """
    if not id_message:
        return
    PROCESSED_MESSAGE_IDS[id_message] = time.time()
    if len(PROCESSED_MESSAGE_IDS) > MAX_PROCESSED_IDS:
        PROCESSED_MESSAGE_IDS.popitem(last=False)

# ==============================================================================
# 2. HELPER FUNCTIONS: PARSING & FORMATTING
# ==============================================================================
def parse_price(price_str):
    """
    Mengubah format harga string menjadi float angka:
    Contoh: '92.000.000' -> 92000000.0, '56.8 jt' -> 56800000.0, '56,8 jt' -> 56800000.0, 'Rp 92.000.000' -> 92000000.0
    """
    if not price_str:
        return 0.0
    clean_lower = price_str.lower().strip()

    # 1. Format miliar (m / milyar / miliar)
    m_miliar = re.search(r'([\d,\.]+)\s*(?:m|miliar|milyar)\b', clean_lower)
    if m_miliar:
        raw_val = m_miliar.group(1).strip()
        if '.' in raw_val and ',' in raw_val:
            val_str = raw_val.replace('.', '').replace(',', '.')
        elif ',' in raw_val:
            val_str = raw_val.replace(',', '.')
        elif '.' in raw_val:
            parts = raw_val.split('.')
            val_str = raw_val if len(parts) == 2 else raw_val.replace('.', '')
        else:
            val_str = raw_val
        try:
            return float(val_str) * 1_000_000_000
        except ValueError:
            pass

    # 2. Format juta (jt / juta)
    m_juta = re.search(r'([\d,\.]+)\s*(?:jt|juta)', clean_lower)
    if m_juta:
        raw_val = m_juta.group(1).strip()
        # Jika ada titik dan koma sekaligus (misal 1.250,5 jt), hapus titik pemisah ribuan dan ubah koma jadi desimal
        if '.' in raw_val and ',' in raw_val:
            val_str = raw_val.replace('.', '').replace(',', '.')
        elif ',' in raw_val:
            # Koma tunggal sebagai desimal (misal: 56,8 jt -> 56.8 jt)
            val_str = raw_val.replace(',', '.')
        elif '.' in raw_val:
            parts = raw_val.split('.')
            # Jika ada 1 titik desimal (misal 56.8 jt, 56.85 jt, 56.800 jt), jangan hapus titik
            if len(parts) == 2:
                val_str = raw_val
            else:
                # Lebih dari 1 titik pemisah ribuan (misal 56.000.000 jt)
                val_str = raw_val.replace('.', '')
        else:
            val_str = raw_val

        try:
            return float(val_str) * 1_000_000
        except ValueError:
            pass

    # 3. Format angka nominal biasa tanpa satuan (misal Rp 56.800.000, 56800000, 56.800.000)
    numeric_str = re.sub(r'[^\d]', '', price_str)
    if numeric_str:
        return float(numeric_str)
    return 0.0

def format_rupiah(num):
    return f"Rp {int(num):,}"

def parse_reprice_chat(message_text, fallback_sku=None):
    """
    Memvalidasi dan mengekstrak perintah chat:
    1. REPRICE / [KODE] / [HARGA]
    2. HARGA BARU / [KODE] / [HARGA]
    3. REPRICE [KODE] [HARGA]
    4. Format cepat dengan fallback_sku (misal: 'REPRICE 650JT' atau 'REPRICE Rp 650.000.000').
    Mendukung SKU yang mengandung karakter garis miring (misal Patek Philippe: 5720232/4642909).
    """
    if not message_text:
        return None

    # Cara 1: Coba split dengan pemisah ' / ' (garis miring berpagar spasi)
    if "/" in message_text:
        spaced_parts = [p.strip() for p in re.split(r'\s+/\s+', message_text.strip()) if p.strip()]
        if len(spaced_parts) >= 3:
            cmd = spaced_parts[0].upper().strip()
            if cmd in ["REPRICE", "HARGA BARU", "HARGA_BARU"]:
                raw_price = spaced_parts[-1].strip()
                code = clean_sku_string(" / ".join(spaced_parts[1:-1])).upper()
                numeric_price = parse_price(raw_price)
                if numeric_price > 0:
                    cmd_type = "REPRICE" if cmd == "REPRICE" else "HARGA_BARU"
                    return {
                        "command_type": cmd_type,
                        "code": code,
                        "raw_price": raw_price,
                        "numeric_price": numeric_price,
                        "formatted_price": format_rupiah(numeric_price)
                    }

        # Cara 2: Split standar dengan '/' jika user tidak memakai spasi di sekitar slash
        # Elemen pertama adalah command, elemen terakhir adalah harga, semua elemen di tengah adalah SKU
        parts = [p.strip() for p in message_text.split('/') if p.strip()]
        if len(parts) >= 3:
            cmd = parts[0].upper().strip()
            if cmd in ["REPRICE", "HARGA BARU", "HARGA_BARU"]:
                raw_price = parts[-1].strip()
                numeric_price = parse_price(raw_price)
                if numeric_price > 0:
                    code = clean_sku_string("/".join(parts[1:-1])).upper()
                    cmd_type = "REPRICE" if cmd == "REPRICE" else "HARGA_BARU"
                    return {
                        "command_type": cmd_type,
                        "code": code,
                        "raw_price": raw_price,
                        "numeric_price": numeric_price,
                        "formatted_price": format_rupiah(numeric_price)
                    }

    # Cara 3: Dukung format tanpa garis miring: misal 'REPRICE abcd123 150JT' atau 'HARGA BARU abcd123 Rp 150.000.000'
    m_no_slash = re.match(r'^(REPRICE|HARGA\s+BARU|HARGA_BARU)\s+([A-Za-z0-9\-\/]+)\s+(.+)$', message_text.strip(), re.IGNORECASE | re.DOTALL)
    if m_no_slash:
        cmd_raw = m_no_slash.group(1).upper()
        code_raw = m_no_slash.group(2).strip()
        price_raw = m_no_slash.group(3).strip()
        clean_code = clean_sku_string(code_raw).upper()
        if clean_code not in ["RP", "IDR", "/"]:
            num_price = parse_price(price_raw)
            if num_price > 0:
                c_type = "REPRICE" if "REPRICE" in cmd_raw else "HARGA_BARU"
                return {
                    "command_type": c_type,
                    "code": clean_code,
                    "raw_price": price_raw,
                    "numeric_price": num_price,
                    "formatted_price": format_rupiah(num_price)
                }

    # Cara 4: Format Cepat jika menggunakan fallback_sku (misal balasan chat: 'REPRICE 650JT' atau 'REPRICE / 650JT' atau 'REPRICE Rp 650.000.000')
    if fallback_sku:
        m_fallback = re.match(r'^(REPRICE|HARGA\s+BARU|HARGA_BARU)(?:\s*/\s*|\s+)(.+)$', message_text.strip(), re.IGNORECASE | re.DOTALL)
        if m_fallback:
            cmd_raw = m_fallback.group(1).upper()
            price_raw = m_fallback.group(2).strip().lstrip('/:- \t')
            num_price = parse_price(price_raw)
            if num_price > 0:
                c_type = "REPRICE" if "REPRICE" in cmd_raw else "HARGA_BARU"
                return {
                    "command_type": c_type,
                    "code": clean_sku_string(fallback_sku).upper(),
                    "raw_price": price_raw,
                    "numeric_price": num_price,
                    "formatted_price": format_rupiah(num_price)
                }

    return None

def parse_takedown_chat(message_text, fallback_sku=None):
    """
    Memvalidasi dan mengekstrak perintah chat TAKEDOWN / SOLD / ON HOLD:
    Format yang didukung:
    1. TAKEDOWN / [KODE] (atau TAKE DOWN) -> status: Takedown
    2. SOLD / [KODE] (atau LAKU) -> status: Sold
    3. ON HOLD / [KODE] (atau HOLD) -> status: On Hold
    4. Format cepat: 'sold', 'laku', 'on hold', 'hold' dengan fallback_sku
    Mendukung SKU dengan karakter garis miring (misal 5720232/4642909).
    Bebas huruf besar/kecil (case-insensitive).
    """
    if not message_text:
        return None

    clean_text = message_text.strip()
    m = re.match(r'^(takedown|take\s*down|sold|laku|on\s*hold|on_hold|hold)\b\s*(.*)$', clean_text, re.IGNORECASE)
    if not m:
        return None

    raw_keyword = m.group(1).lower().replace(" ", "").replace("_", "")
    if raw_keyword in ["takedown"]:
        cmd_type = "TAKEDOWN"
        status_text = "Takedown"
    elif raw_keyword in ["sold", "laku"]:
        cmd_type = "SOLD"
        status_text = "Sold"
    elif raw_keyword in ["onhold", "hold"]:
        cmd_type = "ON_HOLD"
        status_text = "On Hold"
    else:
        cmd_type = "TAKEDOWN"
        status_text = "Takedown"

    rest = m.group(2).strip()
    if not rest:
        if fallback_sku:
            return {
                "command_type": cmd_type,
                "status_text": status_text,
                "code": clean_sku_string(fallback_sku).upper()
            }
        return None

    rest = rest.lstrip(':/- \t')

    if not rest:
        if fallback_sku:
            return {
                "command_type": cmd_type,
                "status_text": status_text,
                "code": clean_sku_string(fallback_sku).upper()
            }
        return None

    # Pisahkan jika ada pemisah ' / ' (misal: '5720232/4642909 / laku' atau '5720232 / 4642909')
    spaced_parts = [p.strip() for p in re.split(r'\s+/\s+', rest) if p.strip()]
    if len(spaced_parts) > 1:
        last_part = spaced_parts[-1].lower()
        if last_part in ["sold", "laku", "cancel", "batal", "booked", "retur", "hold"]:
            code = " / ".join(spaced_parts[:-1]).strip()
        else:
            # Jika user ketik serial ganda misal '5720232 / 4642909'
            code = "/".join(spaced_parts).strip()
    else:
        code = rest.strip()

    code = clean_sku_string(code).upper()
    if not code:
        if fallback_sku:
            code = clean_sku_string(fallback_sku).upper()
        else:
            return None

    return {
        "command_type": cmd_type,
        "status_text": status_text,
        "code": code
    }

def is_cancellation_chat(message_text):
    """
    Mengecek apakah pesan adalah perintah pembatalan / abaikan identifikasi jam tangan.
    Contoh: 'abaikan', 'batal', 'cancel', 'skip', 'batalkan'.
    """
    if not message_text:
        return False
    norm = message_text.strip().lower()
    return norm in ["abaikan", "batal", "batalkan", "cancel", "skip", "tidak", "batal.", "abaikan."]

def extract_sku_from_quoted_message(quoted_msg):
    """
    Mengekstrak Kode / SKU dari pesan yang di-reply / quote di WhatsApp.
    Contoh dalam quote: '🔢 *Kode / SKU:* 3012154' -> '3012154'
    """
    if not quoted_msg or not isinstance(quoted_msg, dict):
        return None
    raw_text = (
        quoted_msg.get("textMessage") 
        or quoted_msg.get("conversation") 
        or (quoted_msg.get("extendedTextMessageData", {}) or {}).get("text") 
        or ""
    )
    if not raw_text:
        return None
    m = re.search(r'(?:Kode\s*/\s*SKU|SKU|Kode)\s*:\*?\s*([A-Za-z0-9\-\/]+)', raw_text, re.IGNORECASE)
    if m:
        return clean_sku_string(m.group(1)).upper()
    return None

def is_chat_excluded_from_identification(chat_id):
    """
    Mengecek apakah chat_id berasal dari group/user yang dikecualikan dari fitur identifikasi jam tangan visual.
    Contoh: Group Foto Studio (dikonfigurasi lewat EXCLUDED_IDENTIFICATION_TARGETS di .env) yang sering kirim foto jam baru.
    """
    if not chat_id:
        return False
    clean_id = chat_id.strip().lower()
    base_id = clean_id.split("@")[0]
    for ex in EXCLUDED_IDENTIFICATION_TARGETS:
        ex_clean = ex.strip().lower()
        ex_base = ex_clean.split("@")[0]
        if clean_id == ex_clean or base_id == ex_base or ex_base in clean_id:
            return True
    return False

def is_group_chat(chat_id):
    """Mengecek apakah chatId berasal dari group chat WhatsApp (akhiran @g.us)."""
    return bool(chat_id and str(chat_id).strip().lower().endswith("@g.us"))

def _is_chat_in_target_list(chat_id, targets):
    """Helper pencocokan ketat chat_id terhadap daftar grup/chat target."""
    if not chat_id or not targets:
        return False
    clean_id = str(chat_id).strip().lower()
    base_id = clean_id.split("@")[0]
    for allowed in targets:
        allowed_clean = str(allowed).strip().lower()
        if not allowed_clean:
            continue
        if "@" in allowed_clean:
            if clean_id == allowed_clean:
                return True
        else:
            if base_id == allowed_clean:
                return True
    return False

def is_chat_allowed_for_history_foto_studio(chat_id):
    """
    Mengecek apakah chat_id termasuk dalam daftar group chat yang diizinkan
    untuk input otomatis ke Google Spreadsheet History Foto Studio (HISTORY_FOTO_STUDIO_GROUP_ID).
    """
    return _is_chat_in_target_list(chat_id, HISTORY_FOTO_STUDIO_TARGETS)

def is_chat_allowed_for_reprice_repost(chat_id):
    """
    Mengecek apakah chat_id diizinkan menjalankan perintah REPRICE / HARGA BARU / REPOST.
    Jika REPRICE_REPOST_GROUP_ID dikonfigurasi di .env, hanya chat/grup tersebut yang diizinkan.
    """
    if not REPRICE_REPOST_TARGETS:
        return True
    return _is_chat_in_target_list(chat_id, REPRICE_REPOST_TARGETS)

def is_chat_allowed_for_sold_takedown_hold(chat_id):
    """
    Mengecek apakah chat_id diizinkan menjalankan perintah SOLD / TAKEDOWN / ON HOLD.
    Jika SOLD_TAKEDOWN_HOLD_GROUP_ID dikonfigurasi di .env, hanya chat/grup tersebut yang diizinkan.
    """
    if not SOLD_TAKEDOWN_HOLD_TARGETS:
        return True
    return _is_chat_in_target_list(chat_id, SOLD_TAKEDOWN_HOLD_TARGETS)

def is_chat_allowed_for_foto(chat_id):
    """
    Mengecek apakah chat_id diizinkan menjalankan perintah FOTO / DOWNLOAD FOTO.
    Dinonaktifkan pada seluruh group chat (@g.us) dan hanya diizinkan pada private chat (japri).
    """
    if not chat_id:
        return False
    return not is_group_chat(chat_id)

def _register_bot_id(raw_val, jids_set, digits_set):
    """Mengekstrak JID penuh dan angka nomor/LID dari string identitas WhatsApp bot."""
    if not raw_val or not isinstance(raw_val, str):
        return
    clean = raw_val.strip().lower()
    if not clean:
        return
    jids_set.add(clean)
    base = clean.split("@")[0]
    digits = re.sub(r'\D', '', base)
    if len(digits) >= 7:
        digits_set.add(digits)
        # Tambahkan juga bentuk tanpa/dengan kode negara 62 jika relevan
        if digits.startswith("62") and len(digits) >= 9:
            digits_set.add("0" + digits[2:])
        elif digits.startswith("0") and len(digits) >= 9:
            digits_set.add("62" + digits[1:])

def get_bot_whatsapp_identifiers(payload=None):
    """
    Mengumpulkan seluruh identitas WhatsApp milik bot (wid, lid, phone) dari:
    1. Payload webhook Green API (instanceData.wid / instanceData.lid)
    2. Konfigurasi opsional .env (BOT_WHATSAPP_IDENTIFIERS / BOT_WHATSAPP_NUMBER / BOT_WHATSAPP_LID)
    3. Cache satu kali dari endpoint Green API getWaSettings (untuk mendukung mode @lid otomatis)
    Mengembalikan tuple (bot_jids_set, bot_digits_set).
    """
    jids = set()
    digits = set()

    # 1. Dari payload webhook incomingMessageReceived (instanceData.wid / lid)
    if isinstance(payload, dict):
        inst_data = payload.get("instanceData") or {}
        if isinstance(inst_data, dict):
            for key in ("wid", "lid", "chatId", "phone"):
                _register_bot_id(inst_data.get(key), jids, digits)

    # 2. Dari environment variables opsional
    for env_val in BOT_WHATSAPP_IDENTIFIERS_ENV:
        _register_bot_id(env_val, jids, digits)

    # 3. Dari cache / lazy lookup Green API getWaSettings (berguna untuk auto-detect @lid bot)
    if not _BOT_WA_IDENTITY_CACHE["fetched"]:
        _BOT_WA_IDENTITY_CACHE["fetched"] = True
        if GREEN_API_ID_INSTANCE and GREEN_API_API_TOKEN and "xxxx" not in GREEN_API_ID_INSTANCE:
            try:
                wa_url = f"https://api.green-api.com/waInstance{GREEN_API_ID_INSTANCE}/getWaSettings/{GREEN_API_API_TOKEN}"
                resp = requests.get(wa_url, timeout=5)
                if getattr(resp, "status_code", None) == 200:
                    wa_data = resp.json()
                    if isinstance(wa_data, dict):
                        for key in ("phone", "chatId", "wid", "lid"):
                            val = wa_data.get(key)
                            if isinstance(val, str):
                                _register_bot_id(val, _BOT_WA_IDENTITY_CACHE["jids"], _BOT_WA_IDENTITY_CACHE["digits"])
            except Exception:
                pass

    jids.update(_BOT_WA_IDENTITY_CACHE["jids"])
    digits.update(_BOT_WA_IDENTITY_CACHE["digits"])
    return jids, digits

def extract_mentioned_jids_from_payload(payload):
    """
    Menelusuri payload webhook Green API untuk mengekstrak daftar JID yang di-tag/mention
    (mendukung mentionedJid, mentionedJidList, mentions di fileMessageData, extendedTextMessageData, contextInfo, dll).
    """
    mentioned = []
    if not isinstance(payload, dict):
        return mentioned

    msg_data = payload.get("messageData")
    if not isinstance(msg_data, dict):
        return mentioned

    def _walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in ("mentionedJid", "mentionedJidList", "mentions"):
                    if isinstance(v, list):
                        for item in v:
                            if isinstance(item, str) and item.strip():
                                mentioned.append(item.strip().lower())
                    elif isinstance(v, str) and v.strip():
                        mentioned.append(v.strip().lower())
                elif isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    _walk(item)

    _walk(msg_data)
    return mentioned

def is_bot_tagged_in_group_message(payload, caption=""):
    """
    Mengecek apakah pesan di group chat WhatsApp secara eksplisit men-tag/mention kontak bot.
    Memeriksa:
    1. Daftar JID terstruktur (mentionedJid / mentionedJidList / mentions) pada payload Green API.
    2. Pola tag '@<nomor_bot>' atau '@<lid_bot>' di dalam caption/teks pesan.
    3. Pola '@<nama_bot>' jika dikonfigurasi via BOT_MENTION_NAMES di .env.
    """
    bot_jids, bot_digits = get_bot_whatsapp_identifiers(payload)

    # 1. Cek daftar mention terstruktur (mentionedJid / mentions)
    mentioned_jids = extract_mentioned_jids_from_payload(payload)
    for mj in mentioned_jids:
        mj_clean = mj.strip().lower()
        mj_digits = re.sub(r'\D', '', mj_clean.split("@")[0])
        if mj_clean in bot_jids or (mj_digits and mj_digits in bot_digits):
            return True

    # 2. Cek tag '@<nomor_atau_lid>' di dalam caption/teks pesan (format standar WhatsApp/Green API)
    text = (caption or "").strip()
    if text:
        for tagged_num in re.findall(r'@(\+?\d{7,20})\b', text):
            clean_num = re.sub(r'\D', '', tagged_num)
            if clean_num in bot_digits:
                return True

        # 3. Cek nama mention kustom dari .env (opsional, misal BOT_MENTION_NAMES="Bot Team Website")
        text_lower = text.lower()
        for alias in BOT_MENTION_NAMES_ENV:
            if f"@{alias}" in text_lower:
                return True

    return False

def strip_bot_mentions(text, payload=None):
    """Menghapus tag/mention kontak bot (@nomor/@lid/@alias) dari teks/caption agar parsing perintah tetap bersih."""
    if not text:
        return ""
    cleaned = text
    _, bot_digits = get_bot_whatsapp_identifiers(payload)
    for d in sorted(bot_digits, key=len, reverse=True):
        cleaned = re.sub(rf'@\+?{re.escape(d)}\b', '', cleaned)
    for alias in sorted(BOT_MENTION_NAMES_ENV, key=len, reverse=True):
        cleaned = re.sub(rf'@{re.escape(alias)}\b', '', cleaned, flags=re.IGNORECASE)
    return re.sub(r'\s+', ' ', cleaned).strip()

def normalize_watch_model_title(title):
    """
    Menormalkan judul model jam tangan untuk perbandingan kesamaan model (tie-breaker):
    - Menghapus tahun rilis dalam kurung seperti (2018), [2013], (2025), dsb.
    - Menghapus karakter non-alphanumeric selain spasi.
    - Mengubah ke huruf kapital dan memangkas spasi berlebih.
    Contoh: 'YACHT-MASTER II 44MM TWOTONE ROSEGOLD (2018)' -> 'YACHT MASTER II 44MM TWOTONE ROSEGOLD'
    """
    if not title:
        return ""
    clean = re.sub(r'[\(\[\{]\s*\d{4}\s*[\)\]\}]', '', title)
    clean = re.sub(r'[^A-Za-z0-9]+', ' ', clean).strip().upper()
    return clean

def is_known_action_command(text):
    """
    Mengecek apakah teks merupakan perintah aksi (sold, hold, reprice, takedown, repost, abaikan/batal).
    Jika True, pesan gambar tidak akan diarahkan ke identifikasi foto biasa melainkan ke handler aksi masing-masing.
    """
    if not text:
        return False
    t = text.strip()
    if is_cancellation_chat(t):
        return True
    if t.lower() in ["sold", "laku", "on hold", "onhold", "hold", "takedown"]:
        return True
    if re.match(r'^(REPRICE|HARGA\s+BARU|HARGA_BARU)(?:\s*/\s*|\s+)(.+)$', t, re.IGNORECASE):
        return True
    if parse_reprice_chat(t):
        return True
    if parse_takedown_chat(t):
        return True
    if parse_repost_chat(t):
        return True
    return False

def is_identification_request(text):
    """
    Mengecek apakah caption pesan memuat keyword 'identifikasi' atau 'identify'
    untuk memicu fitur Identifikasi Jam Tangan Visual IDWX multimodal Gemini Vision.
    Format yang didukung: 'identifikasi', 'identifikasi [keterangan]', 'tolong identifikasi', 'identify', dsb.
    """
    if not text:
        return False
    return bool(re.search(r'\b(identifikasi|identify)\b', text.strip(), re.IGNORECASE))

def format_watch_identification_message(title, sku, formatted_price, sheet_info, location=None, form_content="", owner=None, sales=None):
    """
    Memformat pesan identifikasi jam tangan IDWX dengan opsi Aksi Cepat (termasuk opsi 'batal').
    Mendukung status lokasi dinamis (misal: 'ada di shopify' atau 'Ready in Bali').
    Menyertakan baris '*Owner:* [owner]' jika ada (tab ALL STOCK atau PHOTO STUDIO),
    serta baris '*Sales:* [sales]' jika ada (khusus tab PHOTO STUDIO),
    dan isi formulir konsinyasi (Kolom D) jika dari tab PHOTO STUDIO / PHOTO OWNER.
    """
    if location and location not in ["Ready di Toko", "ada di shopify"]:
        if "DRAFT" in str(location).upper() or "KOSONG" in str(location).upper():
            status_str = f"NON-AKTIF ({location})"
        else:
            status_str = f"AKTIF ({location})"
    else:
        status_str = "AKTIF (ada di shopify)"

    msg = (
        f"⌚ *IDENTIFIKASI JAM TANGAN IDWX*\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📌 *Merek & Seri:* {title}\n"
        f"🔢 *Kode / SKU:* {sku}\n"
        f"💰 *Harga Saat Ini:* {formatted_price}\n"
        f"📦 *Status:* {status_str}\n"
        f"📊 *Spreadsheet:* {sheet_info}\n"
    )
    if owner and str(owner).strip():
        msg += f"*Owner:* {str(owner).strip()}\n"
    if sales and str(sales).strip():
        msg += f"*Sales:* {str(sales).strip()}\n"

    if form_content and form_content.strip():
        msg += f"\n{form_content.strip()}\n"

    msg += (
        f"\n👉 *Aksi Cepat (Balas pesan ini):*\n"
        f"• Ketik *sold* untuk menandai laku\n"
        f"• Ketik *takedown* untuk takedown barang\n"
        f"• Ketik *on hold* untuk simpan/hold\n"
        f"• Ketik *reprice / harga baru [harga]* untuk ubah harga\n"
        f"• Ketik *batal* jika tidak ada tindakan\n"
        f"Note: [harga] di-isi dengan, contoh: 20jt atau bisa juga 20,000,000."
    )
    return msg

# ==============================================================================
# BASIS PENGETAHUAN SILUET, BENTUK CASE, BEZEL & CIRI KHAS MODEL JAM IDWX
# ==============================================================================
WATCH_SILHOUETTES_AND_SHAPES_KNOWLEDGE = (
    "IDWX LUXURY WATCH SILHOUETTES, CASE SHAPES, AND MODEL IDENTIFICATION GUIDE:\n"
    "When analyzing the watch image, identify the case shape and match distinctive visual signatures, bezel architectures, crowns, and dial layouts across all brands available at IDWX:\n\n"
    "1. ROUND (BULAT):\n"
    "   • Rolex Submariner / Submariner Date: Round Oyster case, knurled 60-min unidirectional Cerachrom/aluminum diver bezel with triangle luminescent pip at 12, Mercedes hands, date Cyclops at 3 (or No-Date at 3), Oyster bracelet.\n"
    "   • Rolex GMT-Master II: Round Oyster case, 24-hr bidirectional Cerachrom bezel (two-tone: 'Pepsi' blue/red, 'Batman' black/blue, 'Rootbeer' brown/black, 'Sprite' green/black with crown at 9 o'clock / Destro, or black), dedicated 24-hour arrow GMT hand.\n"
    "   • Rolex Cosmograph Daytona: Round Oyster case, fixed Cerachrom/steel bezel with engraved tachymetric scale, 3 chronograph subdials at 3, 6, 9 o'clock, screw-down pushers at 2 and 4 o'clock.\n"
    "   • Rolex Datejust (31, 36, 41mm): Round Oyster case, signature fluted or smooth/domed bezel, date aperture at 3 o'clock magnified by 2.5x Cyclops lens, baton or Roman hour markers (e.g. Wimbledon slate dial with green Roman numerals), Jubilee or Oyster bracelet.\n"
    "   • Rolex Day-Date (36, 40mm): Round Oyster case, fluted or smooth bezel, full day of the week spelled out in an arc window at 12 o'clock, date at 3 o'clock, President bracelet.\n"
    "   • Rolex Oyster Perpetual (28, 31, 34, 36, 41mm): Pure minimalist round Oyster case, smooth domed bezel, time-only dial (no date, no subdials), vibrant lacquer or sunray dials (Celebration balloon dial, Tiffany turquoise blue, green, coral red, yellow, silver, black).\n"
    "   • Rolex Air-King (40mm): Round Oyster case, smooth bezel, aeronautical dial featuring minute numerals (05, 10, 20, 25, 35, 40, 50, 55) alongside prominent 3, 6, 9 hour markers, bright green seconds hand, green 'ROLEX' text and yellow crown logo.\n"
    "   • Rolex Yacht-Master (37, 40, 42mm): Round Oyster case, bidirectional rotatable bezel with raised/embossed polished numerals on sandblasted/matte background (Cerachrom or platinum/gold).\n"
    "   • Rolex Yacht-Master II (44mm): Bold 44mm round Oyster case, blue ceramic Ring Command bidirectional bezel with bold embossed 'YACHT-MASTER II', 10-minute regatta countdown dial arc, small seconds subdial at 6 o'clock.\n"
    "   • Rolex Sea-Dweller (43mm) & Deepsea (44mm): Substantial round Oyster case, automatic flush helium escape valve at 9 o'clock on left case flank. Deepsea features 'Ring Lock System' engraved inner bezel ring.\n"
    "   • Rolex Milgauss (40mm): Round Oyster case, smooth bezel, signature orange lightning-bolt sweep seconds hand, green-tinted sapphire crystal (Glace Verte / GV).\n"
    "   • Rolex Sky-Dweller (42mm): Round Oyster case, fluted Ring Command bezel, off-center 24-hour rotary disc, 12 discrete rectangular month apertures above the hour markers (red indicator for current month).\n"
    "   • Rolex Explorer I / II: Explorer I has round case, smooth bezel, clean 3-6-9 Arabic dial; Explorer II has fixed brushed steel 24-hr bezel and bold orange 24-hr arrow hand.\n"
    "   • Tudor Black Bay (BB58 39mm, BB41, BB Chrono, BB GMT): Vintage-inspired round dive case with oversized crown without crown guards, signature angular 'Snowflake' hands, 60-min rotating dive bezel.\n"
    "   • Tudor Pelagos (42mm, 39mm, FXD): Matte titanium round dive case, square geometric hour markers, Snowflake hands, flush helium escape valve at 9 o'clock (Pelagos LHD has crown on left at 9 o'clock).\n"
    "   • Tudor Royal: Integrated round case with 5-link bracelet, distinctive notched/grooved alternating fluted bezel.\n"
    "   • Omega Speedmaster Professional: Round case with asymmetrical right-flank crown guards, twisted faceted lyre lugs, fixed black tachymeter bezel ('Dot Over Ninety'), 3 chronograph subdials at 3, 6, 9 o'clock.\n"
    "   • Omega Seamaster Diver 300M: Round case with 12-facet scalloped diving bezel, laser-engraved horizontal wave pattern dial, skeleton sword hands, conical helium escape valve at 10 o'clock.\n"
    "   • Omega Seamaster Aqua Terra 150M: Round sports-dress case, horizontal 'teak deck' stripes on dial, arrow minute hand, date at 6 o'clock.\n"
    "   • Omega Constellation: Round case with 4 signature claws ('griffes') gripping bezel at 3 and 9 o'clock, engraved Roman numerals on bezel, applied star at 6 o'clock.\n"
    "   • Breitling Navitimer: Round case with bidirectional circular slide rule flight computer serrated bezel, 3 chronograph subdials, winged Breitling or cursive 'B' logo.\n"
    "   • Breitling Chronomat: Round case with 4 raised rider tabs at 12, 3, 6, 9 o'clock on rotating bezel, onion winding crown, bullet-link 'Rouleaux' bracelet.\n"
    "   • Breitling Superocean Heritage: Clean vintage round dive case without crown guards, high-tech ceramic bezel, mesh Milanese steel bracelet.\n"
    "   • TAG Heuer Carrera: Round case with distinctive sharp, faceted geometric lugs, slim bezel or fixed tachymeter scale, clean legible layout.\n"
    "   • TAG Heuer Aquaracer: Round dive watch with signature 12-sided dodecagonal rotating bezel featuring 6 raised rider studs, horizontal textured dial.\n"
    "   • TAG Heuer Formula 1: Sporty round case with notched gear-edge bezel, bold Arabic numeral 12.\n"
    "   • IWC Portugieser: Clean round case with ultra-thin polished bezel maximizing dial opening, feuille (leaf) hands, applied Arabic numerals; vertical subdials at 12 and 6 (Chrono) or horizontal subdials at 3 and 9 (7-Days).\n"
    "   • IWC Pilot's Watch / Big Pilot: Tool round case, matte dial, signature luminescent white triangle flanked by two dots at 12 o'clock, large conical fluted onion crown.\n"
    "   • Zenith Chronomaster (Original / Sport): Round case with signature tri-color overlapping subdials (light grey at 9, dark anthracite at 6, blue at 3).\n"
    "   • Blancpain Fifty Fathoms: Round dive case with domed curved sapphire-crystal unidirectional rotating bezel, large luminous markers.\n"
    "   • Chopard Happy Sport: Round case with free-floating dancing diamonds floating freely between two sapphire crystals above dial.\n"
    "   • Cartier Ballon Bleu: Smooth pebble-like round case with convex curves, signature 3 o'clock arch enclosing the fluted sapphire cabochon crown inside the case perimeter.\n"
    "   • Cartier Pasha: Round case with screw-down crown cap chained to case by a link, Vendôme lugs, inner square railway track on circular dial.\n"
    "   • Patek Philippe Calatrava: Timeless round dress case, pure minimalist dial, flat polished bezel or Clous de Paris hobnail bezel.\n"
    "   • Venezianico Nereide / Redentore: Round Italian watch with cross emblem; Nereide features dive bezel (tungsten/ceramic), Redentore features minimalist dress dial.\n\n"
    "2. SQUARE (KOTAK / SEGI EMPAT):\n"
    "   • Cartier Santos (Santos de Cartier / Santos-Dumont): Square case with softly rounded corners, square bezel fixed with 8 functional visible screws, silvered opaline dial with black Roman numerals, inner railway minute track, blued sword hands, 7-sided crown with sapphire/spinel cabochon.\n"
    "   • Cartier Panthère: Feminine square case with rounded corners, bezel secured by 8 tiny rivets, ultra-flexible 5-row brick-link bracelet, blue cabochon crown.\n"
    "   • TAG Heuer Monaco: Iconic square chronograph case, circular dial opening inside square case, horizontal baton hour markers, contrasting square subdials at 3 and 9 o'clock.\n"
    "   • Bell & Ross BR 01 / BR 03 (46mm / 42mm / 41mm): Iconic 'circle in a square' cockpit instrument design, sharp square case secured by 4 functional corner screws, large 12-3-6-9 numerals.\n"
    "   • Bell & Ross BR 05 (40mm): Integrated luxury sports watch, softened rounded-square case and bezel secured by 4 corner screws.\n"
    "   • Hublot Square Bang Unico: Bold square case with sandwich construction, 6 visible H-shaped titanium screws on square bezel, skeletonized dial.\n"
    "   • Franck Muller Master Square: Square case with radiating exploded Roman numerals and sunburst guilloché.\n\n"
    "3. RECTANGULAR (PERSEGI PANJANG):\n"
    "   • Cartier Tank (Must / Solo / Louis Cartier): Classic rectangular case with two parallel vertical side brancards (shafts) extending into lugs, flat bezel, Roman numerals, sapphire cabochon crown.\n"
    "   • Cartier Tank Française: Rectangular/square case with curved profile and integrated curved chain-link tank-tread bracelet.\n"
    "   • Cartier Tank Américaine: Slender, elongated curved rectangular case wrapping smoothly around the wrist.\n"
    "   • Cartier Tank Basculante: Rectangular case inside a reversible swiveling frame, winding crown uniquely at 12 o'clock.\n"
    "   • Jaeger-LeCoultre Reverso (Classic / Tribute / Duoface): Art Deco rectangular swiveling case that flips over 180 degrees, signature triple horizontal grooves (gadroons) across top and bottom of case.\n\n"
    "4. OCTAGONAL & GEOMETRIC / INTEGRATED SPORT (SEGI DELAPAN):\n"
    "   • Audemars Piguet Royal Oak: Iconic octagonal bezel secured by 8 functional hexagonal white gold screws, Guilloché Tapisserie waffle pattern dial, integrated tapering bracelet.\n"
    "   • Audemars Piguet Royal Oak Offshore (ROO): Muscular oversized (42-44mm) octagonal case, thicker profile, visible rubber/ceramic crown & pushers, Méga Tapisserie large waffle dial, inner tachymeter.\n"
    "   • Audemars Piguet Code 11.59: Layered design: round ultra-thin bezel & caseback sandwiching an octagonal middle case body, hollow open-worked skeleton lugs.\n"
    "   • Patek Philippe Nautilus: Porthole-inspired rounded octagonal bezel with 2 lateral hinge ears at 3 and 9 o'clock, horizontal embossed grooves across dial, integrated bracelet.\n"
    "   • Patek Philippe Aquanaut: Modern rounded octagonal bezel WITHOUT lateral hinge ears, embossed geosphere checkerboard waffle dial, composite tropical rubber strap or steel bracelet.\n"
    "   • Bvlgari Octo Finissimo / Octo Roma: Architectural ultra-thin stepped octagonal case with 110 geometric facets inside a round bezel opening, matte finish.\n"
    "   • Girard-Perregaux Laureato: Signature octagonal bezel resting on a circular plinth ring on an integrated tonneau/cushion mid-case, Clous de Paris hobnail dial pattern.\n"
    "   • Chopard Alpine Eagle: Contemporary integrated sports watch with round bezel secured by 8 visible screws paired at 12, 3, 6, 9 o'clock, textured brass dial mimicking an eagle's iris.\n"
    "   • Vacheron Constantin Overseas: Integrated sports case with distinctive bezel inspired by the Maltese Cross featuring 6 notches/prongs, integrated bracelet with half-Maltese cross links.\n\n"
    "5. TONNEAU / BARREL-SHAPED (BENTUK TONG / MELENGKUNG ERGONOMIS):\n"
    "   • Franck Muller Vanguard: Curved 3D tonneau/barrel case with sandwich side inserts, integrated strap seamlessly blending without standard lugs, dynamic exploded applique Arabic numerals.\n"
    "   • Franck Muller Cintrée Curvex: Classic curved ergonomic tonneau case curving dramatically on 3 axes (12 to 6 and 9 to 3), exploded sunburst guilloché dial with sweeping Arabic numerals.\n"
    "   • Richard Mille (RM 011, 029, 030, 035, 055, 67, 72): Tripartite curved tonneau case held by grade-5 titanium spline screws through bezel, transparent skeletonized movement visible through sapphire crystal.\n"
    "   • Hublot Spirit of Big Bang: Tonneau/barrel case with Big Bang DNA: 6 H-screws on curved bezel, sandwich composite resin flanks, skeletonized chronograph dial.\n\n"
    "6. CUSHION (BENTUK BANTAL / PERSEGI DENGAN SUDUT BULAT):\n"
    "   • Panerai Luminor / Luminor Marina: Bold cushion-shaped case with patented semi-circular crown-protecting lever bridge on right flank (or left for Destro), sandwich dial with cutout numerals 12, 3, 6, 9, small seconds at 9.\n"
    "   • Panerai Submersible: Heavy cushion case with crown-protecting lever bridge PLUS rotating diver bezel with raised circular stud markers at 15, 30, 45.\n"
    "   • Panerai Radiomir / Radiomir 1940: Vintage cushion case WITHOUT crown-protecting lever bridge, wire loop lugs or welded tapered lugs, large conical/onion screw crown (e.g. PAM 339 Composite 8 Giorni, PAM 384 Ceramic, PAM 505).\n"
    "   • Vacheron Constantin Historiques American 1921: Cushion case with dial rotated 45 degrees clockwise and winding crown uniquely located at the top-right 1:30 corner.\n"
    "   • Cartier Drive de Cartier / Tortue: Soft curved cushion or tortoise-shell case, broad polished flanks, Roman numerals.\n\n"
    "7. ASYMMETRICAL & AVANT-GARDE (ASIMETRIS / UNIK):\n"
    "   • Cartier Crash: Distorted, melted asymmetrical surrealist case.\n"
    "   • A. Lange & Söhne Lange 1: Round case with asymmetrical off-center dial: main hour/minute subdial at 9 o'clock, patented Outsize Date double window at 1 o'clock, power reserve indicator at 3 o'clock, small seconds at 5 o'clock.\n"
    "   • Hautlence: Avant-garde rectangular / TV-screen mechanical jumping hour architectures."
)

# ==============================================================================
# BASIS PENGETAHUAN BENTUK DIAL, TEKSTUR, POLA & CIRI KHAS TATA LETAK DIAL IDWX
# ==============================================================================
DIAL_SHAPES_AND_PATTERNS_KNOWLEDGE = (
    "IDWX WATCH DIAL SHAPES, TEXTURES, AND LAYOUT SIGNATURES GUIDE:\n"
    "Carefully inspect the dial opening shape, dial surface pattern/texture, indices/numerals, and subdial arrangement:\n\n"
    "1. DIAL GEOMETRIC SHAPE (BENTUK BUKAAN DIAL):\n"
    "   • Round (Bulat): Circular dial opening (Standard on Rolex, Omega, Breitling, IWC, Patek Calatrava; also circular opening inside square cases like TAG Heuer Monaco and Bell & Ross BR 03, and inside cushion cases like Panerai Luminor/Radiomir).\n"
    "   • Square (Kotak): Square dial following case shape (Cartier Santos, Cartier Panthère, Hublot Square Bang, Franck Muller Master Square).\n"
    "   • Rectangular (Persegi Panjang): Rectangular dial opening (Cartier Tank Solo/Must/Française, Jaeger-LeCoultre Reverso).\n"
    "   • Tonneau (Bentuk Tong): Ergonomic barrel-shaped curved dial opening (Franck Muller Vanguard, FM Cintrée Curvex, Richard Mille RM series, Hublot Spirit of Big Bang).\n"
    "   • Oval / Elliptical (Oval / Elips): Patek Philippe Golden Ellipse, Cartier Baignoire.\n"
    "   • Asymmetrical (Asimetris / Unik): Warped melting dial (Cartier Crash), off-center circular time dials (A. Lange & Söhne Lange 1).\n\n"
    "2. DIAL TEXTURES, PATTERNS & FINISHES (TEKSTUR DAN POLA PERMUKAAN DIAL):\n"
    "   • Tapisserie / Waffle: Audemars Piguet signature guilloché square grid ('Petite Tapisserie' / 'Grande Tapisserie' on Royal Oak; 'Méga Tapisserie' large chunky squares on Royal Oak Offshore).\n"
    "   • Horizontal Ribbed / Embossed Grooves: Patek Philippe Nautilus (horizontal raised grooved channels across the dial).\n"
    "   • Embossed Geosphere / Checkerboard Grid: Patek Philippe Aquanaut (embossed curved grid pattern resembling globe longitude/latitude lines).\n"
    "   • Wave Pattern (Laser-Engraved): Omega Seamaster Diver 300M (distinctive horizontal laser-cut ocean wave pattern).\n"
    "   • Teak Deck Stripes: Omega Seamaster Aqua Terra (horizontal engraved planks resembling the wooden deck of a luxury yacht).\n"
    "   • Eagle Iris Texture: Chopard Alpine Eagle (sunburst swirling radial texture mimicking the iris of an eagle).\n"
    "   • Clous de Paris (Hobnail): Small raised pyramid points (Patek Philippe Calatrava, Girard-Perregaux Laureato dial).\n"
    "   • Sandwich Dial Architecture: Panerai Luminor & Radiomir (two-layer dial where the top plate has cutout stenciled numerals/markers showing the luminous bottom plate, cutout 12-3-6-9 or 12-6).\n"
    "   • Skeletonized / Openworked: Fully visible gear trains, balance wheel, or column wheel (Hublot Big Bang Unico / MECA-10, Richard Mille RM, AP Royal Oak Double Balance, Cartier Santos Skeleton).\n"
    "   • Sunburst / Sunray: Radial brushed light-reflecting metallic dial (Rolex Datejust, Submariner Bluesy, Yacht-Master rhodium/slate, Panerai Blu Mare/Sole Blu).\n"
    "   • Lacquer / Glossy Enamel: Uniform rich opaque color (Rolex Oyster Perpetual Celebration balloons, Tiffany turquoise blue, coral red, green, yellow; Cartier Tank Must black/red/green lacquer).\n"
    "   • Ombré / Vignette: Smoked gradient darkening from center to outer edges (Rolex Datejust Green/Slate Ombré, Rolex Day-Date).\n"
    "   • Meteorite Dial: Distinctive Widmanstätten cross-hatch crystalline iron pattern (Rolex Daytona, GMT-Master II Pepsi Meteorite, Day-Date, Omega Speedmaster).\n\n"
    "3. DIAL LAYOUT, NUMERALS & SUBDIAL CONFIGURATIONS (TATA LETAK & PENANDA JAM):\n"
    "   • Wimbledon Dial: Slate grey sunray dial with forest green Roman numerals outlined in black, single baton marker at 9 o'clock, date at 3 (Rolex Datejust).\n"
    "   • California Dial: Vintage Panerai / Rolex layout featuring Roman numerals on top half (I, II, X, XI) and Arabic numerals on bottom half (4, 5, 7, 8).\n"
    "   • Aeronautical 5-Minute + 3-6-9: Rolex Air-King (prominent Arabic minute numerals 05, 10, 20, 25, 35, 40, 50, 55 alongside large applied 3, 6, 9 hour markers, green sweep second hand, yellow Rolex coronet).\n"
    "   • Tri-Compax (3, 6, 9 Subdials): Rolex Cosmograph Daytona, Omega Speedmaster Professional, Breitling Navitimer.\n"
    "   • Tri-Color Overlapping Subdials: Zenith Chronomaster (subdial at 9 light grey, at 6 dark anthracite grey, at 3 deep blue).\n"
    "   • Bi-Compax (Horizontal 3 & 9 Subdials): IWC Portugieser Automatic 7-Days, TAG Heuer Monaco, Tudor Black Bay Chrono, Panerai Chrono.\n"
    "   • Vertical Subdials (12 & 6 Subdials): IWC Portugieser Chronograph, Breitling Chronomat B01, Tudor Chronograph.\n"
    "   • Small Seconds at 9 o'clock: Signature Panerai Luminor Marina layout (small seconds subdial at 9 o'clock, date at 3 o'clock).\n"
    "   • Clean Two-Hand Time-Only with OP Logo: Panerai Luminor Base Logo (only hour & minute hands, printed OP logo at 6 o'clock, no subdial, no date).\n"
    "   • Off-Center Asymmetrical Layout: A. Lange & Söhne Lange 1 (hours/minutes at 9, patented Outsize Date window at 1, AUF/AB power reserve at 3, small seconds at 5).\n"
    "   • 24-Hour Off-Center Rotary Ring & Month Windows: Rolex Sky-Dweller (off-center 24-hour disc, 12 rectangular apertures above hour batons showing month in red).\n"
    "   • Horseshoe Regatta Countdown Arc: Rolex Yacht-Master II (10-minute countdown arc in upper center dial).\n"
    "   • Full Day Arc at 12 o'clock: Rolex Day-Date (curved aperture at 12 o'clock spelling full day of the week).\n"
    "   • Railway Track (Chemin de fer): Minute scale resembling train tracks running around the inner or outer perimeter (Cartier Tank, Santos, Ballon Bleu, Patek Calatrava, IWC Portugieser).\n"
    "   • Exploded Curving Numerals: Franck Muller Vanguard & Cintrée Curvex (large stylized sweeping Arabic numerals radiating outward).\n"
    "   • Floating Diamonds: Chopard Happy Sport (loose brilliant-cut diamonds gliding freely over the dial between two sapphire crystals)."
)

# ==============================================================================
# BASIS PENGETAHUAN SPESIFIK MODEL IWC PILOT DI IDWX (SHAPE, BENTUK DIAL & WARNA)
# ==============================================================================
IWC_PILOT_MODELS_KNOWLEDGE = (
    "IDWX IWC PILOT'S WATCH COLLECTION — DETAILED CASE SHAPE, DIAL SHAPE/LAYOUT & COLORWAY GUIDE:\n"
    "All IWC Pilot watches share a ROUND case and ROUND cockpit instrument dial with the signature luminous triangle flanked by two dots at 12 o'clock and bold Arabic numerals. Use the exact crown, pusher, subdial, material, and colorway cues below to distinguish every IDWX IWC Pilot model:\n\n"
    "1. BIG PILOT'S WATCH 46MM (7 DAYS POWER RESERVE) — Ref. IW500201, IW500401, IW501001, IW501002, IW501007, IW501015, IW502001, IW502003:\n"
    "   • Case Shape & Crown: Oversized 46.2mm ROUND case with unmistakable giant conical/diamond-shaped fluted onion crown at 3 o'clock (Steel, Titanium for Safari, or Matte Black Ceramic for TOP GUN / Rodeo Drive).\n"
    "   • Dial Shape & Layout: ROUND dial featuring a large circular 7-DAYS POWER RESERVE subdial at 3 o'clock (with red warning zone at day 1) and rectangular date aperture at 6 o'clock; bold propeller/lozenge hands.\n"
    "   • Colors: Matte Black dial (IW500201 / IW500401 / IW501001 / TOP GUN Ceramic IW502001), Midnight Blue sunburst ('Le Petit Prince' IW501002 & 'Rodeo Drive' Black Ceramic IW502003), Racing Green sunburst (IW501015), Olive/Matte Black with vintage beige lume ('Safari' Tribute to 5002 IW501007).\n\n"
    "2. BIG PILOT'S WATCH 43MM (TIME-ONLY) — Ref. IW329306:\n"
    "   • Case Shape & Crown: 43mm ROUND brushed steel case with signature oversized conical diamond crown at 3 o'clock.\n"
    "   • Dial Shape & Layout: Clean ROUND time-only dial — NO power reserve subdial at 3 o'clock and NO date window at 6 o'clock (key visual difference vs Big Pilot 46mm).\n"
    "   • Colors: Racing Green sunburst dial (IW329306), plus Blue or Matte Black variants.\n\n"
    "3. BIG PILOT'S WATCH PERPETUAL CALENDAR TOP GUN — Ref. IW503008 (Lake Tahoe), IW502902 (Black Ceramic):\n"
    "   • Case Shape & Crown: Massive 46.5mm ROUND high-tech Ceramic case with giant conical diamond crown.\n"
    "   • Dial Shape & Layout: ROUND 4-subdial Perpetual Calendar layout: Double Moonphase with aircraft silhouettes at 12 o'clock, Date + 7-Days Power Reserve at 3, Month at 6, Day + Small Seconds at 9, plus 4-digit Year window between 7 and 8 o'clock.\n"
    "   • Colors: 'Lake Tahoe' WHITE Ceramic case + pitch-black dial + white rubber strap (IW503008); Matte BLACK Ceramic case + black dial with red accents (IW502902).\n\n"
    "4. PILOT'S WATCH CHRONOGRAPH CLASSIC (39mm / 41mm / 42mm / 43mm) — Ref. IW370603, IW371701, IW377709, IW377710, IW378001, IW378002, IW378004, IW378005, IW388101, IW388102, IW388103, IW388109:\n"
    "   • Case Shape & Pushers: ROUND case (39mm Flieger, 41mm, 42mm, or 43mm) in Steel or Bronze (IW388109) with straight screw-down crown and two cylindrical pump pushers at 2 & 4 o'clock.\n"
    "   • Dial Shape & Layout: ROUND 12-6-9 Tri-Compax chronograph dial with Day-Date double window at 3 o'clock; red small seconds hand at 6 o'clock (in-house Cal. 69385: IW3881xx / IW3780xx) or at 9 o'clock (older IW3706/3717/3777).\n"
    "   • Colors: Matte Black dial (IW370603, IW371701, IW377709/10, IW378001/02), Deep Blue sunburst dial (IW388101/02, IW378004, Bronze case + Blue dial IW388109), Racing Green sunburst dial (IW388103, IW378005).\n\n"
    "5. PILOT'S WATCH CHRONOGRAPH TOP GUN (CERAMIC & SQUADRON EDITIONS) — Ref. IW389001, IW389002, IW389101, IW389105, IW389106, IW389107, IW389108, IW389401, IW389402, IW388003:\n"
    "   • Case Shape & Material: ROUND Matte Ceramic case (41mm IW3894xx or 44.5mm IW3890xx / IW3891xx) with titanium/Ceratanium pushers & crown.\n"
    "   • Dial Shape & Layout: ROUND cockpit chronograph dial with 12-6-9 subdials + Day-Date at 3 (or 12-6 Bi-Compax Flyback + Date on IW389001/IW389002); red small seconds hand or red jet counterweight. Squadron editions have patch insignia at 6 o'clock: 'Royal Maces' yellow/gold mace emblem (IW389107), 'Tophatters' red/black top-hat emblem (IW389108).\n"
    "   • Signature Ceramic & Dial Colorways:\n"
    "     - Classic TOP GUN: Matte BLACK Ceramic case + Matte Black dial + red accents (IW389001, IW389101, IW389401, Boutique IW388003).\n"
    "     - 'Lake Tahoe': WHITE Ceramic case + pitch-black dial + white rubber strap (IW389105).\n"
    "     - 'Woodland': DARK FOREST GREEN Ceramic case + dark green dial + matte black Ceratanium pushers & green strap (IW389106).\n"
    "     - 'Mojave Desert': SAND / BEIGE Ceramic case + dark brown dial with sand/khaki numerals & beige strap (IW389402).\n"
    "     - 'Miramar': METALLIC GREY Ceramic case + anthracite dial with inner red hour circle & outer minutes ring (IW389002).\n\n"
    "6. PILOT'S WATCH CHRONOGRAPH SPITFIRE & DOUBLE CHRONOGRAPH (RATTRAPANTE) — Ref. IW387902, IW387903, IW371704, IW377719, IW371333:\n"
    "   • Case Shape & Pushers: ROUND vintage case (41mm–43mm) in Warm Patina BRONZE (IW387902) or Brushed Steel. Spitfire Double Chronograph Rattrapante (IW371333) uniquely has a THIRD split-seconds pusher at 10 o'clock and twin central chrono hands.\n"
    "   • Dial Shape & Layout: ROUND 12-6-9 chronograph dial with Day-Date at 3, vintage cream/faux-patina luminous markers, gold-plated hands on bronze model.\n"
    "   • Colors: OLIVE GREEN dial + Bronze case (IW387902), Matte Black dial + Steel (IW387903, IW371704, Double Chrono IW371333), Slate/Ardoise Grey sunburst dial (IW377719).\n\n"
    "7. PILOT'S WATCH CHRONOGRAPH 'LE PETIT PRINCE' & 'ANTOINE DE SAINT-EXUPÉRY' — Ref. IW377714, IW377713, IW387806:\n"
    "   • Case Shape: ROUND 43mm Steel (or 18k Rose Gold IW387806) chronograph case.\n"
    "   • Dial Shape & Layout: ROUND 12-6-9 subdials with Day-Date at 3 (or 12-6 Flyback IW387806), luminous applied markers.\n"
    "   • Colors: MIDNIGHT BLUE sunburst dial + brown calfskin strap ('Le Petit Prince' IW377714); TOBACCO BROWN sunburst dial ('Antoine de Saint-Exupéry' IW377713, IW387806).\n\n"
    "8. PILOT'S WATCH CHRONOGRAPH 41 & PERFORMANCE CHRONOGRAPH 41 'MERCEDES-AMG / PETRONAS F1 TEAM' — Ref. IW388108, IW388305, IW388306:\n"
    "   • Case Shape & Bezel: ROUND 41mm Matte Grade 5 Titanium (IW388108, IW388305) or Matte Black Ceratanium (IW388306). Performance Chronograph (IW388305/388306) uniquely features a FIXED BLACK CERAMIC TACHYMETER BEZEL around the dial.\n"
    "   • Dial Shape & Layout: ROUND 12-6-9 chronograph subdials + Day-Date at 3; glossy black lacquer dial with recessed subdials on Performance Chrono.\n"
    "   • Colors: Matte/Glossy BLACK dial with iconic PETRONAS TEAL / MINT GREEN printed numerals, hands & teal rubber strap (IW388108, Ceratanium IW388306); or Black dial with white/red accents + Titanium case/bracelet (AMG IW388305).\n\n"
    "9. PILOT'S WATCH MARK XX (40mm) — Ref. IW328202, IW328203, IW328205, IW328210:\n"
    "   • Case Shape: Clean 40mm ROUND slim bezel case in Brushed Steel or Matte Titanium (IW328210 Petronas F1).\n"
    "   • Dial Shape & Layout: Clean ROUND 3-hand + Date window at 3 o'clock (crisp white date disc on steel editions; black date disc with teal numerals on Petronas), elongated cardinal markers at 12-3-6-9, rhodium-plated or black sword hands, NO subdials.\n"
    "   • Colors: Deep BLUE sunburst (IW328203), Matte BLACK (IW328202), Racing GREEN sunburst (IW328205), Matte BLACK dial with PETRONAS TEAL/MINT GREEN numerals & teal rubber strap ('Mercedes-AMG Petronas F1 Team' IW328210).\n\n"
    "10. PILOT'S WATCH MARK XVIII (40mm / 41mm) — Ref. IW327011, IW327006, IW327007, IW327012, IW324801, IW358305:\n"
    "   • Case Shape: Classic 40mm ROUND case (39mm Ceratanium for Hodinkee IW324801; 41mm Black Ceramic for TOP GUN SFTI IW358305; Titanium for Heritage IW327006).\n"
    "   • Dial Shape & Layout: Clean ROUND 3-hand + Date at 3 o'clock (Day-Date at 3 on Hodinkee IW324801); Tribute to Mark XI (IW327007) has rectangular vintage yellow/cream cardinal markers & flat-tip hour hand.\n"
    "   • Colors: Matte BLACK dial (IW327011, Hodinkee IW324801, TOP GUN SFTI IW358305 with red jet-shaped seconds tip), Matte BLACK dial with beige vintage numerals & blued hands ('Heritage' Titanium IW327006), SILVER-PLATED dial (IW327012).\n\n"
    "11. PILOT'S WATCH AUTOMATIC SPITFIRE (39mm), AUTOMATIC TOP GUN (41mm) & AUTOMATIC 36 (36mm) — Ref. IW326801, IW326802, IW326803, IW326901, IW324008:\n"
    "   • Case Shape: Compact ROUND 39mm (Bronze IW326802 or Steel IW326801/03), 41mm Black Ceramic (TOP GUN IW326901), or 36mm Steel (Automatic 36 IW324008).\n"
    "   • Dial Shape & Layout: Clean ROUND 3-hand + Date at 3; Spitfire carries red 'SPITFIRE' script above 6 & vintage cream lume; Automatic 36 has recessed concentric inner dial ring.\n"
    "   • Colors: OLIVE GREEN dial + Bronze case (IW326802), Matte BLACK dial (IW326801/03, TOP GUN Ceramic IW326901), BLUE sunburst dial (Automatic 36 IW324008).\n\n"
    "12. PILOT'S WATCH WORLDTIMER (45mm) & SPITFIRE UTC (39mm) — Ref. IW326201, IW325101:\n"
    "   • Case Shape: ROUND Stainless Steel case (45mm Worldtimer IW326201; 39mm Spitfire UTC IW325101).\n"
    "   • Dial Shape & Layout: ROUND travel dial — Worldtimer has an outer 24-city world time ring + inner black/white 24-hour day/night ring + triple-date arc at 3; Spitfire UTC has an arched curved 24-hour UTC window at 12 o'clock + date at 3.\n"
    "   • Colors: Matte BLACK dial with white/red city & day-night indicators."
)

def sanitize_error_message(err):
    """Meredaksi API key, token webhook, dan URL sensitif dari pesan error/log (MED-03)."""
    text = str(err or "")
    if not text:
        return ""
    text = re.sub(r'([?&](?:key|access_token|token)=)[^&\s"\']+', r'\1[REDACTED]', text, flags=re.IGNORECASE)
    text = re.sub(r'(/waInstance\d+/[^/\s]+/)[^/\s"\'?]+', r'\1[REDACTED]', text, flags=re.IGNORECASE)
    text = re.sub(r'AKfycb[A-Za-z0-9_-]+', '[REDACTED_SCRIPT_ID]', text)
    text = re.sub(r'(Bearer\s+)[A-Za-z0-9._\-+/=]+', r'\1[REDACTED]', text, flags=re.IGNORECASE)
    text = re.sub(r'AIza[0-9A-Za-z_-]{20,}', '[REDACTED_API_KEY]', text)
    text = re.sub(r'GOCSPX-[0-9A-Za-z_-]{10,}', '[REDACTED_SECRET]', text)
    text = re.sub(r'shp(?:at|ss|ca|pa)_[0-9a-zA-Z]{16,}', '[REDACTED_SHOPIFY_TOKEN]', text)
    return text

def is_safe_media_url(url):
    """
    Validasi keamanan URL media sebelum diunduh server (Proteksi SSRF / HIGH-02):
    - Hanya mengizinkan skema https/http tanpa kredensial embedded.
    - Menolak IP literal, localhost, domain lokal (.local/.internal), dan alamat IP privat/loopback/metadata.
    - Hostname wajib cocok dengan daftar domain media terpercaya (ALLOWED_MEDIA_HOST_SUFFIXES).
    """
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False

    if parsed.scheme not in ("https", "http"):
        return False
    if parsed.username or parsed.password:
        return False

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname or hostname == "localhost" or hostname.endswith((".local", ".internal", ".localhost")):
        return False

    # Tolak alamat IP literal secara langsung (127.0.0.1, 169.254.169.254, 10.x, ::1, dll.)
    try:
        ipaddress.ip_address(hostname)
        return False
    except ValueError:
        pass

    # Wajib cocok dengan domain allowlist terpercaya
    if not any(hostname == suffix or hostname.endswith("." + suffix) for suffix in ALLOWED_MEDIA_HOST_SUFFIXES):
        return False

    # Validasi hasil DNS agar tidak mengarah ke IP privat / loopback / link-local / metadata
    try:
        addr_info = socket.getaddrinfo(hostname, None)
        for item in addr_info:
            ip_str = item[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                return False
    except socket.gaierror:
        # Di lingkungan offline/unit test dengan mock requests, domain allowlist tetap lolos
        pass
    except Exception:
        return False

    return True

def safe_download_bytes(url, headers=None, timeout=20, max_bytes=None, max_redirects=3):
    """
    Mengunduh konten biner gambar secara aman (HIGH-02):
    - Validasi SSRF pada URL awal dan setiap hop redirect.
    - Membatasi ukuran maksimum unduhan (default MAX_IMAGE_DOWNLOAD_BYTES = 15 MB) agar mencegah OOM.
    """
    limit = max_bytes if (isinstance(max_bytes, int) and max_bytes > 0) else MAX_IMAGE_DOWNLOAD_BYTES
    current_url = (url or "").strip()

    for _ in range(max_redirects + 1):
        if not is_safe_media_url(current_url):
            print(f"🚫 SSRF Guard: URL media ditolak karena tidak termasuk domain/IP aman ({current_url[:80]}).")
            return None

        res = requests.get(current_url, headers=headers, timeout=timeout, stream=True, allow_redirects=False)
        try:
            status = getattr(res, "status_code", None)
            res_headers = getattr(res, "headers", None) or {}
            if status in (301, 302, 303, 307, 308):
                loc = res_headers.get("Location") or res_headers.get("location")
                if not loc:
                    return None
                current_url = urljoin(current_url, loc.strip())
                continue

            if status != 200:
                return None

            content_len = res_headers.get("Content-Length") or res_headers.get("content-length")
            if content_len:
                try:
                    if int(content_len) > limit:
                        print(f"🚫 Unduhan ditolak: Content-Length ({content_len} bytes) melebihi batas {limit} bytes.")
                        return None
                except (ValueError, TypeError):
                    pass

            chunks = bytearray()
            iter_fn = getattr(res, "iter_content", None)
            if callable(iter_fn):
                for chunk in iter_fn(chunk_size=65536):
                    if not chunk:
                        continue
                    if isinstance(chunk, (bytes, bytearray)):
                        chunks.extend(chunk)
                        if len(chunks) > limit:
                            print(f"🚫 Unduhan dibatalkan: Ukuran stream melebihi batas {limit} bytes.")
                            return None

            if chunks:
                return bytes(chunks)

            # Fallback untuk objek mock sederhana pada unit test yang hanya mengisi res.content
            raw_content = getattr(res, "content", None)
            if isinstance(raw_content, (bytes, bytearray)):
                if len(raw_content) > limit:
                    print(f"🚫 Unduhan ditolak: Ukuran konten ({len(raw_content)} bytes) melebihi batas {limit} bytes.")
                    return None
                return bytes(raw_content)
            return None
        finally:
            close_fn = getattr(res, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    print("🚫 Unduhan dibatalkan: Terlalu banyak redirect.")
    return None

def identify_watch_with_gemini(image_url=None, image_bytes=None, jpeg_thumbnail=None, chat_id=None, id_message=None):
    """
    Menganalisis foto jam tangan menggunakan Gemini Vision multimodal (gemini-3.1-flash-lite / gemini-3.5-flash).
    Mengekstrak merek, model/seri, bentuk case (shape & siluet), bentuk dial & tata letak/tekstur dial,
    tahun rilis, warna dial, nomor referensi, harga tertera, badge lokasi, full title text, query pencarian,
    serta photo_type (photo_owner vs photo_studio).
    Dilengkapi sistem unduh tangguh (User-Agent, fallback Green API downloadFile, dan fallback jpegThumbnail).
    """
    if not GEMINI_API_KEY:
        print("⚠️ GEMINI_API_KEY tidak terkonfigurasi di environment.")
        return None

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }

    try:
        # 1. Coba unduh gambar dari downloadUrl utama (dengan proteksi SSRF & batas ukuran)
        if not image_bytes and image_url:
            print(f"📥 Mengunduh gambar untuk analisis Gemini Vision dari: {image_url[:80]}...")
            try:
                dl_bytes = safe_download_bytes(image_url, headers=headers, timeout=20)
                if dl_bytes and len(dl_bytes) > 100:
                    image_bytes = dl_bytes
                else:
                    print("⚠️ Gagal unduh downloadUrl langsung atau URL tidak lolos validasi keamanan.")
            except Exception as dl_err:
                print(f"⚠️ Exception unduh downloadUrl langsung: {sanitize_error_message(dl_err)}")

        # 2. Fallback: Request link unduh segar via Green API downloadFile API jika tersedia
        if not image_bytes and GREEN_API_ID_INSTANCE and GREEN_API_API_TOKEN and chat_id and id_message:
            inst_prefix = str(GREEN_API_ID_INSTANCE).strip()[:4]
            green_hosts = []
            if inst_prefix.isdigit():
                green_hosts.append(f"https://{inst_prefix}.api.greenapi.com")
            green_hosts.append("https://api.green-api.com")
            for g_host in green_hosts:
                try:
                    dl_api_url = f"{g_host}/waInstance{GREEN_API_ID_INSTANCE}/downloadFile/{GREEN_API_API_TOKEN}"
                    dl_res = requests.post(dl_api_url, json={"chatId": chat_id, "idMessage": id_message}, timeout=15)
                    if dl_res.status_code == 200:
                        fresh_url = dl_res.json().get("downloadUrl")
                        if fresh_url:
                            fresh_bytes = safe_download_bytes(fresh_url, headers=headers, timeout=20)
                            if fresh_bytes and len(fresh_bytes) > 100:
                                image_bytes = fresh_bytes
                                print("📥 Berhasil mengunduh gambar via Green API downloadFile endpoint.")
                                break
                except Exception as api_dl_err:
                    print(f"⚠️ Fallback Green API downloadFile ({g_host}) gagal: {sanitize_error_message(api_dl_err)}")

        # 3. Fallback: Gunakan jpegThumbnail dari payload jika download link gagal
        if not image_bytes and jpeg_thumbnail:
            try:
                decoded_thumb = base64.b64decode(jpeg_thumbnail)
                if decoded_thumb and len(decoded_thumb) > 50:
                    image_bytes = decoded_thumb
                    print("📸 Menggunakan fallback jpegThumbnail dari Green API webhook.")
            except Exception as th_err:
                print(f"⚠️ Gagal decode jpegThumbnail: {th_err}")

        if not image_bytes:
            print("⚠️ Data gambar kosong untuk analisis Gemini Vision.")
            return None

        b64_img = base64.b64encode(image_bytes).decode("utf-8")

        prompt = (
            "You are a luxury watch authentication and cataloging expert at IDWX.\n"
            "Analyze this luxury wristwatch image carefully.\n\n"
            "SPECIAL INSTRUCTION FOR SCREENSHOTS, PRODUCT CARDS, OR CATALOG LISTINGS:\n"
            "- If the image is a screenshot of a mobile browser, app, or marketplace (e.g. idwx.co, Chrono24, Instagram), focus strictly on the featured watch in the main product view. Ignore browser address bars, status/dock icons, navigation menus, and buttons like 'Buy or Trade' or 'Sell or Consign'.\n"
            "- If the card/screenshot contains visible specifications (brand, model name, dial, reference, year, price, or location badge like 'Ready In Bali'), extract that visible text directly.\n"
            "- Special Brand Guidance: Dials featuring 'MARINA MILITARE', 'LUMINOR', 'RADIOMIR', '8 GIORNI BREVETTATO', or 'CALIFORNIA' belong to brand 'Panerai' (Officine Panerai). Identify specific PAM references (e.g. PAM 339, PAM 968, PAM 384, etc.) whenever possible.\n\n"
            f"{WATCH_SILHOUETTES_AND_SHAPES_KNOWLEDGE}\n\n"
            f"{DIAL_SHAPES_AND_PATTERNS_KNOWLEDGE}\n\n"
            f"{IWC_PILOT_MODELS_KNOWLEDGE}\n\n"
            "CRITICAL ACCURACY RULES:\n"
            "- NEVER default to or guess any specific brand/model from the examples below (such as IWC Pilot or Rolex) unless the watch in the image genuinely matches it visually or via readable text.\n"
            "- If the image is a catalog card/screenshot with readable text (brand, title, reference, year, price), ALWAYS prioritize and transcribe that visible text accurately above everything else.\n\n"
            "Identify:\n"
            "1. brand: Brand name (e.g. Rolex, Patek Philippe, Audemars Piguet, Cartier, Panerai, Omega, Tudor, Hublot, IWC, Franck Muller, Richard Mille, etc.)\n"
            "2. model: Model / Series / Collection (e.g. Day-Date 36mm 1803, Datejust 41, Submariner Date, Royal Oak 41mm, Nautilus, Santos de Cartier, Radiomir Composite 8 Giorni, Big Bang Unico 42mm, Pilot Mark XX, Air King, Yacht-Master II 44mm, Historiques American 1921, etc.)\n"
            "3. case_shape: Dominant case silhouette ('Round', 'Square', 'Rectangular', 'Octagonal', 'Tonneau', 'Cushion', 'Asymmetrical')\n"
            "4. dial_shape: Geometric shape of the dial itself ('Round', 'Square', 'Rectangular', 'Tonneau', 'Oval', 'Asymmetrical')\n"
            "5. dial_layout: Specific dial texture, pattern, or layout ('Full Day Arc at 12 + Date Cyclops at 3', 'Tapisserie / Waffle', 'Horizontal Ribbed', 'Wave Pattern', 'Teak Deck', 'Sandwich with Small Seconds at 9', 'Wimbledon Roman Markers', 'Aeronautical 3-6-9 + Minutes', 'Skeleton / Openworked', 'Tri-Compax 3-6-9 Subdials', '12-6-9 Pilot Chronograph Day-Date', 'Clean Pilot 3-Hand + Date at 3', 'Sunburst', 'Lacquer / Enamel', 'Meteorite', etc.)\n"
            "6. year: Release / catalog year as a 4-digit string if visible in text or recognized (e.g. '1966', '2022', '2018', '2025', '2026', or empty string if uncertain)\n"
            "7. dial_color: Dial color / key dial & case colorway features (e.g. 'Silver Patina', 'Wimbledon', 'Slate Grey', 'Black', 'Blue', 'Green', 'Brown', 'Skeleton', 'Salmon', etc.)\n"
            "8. reference: Reference or case number if visible or recognized (e.g. '1803', '126333', '116681', 'PAM 339', 'IW328203', '441.NM.1170.RX', 'WSSA0029', or empty string if uncertain)\n"
            "9. extracted_price: Numeric price in Rupiah (integer) if visible in image (e.g. 170000000, 249000000, 258000000, 135000000, or null if no price text)\n"
            "10. location_badge: Location / tag badge if visible on card (e.g. 'Ready In Bali', 'Consignment', or empty string)\n"
            "11. full_title_text: Full product title text as written on the card/screenshot if visible (e.g. 'DAY-DATE 36MM 1803 YELLOWGOLD SILVER PATINA DIAL (CIRCA 1966)', 'DATEJUST 41MM TWOTONE YELLOWGOLD WIMBLEDON DIAL (2022)', 'BIG BANG UNICO 42MM TITANIUM CERAMIC (2026)', 'AIR KING (2025)')\n"
            "12. search_query: Search keywords optimized for searching Shopify inventory (e.g. 'Rolex Day-Date 36mm 1803 Silver Patina', 'Datejust 41 Wimbledon', 'Panerai Radiomir PAM 339', 'Big Bang Unico 42mm Titanium Ceramic', 'IWC Pilot Mark XX Blue', 'Santos Medium')\n"
            "13. photo_type: Determine whether this image is 'photo_owner' or 'photo_studio':\n"
            "   - 'photo_owner': Casual photo taken by owner (e.g. on pillow/cushion, bed, sofa, car interior, desk, or wrist).\n"
            "   - 'photo_studio': Professional photo with plain lightbox/studio background or on a watch stand.\n\n"
            "Respond STRICTLY in JSON format with keys:\n"
            "brand, model, case_shape, dial_shape, dial_layout, year, dial_color, reference, extracted_price, location_badge, full_title_text, search_query, photo_type"
        )

        models_to_try = [
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-3.1-flash-lite",
            "gemini-3.8-flash",
            "gemini-3.5-flash",
            "gemini-3.6-flash"
        ]
        payload = {
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}}
                ]
            }],
            "generationConfig": {
                "response_mime_type": "application/json",
                "temperature": 0.1
            }
        }

        gemini_headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": GEMINI_API_KEY
        }
        for model_name in models_to_try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            try:
                res = requests.post(url, json=payload, headers=gemini_headers, timeout=25)
                if res.status_code == 200:
                    res_json = res.json()
                    candidates = res_json.get("candidates", [])
                    if candidates:
                        raw_text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                        if raw_text:
                            parsed = None
                            json_match = re.search(r'\{.*\}', raw_text, re.DOTALL)
                            if json_match:
                                try:
                                    parsed = json.loads(json_match.group(0))
                                except Exception:
                                    pass
                            if not parsed:
                                clean_json_str = re.sub(r'^```json\s*', '', raw_text.strip(), flags=re.IGNORECASE)
                                clean_json_str = re.sub(r'```$', '', clean_json_str.strip())
                                parsed = json.loads(clean_json_str)

                            parsed["_image_bytes"] = image_bytes
                            print(f"🤖 Gemini Vision ({model_name}) berhasil mengidentifikasi: {parsed.get('brand')} - {parsed.get('model')} (Casing: {parsed.get('case_shape')}, Dial: {parsed.get('dial_shape')}/{parsed.get('dial_layout')}, Tahun: {parsed.get('year')}, Harga: {parsed.get('extracted_price')}, Tipe Foto: {parsed.get('photo_type')})")
                            return parsed
                else:
                    print(f"⚠️ Gemini Vision ({model_name}) HTTP {res.status_code}: {res.text[:120]}")
            except Exception as m_err:
                print(f"⚠️ Exception memanggil Gemini ({model_name}): {sanitize_error_message(m_err)}")

    except Exception as e:
        print(f"❌ Error identify_watch_with_gemini: {sanitize_error_message(e)}")

    return None

def verify_watch_visually_with_gemini(inquiry_image_bytes, candidate_a, candidate_b):
    """
    Multimodal visual verification tie-breaker when multiple top candidates match the same model/title.
    Sends inquiry image + candidate A image + candidate B image to Gemini Vision to pick the best match.
    Returns 'A', 'B', or None.
    """
    if not GEMINI_API_KEY or not inquiry_image_bytes:
        return None

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }

    try:
        url_a = candidate_a.get("image_url")
        url_b = candidate_b.get("image_url")
        if not url_a or not url_b:
            return None

        # Download featured image for candidate A & B (dengan proteksi SSRF & batas ukuran)
        try:
            bytes_a = safe_download_bytes(url_a, headers=headers, timeout=10)
            bytes_b = safe_download_bytes(url_b, headers=headers, timeout=10)
            if not bytes_a or not bytes_b:
                print("⚠️ Gagal mengunduh gambar kandidat untuk verifikasi visual.")
                return None
        except Exception as dl_err:
            print(f"⚠️ Exception unduh gambar kandidat: {sanitize_error_message(dl_err)}")
            return None

        b64_inquiry = base64.b64encode(inquiry_image_bytes).decode("utf-8")
        b64_a = base64.b64encode(bytes_a).decode("utf-8")
        b64_b = base64.b64encode(bytes_b).decode("utf-8")

        prompt = (
            "You are an expert luxury watch catalog matching assistant at IDWX.\n"
            "You are given 3 images:\n"
            "1. INQUIRY IMAGE: The watch photo sent by the user.\n"
            "2. CANDIDATE A: Catalog photo for candidate A.\n"
            "3. CANDIDATE B: Catalog photo for candidate B.\n\n"
            "Compare the INQUIRY IMAGE closely with CANDIDATE A and CANDIDATE B.\n"
            "Pay close attention to:\n"
            "- Photo setting/background (e.g. pillow/cushion color/texture, bedsheet, studio lightbox plain background, lighting reflection).\n"
            "- Exact dial features, numerals, hands position, bezel, bracelet/strap.\n"
            "Determine which candidate (A or B) is the EXACT same catalog item or photo listing as the INQUIRY IMAGE.\n\n"
            "Respond strictly in JSON format with keys:\n"
            "\"winner\": \"A\" or \"B\",\n"
            "\"confidence\": \"high\" or \"medium\" or \"low\",\n"
            "\"reason\": \"brief explanation of visual similarities\"\n"
        )

        payload = {
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {"text": "INQUIRY IMAGE:"},
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_inquiry}},
                    {"text": "CANDIDATE A:"},
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_a}},
                    {"text": "CANDIDATE B:"},
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_b}}
                ]
            }],
            "generationConfig": {
                "response_mime_type": "application/json",
                "temperature": 0.1
            }
        }

        models_to_try = [
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-3.1-flash-lite",
            "gemini-3.8-flash",
            "gemini-3.5-flash",
            "gemini-3.6-flash"
        ]
        gemini_headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": GEMINI_API_KEY
        }
        for model_name in models_to_try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            try:
                res = requests.post(url, json=payload, headers=gemini_headers, timeout=20)
                if res.status_code == 200:
                    res_json = res.json()
                    candidates = res_json.get("candidates", [])
                    if candidates:
                        raw_text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                        parsed = None
                        json_match = re.search(r'\{.*\}', raw_text, re.DOTALL)
                        if json_match:
                            try:
                                parsed = json.loads(json_match.group(0))
                            except Exception:
                                pass
                        if not parsed:
                            clean_json_str = re.sub(r'^```json\s*', '', raw_text.strip(), flags=re.IGNORECASE)
                            clean_json_str = re.sub(r'```$', '', clean_json_str.strip())
                            parsed = json.loads(clean_json_str)

                        winner = parsed.get("winner", "").strip().upper()
                        print(f"👁️ Visual Verification ({model_name}): Pemenang '{winner}' (Confidence: {parsed.get('confidence')}, Alasan: {parsed.get('reason')})")
                        if winner in ["A", "B"]:
                            return winner
                else:
                    print(f"⚠️ Visual verification ({model_name}) HTTP {res.status_code}: {res.text[:120]}")
            except Exception as m_err:
                print(f"⚠️ Exception visual verification ({model_name}): {m_err}")

    except Exception as e:
        print(f"⚠️ Error verify_watch_visually_with_gemini: {e}")

    return None

def find_active_watch_in_shopify(gemini_info, user_caption=""):
    """
    Mencari produk jam tangan AKTIF di Shopify yang paling sesuai dengan hasil analisis Gemini Vision.
    Mendukung pembedaan Photo Owner vs Photo Studio, Recency, Filter/Tag Lokasi (Ready in Bali / Consignment),
    Kecocokan Tahun Rilis, Kecocokan Harga Tertera, dan Verifikasi Visual Multimodal (Tie-Breaker).
    Mengembalikan dict dengan product_node, variant_node, sku, title, numeric_price, formatted_price, location.
    """
    token = get_shopify_token()
    if not token or not gemini_info:
        return None

    headers = {"X-Shopify-Access-Token": token, "Content-Type": "application/json"}
    graphql_url = f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/api/{API_VERSION}/graphql.json"

    brand = (gemini_info.get("brand") or "").strip()
    model = (gemini_info.get("model") or "").strip()
    case_shape = (gemini_info.get("case_shape") or "").strip().lower()
    dial_shape = (gemini_info.get("dial_shape") or "").strip().lower()
    dial_layout = (gemini_info.get("dial_layout") or "").strip().lower()
    ref = (gemini_info.get("reference") or "").strip()
    dial = (gemini_info.get("dial_color") or "").strip()
    year = (gemini_info.get("year") or "").strip()
    extracted_price = gemini_info.get("extracted_price")
    location_badge = (gemini_info.get("location_badge") or "").strip()
    full_title_text = (gemini_info.get("full_title_text") or "").strip()
    photo_type = (gemini_info.get("photo_type") or "").strip().lower()
    inquiry_image_bytes = gemini_info.pop("_image_bytes", None)
    query_str = (gemini_info.get("search_query") or f"{brand} {model}").strip()

    # Deteksi indikasi Ready in Bali dari caption teks user maupun badge/text pada gambar
    is_caption_bali = "bali" in (user_caption or "").lower()
    is_image_bali = "bali" in location_badge.lower() or "bali" in full_title_text.lower()
    is_bali_requested = is_caption_bali or is_image_bali

    model_words = [w for w in re.split(r'[^A-Za-z0-9]+', model) if len(w) >= 3 and w.lower() not in ["watch", "automatic", "chronograph", "dial", "edition", "series"]]
    brand_words = [w for w in re.split(r'[^A-Za-z0-9]+', brand) if len(w) >= 3]

    candidate_search_queries = []

    # 1. Prioritas Tertinggi: Jika terdeteksi full_title_text dari screenshot/product card
    if full_title_text:
        clean_full = re.sub(r'[\(\)\[\]\{\}]', ' ', full_title_text).strip()
        candidate_search_queries.append(f"status:active {clean_full}")
        if is_bali_requested:
            candidate_search_queries.append(f"status:active {clean_full} bali")

    # 2. Query search_query langsung yang spesifik (misal: "Hublot Big Bang Unico 42mm Titanium Ceramic 2026")
    if query_str:
        clean_qs = re.sub(r'[\(\)\[\]\{\}]', ' ', query_str).strip()
        candidate_search_queries.append(f"status:active {clean_qs}")
        if is_bali_requested:
            candidate_search_queries.append(f"status:active {clean_qs} bali")

    # 3. Query spesifik dengan referensi jika ada
    if ref:
        candidate_search_queries.append(f"status:active {ref}")

    # 4. Query model + year jika ada
    if model_words and year and year.isdigit():
        candidate_search_queries.append(f"status:active {' '.join(model_words[:3])} {year}")

    # 5. Query model unik (misal: "Big Bang Unico 42mm", "Yacht-Master II 44mm", "Historiques American 1921")
    if len(model_words) >= 2:
        candidate_search_queries.append(f"status:active {' '.join(model_words[:3])}")
    if model_words:
        candidate_search_queries.append(f"status:active {model_words[-1]}")
        if len(model_words) > 1:
            candidate_search_queries.append(f"status:active {model_words[0]}")

    # 6. Query brand + model
    if brand_words and model_words:
        candidate_search_queries.append(f"status:active {brand_words[0]} {model_words[0]}")

    seen_product_ids = set()
    scored_candidates = []

    for q in candidate_search_queries:
        if len(scored_candidates) >= 15:
            break
        try:
            search_gql = f"""
            {{
              products(first: 20, query: {json.dumps(q)}) {{
                edges {{
                  node {{
                    id
                    title
                    vendor
                    tags
                    descriptionHtml
                    status
                    createdAt
                    featuredImage {{
                      url
                    }}
                    variants(first: 10) {{
                      edges {{
                        node {{
                          id
                          sku
                          price
                          inventoryQuantity
                        }}
                      }}
                    }}
                  }}
                }}
              }}
            }}
            """
            res = requests.post(graphql_url, headers=headers, json={"query": search_gql}, timeout=15)
            if res.status_code == 200:
                data = res.json().get("data", {}).get("products", {}).get("edges", [])
                for edge in data:
                    p_node = edge.get("node", {})
                    p_id = p_node.get("id")
                    if p_id in seen_product_ids:
                        continue
                    seen_product_ids.add(p_id)

                    title_upper = (p_node.get("title") or "").upper()
                    status_upper = (p_node.get("status") or "").upper()
                    raw_tags = p_node.get("tags") or []
                    if isinstance(raw_tags, str):
                        raw_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
                    tags_list = [str(t).strip() for t in raw_tags if str(t).strip()]

                    # Cek apakah produk memiliki label / tag Ready in Bali
                    is_candidate_bali = any("bali" in t.lower() for t in tags_list) or "bali" in title_upper.lower()
                    product_location = "Ready in Bali" if is_candidate_bali else "ada di shopify"

                    score = 0
                    if status_upper == "ACTIVE":
                        score += 5000
                    elif status_upper == "DRAFT":
                        score -= 2000

                    # 1. Matching Full Title Text (sangat tinggi jika cocok dengan screenshot/card)
                    if full_title_text:
                        norm_full = re.sub(r'[^A-Z0-9]+', ' ', full_title_text.upper()).strip()
                        norm_cand = re.sub(r'[^A-Z0-9]+', ' ', title_upper).strip()
                        if norm_full and norm_cand:
                            if norm_full == norm_cand:
                                score += 40000
                            elif norm_full in norm_cand or norm_cand in norm_full:
                                score += 20000

                    # 2. Matching Year (misal 2018 vs 2013, 2022, 2025, 2026)
                    if year and len(year) == 4 and year.isdigit():
                        if f"({year})" in title_upper or f" {year} " in f" {title_upper} ":
                            score += 25000
                        else:
                            # Penalti tajam jika judul kandidat memiliki tahun berbeda yang kontradiktif
                            cand_years = re.findall(r'\b(19\d\d|20\d\d)\b', title_upper)
                            if cand_years and any(cy != year for cy in cand_years):
                                score -= 35000

                    # 3. Matching Brand Words & Model Words (+ Penalti Konflik Merek)
                    cand_vendor_title = f"{p_node.get('vendor', '')} {title_upper}".strip()
                    if brand:
                        has_conflict, _, _ = is_brand_conflict(f"{brand} {model}", cand_vendor_title)
                        if has_conflict:
                            score -= 45000  # Penalti tegas jika merek kandidat bertentangan (misal Rolex vs IWC)

                    for bw in brand_words:
                        if bw.upper() in cand_vendor_title.upper():
                            score += 2000

                    for mw in model_words:
                        if mw.upper() in title_upper:
                            score += 3000

                    # 4. Matching Dial Color / Dial Features
                    if dial:
                        if dial.upper() in title_upper:
                            score += 5000
                        else:
                            dial_words = [dw for dw in re.split(r'[^A-Za-z0-9]+', dial) if len(dw) >= 3 and dw.lower() not in ["dial", "color", "colour", "with", "and"]]
                            for dw in dial_words:
                                if dw.upper() in title_upper:
                                    score += 2500

                    # 5. Matching Reference Number
                    if ref and ref.upper() in title_upper:
                        score += 5000

                    # 6. Matching Search Query keywords (e.g. 42mm, Titanium, Ceramic)
                    query_words = [qw for qw in re.split(r'[^A-Za-z0-9]+', query_str) if len(qw) >= 3 and qw.lower() not in ["watch", "automatic", "chronograph", "edition", "series", "rolex", "hublot", "patek"]]
                    for qw in query_words:
                        if qw.upper() in title_upper:
                            score += 1500

                    # 6b. Kecocokan Bentuk & Siluet Jam Tangan (Case Shape Matching)
                    if case_shape:
                        SHAPE_KEYWORDS_MAP = {
                            "square": ["SANTOS", "PANTHERE", "PANTHÈRE", "MONACO", "BR 01", "BR 03", "BR01", "BR03", "BR 05", "BR05", "SQUARE BANG", "MASTER SQUARE"],
                            "rectangular": ["TANK", "REVERSO", "BASCULANTE"],
                            "tonneau": ["VANGUARD", "CURVEX", "SPIRIT OF BIG BANG", "RICHARD MILLE", "RM 0", "RM 1", "RM 2", "RM 3", "RM 5", "RM 6", "RM 7", "TORTUE", "CINTHREE"],
                            "octagonal": ["ROYAL OAK", "NAUTILUS", "AQUANAUT", "OCTO", "LAUREATO", "OVERSEAS", "CODE 11.59", "CODE 1159"],
                            "cushion": ["LUMINOR", "RADIOMIR", "SUBMERSIBLE", "AMERICAN 1921", "1921", "DRIVE DE CARTIER", "DRIVE"],
                            "asymmetrical": ["CRASH", "LANGE 1", "LANGE-1"]
                        }
                        matched_shape_kws = SHAPE_KEYWORDS_MAP.get(case_shape, [])
                        if matched_shape_kws and any(kw in title_upper for kw in matched_shape_kws):
                            score += 6000  # Bonus kecocokan siluet dan bentuk case

                    # 6c. Kecocokan Bentuk Dial & Pola / Tekstur / Tata Letak Dial (Dial Shape & Layout Matching)
                    if dial_layout or dial_shape:
                        if "wimbledon" in dial_layout and "WIMBLEDON" in title_upper:
                            score += 8000
                        if any(w in dial_layout for w in ["tapisserie", "waffle"]) and any(m in title_upper for m in ["ROYAL OAK", "OFFSHORE"]):
                            score += 6000
                        if "wave" in dial_layout and any(m in title_upper for m in ["DIVER 300M", "300M", "SEAMASTER"]):
                            score += 6000
                        if "teak" in dial_layout and "AQUA TERRA" in title_upper:
                            score += 6000
                        if any(w in dial_layout for w in ["sandwich", "small seconds"]) and any(m in title_upper for m in ["LUMINOR", "MARINA", "RADIOMIR"]):
                            score += 5000
                        if any(w in dial_layout for w in ["skeleton", "openwork"]) and any(m in title_upper for m in ["SKELETON", "UNICO"]):
                            score += 5000
                        if any(w in dial_layout for w in ["aeronautical", "air-king", "air king"]) and any(m in title_upper for m in ["AIR KING", "AIR-KING"]):
                            score += 6000
                        if "meteorite" in dial_layout and "METEORITE" in title_upper:
                            score += 8000
                        if "eagle iris" in dial_layout and "ALPINE EAGLE" in title_upper:
                            score += 6000
                        if "california" in dial_layout and "CALIFORNIA" in title_upper:
                            score += 8000

                        # Kecocokan geometri bukaan dial
                        if dial_shape == "square" and any(k in title_upper for k in ["SANTOS", "PANTHERE", "PANTHÈRE", "SQUARE BANG"]):
                            score += 4000
                        elif dial_shape == "rectangular" and any(k in title_upper for k in ["TANK", "REVERSO"]):
                            score += 4000

                    # 6d. Kecocokan Submodel, Tata Letak Dial & Colorway IWC Pilot
                    combined_iwc_signals = f"{brand} {model} {dial_layout} {dial}".lower()
                    if any(k in combined_iwc_signals for k in ["iwc", "pilot", "top gun", "spitfire", "mark xx", "mark xviii", "petit prince"]):
                        if "lake tahoe" in combined_iwc_signals and "LAKE TAHOE" in title_upper:
                            score += 10000
                        if "woodland" in combined_iwc_signals and "WOODLAND" in title_upper:
                            score += 10000
                        if "mojave" in combined_iwc_signals and "MOJAVE" in title_upper:
                            score += 10000
                        if any(k in combined_iwc_signals for k in ["petronas", "teal", "mint green"]) and "PETRONAS" in title_upper:
                            score += 10000
                        if any(k in combined_iwc_signals for k in ["perpetual calendar", "double moonphase", "4-subdial"]) and "PERPETUAL CALENDAR" in title_upper:
                            score += 9000
                        if any(k in combined_iwc_signals for k in ["double chronograph", "rattrapante", "10 o'clock"]) and "DOUBLE CHRONOGRAPH" in title_upper:
                            score += 9000
                        if "spitfire" in combined_iwc_signals and "SPITFIRE" in title_upper:
                            score += 6000
                        if "bronze" in combined_iwc_signals and "BRONZE" in title_upper:
                            score += 6000
                        if "top gun" in combined_iwc_signals and "TOP GUN" in title_upper:
                            score += 6000
                        if any(k in combined_iwc_signals for k in ["7-days", "7 days", "power reserve"]) and ("7 DAYS" in title_upper or ("BIG PILOT" in title_upper and "43" not in title_upper)):
                            score += 6000
                        if any(k in combined_iwc_signals for k in ["43 time-only", "no date", "big pilot 43"]) and ("43MM" in title_upper or "43 " in title_upper):
                            score += 6000
                        if "tachymeter" in combined_iwc_signals and "PERFORMANCE" in title_upper:
                            score += 8000
                        if "petit prince" in combined_iwc_signals and "PETIT PRINCE" in title_upper:
                            score += 8000
                        if any(k in combined_iwc_signals for k in ["exupery", "exupéry", "tobacco brown"]) and ("EXUPERY" in title_upper or "EXUPÉRY" in title_upper):
                            score += 8000

                    # 7. Penyesuaian Lokasi Bali
                    if is_bali_requested:
                        if is_candidate_bali:
                            score += 30000  # Prioritas sangat tinggi jika Bali terdeteksi dan produk bertag Bali
                        else:
                            score -= 15000  # Penalti untuk produk non-bali jika user/gambar spesifik menyebut bali
                    elif is_candidate_bali and not is_image_bali and not is_caption_bali:
                        # Jika tidak ada indikasi Bali sama sekali, jangan beri prioritas berlebih pada Bali
                        pass

                    v_edges = p_node.get("variants", {}).get("edges", [])
                    chosen_variant = None
                    for v_edge in v_edges:
                        vn = v_edge.get("node", {})
                        if vn.get("sku"):
                            chosen_variant = vn
                            if (vn.get("inventoryQuantity") or 0) > 0:
                                score += 1000
                            break
                    if not chosen_variant and v_edges:
                        chosen_variant = v_edges[0].get("node", {})

                    if chosen_variant and chosen_variant.get("sku"):
                        chosen_sku = (chosen_variant.get("sku") or "").strip()
                        is_cpo_sku = chosen_sku.upper().startswith("CPO")
                        cand_price = float(chosen_variant.get("price") or 0.0)

                        # 8. Matching Harga yang Tertera di Gambar (extracted_price)
                        if extracted_price and isinstance(extracted_price, (int, float)) and extracted_price > 0:
                            if cand_price > 0:
                                price_diff_ratio = abs(cand_price - extracted_price) / extracted_price
                                if price_diff_ratio <= 0.02:  # Cocok persis (selisih <= 2%)
                                    score += 35000
                                elif price_diff_ratio <= 0.05:  # Selisih sangat tipis (<= 5%)
                                    score += 15000
                                elif price_diff_ratio > 0.15:  # Beda harga signifikan (> 15%)
                                    score -= 20000

                        # 9. Penyesuaian skor berdasarkan photo_type vs tipe SKU (CPO vs Reguler Studio)
                        if photo_type == "photo_owner":
                            if is_cpo_sku:
                                score += 15000  # Memprioritaskan konsinyasi Photo Owner
                            else:
                                score -= 5000   # Penalti untuk stok studio jika foto dari owner
                        elif photo_type == "photo_studio":
                            if not is_cpo_sku:
                                score += 2000   # Sedikit prioritas untuk stok studio reguler

                        # 10. Bonus tanggal listing terbaru (Recency)
                        created_at_str = p_node.get("createdAt")
                        if created_at_str:
                            try:
                                c_dt = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
                                age_days = (datetime.now(timezone.utc) - c_dt).days
                                if age_days <= 30:
                                    score += 3000
                                elif age_days <= 90:
                                    score += 1500
                                elif age_days <= 180:
                                    score += 500
                            except Exception:
                                pass

                        feat_img = p_node.get("featuredImage") or {}
                        cand_img_url = feat_img.get("url")

                        scored_candidates.append({
                            "score": score,
                            "product_node": p_node,
                            "variant_node": chosen_variant,
                            "sku": chosen_sku,
                            "title": p_node.get("title", "").strip(),
                            "price": cand_price,
                            "image_url": cand_img_url,
                            "created_at": created_at_str,
                            "location": product_location,
                            "tags": tags_list
                        })
        except Exception as e:
            print(f"⚠️ Error search Shopify GraphQL with query '{q}': {e}")

    # Fallback: Jika tidak ditemukan kandidat produk AKTIF, cari produk non-aktif / DRAFT di Shopify
    if not scored_candidates:
        draft_queries = []
        if ref:
            draft_queries.append(ref)
        if full_title_text:
            draft_queries.append(re.sub(r'[\(\)\[\]\{\}]', ' ', full_title_text).strip())
        if query_str:
            draft_queries.append(re.sub(r'[\(\)\[\]\{\}]', ' ', query_str).strip())
        if model_words:
            draft_queries.append(' '.join(model_words[:2]))

        for dq in draft_queries[:3]:
            try:
                search_gql_draft = f"""
                {{
                  products(first: 5, query: {json.dumps(dq)}) {{
                    edges {{
                      node {{
                        id
                        title
                        tags
                        descriptionHtml
                        status
                        createdAt
                        featuredImage {{
                          url
                        }}
                        variants(first: 5) {{
                          edges {{
                            node {{
                              id
                              sku
                              price
                              inventoryQuantity
                            }}
                          }}
                        }}
                      }}
                    }}
                  }}
                }}
                """
                res = requests.post(graphql_url, headers=headers, json={"query": search_gql_draft}, timeout=15)
                if res.status_code == 200:
                    edges = res.json().get("data", {}).get("products", {}).get("edges", [])
                    for edge in edges:
                        p_node = edge.get("node", {})
                        p_id = p_node.get("id")
                        if not p_id or p_id in seen_product_ids:
                            continue
                        seen_product_ids.add(p_id)
                        title_upper = (p_node.get("title") or "").upper()
                        status_upper = (p_node.get("status") or "").upper()
                        is_brand_match = any(bw.upper() in title_upper for bw in brand_words) if brand_words else True
                        is_model_match = any(mw.upper() in title_upper for mw in model_words) if model_words else True
                        if is_brand_match and is_model_match:
                            v_edges = p_node.get("variants", {}).get("edges", [])
                            chosen_v = v_edges[0].get("node", {}) if v_edges else {}
                            if chosen_v.get("sku"):
                                cand_price = float(chosen_v.get("price") or 0.0)
                                scored_candidates.append({
                                    "score": 100,
                                    "product_node": p_node,
                                    "variant_node": chosen_v,
                                    "sku": (chosen_v.get("sku") or "").strip(),
                                    "title": p_node.get("title", "").strip(),
                                    "price": cand_price,
                                    "image_url": (p_node.get("featuredImage") or {}).get("url"),
                                    "created_at": p_node.get("createdAt"),
                                    "location": f"DRAFT ({status_upper})",
                                    "is_draft": True,
                                    "tags": []
                                })
                    if scored_candidates:
                        break
            except Exception as e:
                print(f"⚠️ Error fallback draft search: {e}")

    if not scored_candidates:
        return None

    scored_candidates.sort(key=lambda x: x["score"], reverse=True)

    # Verifikasi Visual Multimodal (Tie-Breaker) HANYA jika kandidat teratas bersaing ketat dan tidak ada pemenang pasti berdasarkan tahun atau harga
    if len(scored_candidates) >= 2 and inquiry_image_bytes:
        top1 = scored_candidates[0]
        top2 = scored_candidates[1]

        # Cek apakah sudah ada pemenang pasti berdasarkan tahun tertera atau harga tertera
        has_clear_year_winner = (
            year and year.isdigit() and
            (f"({year})" in top1["title"] or year in top1["title"]) and
            not (f"({year})" in top2["title"] or year in top2["title"])
        )
        has_clear_price_winner = (
            extracted_price and
            abs(top1["price"] - extracted_price) / extracted_price <= 0.05 and
            abs(top2["price"] - extracted_price) / extracted_price > 0.10
        )

        if not has_clear_year_winner and not has_clear_price_winner:
            norm1 = normalize_watch_model_title(top1["title"])
            norm2 = normalize_watch_model_title(top2["title"])

            is_same_model = bool(norm1 and norm2 and norm1 == norm2)
            is_close_score = abs(top1["score"] - top2["score"]) < 8000

            if (is_same_model or is_close_score) and top1.get("image_url") and top2.get("image_url"):
                print(f"🔍 Top 2 kandidat bersaing ketat: '{top1['title']}' ({top1['sku']}) skor {top1['score']} vs '{top2['title']}' ({top2['sku']}) skor {top2['score']}. Menjalankan verifikasi visual multimodal...")
                winner = verify_watch_visually_with_gemini(inquiry_image_bytes, top1, top2)
                if winner == "B":
                    print(f"🔄 Visual verification memilih Kandidat B ('{top2['title']}' SKU: {top2['sku']}) mengalahkan Kandidat A ('{top1['title']}' SKU: {top1['sku']})")
                    top2["score"] += 30000
                    scored_candidates.sort(key=lambda x: x["score"], reverse=True)
                elif winner == "A":
                    print(f"✅ Visual verification mengonfirmasi Kandidat A ('{top1['title']}' SKU: {top1['sku']})")
                    top1["score"] += 30000

    best = scored_candidates[0]
    print(f"🏆 Produk Shopify terbaik terpilih: '{best['title']}' (SKU: {best['sku']}) dengan skor: {best['score']}")

    return {
        "product_node": best["product_node"],
        "variant_node": best["variant_node"],
        "sku": best["sku"],
        "title": best["title"],
        "numeric_price": best["price"],
        "formatted_price": format_rupiah(best["price"]),
        "location": best.get("location", "ada di shopify"),
        "is_draft": best.get("is_draft", False)
    }

def resolve_watch_spreadsheet_location(sku, blogger_post=None, return_form=False, shopify_product=None):
    """
    Menentukan lokasi spreadsheet (Nama Tab & Nomor Baris), isi formulir konsinyasi (Kolom D),
    Owner (Kolom E tab PHOTO STUDIO atau tab ALL STOCK), dan Sales (Kolom F tab PHOTO STUDIO) untuk jam tangan yang diidentifikasi.
    Format yang dihasilkan: "ALL STOCK (Baris 313)" atau "PHOTO STUDIO (Baris 142)"
    Jika return_form=True, mengembalikan tuple (sheet_info, form_content, owner, sales).
    Mendukung fallback cerdas deskripsi jam dari shopify_product (descriptionHtml) atau blogger_post jika query spreadsheet belum mengembalikan form.
    """
    is_consign_ps = False
    is_consign_po = False
    is_featured = False

    if blogger_post:
        labels = blogger_post.get("labels", [])
        is_consign_ps = any("CONSIGNMENT_PS" in l.upper() or "CONSINGMENT_PS" in l.upper() for l in labels)
        is_consign_po = any("CONSIGNMENT_PO" in l.upper() or "CONSINGMENT_PO" in l.upper() for l in labels) or sku.upper().startswith("CPO")
        is_featured = any("FEATURED" in l.upper() for l in labels)

    canonical_sku = clean_sku_string(sku).upper()
    sheet_info = "ALL STOCK"
    form_content = ""
    owner = ""
    sales = ""

    def _resolve_fallback_form_and_contact(cur_form, cur_owner, cur_sales):
        raw_source_text = cur_form or ""
        if shopify_product:
            raw_source_text += "\n" + str(shopify_product.get("descriptionHtml") or "")
        if blogger_post:
            raw_source_text += "\n" + str(blogger_post.get("content") or "")

        if not cur_owner and raw_source_text:
            m_o = re.search(r'(?:^|\n|<br\s*/?>)\s*(?:Nama|Owner)\s*:\s*([^<\n\r]+)', raw_source_text, re.IGNORECASE)
            if m_o:
                cur_owner = m_o.group(1).strip()
        if not cur_sales and raw_source_text:
            m_s = re.search(r'(?:^|\n|<br\s*/?>)\s*(?:Order\s+received\s+by|Sales)\s*:\s*([^<\n\r]+)', raw_source_text, re.IGNORECASE)
            if m_s:
                cur_sales = m_s.group(1).strip()

        if not cur_form:
            if shopify_product:
                try:
                    cur_form = extract_description_from_shopify_html(
                        shopify_product.get("descriptionHtml", ""),
                        title=shopify_product.get("title", "")
                    )
                except Exception:
                    pass
            if not cur_form and blogger_post:
                try:
                    cur_form = extract_takedown_description_from_post(blogger_post)
                except Exception:
                    pass

        return cur_form, cur_owner, cur_sales

    # 1. Jika terindikasi Consignment PO atau berawalan CPO
    if is_consign_po or sku.upper().startswith("CPO"):
        sheet_info = "PHOTO OWNER"
        try:
            res = requests.post(APPS_SCRIPT_CONSIGNMENT_URL, json={"action": "query_sku", "sheet_name": "PHOTO OWNER", "sku": canonical_sku}, timeout=15)
            if res.status_code == 200:
                data = res.json()
                if data.get("status") == "success" and data.get("row"):
                    sheet_info = f"{data.get('tab_name', 'PHOTO OWNER')} (Baris {data.get('row')})"
                    form_content = (data.get("form") or "").strip()
                    owner = (data.get("owner") or "").strip()
                    sales = (data.get("sales") or "").strip()
        except Exception as e:
            print(f"⚠️ Error query consignment PO sheet: {e}")

        form_content, owner, sales = _resolve_fallback_form_and_contact(form_content, owner, sales)
        return (sheet_info, form_content, owner, sales) if return_form else sheet_info

    # 2. Jika terindikasi Consignment PS
    if is_consign_ps:
        sheet_info = "PHOTO STUDIO"
        try:
            res = requests.post(APPS_SCRIPT_CONSIGNMENT_URL, json={"action": "query_sku", "sheet_name": "PHOTO STUDIO", "sku": canonical_sku}, timeout=15)
            if res.status_code == 200:
                data = res.json()
                if data.get("status") == "success" and data.get("row"):
                    sheet_info = f"{data.get('tab_name', 'PHOTO STUDIO')} (Baris {data.get('row')})"
                    form_content = (data.get("form") or "").strip()
                    owner = (data.get("owner") or "").strip()
                    sales = (data.get("sales") or "").strip()
        except Exception as e:
            print(f"⚠️ Error query consignment PS sheet: {e}")

        form_content, owner, sales = _resolve_fallback_form_and_contact(form_content, owner, sales)
        return (sheet_info, form_content, owner, sales) if return_form else sheet_info

    # 3. Default atau FEATURED: Cek Spreadsheet Slow Moving (Tab ALL STOCK)
    try:
        res = requests.post(APPS_SCRIPT_SLOW_MOVING_URL, json={"action": "query_sku", "sku": canonical_sku, "canonical_sku": canonical_sku}, timeout=15)
        if res.status_code == 200:
            data = res.json()
            if data.get("status") == "success" and data.get("row"):
                sheet_info = f"{data.get('tab_name', 'ALL STOCK')} (Baris {data.get('row')})"
                owner = (data.get("owner") or "").strip()
                form_content, owner, sales = _resolve_fallback_form_and_contact(form_content, owner, sales)
                return (sheet_info, form_content, owner, "") if return_form else sheet_info
    except Exception as e:
        print(f"⚠️ Error query slow moving sheet: {e}")

    # Fallback cek Consignment PHOTO STUDIO jika di Slow Moving tidak terdata
    try:
        res_alt = requests.post(APPS_SCRIPT_CONSIGNMENT_URL, json={"action": "query_sku", "sheet_name": "PHOTO STUDIO", "sku": canonical_sku}, timeout=15)
        if res_alt.status_code == 200:
            data_alt = res_alt.json()
            if data_alt.get("status") == "success" and data_alt.get("row"):
                sheet_info = f"{data_alt.get('tab_name', 'PHOTO STUDIO')} (Baris {data_alt.get('row')})"
                form_content = (data_alt.get("form") or "").strip()
                owner = (data_alt.get("owner") or "").strip()
                sales = (data_alt.get("sales") or "").strip()
                form_content, owner, sales = _resolve_fallback_form_and_contact(form_content, owner, sales)
                return (sheet_info, form_content, owner, sales) if return_form else sheet_info
    except Exception:
        pass

    # Fallback cek Consignment PHOTO OWNER jika masih belum ketemu
    try:
        res_alt_po = requests.post(APPS_SCRIPT_CONSIGNMENT_URL, json={"action": "query_sku", "sheet_name": "PHOTO OWNER", "sku": canonical_sku}, timeout=15)
        if res_alt_po.status_code == 200:
            data_alt_po = res_alt_po.json()
            if data_alt_po.get("status") == "success" and data_alt_po.get("row"):
                sheet_info = f"{data_alt_po.get('tab_name', 'PHOTO OWNER')} (Baris {data_alt_po.get('row')})"
                form_content = (data_alt_po.get("form") or "").strip()
                owner = (data_alt_po.get("owner") or "").strip()
                sales = (data_alt_po.get("sales") or "").strip()
                form_content, owner, sales = _resolve_fallback_form_and_contact(form_content, owner, sales)
                return (sheet_info, form_content, owner, sales) if return_form else sheet_info
    except Exception:
        pass

    form_content, owner, sales = _resolve_fallback_form_and_contact(form_content, owner, sales)
    return (sheet_info, form_content, owner, sales) if return_form else sheet_info

def parse_repost_chat(message_text):
    """
    Memvalidasi dan mengekstrak perintah chat REPOST:
    Format yang didukung:
    1. REPOST / [KODE]
    2. REPOST [KODE]
    Mendukung SKU dengan karakter garis miring (misal 5720232/4642909).
    Bebas huruf besar/kecil (case-insensitive).
    """
    if not message_text:
        return None

    clean_text = message_text.strip()
    m = re.match(r'^(repost|re-post|re\s+post)\b\s*(.*)$', clean_text, re.IGNORECASE)
    if not m:
        return None

    rest = m.group(2).strip()
    if not rest:
        return None

    rest = rest.lstrip(':/- \t')

    if not rest:
        return None

    spaced_parts = [p.strip() for p in re.split(r'\s+/\s+', rest) if p.strip()]
    if len(spaced_parts) > 1:
        code = "/".join(spaced_parts).strip()
    else:
        code = rest.strip()

    code = clean_sku_string(code).upper()
    if not code:
        return None

    return {
        "command_type": "REPOST",
        "code": code
    }

def parse_download_foto_chat(message_text):
    """
    Memvalidasi dan mengekstrak perintah chat DOWNLOAD FOTO:
    Format trigger yang didukung:
    1. FOTO [SKU] (contoh: 'foto 2034349', 'FOTO CPO-240626-02')
    2. FOTO / [SKU] atau FOTO: [SKU]
    3. DOWNLOAD FOTO [SKU]
    Mendukung SKU dengan karakter garis miring (misal 5720232/4642909) atau strip.
    Bebas huruf besar/kecil (case-insensitive).
    """
    if not message_text:
        return None

    clean_text = message_text.strip()
    m = re.match(r'^(?:download\s+)?foto\b\s*[:/]?\s*(.*)$', clean_text, re.IGNORECASE)
    if not m:
        return None

    rest = m.group(1).strip()
    if not rest:
        return {
            "command_type": "DOWNLOAD_FOTO_EMPTY",
            "code": ""
        }

    if rest.startswith('/'):
        rest = rest.lstrip('/ \t')

    if not rest:
        return {
            "command_type": "DOWNLOAD_FOTO_EMPTY",
            "code": ""
        }

    spaced_parts = [p.strip() for p in re.split(r'\s+/\s+', rest) if p.strip()]
    if len(spaced_parts) > 1:
        code = "/".join(spaced_parts).strip()
    else:
        code = rest.strip()

    code = clean_sku_string(code).upper()
    if not code:
        return None

    return {
        "command_type": "DOWNLOAD_FOTO",
        "code": code
    }

def format_tanggal_indonesia():
    hari = ["Minggu", "Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu"]
    bulan = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", 
             "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
    now = datetime.now(WIB)
    nama_hari = hari[int(now.strftime("%w"))]
    tgl = now.day
    nama_bulan = bulan[now.month]
    tahun = now.year
    return f"{nama_hari}, {tgl} {nama_bulan} {tahun}"

def is_bot_report_message(text):
    """
    Mendeteksi apakah pesan merupakan laporan konfirmasi atau notifikasi sistem bot IDWX,
    sehingga tidak boleh diproses sebagai perintah baru atau dimasukkan ke draft Foto Studio.
    """
    if not text:
        return False
    lower = text.lower()
    report_keywords = [
        "laporan takedown",
        "laporan sold",
        "laporan on hold",
        "laporan on_hold",
        "laporan reprice",
        "laporan repost",
        "identifikasi jam tangan",
        "identifikasi gagal",
        "produk tidak ditemukan",
        "tidak ada sesi identifikasi",
        "gagal memproses perintah idwx",
        "foto produk blogspot",
        "foto blogspot tidak ditemukan",
        "aksi cepat (balas pesan ini)",
    ]
    if any(kw in lower for kw in report_keywords):
        return True

    # Cek format pembatas bot dan kata kunci pendukung
    if "━━━━━━━━━━━━━━━━━━" in text:
        if any(marker in lower for marker in ["kode / sku", "diupdate oleh", "shopify:", "blogspot:", "spreadsheet"]):
            return True

    return False

def is_valid_foto_studio_caption(caption, image_url):
    """
    Memvalidasi apakah pesan adalah input jam baru Foto Studio:
    1. WAJIB melampirkan foto/gambar (image_url harus ada).
    2. Menolak pesan laporan/notifikasi bot IDWX.
    3. Menghapus URL/link sebelum memeriksa garis miring pemisah (agar URL tidak disangka format jam).
    4. Setelah URL dihapus, harus ada pemisah '/' dengan minimal 2 bagian (contoh: [Nama Jam] / [SN / Owner]).
    5. Nama produk (bagian pertama) tidak boleh berisikan kata-kata obrolan, meeting, briefing, pengumuman, dll.
    6. Bagian pertama (nama jam) tidak boleh memuat baris baru (\n atau \r) dan panjang 3-80 karakter.
    """
    if not image_url or not caption:
        return False

    # Filter mutlak: Laporan atau notifikasi bot IDWX tidak boleh masuk ke History Foto Studio
    if is_bot_report_message(caption):
        return False

    # Hapus URL dari caption agar karakter '/' di http://, https://, link meet dll tidak dihitung
    clean_text = re.sub(r'https?://\S+', '', caption).strip()
    if not clean_text or "/" not in clean_text:
        return False

    # Filter kata-kata obrolan / meeting / pengumuman yang jelas bukan jam tangan
    ignored_keywords = [
        "meeting", "briefing", "google meet", "zoom", "teams", "selamat pagi", "selamat siang",
        "selamat sore", "selamat malam", "terima kasih", "thank you", "jadwal", "agenda",
        "video call", "joining info", "reminder", "laporan takedown", "laporan sold",
        "laporan reprice", "laporan repost", "laporan on hold", "identifikasi jam tangan",
        "identifikasi gagal", "shopify:", "blogspot:", "spreadsheet ("
    ]
    lower_text = clean_text.lower()
    for kw in ignored_keywords:
        if kw in lower_text:
            return False

    # Split berdasarkan '/'
    parts = [p.strip() for p in clean_text.split('/') if p.strip()]
    if len(parts) < 2:
        return False

    # Bagian pertama adalah nama jam/model:
    # 1. Tidak boleh memuat karakter baris baru (\n atau \r) karena nama jam tangan ditulis dalam satu baris sebelum '/'
    # 2. Panjang nama jam minimal 3 dan maksimal 80 karakter
    if "\n" in parts[0] or "\r" in parts[0]:
        return False

    if len(parts[0]) < 3 or len(parts[0]) > 80:
        return False

    return True

def ekstraksi_serial_number(caption):
    """
    Mengekstrak Serial Number jam tangan dari caption.
    Aturan:
    - Bersihkan link / URL terlebih dahulu
    - Abaikan kata keterangan umum (box, pinjem, pak, omni, dll)
    - Abaikan bulan / tahun
    - Serial number wajib memuat setidaknya satu digit/angka (anti nama orang/staf/domain)
    """
    clean_caption = re.sub(r'https?://\S+', '', caption).strip()
    parts = [p.strip() for p in clean_caption.split('/') if p.strip()]
    if not parts:
        return "INPUT-MANUAL"

    for part in parts:
        clean = part.strip()
        if re.search(r'\b(pinjem|box|pak|omni|pt|dial|satin|jubilee|besi|gold)\b', clean, re.IGNORECASE):
            continue
        if re.search(r'\b(jan|feb|mar|apr|may|mei|jun|jul|aug|agu|sep|oct|okt|nov|dec|des)\b|\b(19\d{2}|20\d{2})\b', clean, re.IGNORECASE):
            continue
        # Harus memuat angka (anti nama orang/staf) dan panjang 2-24 karakter
        if re.match(r'^[A-Z0-9\/-]{2,24}$', clean, re.IGNORECASE) and re.search(r'\d', clean):
            return clean.upper()

    if len(parts) >= 3:
        cand = parts[2].strip()
        if not re.search(r'\b(19\d{2}|20\d{2})\b', cand) and re.search(r'\d', cand):
            return cand.upper()

    return "INPUT-MANUAL"

def normalize_blogger_image_url(url, original_res=False):
    """
    Memastikan URL gambar Blogger memiliki parameter resolusi tinggi:
    - original_res=True  -> resolusi asli/penuh (/s0/ atau =s0) tanpa kompresi downscale (untuk fitur FOTO / download).
    - original_res=False -> resolusi tinggi (/s1600/ atau =s0) untuk lampiran laporan status ringan.
    """
    if not url:
        return None
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    size_seg = "s0" if original_res else "s1600"
    if 'blogger.googleusercontent.com/img/b/' in url:
        if re.search(r'/(?:s\d+|w\d+-h\d+[^/]*)/([^/]+)$', url):
            url = re.sub(r'/(?:s\d+|w\d+-h\d+[^/]*)/([^/]+)$', rf'/{size_seg}/\1', url)
        elif not re.search(rf'/{size_seg}/([^/]+)$', url):
            url = re.sub(r'/([^/]+)$', rf'/{size_seg}/\1', url)
    elif 'googleusercontent.com' in url or 'bp.blogspot.com' in url:
        if re.search(r'/(?:s\d+|w\d+-h\d+[^/]*)/([^/]+)$', url):
            url = re.sub(r'/(?:s\d+|w\d+-h\d+[^/]*)/([^/]+)$', rf'/{size_seg}/\1', url)
        elif re.search(r'=(?:s\d+|w\d+-h\d+)[^/]*$', url):
            url = re.sub(r'=(?:s\d+|w\d+-h\d+)[^/]*$', '=s0', url)
        elif original_res and '/img/a/' in url and '=' not in url.rsplit('/', 1)[-1]:
            url = url + '=s0'
    return url

def is_image_url_accessible(url, timeout=5):
    """
    Memeriksa apakah URL gambar aman (anti-SSRF) dan mengembalikan HTTP 200 OK sehingga aman dikirim via Green API.
    """
    if not is_safe_media_url(url):
        return False
    # Fast path: URL dari hostname resmi CDN Google / Blogspot / Shopify dijamin valid
    host = (urlparse(url.strip()).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in ("googleusercontent.com", "bp.blogspot.com", "cdn.shopify.com")):
        return True
    try:
        r = requests.head(url, timeout=timeout, allow_redirects=False)
        if r.status_code == 200:
            return True
        if r.status_code in [400, 404]:
            return False
        # Server yang menolak HEAD dicoba via GET stream terbatas (tanpa redirect liar)
        r_get = requests.get(url, stream=True, timeout=timeout, allow_redirects=False)
        try:
            return r_get.status_code == 200
        finally:
            if callable(getattr(r_get, "close", None)):
                r_get.close()
    except Exception as e:
        print(f"⚠️ Cek akses gambar ({url[:60]}...): {sanitize_error_message(e)}")
        return False

def extract_first_image_from_post(post):
    """
    Memastikan mengambil gambar PERTAMA dari postingan di Blogspot
    berdasarkan urutan dokumen HTML (tampilan paling atas artikel).
    """
    if not post:
        return None

    # 1. Prioritaskan parsing konten HTML agar 100% sesuai urutan gambar paling atas
    content = post.get("content", "")
    if content:
        try:
            soup = BeautifulSoup(content, 'html.parser')
            first_img = soup.find('img')
            if first_img and 'src' in first_img.attrs:
                raw_url = first_img['src'].strip()
                # Cek jika img dibungkus oleh tag <a> (biasanya link resolusi tinggi bawaan Blogger)
                parent_a = first_img.find_parent('a')
                if parent_a and 'href' in parent_a.attrs:
                    href = parent_a['href'].strip()
                    if re.search(r'\.(jpg|jpeg|png|webp)($|\?)', href, re.IGNORECASE) or 'googleusercontent.com' in href or 'bp.blogspot.com' in href:
                        raw_url = href

                return normalize_blogger_image_url(raw_url)
        except Exception as e:
            print(f"⚠️ Error parsing HTML untuk gambar pertama: {e}")

        # Fallback regex untuk tag <img> pertama dalam HTML jika parser ada kendala
        img_match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', content, re.IGNORECASE)
        if img_match:
            return normalize_blogger_image_url(img_match.group(1).strip())

    # 2. Fallback terakhir: Cek field images bawaan Blogger API jika konten HTML tidak memuat tag <img>
    images = post.get("images", [])
    if images and isinstance(images, list) and len(images) > 0:
        first_img = images[0]
        url = first_img.get("url") if isinstance(first_img, dict) else first_img
        if url:
            return normalize_blogger_image_url(url)

    return None

def extract_all_images_from_post(post):
    """
    Mengekstrak seluruh URL gambar beresolusi asli/penuh (high-resolution original: /s0/ atau =s0)
    dari postingan Blogspot berdasarkan urutan tampilan di artikel HTML.
    """
    if not post:
        return []

    image_urls = []
    content = post.get("content", "")

    if content:
        try:
            soup = BeautifulSoup(content, 'html.parser')
            for img in soup.find_all('img'):
                if 'src' in img.attrs:
                    raw_url = img['src'].strip()
                    parent_a = img.find_parent('a')
                    if parent_a and 'href' in parent_a.attrs:
                        href = parent_a['href'].strip()
                        if re.search(r'\.(jpg|jpeg|png|webp)($|\?)', href, re.IGNORECASE) or 'googleusercontent.com' in href or 'bp.blogspot.com' in href:
                            raw_url = href

                    norm_url = normalize_blogger_image_url(raw_url, original_res=True)
                    if norm_url and norm_url not in image_urls:
                        image_urls.append(norm_url)
        except Exception as e:
            print(f"⚠️ Error parsing HTML untuk semua gambar: {e}")

    # Fallback jika dari HTML tidak ditemukan atau untuk melengkapi: cek field images Blogger API
    api_images = post.get("images", [])
    if isinstance(api_images, list):
        for img_obj in api_images:
            url = img_obj.get("url") if isinstance(img_obj, dict) else img_obj
            if url:
                norm_url = normalize_blogger_image_url(str(url).strip(), original_res=True)
                if norm_url and norm_url not in image_urls:
                    image_urls.append(norm_url)

    return image_urls

def extract_shopify_image_url(product_node):
    """
    Mengekstrak URL gambar utama dari node produk Shopify.
    Mendukung featuredImage dan images edges.
    """
    if not product_node or not isinstance(product_node, dict):
        return None
    # 1. featuredImage
    feat = product_node.get("featuredImage")
    if feat and isinstance(feat, dict) and feat.get("url"):
        return feat["url"].strip()
    # 2. images edges
    images_edges = product_node.get("images", {}).get("edges", [])
    if images_edges and len(images_edges) > 0:
        first_img = images_edges[0].get("node", {}).get("url")
        if first_img:
            return first_img.strip()
    return None

def get_shopify_image_by_sku(sku, blogger_post=None):
    """
    Mencari produk di Shopify dan mengambil URL fotonya.
    """
    if not sku:
        return None
    try:
        matched_product, _, _ = find_shopify_product_and_variant(sku, blogger_post=blogger_post)
        if matched_product:
            url = extract_shopify_image_url(matched_product)
            if url:
                print(f"🛍️ Ditemukan foto jam tangan dari Shopify: {url}")
                return url
    except Exception as e:
        print(f"⚠️ Error ambil foto dari Shopify untuk SKU '{sku}': {e}")
    return None

def get_watch_photo_url(post=None, sku=None, shopify_product=None, fallback_url=None):
    """
    Mendapatkan URL foto jam tangan dengan strategi prioritas:
    1. Foto pertama Blogspot (dinormalisasi resolusi tinggi & diverifikasi HTTP 200)
    2. Jika Blogspot tidak ada / gagal diakses -> Ambil foto dari Shopify
    3. Jika masih belum ada -> Cek fallback_url (misal URL foto dari Google Sheets)
    """
    # 1. Prioritas Utama: Blogspot
    if post:
        blog_img = extract_first_image_from_post(post)
        if blog_img:
            norm_blog_img = normalize_blogger_image_url(blog_img)
            if is_image_url_accessible(norm_blog_img):
                print(f"📸 Foto jam tangan valid dari Blogspot: {norm_blog_img}")
                return norm_blog_img
            else:
                print(f"⚠️ Foto Blogspot ({norm_blog_img}) mengembalikan error HTTP. Fallback mengambil foto dari Shopify...")
        else:
            print(f"ℹ️ Postingan Blogspot tidak memuat gambar. Mengambil foto dari Shopify...")

    # 2. Prioritas Kedua: Shopify
    shopify_img = None
    if shopify_product:
        shopify_img = extract_shopify_image_url(shopify_product)

    if not shopify_img and sku:
        print(f"🔍 Mencari foto jam tangan di Shopify untuk SKU: '{sku}'...")
        shopify_img = get_shopify_image_by_sku(sku, blogger_post=post)

    if shopify_img and is_image_url_accessible(shopify_img):
        print(f"📸 Foto jam tangan berhasil diambil dari Shopify: {shopify_img}")
        return shopify_img

    # 3. Fallback: URL cadangan (misal dari Spreadsheet)
    if fallback_url:
        norm_fb = normalize_blogger_image_url(fallback_url)
        if is_image_url_accessible(norm_fb):
            print(f"📸 Foto jam tangan diambil dari fallback Spreadsheet: {norm_fb}")
            return norm_fb

    print(f"⚠️ Tidak dapat menemukan foto jam tangan yang valid dari Blogspot maupun Shopify untuk SKU '{sku}'.")
    return None

def kirim_balasan_wa(chat_id, pesan_text, image_url=None, sku=None, blogger_post=None, shopify_product=None, fallback_url=None):
    if not GREEN_API_ID_INSTANCE or not GREEN_API_API_TOKEN or "xxxx" in GREEN_API_ID_INSTANCE:
        return
    try:
        # Tentukan URL foto yang valid
        final_image_url = None
        if image_url:
            norm_url = normalize_blogger_image_url(image_url)
            if is_image_url_accessible(norm_url):
                final_image_url = norm_url
            else:
                print(f"⚠️ URL gambar ({norm_url}) tidak dapat diakses. Mencari alternatif foto...")

        # Jika belum dapat foto yang valid, cari otomatis via get_watch_photo_url
        if not final_image_url and (sku or blogger_post or shopify_product or fallback_url):
            final_image_url = get_watch_photo_url(
                post=blogger_post,
                sku=sku,
                shopify_product=shopify_product,
                fallback_url=fallback_url
            )

        sent_image = False
        if final_image_url:
            # Batasi caption maksimal 1024 karakter sesuai limit Green API sendFileByUrl
            caption_wa = pesan_text if len(pesan_text) <= 1024 else pesan_text[:1020] + "..."
            url_file = f"https://api.green-api.com/waInstance{GREEN_API_ID_INSTANCE}/sendFileByUrl/{GREEN_API_API_TOKEN}"
            payload_file = {
                "chatId": chat_id,
                "urlFile": final_image_url,
                "fileName": "watch.jpg",
                "caption": caption_wa
            }
            res = requests.post(url_file, json=payload_file, timeout=20)
            id_message = None
            if res.status_code == 200:
                try:
                    id_message = res.json().get("idMessage")
                    if id_message:
                        register_sent_message_id(id_message)
                except Exception:
                    id_message = None
                print(f"📷 Green API menerima sendFileByUrl (idMessage: {id_message}, URL: {final_image_url})")

                # Verifikasi status pengiriman jika ada idMessage
                is_failed = False
                if id_message:
                    time.sleep(1.5)
                    try:
                        url_msg = f"https://api.green-api.com/waInstance{GREEN_API_ID_INSTANCE}/getMessage/{GREEN_API_API_TOKEN}"
                        check_res = requests.post(url_msg, json={"chatId": chat_id, "idMessage": id_message}, timeout=5)
                        if check_res.status_code == 200:
                            msg_info = check_res.json()
                            status_msg = msg_info.get("statusMessage")
                            if status_msg == "failed":
                                is_failed = True
                                print(f"⚠️ Green API sendFileByUrl gagal terkirim (statusMessage: failed, idMessage: {id_message})")
                    except Exception as e_ch:
                        print(f"ℹ️ Verifikasi Green API getMessage: {e_ch}")

                if not is_failed:
                    sent_image = True
                    print(f"📷 Berhasil mengirim feedback WA beserta foto jam tangan ke {chat_id}")
                    # Jika ada teks panjang yang terpotong karena batas caption 1024 karakter, kirim sambungannya
                    if len(pesan_text) > 1024:
                        sisa_pesan = "..." + pesan_text[1020:]
                        url_txt = f"https://api.green-api.com/waInstance{GREEN_API_ID_INSTANCE}/sendMessage/{GREEN_API_API_TOKEN}"
                        res_cont = requests.post(url_txt, json={"chatId": chat_id, "message": sisa_pesan}, timeout=10)
                        if res_cont.status_code == 200:
                            try:
                                id_cont = res_cont.json().get("idMessage")
                                if id_cont:
                                    register_sent_message_id(id_cont)
                            except Exception:
                                pass
            else:
                print(f"⚠️ Green API sendFileByUrl gagal (Status {res.status_code}): {res.text}.")

            # Coba cadangan foto dari Shopify jika percobaan pertama gagal
            if not sent_image:
                shopify_backup = None
                if sku:
                    shopify_backup = get_shopify_image_by_sku(sku, blogger_post=blogger_post)
                if shopify_backup and shopify_backup != final_image_url and is_image_url_accessible(shopify_backup):
                    print(f"🔄 Mencoba mengirim ulang feedback dengan foto cadangan dari Shopify: {shopify_backup}")
                    payload_file["urlFile"] = shopify_backup
                    res_backup = requests.post(url_file, json=payload_file, timeout=20)
                    if res_backup.status_code == 200:
                        try:
                            id_backup = res_backup.json().get("idMessage")
                            if id_backup:
                                register_sent_message_id(id_backup)
                        except Exception:
                            pass
                        print(f"📷 Berhasil mengirim feedback WA beserta foto cadangan Shopify ke {chat_id}")
                        sent_image = True
                        if len(pesan_text) > 1024:
                            sisa_pesan = "..." + pesan_text[1020:]
                            url_txt = f"https://api.green-api.com/waInstance{GREEN_API_ID_INSTANCE}/sendMessage/{GREEN_API_API_TOKEN}"
                            res_cont2 = requests.post(url_txt, json={"chatId": chat_id, "message": sisa_pesan}, timeout=10)
                            if res_cont2.status_code == 200:
                                try:
                                    id_cont2 = res_cont2.json().get("idMessage")
                                    if id_cont2:
                                        register_sent_message_id(id_cont2)
                                except Exception:
                                    pass
                    else:
                        print(f"⚠️ Kirim foto cadangan Shopify juga gagal: {res_backup.text}")

        # Fallback ke pesan teks biasa HANYA jika semua percobaan pengiriman gambar gagal
        if not sent_image:
            print(f"⚠️ Mengirim feedback dalam format teks biasa...")
            url = f"https://api.green-api.com/waInstance{GREEN_API_ID_INSTANCE}/sendMessage/{GREEN_API_API_TOKEN}"
            payload = {"chatId": chat_id, "message": pesan_text}
            res_txt = requests.post(url, json=payload, timeout=10)
            if res_txt.status_code == 200:
                try:
                    id_txt = res_txt.json().get("idMessage")
                    if id_txt:
                        register_sent_message_id(id_txt)
                except Exception:
                    pass
                print(f"💬 Berhasil mengirim feedback pesan teks ke {chat_id}")
            else:
                print(f"⚠️ Gagal kirim pesan teks ke Green API (Status {res_txt.status_code}): {res_txt.text}")
    except Exception as e:
        print(f"⚠️ Gagal kirim balasan WA: {e}")

def kirim_semua_foto_wa(chat_id, image_urls, sku, post_title=""):
    """
    Mengirim seluruh foto produk ke chat WhatsApp via Green API sendFileByUrl.
    """
    if not GREEN_API_ID_INSTANCE or not GREEN_API_API_TOKEN or "xxxx" in GREEN_API_ID_INSTANCE:
        return 0

    if not image_urls:
        return 0

    url_file = f"https://api.green-api.com/waInstance{GREEN_API_ID_INSTANCE}/sendFileByUrl/{GREEN_API_API_TOKEN}"
    success_count = 0
    total = len(image_urls)
    clean_sku = clean_sku_string(sku)

    # 1. Kirim pesan pengantar terlebih dahulu
    pesan_header = (
        f"📸 *FOTO PRODUK BLOGSPOT*\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🔢 *Kode / SKU:* {clean_sku}\n"
        f"⌚ *Judul:* {post_title or '-'}\n"
        f"🖼️ *Jumlah Foto:* {total} lembar\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"_Mengirim {total} foto ke WhatsApp..._"
    )
    url_txt = f"https://api.green-api.com/waInstance{GREEN_API_ID_INSTANCE}/sendMessage/{GREEN_API_API_TOKEN}"
    try:
        res_hdr = requests.post(url_txt, json={"chatId": chat_id, "message": pesan_header}, timeout=10)
        if res_hdr.status_code == 200:
            try:
                id_hdr = res_hdr.json().get("idMessage")
                if id_hdr:
                    register_sent_message_id(id_hdr)
            except Exception:
                pass
    except Exception as e:
        print(f"⚠️ Gagal kirim pesan pengantar foto: {e}")

    # 2. Kirim setiap foto ke WhatsApp (prioritas resolusi asli /s0/ atau =s0, fallback ke /s2000/ -> /s1600/ jika gagal)
    for idx, img_url in enumerate(image_urls, 1):
        try:
            caption_img = f"📸 *{clean_sku}* ({idx}/{total})\n{post_title}" if idx == 1 else f"📸 *{clean_sku}* ({idx}/{total})"
            high_res_url = normalize_blogger_image_url(img_url, original_res=True) or img_url
            candidate_urls = [high_res_url]
            if '/s0/' in high_res_url:
                candidate_urls.append(high_res_url.replace('/s0/', '/s2000/'))
                candidate_urls.append(high_res_url.replace('/s0/', '/s1600/'))
            elif high_res_url.endswith('=s0'):
                candidate_urls.append(high_res_url[:-3] + '=s2000')
                candidate_urls.append(high_res_url[:-3] + '=s1600')

            sent_this_img = False
            for cand_url in candidate_urls:
                payload_file = {
                    "chatId": chat_id,
                    "urlFile": cand_url,
                    "fileName": f"{clean_sku}_{idx}.jpg",
                    "caption": caption_img[:1024]
                }
                res = requests.post(url_file, json=payload_file, timeout=30)
                if res.status_code == 200:
                    try:
                        id_img = res.json().get("idMessage")
                        if id_img:
                            register_sent_message_id(id_img)
                    except Exception:
                        pass
                    success_count += 1
                    sent_this_img = True
                    print(f"   📷 WA Foto [{idx}/{total}] terkirim ke {chat_id}")
                    break
                else:
                    print(f"   ⚠️ WA Foto [{idx}/{total}] gagal pada {cand_url[:60]}... (Status {res.status_code}): {res.text[:150]}")
            if not sent_this_img:
                print(f"   ❌ WA Foto [{idx}/{total}] gagal terkirim dari seluruh kandidat resolusi.")
            time.sleep(0.5)
        except Exception as e:
            print(f"   ⚠️ Error kirim foto [{idx}/{total}] ke WA: {e}")

    return success_count

def extract_takedown_description_from_post(post):
    """
    Mengekstrak teks deskripsi spesifikasi jam tangan dari postingan Blogspot
    (Judul, Ref, Size, Box & Paper, Condition, Price, Code, Last Post).
    Mengabaikan data internal seperti Assets GDrive, Order Received, Form, dan Notes.
    """
    if not post:
        return ""

    content = post.get("content", "")
    if not content:
        return post.get("title", "")

    raw_text = ""
    try:
        soup = BeautifulSoup(content, "html.parser")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for tag in soup.find_all(["div", "p", "li", "ul", "h1", "h2", "h3", "h4", "hr", "table", "tr"]):
            tag.insert_before("\n")
            tag.insert_after("\n")

        raw_text = soup.get_text()
    except Exception:
        pass

    if not isinstance(raw_text, str) or not raw_text.strip():
        raw_text = re.sub(r'<br\s*/?>', '\n', content, flags=re.IGNORECASE)
        raw_text = re.sub(r'</?(?:div|p|li|ul|h[1-6]|hr|table|tr)[^>]*>', '\n', raw_text, flags=re.IGNORECASE)
        raw_text = re.sub(r'<[^>]+>', '', raw_text)

    raw_lines = [re.sub(r'[\xa0\s]+', ' ', line.strip()).strip() for line in raw_text.split("\n") if line.strip()]

    stop_patterns = [
        r'^assets?\b',
        r'^order\s+received\b',
        r'^form\b',
        r'^notes?\b',
        r'^nama\s*:',
        r'^no\s*hp\s*:',
        r'^instagram\s*:',
        r'^[=\-_]{3,}$',
        r'^https?://'
    ]

    desc_lines = []
    for line in raw_lines:
        clean_line = line.strip()
        if not clean_line:
            continue
        # Berhenti jika mencapai data internal/link Drive/form
        if any(re.search(pat, clean_line, re.IGNORECASE) for pat in stop_patterns):
            break
        desc_lines.append(clean_line)

    if not desc_lines:
        return post.get("title", "")

    return "\n".join(desc_lines)

def extract_description_from_shopify_html(desc_html, title=""):
    """
    Mengekstrak teks deskripsi spesifikasi jam tangan dari descriptionHtml Shopify
    ketika postingan Blogspot sudah tidak tersedia (misal sudah di Trash sejak On Hold).
    """
    if not desc_html:
        return title or ""

    clean_html = re.sub(r'<!--.*?-->', '', desc_html, flags=re.DOTALL)
    raw_text = ""
    try:
        soup = BeautifulSoup(clean_html, "html.parser")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for tag in soup.find_all(["div", "p", "li", "ul", "h1", "h2", "h3", "h4", "hr", "table", "tr"]):
            tag.insert_before("\n")
            tag.insert_after("\n")

        raw_text = soup.get_text()
    except Exception:
        pass

    if not isinstance(raw_text, str) or not raw_text.strip():
        raw_text = re.sub(r'<br\s*/?>', '\n', clean_html, flags=re.IGNORECASE)
        raw_text = re.sub(r'</?(?:div|p|li|ul|h[1-6]|hr|table|tr)[^>]*>', '\n', raw_text, flags=re.IGNORECASE)
        raw_text = re.sub(r'<[^>]+>', '', raw_text)

    raw_lines = [re.sub(r'[\xa0\s]+', ' ', line.strip()).strip() for line in raw_text.split("\n") if line.strip()]

    stop_patterns = [
        r'^assets?\b',
        r'^order\s+received\b',
        r'^form\b',
        r'^notes?\b',
        r'^nama\s*:',
        r'^no\s*hp\s*:',
        r'^instagram\s*:',
        r'^[=\-_]{3,}$',
        r'^https?://'
    ]

    desc_lines = []
    for line in raw_lines:
        clean_line = line.strip()
        if not clean_line:
            continue
        if any(re.search(pat, clean_line, re.IGNORECASE) for pat in stop_patterns):
            break
        desc_lines.append(clean_line)

    if not desc_lines:
        return title or ""

    return "\n".join(desc_lines)

# ==============================================================================
# 3. BLOGGER SERVICE & REPRICE LOGIC
# ==============================================================================
def get_blogger_service():
    global BLOGGER_SERVICE
    if BLOGGER_SERVICE:
        return BLOGGER_SERVICE
    if not GCP_REFRESH_TOKEN or not GCP_CLIENT_ID or not GCP_CLIENT_SECRET:
        return None
    try:
        creds = Credentials(
            token=None,
            refresh_token=GCP_REFRESH_TOKEN,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=GCP_CLIENT_ID,
            client_secret=GCP_CLIENT_SECRET
        )
        BLOGGER_SERVICE = build('blogger', 'v3', credentials=creds, cache_discovery=False)
        return BLOGGER_SERVICE
    except Exception as e:
        print(f"⚠️ Error inisialisasi Blogger service: {e}")
        return None

def clean_sku_string(sku_str):
    """
    Membersihkan string SKU dari input WhatsApp:
    - Membuang teks di dalam kurung: misal '1Y53F376 (Omniluxe)' -> '1Y53F376'
    - Menghapus spasi dan tanda baca berlebih di ujung
    """
    if not sku_str:
        return ""
    cleaned = re.sub(r'\(.*?\)', '', str(sku_str))
    cleaned = cleaned.replace('\n', ' ').replace('\r', ' ')
    return cleaned.strip(" \t\n\r.,-:")

def extract_post_sku_details(post):
    """
    Mengekstrak rincian kode/SKU dan nomor referensi dari postingan Blogspot.
    Mengembalikan dict:
    - shopify_sku: dari 'SKU Shopify: ...'
    - base_sku: dari 'Code: ...'
    - owner: dari 'Code: ... (owner)'
    - resolved_sku: shopify_sku if shopify_sku else base_sku
    - ref_number: dari 'Ref. ...' (untuk safety guard anti-collision)
    - title: judul postingan
    - content: isi HTML postingan
    """
    if not post:
        return {"shopify_sku": None, "base_sku": None, "owner": None, "resolved_sku": None, "ref_number": None, "title": "", "content": ""}
    content = post.get("content", "")
    title = post.get("title", "")

    shopify_sku = None
    base_sku = None
    owner = None
    ref_number = None

    # 1. Regex langsung pada HTML
    m_shop = re.search(r'SKU\s*Shopify\s*:\s*(?:<[^>]+>|\s|&nbsp;)*([\w\-\/\.]+)', content, re.IGNORECASE)
    if m_shop:
        shopify_sku = m_shop.group(1).strip()

    m_code = re.search(r'(?:\b|>)Code\s*:\s*(?:<[^>]+>|\s|&nbsp;)*([\w\-\/\.]+)', content, re.IGNORECASE)
    if m_code:
        base_sku = m_code.group(1).strip()

    m_owner = re.search(r'(?:\b|>)Code\s*:\s*(?:<[^>]+>|\s|&nbsp;)*[\w\-\/\.]+(?:<[^>]+>|\s|&nbsp;)*\((.*?)\)', content, re.IGNORECASE)
    if m_owner:
        owner = m_owner.group(1).strip()

    m_ref = re.search(r'(?:\b|>)Ref\.?\s*:\s*(?:<[^>]+>|\s|&nbsp;)*([\w\-\/\.]+)', content, re.IGNORECASE)
    if not m_ref:
        m_ref = re.search(r'(?:\b|>)Ref\b\s*(?:<[^>]+>|\s|&nbsp;)*\.?\s*([\w\-\/\.]+)', content, re.IGNORECASE)
    if m_ref:
        ref_number = m_ref.group(1).strip()

    # 2. Fallback via strip_html_to_text
    if not shopify_sku or not base_sku or not ref_number:
        try:
            text = strip_html_to_text(content)
            lines = [l.strip() for l in text.splitlines() if l.strip()]
            for line in lines:
                if not shopify_sku:
                    sm = re.search(r'^SKU\s*Shopify\s*:\s*([\w\-\/\.]+)', line, re.IGNORECASE)
                    if sm:
                        shopify_sku = sm.group(1).strip()
                if not base_sku:
                    cm = re.search(r'^Code\s*:\s*([\w\-\/\.]+)', line, re.IGNORECASE)
                    if cm:
                        base_sku = cm.group(1).strip()
                        om = re.search(r'\((.*?)\)', line)
                        if om and not owner:
                            owner = om.group(1).strip()
                if not ref_number:
                    rm = re.search(r'^Ref\.?\s*:\s*([\w\-\/\.]+)', line, re.IGNORECASE)
                    if not rm:
                        rm = re.search(r'^Ref\b\s*\.?\s*([\w\-\/\.]+)', line, re.IGNORECASE)
                    if rm:
                        ref_number = rm.group(1).strip()
        except Exception:
            pass

    resolved_sku = shopify_sku if shopify_sku else base_sku
    return {
        "shopify_sku": shopify_sku,
        "base_sku": base_sku,
        "owner": owner,
        "resolved_sku": resolved_sku,
        "ref_number": ref_number,
        "title": title,
        "content": content
    }

def extract_sku_from_blogger_post(post):
    """
    Mengekstrak SKU dan nama owner dari isi postingan Blogspot jika ada.
    Jika postingan memiliki catatan 'SKU Shopify: [sku]', SKU tersebut diutamakan sebagai canonical SKU.
    """
    if not post:
        return None, None
    details = extract_post_sku_details(post)
    return details.get("resolved_sku"), details.get("owner")

def check_blogger_post_sku_match(post_details, target_sku):
    """
    Memeriksa apakah postingan Blogger BENAR-BENAR memiliki Code atau SKU Shopify yang cocok dengan target_sku.
    Mengembalikan (is_match: bool, score: int, matched_via: str).
    JIKA target_sku hanya cocok sebagai nomor referensi jam tangan (misal '703' di 'Ref. 703.OM...'):
    MUTLAK DITOLAK demi mencegah false takedown!
    """
    if not post_details or not target_sku:
        return False, 0, ""

    clean_target = clean_sku_string(target_sku).upper()
    base_target = re.sub(r'-\d+$', '', clean_target).upper()

    shopify_sku = (post_details.get("shopify_sku") or "").strip().upper()
    base_sku = (post_details.get("base_sku") or "").strip().upper()
    resolved_sku = (post_details.get("resolved_sku") or "").strip().upper()
    ref_number = (post_details.get("ref_number") or "").strip().upper()

    # Kumpulkan semua kandidat SKU resmi dari postingan
    post_skus = []
    if shopify_sku:
        post_skus.append((shopify_sku, "shopify_sku", 100))
    if base_sku and base_sku != shopify_sku:
        post_skus.append((base_sku, "base_sku", 90))
    if resolved_sku and resolved_sku not in [shopify_sku, base_sku]:
        post_skus.append((resolved_sku, "resolved_sku", 85))

    best_match = False
    best_score = 0
    best_via = ""

    for p_sku, sku_type, base_weight in post_skus:
        p_base = re.sub(r'-\d+$', '', p_sku)

        # 1. Exact Match pada Code / SKU Shopify
        if p_sku == clean_target:
            score = base_weight + 50
            if score > best_score:
                best_match, best_score, best_via = True, score, f"exact_{sku_type}"

        # 2. Base SKU Match (misal target 703 vs post 703-1 atau target 703-1 vs post 703)
        elif p_base == base_target and base_target:
            score = base_weight + 30
            if score > best_score:
                best_match, best_score, best_via = True, score, f"base_counter_{sku_type}"

        # 3. Slash Part Match (misal serial movement/case)
        elif "/" in p_sku or "/" in clean_target:
            p_parts = [p.strip() for p in p_sku.split('/') if p.strip()]
            t_parts = [p.strip() for p in clean_target.split('/') if p.strip()]
            if any(tp in p_parts for tp in t_parts) or any(pp in t_parts for pp in p_parts):
                score = base_weight + 20
                if score > best_score:
                    best_match, best_score, best_via = True, score, f"slash_part_{sku_type}"

        # 4. Normalized Alphanumeric Match
        elif re.sub(r'[^A-Z0-9]', '', p_sku) == re.sub(r'[^A-Z0-9]', '', clean_target) and len(clean_target) >= 3:
            score = base_weight + 10
            if score > best_score:
                best_match, best_score, best_via = True, score, f"normalized_{sku_type}"

    # REJECTION GUARD: Jika target_sku tidak cocok dengan SKU apa pun di atas,
    # tapi ada substring match di ref_number (seperti '703' di '703.OM.6912.HR.FMC12'):
    # Ini 100% false positive! MUTLAK DITOLAK!
    if not best_match and ref_number and clean_target in ref_number:
        return False, 0, f"rejected_ref_number_collision({ref_number})"

    return best_match, best_score, best_via

def find_blogger_post_by_code(service, code, include_drafts=True, expected_title=None):
    """
    Mencari postingan Blogspot berdasarkan SKU / Code dengan Multi-Candidate Filtering ketat:
    1. Hanya menerima postingan yang Code atau SKU Shopify-nya benar-benar cocok.
    2. Menolak kecocokan palsu dari Ref. Number, teks tahun, ukuran diameter, atau harga.
    3. Memprioritaskan postingan yang merek/judulnya konsisten dengan expected_title (Shopify).
    4. Menolak postingan yang benturan merek keras (misal Blogspot HUBLOT vs Shopify FRANCK MULLER).
    5. Mengembalikan None jika tidak ada kandidat yang valid (tidak pernah return sembarang item).
    """
    if not service or not BLOG_ID or not code:
        return None
    clean_code = clean_sku_string(code)
    base_code = re.sub(r'-\d+$', '', clean_code)

    search_candidates = [clean_code]
    if base_code and base_code != clean_code:
        search_candidates.append(base_code)
    if "/" in clean_code:
        for sp in clean_code.split('/'):
            sp_clean = sp.strip()
            if sp_clean and sp_clean not in search_candidates:
                search_candidates.append(sp_clean)
    if code.strip() not in search_candidates:
        search_candidates.append(code.strip())

    matched_candidates = []
    seen_post_ids = set()

    # 1. Cari di postingan yang LIVE / Terbit
    for cand in search_candidates:
        search_queries = [cand]
        if len(cand) <= 6:
            search_queries.append(f'"{cand}"')
            search_queries.append(f'Code: {cand}')

        for q_str in search_queries:
            try:
                res = service.posts().search(blogId=BLOG_ID, q=q_str).execute()
                items = res.get("items", [])
                for item in items:
                    p_id = item.get("id")
                    if p_id in seen_post_ids:
                        continue

                    details = extract_post_sku_details(item)
                    is_match, score, matched_via = check_blogger_post_sku_match(details, clean_code)
                    if not is_match:
                        continue

                    # Evaluasi brand conflict jika expected_title diberikan
                    item_title = item.get("title", "")
                    if expected_title:
                        conflict, b1, b2 = is_brand_conflict(item_title, expected_title)
                        if conflict:
                            print(f"⚠️ Melewati postingan '{item_title}' karena benturan merek ({b1} vs {b2}) dengan '{expected_title}'")
                            continue

                        # Bonus kesesuaian kata judul
                        clean_item_t = re.sub(r'\[.*?\]', '', item_title).upper()
                        clean_exp_t = re.sub(r'\[.*?\]', '', expected_title).upper()
                        exp_words = [w for w in re.split(r'[^A-Z0-9]+', clean_exp_t) if len(w) >= 3]
                        if exp_words:
                            matched_words = [w for w in exp_words if w in clean_item_t]
                            score += int((len(matched_words) / len(exp_words)) * 50)

                    # Prioritas status LIVE
                    if str(item.get("status", "LIVE")).upper() == "LIVE":
                        score += 30

                    seen_post_ids.add(p_id)
                    matched_candidates.append({
                        "item": item,
                        "score": score,
                        "matched_via": matched_via,
                        "details": details
                    })
            except Exception as e:
                print(f"⚠️ Error search Blogger post ({q_str}): {e}")

        if matched_candidates:
            break

    if matched_candidates:
        matched_candidates.sort(key=lambda x: x["score"], reverse=True)
        best = matched_candidates[0]
        print(f"✅ Ditemukan postingan Blogspot untuk SKU '{code}': '{best['item'].get('title')}' (Skor: {best['score']}, Via: {best['matched_via']})")
        return best["item"]

    # 2. Fallback: Cari di postingan DRAFT
    if include_drafts:
        try:
            draft_res = service.posts().list(blogId=BLOG_ID, status=['DRAFT'], maxResults=50).execute()
            draft_items = draft_res.get("items", [])
            draft_candidates = []
            for item in draft_items:
                p_id = item.get("id")
                if p_id in seen_post_ids:
                    continue

                details = extract_post_sku_details(item)
                is_match, score, matched_via = check_blogger_post_sku_match(details, clean_code)
                if not is_match:
                    continue

                item_title = item.get("title", "")
                if expected_title:
                    conflict, b1, b2 = is_brand_conflict(item_title, expected_title)
                    if conflict:
                        continue

                draft_candidates.append({
                    "item": item,
                    "score": score,
                    "matched_via": matched_via,
                    "details": details
                })

            if draft_candidates:
                draft_candidates.sort(key=lambda x: x["score"], reverse=True)
                best_draft = draft_candidates[0]
                print(f"ℹ️ Ditemukan postingan Blogspot DRAFT untuk SKU '{code}': '{best_draft['item'].get('title')}'")
                return best_draft["item"]
        except Exception as e:
            print(f"⚠️ Error list Blogger drafts: {e}")

    return None

def format_published_date(published_str):
    """Mengubah format ISO published date Blogger menjadi string '24 Aug 2026'."""
    if not published_str:
        return ""
    months_en = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    try:
        clean_str = published_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean_str)
        if dt.tzinfo:
            dt = dt.astimezone(WIB)
        return f"{dt.day} {months_en[dt.month]} {dt.year}"
    except Exception:
        m = re.match(r'^(\d{4})-(\d{2})-(\d{2})', published_str)
        if m:
            yr, mo, da = int(m.group(1)), int(m.group(2)), int(m.group(3))
            return f"{da} {months_en[mo]} {yr}"
        return ""

def update_blogger_reprice(service, post, command_type, formatted_price):
    try:
        post_id = post["id"]
        current_html = post.get("content", "")
        current_labels = post.get("labels", [])

        # Ambil tanggal terakhir postingan sebelum update dilakukan
        original_published_str = post.get("published", "")
        formatted_prev_date = format_published_date(original_published_str)

        # Cek apakah postingan SUDAH memiliki tag/label REPRICE atau REPOST
        has_reprice_or_repost = any(l.strip().upper() in ["REPRICE", "REPOST"] for l in current_labels)

        # 1. Update Labels: Hapus NEW ARRIVAL dan REPOST, Tambahkan REPRICE
        new_labels = [l for l in current_labels if l.strip().upper() not in ["NEW ARRIVAL", "REPOST"]]
        if not any(l.strip().upper() == "REPRICE" for l in new_labels):
            new_labels.append("REPRICE")

        is_consign_ps = any("CONSIGNMENT_PS" in l.upper() or "CONSINGMENT_PS" in l.upper() for l in current_labels)
        is_consign_po = any("CONSIGNMENT_PO" in l.upper() or "CONSINGMENT_PO" in l.upper() for l in current_labels)
        is_featured = any("FEATURED" in l.upper() for l in current_labels)

        # 2. Update HTML Konten (Harga)
        updated_html = current_html

        # a. Pulihkan Retail Price jika sebelumnya pernah salah dicoret / disisipkan Reprice
        updated_html = re.sub(
            r'(\bRetail\s*(?:<[^>]+>)*\s*Price\s*(?:<[^>]+>)*\s*:[^\n<]*?)\s*(?:<br\s*/?>|\n)?\s*(?:<span[^>]*>)?\s*Reprice\s*:\s*.*?(?=(?:</span>\s*)?</div>|</p|<br\s*/?>|\n|$)',
            r'\1',
            updated_html,
            flags=re.IGNORECASE
        )
        updated_html = re.sub(
            r'(\bRetail\s*(?:<(?:b\b|strong\b|span\b)[^>]*>)?\s*Price\s*(?:</(?:b\b|strong\b|span\b)>)?\s*:\s*)<(?:strike|s)>(.*?)</(?:strike|s)>',
            r'\1\2',
            updated_html,
            flags=re.IGNORECASE
        )

        # b. Bersihkan Reprice sebelumnya jika berada di container div / separator tersendiri
        updated_html = re.sub(
            r'<div[^>]*class=["\']separator["\'][^>]*>\s*(?:<strike>)?\s*(?:<span[^>]*>)?\s*Reprice\s*:.*?</div>',
            '',
            updated_html,
            flags=re.IGNORECASE | re.DOTALL
        )
        updated_html = re.sub(
            r'<div[^>]*>\s*(?:<strike>)?\s*(?:<span[^>]*>)?\s*Reprice\s*:.*?</div>',
            '',
            updated_html,
            flags=re.IGNORECASE | re.DOTALL
        )
        # Bersihkan Reprice inline jika masih ada di luar blok Price
        updated_html = re.sub(
            r'(?:<br\s*/?>|\n)\s*(?:<span[^>]*>)?\s*Reprice\s*:\s*.*?(?=(?:</span>\s*)?</div>|</p|<br\s*/?>|<span><!--more-->|<!--more-->|\n|$)',
            '',
            updated_html,
            flags=re.IGNORECASE
        )
        # Bersihkan sisa tag strike kosong atau more yang terpotong dari reprice lama
        updated_html = re.sub(r'<strike>\s*(?:<br\s*/?>)?\s*</strike>', '', updated_html, flags=re.IGNORECASE)
        updated_html = re.sub(r'<span[^>]*>\s*<strike>\s*<span><!--more--></span>\s*</strike>\s*</span>', '', updated_html, flags=re.IGNORECASE)

        # c. Cari blok 'Price:' yang BENAR (Bukan Retail Price, dan bukan Reprice)
        # Mengabaikan Retail Price dan hanya fokus pada teks Price jual utama
        price_pattern = re.compile(
            r'(?P<full_match>(?:<(?:b\b|strong\b|span\b)[^>]*>\s*)*\bPrice\b\s*(?:</(?:b\b|strong\b|span\b)>\s*)*:\s*(?P<val>.*?))(?=(?:<span>\s*)?<!--more-->|<!--more-->|(?:</span>\s*)?</div>|</p|<br\s*/?>|\n|$)',
            re.IGNORECASE
        )

        matched_span = None
        old_price_text = ""

        for m in price_pattern.finditer(updated_html):
            start = m.start()
            preceding = updated_html[:start]
            last_boundary = max(
                preceding.rfind('\n'),
                preceding.rfind('<div'),
                preceding.rfind('<p'),
                preceding.rfind('<br'),
                preceding.rfind('<li>'),
                preceding.rfind('<tr>'),
                0
            )
            line_context = preceding[last_boundary:start]
            # Abaikan jika ada tulisan 'retail' pada baris / container sebelum Price
            if re.search(r'\bretail\b', line_context, re.IGNORECASE):
                continue

            matched_span = m.span('full_match')
            raw_val = m.group('val')

            strike_m = re.search(r'<(?:strike|s)>(.*?)</(?:strike|s)>', raw_val, re.IGNORECASE)
            target_val = strike_m.group(1) if strike_m else raw_val
            clean_text = re.sub(r'<[^>]+>', '', target_val)
            clean_text = clean_text.replace('&nbsp;', ' ').strip()
            curr_m = re.search(r'(?:Rp\.?|IDR)?\s*[\d\.,]+', clean_text, re.IGNORECASE)
            if curr_m:
                raw_old = curr_m.group(0).strip()
                old_num = parse_price(raw_old)
                if old_num > 0:
                    old_price_text = format_rupiah(old_num)
                else:
                    old_price_text = raw_old
                    if not old_price_text.upper().startswith("RP") and not old_price_text.upper().startswith("IDR"):
                        old_price_text = "Rp " + old_price_text
            else:
                old_num = parse_price(clean_text) if clean_text else 0
                if old_num > 0:
                    old_price_text = format_rupiah(old_num)
                else:
                    old_price_text = clean_text or formatted_price
            break

        if not old_price_text:
            old_price_text = formatted_price

        # Pastikan formatted_price menggunakan pemisah ribuan koma secara konsisten (misal: Rp 120,000,000)
        num_check = parse_price(formatted_price)
        if num_check > 0:
            formatted_price = format_rupiah(num_check)

        # d. Terapkan penggantian seluruh blok harga (Price yang sah)
        if command_type == "REPRICE":
            replacement = f"Price: <strike>{old_price_text}</strike><br/>Reprice: <b>{formatted_price}</b>"
        else: # HARGA_BARU
            replacement = f"Price: {formatted_price}"

        if matched_span:
            start_idx, end_idx = matched_span
            updated_html = updated_html[:start_idx] + replacement + updated_html[end_idx:]
        else:
            if command_type == "REPRICE":
                updated_html += f"<br/>Price: <strike>{formatted_price}</strike><br/>Reprice: <b>{formatted_price}</b>"
            else:
                updated_html += f"<br/>Price: {formatted_price}"


        # 2b. Update / Tambahkan 'Last Post: [tanggal sebelum update]' jika sudah REPRICE atau REPOST
        if (has_reprice_or_repost or re.search(r'Last\s*Post\s*:', updated_html, re.IGNORECASE)) and formatted_prev_date:
            last_post_regex = r'((?:<b>)?Last\s*Post\s*:\s*(?:</b>)?\s*)([^\n<]+)'
            if re.search(last_post_regex, updated_html, re.IGNORECASE):
                updated_html = re.sub(last_post_regex, fr'\g<1>{formatted_prev_date}', updated_html, count=1, flags=re.IGNORECASE)
                print(f"   📅 Mengubah 'Last Post' menjadi tanggal sebelum update: {formatted_prev_date}")
            else:
                # Sisipkan tepat setelah baris Code:
                if re.search(r'((?:<b>)?Code\s*:\s*(?:</b>)?\s*[^\n<]+)', updated_html, re.IGNORECASE):
                    updated_html = re.sub(
                        r'((?:<b>)?Code\s*:\s*(?:</b>)?\s*[^\n<]+)',
                        fr'\g<1><br/>Last Post: {formatted_prev_date}',
                        updated_html,
                        count=1,
                        flags=re.IGNORECASE
                    )
                elif re.search(r'((?:<b>)?Assets\s*:\s*)', updated_html, re.IGNORECASE):
                    updated_html = re.sub(
                        r'((?:<b>)?Assets\s*:\s*)',
                        fr'Last Post: {formatted_prev_date}<br/>\g<1>',
                        updated_html,
                        count=1,
                        flags=re.IGNORECASE
                    )
                else:
                    updated_html += f"<br/>Last Post: {formatted_prev_date}"
                print(f"   📅 Menambahkan 'Last Post: {formatted_prev_date}' ke postingan.")

        # 3. Patch ke Blogger API (Setel Tanggal Dipublikasikan ke 'Otomatis' / Waktu Sekarang)
        now_wib = datetime.now(WIB)
        published_timestamp = now_wib.strftime("%Y-%m-%dT%H:%M:%S+07:00")

        patch_body = {
            "content": updated_html,
            "labels": new_labels,
            "published": published_timestamp
        }
        res = service.posts().patch(blogId=BLOG_ID, postId=post_id, body=patch_body).execute()
        return {
            "status": "success",
            "post_title": res.get("title", ""),
            "publish_date": formatted_prev_date,
            "is_consign_ps": is_consign_ps,
            "is_consign_po": is_consign_po,
            "is_featured": is_featured,
            "labels": res.get("labels", []),
            "published": res.get("published", "")
        }
    except Exception as e:
        print(f"⚠️ Error update Blogger post: {e}")
        return {"status": "error", "message": str(e), "is_consign_ps": False, "is_consign_po": False, "is_featured": False}

def delete_blogger_post(service, post):
    """
    Menghapus postingan di Blogspot berdasarkan objek post dan memindahkannya ke Sampah (Trash).
    """
    if not service or not BLOG_ID or not post:
        return {"status": "skipped", "message": "Blogger service atau data postingan tidak tersedia"}

    post_id = post.get("id")
    post_title = post.get("title", "")
    publish_date = format_published_date(post.get("published", ""))
    post_status = post.get("status", "LIVE")

    # Jika postingan sudah berstatus DRAFT (sudah pernah dipindahkan ke sampah sebelumnya)
    if str(post_status).upper() == "DRAFT":
        print(f"ℹ️ Postingan Blogspot '{post_title}' sudah berada di Sampah / Trash (Status DRAFT).")
        return {
            "status": "success",
            "post_title": post_title,
            "publish_date": publish_date,
            "post_id": post_id,
            "in_trash": True,
            "already_in_trash": True
        }

    try:
        # Gunakan useTrash=True agar postingan dipindahkan ke folder Sampah (Trash), bukan dihapus permanen
        service.posts().delete(blogId=BLOG_ID, postId=post_id, useTrash=True).execute()
        print(f"🗑️ Berhasil memindahkan postingan Blogspot ke Trash: '{post_title}' (ID: {post_id}, Publish Date: {publish_date})")
        return {
            "status": "success",
            "post_title": post_title,
            "publish_date": publish_date,
            "post_id": post_id,
            "in_trash": True
        }
    except Exception as e:
        print(f"⚠️ Error memindahkan postingan Blogger ke Trash: {e}")
        return {"status": "error", "message": str(e), "post_title": post_title, "publish_date": publish_date}

def update_blogger_repost(service, post):
    """
    Melakukan update postingan di Blogspot untuk perintah REPOST:
    1. Update Labels: Hapus NEW ARRIVAL, Tambahkan REPOST.
    2. Update HTML: Catat / perbarui 'Last Post: [tanggal sebelum update]'.
       (Harga TIDAK diubah).
    3. Patch ke Blogger API: Setel tanggal dipublikasikan ke waktu sekarang.
    """
    try:
        post_id = post["id"]
        current_html = post.get("content", "")
        current_labels = post.get("labels", [])

        # Ambil tanggal terakhir postingan sebelum update dilakukan
        original_published_str = post.get("published", "")
        formatted_prev_date = format_published_date(original_published_str)

        # 1. Update Labels: Hapus NEW ARRIVAL dan REPRICE, Tambahkan REPOST
        new_labels = [l for l in current_labels if l.strip().upper() not in ["NEW ARRIVAL", "REPRICE", "REPOST"]]
        new_labels.append("REPOST")

        is_consign_ps = any("CONSIGNMENT_PS" in l.upper() or "CONSINGMENT_PS" in l.upper() for l in current_labels)
        is_consign_po = any("CONSIGNMENT_PO" in l.upper() or "CONSINGMENT_PO" in l.upper() for l in current_labels)

        # 2. Update HTML Konten: Update atau Tambahkan 'Last Post: [tanggal sebelumnya]'
        updated_html = current_html
        if formatted_prev_date:
            last_post_regex = r'((?:<b>)?Last\s*Post\s*:\s*(?:</b>)?\s*)([^\n<]+)'
            if re.search(last_post_regex, updated_html, re.IGNORECASE):
                updated_html = re.sub(last_post_regex, fr'\g<1>{formatted_prev_date}', updated_html, count=1, flags=re.IGNORECASE)
                print(f"   📅 Mengubah 'Last Post' menjadi tanggal sebelum update: {formatted_prev_date}")
            else:
                # Sisipkan tepat setelah baris Code:
                if re.search(r'((?:<b>)?Code\s*:\s*(?:</b>)?\s*[^\n<]+)', updated_html, re.IGNORECASE):
                    updated_html = re.sub(
                        r'((?:<b>)?Code\s*:\s*(?:</b>)?\s*[^\n<]+)',
                        fr'\g<1><br/>Last Post: {formatted_prev_date}',
                        updated_html,
                        count=1,
                        flags=re.IGNORECASE
                    )
                elif re.search(r'((?:<b>)?Assets\s*:\s*)', updated_html, re.IGNORECASE):
                    updated_html = re.sub(
                        r'((?:<b>)?Assets\s*:\s*)',
                        fr'Last Post: {formatted_prev_date}<br/>\g<1>',
                        updated_html,
                        count=1,
                        flags=re.IGNORECASE
                    )
                else:
                    updated_html += f"<br/>Last Post: {formatted_prev_date}"
                print(f"   📅 Menambahkan 'Last Post: {formatted_prev_date}' ke postingan.")

        # 3. Patch ke Blogger API (Setel Tanggal Dipublikasikan ke 'Otomatis' / Waktu Sekarang)
        now_wib = datetime.now(WIB)
        published_timestamp = now_wib.strftime("%Y-%m-%dT%H:%M:%S+07:00")

        patch_body = {
            "content": updated_html,
            "labels": new_labels,
            "published": published_timestamp
        }
        res = service.posts().patch(blogId=BLOG_ID, postId=post_id, body=patch_body).execute()
        return {
            "status": "success",
            "post_title": res.get("title", ""),
            "publish_date": formatted_prev_date,
            "new_publish_date": format_published_date(published_timestamp),
            "is_consign_ps": is_consign_ps,
            "is_consign_po": is_consign_po,
            "labels": res.get("labels", []),
            "published": res.get("published", "")
        }
    except Exception as e:
        print(f"⚠️ Error update Blogger repost: {e}")
        return {"status": "error", "message": str(e), "is_consign_ps": False, "is_consign_po": False}

def download_all_images_from_blogspot(sku, output_dir=None, post=None, save_to_disk=False):
    """
    Mengambil seluruh URL gambar produk dari postingan Blogspot berdasarkan SKU/Kode produk.
    Secara default (save_to_disk=False) TIDAK menyimpan file ke disk agar tidak memenuhi storage server
    (WhatsApp dikirim langsung via sendFileByUrl). Set save_to_disk=True (misal via CLI lokal) untuk
    menyimpan file ke output_dir (default: 'downloaded_images/<clean_sku>').
    """
    if not sku:
        return {"status": "error", "message": "SKU tidak boleh kosong", "sku": "", "image_urls": [], "downloaded_files": []}

    service = get_blogger_service()
    if not post and service:
        post = find_blogger_post_by_code(service, sku)

    if not post:
        return {
            "status": "not_found",
            "sku": sku,
            "message": f"Postingan dengan kode {sku} tidak ditemukan di Blogspot.",
            "image_urls": [],
            "downloaded_files": []
        }

    image_urls = extract_all_images_from_post(post)
    post_title = post.get("title", "")
    publish_date = format_published_date(post.get("published", ""))

    if not image_urls:
        return {
            "status": "no_images",
            "sku": sku,
            "post_title": post_title,
            "publish_date": publish_date,
            "message": f"Tidak ditemukan gambar pada postingan '{post_title}'.",
            "image_urls": [],
            "downloaded_files": []
        }

    # Mode hemat storage (Opsi 1): langsung kembalikan image_urls tanpa menulis file ke disk server
    if not save_to_disk and not output_dir:
        print(f"📸 Ditemukan {len(image_urls)} URL foto untuk SKU '{sku}' (mode URL langsung, tanpa simpan ke disk).")
        return {
            "status": "success",
            "sku": sku,
            "post_title": post_title,
            "publish_date": publish_date,
            "total_images": len(image_urls),
            "total_downloaded": 0,
            "image_urls": image_urls,
            "downloaded_files": [],
            "output_dir": "",
            "post": post
        }

    clean_sku = re.sub(r'[^\w\-]', '_', clean_sku_string(sku))
    if not output_dir:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        output_dir = os.path.join(base_dir, "downloaded_images", clean_sku)

    os.makedirs(output_dir, exist_ok=True)

    downloaded_files = []
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
    }

    print(f"📥 Memulai download {len(image_urls)} gambar untuk SKU '{sku}' ke folder: {output_dir}")

    for idx, url in enumerate(image_urls, 1):
        filename = f"{clean_sku}_{idx}.jpg"
        filepath = os.path.join(output_dir, filename)

        # Kandidat resolusi URL untuk keandalan download (prioritas original /s0/ -> /s2000/ -> /s1600/)
        candidates = [url]
        if '/s0/' in url:
            candidates.append(url.replace('/s0/', '/s2000/'))
            candidates.append(url.replace('/s0/', '/s1600/'))
        elif url.endswith('=s0'):
            candidates.append(url[:-3] + '=s2000')
            candidates.append(url[:-3] + '=s1600')
        elif '/s1600/' in url:
            candidates.append(url.replace('/s1600/', '/s0/'))

        download_success = False
        for cand_url in candidates:
            try:
                img_bytes = safe_download_bytes(cand_url, headers=headers, timeout=30)
                if img_bytes and len(img_bytes) > 0:
                    with open(filepath, 'wb') as f:
                        f.write(img_bytes)
                    downloaded_files.append(filepath)
                    download_success = True
                    print(f"   ✅ [{idx}/{len(image_urls)}] Tersimpan: {filename} ({len(img_bytes)} bytes)")
                    break
            except Exception as e:
                print(f"   ⚠️ Gagal download {cand_url}: {sanitize_error_message(e)}")

        if not download_success:
            print(f"   ❌ Gagal mendownload gambar {idx} dari semua kandidat URL.")

    return {
        "status": "success",
        "sku": sku,
        "post_title": post_title,
        "publish_date": publish_date,
        "total_images": len(image_urls),
        "total_downloaded": len(downloaded_files),
        "image_urls": image_urls,
        "downloaded_files": downloaded_files,
        "output_dir": output_dir,
        "post": post
    }

# ==============================================================================
# 4. SHOPIFY GRAPHQL REPRICE LOGIC
# ==============================================================================
def get_shopify_token(force_refresh=False):
    global SHOPIFY_ACCESS_TOKEN, SHOPIFY_TOKEN_EXPIRY
    now = time.time()
    if not force_refresh and SHOPIFY_ACCESS_TOKEN and now < (SHOPIFY_TOKEN_EXPIRY - 600):
        return SHOPIFY_ACCESS_TOKEN
    try:
        tok_res = requests.post(
            f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/oauth/access_token",
            data={
                "grant_type": "client_credentials",
                "client_id": SHOPIFY_CLIENT_ID,
                "client_secret": SHOPIFY_CLIENT_SECRET
            },
            timeout=30
        )
        if tok_res.status_code == 200:
            data = tok_res.json()
            SHOPIFY_ACCESS_TOKEN = data.get("access_token")
            expires_in = int(data.get("expires_in", 86399))
            SHOPIFY_TOKEN_EXPIRY = now + expires_in
            print(f"🔄 Berhasil memperbarui access token Shopify baru (berlaku {expires_in} detik).")
            return SHOPIFY_ACCESS_TOKEN
        else:
            print(f"⚠️ Gagal request token Shopify: HTTP {tok_res.status_code} - {tok_res.text}")
    except Exception as e:
        print(f"⚠️ Error get Shopify token: {e}")
    return None

def score_shopify_candidate(p_node, vn, clean_input_sku, base_input_sku, canonical_sku, blogger_post=None):
    """
    Menghitung skor kecocokan kandidat produk Shopify.
    Prioritas Utama:
    1. Produk ACTIVE di etalase live (skor +10000) dibanding produk DRAFT/arsip lama.
    2. Stok > 0 (skor +3000).
    3. Kecocokan Base SKU dan varian counter (-1, -2, dll).
    4. Tanggal pembuatan produk (produk tahun 2026 lebih relevan dibanding 2025).
    5. Kesamaan tanggal publish Blogspot dengan tanggal dibuat di Shopify (+4000).
    6. Kesamaan judul jam tangan antara Blogspot dan Shopify.
    """
    score = 0
    v_sku = (vn.get("sku") or "").strip().upper()
    v_base = re.sub(r'-\d+$', '', v_sku)
    input_upper = clean_input_sku.upper()
    base_upper = base_input_sku.upper()
    status = (p_node.get("status") or "").strip().upper()
    stock = vn.get("inventoryQuantity") or 0
    created_at = p_node.get("createdAt") or ""
    title = (p_node.get("title") or "").strip().upper()

    # 1. STATUS BONUS (Active vs Draft vs Archived)
    # Operasi (SOLD / ON HOLD / TAKEDOWN / REPRICE) memprioritaskan produk ACTIVE yang sedang live di web
    if status == "ACTIVE":
        score += 10000
    elif status == "DRAFT":
        score += 0
    elif status == "ARCHIVED":
        score -= 2000

    # 2. STOK INVENTARIS
    if stock > 0:
        score += 3000
        score += min(stock, 5) * 50

    # 3. KECOCOKAN BASE SKU
    if v_base == base_upper:
        score += 3000
    elif canonical_sku and v_base == re.sub(r'-\d+$', '', clean_sku_string(canonical_sku)).upper():
        score += 2500

    # 4. KECOCOKAN EKSPLISIT INPUT USER
    counter_match = re.search(r'-(\d+)$', v_sku)
    input_has_counter = bool(re.search(r'-(\d+)$', input_upper))

    if v_sku == input_upper:
        if input_has_counter:
            # Jika user secara eksplisit mengetikkan counter persis (misal 136V34W8-1)
            # Berikan bobot mutlak (+50000) agar langsung terpilih dan tidak terdistraksi varian lain
            score += 50000
        else:
            # User ketik base SKU polos: hanya beri bonus kecil (+100) sebagai baseline
            # agar varian counter baru (-1, -2, dll) dapat mengungguli produk lama polos
            score += 100

    # 5. COUNTER SUFFIX BONUS (-1, -2, -3...)
    if counter_match:
        counter_val = int(counter_match.group(1))
        # Jika user hanya ketik base SKU polos (misal 136V34W8):
        # Varian dengan counter (-1, -2, -3...) menandakan iterasi/generasi produk yang LEBIH BARU
        # Berikan prioritas sangat tinggi (+8000 + counter_val * 1000) agar selalu mengalahkan produk lama tanpa strip
        if not input_has_counter:
            score += 8000 + (counter_val * 1000)
        else:
            # Jika user ketik SKU counter tertentu tapi bukan yang ini
            score += counter_val * 200

    # 6. RECENCY BONUS (Berdasarkan createdAt produk di Shopify)
    # Bobot diperbesar (x10) agar produk tahun terbaru (misal 2026 vs 2025/2024) unggul signifikan
    if created_at and len(created_at) >= 10:
        try:
            year_val = int(created_at[:4])
            month_val = int(created_at[5:7])
            day_val = int(created_at[8:10])
            days_num = year_val * 365 + month_val * 30 + day_val
            score += days_num * 10
        except Exception:
            pass

    # 7. KORELASI DENGAN POSTINGAN BLOGGER
    if blogger_post:
        # A. Tanggal dibuat di Shopify sama persis dengan tanggal terbit Blogspot
        blog_pub = blogger_post.get("published", "")
        if blog_pub and created_at and blog_pub[:10] == created_at[:10]:
            score += 4000

        # B. Kemiripan Judul
        blog_title = (blogger_post.get("title") or "").upper()
        clean_blog_title = re.sub(r'\[.*?\]', '', blog_title)
        clean_blog_title = re.sub(r'\s*\(\d{4}\)', '', clean_blog_title).strip()
        words = [w for w in re.split(r'[^A-Z0-9]+', clean_blog_title) if len(w) >= 3]
        if words:
            matching_words = [w for w in words if w in title]
            if matching_words:
                score += int((len(matching_words) / len(words)) * 2000)

    return score


def find_shopify_product_and_variant(sku, blogger_post=None):
    """
    Mencari Product dan Variant di Shopify menggunakan strategi Multi-Candidate Ranking:
    1. Query GraphQL mencari SKU persis dan Wildcard (sku:SKU*) untuk mencakup counter (-1, -2, dll).
    2. Mengumpulkan seluruh kandidat yang cocok dengan Base SKU.
    3. Memberi ranking cerdas via score_shopify_candidate:
       - Memprioritaskan produk ACTIVE ketimbang produk DRAFT lama (seperti produk 2025).
       - Memprioritaskan produk yang memiliki stok > 0.
       - Memprioritaskan produk yang dibuat pada tanggal yang sama dengan artikel Blogspot.
       - Memprioritaskan varian counter terbaru (-1, -2).
    4. Fallback ke Cross-Reference Judul Blogspot jika SKU tidak ditemukan sama sekali.
    """
    token = get_shopify_token()
    if not token:
        return None, None, None

    headers = {"X-Shopify-Access-Token": token, "Content-Type": "application/json"}
    graphql_url = f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/api/{API_VERSION}/graphql.json"

    clean_input_sku = clean_sku_string(sku)
    base_input_sku = re.sub(r'-\d+$', '', clean_input_sku)
    canonical_sku, _ = extract_sku_from_blogger_post(blogger_post) if blogger_post else (None, None)

    search_queries = []
    # 1. Wildcard query pada base SKU: otomatis menjaring SKU polos maupun varian bertanda -1, -2
    if base_input_sku:
        search_queries.append(f"sku:{base_input_sku}*")
        if "/" in base_input_sku or " " in base_input_sku or "-" in base_input_sku:
            search_queries.append(f"sku:'{base_input_sku}*'")

    # 2. Query persis input SKU
    if clean_input_sku:
        if f"sku:{clean_input_sku}" not in search_queries:
            search_queries.append(f"sku:{clean_input_sku}")
        if "/" in clean_input_sku or " " in clean_input_sku or "-" in clean_input_sku:
            search_queries.append(f"sku:'{clean_input_sku}'")

    # 3. Canonical SKU dari Blogspot
    if canonical_sku:
        clean_canonical = clean_sku_string(canonical_sku)
        base_canonical = re.sub(r'-\d+$', '', clean_canonical)
        if f"sku:{base_canonical}*" not in search_queries:
            search_queries.append(f"sku:{base_canonical}*")
        if f"sku:{clean_canonical}" not in search_queries:
            search_queries.append(f"sku:{clean_canonical}")

    # 4. Serial ganda dengan garis miring (movement/case)
    if "/" in clean_input_sku:
        slash_parts = [p.strip() for p in clean_input_sku.split('/') if p.strip()]
        for sp in slash_parts:
            sp_base = re.sub(r'-\d+$', '', sp)
            if f"sku:{sp_base}*" not in search_queries:
                search_queries.append(f"sku:{sp_base}*")
            if f"sku:{sp}" not in search_queries:
                search_queries.append(f"sku:{sp}")

    product_query_with_sort = """
    query getProducts($query: String!) {
      products(first: 25, query: $query, sortKey: CREATED_AT, reverse: true) {
        edges {
          node {
            id
            title
            descriptionHtml
            status
            createdAt
            updatedAt
            featuredImage {
              url
            }
            images(first: 2) {
              edges {
                node {
                  url
                }
              }
            }
            variants(first: 20) {
              edges {
                node {
                  id
                  sku
                  price
                  compareAtPrice
                  inventoryItem {
                    id
                  }
                  inventoryQuantity
                }
              }
            }
          }
        }
      }
    }
    """

    product_query_simple = """
    query getProducts($query: String!) {
      products(first: 25, query: $query) {
        edges {
          node {
            id
            title
            descriptionHtml
            status
            createdAt
            updatedAt
            featuredImage {
              url
            }
            images(first: 2) {
              edges {
                node {
                  url
                }
              }
            }
            variants(first: 20) {
              edges {
                node {
                  id
                  sku
                  price
                  compareAtPrice
                  inventoryItem {
                    id
                  }
                  inventoryQuantity
                }
              }
            }
          }
        }
      }
    }
    """

    candidates = []
    seen_variant_ids = set()

    for q in search_queries:
        try:
            res = requests.post(graphql_url, headers=headers, json={"query": product_query_with_sort, "variables": {"query": q}}, timeout=20)
            if res.status_code == 401:
                print("🔄 Token Shopify expired (401). Memperbarui token...")
                token = get_shopify_token(force_refresh=True)
                if token:
                    headers["X-Shopify-Access-Token"] = token
                    res = requests.post(graphql_url, headers=headers, json={"query": product_query_with_sort, "variables": {"query": q}}, timeout=20)

            data = res.json() if res.status_code == 200 else {}
            # Fallback jika query dengan sortKey tidak didukung
            if "errors" in data or res.status_code != 200:
                res = requests.post(graphql_url, headers=headers, json={"query": product_query_simple, "variables": {"query": q}}, timeout=20)
                data = res.json() if res.status_code == 200 else {}

            edges = data.get("data", {}).get("products", {}).get("edges", [])
            for p_edge in edges:
                p_node = p_edge["node"]
                for v_edge in p_node.get("variants", {}).get("edges", []):
                    vn = v_edge["node"]
                    v_id = vn.get("id")
                    if v_id in seen_variant_ids:
                        continue

                    v_sku = (vn.get("sku") or "").strip().upper()
                    v_base = re.sub(r'-\d+$', '', v_sku)

                    is_match = False
                    method = "wildcard"
                    if v_sku == clean_input_sku.upper():
                        is_match = True
                        method = "exact_sku"
                    elif v_base == base_input_sku.upper():
                        is_match = True
                        method = "base_sku_with_counter"
                    elif canonical_sku and v_sku == clean_sku_string(canonical_sku).upper():
                        is_match = True
                        method = "canonical_sku"
                    elif canonical_sku and v_base == re.sub(r'-\d+$', '', clean_sku_string(canonical_sku)).upper():
                        is_match = True
                        method = "canonical_base_sku"
                    elif re.sub(r'[^A-Z0-9]', '', v_sku) == re.sub(r'[^A-Z0-9]', '', clean_input_sku.upper()):
                        is_match = True
                        method = "normalized_sku"
                    elif "/" in clean_input_sku or "/" in v_sku:
                        input_parts = [p.strip().upper() for p in clean_input_sku.split('/') if p.strip()]
                        v_parts = [p.strip().upper() for p in v_sku.split('/') if p.strip()]
                        if any(ip in v_parts or ip == v_sku for ip in input_parts) or any(vp in input_parts or vp == clean_input_sku.upper() for vp in v_parts):
                            is_match = True
                            method = "slash_part_sku"

                    if is_match:
                        seen_variant_ids.add(v_id)
                        cand_score = score_shopify_candidate(p_node, vn, clean_input_sku, base_input_sku, canonical_sku, blogger_post)
                        candidates.append({
                            "score": cand_score,
                            "product": p_node,
                            "variant": vn,
                            "method": method
                        })
        except Exception as e:
            print(f"⚠️ Error search Shopify with query '{q}': {e}")

        # Jika query wildcard/exact ini sudah menemukan kandidat, hentikan iterasi query berikutnya
        if candidates:
            break

    # Level Fallback: Cross-Reference Judul dari Blogspot jika via SKU masih belum ketemu sama sekali
    if not candidates and blogger_post:
        post_title = blogger_post.get("title", "")
        clean_title = re.sub(r'\[.*?\]', '', post_title).strip()
        search_title = re.sub(r'\s*\(\d{4}\)', '', clean_title).strip()
        if search_title:
            print(f"🔄 SKU '{sku}' tidak ditemukan via pencarian SKU Shopify. Mencoba Cross-Reference Judul Blogspot: '{search_title}'...")
            try:
                t_query = f"title:\"{search_title}\""
                res = requests.post(graphql_url, headers=headers, json={"query": product_query_with_sort, "variables": {"query": t_query}}, timeout=20)
                if res.status_code == 401:
                    token = get_shopify_token(force_refresh=True)
                    if token:
                        headers["X-Shopify-Access-Token"] = token
                        res = requests.post(graphql_url, headers=headers, json={"query": product_query_with_sort, "variables": {"query": t_query}}, timeout=20)

                data = res.json() if res.status_code == 200 else {}
                if "errors" in data or res.status_code != 200:
                    res = requests.post(graphql_url, headers=headers, json={"query": product_query_simple, "variables": {"query": t_query}}, timeout=20)
                    data = res.json() if res.status_code == 200 else {}

                edges = data.get("data", {}).get("products", {}).get("edges", [])
                for p_edge in edges:
                    p_node = p_edge["node"]
                    for v_edge in p_node.get("variants", {}).get("edges", []):
                        vn = v_edge["node"]
                        cand_score = score_shopify_candidate(p_node, vn, clean_input_sku, base_input_sku, canonical_sku, blogger_post)
                        candidates.append({
                            "score": cand_score,
                            "product": p_node,
                            "variant": vn,
                            "method": "blogger_title_crossref"
                        })
            except Exception as e:
                print(f"⚠️ Error search Shopify via title: {e}")

    # Pilih kandidat dengan skor tertinggi
    matched_product = None
    matched_variant = None
    matched_method = None

    if candidates:
        candidates.sort(key=lambda x: x["score"], reverse=True)
        best = candidates[0]
        matched_product = best["product"]
        matched_variant = best["variant"]
        matched_method = best["method"]
        print(f"🎯 Terpilih produk Shopify terbaik: '{matched_product.get('title')}' (SKU: {matched_variant.get('sku')}, Status: {matched_product.get('status')}, Stock: {matched_variant.get('inventoryQuantity')}, Created: {matched_product.get('createdAt')}) - Metode: {matched_method} (Score: {best['score']})")
        if len(candidates) > 1:
            other_summaries = [f"SKU: {c['variant'].get('sku')}, Status: {c['product'].get('status')}, Stock: {c['variant'].get('inventoryQuantity')}, Score: {c['score']}" for c in candidates[1:]]
            print(f"ℹ️ Kandidat lain yang diabaikan: {other_summaries}")

    return matched_product, matched_variant, matched_method

def update_shopify_reprice(sku, command_type, numeric_price, blogger_post=None):
    token = get_shopify_token()
    if not token:
        return {"status": "error", "message": "Gagal mendapatkan access token Shopify"}

    matched_product, matched_variant, matched_method = find_shopify_product_and_variant(sku, blogger_post=blogger_post)
    if not matched_variant or not matched_product:
        return {"status": "not_found", "message": f"Produk dengan SKU '{sku}' tidak ditemukan di Shopify (sudah dicoba variasi SKU & cross-reference)."}

    headers = {"X-Shopify-Access-Token": token, "Content-Type": "application/json"}
    variant_id = matched_variant["id"]
    current_price = float(matched_variant.get("price") or 0)
    current_compare = matched_variant.get("compareAtPrice")
    actual_sku = matched_variant.get("sku", "")

    # 2. Tentukan price & compareAtPrice
    if command_type == "REPRICE":
        if current_compare is None or float(current_compare) == 0:
            compare_at_val = f"{current_price:.2f}"
        else:
            compare_at_val = current_compare
        price_val = f"{float(numeric_price):.2f}"
    else: # HARGA_BARU
        compare_at_val = None
        price_val = f"{float(numeric_price):.2f}"

    # 3. Update harga varian ke Shopify via Admin REST API (Akurat, Langsung, dan Bebas Masalah Versi GraphQL)
    numeric_variant_id = variant_id.split('/')[-1]
    rest_variant_url = f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/api/{API_VERSION}/variants/{numeric_variant_id}.json"

    variant_payload = {
        "variant": {
            "id": int(numeric_variant_id),
            "price": price_val,
            "compare_at_price": compare_at_val
        }
    }
    try:
        put_res = requests.put(rest_variant_url, headers=headers, json=variant_payload, timeout=30)
        if put_res.status_code == 200:
            res_variant = put_res.json().get("variant", {})
            updated_price = float(res_variant.get("price") or price_val)
            updated_compare = res_variant.get("compare_at_price")
            print(f"✅ Berhasil update harga Shopify: {matched_product['title']} (SKU: {actual_sku}, Price: {updated_price}, Compare: {updated_compare}, Method: {matched_method})")
            return {
                "status": "success",
                "product_title": matched_product["title"],
                "matched_sku": actual_sku,
                "method": matched_method,
                "new_price": updated_price,
                "compare_at_price": updated_compare,
                "photo_url": extract_shopify_image_url(matched_product),
                "product_node": matched_product
            }
        else:
            print(f"⚠️ Gagal update harga Shopify (HTTP {put_res.status_code}): {put_res.text}")
            return {"status": "error", "message": f"Shopify HTTP {put_res.status_code}: {put_res.text}"}
    except Exception as e:
        print(f"⚠️ Error update Shopify price: {e}")
        return {"status": "error", "message": str(e)}

def update_shopify_takedown(sku, blogger_post=None):
    """
    Mengubah status produk di Shopify menjadi DRAFT dan mengosongkan stoknya (Stock = 0).
    """
    token = get_shopify_token()
    if not token:
        return {"status": "error", "message": "Gagal mendapatkan access token Shopify"}

    matched_product, matched_variant, matched_method = find_shopify_product_and_variant(sku, blogger_post=blogger_post)
    if not matched_variant or not matched_product:
        return {"status": "not_found", "message": f"Produk dengan SKU '{sku}' tidak ditemukan di Shopify."}

    headers = {"X-Shopify-Access-Token": token, "Content-Type": "application/json"}
    product_id = matched_product["id"]
    numeric_product_id = product_id.split('/')[-1]
    variant_id = matched_variant["id"]
    numeric_variant_id = variant_id.split('/')[-1]
    product_title = matched_product.get("title", "")
    actual_sku = matched_variant.get("sku", "")

    # 1. Ubah status produk menjadi 'draft' via REST API
    prod_url = f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/api/{API_VERSION}/products/{numeric_product_id}.json"
    prod_payload = {
        "product": {
            "id": int(numeric_product_id),
            "status": "draft"
        }
    }
    status_updated = False
    try:
        put_res = requests.put(prod_url, headers=headers, json=prod_payload, timeout=25)
        if put_res.status_code == 200:
            status_updated = True
            print(f"✅ Berhasil ubah status Shopify menjadi DRAFT: {product_title} (ID: {numeric_product_id})")
        else:
            print(f"⚠️ Gagal update status produk Shopify: HTTP {put_res.status_code} - {put_res.text}")
    except Exception as e:
        print(f"⚠️ Error ubah status draft Shopify: {e}")

    # 2. Ambil inventory_item_id dan set stok menjadi 0 di semua lokasi
    stock_zeroed = False
    locations_updated = []
    try:
        inv_item_id = None
        # Optimasi: Ambil inventory_item_id langsung dari query GraphQL sebelumnya jika tersedia
        raw_inv_id = matched_variant.get("inventoryItem", {}).get("id")
        if raw_inv_id:
            inv_item_id = raw_inv_id.split('/')[-1]

        if not inv_item_id:
            var_url = f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/api/{API_VERSION}/variants/{numeric_variant_id}.json"
            v_res = requests.get(var_url, headers=headers, timeout=15)
            if v_res.status_code == 200:
                v_data = v_res.json().get("variant", {})
                inv_item_id = v_data.get("inventory_item_id")

        if inv_item_id:
            levels_url = f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/api/{API_VERSION}/inventory_levels.json?inventory_item_ids={inv_item_id}"
            l_res = requests.get(levels_url, headers=headers, timeout=20)
            levels = l_res.json().get("inventory_levels", []) if l_res.status_code == 200 else []

            set_inv_url = f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/api/{API_VERSION}/inventory_levels/set.json"

            if levels:
                for lvl in levels:
                    loc_id = lvl.get("location_id")
                    s_res = requests.post(set_inv_url, headers=headers, json={
                        "location_id": loc_id,
                        "inventory_item_id": inv_item_id,
                        "available": 0
                    }, timeout=20)
                    if s_res.status_code == 200:
                        locations_updated.append(loc_id)
                        stock_zeroed = True
            else:
                loc_res = requests.get(f"https://{SHOPIFY_STORE_NAME}.myshopify.com/admin/api/{API_VERSION}/locations.json", headers=headers, timeout=20)
                locs = loc_res.json().get("locations", []) if loc_res.status_code == 200 else []
                if locs:
                    s_res = requests.post(set_inv_url, headers=headers, json={
                        "location_id": locs[0]["id"],
                        "inventory_item_id": inv_item_id,
                        "available": 0
                    }, timeout=20)
                    if s_res.status_code == 200:
                        locations_updated.append(locs[0]["id"])
                        stock_zeroed = True

            print(f"📦 Stok varian {actual_sku} berhasil di-set 0 di {len(locations_updated)} lokasi.")
    except Exception as e:
        print(f"⚠️ Error ubah stok Shopify ke 0: {e}")

    if status_updated or stock_zeroed:
        return {
            "status": "success",
            "product_title": product_title,
            "matched_sku": actual_sku,
            "status_draft": status_updated,
            "stock_zero": stock_zeroed,
            "method": matched_method,
            "photo_url": extract_shopify_image_url(matched_product),
            "product_node": matched_product
        }
    else:
        return {"status": "error", "message": f"Gagal mengubah status dan stok produk '{product_title}'."}

# ==============================================================================
# 5. GOOGLE SPREADSHEET REPRICE LOGIC (CONSIGNMENT PS & CONSIGNMENT PO)
# ==============================================================================
def update_consignment_sheet(sku, command_type, formatted_price="", numeric_price=0, sheet_name="PHOTO STUDIO"):
    """
    Mengirim perintah update ke Google Apps Script Spreadsheet Consignment Listing.
    Mendukung:
    - Tab 'PHOTO STUDIO' (Label: CONSIGNMENT_PS)
    - Tab 'PHOTO OWNER'  (Label: CONSIGNMENT_PO)
    Kriteria:
    - Tab: Sesuai parameter sheet_name ('PHOTO STUDIO' / 'PHOTO OWNER')
    - Kolom A (Status) harus Available / Reprice
    - Kolom C (Serial Number) = SKU
    - Kolom M (2ND), N (3RD), O (4TH) dicek berurutan mana yang belum dicentang
    - Kolom G (Notes) ditambahkan: REPRICE [harga] [DD/MM/YY] atau REPOST [DD/MM/YY]
    """
    now_wib = datetime.now(WIB)
    date_str = now_wib.strftime("%d/%m/%y") # Format DD/MM/YY (contoh: 27/10/26)

    if command_type == "REPOST":
        notes_text = f"REPOST ({date_str})"
        action_name = "repost_consignment"
    elif command_type == "REPRICE":
        notes_text = f"REPRICE {formatted_price} ({date_str})"
        action_name = "reprice_photo_owner" if sheet_name == "PHOTO OWNER" else "reprice_photo_studio"
    else:
        notes_text = f"HARGA BARU {formatted_price} ({date_str})"
        action_name = "reprice_photo_owner" if sheet_name == "PHOTO OWNER" else "reprice_photo_studio"

    payload = {
        "action": action_name,
        "sheet_name": sheet_name,
        "sku": sku,
        "command_type": command_type,
        "status_text": "Reprice/post",
        "formatted_price": formatted_price,
        "numeric_price": numeric_price,
        "date_str": date_str,
        "notes_text": notes_text
    }

    for attempt in range(2):
        try:
            res = requests.post(APPS_SCRIPT_CONSIGNMENT_URL, json=payload, timeout=60)
            if res.status_code == 200:
                return res.json()
            else:
                return {"status": "error", "message": f"HTTP status {res.status_code}"}
        except requests.exceptions.Timeout:
            if attempt == 0:
                print(f"⚠️ Percobaan 1 Timeout Webhook Sheets Consignment ({sheet_name}) setelah 60s. Mengulang...")
                time.sleep(1)
                continue
            print(f"⚠️ Error Timeout Webhook Sheets Consignment ({sheet_name}) setelah 2x percobaan.")
            return {"status": "error", "message": "Google Sheets timeout (>60s). Sedang diproses di background."}
        except Exception as e:
            print(f"⚠️ Error Webhook Sheets Consignment ({sheet_name}): {e}")
            return {"status": "error", "message": f"Koneksi Google Sheets gagal: {e}"}

def update_consignment_ps_sheet(sku, command_type, formatted_price, numeric_price):
    return update_consignment_sheet(sku, command_type, formatted_price, numeric_price, sheet_name="PHOTO STUDIO")

def update_consignment_po_sheet(sku, command_type, formatted_price, numeric_price):
    return update_consignment_sheet(sku, command_type, formatted_price, numeric_price, sheet_name="PHOTO OWNER")

def update_consignment_repost_sheet(sku, sheet_name="PHOTO STUDIO"):
    return update_consignment_sheet(sku, "REPOST", "", 0, sheet_name=sheet_name)

def update_consignment_status_sheet(sku, status_text, sheet_name="PHOTO STUDIO"):
    """
    Mengirim perintah update status (Sold, On Hold, Takedown, Reprice/post) ke Google Apps Script
    Spreadsheet Consignment Listing (Tab PHOTO STUDIO / PHOTO OWNER).
    Kriteria:
    - Kolom A (Status) diubah menjadi status_text ('Sold', 'On Hold', 'Takedown', 'Reprice/post').
    - Kolom Tracking Post (L, M, N, O): Kolom yang belum dicentang dihapus centangnya.
    """
    # Normalisasi nilai status_text agar persis sesuai Data Validation Google Sheets
    clean_status = (status_text or "").strip()
    norm_key = clean_status.lower().replace(" ", "").replace("_", "").replace("/", "")
    if norm_key in ["takedown", "take"]:
        clean_status = "Takedown"
    elif norm_key in ["sold"]:
        clean_status = "Sold"
    elif norm_key in ["onhold", "hold"]:
        clean_status = "On Hold"
    elif norm_key in ["reprice", "repost", "repricepost"]:
        clean_status = "Reprice/post"

    now_wib = datetime.now(WIB)
    date_str = now_wib.strftime("%d/%m/%y")
    notes_text = f"{clean_status.upper()} ({date_str})"

    payload = {
        "action": "update_consignment_status",
        "sheet_name": sheet_name,
        "sku": sku,
        "status_text": clean_status,
        "date_str": date_str,
        "notes_text": notes_text
    }

    for attempt in range(2):
        try:
            res = requests.post(APPS_SCRIPT_CONSIGNMENT_URL, json=payload, timeout=60)
            if res.status_code == 200:
                return res.json()
            else:
                return {"status": "error", "message": f"HTTP status {res.status_code}"}
        except requests.exceptions.Timeout:
            if attempt == 0:
                print(f"⚠️ Percobaan 1 Timeout Webhook Sheets Consignment Status ({sheet_name}) setelah 60s. Mengulang...")
                time.sleep(1)
                continue
            print(f"⚠️ Error Timeout Webhook Sheets Consignment Status ({sheet_name}) setelah 2x percobaan.")
            return {"status": "error", "message": "Google Sheets timeout (>60s). Sedang diproses di background."}
        except Exception as e:
            print(f"⚠️ Error Webhook Sheets Consignment Status ({sheet_name}): {e}")
            return {"status": "error", "message": f"Koneksi Google Sheets gagal: {e}"}

def update_slow_moving_sheet(sku, command_type, formatted_price, numeric_price, canonical_sku=None):
    """
    Mengirim perintah update harga ke Google Apps Script Spreadsheet 'Stock List Slow Moving Items'.
    Kriteria:
    - Hanya jika produk memiliki label FEATURED di Blogspot.
    - Mencari di tab 'ALL STOCK'.
    - Mencocokkan SKU / Serial Number di Kolom L (SERIAL NUMBER).
    - Memperbarui Harga langsung di Kolom J (PRICE) dengan harga baru (numerik format #,##0).
    - Memperbarui Status di Kolom C (STATUS) menjadi 'REPRICE'.
    (Catatan: Spreadsheet Slow Moving tidak memiliki kolom NOTES; harga langsung ditimpa di Kolom J).
    """
    payload = {
        "action": "reprice_slow_moving",
        "sku": sku,
        "canonical_sku": canonical_sku,
        "command_type": command_type,
        "formatted_price": formatted_price,
        "numeric_price": numeric_price
    }
    for attempt in range(2):
        try:
            res = requests.post(APPS_SCRIPT_SLOW_MOVING_URL, json=payload, timeout=60)
            if res.status_code == 200:
                return res.json()
            elif attempt == 0:
                time.sleep(2)
            else:
                return {"status": "error", "message": f"HTTP status {res.status_code}"}
        except requests.exceptions.Timeout:
            if attempt == 0:
                time.sleep(2)
            else:
                return {"status": "error", "message": "Google Sheets Slow Moving timeout (>60s). Sedang diproses di background."}
        except Exception as e:
            if attempt == 0:
                time.sleep(2)
            else:
                print(f"⚠️ Error Webhook Sheets Slow Moving: {e}")
                return {"status": "error", "message": f"Koneksi Google Sheets gagal: {e}"}

def update_slow_moving_status_sheet(sku, status_text, canonical_sku=None):
    """
    Mengirim perintah update status (SOLD, ON HOLD, TAKEDOWN) ke Google Apps Script
    Spreadsheet 'Stock List Slow Moving Items' (Tab 'ALL STOCK').
    Kriteria:
    - Hanya jika produk memiliki label FEATURED di Blogspot (atau fallback pencarian).
    - Mengubah kolom STATUS menjadi status_text (misal 'SOLD', 'ON HOLD', 'TAKEDOWN').
    """
    clean_status = (status_text or "").strip().upper()
    if clean_status in ["HOLD", "ON HOLD", "ONHOLD"]:
        clean_status = "ON HOLD"
    elif clean_status in ["TAKE", "TAKEDOWN"]:
        clean_status = "TAKEDOWN"
    elif clean_status in ["SOLD"]:
        clean_status = "SOLD"

    payload = {
        "action": "update_status_slow_moving",
        "sku": sku,
        "canonical_sku": canonical_sku,
        "status_text": clean_status
    }
    for attempt in range(2):
        try:
            res = requests.post(APPS_SCRIPT_SLOW_MOVING_URL, json=payload, timeout=60)
            if res.status_code == 200:
                return res.json()
            elif attempt == 0:
                time.sleep(2)
            else:
                return {"status": "error", "message": f"HTTP status {res.status_code}"}
        except requests.exceptions.Timeout:
            if attempt == 0:
                time.sleep(2)
            else:
                return {"status": "error", "message": "Google Sheets Slow Moving timeout (>60s). Sedang diproses di background."}
        except Exception as e:
            if attempt == 0:
                time.sleep(2)
            else:
                print(f"⚠️ Error Webhook Sheets Slow Moving Status: {e}")
                return {"status": "error", "message": f"Koneksi Google Sheets gagal: {e}"}

# ==============================================================================
# 6. ROUTE ENDPOINTS
# ==============================================================================
@app.route('/', methods=['GET'])
def home():
    return "✅ WhatsApp Webhook & Reprice Bot IDWX is RUNNING!", 200

def is_valid_green_api_webhook_auth(auth_header):
    """
    Memvalidasi header HTTP Authorization dari Green API webhook menggunakan constant-time comparison.
    Mendukung format 'Bearer <token>' (default Green API) maupun '<token>' langsung.
    Fail-closed: menolak request jika GREEN_API_WEBHOOK_TOKEN kosong atau header tidak cocok.
    """
    expected = (GREEN_API_WEBHOOK_TOKEN or "").strip()
    if not expected:
        return False
    provided = (auth_header or "").strip()
    if not provided:
        return False

    expected_bare = re.sub(r'^bearer\s+', '', expected, flags=re.IGNORECASE).strip()
    provided_bare = re.sub(r'^bearer\s+', '', provided, flags=re.IGNORECASE).strip()

    if hmac.compare_digest(provided, expected):
        return True
    if re.match(r'^bearer\s+\S+$', provided, flags=re.IGNORECASE) and hmac.compare_digest(provided_bare, expected_bare):
        return True
    if re.match(r'^bearer\s+\S+$', expected, flags=re.IGNORECASE) and hmac.compare_digest(provided, expected_bare):
        return True
    return False

@app.route('/wa-webhook', methods=['POST'])
def wa_webhook():
    chat_id = ""
    sender_name = "Staff"
    caption = ""
    try:
        # 0. Validasi Autentikasi Webhook Green API (Header Authorization / webhookUrlToken)
        req_headers = getattr(request, "headers", None)
        auth_header = req_headers.get("Authorization", "") if hasattr(req_headers, "get") else ""
        if not is_valid_green_api_webhook_auth(auth_header):
            print("🚫 Ditolak: Request ke /wa-webhook gagal validasi Authorization token Green API.")
            return jsonify({"status": "unauthorized", "reason": "Invalid or missing webhook authorization token"}), 401

        payload = request.get_json(force=True) or {}

        # 1. Filter Instan: Hanya proses event pesan masuk (incomingMessageReceived)
        # Mengabaikan event statusMessage, outgoingAPIMessageReceived, stateInstanceChanged dll dalam < 1ms
        type_webhook = payload.get("typeWebhook", "")
        if type_webhook and type_webhook != "incomingMessageReceived":
            return jsonify({"status": "ignored", "reason": f"Non-incoming webhook type: {type_webhook}"}), 200

        # 2. Deduplikasi Pesan (Mencegah retry / double processing yang membebani antrian worker)
        id_message = payload.get("idMessage", "")
        if id_message:
            if id_message in PROCESSED_MESSAGE_IDS:
                print(f"⏭️ Diabaikan: Pesan ID '{id_message}' sudah pernah diproses sebelumnya (Deduplikasi).")
                return jsonify({"status": "ignored", "reason": "Duplicate message ID"}), 200
            PROCESSED_MESSAGE_IDS[id_message] = time.time()
            if len(PROCESSED_MESSAGE_IDS) > MAX_PROCESSED_IDS:
                PROCESSED_MESSAGE_IDS.popitem(last=False)

        sender_data = payload.get("senderData", {})
        chat_id = sender_data.get("chatId", "")
        sender_name = sender_data.get("senderName") or sender_data.get("senderContactName") or "Staff"

        print(f"📡 Event Chat ID: {chat_id} dari: {sender_name}")
        allowed_targets = [g.strip().lower() for g in TARGET_GROUP_ID.split(",") if g.strip()]
        if not allowed_targets or chat_id.strip().lower() not in allowed_targets:
            print(f"⏭️ Diabaikan: Chat berasal dari {chat_id}, bukan target terdaftar ({allowed_targets}).")
            return jsonify({"status": "ignored", "reason": "Not target group/chat"}), 200

        message_data = payload.get("messageData", {})
        type_msg = message_data.get("typeMessage", "")

        image_url = ""
        jpeg_thumbnail_b64 = None
        quoted_sku = None

        if type_msg == "imageMessage":
            file_data = message_data.get("fileMessageData", {})
            caption = file_data.get("caption", "").strip()
            image_url = file_data.get("downloadUrl", "").strip()
            jpeg_thumbnail_b64 = file_data.get("jpegThumbnail", "").strip()
        elif type_msg == "documentMessage":
            file_data = message_data.get("fileMessageData", {})
            mime_type = file_data.get("mimeType", "").lower()
            file_name = file_data.get("fileName", "").lower()
            if mime_type.startswith("image/") or file_name.endswith(('.jpg', '.jpeg', '.png', '.webp')):
                type_msg = "imageMessage"
                caption = file_data.get("caption", "").strip()
                image_url = file_data.get("downloadUrl", "").strip()
                jpeg_thumbnail_b64 = file_data.get("jpegThumbnail", "").strip()
        elif type_msg == "textMessage":
            caption = message_data.get("textMessageData", {}).get("textMessage", "").strip()
        elif type_msg == "extendedTextMessage":
            ext_data = message_data.get("extendedTextMessageData", {})
            caption = ext_data.get("text", "").strip()
            quoted_msg = ext_data.get("quotedMessage", {})
            quoted_sku = extract_sku_from_quoted_message(quoted_msg)
        else:
            return jsonify({"status": "ignored", "reason": "Unsupported message type"}), 200

        # Filter Laporan / Notifikasi Bot IDWX: Abaikan agar tidak diproses ulang / masuk draft
        if is_bot_report_message(caption):
            print(f"⏭️ Diabaikan: Pesan terdeteksi sebagai Laporan/Notifikasi Bot IDWX, bukan perintah atau input baru.")
            return jsonify({"status": "ignored", "reason": "Bot report or notification ignored"}), 200

        # ======================================================================
        # JALUR 0: IDENTIFIKASI JAM TANGAN DARI FOTO (MULTIMODAL GEMINI VISION)
        # ======================================================================
        # Khusus memanggil fitur IDENTIFIKASI JAM TANGAN IDWX jika user melampirkan foto
        # dan menyertakan kata kunci 'identifikasi' (atau 'identify') pada caption.
        is_identifikasi_cmd = is_identification_request(caption)

        if type_msg == "imageMessage" and is_identifikasi_cmd:
            # Pengecekan grup/chat yang dikecualikan dari identifikasi visual (misal Group Foto Studio)
            if is_chat_excluded_from_identification(chat_id):
                print(f"⏭️ Diabaikan: Chat {chat_id} dikecualikan dari fitur identifikasi jam tangan visual.")
                return jsonify({"status": "ignored", "reason": "Excluded chat/group for watch identification"}), 200

            # Khusus untuk Group Chat WhatsApp (@g.us), user wajib tag/mention kontak bot terlebih dahulu
            if is_group_chat(chat_id) and not is_bot_tagged_in_group_message(payload, caption):
                print(
                    f"⏭️ Diabaikan: Identifikasi di grup {chat_id} memerlukan tag/mention kontak bot terlebih dahulu "
                    f"(wid={payload.get('instanceData', {}).get('wid', '')}, caption='{caption[:80]}')."
                )
                return jsonify({"status": "ignored", "reason": "Bot must be tagged/mentioned for identification in group chat"}), 200

            if not image_url and not jpeg_thumbnail_b64:
                return jsonify({"status": "ignored", "reason": "Empty image URL and thumbnail"}), 200

            clean_ident_caption = strip_bot_mentions(caption, payload)
            caption_log = f" (caption: '{caption}')" if caption else ""
            print(f"📸 Menerima foto jam tangan dengan kata kunci identifikasi{caption_log} dari: {sender_name}. Menjalankan Gemini Vision...")
            gemini_info = identify_watch_with_gemini(
                image_url=image_url,
                jpeg_thumbnail=jpeg_thumbnail_b64,
                chat_id=chat_id,
                id_message=id_message
            )
            if not gemini_info:
                pesan_err = (
                    "⚠️ *IDENTIFIKASI GAGAL*\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    "Maaf, sistem tidak dapat mengidentifikasi jam tangan dari foto yang dikirimkan. Pastikan foto jam terlihat jelas pada bagian dial / merek."
                )
                kirim_balasan_wa(chat_id, pesan_err)
                return jsonify({"status": "failed", "reason": "Gemini vision failed"}), 200

            # Cari produk AKTIF yang cocok di Shopify, dengan konteks caption user jika ada
            shopify_match = find_active_watch_in_shopify(gemini_info, user_caption=clean_ident_caption)
            clean_gemini_info = {k: v for k, v in gemini_info.items() if not isinstance(v, (bytes, bytearray))}
            if not shopify_match:
                pesan_err = (
                    f"⚠️ *PRODUK TIDAK DITEMUKAN DI SHOPIFY*\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"Merek/Model terdeteksi: *{gemini_info.get('brand', '')} {gemini_info.get('model', '')}*\n"
                    f"Namun tidak ditemukan produk aktif yang cocok di etalase toko Shopify."
                )
                kirim_balasan_wa(chat_id, pesan_err)
                return jsonify({"status": "not_found", "gemini_info": clean_gemini_info}), 200

            matched_sku = shopify_match["sku"]
            matched_title = shopify_match["title"]
            formatted_price = shopify_match["formatted_price"]
            numeric_price = shopify_match["numeric_price"]
            matched_location = shopify_match.get("location", "ada di shopify")

            # Cek Blogspot jika ada untuk label
            service = get_blogger_service()
            post = find_blogger_post_by_code(service, matched_sku) if service else None

            # Tentukan lokasi spreadsheet (Tab & Nomor Baris), form konsinyasi, dan owner/sales jika ada
            sheet_res = resolve_watch_spreadsheet_location(
                matched_sku,
                blogger_post=post,
                return_form=True,
                shopify_product=shopify_match.get("product_node")
            )
            if isinstance(sheet_res, (tuple, list)):
                if len(sheet_res) >= 4:
                    sheet_info, form_content, owner, sales = sheet_res[0], sheet_res[1], sheet_res[2], sheet_res[3]
                elif len(sheet_res) == 3:
                    sheet_info, form_content, owner = sheet_res[0], sheet_res[1], sheet_res[2]
                    sales = ""
                elif len(sheet_res) == 2:
                    sheet_info, form_content = sheet_res[0], sheet_res[1]
                    owner = ""
                    sales = ""
                else:
                    sheet_info = sheet_res[0]
                    form_content = ""
                    owner = ""
                    sales = ""
            else:
                sheet_info = str(sheet_res)
                form_content = ""
                owner = ""
                sales = ""

            # Pengamanan tambahan: jika form_content masih kosong, ambil dari Shopify atau Blogger
            if not form_content:
                if shopify_match.get("product_node"):
                    form_content = extract_description_from_shopify_html(
                        shopify_match["product_node"].get("descriptionHtml", ""),
                        title=matched_title
                    )
                if not form_content and post:
                    form_content = extract_takedown_description_from_post(post)

            # Ekstrak owner/sales dari form_content jika belum terisi
            if form_content:
                if not owner:
                    m_owner = re.search(r'(?:^|\n)\s*(?:Nama|Owner)\s*:\s*([^\n\r]+)', form_content, re.IGNORECASE)
                    if m_owner:
                        owner = m_owner.group(1).strip()
                if not sales:
                    m_sales = re.search(r'(?:^|\n)\s*(?:Order\s+received\s+by|Sales)\s*:\s*([^\n\r]+)', form_content, re.IGNORECASE)
                    if m_sales:
                        sales = m_sales.group(1).strip()

            # Simpan ke sesi jam tangan aktif bersama (disk & memori)
            session_data = {
                "sku": matched_sku,
                "title": matched_title,
                "formatted_price": formatted_price,
                "numeric_price": numeric_price,
                "sheet_info": sheet_info,
                "form_content": form_content,
                "owner": owner,
                "sales": sales,
                "location": matched_location,
                "timestamp": time.time()
            }
            save_identified_session(chat_id, session_data)

            # Kirim pesan identifikasi lengkap dengan opsi Aksi Cepat (termasuk status lokasi dinamis, form konsinyasi, atau owner/sales)
            pesan_id = format_watch_identification_message(
                matched_title,
                matched_sku,
                formatted_price,
                sheet_info,
                location=matched_location,
                form_content=form_content,
                owner=owner,
                sales=sales
            )
            kirim_balasan_wa(chat_id, pesan_id)

            return jsonify({
                "status": "success",
                "action": "identify_watch",
                "gemini": clean_gemini_info,
                "shopify": shopify_match,
                "sheet_info": sheet_info,
                "form_content": form_content,
                "owner": owner,
                "sales": sales
            }), 200

        if not caption:
            return jsonify({"status": "ignored", "reason": "Empty message"}), 200

        # ======================================================================
        # JALUR PEMBATALAN / ABAIKAN IDENTIFIKASI
        # ======================================================================
        if is_cancellation_chat(caption):
            active_watch, expired_watch = pop_identified_session(chat_id)
            if active_watch:
                pesan_batal = (
                    "❌ *Identifikasi jam tangan dibatalkan.*\n"
                    f"Tidak ada perubahan yang dilakukan untuk *{active_watch.get('title', 'produk')}* (`{active_watch.get('sku', '')}`)."
                )
            elif expired_watch:
                pesan_batal = (
                    "⏱️ *SESI IDENTIFIKASI SUDAH KEDALUWARSA (2 MENIT)*\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    f"Sesi untuk *{expired_watch.get('title', 'produk')}* sebelumnya telah otomatis dibatalkan karena tidak ada tindakan dalam 2 menit.\n\n"
                    "Tidak ada perubahan status/harga yang dilakukan."
                )
            else:
                pesan_batal = "ℹ️ *Tidak ada sesi identifikasi jam tangan yang aktif.*"
            kirim_balasan_wa(chat_id, pesan_batal)
            return jsonify({"status": "cancelled", "watch": active_watch or expired_watch}), 200

        # Resolusi fallback SKU dari quoted message atau sesi identifikasi aktif lintas worker
        fallback_sku = quoted_sku
        active_sess = None
        expired_sess = None
        if not fallback_sku:
            active_sess, expired_sess = get_identified_session(chat_id)
            if active_sess:
                fallback_sku = active_sess.get("sku")

        # Cek apakah pesan merupakan perintah lengkap dengan SKU yang eksplisit
        explicit_reprice_cmd = parse_reprice_chat(caption, fallback_sku=None)
        explicit_takedown_cmd = parse_takedown_chat(caption, fallback_sku=None)
        explicit_repost_cmd = parse_repost_chat(caption)
        has_explicit_sku = bool(explicit_reprice_cmd or explicit_takedown_cmd or explicit_repost_cmd)

        # Cek apakah user mengirim perintah aksi cepat tanpa SKU (memerlukan sesi identifikasi aktif / quote)
        is_bare_reprice = (not has_explicit_sku) and bool(parse_reprice_chat(caption, fallback_sku="DUMMY_FALLBACK"))
        is_bare_takedown = (not has_explicit_sku) and (caption.lower().strip() in ["sold", "laku", "on hold", "onhold", "hold", "takedown"])
        is_bare_action = is_bare_reprice or is_bare_takedown

        if is_bare_action and not fallback_sku and not (type_msg == "imageMessage" and image_url):
            # Hormati aturan pembatasan grup per function agar tidak membalas spam di grup yang tidak berhak
            if is_bare_reprice and not is_chat_allowed_for_reprice_repost(chat_id):
                print(f"⏭️ Diabaikan: Perintah REPRICE tidak diizinkan di chat/grup {chat_id}.")
                return jsonify({"status": "ignored", "reason": "Chat/group not allowed for REPRICE/REPOST"}), 200
            if is_bare_takedown and not is_chat_allowed_for_sold_takedown_hold(chat_id):
                print(f"⏭️ Diabaikan: Perintah SOLD/TAKEDOWN/ON HOLD tidak diizinkan di chat/grup {chat_id}.")
                return jsonify({"status": "ignored", "reason": "Chat/group not allowed for SOLD/TAKEDOWN/ON_HOLD"}), 200

            if expired_sess:
                title_exp = expired_sess.get("title", "produk")
                sku_exp = expired_sess.get("sku", "")
                sku_str = f" (`{sku_exp}`)" if sku_exp else ""
                pesan_exp = (
                    "⏱️ *SESI IDENTIFIKASI KEDALUWARSA (2 MENIT)*\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    f"Sesi aksi cepat untuk *{title_exp}*{sku_str} telah otomatis dibatalkan karena melebihi batas waktu 2 menit tanpa tindakan.\n\n"
                    "Tidak ada perubahan status/harga yang dilakukan. Silakan kirim foto kembali jika ingin melakukan aksi cepat."
                )
                kirim_balasan_wa(chat_id, pesan_exp)
                return jsonify({"status": "expired", "reason": "Identification session expired (> 2 mins)"}), 200
            else:
                pesan_no_sess = (
                    "ℹ️ *Tidak ada sesi identifikasi jam tangan yang aktif.*\n\n"
                    "Silakan kirim foto jam tangan terlebih dahulu atau sertakan SKU pada pesan Anda.\n"
                    "Contoh: *sold [SKU]* atau *reprice [SKU] [harga]*"
                )
                kirim_balasan_wa(chat_id, pesan_no_sess)
                return jsonify({"status": "ignored", "reason": "No active session for bare action"}), 200

        # Jika user mengirim foto dengan caption aksi langsung tanpa mengetik SKU (misal: foto + "sold", foto + "reprice 650jt"):
        if type_msg == "imageMessage" and image_url and not fallback_sku and not has_explicit_sku and not is_chat_excluded_from_identification(chat_id):
            action_caption_clean = strip_bot_mentions(caption, payload)
            is_photo_takedown_caption = action_caption_clean.lower().strip() in ["sold", "laku", "on hold", "onhold", "hold", "takedown"]
            is_photo_reprice_caption = bool(re.match(r'^(REPRICE|HARGA\s+BARU|HARGA_BARU)(?:\s*/\s*|\s+)(.+)$', action_caption_clean.strip(), re.IGNORECASE | re.DOTALL))
            is_action_caption = is_bare_action or is_photo_takedown_caption or is_photo_reprice_caption
            if is_action_caption:
                if (is_photo_reprice_caption or is_bare_reprice) and not is_chat_allowed_for_reprice_repost(chat_id):
                    print(f"⏭️ Diabaikan: Foto aksi REPRICE tidak diizinkan di chat/grup {chat_id}.")
                    return jsonify({"status": "ignored", "reason": "Chat/group not allowed for REPRICE/REPOST"}), 200
                if (is_photo_takedown_caption or is_bare_takedown) and not is_chat_allowed_for_sold_takedown_hold(chat_id):
                    print(f"⏭️ Diabaikan: Foto aksi SOLD/TAKEDOWN/ON HOLD tidak diizinkan di chat/grup {chat_id}.")
                    return jsonify({"status": "ignored", "reason": "Chat/group not allowed for SOLD/TAKEDOWN/ON_HOLD"}), 200
                if is_group_chat(chat_id) and not is_bot_tagged_in_group_message(payload, caption):
                    print(f"⏭️ Diabaikan: Auto-identifikasi foto aksi '{caption}' di grup {chat_id} memerlukan tag/mention kontak bot terlebih dahulu.")
                else:
                    caption = action_caption_clean
                    print(f"📸 Menerima foto dengan caption aksi '{caption}' dari: {sender_name}. Menjalankan identifikasi Gemini Vision...")
                    g_info = identify_watch_with_gemini(
                        image_url=image_url,
                        jpeg_thumbnail=jpeg_thumbnail_b64,
                        chat_id=chat_id,
                        id_message=id_message
                    )
                    if g_info:
                        s_match = find_active_watch_in_shopify(g_info, user_caption=caption)
                        if s_match and s_match.get("sku"):
                            fallback_sku = s_match["sku"]
                            print(f"✅ SKU otomatis teridentifikasi dari foto untuk aksi langsung: {fallback_sku}")

        # ======================================================================
        # JALUR A: PERINTAH REPRICE / HARGA BARU
        # ======================================================================
        reprice_cmd = parse_reprice_chat(caption, fallback_sku=fallback_sku)
        if reprice_cmd:
            if not is_chat_allowed_for_reprice_repost(chat_id):
                print(f"⏭️ Diabaikan: Perintah REPRICE dari {chat_id} tidak termasuk grup yang diizinkan ({REPRICE_REPOST_TARGETS}).")
                return jsonify({"status": "ignored", "reason": "Chat/group not allowed for REPRICE/REPOST"}), 200
            pop_identified_session(chat_id)
            sku = reprice_cmd["code"]
            cmd_type = reprice_cmd["command_type"]
            formatted_price = reprice_cmd["formatted_price"]
            numeric_price = reprice_cmd["numeric_price"]

            print(f"⚡ Menerima Perintah {cmd_type} untuk SKU: '{sku}' dengan harga: {formatted_price}")

            # 1. Update Shopify (Multi-Level Smart Matching)
            shopify_res = update_shopify_reprice(sku, cmd_type, numeric_price, blogger_post=None)
            shopify_product_title = shopify_res.get("product_title", "")

            # 2. Update Blogspot dengan Filter SKU Ketat & Validasi Merek
            blogger_res = {"status": "skipped", "message": "Blogger service not configured"}
            is_consign_ps = False
            is_consign_po = False
            is_featured = False
            service = get_blogger_service()
            post = None
            if service:
                post = find_blogger_post_by_code(service, sku, expected_title=shopify_product_title)
                if post:
                    post_title = post.get("title", "")
                    # Safety Guard: Benturan Merek
                    if shopify_product_title:
                        conflict, b_blog, b_shop = is_brand_conflict(post_title, shopify_product_title)
                        if conflict:
                            print(f"🚨 ALERT: Benturan merek terdeteksi! Blogspot '{b_blog}' vs Shopify '{b_shop}'. Membatalkan reprice Blogspot demi keamanan.")
                            blogger_res = {
                                "status": "mismatch_aborted",
                                "post_title": post_title,
                                "brand_blog": b_blog,
                                "brand_shop": b_shop,
                                "message": f"Dibatalkan otomatis demi keamanan: Merek Blogspot ({b_blog}) berbeda dengan Shopify ({b_shop})"
                            }
                        else:
                            blogger_res = update_blogger_reprice(service, post, cmd_type, formatted_price)
                    else:
                        blogger_res = update_blogger_reprice(service, post, cmd_type, formatted_price)

                    post_labels = post.get("labels", [])
                    is_consign_ps = any("CONSIGNMENT_PS" in l.upper() or "CONSINGMENT_PS" in l.upper() for l in post_labels)
                    is_consign_po = any("CONSIGNMENT_PO" in l.upper() or "CONSINGMENT_PO" in l.upper() for l in post_labels) or sku.upper().startswith("CPO")
                    is_featured = any("FEATURED" in l.upper() for l in post_labels)
                else:
                    blogger_res = {"status": "not_found", "message": f"Postingan dengan kode {sku} tidak ditemukan di Blogspot."}

            # 3. Update Google Spreadsheet
            canonical_sku = shopify_res.get("matched_sku") or (extract_sku_from_blogger_post(post)[0] if post else None) or clean_sku_string(sku)
            
            updated_in_sheet = False

            # 3a. Update Spreadsheet Consignment PS (jika ada label CONSIGNMENT_PS)
            sheet_consign_ps_res = {"status": "skipped", "message": "Bukan tag CONSIGNMENT_PS"}
            if is_consign_ps:
                print(f"📌 Produk '{canonical_sku}' memiliki label CONSIGNMENT_PS. Memperbarui Google Spreadsheet Consignment (Tab PHOTO STUDIO)...")
                res_ps = update_consignment_ps_sheet(canonical_sku, cmd_type, formatted_price, numeric_price)
                sheet_consign_ps_res = res_ps
                if res_ps.get("status") == "success":
                    updated_in_sheet = True

            # 3b. Update Spreadsheet Consignment PO (jika ada label CONSIGNMENT_PO atau CPO)
            sheet_consign_po_res = {"status": "skipped", "message": "Bukan tag CONSIGNMENT_PO"}
            if is_consign_po or sku.upper().startswith("CPO"):
                print(f"📌 Produk '{canonical_sku}' memiliki label CONSIGNMENT_PO / CPO. Memperbarui Google Spreadsheet Consignment (Tab PHOTO OWNER)...")
                res_po = update_consignment_po_sheet(canonical_sku, cmd_type, formatted_price, numeric_price)
                sheet_consign_po_res = res_po
                if res_po.get("status") == "success":
                    is_consign_po = True
                    updated_in_sheet = True

            # 3c. Update Spreadsheet Slow Moving (jika ada label FEATURED)
            sheet_slow_moving_res = {"status": "skipped", "message": "Bukan tag FEATURED"}
            if is_featured:
                print(f"⭐ Produk '{canonical_sku}' memiliki label FEATURED. Memperbarui Google Spreadsheet Slow Moving (Tab ALL STOCK)...")
                res_feat = update_slow_moving_sheet(sku, cmd_type, formatted_price, numeric_price, canonical_sku=canonical_sku)
                sheet_slow_moving_res = res_feat
                if res_feat.get("status") == "success":
                    is_featured = True
                    updated_in_sheet = True

            # 3d. SMART FALLBACK jika belum terupdate (misal Blogspot tidak memiliki label yang sesuai)
            if not updated_in_sheet:
                print(f"🔍 Mencari SKU '{canonical_sku}' langsung di Google Spreadsheet untuk Reprice (Smart Fallback)...")
                target_sheet = "PHOTO OWNER" if sku.upper().startswith("CPO") else "PHOTO STUDIO"
                res_primary = update_consignment_sheet(canonical_sku, cmd_type, formatted_price, numeric_price, sheet_name=target_sheet)
                if res_primary.get("status") == "success":
                    if target_sheet == "PHOTO OWNER":
                        is_consign_po = True
                        sheet_consign_po_res = res_primary
                    else:
                        is_consign_ps = True
                        sheet_consign_ps_res = res_primary
                    updated_in_sheet = True
                    print(f"✅ SKU '{canonical_sku}' berhasil ditemukan dan di-reprice di Consignment Tab {target_sheet} (Baris {res_primary.get('row', '-')})")
                else:
                    alt_sheet = "PHOTO STUDIO" if target_sheet == "PHOTO OWNER" else "PHOTO OWNER"
                    res_alt = update_consignment_sheet(canonical_sku, cmd_type, formatted_price, numeric_price, sheet_name=alt_sheet)
                    if res_alt.get("status") == "success":
                        if alt_sheet == "PHOTO OWNER":
                            is_consign_po = True
                            sheet_consign_po_res = res_alt
                        else:
                            is_consign_ps = True
                            sheet_consign_ps_res = res_alt
                        updated_in_sheet = True
                        print(f"✅ SKU '{canonical_sku}' berhasil ditemukan dan di-reprice di Consignment Tab {alt_sheet} (Baris {res_alt.get('row', '-')})")
                    else:
                        print(f"🔍 SKU '{sku}' tidak ditemukan di Consignment. Memeriksa Spreadsheet Slow Moving (Tab ALL STOCK)...")
                        res_sm = update_slow_moving_sheet(sku, cmd_type, formatted_price, numeric_price, canonical_sku=canonical_sku)
                        if res_sm.get("status") == "success":
                            is_featured = True
                            sheet_slow_moving_res = res_sm
                            updated_in_sheet = True
                            print(f"✅ Ditemukan dan berhasil di-reprice di Spreadsheet Slow Moving (Baris {res_sm.get('row', '-')}, Tab {res_sm.get('tab_name', '-')})")
                        else:
                            print(f"ℹ️ SKU '{sku}' juga tidak ditemukan di Slow Moving.")

            # 4. Kirim Balasan Laporan Lengkap ke WhatsApp
            status_blog_icon = "✅" if blogger_res.get("status") == "success" else "⚠️"
            status_shop_icon = "✅" if shopify_res.get("status") == "success" else "⚠️"

            sku_display = sku
            if shopify_res.get("matched_sku") and shopify_res.get("matched_sku").upper() != clean_sku_string(sku).upper():
                sku_display += f" _(Shopify: {shopify_res.get('matched_sku')})_"

            pesan_konfirmasi = (
                f"🏷️ *LAPORAN {cmd_type} IDWX*\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🔢 *Kode / SKU:* {sku_display}\n"
                f"💰 *Harga Baru:* {formatted_price}\n"
                f"👤 *Diupdate oleh:* {sender_name}\n\n"
                f"{status_blog_icon} *Blogspot:* {blogger_res.get('post_title', blogger_res.get('message', 'Sukses'))}\n"
            )
            if blogger_res.get("publish_date"):
                pesan_konfirmasi += f"   • Publish Date: {blogger_res.get('publish_date')}\n"

            pesan_konfirmasi += f"{status_shop_icon} *Shopify:* {shopify_res.get('product_title', shopify_res.get('message', 'Sukses'))}\n"

            # Bagian Status Spreadsheet
            if is_consign_ps or sheet_consign_ps_res.get("status") == "success":
                status_consign_icon = "✅" if sheet_consign_ps_res.get("status") == "success" else "⚠️"
                pesan_konfirmasi += f"{status_consign_icon} *Spreadsheet (Consignment PS):* "
                if sheet_consign_ps_res.get("status") == "success":
                    tracking_info = f", {sheet_consign_ps_res.get('tracking_checked')}" if sheet_consign_ps_res.get('tracking_checked') else ""
                    pesan_konfirmasi += f"Status diubah ke *Reprice/post* (Baris {sheet_consign_ps_res.get('row', '-')}, Tab PHOTO STUDIO{tracking_info})\n"
                else:
                    pesan_konfirmasi += f"{sheet_consign_ps_res.get('message', 'Gagal')}\n"

            if is_consign_po or sheet_consign_po_res.get("status") == "success":
                status_consign_po_icon = "✅" if sheet_consign_po_res.get("status") == "success" else "⚠️"
                pesan_konfirmasi += f"{status_consign_po_icon} *Spreadsheet (Consignment PO):* "
                if sheet_consign_po_res.get("status") == "success":
                    tracking_info = f", {sheet_consign_po_res.get('tracking_checked')}" if sheet_consign_po_res.get('tracking_checked') else ""
                    pesan_konfirmasi += f"Status diubah ke *Reprice/post* (Baris {sheet_consign_po_res.get('row', '-')}, Tab PHOTO OWNER{tracking_info})\n"
                else:
                    pesan_konfirmasi += f"{sheet_consign_po_res.get('message', 'Gagal')}\n"

            if is_featured or sheet_slow_moving_res.get("status") == "success":
                status_slow_icon = "✅" if sheet_slow_moving_res.get("status") == "success" else "⚠️"
                pesan_konfirmasi += f"{status_slow_icon} *Spreadsheet (Slow Moving):* "
                if sheet_slow_moving_res.get("status") == "success":
                    pesan_konfirmasi += f"Status diubah ke *REPRICE* (Baris {sheet_slow_moving_res.get('row', '-')}, Tab {sheet_slow_moving_res.get('tab_name', 'ALL STOCK')})\n"
                else:
                    pesan_konfirmasi += f"{sheet_slow_moving_res.get('message', 'Gagal')}\n"

            if (not is_consign_ps and not is_consign_po and not is_featured and
                sheet_consign_ps_res.get("status") != "success" and
                sheet_consign_po_res.get("status") != "success" and
                sheet_slow_moving_res.get("status") != "success"):
                pesan_konfirmasi += "⏭️ *Spreadsheet:* Dilewati (Bukan tag CONSIGNMENT_PS / CONSIGNMENT_PO / FEATURED)\n"

            kirim_balasan_wa(chat_id, pesan_konfirmasi.strip())
            # Kirim juga salinan feedback REPRICE ke grup feedback tambahan (jika dikonfigurasi di .env)
            for extra_gid in REPRICE_FEEDBACK_EXTRA_TARGETS:
                if extra_gid and extra_gid.strip().lower() != chat_id.strip().lower():
                    print(f"📤 Meneruskan laporan {cmd_type} ke grup feedback tambahan: {extra_gid}")
                    kirim_balasan_wa(extra_gid, pesan_konfirmasi.strip())

            return jsonify({
                "status": "success",
                "command": cmd_type,
                "sku": sku,
                "numeric_price": numeric_price,
                "formatted_price": formatted_price,
                "blogger": blogger_res,
                "shopify": shopify_res,
                "spreadsheet_consignment_ps": sheet_consign_ps_res,
                "spreadsheet_consignment_po": sheet_consign_po_res,
                "spreadsheet_slow_moving": sheet_slow_moving_res
            }), 200


        # ======================================================================
        # JALUR B: PERINTAH TAKEDOWN / SOLD / ON HOLD
        # ======================================================================
        takedown_cmd = parse_takedown_chat(caption, fallback_sku=fallback_sku)
        if takedown_cmd:
            if not is_chat_allowed_for_sold_takedown_hold(chat_id):
                print(f"⏭️ Diabaikan: Perintah {takedown_cmd.get('command_type')} dari {chat_id} tidak termasuk grup yang diizinkan ({SOLD_TAKEDOWN_HOLD_TARGETS}).")
                return jsonify({"status": "ignored", "reason": "Chat/group not allowed for SOLD/TAKEDOWN/ON_HOLD"}), 200
            pop_identified_session(chat_id)
            sku = takedown_cmd["code"]
            cmd_type = takedown_cmd["command_type"]
            status_text = takedown_cmd["status_text"]
            cmd_title = cmd_type.replace("_", " ")
            print(f"🗑️ Menerima Perintah {cmd_type} (Status: {status_text}) untuk SKU: '{sku}' dari: {sender_name}")

            # 1. Update Shopify: Status DRAFT & Stock 0
            shopify_res = update_shopify_takedown(sku)
            shopify_product_title = shopify_res.get("product_title", "")

            # 2. Cari & Proses Postingan di Blogspot
            service = get_blogger_service()
            post = None
            blogger_res = {"status": "skipped", "message": "Blogger service tidak aktif"}
            photo_url = None
            post_description = ""
            is_consign_ps = False
            is_consign_po = False
            is_featured = False

            if service:
                # Cari postingan dengan filter SKU ketat & verifikasi expected_title
                post = find_blogger_post_by_code(service, sku, expected_title=shopify_product_title)
                if post:
                    post_title = post.get("title", "")
                    photo_url = extract_first_image_from_post(post)
                    post_description = extract_takedown_description_from_post(post)
                    post_labels = post.get("labels", [])
                    is_consign_ps = any("CONSIGNMENT_PS" in l.upper() or "CONSINGMENT_PS" in l.upper() for l in post_labels)
                    is_consign_po = any("CONSIGNMENT_PO" in l.upper() or "CONSINGMENT_PO" in l.upper() for l in post_labels) or sku.upper().startswith("CPO")
                    is_featured = any("FEATURED" in l.upper() for l in post_labels)

                    # Safety Guard: Periksa benturan merek antara Blogspot dan Shopify
                    if shopify_product_title:
                        conflict, b_blog, b_shop = is_brand_conflict(post_title, shopify_product_title)
                        if conflict:
                            print(f"🚨 ALERT: Benturan merek terdeteksi! Blogspot '{b_blog}' vs Shopify '{b_shop}'. Membatalkan takedown Blogspot demi keamanan.")
                            blogger_res = {
                                "status": "mismatch_aborted",
                                "post_title": post_title,
                                "brand_blog": b_blog,
                                "brand_shop": b_shop,
                                "message": f"Dibatalkan otomatis demi keamanan: Merek Blogspot ({b_blog}) berbeda dengan Shopify ({b_shop})"
                            }
                        else:
                            blogger_res = delete_blogger_post(service, post)
                    else:
                        blogger_res = delete_blogger_post(service, post)
                else:
                    blogger_res = {"status": "not_found", "message": f"Postingan dengan kode {sku} tidak ditemukan di Blogspot."}

            # 3. Update Google Spreadsheet
            canonical_sku = (extract_sku_from_blogger_post(post)[0] if post else None) or shopify_res.get("matched_sku") or clean_sku_string(sku)
            sheet_consign_ps_res = {"status": "skipped", "message": "Bukan tag CONSIGNMENT_PS"}
            sheet_consign_po_res = {"status": "skipped", "message": "Bukan tag CONSIGNMENT_PO"}
            sheet_slow_moving_res = {"status": "skipped", "message": "Bukan tag FEATURED"}

            updated_in_sheet = False

            # Prioritas 1: Berdasarkan Label Blogspot (jika ada)
            if is_consign_ps:
                print(f"📌 Produk '{canonical_sku}' memiliki label CONSIGNMENT_PS. Memperbarui Google Spreadsheet Consignment (Tab PHOTO STUDIO) status ke '{status_text}'...")
                res_ps = update_consignment_status_sheet(canonical_sku, status_text, sheet_name="PHOTO STUDIO")
                sheet_consign_ps_res = res_ps
                if res_ps.get("status") == "success":
                    is_consign_ps = True
                    updated_in_sheet = True

            elif is_consign_po or sku.upper().startswith("CPO"):
                print(f"📌 Produk '{canonical_sku}' memiliki label CONSIGNMENT_PO / CPO. Memperbarui Google Spreadsheet Consignment (Tab PHOTO OWNER) status ke '{status_text}'...")
                res_po = update_consignment_status_sheet(canonical_sku, status_text, sheet_name="PHOTO OWNER")
                sheet_consign_po_res = res_po
                if res_po.get("status") == "success":
                    is_consign_po = True
                    updated_in_sheet = True

            if is_featured:
                print(f"⭐ Produk '{canonical_sku}' memiliki label FEATURED. Memperbarui Google Spreadsheet Slow Moving (Tab ALL STOCK) status ke '{status_text}'...")
                res_feat = update_slow_moving_status_sheet(sku, status_text, canonical_sku=canonical_sku)
                sheet_slow_moving_res = res_feat
                if res_feat.get("status") == "success":
                    is_featured = True
                    updated_in_sheet = True

            # Prioritas 2 (SMART FALLBACK): Jika belum berhasil diperbarui di spreadsheet manapun
            # (misal karena postingan Blogspot tidak punya label CONSIGNMENT_PS/PO/FEATURED, label belum lengkap, atau postingan tidak ada di Blogspot),
            # lakukan pencarian langsung ke Google Spreadsheet (PHOTO STUDIO, PHOTO OWNER, dan Slow Moving).
            if not updated_in_sheet:
                print(f"🔍 Mencari SKU '{canonical_sku}' langsung di Google Spreadsheet (Smart Fallback)...")
                target_sheet = "PHOTO OWNER" if sku.upper().startswith("CPO") else "PHOTO STUDIO"
                sheet_res = update_consignment_status_sheet(canonical_sku, status_text, sheet_name=target_sheet)

                if sheet_res.get("status") == "success":
                    if target_sheet == "PHOTO OWNER":
                        is_consign_po = True
                        sheet_consign_po_res = sheet_res
                    else:
                        is_consign_ps = True
                        sheet_consign_ps_res = sheet_res
                    updated_in_sheet = True
                    print(f"✅ SKU '{canonical_sku}' berhasil ditemukan dan diupdate di Consignment Tab {target_sheet} (Baris {sheet_res.get('row', '-')})")
                else:
                    alt_sheet = "PHOTO STUDIO" if target_sheet == "PHOTO OWNER" else "PHOTO OWNER"
                    alt_res = update_consignment_status_sheet(canonical_sku, status_text, sheet_name=alt_sheet)
                    if alt_res.get("status") == "success":
                        if alt_sheet == "PHOTO OWNER":
                            is_consign_po = True
                            sheet_consign_po_res = alt_res
                        else:
                            is_consign_ps = True
                            sheet_consign_ps_res = alt_res
                        updated_in_sheet = True
                        print(f"✅ SKU '{canonical_sku}' berhasil ditemukan dan diupdate di Consignment Tab {alt_sheet} (Baris {alt_res.get('row', '-')})")
                    else:
                        # Jika tidak ditemukan di Consignment, cek Spreadsheet Slow Moving (ALL STOCK)
                        print(f"🔍 SKU '{sku}' tidak ditemukan di Consignment. Memeriksa Spreadsheet Slow Moving (Tab ALL STOCK)...")
                        sheet_slow_res = update_slow_moving_status_sheet(sku, status_text, canonical_sku=canonical_sku)
                        if sheet_slow_res.get("status") == "success":
                            is_featured = True
                            sheet_slow_moving_res = sheet_slow_res
                            updated_in_sheet = True
                            print(f"✅ Ditemukan dan berhasil diupdate di Spreadsheet Slow Moving (Baris {sheet_slow_res.get('row', '-')}, Tab {sheet_slow_res.get('tab_name', '-')})")
                        else:
                            print(f"ℹ️ SKU '{sku}' juga tidak ditemukan di Slow Moving: {sheet_slow_res.get('message', '')}")

            # 4. Format Laporan Konfirmasi WhatsApp
            status_shop_icon = "✅" if shopify_res.get("status") == "success" else "⚠️"
            status_blog_icon = "✅" if blogger_res.get("status") == "success" else ("⚠️" if blogger_res.get("status") == "mismatch_aborted" else "ℹ️")

            sku_display = sku
            if shopify_res.get("matched_sku") and shopify_res.get("matched_sku").upper() != clean_sku_string(sku).upper():
                sku_display += f" _(Shopify: {shopify_res.get('matched_sku')})_"

            cmd_icon = "🏷️" if cmd_type == "SOLD" else ("⏸️" if cmd_type == "ON_HOLD" else "🗑️")
            pesan_konfirmasi = (
                f"{cmd_icon} *LAPORAN {cmd_title} IDWX*\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🔢 *Kode / SKU:* {sku_display}\n"
                f"👤 *Diupdate oleh:* {sender_name}\n\n"
                f"{status_shop_icon} *Shopify:* {shopify_res.get('product_title', shopify_res.get('message', 'Sukses'))}\n"
            )
            if shopify_res.get("status") == "success":
                pesan_konfirmasi += "   • Status: *DRAFT*\n   • Stock: *0*\n"

            if blogger_res.get("status") == "mismatch_aborted":
                pesan_konfirmasi += (
                    f"⚠️ *Blogspot: DIBATALKAN (Mencegah Salah Takedown!)*\n"
                    f"   • Judul Blogspot: {blogger_res.get('post_title', '-')}\n"
                    f"   • Peringatan: Merek Blogspot *({blogger_res.get('brand_blog')})* berbeda dengan Shopify *({blogger_res.get('brand_shop')})*.\n"
                    f"   • Postingan Blogspot *TIDAK* dihapus demi keamanan.\n"
                )
            elif blogger_res.get("already_in_trash"):
                pesan_konfirmasi += f"✅ *Blogspot:* Sudah di Sampah (Trash) sebelumnya\n   • Judul: {blogger_res.get('post_title', shopify_product_title or '-')}\n"
            elif blogger_res.get("status") == "success":
                pesan_konfirmasi += f"✅ *Blogspot:* Dipindahkan ke Sampah (Trash)\n   • Judul: {blogger_res.get('post_title', '-')}\n"
                if blogger_res.get("publish_date"):
                    pesan_konfirmasi += f"   • Publish Date: {blogger_res.get('publish_date')}\n"
            else:
                if shopify_product_title:
                    pesan_konfirmasi += f"✅ *Blogspot:* Sudah di Sampah (Trash) sebelumnya\n   • Judul: {shopify_product_title}\n"
                else:
                    pesan_konfirmasi += f"ℹ️ *Blogspot:* {blogger_res.get('message', 'Postingan tidak ditemukan / sudah tidak aktif')}\n"

            # Status Spreadsheet Consignment & Slow Moving
            if is_consign_ps or sheet_consign_ps_res.get("status") == "success":
                status_consign_icon = "✅" if sheet_consign_ps_res.get("status") == "success" else "⚠️"
                pesan_konfirmasi += f"{status_consign_icon} *Spreadsheet (Consignment PS):* "
                if sheet_consign_ps_res.get("status") == "success":
                    pesan_konfirmasi += f"Status diubah ke *{status_text}* (Baris {sheet_consign_ps_res.get('row', '-')}, Tab PHOTO STUDIO)\n"
                else:
                    pesan_konfirmasi += f"{sheet_consign_ps_res.get('message', 'Gagal')}\n"
            elif is_consign_po or sheet_consign_po_res.get("status") == "success":
                status_consign_po_icon = "✅" if sheet_consign_po_res.get("status") == "success" else "⚠️"
                pesan_konfirmasi += f"{status_consign_po_icon} *Spreadsheet (Consignment PO):* "
                if sheet_consign_po_res.get("status") == "success":
                    pesan_konfirmasi += f"Status diubah ke *{status_text}* (Baris {sheet_consign_po_res.get('row', '-')}, Tab PHOTO OWNER)\n"
                else:
                    pesan_konfirmasi += f"{sheet_consign_po_res.get('message', 'Gagal')}\n"

            if is_featured or sheet_slow_moving_res.get("status") == "success":
                status_slow_icon = "✅" if sheet_slow_moving_res.get("status") == "success" else "⚠️"
                pesan_konfirmasi += f"{status_slow_icon} *Spreadsheet (Slow Moving):* "
                if sheet_slow_moving_res.get("status") == "success":
                    pesan_konfirmasi += f"Status diubah ke *{status_text}* (Baris {sheet_slow_moving_res.get('row', '-')}, Tab {sheet_slow_moving_res.get('tab_name', 'ALL STOCK')})\n"
                else:
                    pesan_konfirmasi += f"{sheet_slow_moving_res.get('message', 'Gagal')}\n"

            if (not is_consign_ps and not is_consign_po and not is_featured and
                sheet_consign_ps_res.get("status") != "success" and
                sheet_consign_po_res.get("status") != "success" and
                sheet_slow_moving_res.get("status") != "success"):
                pesan_konfirmasi += "⏭️ *Spreadsheet:* Dilewati (SKU tidak ditemukan di Consignment maupun Slow Moving)\n"

            # Resolusi deskripsi lengkap spesifikasi jam tangan (Blogspot / fallback Shopify)
            if not post_description and shopify_res.get("product_node"):
                shopify_desc_html = shopify_res["product_node"].get("descriptionHtml", "")
                post_description = extract_description_from_shopify_html(shopify_desc_html, title=shopify_product_title)

            if post_description:
                pesan_konfirmasi += f"\n━━━━━━━━━━━━━━━━━━\n{post_description}\n"

            # 5. Resolusi foto produk (Prioritas Blogspot jika sukses -> Fallback Shopify -> Fallback Spreadsheet)
            fallback_sheet_photo = sheet_consign_ps_res.get("photo_url") or sheet_consign_po_res.get("photo_url")
            photo_url = get_watch_photo_url(
                post=post if blogger_res.get("status") == "success" else None,
                sku=sku,
                shopify_product=shopify_res.get("product_node"),
                fallback_url=fallback_sheet_photo
            )

            kirim_balasan_wa(
                chat_id,
                pesan_konfirmasi.strip(),
                image_url=photo_url,
                sku=sku,
                blogger_post=post if blogger_res.get("status") == "success" else None,
                shopify_product=shopify_res.get("product_node"),
                fallback_url=fallback_sheet_photo
            )

            return jsonify({
                "status": "success",
                "command": cmd_type,
                "status_text": status_text,
                "sku": sku,
                "photo_url": photo_url,
                "description": post_description,
                "shopify": shopify_res,
                "blogger": blogger_res,
                "spreadsheet_consignment_ps": sheet_consign_ps_res,
                "spreadsheet_consignment_po": sheet_consign_po_res,
                "spreadsheet_slow_moving": sheet_slow_moving_res
            }), 200

        # ======================================================================
        # JALUR C: PERINTAH REPOST
        # ======================================================================
        repost_cmd = parse_repost_chat(caption)
        if repost_cmd:
            if not is_chat_allowed_for_reprice_repost(chat_id):
                print(f"⏭️ Diabaikan: Perintah REPOST dari {chat_id} tidak termasuk grup yang diizinkan ({REPRICE_REPOST_TARGETS}).")
                return jsonify({"status": "ignored", "reason": "Chat/group not allowed for REPRICE/REPOST"}), 200
            sku = repost_cmd["code"]
            print(f"🔁 Menerima Perintah REPOST untuk SKU: '{sku}' dari: {sender_name}")

            service = get_blogger_service()
            post = None
            blogger_res = {"status": "skipped", "message": "Blogger service not configured"}
            is_consign_ps = False
            is_consign_po = False
            is_featured = False

            if service:
                post = find_blogger_post_by_code(service, sku)
                if post:
                    blogger_res = update_blogger_repost(service, post)
                    post_labels = post.get("labels", [])
                    is_consign_ps = any("CONSIGNMENT_PS" in l.upper() or "CONSINGMENT_PS" in l.upper() for l in post_labels)
                    is_consign_po = any("CONSIGNMENT_PO" in l.upper() or "CONSINGMENT_PO" in l.upper() for l in post_labels) or sku.upper().startswith("CPO")
                    is_featured = any("FEATURED" in l.upper() for l in post_labels)
                else:
                    blogger_res = {"status": "not_found", "message": f"Postingan dengan kode {sku} tidak ditemukan di Blogspot."}

            canonical_sku = (extract_sku_from_blogger_post(post)[0] if post else None) or clean_sku_string(sku)

            # Update Spreadsheet Consignment PS / PO
            sheet_consign_ps_res = {"status": "skipped", "message": "Bukan tag CONSIGNMENT_PS"}
            sheet_consign_po_res = {"status": "skipped", "message": "Bukan tag CONSIGNMENT_PO"}
            updated_repost = False

            if is_consign_ps and blogger_res.get("status") == "success":
                print(f"📌 Produk '{canonical_sku}' memiliki label CONSIGNMENT_PS. Memperbarui Google Spreadsheet Consignment (Tab PHOTO STUDIO)...")
                res = update_consignment_repost_sheet(canonical_sku, sheet_name="PHOTO STUDIO")
                sheet_consign_ps_res = res
                if res.get("status") == "success":
                    is_consign_ps = True
                    updated_repost = True

            elif (is_consign_po or sku.upper().startswith("CPO")) and blogger_res.get("status") == "success":
                print(f"📌 Produk '{canonical_sku}' memiliki label CONSIGNMENT_PO. Memperbarui Google Spreadsheet Consignment (Tab PHOTO OWNER)...")
                res = update_consignment_repost_sheet(canonical_sku, sheet_name="PHOTO OWNER")
                sheet_consign_po_res = res
                if res.get("status") == "success":
                    is_consign_po = True
                    updated_repost = True

            # Smart Fallback jika tidak ada tag spesifik di Blogspot
            if not updated_repost and blogger_res.get("status") == "success":
                target_sheet = "PHOTO OWNER" if sku.upper().startswith("CPO") else "PHOTO STUDIO"
                alt_sheet = "PHOTO STUDIO" if target_sheet == "PHOTO OWNER" else "PHOTO OWNER"
                res_primary = update_consignment_repost_sheet(canonical_sku, sheet_name=target_sheet)
                if res_primary.get("status") == "success":
                    if target_sheet == "PHOTO OWNER":
                        is_consign_po = True
                        sheet_consign_po_res = res_primary
                    else:
                        is_consign_ps = True
                        sheet_consign_ps_res = res_primary
                else:
                    res_alt = update_consignment_repost_sheet(canonical_sku, sheet_name=alt_sheet)
                    if res_alt.get("status") == "success":
                        if alt_sheet == "PHOTO OWNER":
                            is_consign_po = True
                            sheet_consign_po_res = res_alt
                        else:
                            is_consign_ps = True
                            sheet_consign_ps_res = res_alt

            # Inisialisasi status spreadsheet Slow Moving (Dilewati untuk REPOST)
            sheet_slow_moving_res = {"status": "skipped", "message": "Dilewati (Tidak ada perubahan spreadsheet Slow Moving untuk REPOST)"}

            # Kirim Balasan Laporan Lengkap ke WhatsApp
            status_blog_icon = "✅" if blogger_res.get("status") == "success" else "⚠️"

            pesan_konfirmasi = (
                f"🔁 *LAPORAN REPOST IDWX*\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🔢 *Kode / SKU:* {sku}\n"
                f"👤 *Diupdate oleh:* {sender_name}\n\n"
                f"{status_blog_icon} *Blogspot:* {blogger_res.get('post_title', blogger_res.get('message', 'Sukses'))}\n"
            )
            if blogger_res.get("publish_date"):
                pesan_konfirmasi += f"   • Last Post: {blogger_res.get('publish_date')}\n"

            pesan_konfirmasi += "⏭️ *Shopify:* Dilewati (Tidak ada perubahan untuk REPOST)\n"

            if is_consign_ps or sheet_consign_ps_res.get("status") == "success":
                status_consign_icon = "✅" if sheet_consign_ps_res.get("status") == "success" else "⚠️"
                pesan_konfirmasi += f"{status_consign_icon} *Spreadsheet (Consignment PS):* "
                if sheet_consign_ps_res.get("status") == "success":
                    tracking_info = f", {sheet_consign_ps_res.get('tracking_checked')}" if sheet_consign_ps_res.get('tracking_checked') else ""
                    pesan_konfirmasi += f"Status diubah ke *Reprice/post* (Baris {sheet_consign_ps_res.get('row', '-')}, Tab PHOTO STUDIO{tracking_info})\n"
                else:
                    pesan_konfirmasi += f"{sheet_consign_ps_res.get('message', 'Gagal')}\n"

            if is_consign_po or sheet_consign_po_res.get("status") == "success":
                status_consign_po_icon = "✅" if sheet_consign_po_res.get("status") == "success" else "⚠️"
                pesan_konfirmasi += f"{status_consign_po_icon} *Spreadsheet (Consignment PO):* "
                if sheet_consign_po_res.get("status") == "success":
                    tracking_info = f", {sheet_consign_po_res.get('tracking_checked')}" if sheet_consign_po_res.get('tracking_checked') else ""
                    pesan_konfirmasi += f"Status diubah ke *Reprice/post* (Baris {sheet_consign_po_res.get('row', '-')}, Tab PHOTO OWNER{tracking_info})\n"
                else:
                    pesan_konfirmasi += f"{sheet_consign_po_res.get('message', 'Gagal')}\n"

            if is_featured:
                pesan_konfirmasi += "⏭️ *Spreadsheet (Slow Moving):* Dilewati (Tidak ada perubahan status untuk REPOST)\n"
            elif (not is_consign_ps and not is_consign_po and
                  sheet_consign_ps_res.get("status") != "success" and
                  sheet_consign_po_res.get("status") != "success"):
                pesan_konfirmasi += "⏭️ *Spreadsheet:* Dilewati (Bukan tag CONSIGNMENT_PS / CONSIGNMENT_PO)\n"

            kirim_balasan_wa(chat_id, pesan_konfirmasi.strip())

            return jsonify({
                "status": "success",
                "command": "REPOST",
                "sku": sku,
                "blogger": blogger_res,
                "spreadsheet_consignment_ps": sheet_consign_ps_res,
                "spreadsheet_consignment_po": sheet_consign_po_res,
                "spreadsheet_slow_moving": sheet_slow_moving_res
            }), 200

        # ======================================================================
        # JALUR BARU: PERINTAH DOWNLOAD FOTO BLOGSPOT (TRIGGER: FOTO + SKU)
        # ======================================================================
        foto_cmd = parse_download_foto_chat(caption) if not image_url else None
        if foto_cmd:
            if not is_chat_allowed_for_foto(chat_id):
                print(f"⏭️ Diabaikan: Perintah FOTO dari grup {chat_id} dinonaktifkan (hanya dapat diakses via private chat / japri).")
                return jsonify({"status": "ignored", "reason": "FOTO command disabled in group chats (private chat only)"}), 200

            if foto_cmd.get("command_type") == "DOWNLOAD_FOTO_EMPTY":
                pesan_bantuan = (
                    "ℹ️ *FORMAT DOWNLOAD FOTO:*\n"
                    "Ketik *FOTO [SKU]* untuk mendownload dan menerima seluruh foto produk dari Blogspot.\n\n"
                    "Contoh:\n"
                    "• *FOTO 2034349*\n"
                    "• *FOTO CPO-240626-02*"
                )
                kirim_balasan_wa(chat_id, pesan_bantuan)
                return jsonify({"status": "ignored", "reason": "Missing SKU in FOTO command"}), 200

            sku = foto_cmd["code"]
            print(f"📸 Menerima Perintah FOTO untuk SKU: '{sku}' dari: {sender_name}")

            # Ambil daftar URL foto langsung dari Blogspot tanpa menyimpan file ke disk PythonAnywhere
            result = download_all_images_from_blogspot(sku, save_to_disk=False)

            if result.get("status") == "not_found":
                pesan_err = (
                    f"⚠️ *FOTO PRODUK TIDAK DITEMUKAN*\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🔢 *Kode / SKU:* {sku}\n"
                    f"👤 *Diminta oleh:* {sender_name}\n\n"
                    f"❌ Postingan dengan kode *{sku}* tidak ditemukan di Blogspot."
                )
                kirim_balasan_wa(chat_id, pesan_err.strip())
                return jsonify(result), 200

            elif result.get("status") == "no_images":
                pesan_err = (
                    f"⚠️ *FOTO PRODUK KOSONG*\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🔢 *Kode / SKU:* {sku}\n"
                    f"⌚ *Judul:* {result.get('post_title', '-')}\n"
                    f"👤 *Diminta oleh:* {sender_name}\n\n"
                    f"❌ Tidak ditemukan foto pada postingan ini di Blogspot."
                )
                kirim_balasan_wa(chat_id, pesan_err.strip())
                return jsonify(result), 200

            # Kirim semua foto ke WhatsApp langsung via URL (sendFileByUrl)
            image_urls = result.get("image_urls", [])
            post_title = result.get("post_title", "")
            sent_count = kirim_semua_foto_wa(chat_id, image_urls, sku, post_title=post_title)

            return jsonify({
                "status": "success",
                "command": "DOWNLOAD_FOTO",
                "sku": sku,
                "post_title": post_title,
                "total_images": len(image_urls),
                "total_sent": sent_count,
                "total_downloaded": result.get("total_downloaded", 0)
            }), 200

        # ======================================================================
        # JALUR D: INPUT DRAFT JAM BARU (FOTO STUDIO WA)
        # ======================================================================
        # Filter ketat berdasarkan .env (HISTORY_FOTO_STUDIO_GROUP_ID):
        # Hanya group chat terdaftar yang boleh memasukkan data ke GS History Foto Studio
        if not is_chat_allowed_for_history_foto_studio(chat_id):
            print(f"⏭️ Diabaikan: Chat {chat_id} tidak termasuk grup yang diizinkan untuk input History Foto Studio ({HISTORY_FOTO_STUDIO_TARGETS}).")
            return jsonify({"status": "ignored", "reason": "Chat/group not allowed for History Foto Studio input"}), 200

        # Filter mutlak: Laporan bot tidak boleh masuk draft Foto Studio
        if is_bot_report_message(caption):
            print(f"⏭️ Diabaikan: Pesan terdeteksi sebagai Laporan/Notifikasi Bot IDWX, tidak dimasukkan ke History Foto Studio.")
            return jsonify({"status": "ignored", "reason": "Bot report not accepted in photo studio"}), 200

        # Validasi ketat: Wajib melampirkan foto & format caption jam tangan valid
        if not is_valid_foto_studio_caption(caption, image_url):
            print(f"⏭️ Diabaikan: Pesan bukan perintah REPRICE/TAKEDOWN/REPOST dan bukan format foto studio jam baru yang valid.")
            return jsonify({"status": "ignored", "reason": "Not recognized as reprice/takedown/repost or valid photo studio submission"}), 200

        serial_number = ekstraksi_serial_number(caption)
        tanggal_hari_ini = format_tanggal_indonesia()
        catatan_notes = f"Diinput oleh: {sender_name}"

        payload_sheets = {
            "action": "insert_draft",
            "tanggal": tanggal_hari_ini,
            "image_url": image_url,
            "name_in_creative": caption,
            "serial_number": serial_number,
            "status": "On Draft",
            "notes": catatan_notes
        }

        res_sheets = requests.post(APPS_SCRIPT_HISTORY_URL, json=payload_sheets, timeout=45)
        res_data = res_sheets.json() if res_sheets.status_code == 200 else {}

        # Mode Hening (Silent Mode): Tidak mengirim balasan WA ke grup untuk input jam baru
        print(f"✅ Data jam baru ({serial_number}) berhasil masuk ke History Foto Studio (Silent Mode)")
        return jsonify({"status": "success", "sheets_response": res_data}), 200

    except Exception as e:
        safe_err = sanitize_error_message(e)
        print(f"❌ Error Webhook: {safe_err}")
        try:
            if chat_id and caption:
                pesan_err = (
                    f"⚠️ *GAGAL MEMPROSES PERINTAH IDWX*\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"👤 *Pengirim:* {sender_name}\n"
                    f"📝 *Perintah:* `{caption[:80]}`\n\n"
                    f"❌ *Kendala:* Terjadi kendala internal saat memproses perintah. Silakan coba kirim ulang dalam beberapa saat."
                )
                kirim_balasan_wa(chat_id, pesan_err.strip())
        except Exception as send_err:
            print(f"⚠️ Gagal mengirim notifikasi error ke WA: {sanitize_error_message(send_err)}")
        return jsonify({"status": "error", "message": "Internal server error"}), 200

def is_valid_download_api_auth(req_headers):
    """
    Memvalidasi autentikasi endpoint /api/download_photos (HIGH-01) via header Authorization atau X-API-Key.
    Menggunakan DOWNLOAD_API_TOKEN (atau fallback ke GREEN_API_WEBHOOK_TOKEN). Fail-closed jika kosong.
    """
    expected = (DOWNLOAD_API_TOKEN or GREEN_API_WEBHOOK_TOKEN or "").strip()
    if not expected:
        return False
    if not req_headers or not hasattr(req_headers, "get"):
        return False

    auth_val = (req_headers.get("Authorization") or "").strip()
    api_key_val = (req_headers.get("X-API-Key") or "").strip()
    expected_bare = re.sub(r'^bearer\s+', '', expected, flags=re.IGNORECASE).strip()

    for provided in (auth_val, api_key_val):
        if not provided:
            continue
        if hmac.compare_digest(provided, expected):
            return True
        provided_bare = re.sub(r'^bearer\s+', '', provided, flags=re.IGNORECASE).strip()
        if re.match(r'^bearer\s+\S+$', provided, flags=re.IGNORECASE) and hmac.compare_digest(provided_bare, expected_bare):
            return True
        if hmac.compare_digest(provided, expected_bare):
            return True
    return False

@app.route("/api/download_photos", methods=["GET", "POST"])
def api_download_photos():
    """
    Endpoint API terproteksi untuk mendownload semua foto produk dari Blogspot berdasarkan SKU (HIGH-01).
    Wajib menyertakan header 'Authorization: Bearer <token>' atau 'X-API-Key: <token>'.
    """
    req_headers = getattr(request, "headers", None)
    if not is_valid_download_api_auth(req_headers):
        return jsonify({"status": "unauthorized", "message": "API token tidak valid atau tidak disertakan"}), 401

    sku = request.args.get("sku") or (request.get_json(silent=True) or {}).get("sku")
    if not sku:
        return jsonify({"status": "error", "message": "Parameter 'sku' wajib disertakan"}), 400
    res = download_all_images_from_blogspot(sku, save_to_disk=False)

    # Sanitasi output publik: hapus path filesystem internal (output_dir, downloaded_files) & raw Blogger post
    safe_res = {
        "status": res.get("status", "error"),
        "sku": res.get("sku", sku),
        "post_title": res.get("post_title", ""),
        "publish_date": res.get("publish_date", ""),
        "total_images": res.get("total_images", 0),
        "total_downloaded": res.get("total_downloaded", 0),
        "image_urls": res.get("image_urls", [])
    }
    if res.get("message"):
        safe_res["message"] = res["message"]
    return jsonify(safe_res), (200 if res.get("status") == "success" else 404)

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1].lower() in ("foto", "download", "--download"):
        if len(sys.argv) > 2:
            target_sku = sys.argv[2]
            res = download_all_images_from_blogspot(target_sku, save_to_disk=True)
            print("Hasil:", res)
        else:
            print("Penggunaan CLI: python3 flask_app.py foto <SKU>")
    else:
        debug_mode = os.getenv("FLASK_DEBUG", "false").strip().lower() == "true"
        host_addr = os.getenv("FLASK_HOST", "127.0.0.1")
        port_num = int(os.getenv("FLASK_PORT", "5000"))
        app.run(host=host_addr, port=port_num, debug=debug_mode)
