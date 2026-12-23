# ==============================================================================
# SHOPIFY_SYNC.PY - REAL-TIME SHOPIFY-TO-MULTI-SHOPIFY FULL PRODUCT SYNC BOT
# ==============================================================================
# Menyinkronkan produk secara real-time dari akun Shopify Sumber (IDWX) ke
# 3 akun Shopify Tujuan secara paralel via Shopify Webhooks (Flask / PythonAnywhere)
# + utilitas CLI Backfill:
#
# Target Toko Tujuan:
#   1. OMNILUXE       (https://omniluxe.id/)
#   2. ONELUXE        (https://oneluxe.id/)
#   3. PREOWNEDWATCH  (https://www.preownedwatch-id.com/)
#
# Filter Produk Ketat (Hanya Consignment Photo Studio & Featured):
#   - LOLOS  : Consignment Photo Studio (tag TitipIDWX / __label2:Consignment)
#              dan Featured (product_type == "Watches" tanpa tag/SKU pengecualian).
#   - DITOLAK: Photo Owner (TitipOwner / template 'consign' / SKU CPO*),
#              TWP (tag SG / SKU TWP*), NotSync, serta produk non-jam
#              (Accessories, Clothing, Bags, Shoes, Slab, Jewellery, dll.).
#
# Mode Real-Time Webhooks (POST /shopify-sync-webhook):
#   - products/create         -> Buat produk ACTIVE baru di 3 toko tujuan paralel
#   - products/update         -> Update harga/compare_at_price/deskripsi/tags/foto
#                                atau ubah ke DRAFT & stok 0 jika SOLD/Takedown
#   - products/delete         -> Ubah ke DRAFT & stok 0 (aman) di semua toko tujuan
#   - inventory_levels/update -> Sinkronisasi stok real-time di semua toko tujuan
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
import contextlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from datetime import datetime, timezone, timedelta

try:
    import fcntl
except ImportError:
    fcntl = None

WIB = timezone(timedelta(hours=7))
API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2025-01").strip() or "2025-01"


# ==============================================================================
# 1. ENVIRONMENT & KONFIGURASI MULTI-TARGET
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

# Definisi 3 Toko Shopify Tujuan Resmi
DEFAULT_DEST_TARGET_SPECS = (
    ("omniluxe", "DEST_OMNILUXE", "https://omniluxe.id/"),
    ("oneluxe", "DEST_ONELUXE", "https://oneluxe.id/"),
    ("preownedwatch", "DEST_PREOWNEDWATCH", "https://www.preownedwatch-id.com/"),
)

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
SHOPIFY_SYNC_TARGETS_FILTER = [
    t.strip().lower() for t in os.getenv("SHOPIFY_SYNC_TARGETS", "").split(",") if t.strip()
]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BASE_DIR, "state")
SYNC_MAP_FILE = os.path.join(STATE_DIR, "shopify_sync_map.json")
SYNC_DEDUP_FILE = os.path.join(STATE_DIR, "shopify_sync_webhook_ids.json")

_STATE_LOCK = threading.RLock()
_INPROC_LOCKS_GUARD = threading.Lock()
_INPROC_LOCKS = {}
_DEDUP_TTL_SECONDS = 3600  # 1 jam dedup delivery webhook Shopify
_PROCESSED_WEBHOOK_IDS = {}

WEBHOOK_TOPICS = (
    "products/create",
    "products/update",
    "products/delete",
    "inventory_levels/update",
)

# Filter Produk: HANYA Consignment Photo Studio & Featured
EXCLUDED_SYNC_TAGS = {
    "titipowner",
    "notsync",
    "sg",
    "brand accessories",
    "jewelry",
}
EXCLUDED_SKU_PREFIXES = ("CPO", "TWP")
ALLOWED_WATCH_PRODUCT_TYPES = {"watches", "watch"}
CONSIGNMENT_PS_TAGS = {"titipidwx", "__label2:consignment"}


# ==============================================================================
# 2. FILTER KELAYAKAN PRODUK (HANYA CONSIGNMENT PHOTO STUDIO & FEATURED)
# ==============================================================================
def _extract_primary_sku(product):
    variants = product.get("variants") or []
    for v in variants:
        sku = (v.get("sku") or "").strip()
        if sku:
            return sku
    return ""


def classify_product_for_sync(source_product):
    """
    Menentukan apakah produk Shopify IDWX layak disinkronkan ke 3 toko tujuan.
    Mengembalikan tuple: (eligible: bool, category: str, reason: str)
      - category == 'consignment_ps' -> Consignment Photo Studio
      - category == 'featured'       -> Featured Watch
      - eligible == False            -> Photo Owner, TWP, NotSync, Aksesoris/non-jam, dll.
    """
    if not isinstance(source_product, dict):
        return False, "invalid", "Payload produk tidak valid"

    product_type = (source_product.get("product_type") or "").strip()
    product_type_low = product_type.lower()
    template_suffix = (source_product.get("template_suffix") or "").strip().lower()
    tags_raw = [t.strip() for t in (source_product.get("tags") or "").split(",") if t.strip()]
    tags_low = {t.lower() for t in tags_raw}
    sku = _extract_primary_sku(source_product).upper()

    # 1. Hard-exclude: Photo Owner (template consign / tag TitipOwner / SKU CPO*)
    if template_suffix == "consign" or "titipowner" in tags_low or sku.startswith("CPO"):
        return False, "excluded_photo_owner", "Produk Photo Owner (TitipOwner/CPO) tidak disinkronkan"

    # 2. Hard-exclude: TWP (tag SG / SKU TWP*)
    if "sg" in tags_low or sku.startswith("TWP"):
        return False, "excluded_twp", "Produk TWP (SG) tidak disinkronkan"

    # 3. Hard-exclude: NotSync
    if "notsync" in tags_low:
        return False, "excluded_notsync", "Produk bertag NotSync tidak disinkronkan"

    # 4. Hard-exclude: Non-watch product types (Accessories, Clothing, Bags, Shoes, Slab, Jewellery, dll.)
    if product_type_low and product_type_low not in ALLOWED_WATCH_PRODUCT_TYPES:
        return False, "excluded_non_watch", f"Product type '{product_type}' bukan jam tangan (Watches)"

    # 5. Hard-exclude: Tag aksesori / jewelry
    if tags_low & {"brand accessories", "jewelry"}:
        return False, "excluded_accessory_tag", "Produk bertag aksesori/jewelry tidak disinkronkan"

    # 6. Lolos sebagai Consignment Photo Studio
    if tags_low & CONSIGNMENT_PS_TAGS:
        return True, "consignment_ps", "Eligible: Consignment Photo Studio"

    # 7. Lolos sebagai Featured Watch (product_type == Watches, bukan consignment/excluded)
    if product_type_low in ALLOWED_WATCH_PRODUCT_TYPES:
        return True, "featured", "Eligible: Featured Watch"

    # 8. Product type kosong dan tidak punya tag Consignment Photo Studio -> tolak agar tidak bocor
    return False, "excluded_unclassified", "Bukan Consignment Photo Studio maupun Featured Watch (product_type kosong)"


