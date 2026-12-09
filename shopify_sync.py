# ==============================================================================
# SHOPIFY_SYNC.PY - REAL-TIME SHOPIFY-TO-SHOPIFY FULL PRODUCT SYNC BOT (IDWX)
# ==============================================================================
# Menyinkronkan produk secara real-time dari akun Shopify Sumber (IDWX) ke akun
# Shopify Tujuan via Shopify Webhooks (Flask / PythonAnywhere) + CLI Backfill:
#
# Fitur Utama:
# 1. FULL SYNC REAL-TIME:
#    - products/create        -> Membuat produk ACTIVE baru di toko tujuan (judul,
#                                handle, deskripsi HTML, vendor, product_type,
#                                tags, options Year/Condition, varian + SKU +
#                                price + compare_at_price, SEO title/desc, foto
#                                HD cdn.shopify.com, kategori Watches, publish ke
#                                semua Sales Channels, dan stok).
#    - products/update        -> Memperbarui harga/reprice, compare_at_price,
#                                deskripsi, judul, tags, foto (jika berubah),
#                                dan status. Jika di IDWX berubah ke DRAFT atau
#                                ARCHIVED, di toko tujuan otomatis DRAFT & stok 0.
#    - products/delete        -> Menandai produk di toko tujuan menjadi DRAFT &
#                                stok 0 (aman) atau menghapus (jika mode=delete).
#    - inventory_levels/update-> Menyelaraskan stok real-time (jika stok IDWX jadi
#                                0 / kembali > 0, stok tujuan ikut menyesuaikan).
# 2. KEAMANAN KETAT (FAIL-CLOSED):
#    - Verifikasi signature HMAC-SHA256 (header X-Shopify-Hmac-Sha256) pada setiap
#      webhook masuk menggunakan SHOPIFY_WEBHOOK_SECRET / SHOPIFY_CLIENT_SECRET.
#    - Deduplikasi X-Shopify-Webhook-Id & mapping idempoten (anti produk ganda).
# 3. DUAL AUTH FLEKSIBEL:
#    - Mendukung OAuth client_credentials (auto-refresh) MAUPUN static Admin API
#      Access Token (shpat_...) untuk toko sumber dan toko tujuan.
# 4. CLI LENGKAP:
#    - python3 shopify_sync.py check
#    - python3 shopify_sync.py sync-one <SKU_ATAU_PRODUCT_ID>
#    - python3 shopify_sync.py backfill [--limit N] [--dry-run]
#    - python3 shopify_sync.py register-webhooks
#    - python3 shopify_sync.py list-webhooks
# ==============================================================================

import os
import sys
import re
import json
import time
import hmac
import base64
import hashlib
import threading
import requests
from datetime import datetime, timezone, timedelta

WIB = timezone(timedelta(hours=7))
API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2025-01").strip() or "2025-01"


# ==============================================================================
# 1. ENVIRONMENT & KONFIGURASI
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


def _clean_store_name(raw_name):
    if not raw_name:
        return ""
    name = str(raw_name).strip().lower()
    name = re.sub(r'^https?://', '', name)
    name = name.split('/')[0]
    if name.endswith('.myshopify.com'):
        name = name[:-len('.myshopify.com')]
    return name.strip()


def _sanitize_error(err):
    msg = str(err)
    msg = re.sub(r'shpat_[A-Za-z0-9_\-]+', '[REDACTED_TOKEN]', msg)
    msg = re.sub(r'shpss_[A-Za-z0-9_\-]+', '[REDACTED_SECRET]', msg)
    return msg


# Kredensial Toko Sumber (IDWX)
SOURCE_SHOPIFY_STORE_NAME = _clean_store_name(os.getenv("SHOPIFY_STORE_NAME", ""))
SOURCE_SHOPIFY_CLIENT_ID = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
SOURCE_SHOPIFY_CLIENT_SECRET = os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()
SOURCE_SHOPIFY_ACCESS_TOKEN = os.getenv("SHOPIFY_ACCESS_TOKEN", "").strip()

# Kredensial Toko Tujuan (Destination Shopify)
DEST_SHOPIFY_STORE_NAME = _clean_store_name(os.getenv("DEST_SHOPIFY_STORE_NAME", ""))
DEST_SHOPIFY_CLIENT_ID = os.getenv("DEST_SHOPIFY_CLIENT_ID", "").strip()
DEST_SHOPIFY_CLIENT_SECRET = os.getenv("DEST_SHOPIFY_CLIENT_SECRET", "").strip()
DEST_SHOPIFY_ACCESS_TOKEN = os.getenv("DEST_SHOPIFY_ACCESS_TOKEN", "").strip()
DEST_SHOPIFY_LOCATION_NAME = os.getenv("DEST_SHOPIFY_LOCATION_NAME", "").strip()

