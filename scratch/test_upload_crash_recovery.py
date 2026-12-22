import os
import sys
import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch

os.environ["UPLOAD_AUTOMATION_SKIP_INIT"] = "1"
os.environ.setdefault("GCP_CLIENT_ID", "dummy")
os.environ.setdefault("GCP_CLIENT_SECRET", "dummy")
os.environ.setdefault("GCP_REFRESH_TOKEN", "dummy")
os.environ.setdefault("BLOG_ID", "123456789")
os.environ.setdefault("SHOPIFY_STORE_NAME", "idwx-test")
os.environ.setdefault("SHOPIFY_CLIENT_ID", "dummy")
os.environ.setdefault("SHOPIFY_CLIENT_SECRET", "dummy")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import upload_automation as ua


def _mock_resp(status_code=200, payload=None):
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = payload or {}
    r.text = json.dumps(payload or {})
    return r


class TestUploadCrashRecovery(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        ua.PROCESSED_URLS_FILE = os.path.join(self._tmpdir.name, "processed_urls.json")
        ua.PROCESSED_SKUS_FILE = os.path.join(self._tmpdir.name, "processed_skus.json")
        ua.UPLOAD_CHECKPOINTS_FILE = os.path.join(self._tmpdir.name, "upload_checkpoints.json")
        ua.UPLOAD_LOCK_FILE = os.path.join(self._tmpdir.name, "upload_automation.lock")
        ua.QUEUE_FILE_PATH = os.path.join(self._tmpdir.name, "pending_youtube_queue.json")
        ua.SHOPIFY_ACCESS_TOKEN = "shpat_test_token"
        ua.SHOPIFY_TOKEN_EXPIRY = 9999999999
        ua.HEADERS_SHOPIFY["X-Shopify-Access-Token"] = "shpat_test_token"
        ua.LOCATION_ID_BLOK_M = 64575897807
        ua.LOCATION_ID_OWNER = 64575897808
        ua.CATEGORY_ID = "gid://shopify/TaxonomyCategory/aa-6-2"
        ua.EXISTING_SKUS = set()
        ua.EXISTING_HANDLES = set()
        ua.WEBHOOK_CONSIGNMENT_LISTING = ""
        ua.WEBHOOK_HISTORY_FOTO_STUDIO = ""
        ua.WEBHOOK_SLOW_MOVING_FEATURED = ""

    def tearDown(self):
        self._tmpdir.cleanup()

    def _mock_blogger_service(self, sku="3170751152AX"):
        svc = MagicMock()
        post_data = {
            "id": "post-999",
            "title": "[FOR SALE] CARTIER TANK SOLO S SILVER DIAL LEATHER STRAP (2021)",
            "labels": ["NEW ARRIVAL", "CONSIGNMENT_PS", "CARTIER"],
            "content": (
                '<p><img src="https://blogger.googleusercontent.com/img/b/watch1.jpg"/></p>'
                '<p>CARTIER TANK SOLO S SILVER DIAL LEATHER STRAP</p>'
                '<p>Very Mint Condition</p>'
                f'<p>Price : Rp 45,000,000</p><p>Code: {sku}</p>'
            ),
        }
        svc.posts.return_value.getByPath.return_value.execute.return_value = post_data
        return svc

    def test_resume_from_checkpoint_never_creates_dash_1_duplicate(self):
        """
        Simulasi server PythonAnywhere mati tepat setelah POST 201 (stok masih 0,
        belum masuk processed_urls.json), lalu hidup lagi 5 menit kemudian.
        Wajib RESUME produk yang sudah ada dan set stok=1 (TIDAK membuat SKU -1!).
        """
        url = "https://www.dualtime.id/2026/12/cartier-tank-solo.html"
        ua.EXISTING_SKUS = {"3170751152AX"}
        ua.set_upload_checkpoint(url, {
            "status": "created_on_shopify",
            "base_sku": "3170751152AX",
            "shopify_sku": "3170751152AX",
            "shopify_product_id": 8044380061903,
        })

        existing_product = {
            "id": 8044380061903,
            "title": "TANK SOLO S SILVER DIAL LEATHER STRAP (2021)",
            "handle": "cartier-tank-solo-s-silver-dial-leather-strap-2021-2",
            "status": "active",
            "variants": [{"id": 44111, "sku": "3170751152AX", "inventory_item_id": 55111, "inventory_quantity": 0}],
            "images": [{"id": 1, "src": "https://cdn.shopify.com/watch1.jpg"}],
        }

        posted_urls = []
        inv_calls = []

        def fake_get(req_url, **kwargs):
            if f"products/{existing_product['id']}.json" in req_url:
                return _mock_resp(200, {"product": existing_product})
            if f"products/{existing_product['id']}/images.json" in req_url:
                return _mock_resp(200, {"images": existing_product["images"]})
            return _mock_resp(200, {})

        def fake_post(req_url, **kwargs):
            posted_urls.append(req_url)
            if "inventory_levels/set.json" in req_url:
                inv_calls.append(kwargs.get("json"))
                return _mock_resp(200, {"inventory_level": {"available": 1}})
            if "graphql.json" in req_url:
                return _mock_resp(200, {"data": {"publications": {"edges": []}}})
            return _mock_resp(200, {})

        blogger = self._mock_blogger_service(sku="3170751152AX")
        with patch.object(ua.requests, "get", side_effect=fake_get), \
             patch.object(ua.requests, "post", side_effect=fake_post), \
             patch.object(ua, "update_blogger_shopify_sku") as mock_blogger_upd, \
             patch.object(ua.time, "sleep"):
            done = ua.process_photo_studio(blogger, [url])

        self.assertEqual(done, [url])
        # TIDAK BOLEH ada POST ke products.json (zero duplicate!)
        self.assertFalse(any(u.endswith("/products.json") for u in posted_urls))
        # TIDAK BOLEH mengubah Blogspot menambah SKU -1
        mock_blogger_upd.assert_not_called()
        # WAJIB menyetel stok ke 1 pada produk asli!
        self.assertEqual(len(inv_calls), 1)
        self.assertEqual(inv_calls[0]["inventory_item_id"], 55111)
        self.assertEqual(inv_calls[0]["available"], 1)
        # Checkpoint selesai
        cp = ua.get_upload_checkpoint(url)
        self.assertEqual(cp["status"], "completed")
        self.assertEqual(cp["shopify_sku"], "3170751152AX")

    def test_recover_in_flight_crash_via_live_shopify_graphql_check(self):
        """
        Simulasi server mati SAAT POST products.json masih in-flight (checkpoint belum punya
        shopify_product_id), tapi Shopify sebenarnya sudah membuat produk 5 menit lalu dengan stok 0.
        """
        url = "https://www.dualtime.id/2026/12/cartier-tank-solo-inflight.html"
        created_5m_ago = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        existing_product = {
            "id": 8044380061903,
            "title": "TANK SOLO S SILVER DIAL LEATHER STRAP (2021)",
            "handle": "cartier-tank-solo-s-silver-dial-leather-strap-2021-2",
            "status": "active",
            "variants": [{"id": 44111, "sku": "3170751152AX", "inventory_item_id": 55111}],
        }

        def fake_post(req_url, **kwargs):
            if "graphql.json" in req_url:
                return _mock_resp(200, {
                    "data": {
                        "products": {
                            "edges": [{
                                "node": {
                                    "id": "gid://shopify/Product/8044380061903",
                                    "title": "TANK SOLO S SILVER DIAL LEATHER STRAP (2021)",
                                    "handle": "cartier-tank-solo-s-silver-dial-leather-strap-2021-2",
                                    "status": "ACTIVE",
                                    "createdAt": created_5m_ago,
                                    "totalInventory": 0,
                                    "variants": {"edges": [{"node": {"id": "gid://shopify/ProductVariant/44111", "sku": "3170751152AX"}}]},
                                }
                            }]
                        }
                    }
                })
            return _mock_resp(200, {})

        with patch.object(ua.requests, "post", side_effect=fake_post), \
             patch.object(ua.requests, "get", return_value=_mock_resp(200, {"product": existing_product})):
            recovered = ua.find_resumable_shopify_product(url, "3170751152AX", expected_title="TANK SOLO S SILVER DIAL LEATHER STRAP (2021)")

        self.assertIsNotNone(recovered)
        self.assertEqual(recovered["id"], 8044380061903)

    def test_legitimate_old_restock_is_not_treated_as_crash_duplicate(self):
        """Produk lama (>24 jam / DRAFT) yang masuk kembali tetap boleh memakai counter -1."""
        url = "https://www.dualtime.id/2026/12/restock-watch.html"
        created_30d_ago = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()

        gql_old_draft = _mock_resp(200, {
            "data": {
                "products": {
                    "edges": [{
                        "node": {
                            "id": "gid://shopify/Product/1111111",
                            "title": "TANK SOLO S SILVER DIAL LEATHER STRAP (2021)",
                            "handle": "cartier-tank-solo-old",
                            "status": "DRAFT",
                            "createdAt": created_30d_ago,
                            "totalInventory": 0,
                            "variants": {"edges": [{"node": {"id": "gid://shopify/ProductVariant/1", "sku": "3170751152AX"}}]},
                        }
                    }]
                }
            }
        })

        with patch.object(ua.requests, "post", return_value=gql_old_draft):
            recovered = ua.find_resumable_shopify_product(url, "3170751152AX", expected_title="TANK SOLO S SILVER DIAL LEATHER STRAP (2021)")

        self.assertIsNone(recovered)

    def test_post_timeout_recovers_created_product_immediately(self):
        """Jika POST products.json mengalami ReadTimeout setelah Shopify menerima request, wajib langsung recover."""
        url = "https://www.dualtime.id/2026/12/timeout-watch.html"
        recovered_prod = {
            "id": 9090909,
            "handle": "timeout-watch",
            "variants": [{"id": 1, "sku": "TMO-001", "inventory_item_id": 2}],
        }

        with patch.object(ua.requests, "post", side_effect=requests.exceptions.ReadTimeout("timed out")), \
             patch.object(ua, "find_resumable_shopify_product", return_value=recovered_prod):
            prod, sku, is_resumed = ua.post_shopify_product_with_recovery(
                url, "TMO-001", "TIMEOUT WATCH", {"product": {}}, "TMO-001"
            )

        self.assertTrue(is_resumed)
        self.assertEqual(prod["id"], 9090909)
        self.assertEqual(sku, "TMO-001")
        cp = ua.get_upload_checkpoint(url)
        self.assertEqual(cp["status"], "created_on_shopify")
        self.assertEqual(cp["shopify_product_id"], 9090909)

    def test_atomic_state_saves_and_single_instance_lock(self):
        ua.save_processed_urls({"https://example.com/a"})
        self.assertEqual(ua.load_processed_urls(), {"https://example.com/a"})

        ua.save_processed_skus({"SKU-A"})
        self.assertEqual(ua.load_processed_skus(), {"SKU-A"})

        fp1 = ua.acquire_single_instance_lock()
        self.assertIsNot(fp1, False)
        try:
            fp2 = ua.acquire_single_instance_lock()
            self.assertIs(fp2, False)
        finally:
            if fp1:
                fp1.close()

    def test_buat_handle_url_verifies_live_shopify_so_year_never_becomes_2027(self):
        """
        Jika EXISTING_HANDLES lokal kosong/tidak lengkap (misal 429 saat startup),
        buat_handle_url() wajib cek live ke Shopify dan langsung memakai -2022-1
        (bukan mengirim -2022 mentah yang membuat Shopify mengubahnya jadi -2027).
        """
        existing_handles = set()

        def fake_get(req_url, **kwargs):
            h = (kwargs.get("params") or {}).get("handle", "")
            if h == "rolex-red-sea-dweller-43mm-2022":
                return _mock_resp(200, {"products": [{"id": 7184034169039, "handle": h}]})
            return _mock_resp(200, {"products": []})

        with patch.object(ua.requests, "get", side_effect=fake_get):
            handle = ua.buat_handle_url("ROLEX RED SEA-DWELLER 43MM", "2022", existing_handles, verify_live=True)

        self.assertEqual(handle, "rolex-red-sea-dweller-43mm-2022-1")
        self.assertIn("rolex-red-sea-dweller-43mm-2022", existing_handles)
        self.assertIn("rolex-red-sea-dweller-43mm-2022-1", existing_handles)

    def test_get_existing_data_retries_on_429_instead_of_breaking_early(self):
        """get_existing_data() tidak boleh langsung break saat HTTP 429 (harus retry sampai semua halaman selesai)."""
        page1 = _mock_resp(200, {"products": [{"handle": "rolex-a-2022", "variants": [{"sku": "SKU-1"}]}]})
        page1.headers = {
            "Link": '<https://idwx-test.myshopify.com/admin/api/2025-01/products.json?page_info=p2>; rel="next"',
            "X-Shopify-Shop-Api-Call-Limit": "10/40",
        }
        rate_limited = _mock_resp(429, {"errors": "Exceeded 2 calls per second"})
        rate_limited.headers = {"Retry-After": "0.01"}
        page2 = _mock_resp(200, {"products": [{"handle": "rolex-red-sea-dweller-43mm-2022", "variants": [{"sku": "SKU-2"}]}]})
        page2.headers = {"X-Shopify-Shop-Api-Call-Limit": "12/40"}

        with patch.object(ua.requests, "get", side_effect=[page1, rate_limited, page2]), \
             patch.object(ua.time, "sleep"):
            skus, handles = ua.get_existing_data()

        self.assertEqual(skus, {"SKU-1", "SKU-2"})
        self.assertEqual(handles, {"rolex-a-2022", "rolex-red-sea-dweller-43mm-2022"})


if __name__ == "__main__":
    unittest.main()