# ==============================================================================
# 3. SHOPIFY ADMIN API CLIENT (DUAL AUTH: OAUTH CLIENT_CREDENTIALS / STATIC TOKEN)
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
        has_store = bool(self.store_name and "your_" not in self.store_name)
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
        last_exc = None
        for attempt in range(max_retries):
            headers = self._headers()
            try:
                res = requests.request(method, url, headers=headers, params=params, json=json_body, timeout=timeout)
            except requests.RequestException as e:
                last_exc = e
                if attempt < max_retries - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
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
        if last_exc:
            raise last_exc
        return res

    def graphql(self, query, variables=None, timeout=30, max_retries=4):
        body = {"query": query}
        if variables is not None:
            body["variables"] = variables
        for attempt in range(max_retries):
            headers = self._headers()
            try:
                res = requests.post(self.graphql_url, headers=headers, json=body, timeout=timeout)
            except requests.RequestException as e:
                if attempt < max_retries - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return {"errors": [{"message": f"Network error: {_sanitize_error(e)}"}]}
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
        """
        Mencari produk di toko berdasarkan SKU dengan prioritas status:
        ACTIVE -> DRAFT -> ARCHIVED.
        Fail-safe: melempar RuntimeError jika query GraphQL gagal agar tidak pernah
        salah menganggap produk belum ada lalu membuat duplikat.
        """
        clean_sku = (sku or "").strip()
        if not clean_sku:
            return None
        safe_q = clean_sku.replace('"', '\\"')
        gql = f'{{ products(first: 25, query: "sku:\\"{safe_q}\\"") {{ edges {{ node {{ id handle status variants(first: 10) {{ edges {{ node {{ id sku inventoryItem {{ id }} }} }} }} }} }} }} }}'
        data = self.graphql(gql)
        if not isinstance(data, dict) or data.get("errors") or "data" not in data:
            raise RuntimeError(f"[{self.label}] Gagal cek SKU '{clean_sku}' (fail-safe anti-duplikat): {str(data.get('errors') if isinstance(data, dict) else data)[:200]}")

        edges = (data.get("data") or {}).get("products", {}).get("edges", [])
        status_rank = {"ACTIVE": 0, "DRAFT": 1, "ARCHIVED": 2}
        matched = []
        for edge in edges:
            node = edge.get("node") or {}
            node_status = (node.get("status") or "ARCHIVED").upper()
            for v_edge in node.get("variants", {}).get("edges", []):
                v_node = v_edge.get("node") or {}
                if (v_node.get("sku") or "").strip().upper() == clean_sku.upper():
                    matched.append((status_rank.get(node_status, 3), _extract_numeric_id(node.get("id"))))
                    break
        if not matched:
            return None
        matched.sort(key=lambda x: x[0])
        return matched[0][1]

    def find_product_by_handle(self, handle):
        """
        Mencari produk berdasarkan handle pada semua status (active, draft, archived).
        Fail-safe: raise RuntimeError jika API gagal.
        """
        clean_handle = (handle or "").strip().lower()
        if not clean_handle:
            return None
        res = self.rest(
            "GET",
            "products.json",
            params={"handle": clean_handle, "status": "active,draft,archived", "fields": "id,handle,status", "limit": 5},
        )
        if res.status_code != 200:
            raise RuntimeError(f"[{self.label}] Gagal cek handle '{clean_handle}' (HTTP {res.status_code})")
        status_rank = {"active": 0, "draft": 1, "archived": 2}
        matched = []
        for p in res.json().get("products", []):
            if (p.get("handle") or "").strip().lower() == clean_handle:
                matched.append((status_rank.get((p.get("status") or "archived").lower(), 3), str(p["id"])))
        if not matched:
            return None
        matched.sort(key=lambda x: x[0])
        return matched[0][1]

    def list_all_products_any_status(self, fields=None):
        """Mengambil semua produk (active, draft, archived) untuk pemetaan migrasi link-existing."""
        products = []
        next_url = f"{self.base_rest_url}/products.json"
        params = {"limit": 250, "status": "active,draft,archived"}
        if fields:
            params["fields"] = fields
        while next_url:
            res = self.rest("GET", next_url, params=params, timeout=45)
            if res.status_code != 200:
                raise RuntimeError(f"[{self.label}] Gagal memuat katalog produk (HTTP {res.status_code}): {res.text[:200]}")
            products.extend(res.json().get("products", []))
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
        """
        Mengatur stok available pada lokasi tujuan secara andal:
        - Jika Shopify mengembalikan 422 (item belum terhubung ke lokasi atau belum tracked),
          otomatis aktifkan tracked & connect ke lokasi tujuan lalu retry hingga 3x.
        - Mencatat log peringatan jika tetap gagal (tidak pernah gagal diam-diam).
        """
        iid = _extract_numeric_id(inventory_item_id)
        lid = _extract_numeric_id(location_id)
        if not iid or not lid:
            return False

        qty = max(0, int(available))
        last_err = ""
        for attempt in range(3):
            res = self.rest(
                "POST",
                "inventory_levels/set.json",
                json_body={
                    "location_id": int(lid),
                    "inventory_item_id": int(iid),
                    "available": qty,
                },
            )
            if res.status_code == 200:
                return True

            last_err = f"HTTP {res.status_code}: {res.text[:200]}"
            err_lower = last_err.lower()
            if res.status_code == 422 and attempt < 2:
                # Pastikan inventory_item tracked=true jika Shopify menolak karena untracked
                if "track" in err_lower or "does not have inventory tracking" in err_lower:
                    self.rest(
                        "PUT",
                        f"inventory_items/{iid}.json",
                        json_body={"inventory_item": {"id": int(iid), "tracked": True}},
                    )
                # Pastikan inventory_item terhubung (connected) ke lokasi target
                self.rest(
                    "POST",
                    "inventory_levels/connect.json",
                    json_body={"location_id": int(lid), "inventory_item_id": int(iid)},
                )
                time.sleep(0.6 * (attempt + 1))
                continue

            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue

        print(f"⚠️ [{self.label}] Gagal set stok item {iid} di lokasi {lid} -> {qty}: {last_err}")
        return False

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


class DestinationTarget:
    """Representasi 1 akun Shopify tujuan beserta klien API dan lokasi stoknya."""

    def __init__(self, key, client, location_name="", public_url=""):
        self.key = key.strip().lower()
        self.client = client
        self.location_name = (location_name or "").strip()
        self.public_url = (public_url or "").strip()

    @property
    def is_configured(self):
        return self.client.is_configured


def build_destination_targets_from_env():
    """
    Memuat konfigurasi 3 toko tujuan resmi dari .env:
      - omniluxe      (DEST_OMNILUXE_*)
      - oneluxe       (DEST_ONELUXE_*)
      - preownedwatch (DEST_PREOWNEDWATCH_*)
    Serta tetap mendukung fallback legacy DEST_SHOPIFY_* jika diisi.
    """
    targets = []
    for key, prefix, public_url in DEFAULT_DEST_TARGET_SPECS:
        if SHOPIFY_SYNC_TARGETS_FILTER and key not in SHOPIFY_SYNC_TARGETS_FILTER:
            continue
        client = ShopifyClient(
            store_name=os.getenv(f"{prefix}_STORE_NAME", ""),
            client_id=os.getenv(f"{prefix}_CLIENT_ID", ""),
            client_secret=os.getenv(f"{prefix}_CLIENT_SECRET", ""),
            static_access_token=os.getenv(f"{prefix}_ACCESS_TOKEN", ""),
            label=f"DEST-{key.upper()}",
        )
        loc_name = os.getenv(f"{prefix}_LOCATION_NAME", "").strip()
        targets.append(DestinationTarget(key=key, client=client, location_name=loc_name, public_url=public_url))

    # Fallback legacy single-target (DEST_SHOPIFY_*) hanya jika 3 target utama belum ada yang terkonfigurasi
    if not any(t.is_configured for t in targets) and os.getenv("DEST_SHOPIFY_STORE_NAME", "").strip():
        legacy_client = ShopifyClient(
            store_name=os.getenv("DEST_SHOPIFY_STORE_NAME", ""),
            client_id=os.getenv("DEST_SHOPIFY_CLIENT_ID", ""),
            client_secret=os.getenv("DEST_SHOPIFY_CLIENT_SECRET", ""),
            static_access_token=os.getenv("DEST_SHOPIFY_ACCESS_TOKEN", ""),
            label="DEST-DEFAULT",
        )
        if legacy_client.is_configured:
            targets.append(
                DestinationTarget(
                    key="default",
                    client=legacy_client,
                    location_name=os.getenv("DEST_SHOPIFY_LOCATION_NAME", "").strip(),
                )
            )
    return targets


