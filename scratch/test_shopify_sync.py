import os
import sys
import hmac
import json
import base64
import hashlib
import tempfile
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import shopify_sync


def _make_hmac(secret, body_bytes):
    digest = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def _sample_source_product(
    product_id=9001001,
    status="active",
    sku="SKU-SYNC-001",
    price="150000000.00",
    compare_at_price="165000000.00",
    inv_qty=1,
    images=None,
):
    return {
        "id": product_id,
        "title": "DATEJUST 41MM BLUE DIAL (2025)",
        "handle": "rolex-datejust-41mm-blue-dial-2025",
        "body_html": "<p><strong>ROLEX DATEJUST 41MM</strong></p><p>Box & Paper</p>",
        "vendor": "Rolex",
        "product_type": "Watches",
        "tags": "__label2:Consignment, Men, TitipIDWX",
        "status": status,
        "published_scope": "global",
        "options": [
            {"name": "Year", "values": ["2025"]},
            {"name": "Condition", "values": ["Very Mint"]},
        ],
        "variants": [
            {
                "id": 44001001,
                "sku": sku,
                "price": price,
                "compare_at_price": compare_at_price,
                "option1": "2025",
                "option2": "Very Mint",
                "grams": 3000,
                "weight": 3.0,
                "weight_unit": "kg",
                "inventory_management": "shopify",
                "inventory_policy": "deny",
                "inventory_item_id": 55001001,
                "inventory_quantity": inv_qty,
            }
        ],
        "images": images
        if images is not None
        else [
            {"id": 111, "position": 1, "src": "https://cdn.shopify.com/s/files/1/watch1.jpg?v=1", "alt": "Rolex Datejust"},
            {"id": 112, "position": 2, "src": "https://cdn.shopify.com/s/files/1/watch2.jpg?v=1", "alt": "Rolex Datejust"},
        ],
    }


def _mock_response(status_code=200, payload=None):
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = payload or {}
    r.text = json.dumps(payload or {})
    r.headers = {}
    return r