# Keamanan & Opsi Sync
SHOPIFY_WEBHOOK_SECRET = os.getenv("SHOPIFY_WEBHOOK_SECRET", "").strip()
SHOPIFY_SYNC_ADMIN_TOKEN = (
    os.getenv("SHOPIFY_SYNC_ADMIN_TOKEN", "").strip()
    or os.getenv("DOWNLOAD_API_TOKEN", "").strip()
    or os.getenv("GREEN_API_WEBHOOK_TOKEN", "").strip()
)
SHOPIFY_SYNC_DELETE_MODE = os.getenv("SHOPIFY_SYNC_DELETE_MODE", "draft").strip().lower()  # "draft" | "delete"
SHOPIFY_SYNC_PUBLIC_BASE_URL = os.getenv("SHOPIFY_SYNC_PUBLIC_BASE_URL", "").strip().rstrip("/")
SHOPIFY_SYNC_ENABLED = os.getenv("SHOPIFY_SYNC_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BASE_DIR, "state")
SYNC_MAP_FILE = os.path.join(STATE_DIR, "shopify_sync_map.json")
SYNC_DEDUP_FILE = os.path.join(STATE_DIR, "shopify_sync_webhook_ids.json")

_STATE_LOCK = threading.RLock()
_DEDUP_TTL_SECONDS = 3600  # 1 jam dedup delivery webhook Shopify
_PROCESSED_WEBHOOK_IDS = {}

WEBHOOK_TOPICS = (
    "products/create",
    "products/update",
    "products/delete",
    "inventory_levels/update",
)


# ==============================================================================
# 2. SHOPIFY ADMIN API CLIENT (DUAL AUTH: OAUTH CLIENT_CREDENTIALS / STATIC TOKEN)
# ==============================================================================
class ShopifyClient:
    """
    Klien Admin API Shopify (REST + GraphQL) dengan dukungan:
    - Static Admin Access Token (shpat_...) ATAU OAuth client_credentials auto-refresh
    - Retry otomatis untuk HTTP 401 (refresh token) & HTTP 429 (rate limit backoff)
    - Cache metadata ringan (primary location, category Watches, publication IDs)
    """

    def __init__(self, store_name, client_id="", client_secret="", static_access_token="", label="Shopify"):
        self.store_name = _clean_store_name(store_name)
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.static_access_token = (static_access_token or "").strip()
        self.label = label

        self._token = self.static_access_token or None
        self._token_expiry = float("inf") if self.static_access_token else 0.0
        self._token_lock = threading.RLock()

        self._cached_location_id = None
        self._cached_location_name = None
        self._cached_category_id = None
        self._cached_publication_ids = None

    @property
    def is_configured(self):
        has_store = bool(self.store_name and "your_shopify" not in self.store_name)
        has_auth = bool(self.static_access_token or (self.client_id and self.client_secret))
        return has_store and has_auth

    @property
    def base_rest_url(self):
        return f"https://{self.store_name}.myshopify.com/admin/api/{API_VERSION}"

    @property
    def graphql_url(self):
        return f"{self.base_rest_url}/graphql.json"

    def ensure_token(self, force_refresh=False):
        with self._token_lock:
            if self.static_access_token:
                self._token = self.static_access_token
                return self._token

            now = time.time()
            if not force_refresh and self._token and now < (self._token_expiry - 600):
                return self._token

            if not self.store_name or not self.client_id or not self.client_secret:
                raise RuntimeError(f"[{self.label}] Kredensial Shopify belum lengkap di .env")

            token_url = f"https://{self.store_name}.myshopify.com/admin/oauth/access_token"
            payload = {
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
            last_err = None
            for attempt in range(3):
                try:
                    res = requests.post(
                        token_url,
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                        data=payload,
                        timeout=30,
                    )
                    if res.status_code == 200:
                        data = res.json()
                        self._token = data.get("access_token")
                        expires_in = int(data.get("expires_in", 86399))
                        self._token_expiry = time.time() + expires_in
                        return self._token
                    last_err = f"HTTP {res.status_code}: {res.text[:200]}"
                except Exception as e:
                    last_err = _sanitize_error(e)
                time.sleep(1.5 * (attempt + 1))

            raise RuntimeError(f"[{self.label}] Gagal mendapatkan access token Shopify: {last_err}")

    def _headers(self):
        token = self.ensure_token()
        return {
            "X-Shopify-Access-Token": token,
            "Content-Type": "application/json",
        }

    def rest(self, method, path, params=None, json_body=None, timeout=30, max_retries=4):
        url = path if path.startswith("http") else f"{self.base_rest_url}/{path.lstrip('/')}"
        for attempt in range(max_retries):
            headers = self._headers()
            res = requests.request(method, url, headers=headers, params=params, json=json_body, timeout=timeout)
            if res.status_code == 401 and not self.static_access_token and attempt < max_retries - 1:
                self.ensure_token(force_refresh=True)
                continue
            if res.status_code == 429 and attempt < max_retries - 1:
                retry_after = float(res.headers.get("Retry-After", 2.0))
                time.sleep(min(retry_after, 10.0))
                continue
            if res.status_code in (500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            return res
        return res

    def graphql(self, query, variables=None, timeout=30, max_retries=4):
        body = {"query": query}
        if variables is not None:
            body["variables"] = variables
        for attempt in range(max_retries):
            headers = self._headers()
            res = requests.post(self.graphql_url, headers=headers, json=body, timeout=timeout)
            if res.status_code == 401 and not self.static_access_token and attempt < max_retries - 1:
                self.ensure_token(force_refresh=True)
                continue
            if res.status_code == 429 and attempt < max_retries - 1:
                retry_after = float(res.headers.get("Retry-After", 2.0))
                time.sleep(min(retry_after, 10.0))
                continue
            if res.status_code == 200:
                data = res.json()
                errs = data.get("errors") or []
                is_throttled = any("THROTTLED" in str(e).upper() for e in errs)
                if is_throttled and attempt < max_retries - 1:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                return data
            if res.status_code in (500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            return {"errors": [{"message": f"HTTP {res.status_code}: {res.text[:200]}"}]}
        return {"errors": [{"message": "GraphQL request failed after retries"}]}

    def get_locations(self):
        res = self.rest("GET", "locations.json")
        if res.status_code == 200:
            return res.json().get("locations", [])
        return []

    def resolve_target_location(self, preferred_name=""):
        if self._cached_location_id:
            return self._cached_location_id, self._cached_location_name

        locations = self.get_locations()
        active_locs = [l for l in locations if l.get("active", True)]
        pool = active_locs or locations
        if not pool:
            return None, None

        pref = (preferred_name or "").strip().upper()
        if pref:
            for loc in pool:
                if (loc.get("name") or "").strip().upper() == pref:
                    self._cached_location_id = loc["id"]
                    self._cached_location_name = loc.get("name")
                    return self._cached_location_id, self._cached_location_name
            for loc in pool:
                lname = (loc.get("name") or "").strip().upper()
                if lname and (lname.startswith(pref) or pref.startswith(lname)):
                    self._cached_location_id = loc["id"]
                    self._cached_location_name = loc.get("name")
                    return self._cached_location_id, self._cached_location_name

        # Default: pilih lokasi aktif pertama (primary store location)
        self._cached_location_id = pool[0]["id"]
        self._cached_location_name = pool[0].get("name")
        return self._cached_location_id, self._cached_location_name

    def get_watches_category_id(self):
        if self._cached_category_id is not None:
            return self._cached_category_id
        data = self.graphql('{ taxonomy { categories(search: "Watches", first: 1) { edges { node { id fullName } } } } }')
        edges = data.get("data", {}).get("taxonomy", {}).get("categories", {}).get("edges", [])
        self._cached_category_id = edges[0]["node"]["id"] if edges else ""
        return self._cached_category_id

    def get_publication_ids(self):
        if self._cached_publication_ids is not None:
            return self._cached_publication_ids
        data = self.graphql("{ publications(first: 20) { edges { node { id name } } } }")
        edges = data.get("data", {}).get("publications", {}).get("edges", [])
        self._cached_publication_ids = [e["node"]["id"] for e in edges if e.get("node", {}).get("id")]
        return self._cached_publication_ids

    def get_product_by_id(self, product_id):
        pid = _extract_numeric_id(product_id)
        if not pid:
            return None
        res = self.rest("GET", f"products/{pid}.json")
        if res.status_code == 200:
            return res.json().get("product")
        return None

    def get_product_seo_metafields(self, product_id):
        pid = _extract_numeric_id(product_id)
        if not pid:
            return {}
        gql = """
        query($id: ID!) {
          product(id: $id) {
            seo { title description }
          }
        }
        """
        data = self.graphql(gql, {"id": f"gid://shopify/Product/{pid}"})
        seo = (data.get("data", {}).get("product") or {}).get("seo") or {}
        return {
            "title": (seo.get("title") or "").strip(),
            "description": (seo.get("description") or "").strip(),
        }

    def get_product_id_by_inventory_item_id(self, inventory_item_id):
        iid = _extract_numeric_id(inventory_item_id)
        if not iid:
            return None
        gql = """
        query($id: ID!) {
          inventoryItem(id: $id) {
            variant {
              product {
                id
                status
              }
            }
          }
        }
        """
        data = self.graphql(gql, {"id": f"gid://shopify/InventoryItem/{iid}"})
        prod = ((data.get("data", {}).get("inventoryItem") or {}).get("variant") or {}).get("product")
        if prod and prod.get("id"):
            return _extract_numeric_id(prod["id"])
        return None

    def find_product_by_sku(self, sku):
        clean_sku = (sku or "").strip()
        if not clean_sku:
            return None
        safe_q = clean_sku.replace('"', '\\"')
        gql = f'{{ products(first: 5, query: "sku:\\"{safe_q}\\"") {{ edges {{ node {{ id handle status variants(first: 10) {{ edges {{ node {{ id sku inventoryItem {{ id }} }} }} }} }} }} }} }}'
        data = self.graphql(gql)
        edges = data.get("data", {}).get("products", {}).get("edges", [])
        for edge in edges:
            node = edge.get("node") or {}
            for v_edge in node.get("variants", {}).get("edges", []):
                v_node = v_edge.get("node") or {}
                if (v_node.get("sku") or "").strip().upper() == clean_sku.upper():
                    return _extract_numeric_id(node.get("id"))
        return None

    def find_product_by_handle(self, handle):
        clean_handle = (handle or "").strip().lower()
        if not clean_handle:
            return None
        res = self.rest("GET", "products.json", params={"handle": clean_handle, "limit": 5})
        if res.status_code == 200:
            for p in res.json().get("products", []):
                if (p.get("handle") or "").strip().lower() == clean_handle:
                    return str(p["id"])
        return None

    def list_all_products(self, status="active", limit_total=None):
        """Mengambil semua produk dengan pagination berbasis Link header."""
        products = []
        next_url = f"{self.base_rest_url}/products.json"
        params = {"limit": 250, "status": status}
        while next_url:
            res = self.rest("GET", next_url, params=params, timeout=45)
            if res.status_code != 200:
                print(f"⚠️ [{self.label}] Gagal memuat halaman produk (HTTP {res.status_code}): {res.text[:200]}")
                break
            batch = res.json().get("products", [])
            products.extend(batch)
            if limit_total and len(products) >= limit_total:
                return products[:limit_total]

            link_header = res.headers.get("Link", "")
            next_url = None
            params = None
            if link_header:
                for part in link_header.split(","):
                    if 'rel="next"' in part:
                        start = part.find("<")
                        end = part.find(">")
                        if start != -1 and end != -1:
                            next_url = part[start + 1:end]
                        break
        return products

    def get_total_available_inventory(self, inventory_item_id):
        """Menghitung total stok available di seluruh lokasi toko sumber untuk 1 inventory_item_id."""
        iid = _extract_numeric_id(inventory_item_id)
        if not iid:
            return 0
        res = self.rest("GET", "inventory_levels.json", params={"inventory_item_ids": iid})
        if res.status_code == 200:
            levels = res.json().get("inventory_levels", [])
            total = 0
            for lv in levels:
                avail = lv.get("available")
                if isinstance(avail, (int, float)) and avail > 0:
                    total += int(avail)
            return total
        return 0

    def set_inventory_available(self, inventory_item_id, location_id, available):
        iid = _extract_numeric_id(inventory_item_id)
        lid = _extract_numeric_id(location_id)
        if not iid or not lid:
            return False
        res = self.rest(
            "POST",
            "inventory_levels/set.json",
            json_body={
                "location_id": int(lid),
                "inventory_item_id": int(iid),
                "available": max(0, int(available)),
            },
        )
        return res.status_code == 200

    def zero_all_inventory_for_item(self, inventory_item_id):
        iid = _extract_numeric_id(inventory_item_id)
        if not iid:
            return False
        res = self.rest("GET", "inventory_levels.json", params={"inventory_item_ids": iid})
        if res.status_code != 200:
            return False
        ok = True
        for lv in res.json().get("inventory_levels", []):
            if (lv.get("available") or 0) != 0 and lv.get("location_id"):
                if not self.set_inventory_available(iid, lv["location_id"], 0):
                    ok = False
        return ok


def _extract_numeric_id(raw_id):
    if raw_id is None:
        return ""
    s = str(raw_id).strip()
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    m = re.match(r'^(\d+)$', s)
    return m.group(1) if m else ""


# ==============================================================================
# 3. PERSISTENSI MAPPING & DEDUPLIKASI WEBHOOK
# ==============================================================================
def _load_json_file(path, default):
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, type(default)):
                    return data
    except Exception:
        pass
    return default


def _save_json_file_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, path)


def load_sync_map():
    with _STATE_LOCK:
        return _load_json_file(SYNC_MAP_FILE, {})


def save_sync_map(sync_map):
    with _STATE_LOCK:
        _save_json_file_atomic(SYNC_MAP_FILE, sync_map)


def is_duplicate_webhook_delivery(webhook_id):
    """Mencegah pemrosesan ganda saat Shopify mengirim ulang webhook ID yang sama."""
    if not webhook_id:
        return False
    wid = str(webhook_id).strip()
    now = time.time()
    with _STATE_LOCK:
        # Bersihkan entri kedaluwarsa di memori
        expired = [k for k, ts in _PROCESSED_WEBHOOK_IDS.items() if now - ts > _DEDUP_TTL_SECONDS]
        for k in expired:
            _PROCESSED_WEBHOOK_IDS.pop(k, None)

        if wid in _PROCESSED_WEBHOOK_IDS:
            return True

        # Cek juga file lintas-worker (PythonAnywhere multi-worker)
        disk_ids = _load_json_file(SYNC_DEDUP_FILE, {})
        disk_ids = {k: ts for k, ts in disk_ids.items() if now - float(ts) <= _DEDUP_TTL_SECONDS}
        if wid in disk_ids:
            _PROCESSED_WEBHOOK_IDS[wid] = float(disk_ids[wid])
            return True

        _PROCESSED_WEBHOOK_IDS[wid] = now
        disk_ids[wid] = now
        try:
            _save_json_file_atomic(SYNC_DEDUP_FILE, disk_ids)
        except Exception:
            pass
        return False


# ==============================================================================
# 4. VERIFIKASI HMAC-SHA256 SHOPIFY WEBHOOK (FAIL-CLOSED)
# ==============================================================================
def verify_shopify_webhook_hmac(raw_body_bytes, hmac_header):
    """
    Memverifikasi header X-Shopify-Hmac-Sha256 secara kriptografis (fail-closed).
    Menerima SHOPIFY_WEBHOOK_SECRET (webhook Admin Settings) atau fallback
    SHOPIFY_CLIENT_SECRET (webhook yang didaftarkan lewat Custom App API).
    """
    if not hmac_header or raw_body_bytes is None:
        return False

    secrets = []
    if SHOPIFY_WEBHOOK_SECRET:
        secrets.append(SHOPIFY_WEBHOOK_SECRET)
    if SOURCE_SHOPIFY_CLIENT_SECRET and SOURCE_SHOPIFY_CLIENT_SECRET not in secrets:
        secrets.append(SOURCE_SHOPIFY_CLIENT_SECRET)

    if not secrets:
        return False

    provided = str(hmac_header).strip()
    body = raw_body_bytes if isinstance(raw_body_bytes, (bytes, bytearray)) else str(raw_body_bytes).encode("utf-8")

    for secret in secrets:
        digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
        computed = base64.b64encode(digest).decode("utf-8")
        if hmac.compare_digest(computed, provided):
            return True
    return False


# ==============================================================================
# 5. TRANSFORMASI PAYLOAD & ENGINE SINKRONISASI
# ==============================================================================
def _compute_image_signature(source_product):
    imgs = source_product.get("images") or []
    sig_parts = []
    for img in imgs:
        src = (img.get("src") or "").split("?")[0].strip()
        pos = img.get("position", 0)
        sig_parts.append(f"{pos}:{src}")
    raw = "|".join(sig_parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _extract_primary_sku(product):
    variants = product.get("variants") or []
    for v in variants:
        sku = (v.get("sku") or "").strip()
        if sku:
            return sku
    return ""


def build_destination_product_payload(source_product, include_images=True, seo_meta=None, existing_dest_product=None):
    """
    Menyusun payload produk REST Shopify Tujuan dari produk Shopify Sumber (IDWX):
    - Harga & compare_at_price sama persis dengan IDWX
    - Tags sama persis dengan IDWX
    - Options (Year, Condition, dll.) & Variants (SKU, price, compare_at_price, weight, inventory_management)
    - SEO title & description
    - Gambar HD langsung dari cdn.shopify.com (jika include_images=True)
    """
    src_status = (source_product.get("status") or "active").strip().lower()
    dest_status = "active" if src_status == "active" else "draft"

    src_options = source_product.get("options") or []
    options_payload = []
    for opt in src_options:
        name = (opt.get("name") or "").strip()
        values = [str(v) for v in (opt.get("values") or []) if str(v).strip()]
        if name and values and not (name == "Title" and values == ["Default Title"]):
            options_payload.append({"name": name, "values": values})

    existing_variants_by_sku = {}
    existing_variants_list = []
    if existing_dest_product:
        existing_variants_list = existing_dest_product.get("variants") or []
        for ev in existing_variants_list:
            ev_sku = (ev.get("sku") or "").strip().upper()
            if ev_sku:
                existing_variants_by_sku[ev_sku] = ev

    src_variants = source_product.get("variants") or []
    variants_payload = []
    for idx, v in enumerate(src_variants):
        sku = (v.get("sku") or "").strip()
        v_obj = {
            "price": str(v.get("price") or "0"),
            "compare_at_price": str(v["compare_at_price"]) if v.get("compare_at_price") not in (None, "") else None,
            "sku": sku,
            "barcode": v.get("barcode") or "",
            "requires_shipping": v.get("requires_shipping", True),
            "taxable": v.get("taxable", True),
            "grams": int(v.get("grams") or 3000),
            "weight": v.get("weight", 3.0),
            "weight_unit": v.get("weight_unit") or "kg",
            "inventory_management": v.get("inventory_management") or "shopify",
            "inventory_policy": v.get("inventory_policy") or "deny",
            "fulfillment_service": "manual",
        }
        for opt_num in (1, 2, 3):
            opt_val = v.get(f"option{opt_num}")
            if opt_val is not None:
                v_obj[f"option{opt_num}"] = opt_val

        # Pertahankan ID varian tujuan saat update agar inventory_item_id tidak berubah
        matched_ev = existing_variants_by_sku.get(sku.upper()) if sku else None
        if not matched_ev and len(src_variants) == 1 and len(existing_variants_list) == 1:
            matched_ev = existing_variants_list[0]
        if matched_ev and matched_ev.get("id"):
            v_obj["id"] = matched_ev["id"]

        variants_payload.append(v_obj)

    product_body = {
        "title": source_product.get("title") or "",
        "handle": source_product.get("handle") or "",
        "body_html": source_product.get("body_html") or "",
        "vendor": source_product.get("vendor") or "",
        "product_type": source_product.get("product_type") or "Watches",
        "tags": source_product.get("tags") or "",
        "status": dest_status,
        "published": (dest_status == "active"),
        "published_scope": source_product.get("published_scope") or "global",
        "variants": variants_payload,
    }
    if source_product.get("template_suffix"):
        product_body["template_suffix"] = source_product["template_suffix"]
    if options_payload:
        product_body["options"] = options_payload

    if seo_meta:
        if seo_meta.get("title"):
            product_body["metafields_global_title_tag"] = seo_meta["title"]
        if seo_meta.get("description"):
            product_body["metafields_global_description_tag"] = seo_meta["description"]

    if include_images:
        imgs_payload = []
        for img in source_product.get("images") or []:
            src_url = (img.get("src") or "").strip()
            if src_url:
                item = {"src": src_url, "position": img.get("position", len(imgs_payload) + 1)}
                if img.get("alt"):
                    item["alt"] = img["alt"]
                imgs_payload.append(item)
        if imgs_payload:
            product_body["images"] = imgs_payload

    return {"product": product_body}


class ShopifySyncEngine:
    def __init__(self, source_client=None, dest_client=None, dest_location_name=None):
        self.source = source_client or ShopifyClient(
            store_name=SOURCE_SHOPIFY_STORE_NAME,
            client_id=SOURCE_SHOPIFY_CLIENT_ID,
            client_secret=SOURCE_SHOPIFY_CLIENT_SECRET,
            static_access_token=SOURCE_SHOPIFY_ACCESS_TOKEN,
            label="SOURCE-IDWX",
        )
        self.dest = dest_client or ShopifyClient(
            store_name=DEST_SHOPIFY_STORE_NAME,
            client_id=DEST_SHOPIFY_CLIENT_ID,
            client_secret=DEST_SHOPIFY_CLIENT_SECRET,
            static_access_token=DEST_SHOPIFY_ACCESS_TOKEN,
            label="DEST-SHOPIFY",
        )
        self.dest_location_name = (
            dest_location_name if dest_location_name is not None else DEST_SHOPIFY_LOCATION_NAME
        )

    @property
    def is_ready(self):
        return SHOPIFY_SYNC_ENABLED and self.source.is_configured and self.dest.is_configured

    def _find_existing_dest_product(self, source_product, sync_map):
        src_id = _extract_numeric_id(source_product.get("id"))
        sku = _extract_primary_sku(source_product)
        handle = (source_product.get("handle") or "").strip()

        # 1. Cek mapping persisten
        mapped = sync_map.get(src_id)
        if mapped and mapped.get("dest_product_id"):
            dest_prod = self.dest.get_product_by_id(mapped["dest_product_id"])
            if dest_prod:
                return dest_prod, mapped

        # 2. Fallback cari berdasarkan SKU di toko tujuan
        if sku:
            found_id = self.dest.find_product_by_sku(sku)
            if found_id:
                dest_prod = self.dest.get_product_by_id(found_id)
                if dest_prod:
                    return dest_prod, mapped

        # 3. Fallback cari berdasarkan handle di toko tujuan
        if handle:
            found_id = self.dest.find_product_by_handle(handle)
            if found_id:
                dest_prod = self.dest.get_product_by_id(found_id)
                if dest_prod:
                    return dest_prod, mapped

        return None, mapped

    def _apply_category_and_publications(self, dest_product_id, is_active=True):
        gid = f"gid://shopify/Product/{dest_product_id}"
        cat_id = self.dest.get_watches_category_id()
        if cat_id:
            self.dest.graphql(
                "mutation productUpdate($input: ProductInput!) { productUpdate(input: $input) { userErrors { message } } }",
                {"input": {"id": gid, "category": cat_id}},
            )
        if is_active:
            pub_ids = self.dest.get_publication_ids()
            if pub_ids:
                pub_inputs = [{"publicationId": pid} for pid in pub_ids]
                self.dest.graphql(
                    "mutation publishablePublish($id: ID!, $input: [PublicationInput!]!) { publishablePublish(id: $id, input: $input) { userErrors { message } } }",
                    {"id": gid, "input": pub_inputs},
                )

    def _sync_inventory_for_variants(self, source_product, dest_product, force_zero=False):
        dest_loc_id, _ = self.dest.resolve_target_location(self.dest_location_name)
        if not dest_loc_id:
            print("⚠️ [DEST-SHOPIFY] Lokasi aktif tidak ditemukan, skip update stok.")
            return []

        src_variants = source_product.get("variants") or []
        dest_variants = dest_product.get("variants") or []
        src_by_sku = {(v.get("sku") or "").strip().upper(): v for v in src_variants if (v.get("sku") or "").strip()}

        results = []
        for idx, dv in enumerate(dest_variants):
            dest_inv_id = dv.get("inventory_item_id")
            if not dest_inv_id:
                continue

            if force_zero:
                self.dest.zero_all_inventory_for_item(dest_inv_id)
                self.dest.set_inventory_available(dest_inv_id, dest_loc_id, 0)
                results.append({"sku": dv.get("sku", ""), "available": 0})
                continue

            d_sku = (dv.get("sku") or "").strip().upper()
            sv = src_by_sku.get(d_sku) if d_sku else None
            if not sv and idx < len(src_variants):
                sv = src_variants[idx]

            # Gunakan inventory_quantity dari webhook/product object (atau query inventory_levels jika perlu)
            target_qty = 0
            if sv:
                inv_qty = sv.get("inventory_quantity")
                if isinstance(inv_qty, (int, float)):
                    target_qty = max(0, int(inv_qty))
                elif sv.get("inventory_item_id"):
                    target_qty = self.source.get_total_available_inventory(sv["inventory_item_id"])

            self.dest.set_inventory_available(dest_inv_id, dest_loc_id, target_qty)
            results.append({"sku": dv.get("sku", ""), "available": target_qty})
        return results

    def sync_product(self, source_product, fetch_seo=True, dry_run=False):
        """
        Sinkronisasi penuh 1 produk dari IDWX ke Toko Tujuan (Create / Update / Draft+ZeroStock).
        """
        if not self.is_ready:
            return {"status": "disabled", "message": "Shopify Sync belum dikonfigurasi/diaktifkan di .env"}

        src_id = _extract_numeric_id(source_product.get("id"))
        src_status = (source_product.get("status") or "").strip().lower()
        sku = _extract_primary_sku(source_product)
        title = source_product.get("title") or ""
        img_sig = _compute_image_signature(source_product)

        sync_map = load_sync_map()
        existing_dest, mapped_entry = self._find_existing_dest_product(source_product, sync_map)

        # Kasus 1: Produk di IDWX berstatus DRAFT / ARCHIVED
        if src_status != "active":
            if not existing_dest:
                return {
                    "status": "skipped",
                    "action": "skip_inactive_unmapped",
                    "source_product_id": src_id,
                    "sku": sku,
                    "message": f"Produk '{title}' berstatus {src_status} dan belum ada di toko tujuan.",
                }
            dest_id = str(existing_dest["id"])
            if dry_run:
                return {"status": "dry_run", "action": "draft_and_zero", "source_product_id": src_id, "dest_product_id": dest_id, "sku": sku}

            # Ubah status tujuan jadi DRAFT & stok 0
            self.dest.rest("PUT", f"products/{dest_id}.json", json_body={"product": {"id": int(dest_id), "status": "draft"}})
            inv_res = self._sync_inventory_for_variants(source_product, existing_dest, force_zero=True)
            sync_map[src_id] = {
                "dest_product_id": dest_id,
                "sku": sku,
                "handle": existing_dest.get("handle") or source_product.get("handle", ""),
                "status": "draft",
                "last_image_sig": (mapped_entry or {}).get("last_image_sig", img_sig),
                "last_synced_at": datetime.now(WIB).isoformat(),
            }
            save_sync_map(sync_map)
            return {
                "status": "success",
                "action": "draft_and_zero",
                "source_product_id": src_id,
                "dest_product_id": dest_id,
                "sku": sku,
                "inventory": inv_res,
            }

        # Kasus 2: Produk di IDWX berstatus ACTIVE -> CREATE atau UPDATE
        seo_meta = self.source.get_product_seo_metafields(src_id) if (fetch_seo and src_id) else {}

        if existing_dest:
            dest_id = str(existing_dest["id"])
            prev_img_sig = (mapped_entry or {}).get("last_image_sig", "")
            dest_img_count = len(existing_dest.get("images") or [])
            src_img_count = len(source_product.get("images") or [])
            need_image_sync = (prev_img_sig != img_sig) or (dest_img_count != src_img_count)

            payload = build_destination_product_payload(
                source_product,
                include_images=need_image_sync,
                seo_meta=seo_meta,
                existing_dest_product=existing_dest,
            )
            payload["product"]["id"] = int(dest_id)

            if dry_run:
                return {
                    "status": "dry_run",
                    "action": "update",
                    "source_product_id": src_id,
                    "dest_product_id": dest_id,
                    "sku": sku,
                    "image_sync": need_image_sync,
                }

            res = self.dest.rest("PUT", f"products/{dest_id}.json", json_body=payload, timeout=45)
            if res.status_code != 200:
                return {
                    "status": "error",
                    "action": "update",
                    "source_product_id": src_id,
                    "dest_product_id": dest_id,
                    "sku": sku,
                    "message": f"HTTP {res.status_code}: {res.text[:250]}",
                }

            updated_dest = res.json().get("product") or existing_dest
            was_inactive = (existing_dest.get("status") or "").lower() != "active"
            if was_inactive:
                self._apply_category_and_publications(dest_id, is_active=True)
            inv_res = self._sync_inventory_for_variants(source_product, updated_dest, force_zero=False)

            sync_map[src_id] = {
                "dest_product_id": dest_id,
                "sku": sku,
                "handle": updated_dest.get("handle") or source_product.get("handle", ""),
                "status": "active",
                "last_image_sig": img_sig,
                "last_synced_at": datetime.now(WIB).isoformat(),
            }
            save_sync_map(sync_map)
            return {
                "status": "success",
                "action": "updated",
                "source_product_id": src_id,
                "dest_product_id": dest_id,
                "sku": sku,
                "image_synced": need_image_sync,
                "inventory": inv_res,
            }

        # Belum ada di toko tujuan -> CREATE produk baru
        payload = build_destination_product_payload(
            source_product,
            include_images=True,
            seo_meta=seo_meta,
            existing_dest_product=None,
        )
        if dry_run:
            return {"status": "dry_run", "action": "create", "source_product_id": src_id, "sku": sku, "title": title}

        res = self.dest.rest("POST", "products.json", json_body=payload, timeout=60)
        if res.status_code != 201:
            return {
                "status": "error",
                "action": "create",
                "source_product_id": src_id,
                "sku": sku,
                "message": f"HTTP {res.status_code}: {res.text[:250]}",
            }

        created_dest = res.json().get("product") or {}
        dest_id = str(created_dest.get("id") or "")
        if dest_id:
            self._apply_category_and_publications(dest_id, is_active=True)
            inv_res = self._sync_inventory_for_variants(source_product, created_dest, force_zero=False)
            sync_map[src_id] = {
                "dest_product_id": dest_id,
                "sku": sku,
                "handle": created_dest.get("handle") or source_product.get("handle", ""),
                "status": "active",
                "last_image_sig": img_sig,
                "last_synced_at": datetime.now(WIB).isoformat(),
            }
            save_sync_map(sync_map)
        else:
            inv_res = []

        return {
            "status": "success",
            "action": "created",
            "source_product_id": src_id,
            "dest_product_id": dest_id,
            "sku": sku,
            "inventory": inv_res,
        }

    def handle_product_delete(self, source_product_id):
        if not self.is_ready:
            return {"status": "disabled"}

        src_id = _extract_numeric_id(source_product_id)
        sync_map = load_sync_map()
        mapped = sync_map.get(src_id)
        if not mapped or not mapped.get("dest_product_id"):
            return {"status": "ignored", "reason": "Product not mapped in destination", "source_product_id": src_id}

        dest_id = str(mapped["dest_product_id"])
        if SHOPIFY_SYNC_DELETE_MODE == "delete":
            res = self.dest.rest("DELETE", f"products/{dest_id}.json")
            sync_map.pop(src_id, None)
            save_sync_map(sync_map)
            return {
                "status": "success" if res.status_code in (200, 404) else "error",
                "action": "deleted",
                "source_product_id": src_id,
                "dest_product_id": dest_id,
            }

        # Mode aman (default): ubah jadi DRAFT & stok 0
        dest_prod = self.dest.get_product_by_id(dest_id)
        self.dest.rest("PUT", f"products/{dest_id}.json", json_body={"product": {"id": int(dest_id), "status": "draft"}})
        if dest_prod:
            for dv in dest_prod.get("variants") or []:
                if dv.get("inventory_item_id"):
                    self.dest.zero_all_inventory_for_item(dv["inventory_item_id"])
        mapped["status"] = "deleted_on_source_drafted_on_dest"
        mapped["last_synced_at"] = datetime.now(WIB).isoformat()
        save_sync_map(sync_map)
        return {
            "status": "success",
            "action": "draft_and_zero_on_delete",
            "source_product_id": src_id,
            "dest_product_id": dest_id,
        }

    def handle_inventory_update(self, inventory_payload):
        if not self.is_ready:
            return {"status": "disabled"}

        inv_item_id = _extract_numeric_id(inventory_payload.get("inventory_item_id"))
        if not inv_item_id:
            return {"status": "ignored", "reason": "Missing inventory_item_id"}

        src_product_id = self.source.get_product_id_by_inventory_item_id(inv_item_id)
        if not src_product_id:
            return {"status": "ignored", "reason": f"Product not found for inventory_item_id {inv_item_id}"}

        src_product = self.source.get_product_by_id(src_product_id)
        if not src_product:
            return {"status": "ignored", "reason": f"Source product {src_product_id} unavailable"}

        return self.sync_product(src_product, fetch_seo=False)

    def handle_webhook(self, topic, payload, webhook_id=""):
        if not self.is_ready:
            return {"status": "disabled", "message": "Destination Shopify belum dikonfigurasi di .env"}

        if webhook_id and is_duplicate_webhook_delivery(webhook_id):
            return {"status": "ignored", "reason": "Duplicate webhook delivery", "webhook_id": webhook_id}

        clean_topic = (topic or "").strip().lower()
        if clean_topic in ("products/create", "products/update"):
            return self.sync_product(payload, fetch_seo=(clean_topic == "products/create"))
        if clean_topic == "products/delete":
            return self.handle_product_delete(payload.get("id"))
        if clean_topic == "inventory_levels/update":
            return self.handle_inventory_update(payload)

        return {"status": "ignored", "reason": f"Unsupported topic: {clean_topic}"}

    def backfill_all_active(self, limit_total=None, dry_run=False):
        """Sinkronisasi awal (initial backfill) seluruh produk ACTIVE dari IDWX ke Toko Tujuan."""
        if not self.is_ready:
            raise RuntimeError("Kredensial SOURCE atau DEST Shopify belum lengkap di .env")

        active_products = self.source.list_all_products(status="active", limit_total=limit_total)
        summary = {"total": len(active_products), "created": 0, "updated": 0, "skipped": 0, "errors": 0, "dry_run": dry_run}
        print(f"🔄 Memulai backfill {len(active_products)} produk ACTIVE dari '{self.source.store_name}' -> '{self.dest.store_name}' (dry_run={dry_run})...")

        for idx, prod in enumerate(active_products, 1):
            sku = _extract_primary_sku(prod)
            title = prod.get("title", "")
            res = self.sync_product(prod, fetch_seo=True, dry_run=dry_run)
            st = res.get("status")
            act = res.get("action")
            if st == "success" and act == "created":
                summary["created"] += 1
            elif st == "success" and act == "updated":
                summary["updated"] += 1
            elif st in ("skipped", "dry_run"):
                summary["skipped"] += 1
            else:
                summary["errors"] += 1
            print(f"[{idx}/{len(active_products)}] {sku or prod.get('id')} | {title[:45]} -> {st} ({act}) {res.get('message', '')}")
            if not dry_run:
                time.sleep(0.3)

        print(f"✅ Backfill selesai: {summary}")
        return summary

    def register_source_webhooks(self, callback_url):
        """Mendaftarkan webhook real-time pada toko sumber (IDWX) ke endpoint Flask PythonAnywhere."""
        existing_res = self.source.rest("GET", "webhooks.json")
        existing = existing_res.json().get("webhooks", []) if existing_res.status_code == 200 else []
        existing_pairs = {(w.get("topic"), w.get("address")): w.get("id") for w in existing}

        results = []
        for topic in WEBHOOK_TOPICS:
            if (topic, callback_url) in existing_pairs:
                results.append({"topic": topic, "status": "already_exists", "id": existing_pairs[(topic, callback_url)]})
                continue
            res = self.source.rest(
                "POST",
                "webhooks.json",
                json_body={"webhook": {"topic": topic, "address": callback_url, "format": "json"}},
            )
            if res.status_code == 201:
                wh = res.json().get("webhook", {})
                results.append({"topic": topic, "status": "created", "id": wh.get("id")})
            else:
                results.append({"topic": topic, "status": "error", "http": res.status_code, "message": res.text[:200]})
        return results


# Singleton default engine
_DEFAULT_ENGINE = None


def get_sync_engine():
    global _DEFAULT_ENGINE
    if _DEFAULT_ENGINE is None:
        _DEFAULT_ENGINE = ShopifySyncEngine()
    return _DEFAULT_ENGINE


# ==============================================================================
# 6. INTEGRASI ROUTES FLASK (UNTUK FLASK_APP.PY / PYTHONANYWHERE)
# ==============================================================================
def _is_valid_admin_auth(req_headers):
    expected = SHOPIFY_SYNC_ADMIN_TOKEN
    if not expected or not req_headers or not hasattr(req_headers, "get"):
        return False
    expected_bare = re.sub(r'^bearer\s+', '', expected, flags=re.IGNORECASE).strip()
    for hdr in ("Authorization", "X-API-Key"):
        provided = (req_headers.get(hdr) or "").strip()
        if not provided:
            continue
        if hmac.compare_digest(provided, expected):
            return True
        provided_bare = re.sub(r'^bearer\s+', '', provided, flags=re.IGNORECASE).strip()
        if hmac.compare_digest(provided_bare, expected_bare):
            return True
    return False


def register_flask_routes(flask_app_instance):
    """Mendaftarkan endpoint Shopify Sync Webhook & Health/Admin pada aplikasi Flask."""
    from flask import request, jsonify

    @flask_app_instance.route("/shopify-sync-webhook", methods=["POST"])
    def shopify_sync_webhook():
        raw_body = request.get_data(cache=True) or b""
        hmac_hdr = request.headers.get("X-Shopify-Hmac-Sha256", "")
        if not verify_shopify_webhook_hmac(raw_body, hmac_hdr):
            print("🚫 Ditolak: Request ke /shopify-sync-webhook gagal verifikasi X-Shopify-Hmac-Sha256.")
            return jsonify({"status": "unauthorized", "message": "Invalid Shopify HMAC signature"}), 401

        topic = request.headers.get("X-Shopify-Topic", "")
        webhook_id = request.headers.get("X-Shopify-Webhook-Id", "")
        payload = request.get_json(silent=True) or {}

        try:
            engine = get_sync_engine()
            res = engine.handle_webhook(topic=topic, payload=payload, webhook_id=webhook_id)
            print(f"🔄 Shopify Sync [{topic}] -> {res.get('status')} ({res.get('action') or res.get('reason', '-')})")
            return jsonify(res), 200
        except Exception as e:
            print(f"❌ Error Shopify Sync Webhook [{topic}]: {_sanitize_error(e)}")
            return jsonify({"status": "error", "message": "Internal sync error"}), 500

    @flask_app_instance.route("/shopify-sync-health", methods=["GET"])
    def shopify_sync_health():
        engine = get_sync_engine()
        return jsonify({
            "status": "ok",
            "sync_enabled": SHOPIFY_SYNC_ENABLED,
            "source_configured": engine.source.is_configured,
            "dest_configured": engine.dest.is_configured,
            "webhook_hmac_configured": bool(SHOPIFY_WEBHOOK_SECRET or SOURCE_SHOPIFY_CLIENT_SECRET),
            "delete_mode": SHOPIFY_SYNC_DELETE_MODE,
        }), 200

    @flask_app_instance.route("/api/shopify-sync/sync-one", methods=["POST"])
    def api_shopify_sync_one():
        if not _is_valid_admin_auth(request.headers):
            return jsonify({"status": "unauthorized", "message": "API token tidak valid"}), 401

        body = request.get_json(silent=True) or {}
        sku = (body.get("sku") or request.args.get("sku") or "").strip()
        product_id = _extract_numeric_id(body.get("product_id") or request.args.get("product_id") or "")

        engine = get_sync_engine()
        if not engine.is_ready:
            return jsonify({"status": "disabled", "message": "Destination Shopify belum dikonfigurasi"}), 400

        if not product_id and sku:
            product_id = engine.source.find_product_by_sku(sku)
        if not product_id:
            return jsonify({"status": "not_found", "message": "Produk tidak ditemukan di Shopify sumber"}), 404

        src_prod = engine.source.get_product_by_id(product_id)
        if not src_prod:
            return jsonify({"status": "not_found", "message": f"Produk ID {product_id} tidak ditemukan"}), 404

        res = engine.sync_product(src_prod, fetch_seo=True)
        return jsonify(res), (200 if res.get("status") in ("success", "skipped") else 500)


# ==============================================================================
# 7. CLI ENTRYPOINT (CHECK / SYNC-ONE / BACKFILL / REGISTER-WEBHOOKS)
# ==============================================================================
def _cli_main(argv):
    if len(argv) < 2:
        print(
            "Penggunaan:\n"
            "  python3 shopify_sync.py check\n"
            "  python3 shopify_sync.py sync-one <SKU_ATAU_PRODUCT_ID> [--dry-run]\n"
            "  python3 shopify_sync.py backfill [--limit N] [--dry-run]\n"
            "  python3 shopify_sync.py register-webhooks [CALLBACK_URL]\n"
            "  python3 shopify_sync.py list-webhooks"
        )
        return 1

    cmd = argv[1].strip().lower()
    engine = get_sync_engine()

    if cmd == "check":
        print(f"Source Store : {engine.source.store_name or '(belum diatur)'} | configured={engine.source.is_configured}")
        print(f"Dest Store   : {engine.dest.store_name or '(belum diatur)'} | configured={engine.dest.is_configured}")
        print(f"Webhook HMAC : {'configured' if (SHOPIFY_WEBHOOK_SECRET or SOURCE_SHOPIFY_CLIENT_SECRET) else 'MISSING'}")
        if engine.source.is_configured:
            s_locs = engine.source.get_locations()
            print(f"Source Locations ({len(s_locs)}): {[l.get('name') for l in s_locs]}")
        if engine.dest.is_configured:
            d_locs = engine.dest.get_locations()
            lid, lname = engine.dest.resolve_target_location(engine.dest_location_name)
            print(f"Dest Locations ({len(d_locs)}): {[l.get('name') for l in d_locs]} -> Target: '{lname}' (ID: {lid})")
        return 0

    if cmd == "sync-one":
        if len(argv) < 3:
            print("Harap sertakan SKU atau Product ID. Contoh: python3 shopify_sync.py sync-one C6V4783")
            return 1
        target = argv[2].strip()
        dry_run = "--dry-run" in argv
        pid = _extract_numeric_id(target) if target.isdigit() else engine.source.find_product_by_sku(target)
        if not pid:
            print(f"❌ Produk '{target}' tidak ditemukan di Shopify sumber.")
            return 1
        prod = engine.source.get_product_by_id(pid)
        res = engine.sync_product(prod, fetch_seo=True, dry_run=dry_run)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("status") in ("success", "dry_run", "skipped") else 1

    if cmd == "backfill":
        dry_run = "--dry-run" in argv
        limit_total = None
        if "--limit" in argv:
            idx = argv.index("--limit")
            if idx + 1 < len(argv) and argv[idx + 1].isdigit():
                limit_total = int(argv[idx + 1])
        engine.backfill_all_active(limit_total=limit_total, dry_run=dry_run)
        return 0

    if cmd == "register-webhooks":
        callback = argv[2].strip() if len(argv) >= 3 else (
            f"{SHOPIFY_SYNC_PUBLIC_BASE_URL}/shopify-sync-webhook" if SHOPIFY_SYNC_PUBLIC_BASE_URL else ""
        )
        if not callback:
            print("❌ Sertakan URL callback atau isi SHOPIFY_SYNC_PUBLIC_BASE_URL di .env")
            return 1
        res = engine.register_source_webhooks(callback)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if cmd == "list-webhooks":
        res = engine.source.rest("GET", "webhooks.json")
        if res.status_code == 200:
            for w in res.json().get("webhooks", []):
                print(f"  ID={w.get('id')} | {w.get('topic'):24s} -> {w.get('address')}")
            return 0
        print(f"❌ Gagal mengambil daftar webhook (HTTP {res.status_code}): {res.text[:200]}")
        return 1

    print(f"❌ Perintah tidak dikenali: {cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(_cli_main(sys.argv))