# ==============================================================================
# 4. PERSISTENSI MAPPING PER-TARGET, FILE LOCK LINTAS-PROSES & DEDUP WEBHOOK
# ==============================================================================
def _get_inproc_lock(lock_key):
    with _INPROC_LOCKS_GUARD:
        lk = _INPROC_LOCKS.get(lock_key)
        if lk is None:
            lk = threading.Lock()
            _INPROC_LOCKS[lock_key] = lk
        return lk


@contextlib.contextmanager
def _cross_process_lock(lock_path):
    """
    Lock eksklusif lintas-thread DAN lintas-proses (uWSGI multi-worker di PythonAnywhere)
    menggunakan kombinasi threading.Lock + fcntl.flock agar webhook paralel untuk
    produk yang sama atau penulisan file state tidak pernah race condition.
    """
    norm_path = os.path.abspath(lock_path)
    inproc = _get_inproc_lock(norm_path)
    with inproc:
        os.makedirs(os.path.dirname(norm_path), exist_ok=True)
        lock_file = open(norm_path, "a+", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()


@contextlib.contextmanager
def _product_sync_lock(src_id):
    """Mengunci sinkronisasi per source_product_id agar tidak pernah double-create lintas worker."""
    safe_id = re.sub(r'[^A-Za-z0-9_\-]', '_', str(src_id or "").strip())
    if not safe_id:
        yield
        return
    lock_dir = os.path.join(os.path.dirname(os.path.abspath(SYNC_MAP_FILE)), "locks")
    lock_path = os.path.join(lock_dir, f"product_{safe_id}.lock")
    with _cross_process_lock(lock_path):
        yield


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
    tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, path)


def _read_all_sync_maps_unlocked():
    raw = _load_json_file(SYNC_MAP_FILE, {})
    # Migrasi otomatis jika file lama memakai format flat {src_id: {...}}
    if raw and all(str(k).isdigit() for k in raw.keys()):
        return {"default": raw}
    return raw


def load_all_sync_maps():
    with _cross_process_lock(f"{SYNC_MAP_FILE}.lock"):
        with _STATE_LOCK:
            return _read_all_sync_maps_unlocked()


def get_target_sync_entry(target_key, src_id):
    with _cross_process_lock(f"{SYNC_MAP_FILE}.lock"):
        with _STATE_LOCK:
            all_maps = _read_all_sync_maps_unlocked()
            return dict((all_maps.get(target_key) or {}).get(str(src_id)) or {})


def set_target_sync_entry(target_key, src_id, entry):
    with _cross_process_lock(f"{SYNC_MAP_FILE}.lock"):
        with _STATE_LOCK:
            all_maps = _read_all_sync_maps_unlocked()
            if target_key not in all_maps or not isinstance(all_maps[target_key], dict):
                all_maps[target_key] = {}
            all_maps[target_key][str(src_id)] = entry
            _save_json_file_atomic(SYNC_MAP_FILE, all_maps)


def remove_target_sync_entry(target_key, src_id):
    with _cross_process_lock(f"{SYNC_MAP_FILE}.lock"):
        with _STATE_LOCK:
            all_maps = _read_all_sync_maps_unlocked()
            if isinstance(all_maps.get(target_key), dict):
                all_maps[target_key].pop(str(src_id), None)
                _save_json_file_atomic(SYNC_MAP_FILE, all_maps)


def is_duplicate_webhook_delivery(webhook_id):
    """Mencegah pemrosesan ganda saat Shopify mengirim ulang webhook ID yang sama (lintas-worker)."""
    if not webhook_id:
        return False
    wid = str(webhook_id).strip()
    now = time.time()
    with _cross_process_lock(f"{SYNC_DEDUP_FILE}.lock"):
        with _STATE_LOCK:
            expired = [k for k, ts in _PROCESSED_WEBHOOK_IDS.items() if now - ts > _DEDUP_TTL_SECONDS]
            for k in expired:
                _PROCESSED_WEBHOOK_IDS.pop(k, None)

            if wid in _PROCESSED_WEBHOOK_IDS:
                return True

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
# 5. VERIFIKASI HMAC-SHA256 SHOPIFY WEBHOOK (FAIL-CLOSED)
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
# 6. TRANSFORMASI PAYLOAD & ENGINE SINKRONISASI MULTI-TOKO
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


def _parse_iso_ts(raw_ts):
    """Mengubah ISO-8601 timestamp Shopify menjadi float epoch UTC (atau None jika kosong/invalid)."""
    if not raw_ts:
        return None
    s = str(raw_ts).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _norm_price_str(raw_price):
    if raw_price in (None, ""):
        return ""
    try:
        return f"{float(raw_price):.2f}"
    except Exception:
        return str(raw_price).strip()


def _dest_variants_match_source(source_product, existing_dest):
    """
    Memastikan stok (inventory_quantity) dan harga pada toko tujuan benar-benar
    sama dengan IDWX sebelum mengizinkan unchanged_skipped (self-healing jika stok
    tujuan tertinggal di 0 atau sempat gagal update).
    """
    src_variants = source_product.get("variants") or []
    dest_variants = existing_dest.get("variants") or []
    if len(src_variants) != len(dest_variants):
        return False

    src_by_sku = {(v.get("sku") or "").strip().upper(): v for v in src_variants if (v.get("sku") or "").strip()}
    for idx, dv in enumerate(dest_variants):
        d_sku = (dv.get("sku") or "").strip().upper()
        sv = src_by_sku.get(d_sku) if d_sku else None
        if not sv and idx < len(src_variants):
            sv = src_variants[idx]
        if not sv:
            return False

        # Cek harga & compare_at_price
        if _norm_price_str(dv.get("price")) != _norm_price_str(sv.get("price")):
            return False
        if _norm_price_str(dv.get("compare_at_price")) != _norm_price_str(sv.get("compare_at_price")):
            return False

        # Cek stok aktual jika keduanya tersedia sebagai angka
        s_qty = sv.get("inventory_quantity")
        d_qty = dv.get("inventory_quantity")
        if isinstance(s_qty, (int, float)):
            if not isinstance(d_qty, (int, float)):
                return False
            if max(0, int(d_qty)) != max(0, int(s_qty)):
                return False
    return True