class TestShopifySync(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        shopify_sync.SYNC_MAP_FILE = os.path.join(self._tmpdir.name, "sync_map.json")
        shopify_sync.SYNC_DEDUP_FILE = os.path.join(self._tmpdir.name, "dedup.json")
        shopify_sync._PROCESSED_WEBHOOK_IDS.clear()
        shopify_sync.SHOPIFY_SYNC_ENABLED = True
        shopify_sync.SHOPIFY_SYNC_DELETE_MODE = "draft"
        shopify_sync.SHOPIFY_WEBHOOK_SECRET = "whsec_test_secret_12345"
        shopify_sync.SOURCE_SHOPIFY_CLIENT_SECRET = "shpss_source_client_secret"

        self.src = MagicMock(spec=shopify_sync.ShopifyClient)
        self.src.is_configured = True
        self.src.store_name = "idwx-src"
        self.src.get_product_seo_metafields.return_value = {"title": "ROLEX DATEJUST 41MM BLUE DIAL (2025)", "description": ""}

        self.dst = MagicMock(spec=shopify_sync.ShopifyClient)
        self.dst.is_configured = True
        self.dst.store_name = "dest-store"
        self.dst.resolve_target_location.return_value = (777001, "MAIN STORE")
        self.dst.get_watches_category_id.return_value = "gid://shopify/TaxonomyCategory/aa-6-2"
        self.dst.get_publication_ids.return_value = ["gid://shopify/Publication/1", "gid://shopify/Publication/2"]
        self.dst.find_product_by_sku.return_value = None
        self.dst.find_product_by_handle.return_value = None
        self.dst.get_product_by_id.return_value = None
        self.dst.set_inventory_available.return_value = True
        self.dst.zero_all_inventory_for_item.return_value = True

        self.engine = shopify_sync.ShopifySyncEngine(source_client=self.src, dest_client=self.dst, dest_location_name="MAIN STORE")

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_hmac_verification_fail_closed(self):
        body = b'{"id": 9001001, "status": "active"}'
        valid_wh = _make_hmac("whsec_test_secret_12345", body)
        valid_client = _make_hmac("shpss_source_client_secret", body)

        self.assertTrue(shopify_sync.verify_shopify_webhook_hmac(body, valid_wh))
        self.assertTrue(shopify_sync.verify_shopify_webhook_hmac(body, valid_client))
        self.assertFalse(shopify_sync.verify_shopify_webhook_hmac(body, "invalid-hmac"))
        self.assertFalse(shopify_sync.verify_shopify_webhook_hmac(body, ""))

        shopify_sync.SHOPIFY_WEBHOOK_SECRET = ""
        shopify_sync.SOURCE_SHOPIFY_CLIENT_SECRET = ""
        self.assertFalse(shopify_sync.verify_shopify_webhook_hmac(body, valid_wh))

    def test_create_active_product_full_sync(self):
        src_prod = _sample_source_product(status="active", inv_qty=1)
        self.dst.rest.return_value = _mock_response(
            201,
            {
                "product": {
                    "id": 88001001,
                    "handle": src_prod["handle"],
                    "status": "active",
                    "variants": [{"id": 99001, "sku": "SKU-SYNC-001", "inventory_item_id": 66001}],
                    "images": src_prod["images"],
                }
            },
        )

        res = self.engine.handle_webhook("products/create", src_prod, webhook_id="wh-create-1")
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["action"], "created")
        self.assertEqual(res["dest_product_id"], "88001001")

        # Cek payload POST ke toko tujuan: harga, compare_at_price, tags, SEO, images sama persis
        method, path = self.dst.rest.call_args[0][:2]
        sent_body = self.dst.rest.call_args[1]["json_body"]["product"]
        self.assertEqual(method, "POST")
        self.assertEqual(path, "products.json")
        self.assertEqual(sent_body["tags"], "__label2:Consignment, Men, TitipIDWX")
        self.assertEqual(sent_body["variants"][0]["price"], "150000000.00")
        self.assertEqual(sent_body["variants"][0]["compare_at_price"], "165000000.00")
        self.assertEqual(sent_body["metafields_global_title_tag"], "ROLEX DATEJUST 41MM BLUE DIAL (2025)")
        self.assertEqual(len(sent_body["images"]), 2)

        # Pastikan stok disetel ke 1 & mapping tersimpan
        self.dst.set_inventory_available.assert_called_once_with(66001, 777001, 1)
        sync_map = shopify_sync.load_sync_map()
        self.assertEqual(sync_map["9001001"]["dest_product_id"], "88001001")

    def test_skip_unmapped_draft_on_create(self):
        src_prod = _sample_source_product(status="draft", inv_qty=0)
        res = self.engine.handle_webhook("products/create", src_prod, webhook_id="wh-draft-1")
        self.assertEqual(res["status"], "skipped")
        self.assertEqual(res["action"], "skip_inactive_unmapped")
        self.dst.rest.assert_not_called()

    def test_update_reprice_skips_image_reupload_and_preserves_variant_id(self):
        src_prod = _sample_source_product(price="142000000.00", compare_at_price="150000000.00", inv_qty=1)
        img_sig = shopify_sync._compute_image_signature(src_prod)
        shopify_sync.save_sync_map({
            "9001001": {
                "dest_product_id": "88001001",
                "sku": "SKU-SYNC-001",
                "handle": src_prod["handle"],
                "status": "active",
                "last_image_sig": img_sig,
            }
        })
        existing_dest = {
            "id": 88001001,
            "handle": src_prod["handle"],
            "status": "active",
            "variants": [{"id": 99001, "sku": "SKU-SYNC-001", "inventory_item_id": 66001}],
            "images": src_prod["images"],
        }
        self.dst.get_product_by_id.return_value = existing_dest
        self.dst.rest.return_value = _mock_response(200, {"product": existing_dest})

        res = self.engine.handle_webhook("products/update", src_prod, webhook_id="wh-upd-1")
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["action"], "updated")
        self.assertFalse(res["image_synced"])

        sent_body = self.dst.rest.call_args[1]["json_body"]["product"]
        self.assertNotIn("images", sent_body)
        self.assertEqual(sent_body["variants"][0]["id"], 99001)
        self.assertEqual(sent_body["variants"][0]["price"], "142000000.00")
        self.assertEqual(sent_body["variants"][0]["compare_at_price"], "150000000.00")

    def test_update_draft_sold_sets_dest_draft_and_zero_stock(self):
        src_prod = _sample_source_product(status="draft", inv_qty=0)
        shopify_sync.save_sync_map({"9001001": {"dest_product_id": "88001001", "sku": "SKU-SYNC-001"}})
        existing_dest = {
            "id": 88001001,
            "handle": src_prod["handle"],
            "status": "active",
            "variants": [{"id": 99001, "sku": "SKU-SYNC-001", "inventory_item_id": 66001}],
        }
        self.dst.get_product_by_id.return_value = existing_dest
        self.dst.rest.return_value = _mock_response(200, {"product": existing_dest})

        res = self.engine.handle_webhook("products/update", src_prod, webhook_id="wh-sold-1")
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["action"], "draft_and_zero")
        self.dst.rest.assert_called_once_with(
            "PUT",
            "products/88001001.json",
            json_body={"product": {"id": 88001001, "status": "draft"}},
        )
        self.dst.zero_all_inventory_for_item.assert_called_once_with(66001)
        self.dst.set_inventory_available.assert_called_once_with(66001, 777001, 0)

    def test_duplicate_webhook_delivery_is_ignored(self):
        src_prod = _sample_source_product(status="draft")
        r1 = self.engine.handle_webhook("products/create", src_prod, webhook_id="wh-dup-999")
        r2 = self.engine.handle_webhook("products/create", src_prod, webhook_id="wh-dup-999")
        self.assertEqual(r1["status"], "skipped")
        self.assertEqual(r2["status"], "ignored")
        self.assertEqual(r2["reason"], "Duplicate webhook delivery")

    def test_inventory_update_webhook_syncs_stock(self):
        src_prod = _sample_source_product(status="active", inv_qty=0)
        shopify_sync.save_sync_map({"9001001": {"dest_product_id": "88001001", "sku": "SKU-SYNC-001"}})
        self.src.get_product_id_by_inventory_item_id.return_value = "9001001"
        self.src.get_product_by_id.return_value = src_prod
        existing_dest = {
            "id": 88001001,
            "handle": src_prod["handle"],
            "status": "active",
            "variants": [{"id": 99001, "sku": "SKU-SYNC-001", "inventory_item_id": 66001}],
            "images": src_prod["images"],
        }
        self.dst.get_product_by_id.return_value = existing_dest
        self.dst.rest.return_value = _mock_response(200, {"product": existing_dest})

        res = self.engine.handle_webhook("inventory_levels/update", {"inventory_item_id": 55001001, "available": 0}, webhook_id="wh-inv-1")
        self.assertEqual(res["status"], "success")
        self.dst.set_inventory_available.assert_called_once_with(66001, 777001, 0)

    def test_product_delete_safe_draft_mode(self):
        shopify_sync.save_sync_map({"9001001": {"dest_product_id": "88001001", "sku": "SKU-SYNC-001"}})
        existing_dest = {
            "id": 88001001,
            "variants": [{"id": 99001, "sku": "SKU-SYNC-001", "inventory_item_id": 66001}],
        }
        self.dst.get_product_by_id.return_value = existing_dest
        self.dst.rest.return_value = _mock_response(200, {"product": existing_dest})

        res = self.engine.handle_webhook("products/delete", {"id": 9001001}, webhook_id="wh-del-1")
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["action"], "draft_and_zero_on_delete")
        self.dst.zero_all_inventory_for_item.assert_called_once_with(66001)


if __name__ == "__main__":
    unittest.main()
