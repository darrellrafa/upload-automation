import os
import sys
import hmac
import json
import time
import base64
import hashlib
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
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
    tags="__label2:Consignment, Men, TitipIDWX",
    product_type="Watches",
    template_suffix="",
    images=None,
):
    return {
        "id": product_id,
        "title": "DATEJUST 41MM BLUE DIAL (2025)",
        "handle": "rolex-datejust-41mm-blue-dial-2025",
        "body_html": "<p><strong>ROLEX DATEJUST 41MM</strong></p><p>Box & Paper</p>",
        "vendor": "Rolex",
        "product_type": product_type,
        "template_suffix": template_suffix,
        "tags": tags,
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


def _make_dest_target(key, loc_id):
    client = MagicMock(spec=shopify_sync.ShopifyClient)
    client.is_configured = True
    client.store_name = f"{key}-store"
    client.label = f"DEST-{key.upper()}"
    client.resolve_target_location.return_value = (loc_id, "MAIN")
    client.get_watches_category_id.return_value = "gid://shopify/TaxonomyCategory/aa-6-2"
    client.get_publication_ids.return_value = ["gid://shopify/Publication/1"]
    client.find_product_by_sku.return_value = None
    client.find_product_by_handle.return_value = None
    client.get_product_by_id.return_value = None
    client.set_inventory_available.return_value = True
    client.zero_all_inventory_for_item.return_value = True
    return shopify_sync.DestinationTarget(key=key, client=client, location_name="MAIN", public_url=f"https://{key}.example/")


class TestShopifyMultiStoreSync(unittest.TestCase):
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
        self.src.get_product_by_id.return_value = None
        self.src.get_product_seo_metafields.return_value = {"title": "ROLEX DATEJUST 41MM BLUE DIAL (2025)", "description": ""}

        self.t_omni = _make_dest_target("omniluxe", 770001)
        self.t_one = _make_dest_target("oneluxe", 770002)
        self.t_pre = _make_dest_target("preownedwatch", 770003)

        self.engine = shopify_sync.ShopifySyncEngine(
            source_client=self.src,
            destinations=[self.t_omni, self.t_one, self.t_pre],
        )

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_product_filter_only_consignment_ps_and_featured(self):
        # 1. Consignment Photo Studio -> ELIGIBLE
        ok, cat, _ = shopify_sync.classify_product_for_sync(_sample_source_product(
            sku="C6V4783", tags="__label2:Consignment, Men, TitipIDWX", product_type="Watches"
        ))
        self.assertTrue(ok)
        self.assertEqual(cat, "consignment_ps")

        # 2. Featured Watch -> ELIGIBLE
        ok, cat, _ = shopify_sync.classify_product_for_sync(_sample_source_product(
            sku="HW5628J", tags="Men", product_type="Watches"
        ))
        self.assertTrue(ok)
        self.assertEqual(cat, "featured")

        # 3. Photo Owner (TitipOwner / CPO / template consign) -> EXCLUDED
        for bad in (
            _sample_source_product(sku="CPO-081226-01", tags="TitipOwner", product_type="", template_suffix="consign"),
            _sample_source_product(sku="CPO-081226-02", tags="Men", product_type="Watches"),
            _sample_source_product(sku="ABC123", tags="TitipOwner", product_type="Watches"),
        ):
            ok, cat, _ = shopify_sync.classify_product_for_sync(bad)
            self.assertFalse(ok)
            self.assertEqual(cat, "excluded_photo_owner")

        # 4. TWP (SG / TWP*) -> EXCLUDED
        ok, cat, _ = shopify_sync.classify_product_for_sync(_sample_source_product(
            sku="TWP-071226-01", tags="SG", product_type=""
        ))
        self.assertFalse(ok)
        self.assertEqual(cat, "excluded_twp")

        # 5. NotSync -> EXCLUDED
        ok, cat, _ = shopify_sync.classify_product_for_sync(_sample_source_product(
            sku="NS12345", tags="NotSync", product_type="Watches"
        ))
        self.assertFalse(ok)
        self.assertEqual(cat, "excluded_notsync")

        # 6. Accessories / Bags / Clothing / Slab -> EXCLUDED
        for pt in ("Accessories", "Bags", "Clothing", "Shoes", "Slab", "Jewellery", "Fashion Accessories"):
            ok, cat, _ = shopify_sync.classify_product_for_sync(_sample_source_product(
                sku="ACC-01", tags="Men", product_type=pt
            ))
            self.assertFalse(ok)
            self.assertEqual(cat, "excluded_non_watch")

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

    def test_create_active_ps_watch_fans_out_to_all_3_stores(self):
        src_prod = _sample_source_product(status="active", inv_qty=1)
        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            t.client.rest.return_value = _mock_response(
                201,
                {
                    "product": {
                        "id": 88000000 + idx,
                        "handle": src_prod["handle"],
                        "status": "active",
                        "variants": [{"id": 99000 + idx, "sku": "SKU-SYNC-001", "inventory_item_id": 66000 + idx}],
                        "images": src_prod["images"],
                    }
                },
            )

        res = self.engine.handle_webhook("products/create", src_prod, webhook_id="wh-3store-create-1")
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["category"], "consignment_ps")
        self.assertEqual(set(res["targets"].keys()), {"omniluxe", "oneluxe", "preownedwatch"})

        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            self.assertEqual(res["targets"][t.key]["action"], "created")
            self.assertEqual(res["targets"][t.key]["dest_product_id"], str(88000000 + idx))
            sent_body = t.client.rest.call_args[1]["json_body"]["product"]
            self.assertEqual(sent_body["tags"], "__label2:Consignment, Men, TitipIDWX")
            self.assertEqual(sent_body["variants"][0]["price"], "150000000.00")
            self.assertEqual(sent_body["variants"][0]["compare_at_price"], "165000000.00")
            t.client.set_inventory_available.assert_called_once_with(66000 + idx, 770000 + idx, 1)

        # Pastikan mapping tersimpan terpisah untuk ketiga toko
        all_maps = shopify_sync.load_all_sync_maps()
        self.assertEqual(all_maps["omniluxe"]["9001001"]["dest_product_id"], "88000001")
        self.assertEqual(all_maps["oneluxe"]["9001001"]["dest_product_id"], "88000002")
        self.assertEqual(all_maps["preownedwatch"]["9001001"]["dest_product_id"], "88000003")

    def test_photo_owner_and_accessories_skipped_without_calling_any_dest(self):
        po_prod = _sample_source_product(sku="CPO-081226-01", tags="TitipOwner", product_type="", template_suffix="consign")
        res = self.engine.handle_webhook("products/create", po_prod, webhook_id="wh-po-skip-1")
        self.assertEqual(res["status"], "skipped")
        self.assertEqual(res["action"], "excluded_photo_owner")
        for t in (self.t_omni, self.t_one, self.t_pre):
            t.client.rest.assert_not_called()

    def test_update_draft_sold_drafts_and_zeroes_all_3_stores(self):
        src_prod = _sample_source_product(status="draft", price="66000000.00", inv_qty=0)
        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            dest_id = str(88000000 + idx)
            shopify_sync.set_target_sync_entry(t.key, "9001001", {"dest_product_id": dest_id, "sku": "SKU-SYNC-001"})
            dest_prod = {
                "id": 88000000 + idx,
                "handle": src_prod["handle"],
                "status": "active",
                "variants": [{"id": 99000 + idx, "sku": "SKU-SYNC-001", "inventory_item_id": 66000 + idx}],
                "images": src_prod["images"],
            }
            t.client.get_product_by_id.return_value = dest_prod
            t.client.rest.return_value = _mock_response(200, {"product": dest_prod})

        res = self.engine.handle_webhook("products/update", src_prod, webhook_id="wh-3store-sold-1")
        self.assertEqual(res["status"], "success")
        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            self.assertEqual(res["targets"][t.key]["action"], "updated")
            self.assertEqual(res["targets"][t.key]["dest_status"], "draft")
            sent_body = t.client.rest.call_args[1]["json_body"]["product"]
            self.assertEqual(sent_body["status"], "draft")
            self.assertEqual(sent_body["variants"][0]["price"], "66000000.00")
            t.client.zero_all_inventory_for_item.assert_called_once_with(66000 + idx)
            t.client.set_inventory_available.assert_called_once_with(66000 + idx, 770000 + idx, 0)

    def test_update_draft_with_new_price_and_stock_syncs_all_3_stores(self):
        src_prod = _sample_source_product(status="draft", price="66000000.00", inv_qty=1, tags="Men", product_type="Watches")
        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            dest_id = str(88000000 + idx)
            shopify_sync.set_target_sync_entry(t.key, "9001001", {"dest_product_id": dest_id, "sku": "SKU-SYNC-001"})
            dest_prod = {
                "id": 88000000 + idx,
                "handle": src_prod["handle"],
                "status": "draft",
                "variants": [{"id": 99000 + idx, "sku": "SKU-SYNC-001", "inventory_item_id": 66000 + idx}],
                "images": src_prod["images"],
            }
            t.client.get_product_by_id.return_value = dest_prod
            t.client.rest.return_value = _mock_response(200, {"product": dest_prod})

        res = self.engine.handle_webhook("products/update", src_prod, webhook_id="wh-3store-draft-edit-1")
        self.assertEqual(res["status"], "success")
        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            self.assertEqual(res["targets"][t.key]["dest_status"], "draft")
            sent_body = t.client.rest.call_args[1]["json_body"]["product"]
            self.assertEqual(sent_body["status"], "draft")
            self.assertEqual(sent_body["variants"][0]["price"], "66000000.00")
            t.client.set_inventory_available.assert_called_once_with(66000 + idx, 770000 + idx, 1)

    def test_fault_isolation_one_store_fails_other_two_succeed(self):
        src_prod = _sample_source_product(status="active", tags="Men", product_type="Watches", inv_qty=1)
        self.t_omni.client.rest.return_value = _mock_response(201, {"product": {"id": 88000001, "variants": [{"id": 99001, "sku": "SKU-SYNC-001", "inventory_item_id": 66001}], "images": src_prod["images"]}})
        self.t_one.client.rest.return_value = _mock_response(500, {"error": "upstream down"})
        self.t_pre.client.rest.return_value = _mock_response(201, {"product": {"id": 88000003, "variants": [{"id": 99003, "sku": "SKU-SYNC-001", "inventory_item_id": 66003}], "images": src_prod["images"]}})

        res = self.engine.handle_webhook("products/create", src_prod, webhook_id="wh-partial-1")
        self.assertEqual(res["status"], "partial_error")
        self.assertEqual(res["targets"]["omniluxe"]["status"], "success")
        self.assertEqual(res["targets"]["oneluxe"]["status"], "error")
        self.assertEqual(res["targets"]["preownedwatch"]["status"], "success")

    def test_update_reprice_skips_image_reupload(self):
        src_prod = _sample_source_product(price="142000000.00", compare_at_price="150000000.00", inv_qty=1)
        img_sig = shopify_sync._compute_image_signature(src_prod)
        shopify_sync.set_target_sync_entry("omniluxe", "9001001", {"dest_product_id": "88000001", "sku": "SKU-SYNC-001", "last_image_sig": img_sig})
        existing = {
            "id": 88000001,
            "handle": src_prod["handle"],
            "status": "active",
            "variants": [{"id": 99001, "sku": "SKU-SYNC-001", "inventory_item_id": 66001}],
            "images": src_prod["images"],
        }
        self.t_omni.client.get_product_by_id.return_value = existing
        self.t_omni.client.rest.return_value = _mock_response(200, {"product": existing})

        res = self.engine.sync_product(src_prod, fetch_seo=False, target_filter="omniluxe")
        self.assertEqual(res["status"], "success")
        self.assertFalse(res["targets"]["omniluxe"]["image_synced"])
        sent_body = self.t_omni.client.rest.call_args[1]["json_body"]["product"]
        self.assertNotIn("images", sent_body)
        self.assertEqual(sent_body["variants"][0]["id"], 99001)

    def test_duplicate_webhook_delivery_is_ignored(self):
        src_prod = _sample_source_product(status="archived")
        r1 = self.engine.handle_webhook("products/create", src_prod, webhook_id="wh-dup-999")
        r2 = self.engine.handle_webhook("products/create", src_prod, webhook_id="wh-dup-999")
        self.assertEqual(r1["status"], "skipped")
        self.assertEqual(r2["status"], "ignored")
        self.assertEqual(r2["reason"], "Duplicate webhook delivery")

    def test_find_product_by_sku_prioritizes_active_and_fails_safe_on_api_error(self):
        real_client = shopify_sync.ShopifyClient(store_name="dest-test", static_access_token="shpat_dummy", label="DEST-TEST")
        # 1. Jika ada DRAFT lama dan ACTIVE baru dengan SKU sama -> WAJIB pilih ACTIVE!
        real_client.graphql = MagicMock(return_value={
            "data": {
                "products": {
                    "edges": [
                        {"node": {"id": "gid://shopify/Product/111", "status": "DRAFT", "variants": {"edges": [{"node": {"sku": "DUP-SKU"}}]}}},
                        {"node": {"id": "gid://shopify/Product/222", "status": "ACTIVE", "variants": {"edges": [{"node": {"sku": "DUP-SKU"}}]}}},
                    ]
                }
            }
        })
        self.assertEqual(real_client.find_product_by_sku("DUP-SKU"), "222")

        # 2. Fail-safe: jika GraphQL mengembalikan error -> WAJIB raise RuntimeError (jangan return None -> duplikat!)
        real_client.graphql = MagicMock(return_value={"errors": [{"message": "THROTTLED"}]})
        with self.assertRaises(RuntimeError):
            real_client.find_product_by_sku("DUP-SKU")

        # 3. Pastikan sync_product menangkap fail-safe error dan TIDAK pernah POST produk baru
        self.t_omni.client.find_product_by_sku.side_effect = RuntimeError("API error")
        res = self.engine.sync_product(_sample_source_product(sku="DUP-SKU"), fetch_seo=False, target_filter="omniluxe")
        self.assertEqual(res["status"], "error")
        self.t_omni.client.rest.assert_not_called()

    def test_link_existing_products_read_only_migration_prevents_duplicates(self):
        src_p1 = _sample_source_product(product_id=9001, sku="EX-001", tags="Men", product_type="Watches")
        src_p2 = _sample_source_product(product_id=9002, sku="NEW-002", tags="__label2:Consignment, TitipIDWX", product_type="Watches")
        src_po = _sample_source_product(product_id=9003, sku="CPO-01", tags="TitipOwner", product_type="", template_suffix="consign")
        self.src.list_all_products.return_value = [src_p1, src_p2, src_po]

        # Toko omniluxe sudah punya EX-001 (ACTIVE id=200)
        self.t_omni.client.base_rest_url = "https://omni-luxe-mag.myshopify.com/admin/api/2025-01"
        self.t_omni.client.rest.return_value = _mock_response(200, {
            "products": [
                {"id": 200, "handle": src_p1["handle"], "status": "active", "variants": [{"sku": "EX-001"}]},
            ]
        })

        rep = self.engine.link_existing_products(target_filter="omniluxe")
        self.assertEqual(rep["omniluxe"]["eligible_idwx"], 2)  # src_po dikecualikan
        self.assertEqual(rep["omniluxe"]["linked_by_sku"], 1)
        self.assertEqual(rep["omniluxe"]["missing_count"], 1)
        # 100% READ-ONLY: hanya GET katalog, tidak ada POST/PUT/DELETE!
        for call in self.t_omni.client.rest.call_args_list:
            self.assertEqual(call[0][0], "GET")
        entry = shopify_sync.get_target_sync_entry("omniluxe", "9001")
        self.assertEqual(entry["dest_product_id"], "200")

    def test_concurrent_create_and_update_webhooks_never_double_create(self):
        """
        Simulasi race condition saat produk baru dibuat di IDWX:
        products/create + products/update (identik) + products/update (stok jadi 1)
        masuk bersamaan dengan webhook_id berbeda.
        Wajib hanya 1x POST products.json per toko tujuan (tidak pernah double-upload).
        """
        prod_v1 = _sample_source_product(product_id=9900777, status="active", sku="RACE-SKU-01", inv_qty=0)
        prod_v1["updated_at"] = "2026-12-21T11:39:31+00:00"
        prod_v2 = _sample_source_product(product_id=9900777, status="active", sku="RACE-SKU-01", inv_qty=1)
        prod_v2["updated_at"] = "2026-12-21T11:39:36+00:00"

        post_counts = {"omniluxe": 0, "oneluxe": 0, "preownedwatch": 0}
        put_counts = {"omniluxe": 0, "oneluxe": 0, "preownedwatch": 0}
        created_store = {}
        count_lock = threading.Lock()

        def make_rest_side_effect(t_key, dest_num):
            def _rest(method, path, **kwargs):
                if method == "POST" and path == "products.json":
                    # Simulasi latency upload gambar ke Shopify
                    time.sleep(0.12)
                    with count_lock:
                        post_counts[t_key] += 1
                        created_obj = {
                            "id": dest_num + post_counts[t_key],
                            "handle": prod_v1["handle"],
                            "status": "active",
                            "variants": [{
                                "id": 7700 + dest_num,
                                "sku": "RACE-SKU-01",
                                "price": prod_v1["variants"][0]["price"],
                                "compare_at_price": prod_v1["variants"][0]["compare_at_price"],
                                "inventory_item_id": 8800 + dest_num,
                                "inventory_quantity": 0,
                            }],
                            "images": prod_v1["images"],
                        }
                        created_store[(t_key, str(created_obj["id"]))] = created_obj
                    return _mock_response(201, {"product": created_obj})
                if method == "PUT" and path.startswith("products/"):
                    with count_lock:
                        put_counts[t_key] += 1
                        pid = path.split("/")[1].replace(".json", "")
                        existing_obj = created_store[(t_key, pid)]
                    return _mock_response(200, {"product": existing_obj})
                return _mock_response(200, {})
            return _rest

        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            t.client.rest.side_effect = make_rest_side_effect(t.key, idx * 100000)
            t.client.get_product_by_id.side_effect = lambda pid, tk=t.key: created_store.get((tk, str(pid)))

        def fire_wh(delay_s, topic, payload, wh_id):
            if delay_s:
                time.sleep(delay_s)
            return self.engine.handle_webhook(topic, payload, webhook_id=wh_id)

        with ThreadPoolExecutor(max_workers=3) as pool:
            f1 = pool.submit(fire_wh, 0.0, "products/create", prod_v1, "wh-race-create-1")
            f2 = pool.submit(fire_wh, 0.02, "products/update", prod_v1, "wh-race-update-dup-2")
            f3 = pool.submit(fire_wh, 0.04, "products/update", prod_v2, "wh-race-update-qty1-3")
            r1, r2, r3 = f1.result(), f2.result(), f3.result()

        # Pastikan tiap toko HANYA 1x POST products.json (ZERO duplicate!)
        for t in (self.t_omni, self.t_one, self.t_pre):
            self.assertEqual(post_counts[t.key], 1, f"{t.key} melakukan POST lebih dari 1x!")
            # Burst identik dilewati (unchanged_skipped), hanya update qty=1 yang melakukan 1x PUT
            self.assertEqual(put_counts[t.key], 1, f"{t.key} seharusnya hanya 1x PUT untuk perubahan stok!")
            last_inv_call = t.client.set_inventory_available.call_args_list[-1]
            self.assertEqual(last_inv_call[0][2], 1)

        self.assertEqual(r1["status"], "success")
        self.assertEqual(r2["status"], "skipped")
        self.assertEqual(r3["status"], "success")

    def test_stale_out_of_order_webhook_does_not_overwrite_newer_sync(self):
        """Webhook lama yang datang terlambat (out-of-order) tidak boleh menimpa stok/harga terbaru."""
        prod_new = _sample_source_product(product_id=9900888, status="active", sku="ORDER-SKU-01", inv_qty=1)
        prod_new["updated_at"] = "2026-12-21T11:39:36+00:00"
        prod_old = _sample_source_product(product_id=9900888, status="active", sku="ORDER-SKU-01", inv_qty=0)
        prod_old["updated_at"] = "2026-12-21T11:39:31+00:00"

        created_obj = {
            "id": 555001,
            "handle": prod_new["handle"],
            "status": "active",
            "variants": [{"id": 99555, "sku": "ORDER-SKU-01", "inventory_item_id": 66555}],
            "images": prod_new["images"],
        }
        self.t_omni.client.rest.return_value = _mock_response(201, {"product": created_obj})
        res_new = self.engine.sync_product(prod_new, fetch_seo=False, target_filter="omniluxe")
        self.assertEqual(res_new["status"], "success")

        # Sekarang webhook lama (qty=0, timestamp lebih tua) tiba belakangan
        self.t_omni.client.get_product_by_id.return_value = created_obj
        self.t_omni.client.rest.reset_mock()
        self.t_omni.client.set_inventory_available.reset_mock()
        res_old = self.engine.sync_product(prod_old, fetch_seo=False, target_filter="omniluxe")
        self.assertEqual(res_old["status"], "skipped")
        self.assertEqual(res_old["targets"]["omniluxe"]["action"], "stale_skipped")
        self.t_omni.client.rest.assert_not_called()
        self.t_omni.client.set_inventory_available.assert_not_called()

    def test_inventory_set_422_auto_connects_and_retries(self):
        """Jika inventory_levels/set mengembalikan 422 (belum connected), wajib connect dulu lalu retry."""
        real_client = shopify_sync.ShopifyClient(store_name="dest-test", static_access_token="shpat_dummy", label="DEST-TEST")
        calls = []

        def fake_rest(method, path, **kwargs):
            calls.append((method, path, kwargs.get("json_body")))
            if path == "inventory_levels/set.json" and len([c for c in calls if c[1] == "inventory_levels/set.json"]) == 1:
                return _mock_response(422, {"errors": ["Inventory item is not stocked at location"]})
            return _mock_response(200, {"inventory_level": {"available": 1}})

        real_client.rest = fake_rest
        ok = real_client.set_inventory_available("555001", "770002", 1)
        self.assertTrue(ok)
        paths = [c[1] for c in calls]
        self.assertEqual(paths, ["inventory_levels/set.json", "inventory_levels/connect.json", "inventory_levels/set.json"])

    def test_failed_inventory_sync_returns_error_and_self_heals_on_next_webhook(self):
        """
        Jika set_inventory_available gagal, jangan pernah lapor success / simpan last_payload_sig,
        dan saat webhook berikutnya masuk sementara stok tujuan masih 0, wajib self-heal ke stok 1!
        """
        src_prod = _sample_source_product(product_id=9901111, status="active", sku="HEAL-SKU-01", inv_qty=1)
        created_obj = {
            "id": 700111,
            "handle": src_prod["handle"],
            "status": "active",
            "variants": [{
                "id": 99111,
                "sku": "HEAL-SKU-01",
                "price": src_prod["variants"][0]["price"],
                "compare_at_price": src_prod["variants"][0]["compare_at_price"],
                "inventory_item_id": 66111,
                "inventory_quantity": 0,
            }],
            "images": src_prod["images"],
        }
        self.t_one.client.rest.return_value = _mock_response(201, {"product": created_obj})
        self.t_one.client.set_inventory_available.return_value = False

        res1 = self.engine.sync_product(src_prod, fetch_seo=False, target_filter="oneluxe")
        self.assertEqual(res1["status"], "error")
        self.assertEqual(res1["targets"]["oneluxe"]["status"], "error")
        entry = shopify_sync.get_target_sync_entry("oneluxe", "9901111")
        self.assertEqual(entry["dest_product_id"], "700111")
        self.assertEqual(entry["last_payload_sig"], "")  # Tidak boleh terkunci sebagai unchanged!

        # Bahkan jika last_payload_sig sempat terisi namun stok tujuan masih 0 -> tetap wajib self-heal!
        entry["last_payload_sig"] = shopify_sync._compute_payload_signature(src_prod)
        shopify_sync.set_target_sync_entry("oneluxe", "9901111", entry)
        self.t_one.client.get_product_by_id.return_value = created_obj  # inventory_quantity masih 0!
        self.t_one.client.rest.return_value = _mock_response(200, {"product": created_obj})
        self.t_one.client.set_inventory_available.return_value = True

        res2 = self.engine.sync_product(src_prod, fetch_seo=False, target_filter="oneluxe")
        self.assertEqual(res2["status"], "success")
        self.assertEqual(res2["targets"]["oneluxe"]["action"], "updated")
        self.t_one.client.set_inventory_available.assert_called_with(66111, 770002, 1)

    def test_webhook_refreshes_live_source_inside_lock_preventing_stale_zero_stock(self):
        """
        Jika webhook products/update membawa payload lama (qty=0), handle_webhook wajib
        membaca state live terbaru dari IDWX (qty=1) di dalam lock agar tidak menimpa stok jadi 0.
        """
        stale_payload = _sample_source_product(product_id=9902222, status="active", sku="LIVE-SKU-01", inv_qty=0)
        live_product = _sample_source_product(product_id=9902222, status="active", sku="LIVE-SKU-01", inv_qty=1)
        self.src.get_product_by_id.return_value = live_product

        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            t.client.rest.return_value = _mock_response(201, {
                "product": {
                    "id": 890000 + idx,
                    "handle": live_product["handle"],
                    "status": "active",
                    "variants": [{"id": 98000 + idx, "sku": "LIVE-SKU-01", "inventory_item_id": 68000 + idx}],
                    "images": live_product["images"],
                }
            })

        res = self.engine.handle_webhook("products/update", stale_payload, webhook_id="wh-live-refresh-1")
        self.assertEqual(res["status"], "success")
        for idx, t in enumerate((self.t_omni, self.t_one, self.t_pre), 1):
            t.client.set_inventory_available.assert_called_once_with(68000 + idx, 770000 + idx, 1)

    def test_create_still_saves_mapping_and_sets_stock_if_category_publish_throws(self):
        """Jika GraphQL category/publish error setelah POST 201, mapping & stok tetap wajib berhasil diset."""
        src_prod = _sample_source_product(product_id=9903333, status="active", sku="CATERR-01", inv_qty=1)
        self.t_one.client.rest.return_value = _mock_response(201, {
            "product": {
                "id": 700333,
                "handle": src_prod["handle"],
                "status": "active",
                "variants": [{"id": 99333, "sku": "CATERR-01", "inventory_item_id": 66333}],
                "images": src_prod["images"],
            }
        })
        self.t_one.client.graphql.side_effect = RuntimeError("GraphQL timeout")

        res = self.engine.sync_product(src_prod, fetch_seo=False, target_filter="oneluxe")
        self.assertEqual(res["status"], "success")
        self.t_one.client.set_inventory_available.assert_called_once_with(66333, 770002, 1)
        entry = shopify_sync.get_target_sync_entry("oneluxe", "9903333")
        self.assertEqual(entry["dest_product_id"], "700333")

    def test_dest_handle_conflict_with_different_sku_uses_dash_1_and_preserves_on_update(self):
        """
        Jika handle dari IDWX (misal rolex-datejust-41mm-blue-dial-2025) sudah terpakai
        produk lama ber-SKU berbeda di toko tujuan, POST baru wajib pakai -1 (bukan -2026),
        dan update berikutnya tetap mempertahankan handle -1 tersebut.
        """
        src_prod = _sample_source_product(product_id=9904444, status="active", sku="NEW-SKU-999", inv_qty=1)
        other_dest_prod = {
            "id": 111000,
            "handle": "rolex-datejust-41mm-blue-dial-2025",
            "status": "draft",
            "variants": [{"id": 111001, "sku": "OLD-SKU-111"}],
        }

        def fake_find_handle(h):
            if h == "rolex-datejust-41mm-blue-dial-2025":
                return "111000"
            return None

        self.t_omni.client.find_product_by_sku.return_value = None
        self.t_omni.client.find_product_by_handle.side_effect = fake_find_handle
        self.t_omni.client.get_product_by_id.return_value = other_dest_prod

        created_dest = {
            "id": 777444,
            "handle": "rolex-datejust-41mm-blue-dial-2025-1",
            "status": "active",
            "variants": [{
                "id": 99444,
                "sku": "NEW-SKU-999",
                "price": src_prod["variants"][0]["price"],
                "compare_at_price": src_prod["variants"][0]["compare_at_price"],
                "inventory_item_id": 66444,
                "inventory_quantity": 1,
            }],
            "images": src_prod["images"],
        }
        self.t_omni.client.rest.return_value = _mock_response(201, {"product": created_dest})

        res_create = self.engine.sync_product(src_prod, fetch_seo=False, target_filter="omniluxe")
        self.assertEqual(res_create["status"], "success")
        sent_create_handle = self.t_omni.client.rest.call_args[1]["json_body"]["product"]["handle"]
        self.assertEqual(sent_create_handle, "rolex-datejust-41mm-blue-dial-2025-1")

        # Update harga berikutnya: harus tetap mempertahankan handle -2025-1!
        src_reprice = _sample_source_product(product_id=9904444, status="active", sku="NEW-SKU-999", price="145000000.00", inv_qty=1)
        self.t_omni.client.get_product_by_id.return_value = created_dest
        self.t_omni.client.rest.return_value = _mock_response(200, {"product": created_dest})

        res_upd = self.engine.sync_product(src_reprice, fetch_seo=False, target_filter="omniluxe")
        self.assertEqual(res_upd["status"], "success")
        sent_upd_handle = self.t_omni.client.rest.call_args[1]["json_body"]["product"]["handle"]
        self.assertEqual(sent_upd_handle, "rolex-datejust-41mm-blue-dial-2025-1")


if __name__ == "__main__":
    unittest.main()