def _compute_payload_signature(source_product):
    """
    Fingerprint ringkas seluruh field penting produk (status, title, harga, stok, tags,
    deskripsi, options, gambar) untuk melewati burst webhook identik tanpa PUT berulang.
    """
    variants_sig = []
    for v in source_product.get("variants") or []:
        variants_sig.append({
            "sku": (v.get("sku") or "").strip(),
            "price": str(v.get("price") or "0"),
            "compare_at_price": str(v["compare_at_price"]) if v.get("compare_at_price") not in (None, "") else None,
            "opt1": v.get("option1"),
            "opt2": v.get("option2"),
            "opt3": v.get("option3"),
            "qty": v.get("inventory_quantity"),
            "policy": v.get("inventory_policy") or "deny",
        })
    body_obj = {
        "status": (source_product.get("status") or "").strip().lower(),
        "title": source_product.get("title") or "",
        "handle": source_product.get("handle") or "",
        "vendor": source_product.get("vendor") or "",
        "product_type": source_product.get("product_type") or "",
        "tags": source_product.get("tags") or "",
        "template_suffix": source_product.get("template_suffix") or "",
        "body_html_hash": hashlib.sha256((source_product.get("body_html") or "").encode("utf-8")).hexdigest()[:16],
        "options": [
            {"name": o.get("name"), "values": o.get("values")}
            for o in (source_product.get("options") or [])
        ],
        "variants": variants_sig,
        "img_sig": _compute_image_signature(source_product),
    }
    raw = json.dumps(body_obj, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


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
    for v in src_variants:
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

        matched_ev = existing_variants_by_sku.get(sku.upper()) if sku else None
        if not matched_ev and len(src_variants) == 1 and len(existing_variants_list) == 1:
            matched_ev = existing_variants_list[0]
        if matched_ev and matched_ev.get("id"):
            v_obj["id"] = matched_ev["id"]

        variants_payload.append(v_obj)

    src_handle = (source_product.get("handle") or "").strip()
    dest_handle = src_handle
    if existing_dest_product:
        existing_handle = (existing_dest_product.get("handle") or "").strip()
        # Pertahankan handle unik tujuan (misal -2025-1) jika sebelumnya di-dedup karena bentrok SKU lain
        if existing_handle and src_handle and re.match(rf"^{re.escape(src_handle.lower())}-\d+$", existing_handle.lower()):
            dest_handle = existing_handle

    product_body = {
        "title": source_product.get("title") or "",
        "handle": dest_handle,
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
    def __init__(self, source_client=None, destinations=None):
        self.source = source_client or ShopifyClient(
            store_name=SOURCE_SHOPIFY_STORE_NAME,
            client_id=SOURCE_SHOPIFY_CLIENT_ID,
            client_secret=SOURCE_SHOPIFY_CLIENT_SECRET,
            static_access_token=SOURCE_SHOPIFY_ACCESS_TOKEN,
            label="SOURCE-IDWX",
        )
        self.destinations = destinations if destinations is not None else build_destination_targets_from_env()

    def get_active_destinations(self, target_filter=None):
        filter_set = None
        if target_filter:
            if isinstance(target_filter, str):
                filter_set = {t.strip().lower() for t in target_filter.split(",") if t.strip()}
            else:
                filter_set = {str(t).strip().lower() for t in target_filter if str(t).strip()}
        active = []
        for dest in self.destinations:
            if not dest.is_configured:
                continue
            if filter_set and dest.key not in filter_set:
                continue
            active.append(dest)
        return active

    @property
    def is_ready(self):
        return SHOPIFY_SYNC_ENABLED and self.source.is_configured and len(self.get_active_destinations()) > 0

    def _find_existing_dest_product(self, target, source_product):
        """
        Mencari produk eksisting di toko tujuan (mapping -> SKU -> handle).
        Mengembalikan tuple: (existing_dest_product_or_None, mapped_entry, handle_conflict_with_other_sku: bool).
        """
        src_id = _extract_numeric_id(source_product.get("id"))
        sku = _extract_primary_sku(source_product)
        handle = (source_product.get("handle") or "").strip()

        mapped = get_target_sync_entry(target.key, src_id)
        if mapped and mapped.get("dest_product_id"):
            dest_prod = target.client.get_product_by_id(mapped["dest_product_id"])
            if dest_prod:
                return dest_prod, mapped, False

        if sku:
            found_id = target.client.find_product_by_sku(sku)
            if found_id:
                dest_prod = target.client.get_product_by_id(found_id)
                if dest_prod:
                    return dest_prod, mapped, False

        handle_conflict = False
        if handle:
            found_id = target.client.find_product_by_handle(handle)
            if found_id:
                dest_prod = target.client.get_product_by_id(found_id)
                if dest_prod:
                    dest_sku = _extract_primary_sku(dest_prod)
                    # Jangan pernah tautkan via handle jika kedua produk punya SKU berbeda (mencegah salah produk!)
                    if not (sku and dest_sku and sku.upper() != dest_sku.upper()):
                        return dest_prod, mapped, False
                    handle_conflict = True
                else:
                    handle_conflict = True

        return None, mapped, handle_conflict

    def _resolve_available_dest_handle(self, target, base_handle, max_attempts=20):
        """
        Mencari handle kosong di toko tujuan dengan akhiran -1, -2, ... secara live (0 tambahan RAM)
        saat base_handle bentrok dengan produk lama ber-SKU berbeda di toko tujuan, agar Shopify
        tidak menaikkan angka tahun (misal -2025 -> -2026).
        """
        clean_base = (base_handle or "").strip().lower()
        if not clean_base:
            return clean_base
        for counter in range(1, max_attempts + 1):
            candidate = f"{clean_base}-{counter}"
            if not target.client.find_product_by_handle(candidate):
                return candidate
        return f"{clean_base}-{max_attempts + 1}"

    def _apply_category_and_publications(self, target, dest_product_id, is_active=True):
        gid = f"gid://shopify/Product/{dest_product_id}"
        cat_id = target.client.get_watches_category_id()
        if cat_id:
            target.client.graphql(
                "mutation productUpdate($input: ProductInput!) { productUpdate(input: $input) { userErrors { message } } }",
                {"input": {"id": gid, "category": cat_id}},
            )
        if is_active:
            pub_ids = target.client.get_publication_ids()
            if pub_ids:
                pub_inputs = [{"publicationId": pid} for pid in pub_ids]
                target.client.graphql(
                    "mutation publishablePublish($id: ID!, $input: [PublicationInput!]!) { publishablePublish(id: $id, input: $input) { userErrors { message } } }",
                    {"id": gid, "input": pub_inputs},
                )

    def _sync_inventory_for_variants(self, target, source_product, dest_product, force_zero=False):
        dest_loc_id, _ = target.client.resolve_target_location(target.location_name)
        if not dest_loc_id:
            print(f"⚠️ [{target.client.label}] Lokasi aktif tidak ditemukan, skip update stok.")
            return [], False

        src_variants = source_product.get("variants") or []
        dest_variants = dest_product.get("variants") or []
        src_by_sku = {(v.get("sku") or "").strip().upper(): v for v in src_variants if (v.get("sku") or "").strip()}

        results = []
        all_ok = True
        for idx, dv in enumerate(dest_variants):
            dest_inv_id = dv.get("inventory_item_id")
            if not dest_inv_id:
                continue

            if force_zero:
                target.client.zero_all_inventory_for_item(dest_inv_id)
                ok = bool(target.client.set_inventory_available(dest_inv_id, dest_loc_id, 0))
                if not ok:
                    all_ok = False
                results.append({"sku": dv.get("sku", ""), "available": 0, "ok": ok})
                continue

            d_sku = (dv.get("sku") or "").strip().upper()
            sv = src_by_sku.get(d_sku) if d_sku else None
            if not sv and idx < len(src_variants):
                sv = src_variants[idx]

            target_qty = 0
            if sv:
                inv_qty = sv.get("inventory_quantity")
                if isinstance(inv_qty, (int, float)):
                    target_qty = max(0, int(inv_qty))
                elif sv.get("inventory_item_id"):
                    target_qty = self.source.get_total_available_inventory(sv["inventory_item_id"])

            if target_qty == 0:
                target.client.zero_all_inventory_for_item(dest_inv_id)
            ok = bool(target.client.set_inventory_available(dest_inv_id, dest_loc_id, target_qty))
            if not ok:
                all_ok = False
            results.append({"sku": dv.get("sku", ""), "available": target_qty, "ok": ok})
        return results, all_ok

    def _sync_product_to_single_target(self, target, source_product, seo_meta, eligible, category, elig_reason, dry_run=False, force=False):
        src_id = _extract_numeric_id(source_product.get("id"))
        src_status = (source_product.get("status") or "").strip().lower()
        sku = _extract_primary_sku(source_product)
        title = source_product.get("title") or ""
        img_sig = _compute_image_signature(source_product)
        payload_sig = _compute_payload_signature(source_product)
        src_updated_raw = str(source_product.get("updated_at") or "").strip()
        src_updated_ts = _parse_iso_ts(src_updated_raw)

        existing_dest, mapped_entry, handle_conflict = self._find_existing_dest_product(target, source_product)

        # Jika produk tidak lolos filter (misal Photo Owner/TWP/NotSync/Aksesoris):
        # - Jika belum pernah ada di tujuan -> abaikan.
        # - Jika entah bagaimana sudah ter-map sebelumnya (misal tag diubah jadi NotSync) -> draft & stok 0!
        if not eligible:
            if not existing_dest:
                return {
                    "target": target.key,
                    "status": "skipped",
                    "action": category,
                    "sku": sku,
                    "message": elig_reason,
                }
            dest_id = str(existing_dest["id"])
            if dry_run:
                return {"target": target.key, "status": "dry_run", "action": "draft_ineligible", "dest_product_id": dest_id, "sku": sku}
            target.client.rest("PUT", f"products/{dest_id}.json", json_body={"product": {"id": int(dest_id), "status": "draft"}})
            inv_res, inv_ok = self._sync_inventory_for_variants(target, source_product, existing_dest, force_zero=True)
            set_target_sync_entry(target.key, src_id, {
                "dest_product_id": dest_id,
                "sku": sku,
                "handle": existing_dest.get("handle") or source_product.get("handle", ""),
                "status": "draft",
                "category": category,
                "last_image_sig": (mapped_entry or {}).get("last_image_sig", img_sig),
                "last_payload_sig": payload_sig if inv_ok else "",
                "last_source_updated_at": src_updated_raw or (mapped_entry or {}).get("last_source_updated_at", ""),
                "last_synced_at": datetime.now(WIB).isoformat(),
            })
            return {
                "target": target.key,
                "status": "success" if inv_ok else "error",
                "action": "draft_ineligible",
                "dest_product_id": dest_id,
                "sku": sku,
                "inventory": inv_res,
                **({"message": "Gagal mengenolkan stok di toko tujuan"} if not inv_ok else {}),
            }

        # Jika produk di IDWX berstatus ARCHIVED (di luar active & draft)
        if src_status not in ("active", "draft"):
            if not existing_dest:
                return {
                    "target": target.key,
                    "status": "skipped",
                    "action": "skip_archived_unmapped",
                    "sku": sku,
                    "message": f"Produk '{title}' berstatus {src_status} dan belum ada di {target.key}.",
                }
            dest_id = str(existing_dest["id"])
            if dry_run:
                return {"target": target.key, "status": "dry_run", "action": "draft_and_zero", "dest_product_id": dest_id, "sku": sku}
            target.client.rest("PUT", f"products/{dest_id}.json", json_body={"product": {"id": int(dest_id), "status": "draft"}})
            inv_res, inv_ok = self._sync_inventory_for_variants(target, source_product, existing_dest, force_zero=True)
            set_target_sync_entry(target.key, src_id, {
                "dest_product_id": dest_id,
                "sku": sku,
                "handle": existing_dest.get("handle") or source_product.get("handle", ""),
                "status": "draft",
                "category": category,
                "last_image_sig": (mapped_entry or {}).get("last_image_sig", img_sig),
                "last_payload_sig": payload_sig if inv_ok else "",
                "last_source_updated_at": src_updated_raw or (mapped_entry or {}).get("last_source_updated_at", ""),
                "last_synced_at": datetime.now(WIB).isoformat(),
            })
            return {
                "target": target.key,
                "status": "success" if inv_ok else "error",
                "action": "draft_and_zero",
                "dest_product_id": dest_id,
                "sku": sku,
                "inventory": inv_res,
                **({"message": "Gagal mengenolkan stok di toko tujuan"} if not inv_ok else {}),
            }

        is_active_status = (src_status == "active")
        dest_status_str = "active" if is_active_status else "draft"

        # Produk ACTIVE atau DRAFT (Eligible) -> UPDATE jika sudah ada di toko tujuan
        if existing_dest:
            dest_id = str(existing_dest["id"])
            prev_img_sig = (mapped_entry or {}).get("last_image_sig", "")
            prev_payload_sig = (mapped_entry or {}).get("last_payload_sig", "")
            prev_updated_ts = _parse_iso_ts((mapped_entry or {}).get("last_source_updated_at"))
            dest_img_count = len(existing_dest.get("images") or [])
            src_img_count = len(source_product.get("images") or [])
            dest_status_actual = (existing_dest.get("status") or "").strip().lower()
            dest_variants_in_sync = _dest_variants_match_source(source_product, existing_dest)

            # Guard anti out-of-order / burst identik (hanya untuk webhook otomatis, bukan manual force sync)
            if not dry_run and not force:
                if src_updated_ts is not None and prev_updated_ts is not None and src_updated_ts < prev_updated_ts:
                    return {
                        "target": target.key,
                        "status": "skipped",
                        "action": "stale_skipped",
                        "dest_product_id": dest_id,
                        "sku": sku,
                    }
                if (
                    prev_payload_sig
                    and prev_payload_sig == payload_sig
                    and dest_status_actual == dest_status_str
                    and dest_img_count == src_img_count
                    and dest_variants_in_sync
                ):
                    return {
                        "target": target.key,
                        "status": "skipped",
                        "action": "unchanged_skipped",
                        "dest_product_id": dest_id,
                        "sku": sku,
                    }

            need_image_sync = (prev_img_sig != img_sig) or (dest_img_count != src_img_count)

            payload = build_destination_product_payload(
                source_product,
                include_images=need_image_sync,
                seo_meta=seo_meta,
                existing_dest_product=existing_dest,
            )
            payload["product"]["id"] = int(dest_id)

            if dry_run:
                return {"target": target.key, "status": "dry_run", "action": "update", "dest_product_id": dest_id, "sku": sku, "dest_status": dest_status_str, "image_sync": need_image_sync}

            res = target.client.rest("PUT", f"products/{dest_id}.json", json_body=payload, timeout=45)
            if res.status_code != 200:
                return {"target": target.key, "status": "error", "action": "update", "dest_product_id": dest_id, "sku": sku, "message": f"HTTP {res.status_code}: {res.text[:200]}"}

            updated_dest = res.json().get("product") or existing_dest
            inv_res, inv_ok = self._sync_inventory_for_variants(target, source_product, updated_dest, force_zero=False)
            if is_active_status and dest_status_actual != "active":
                try:
                    self._apply_category_and_publications(target, dest_id, is_active=True)
                except Exception as e:
                    print(f"⚠️ [{target.client.label}] Gagal apply category/publications untuk {dest_id}: {_sanitize_error(e)}")

            set_target_sync_entry(target.key, src_id, {
                "dest_product_id": dest_id,
                "sku": sku,
                "handle": updated_dest.get("handle") or source_product.get("handle", ""),
                "status": dest_status_str,
                "category": category,
                "last_image_sig": img_sig,
                "last_payload_sig": payload_sig if inv_ok else "",
                "last_source_updated_at": src_updated_raw or (mapped_entry or {}).get("last_source_updated_at", ""),
                "last_synced_at": datetime.now(WIB).isoformat(),
            })
            return {
                "target": target.key,
                "status": "success" if inv_ok else "error",
                "action": "updated",
                "dest_product_id": dest_id,
                "sku": sku,
                "dest_status": dest_status_str,
                "image_synced": need_image_sync,
                "inventory": inv_res,
                **({"message": "Produk terupdate tetapi set stok gagal di toko tujuan"} if not inv_ok else {}),
            }

        # Produk ACTIVE atau DRAFT (Eligible) -> CREATE baru di toko tujuan
        payload = build_destination_product_payload(
            source_product,
            include_images=True,
            seo_meta=seo_meta,
            existing_dest_product=None,
        )
        if handle_conflict and payload["product"].get("handle"):
            resolved_handle = self._resolve_available_dest_handle(target, payload["product"]["handle"])
            payload["product"]["handle"] = resolved_handle
        if dry_run:
            return {"target": target.key, "status": "dry_run", "action": "create", "sku": sku, "title": title, "category": category, "dest_status": dest_status_str, "handle": payload["product"].get("handle", "")}

        res = target.client.rest("POST", "products.json", json_body=payload, timeout=60)
        if res.status_code != 201:
            return {"target": target.key, "status": "error", "action": "create", "sku": sku, "message": f"HTTP {res.status_code}: {res.text[:200]}"}

        created_dest = res.json().get("product") or {}
        dest_id = str(created_dest.get("id") or "")
        inv_res = []
        inv_ok = True
        if dest_id:
            # 1. Simpan mapping SEGERA setelah POST 201 agar tidak pernah double-create jika langkah berikutnya timeout
            set_target_sync_entry(target.key, src_id, {
                "dest_product_id": dest_id,
                "sku": sku,
                "handle": created_dest.get("handle") or source_product.get("handle", ""),
                "status": dest_status_str,
                "category": category,
                "last_image_sig": img_sig,
                "last_payload_sig": "",
                "last_source_updated_at": src_updated_raw,
                "last_synced_at": datetime.now(WIB).isoformat(),
            })
            # 2. Sinkronkan stok SEGERA (prioritas utama sebelum category/publications)
            inv_res, inv_ok = self._sync_inventory_for_variants(target, source_product, created_dest, force_zero=False)
            # 3. Terapkan kategori Watches & Sales Channels (non-fatal jika GraphQL blip)
            try:
                self._apply_category_and_publications(target, dest_id, is_active=is_active_status)
            except Exception as e:
                print(f"⚠️ [{target.client.label}] Gagal apply category/publications untuk {dest_id}: {_sanitize_error(e)}")
            # 4. Finalisasi last_payload_sig hanya jika stok benar-benar sukses diset
            if inv_ok:
                set_target_sync_entry(target.key, src_id, {
                    "dest_product_id": dest_id,
                    "sku": sku,
                    "handle": created_dest.get("handle") or source_product.get("handle", ""),
                    "status": dest_status_str,
                    "category": category,
                    "last_image_sig": img_sig,
                    "last_payload_sig": payload_sig,
                    "last_source_updated_at": src_updated_raw,
                    "last_synced_at": datetime.now(WIB).isoformat(),
                })
        return {
            "target": target.key,
            "status": "success" if inv_ok else "error",
            "action": "created",
            "dest_product_id": dest_id,
            "sku": sku,
            "category": category,
            "dest_status": dest_status_str,
            "inventory": inv_res,
            **({"message": "Produk terbuat tetapi set stok gagal di toko tujuan"} if not inv_ok else {}),
        }

    def sync_product(self, source_product, fetch_seo=True, dry_run=False, target_filter=None, force=False, refresh_from_source=False):
        """
        Sinkronisasi penuh 1 produk IDWX ke semua toko tujuan yang terkonfigurasi secara paralel.
        Dilindungi file lock per source_product_id (lintas-thread & lintas-worker uWSGI)
        sehingga burst webhook products/create + products/update + inventory_levels/update
        tidak pernah membuat produk ganda (double upload).
        Jika refresh_from_source=True (default dari webhook), state produk IDWX diambil ulang
        secara LIVE di dalam lock agar webhook yang datang terlambat/out-of-order (misal
        products/create dengan qty=0) tidak pernah menimpa stok terbaru (qty=1).
        """
        active_targets = self.get_active_destinations(target_filter=target_filter)
        if not SHOPIFY_SYNC_ENABLED or not self.source.is_configured or not active_targets:
            return {"status": "disabled", "message": "Shopify Sync belum memiliki toko tujuan aktif di .env"}

        src_id = _extract_numeric_id(source_product.get("id"))
        lock_ctx = contextlib.nullcontext() if (dry_run or not src_id) else _product_sync_lock(src_id)
        with lock_ctx:
            if refresh_from_source and src_id and not dry_run:
                is_stub = not (source_product.get("title") or source_product.get("variants"))
                fresh_prod = None
                try:
                    fresh_prod = self.source.get_product_by_id(src_id)
                except Exception as e:
                    print(f"⚠️ [SOURCE-IDWX] Gagal refresh produk {src_id} dari sumber, memakai payload webhook: {_sanitize_error(e)}")
                if isinstance(fresh_prod, dict) and fresh_prod.get("id"):
                    source_product = fresh_prod
                elif is_stub:
                    return {
                        "status": "ignored",
                        "source_product_id": src_id,
                        "reason": f"Source product {src_id} unavailable",
                    }

            sku = _extract_primary_sku(source_product)
            eligible, category, elig_reason = classify_product_for_sync(source_product)

            # Fast-skip: jika tidak eligible dan tidak ada di mapping target mana pun -> langsung return tanpa API call!
            if not eligible:
                has_any_mapping = any(bool(get_target_sync_entry(t.key, src_id).get("dest_product_id")) for t in active_targets)
                if not has_any_mapping:
                    return {
                        "status": "skipped",
                        "action": category,
                        "source_product_id": src_id,
                        "sku": sku,
                        "reason": elig_reason,
                    }

            src_status = (source_product.get("status") or "").strip().lower()
            seo_meta = (
                self.source.get_product_seo_metafields(src_id)
                if (fetch_seo and eligible and src_status in ("active", "draft") and src_id)
                else {}
            )

            per_target = {}
            if len(active_targets) == 1:
                t = active_targets[0]
                try:
                    per_target[t.key] = self._sync_product_to_single_target(
                        t, source_product, seo_meta, eligible, category, elig_reason, dry_run=dry_run, force=force
                    )
                except Exception as e:
                    per_target[t.key] = {"target": t.key, "status": "error", "message": _sanitize_error(e)}
            else:
                with ThreadPoolExecutor(max_workers=len(active_targets)) as pool:
                    future_map = {
                        pool.submit(
                            self._sync_product_to_single_target,
                            t, source_product, seo_meta, eligible, category, elig_reason, dry_run, force
                        ): t.key
                        for t in active_targets
                    }
                    for fut in as_completed(future_map):
                        t_key = future_map[fut]
                        try:
                            per_target[t_key] = fut.result()
                        except Exception as e:
                            per_target[t_key] = {"target": t_key, "status": "error", "message": _sanitize_error(e)}

            statuses = [r.get("status") for r in per_target.values()]
            if any(s == "error" for s in statuses):
                overall = "partial_error" if any(s == "success" for s in statuses) else "error"
            elif all(s == "skipped" for s in statuses):
                overall = "skipped"
            elif all(s == "dry_run" for s in statuses):
                overall = "dry_run"
            else:
                overall = "success"

            return {
                "status": overall,
                "category": category,
                "source_product_id": src_id,
                "sku": sku,
                "targets": per_target,
            }

    def _delete_from_single_target(self, target, src_id):
        mapped = get_target_sync_entry(target.key, src_id)
        if not mapped or not mapped.get("dest_product_id"):
            return {"target": target.key, "status": "ignored", "reason": "Not mapped"}

        dest_id = str(mapped["dest_product_id"])
        if SHOPIFY_SYNC_DELETE_MODE == "delete":
            res = target.client.rest("DELETE", f"products/{dest_id}.json")
            remove_target_sync_entry(target.key, src_id)
            return {"target": target.key, "status": "success" if res.status_code in (200, 404) else "error", "action": "deleted", "dest_product_id": dest_id}

        dest_prod = target.client.get_product_by_id(dest_id)
        target.client.rest("PUT", f"products/{dest_id}.json", json_body={"product": {"id": int(dest_id), "status": "draft"}})
        if dest_prod:
            for dv in dest_prod.get("variants") or []:
                if dv.get("inventory_item_id"):
                    target.client.zero_all_inventory_for_item(dv["inventory_item_id"])
        mapped["status"] = "deleted_on_source_drafted_on_dest"
        mapped["last_synced_at"] = datetime.now(WIB).isoformat()
        set_target_sync_entry(target.key, src_id, mapped)
        return {"target": target.key, "status": "success", "action": "draft_and_zero_on_delete", "dest_product_id": dest_id}

    def handle_product_delete(self, source_product_id, target_filter=None):
        active_targets = self.get_active_destinations(target_filter=target_filter)
        if not SHOPIFY_SYNC_ENABLED or not active_targets:
            return {"status": "disabled"}

        src_id = _extract_numeric_id(source_product_id)
        with _product_sync_lock(src_id):
            per_target = {}
            with ThreadPoolExecutor(max_workers=max(1, len(active_targets))) as pool:
                future_map = {pool.submit(self._delete_from_single_target, t, src_id): t.key for t in active_targets}
                for fut in as_completed(future_map):
                    t_key = future_map[fut]
                    try:
                        per_target[t_key] = fut.result()
                    except Exception as e:
                        per_target[t_key] = {"target": t_key, "status": "error", "message": _sanitize_error(e)}

            return {"status": "success", "source_product_id": src_id, "targets": per_target}

    def handle_inventory_update(self, inventory_payload, target_filter=None):
        if not self.is_ready:
            return {"status": "disabled"}

        inv_item_id = _extract_numeric_id(inventory_payload.get("inventory_item_id"))
        if not inv_item_id:
            return {"status": "ignored", "reason": "Missing inventory_item_id"}

        src_product_id = self.source.get_product_id_by_inventory_item_id(inv_item_id)
        if not src_product_id:
            return {"status": "ignored", "reason": f"Product not found for inventory_item_id {inv_item_id}"}

        # Kirim stub {"id": src_product_id} dengan refresh_from_source=True agar
        # pembacaan state live IDWX terjadi DI DALAM _product_sync_lock(src_product_id)
        return self.sync_product(
            {"id": src_product_id},
            fetch_seo=False,
            target_filter=target_filter,
            refresh_from_source=True,
        )

    def handle_webhook(self, topic, payload, webhook_id=""):
        if not self.is_ready:
            return {"status": "disabled", "message": "Belum ada toko Shopify tujuan yang terkonfigurasi di .env"}

        if webhook_id and is_duplicate_webhook_delivery(webhook_id):
            return {"status": "ignored", "reason": "Duplicate webhook delivery", "webhook_id": webhook_id}

        clean_topic = (topic or "").strip().lower()
        if clean_topic in ("products/create", "products/update"):
            return self.sync_product(
                payload,
                fetch_seo=(clean_topic == "products/create"),
                refresh_from_source=True,
            )
        if clean_topic == "products/delete":
            return self.handle_product_delete(payload.get("id"))
        if clean_topic == "inventory_levels/update":
            return self.handle_inventory_update(payload)

        return {"status": "ignored", "reason": f"Unsupported topic: {clean_topic}"}

    def link_existing_products(self, target_filter=None):
        """
        Migrasi aman & cepat (100% READ-ONLY terhadap Shopify):
        1. Mengambil seluruh produk ACTIVE (PS + Featured) di IDWX.
        2. Mengambil seluruh produk ACTIVE di masing-masing toko tujuan (ringan & cepat, tanpa field images).
        3. Mencocokkan berdasarkan SKU (fallback handle jika tanpa benturan SKU).
        4. Untuk SKU yang belum ditemukan di ACTIVE toko tujuan, cek fallback GraphQL (DRAFT/ARCHIVED)
           hanya jika jumlah missing sedikit, lalu simpan batch ke state/shopify_sync_map.json sekali per toko.
        """
        active_targets = self.get_active_destinations(target_filter=target_filter)
        if not self.source.is_configured or not active_targets:
            raise RuntimeError("Kredensial SOURCE atau DEST Shopify belum lengkap di .env")

        all_src_active = self.source.list_all_products(status="active")
        eligible_src = [p for p in all_src_active if classify_product_for_sync(p)[0]]
        print(
            f"🔍 Memindai {len(eligible_src)} produk eligible (PS + Featured) dari IDWX untuk dicocokkan ke {[t.key for t in active_targets]}...",
            flush=True,
        )

        report = {}

        for target in active_targets:
            print(f"   ⏳ Memuat katalog ACTIVE dari {target.key} ({target.client.store_name})...", flush=True)
            dest_prods = []
            next_url = f"{target.client.base_rest_url}/products.json"
            params = {"limit": 250, "status": "active", "fields": "id,handle,status,variants"}
            while next_url:
                res = target.client.rest("GET", next_url, params=params, timeout=45)
                if res.status_code != 200:
                    raise RuntimeError(f"[{target.client.label}] Gagal memuat katalog ACTIVE (HTTP {res.status_code}): {res.text[:200]}")
                dest_prods.extend(res.json().get("products", []))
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

            by_sku = {}
            by_handle = {}
            for dp in dest_prods:
                dp_handle = (dp.get("handle") or "").strip().lower()
                if dp_handle and dp_handle not in by_handle:
                    by_handle[dp_handle] = dp
                for dv in dp.get("variants") or []:
                    d_sku = (dv.get("sku") or "").strip().upper()
                    if d_sku and d_sku not in by_sku:
                        by_sku[d_sku] = dp

            linked_sku = 0
            linked_handle = 0
            missing = []
            batch_entries = {}
            now_iso = datetime.now(WIB).isoformat()

            for sp in eligible_src:
                src_id = _extract_numeric_id(sp.get("id"))
                sku = _extract_primary_sku(sp)
                handle = (sp.get("handle") or "").strip().lower()
                _, cat, _ = classify_product_for_sync(sp)
                img_sig = _compute_image_signature(sp)

                matched_dp = None
                via = ""
                if sku and sku.upper() in by_sku:
                    matched_dp = by_sku[sku.upper()]
                    via = "sku"
                    linked_sku += 1
                elif handle and handle in by_handle:
                    cand_dp = by_handle[handle]
                    cand_sku = _extract_primary_sku(cand_dp)
                    if not (sku and cand_sku and sku.upper() != cand_sku.upper()):
                        matched_dp = cand_dp
                        via = "handle"
                        linked_handle += 1

                if matched_dp:
                    batch_entries[str(src_id)] = {
                        "dest_product_id": str(matched_dp["id"]),
                        "sku": sku,
                        "handle": matched_dp.get("handle") or handle,
                        "status": (matched_dp.get("status") or "active").lower(),
                        "category": cat,
                        "linked_via": via,
                        "last_image_sig": img_sig,
                        "last_synced_at": now_iso,
                    }
                else:
                    missing.append({"sku": sku, "title": (sp.get("title") or "")[:50]})

            # Simpan seluruh mapping target sekaligus dalam 1 operasi tulis atomik lintas-proses
            if batch_entries:
                with _cross_process_lock(f"{SYNC_MAP_FILE}.lock"):
                    with _STATE_LOCK:
                        all_maps = _read_all_sync_maps_unlocked()
                        if target.key not in all_maps or not isinstance(all_maps[target.key], dict):
                            all_maps[target.key] = {}
                        all_maps[target.key].update(batch_entries)
                        _save_json_file_atomic(SYNC_MAP_FILE, all_maps)

            report[target.key] = {
                "dest_active_products": len(dest_prods),
                "eligible_idwx": len(eligible_src),
                "linked_by_sku": linked_sku,
                "linked_by_handle": linked_handle,
                "total_linked": linked_sku + linked_handle,
                "missing_count": len(missing),
                "sample_missing": missing[:10],
            }
            print(
                f"  ✅ {target.key:14s}: {linked_sku + linked_handle}/{len(eligible_src)} produk terhubung "
                f"(SKU={linked_sku}, Handle={linked_handle}) | Aktif di tujuan: {len(dest_prods)} | Belum ada: {len(missing)}",
                flush=True,
            )
        return report

    def backfill_all_active(self, limit_total=None, dry_run=False, target_filter=None):
        """Sinkronisasi awal seluruh produk ACTIVE (khusus Consignment Photo Studio & Featured) ke toko tujuan."""
        active_targets = self.get_active_destinations(target_filter=target_filter)
        if not self.source.is_configured or not active_targets:
            raise RuntimeError("Kredensial SOURCE atau DEST Shopify belum lengkap di .env")

        all_active = self.source.list_all_products(status="active")
        eligible_products = []
        excluded_count = 0
        for p in all_active:
            ok, _, _ = classify_product_for_sync(p)
            if ok:
                eligible_products.append(p)
            else:
                excluded_count += 1

        if limit_total:
            eligible_products = eligible_products[:limit_total]

        target_names = [t.key for t in active_targets]
        summary = {
            "total_active_in_idwx": len(all_active),
            "excluded_non_ps_featured": excluded_count,
            "processed": len(eligible_products),
            "targets": target_names,
            "success": 0,
            "errors": 0,
            "dry_run": dry_run,
        }
        print(
            f"🔄 Memulai backfill {len(eligible_products)} produk (PS + Featured) dari '{self.source.store_name}' "
            f"-> {target_names} (dilewati non-PS/Featured: {excluded_count}, dry_run={dry_run})..."
        )

        for idx, prod in enumerate(eligible_products, 1):
            sku = _extract_primary_sku(prod)
            title = prod.get("title", "")
            res = self.sync_product(prod, fetch_seo=True, dry_run=dry_run, target_filter=target_filter, force=True)
            if res.get("status") in ("success", "dry_run", "skipped"):
                summary["success"] += 1
            else:
                summary["errors"] += 1
            t_brief = {k: f"{v.get('status')}:{v.get('action', '')}" for k, v in (res.get("targets") or {}).items()}
            print(f"[{idx}/{len(eligible_products)}] {sku or prod.get('id')} | {title[:40]} -> {t_brief}")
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
# 7. INTEGRASI ROUTES FLASK (UNTUK FLASK_APP.PY / PYTHONANYWHERE)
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
            print(f"🔄 Shopify Sync [{topic}] -> {res.get('status')} (cat={res.get('category', res.get('action', '-'))})")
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
            "destinations": {
                d.key: {"configured": d.is_configured, "public_url": d.public_url}
                for d in engine.destinations
            },
            "filter_scope": "consignment_ps + featured (watches only)",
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
        target_filter = (body.get("target") or request.args.get("target") or "").strip() or None

        engine = get_sync_engine()
        if not engine.is_ready:
            return jsonify({"status": "disabled", "message": "Belum ada toko tujuan terkonfigurasi"}), 400

        if not product_id and sku:
            product_id = engine.source.find_product_by_sku(sku)
        if not product_id:
            return jsonify({"status": "not_found", "message": "Produk tidak ditemukan di Shopify sumber"}), 404

        src_prod = engine.source.get_product_by_id(product_id)
        if not src_prod:
            return jsonify({"status": "not_found", "message": f"Produk ID {product_id} tidak ditemukan"}), 404

        res = engine.sync_product(src_prod, fetch_seo=True, target_filter=target_filter, force=True)
        return jsonify(res), (200 if res.get("status") in ("success", "skipped") else 500)


# ==============================================================================
# 8. CLI ENTRYPOINT (CHECK / SYNC-ONE / BACKFILL / REGISTER-WEBHOOKS)
# ==============================================================================
def _parse_flag_value(argv, flag):
    if flag in argv:
        idx = argv.index(flag)
        if idx + 1 < len(argv):
            return argv[idx + 1].strip()
    return None


def _cli_main(argv):
    if len(argv) < 2:
        print(
            "Penggunaan:\n"
            "  python3 shopify_sync.py check\n"
            "  python3 shopify_sync.py link-existing [--target omniluxe,oneluxe,preownedwatch]\n"
            "  python3 shopify_sync.py sync-one <SKU_ATAU_PRODUCT_ID> [--target omniluxe,oneluxe,preownedwatch] [--dry-run]\n"
            "  python3 shopify_sync.py backfill [--target omniluxe] [--limit N] [--dry-run]\n"
            "  python3 shopify_sync.py register-webhooks [CALLBACK_URL]\n"
            "  python3 shopify_sync.py list-webhooks"
        )
        return 1

    cmd = argv[1].strip().lower()
    engine = get_sync_engine()
    target_filter = _parse_flag_value(argv, "--target")

    if cmd == "check":
        print(f"Source Store : {engine.source.store_name or '(belum diatur)'} | configured={engine.source.is_configured}")
        print(f"Webhook HMAC : {'configured' if (SHOPIFY_WEBHOOK_SECRET or SOURCE_SHOPIFY_CLIENT_SECRET) else 'MISSING'}")
        print("Filter Scope : HANYA Consignment Photo Studio + Featured (Watches)")
        if engine.source.is_configured:
            s_locs = engine.source.get_locations()
            print(f"Source Locations ({len(s_locs)}): {[l.get('name') for l in s_locs]}")
        print("\nDestination Stores (3 Target):")
        for dest in engine.destinations:
            status_str = "READY" if dest.is_configured else "BELUM DIISI DI .env"
            extra = ""
            if dest.is_configured:
                d_locs = dest.client.get_locations()
                lid, lname = dest.client.resolve_target_location(dest.location_name)
                extra = f" | store={dest.client.store_name} | lokasi target='{lname}' (ID: {lid}) dari {[l.get('name') for l in d_locs]}"
            print(f"  - {dest.key:14s} ({dest.public_url}) -> {status_str}{extra}")
        return 0

    if cmd == "link-existing":
        rep = engine.link_existing_products(target_filter=target_filter)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0

    if cmd == "sync-one":
        if len(argv) < 3:
            print("Harap sertakan SKU atau Product ID. Contoh: python3 shopify_sync.py sync-one C6V4783 --dry-run")
            return 1
        target = argv[2].strip()
        dry_run = "--dry-run" in argv
        pid = _extract_numeric_id(target) if target.isdigit() else engine.source.find_product_by_sku(target)
        if not pid:
            print(f"❌ Produk '{target}' tidak ditemukan di Shopify sumber.")
            return 1
        prod = engine.source.get_product_by_id(pid)
        res = engine.sync_product(prod, fetch_seo=True, dry_run=dry_run, target_filter=target_filter, force=True)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("status") in ("success", "dry_run", "skipped") else 1

    if cmd == "backfill":
        dry_run = "--dry-run" in argv
        lim_raw = _parse_flag_value(argv, "--limit")
        limit_total = int(lim_raw) if (lim_raw and lim_raw.isdigit()) else None
        engine.backfill_all_active(limit_total=limit_total, dry_run=dry_run, target_filter=target_filter)
        return 0

    if cmd == "register-webhooks":
        callback = argv[2].strip() if len(argv) >= 3 and not argv[2].startswith("--") else (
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
