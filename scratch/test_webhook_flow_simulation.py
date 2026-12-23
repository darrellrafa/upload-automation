import sys
import os
import unittest
from unittest.mock import MagicMock, patch

for mod in ["flask", "requests", "bs4", "google", "google.oauth2", "google.oauth2.credentials", "googleapiclient", "googleapiclient.discovery"]:
    if mod not in sys.modules:
        m = MagicMock()
        if mod == "flask":
            app_inst = MagicMock()
            app_inst.route = lambda *args, **kwargs: (lambda f: f)
            m.Flask = MagicMock(return_value=app_inst)
            m.request = MagicMock()
            m.jsonify = lambda x: x
        sys.modules[mod] = m

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import flask_app
from flask_app import wa_webhook, ACTIVE_IDENTIFIED_WATCHES

class TestWebhookFlowSimulation(unittest.TestCase):
    def setUp(self):
        ACTIVE_IDENTIFIED_WATCHES.clear()
        flask_app.GREEN_API_WEBHOOK_TOKEN = "test_webhook_secret_token_32chars"
        flask_app.request.headers = {"Authorization": "Bearer test_webhook_secret_token_32chars"}
        flask_app.TARGET_GROUP_ID = "test-group@g.us, 120363000000000001@g.us"
        flask_app.EXCLUDED_IDENTIFICATION_TARGETS = ["120363000000000001@g.us", "120363000000000001"]
        flask_app.HISTORY_FOTO_STUDIO_TARGETS = ["120363000000000001@g.us"]
        flask_app.REPRICE_REPOST_TARGETS = []
        flask_app.SOLD_TAKEDOWN_HOLD_TARGETS = []
        flask_app.REPRICE_FEEDBACK_EXTRA_TARGETS = []

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.get_watch_photo_url")
    @patch("flask_app.get_blogger_service")
    @patch("flask_app.resolve_watch_spreadsheet_location")
    @patch("flask_app.find_active_watch_in_shopify")
    @patch("flask_app.identify_watch_with_gemini")
    def test_photo_identification_then_abaikan(self, mock_gemini, mock_shopify, mock_sheet, mock_blog, mock_photo, mock_kirim_wa):
        chat_id = "test-group@g.us"
        mock_blog.return_value = None
        mock_photo.return_value = "https://example.com/photo.jpg"

        mock_gemini.return_value = {
            "brand": "Vacheron Constantin",
            "model": "Historiques American 1921",
            "dial_color": "Silver",
            "reference": "82035",
            "search_query": "Vacheron Constantin Historiques American 1921",
            "_image_bytes": b"fake_raw_image_bytes_12345"
        }
        mock_shopify.return_value = {
            "title": "HISTORIQUES AMERICAN 1921 ROSEGOLD SILVER DIAL (2026)",
            "sku": "3012154",
            "numeric_price": 678000000.0,
            "formatted_price": "Rp 678,000,000",
            "product_node": {"id": "123", "title": "HISTORIQUES AMERICAN 1921"},
            "variant_node": {"sku": "3012154"}
        }
        mock_sheet.return_value = ("PHOTO STUDIO (Baris 2819)", "Nama : Said\nNo Hp : 081200000000\nBrand/Ref No: Omega ed white 321")

        # 1. Staff sends watch photo with bot tag + "identifikasi" keyword in group chat
        photo_payload = {
            "typeWebhook": "incomingMessageReceived",
            "instanceData": {
                "wid": "6281234567890@c.us"
            },
            "idMessage": "msg-001",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Dylan Baru"
            },
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "@6281234567890 identifikasi"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=photo_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        # Verify JSON serializability (anti 'bytes is not JSON serializable')
        import json
        json_output = json.dumps(res)
        self.assertNotIn("fake_raw_image_bytes", json_output)
        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("action"), "identify_watch")
        self.assertEqual(res.get("form_content"), "Nama : Said\nNo Hp : 081200000000\nBrand/Ref No: Omega ed white 321")

        # Verify active session stored
        self.assertIn(chat_id, ACTIVE_IDENTIFIED_WATCHES)
        self.assertEqual(ACTIVE_IDENTIFIED_WATCHES[chat_id]["sku"], "3012154")
        self.assertEqual(ACTIVE_IDENTIFIED_WATCHES[chat_id]["sheet_info"], "PHOTO STUDIO (Baris 2819)")

        # Verify WA message sent to chat_id
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("⌚ *IDENTIFIKASI JAM TANGAN IDWX*", last_wa_msg)
        self.assertIn("3012154", last_wa_msg)
        self.assertIn("📊 *Spreadsheet:* PHOTO STUDIO (Baris 2819)", last_wa_msg)
        self.assertIn("Nama : Said", last_wa_msg)
        self.assertIn("Brand/Ref No: Omega ed white 321", last_wa_msg)
        self.assertIn("• Ketik *batal* jika tidak ada tindakan", last_wa_msg)

        # 2. Staff replies "abaikan"
        abaikan_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-002",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Dylan Baru"
            },
            "messageData": {
                "typeMessage": "textMessage",
                "textMessageData": {
                    "textMessage": "abaikan"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=abaikan_payload)

        res_batal, code_batal = wa_webhook()
        self.assertEqual(code_batal, 200)
        self.assertEqual(res_batal.get("status"), "cancelled")

        # Session should now be empty
        self.assertNotIn(chat_id, ACTIVE_IDENTIFIED_WATCHES)

        # Verify WA message confirms cancellation
        last_wa_batal = mock_kirim_wa.call_args[0][1]
        self.assertIn("❌ *Identifikasi jam tangan dibatalkan.*", last_wa_batal)

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.get_watch_photo_url")
    @patch("flask_app.get_blogger_service")
    @patch("flask_app.resolve_watch_spreadsheet_location")
    @patch("flask_app.find_active_watch_in_shopify")
    @patch("flask_app.identify_watch_with_gemini")
    def test_photo_identification_slow_moving_with_owner(self, mock_gemini, mock_shopify, mock_sheet, mock_blog, mock_photo, mock_kirim_wa):
        chat_id = "test-group@g.us"
        mock_blog.return_value = None
        mock_photo.return_value = "https://example.com/photo.jpg"

        mock_gemini.return_value = {
            "brand": "Rolex",
            "model": "Datejust 28mm",
            "dial_color": "Silver Diamond",
            "search_query": "Rolex Datejust 28mm GW036128"
        }
        mock_shopify.return_value = {
            "title": "DATEJUST 28MM TWOTONE YELLOWGOLD SILVER DIAMOND STAR DIAL ROMAN ON IX (2018)",
            "sku": "GW036128",
            "numeric_price": 219800000.0,
            "formatted_price": "Rp 219,800,000",
            "product_node": {"id": "456", "title": "DATEJUST 28MM"},
            "variant_node": {"sku": "GW036128"}
        }
        mock_sheet.return_value = ("ALL STOCK (Baris 284)", "", "ES")

        photo_payload = {
            "typeWebhook": "incomingMessageReceived",
            "instanceData": {
                "wid": "6281234567890@c.us"
            },
            "idMessage": "msg-sm-001",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Dylan Baru"
            },
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "@6281234567890 identifikasi"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=photo_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("action"), "identify_watch")
        self.assertEqual(res.get("owner"), "ES")

        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("📊 *Spreadsheet:* ALL STOCK (Baris 284)\n*Owner:* ES\n", last_wa_msg)
        self.assertNotIn("Nama :", last_wa_msg)
        self.assertIn("• Ketik *sold* untuk menandai laku", last_wa_msg)

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.get_watch_photo_url")
    @patch("flask_app.update_slow_moving_status_sheet")
    @patch("flask_app.update_consignment_status_sheet")
    @patch("flask_app.update_shopify_takedown")
    @patch("flask_app.get_blogger_service")
    def test_quick_sold_reply_uses_active_identified_watch(self, mock_blog, mock_shop_td, mock_sheet_cs, mock_sheet_sm, mock_photo, mock_kirim_wa):
        chat_id = "test-group@g.us"
        ACTIVE_IDENTIFIED_WATCHES[chat_id] = {
            "sku": "3012154",
            "title": "HISTORIQUES AMERICAN 1921",
            "formatted_price": "Rp 678,000,000",
            "numeric_price": 678000000.0,
            "sheet_info": "ALL STOCK (Baris 313)",
            "timestamp": 9999999999
        }

        mock_shop_td.return_value = {"status": "success", "product_title": "HISTORIQUES AMERICAN 1921", "matched_sku": "3012154"}
        mock_blog.return_value = None
        mock_photo.return_value = "https://example.com/photo.jpg"
        mock_sheet_cs.return_value = {"status": "not_found"}
        mock_sheet_sm.return_value = {"status": "success", "row": 313, "tab_name": "ALL STOCK"}

        # Staff replies simply "sold"
        sold_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-003",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Dylan Baru"
            },
            "messageData": {
                "typeMessage": "textMessage",
                "textMessageData": {
                    "textMessage": "sold"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=sold_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("command"), "SOLD")
        self.assertEqual(res.get("sku"), "3012154")
        self.assertNotIn(chat_id, ACTIVE_IDENTIFIED_WATCHES)

    @patch("flask_app.identify_watch_with_gemini")
    def test_excluded_group_skips_identification(self, mock_gemini):
        chat_id = "120363000000000001@g.us"
        photo_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-004",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Staff Studio"
            },
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "identifikasi"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=photo_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "ignored")
        self.assertEqual(res.get("reason"), "Excluded chat/group for watch identification")
        mock_gemini.assert_not_called()

    @patch("requests.post")
    @patch("flask_app.identify_watch_with_gemini")
    def test_excluded_group_still_processes_photo_studio_draft(self, mock_gemini, mock_post):
        chat_id = "120363000000000001@g.us"
        mock_post_res = MagicMock()
        mock_post_res.status_code = 200
        mock_post_res.json.return_value = {"status": "success", "row": 150}
        mock_post.return_value = mock_post_res

        photo_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-studio-001",
            "senderData": {
                "chatId": chat_id,
                "senderName": "DUALTIME | BANG TOMMY"
            },
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/studio_watch.jpg",
                    "caption": "Lange 1 Time Zone, Aug 2008 / 172521 / Franky"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=photo_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        # Verify JSON serializability (anti 'bytes is not JSON serializable')
        import json
        json_output = json.dumps(res)
        self.assertNotIn("fake_raw_image_bytes", json_output)
        self.assertEqual(res.get("status"), "success")
        self.assertIn("sheets_response", res)
        # Pastikan Gemini Vision TIDAK dipanggil karena bukan perintah identifikasi
        mock_gemini.assert_not_called()
        # Pastikan request dikirim ke Apps Script History Foto Studio
        mock_post.assert_called_once()
        sent_payload = mock_post.call_args[1].get("json")
        self.assertEqual(sent_payload.get("action"), "insert_draft")
        self.assertEqual(sent_payload.get("serial_number"), "172521")
        self.assertEqual(sent_payload.get("name_in_creative"), "Lange 1 Time Zone, Aug 2008 / 172521 / Franky")

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.get_blogger_service")
    @patch("flask_app.resolve_watch_spreadsheet_location")
    @patch("flask_app.find_active_watch_in_shopify")
    @patch("flask_app.identify_watch_with_gemini")
    def test_photo_identification_with_bali_caption(self, mock_gemini, mock_shopify, mock_sheet, mock_blog, mock_kirim_wa):
        chat_id = "test-group@g.us"
        mock_blog.return_value = None
        mock_sheet.return_value = "PHOTO OWNER (Baris 52)"

        mock_gemini.return_value = {
            "brand": "Rolex",
            "model": "Yacht-Master II 44mm Twotone Rosegold",
            "search_query": "Rolex Yacht-Master II"
        }
        mock_shopify.return_value = {
            "title": "YACHT-MASTER II 44MM TWOTONE ROSEGOLD (2018)",
            "sku": "CPO-280826-03",
            "numeric_price": 359000000.0,
            "formatted_price": "Rp 359,000,000",
            "location": "Ready in Bali",
            "product_node": {"id": "101", "title": "YACHT-MASTER II"},
            "variant_node": {"sku": "CPO-280826-03"}
        }

        # Staff mengirim foto dengan tag bot + caption "identifikasi ready in bali" di group chat
        photo_payload = {
            "typeWebhook": "incomingMessageReceived",
            "instanceData": {
                "wid": "6281234567890@c.us"
            },
            "idMessage": "msg-bali-01",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Staff Bali"
            },
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/bali_ym.jpg",
                    "caption": "@6281234567890 identifikasi ready in bali"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=photo_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        # Verify JSON serializability (anti 'bytes is not JSON serializable')
        import json
        json_output = json.dumps(res)
        self.assertNotIn("fake_raw_image_bytes", json_output)
        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("action"), "identify_watch")

        # find_active_watch_in_shopify harus dipanggil dengan user_caption="ready in bali"
        mock_shopify.assert_called_with(mock_gemini.return_value, user_caption="identifikasi ready in bali")

        # Pesan WA yang dikirimkan harus memuat status "Ready in Bali"
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("📦 *Status:* AKTIF (Ready in Bali)", last_wa_msg)
        self.assertIn("CPO-280826-03", last_wa_msg)
        self.assertIn("Rp 359,000,000", last_wa_msg)

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.update_blogger_repost")
    @patch("flask_app.find_blogger_post_by_code")
    @patch("flask_app.get_blogger_service")
    def test_repost_command_flow_success(self, mock_blog_service, mock_find_post, mock_update_repost, mock_kirim_wa):
        chat_id = "test-group@g.us"
        mock_blog_service.return_value = MagicMock()
        mock_post = {
            "id": "post-3012154",
            "title": "VACHERON CONSTANTIN HISTORIQUES AMERICAN 1921",
            "labels": ["FEATURED"],
            "published": "2026-11-01T10:00:00Z"
        }
        mock_find_post.return_value = mock_post
        mock_update_repost.return_value = {
            "status": "success",
            "post_title": "VACHERON CONSTANTIN HISTORIQUES AMERICAN 1921",
            "publish_date": "20/11/26 12:30 WIB"
        }

        repost_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-repost-001",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Dylan Baru"
            },
            "messageData": {
                "typeMessage": "textMessage",
                "textMessageData": {
                    "textMessage": "Repost 3012154"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=repost_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        # Verify JSON serializability (anti 'bytes is not JSON serializable')
        import json
        json_output = json.dumps(res)
        self.assertNotIn("fake_raw_image_bytes", json_output)
        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("command"), "REPOST")
        self.assertEqual(res.get("sku"), "3012154")
        self.assertIn("spreadsheet_slow_moving", res)
        self.assertEqual(res["spreadsheet_slow_moving"]["status"], "skipped")

        # Verify WA message
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("🔁 *LAPORAN REPOST IDWX*", last_wa_msg)
        self.assertIn("3012154", last_wa_msg)
        self.assertIn("Dylan Baru", last_wa_msg)
        self.assertIn("Spreadsheet (Slow Moving):* Dilewati", last_wa_msg)

    @patch("flask_app.identify_watch_with_gemini")
    def test_forwarded_photo_without_identifikasi_keyword_is_ignored(self, mock_gemini):
        chat_id = "test-group@g.us"
        # Forwarded photo atau foto kiriman staff tanpa kata kunci 'identifikasi'
        photo_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-fwd-01",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Dylan Baru"
            },
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "ready in bali"  # Tidak memuat kata 'identifikasi'
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=photo_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "ignored")
        # Pastikan Gemini Vision TIDAK dipanggil karena tidak ada kata 'identifikasi'
        mock_gemini.assert_not_called()

    @patch("flask_app.kirim_balasan_wa")
    def test_auto_cancel_timer_feedback_after_timeout(self, mock_kirim_wa):
        chat_id = "test-group@g.us"
        import time
        ts = time.time()
        session_data = {
            "sku": "5P87D725-1",
            "title": "DAYTONA STEEL BLACK DIAL CERAMIC BEZEL (2017)",
            "formatted_price": "Rp 430,000,000",
            "numeric_price": 430000000.0,
            "sheet_info": "PHOTO STUDIO (Baris 2856)",
            "timestamp": ts
        }
        # Simpan sesi
        ACTIVE_IDENTIFIED_WATCHES[chat_id] = session_data
        self.assertIn(chat_id, ACTIVE_IDENTIFIED_WATCHES)

        # Trigger auto cancel dengan wait_seconds=0.01 detik
        flask_app.schedule_session_auto_cancel(chat_id, ts, wait_seconds=0.01)
        import time
        time.sleep(0.05)

        # Sesi harus sudah terhapus otomatis
        self.assertNotIn(chat_id, ACTIVE_IDENTIFIED_WATCHES)
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("⏱️ *SESI IDENTIFIKASI HABIS (2 MENIT)*", last_wa_msg)
        self.assertIn("DAYTONA STEEL BLACK DIAL CERAMIC BEZEL (2017)", last_wa_msg)
        self.assertIn("5P87D725-1", last_wa_msg)

    @patch("flask_app.kirim_balasan_wa")
    def test_expired_session_response_on_batal(self, mock_kirim_wa):
        chat_id = "test-group@g.us"
        import time
        old_ts = time.time() - 200  # 200 detik lalu (> 120s)
        # Langsung simpan sesi lama ke store
        store = flask_app.load_session_store_from_disk()
        store["active"][chat_id] = {
            "sku": "5P87D725-1",
            "title": "DAYTONA STEEL BLACK DIAL CERAMIC BEZEL (2017)",
            "timestamp": old_ts
        }
        flask_app.save_session_store_to_disk(store)

        batal_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-batal-expired",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "batal"}}
        }
        flask_app.request.get_json = MagicMock(return_value=batal_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "cancelled")
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("⏱️ *SESI IDENTIFIKASI SUDAH KEDALUWARSA (2 MENIT)*", last_wa_msg)
        self.assertIn("DAYTONA STEEL BLACK DIAL CERAMIC BEZEL (2017)", last_wa_msg)

    @patch("flask_app.kirim_balasan_wa")
    def test_expired_session_response_on_bare_action(self, mock_kirim_wa):
        chat_id = "test-group@g.us"
        import time
        old_ts = time.time() - 200  # 200 detik lalu (> 120s)
        store = flask_app.load_session_store_from_disk()
        store["active"][chat_id] = {
            "sku": "5P87D725-1",
            "title": "DAYTONA STEEL BLACK DIAL CERAMIC BEZEL (2017)",
            "timestamp": old_ts
        }
        flask_app.save_session_store_to_disk(store)

        sold_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-sold-expired",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "sold"}}
        }
        flask_app.request.get_json = MagicMock(return_value=sold_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "expired")
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("⏱️ *SESI IDENTIFIKASI KEDALUWARSA (2 MENIT)*", last_wa_msg)
        self.assertIn("DAYTONA STEEL BLACK DIAL CERAMIC BEZEL (2017)", last_wa_msg)

    @patch("flask_app.kirim_balasan_wa")
    def test_bare_action_without_any_session_returns_guidance(self, mock_kirim_wa):
        chat_id = "test-group@g.us"
        flask_app.clear_session_store()

        sold_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-sold-no-sess",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "sold"}}
        }
        flask_app.request.get_json = MagicMock(return_value=sold_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "ignored")
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("ℹ️ *Tidak ada sesi identifikasi jam tangan yang aktif.*", last_wa_msg)
        self.assertIn("sold [SKU]", last_wa_msg)

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.update_shopify_takedown")
    @patch("flask_app.get_blogger_service")
    @patch("flask_app.find_blogger_post_by_code")
    @patch("flask_app.delete_blogger_post")
    @patch("flask_app.update_consignment_status_sheet")
    def test_sold_takedown_without_blogspot_labels_falls_back_to_photo_studio(
        self, mock_sheet_status, mock_del_blog, mock_find_post, mock_get_blog, mock_shop_td, mock_kirim_wa
    ):
        chat_id = "test-group@g.us"
        sku = "09R8215"
        mock_shop_td.return_value = {"status": "success", "product_title": "TUDOR PELAGOS LHD TITANIUM BLACK", "matched_sku": sku}
        mock_get_blog.return_value = MagicMock()
        # Postingan di Blogspot ada, TAPI TIDAK punya label CONSIGNMENT_PS atau CONSIGNMENT_PO
        mock_find_post.return_value = {
            "id": "post-09r",
            "title": "[FOR SALE] TUDOR PELAGOS LHD TITANIUM BLACK (2026)",
            "labels": ["TUDOR", "FOR SALE", "WATCHES"],
            "published": "2026-07-23T10:00:00Z",
            "content": "Price: Rp 85,000,000Code: 09R8215 (Victor T)"
        }
        mock_del_blog.return_value = {"status": "success", "post_title": "[FOR SALE] TUDOR PELAGOS LHD TITANIUM BLACK (2026)"}
        mock_sheet_status.return_value = {"status": "success", "row": 2515, "tab_name": "PHOTO STUDIO"}

        sold_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-sold-09r",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": f"sold {sku}"}}
        }
        flask_app.request.get_json = MagicMock(return_value=sold_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("command"), "SOLD")
        self.assertEqual(res.get("sku"), sku)
        # Verifikasi bahwa spreadsheet tetap diupdate via Smart Fallback ke PHOTO STUDIO
        self.assertEqual(res["spreadsheet_consignment_ps"]["status"], "success")
        self.assertEqual(res["spreadsheet_consignment_ps"]["row"], 2515)

        # Verifikasi teks pesan WhatsApp
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("✅ *Spreadsheet (Consignment PS):*", last_wa_msg)
        self.assertIn("Baris 2515, Tab PHOTO STUDIO", last_wa_msg)
        self.assertNotIn("Spreadsheet:* Dilewati", last_wa_msg)

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.update_consignment_sheet")
    @patch("flask_app.update_blogger_reprice")
    @patch("flask_app.update_shopify_reprice")
    @patch("flask_app.get_blogger_service")
    @patch("flask_app.find_blogger_post_by_code")
    def test_reprice_with_explicit_sku_without_active_session(
        self, mock_find_post, mock_get_blog, mock_shop_price, mock_blog_price, mock_sheet_reprice, mock_kirim_wa
    ):
        chat_id = "test-group@g.us"
        ACTIVE_IDENTIFIED_WATCHES.clear()

        mock_get_blog.return_value = MagicMock()
        mock_find_post.return_value = {
            "id": "post-reprice-584",
            "title": "[FOR SALE] PATEK PHILIPPE NAUTILUS (2020)",
            "labels": ["CONSIGNMENT_PS"],
            "content": "Price: Rp 2,200,000,000Code: 5846254/4664620"
        }
        mock_shop_price.return_value = {"status": "success", "title": "PATEK PHILIPPE NAUTILUS (2020)"}
        mock_blog_price.return_value = {"status": "success"}
        mock_sheet_reprice.return_value = {"status": "success", "row": 1500, "tab_name": "PHOTO STUDIO"}

        # User mengirim perintah langsung dengan SKU (tanpa sesi aktif, baris baru antar SKU dan harga)
        reprice_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-reprice-direct",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {
                "typeMessage": "textMessage",
                "textMessageData": {
                    "textMessage": "reprice 5846254/4664620\n2,068,000,000"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=reprice_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("command"), "REPRICE")
        self.assertEqual(res.get("sku"), "5846254/4664620")
        self.assertEqual(res.get("numeric_price"), 2068000000.0)
        self.assertEqual(res.get("formatted_price"), "Rp 2,068,000,000")

        # Pastikan tidak ada balasan pesan "Tidak ada sesi identifikasi jam tangan yang aktif"
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertNotIn("Tidak ada sesi identifikasi", last_wa_msg)
        self.assertIn("LAPORAN REPRICE", last_wa_msg)
        self.assertIn("5846254/4664620", last_wa_msg)

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.update_shopify_takedown")
    @patch("flask_app.get_blogger_service")
    @patch("flask_app.find_blogger_post_by_code")
    @patch("flask_app.update_consignment_status_sheet")
    def test_transition_from_on_hold_to_sold_for_cpo_product(
        self, mock_sheet_status, mock_find_post, mock_get_blog, mock_shop_td, mock_kirim_wa
    ):
        chat_id = "test-group@g.us"
        sku = "CPO-091126-01"
        ACTIVE_IDENTIFIED_WATCHES.clear()

        # Blogspot post sudah di-trash sebelumnya saat on hold (sehingga find_post mengembalikan None)
        mock_get_blog.return_value = MagicMock()
        mock_find_post.return_value = None

        mock_shop_td.return_value = {
            "status": "success",
            "product_title": "PANTHÈRE S SILVER DIAL (2025)",
            "matched_sku": sku,
            "product_node": {
                "title": "PANTHÈRE S SILVER DIAL (2025)",
                "descriptionHtml": (
                    "CARTIER PANTHÈRE S SILVER DIAL<br>"
                    "Ref. WSPN0006<br>"
                    "Size 23mm x 30mm, Quartz Movement<br>"
                    "Box & Paper<br>"
                    "Warranty Until 2033<br>"
                    "Very Mint Condition"
                )
            }
        }
        mock_sheet_status.return_value = {
            "status": "success",
            "row": 1662,
            "tab_name": "PHOTO OWNER"
        }

        sold_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-sold-cpo-transition",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {
                "typeMessage": "textMessage",
                "textMessageData": {"textMessage": f"sold {sku}"}
            }
        }
        flask_app.request.get_json = MagicMock(return_value=sold_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("command"), "SOLD")
        self.assertEqual(res.get("sku"), sku)
        self.assertEqual(res["spreadsheet_consignment_po"]["status"], "success")
        self.assertEqual(res["spreadsheet_consignment_po"]["row"], 1662)

        # Verifikasi teks pesan WhatsApp
        mock_kirim_wa.assert_called()
        last_wa_msg = mock_kirim_wa.call_args[0][1]
        self.assertIn("🏷️ *LAPORAN SOLD IDWX*", last_wa_msg)
        self.assertIn("CPO-091126-01", last_wa_msg)
        self.assertIn("✅ *Shopify:* PANTHÈRE S SILVER DIAL (2025)", last_wa_msg)
        self.assertIn("✅ *Blogspot:* Sudah di Sampah (Trash) sebelumnya", last_wa_msg)
        self.assertIn("✅ *Spreadsheet (Consignment PO):* Status diubah ke *Sold* (Baris 1662, Tab PHOTO OWNER)", last_wa_msg)
        self.assertNotIn("Spreadsheet:* Dilewati", last_wa_msg)
        self.assertIn("CARTIER PANTHÈRE S SILVER DIAL", last_wa_msg)
        self.assertIn("Ref. WSPN0006", last_wa_msg)

    @patch("requests.post")
    def test_bot_takedown_report_never_enters_photo_studio(self, mock_post):
        chat_id = "test-group@g.us"
        takedown_report_caption = (
            "🗑️ *LAPORAN TAKEDOWN IDWX*\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🔢 *Kode / SKU:* 079\n"
            "👤 *Diupdate oleh:* Dylan Baru\n\n"
            "✅ *Shopify:* V32 BLUE TIFFANY (2026)\n"
            "   • Status: *DRAFT*\n"
            "   • Stock: *0*\n"
            "✅ *Blogspot:* Dipindahkan ke Sampah (Trash)\n"
            "   • Judul: [FOR SALE] FRANCK MULLER V32 BLUE TIFFANY (2026)\n"
            "   • Publish Date: 11 May 2026\n"
            "✅ *Spreadsheet (Consignment PS):* Status diubah ke *Takedown* (Baris 2262, Tab PHOTO STUDIO)\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "FRANCK MULLER V32 BLUE TIFFANY\n"
            "Ref. V32 SC AT FO AC13\n"
            "Size 32mm, Automatic Movement\n"
            "Box & Paper\n"
            "Warranty Until April 2028\n"
            "Never Been Worn Condition\n"
            "Price: Rp 88,000,000\n"
            "Code: 079"
        )
        photo_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-takedown-report-001",
            "senderData": {
                "chatId": chat_id,
                "senderName": "Dylan Baru"
            },
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/franck_muller.jpg",
                    "caption": takedown_report_caption
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=photo_payload)

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "ignored")
        self.assertEqual(res.get("reason"), "Bot report or notification ignored")
        # Pastikan Apps Script History Foto Studio TIDAK PERNAH dipanggil!
        mock_post.assert_not_called()

    def test_is_valid_foto_studio_caption_validation(self):
        # Valid creative captions
        self.assertTrue(flask_app.is_valid_foto_studio_caption(
            "Lange 1 Time Zone, Aug 2008 / 172521 / Franky", "https://example.com/img.jpg"
        ))
        self.assertTrue(flask_app.is_valid_foto_studio_caption(
            "ROLEX DATEJUST 41 / 126333 / STAFF", "https://example.com/img.jpg"
        ))
        self.assertTrue(flask_app.is_valid_foto_studio_caption(
            "TAG HEUER CARRERA / CALIBRE 16", "https://example.com/img.jpg"
        ))

        # Invalid: Bot reports (Takedown, Sold, Reprice, Repost, Identifikasi)
        takedown_text = (
            "🗑️ *LAPORAN TAKEDOWN IDWX*\n━━━━━━━━━━━━━━━━━━\n🔢 *Kode / SKU:* 079\n👤 *Diupdate oleh:* Dylan Baru"
        )
        self.assertFalse(flask_app.is_valid_foto_studio_caption(takedown_text, "https://example.com/img.jpg"))

        sold_text = (
            "🏷️ *LAPORAN SOLD IDWX*\n━━━━━━━━━━━━━━━━━━\n🔢 *Kode / SKU:* 09R8215\n👤 *Diupdate oleh:* Dylan Baru"
        )
        self.assertFalse(flask_app.is_valid_foto_studio_caption(sold_text, "https://example.com/img.jpg"))

        identifikasi_text = (
            "⌚ *IDENTIFIKASI JAM TANGAN IDWX*\n━━━━━━━━━━━━━━━━━━\n📌 *Merek & Seri:* DATEJUST\n🔢 *Kode / SKU:* CPO-01"
        )
        self.assertFalse(flask_app.is_valid_foto_studio_caption(identifikasi_text, "https://example.com/img.jpg"))

        # Invalid: Multiline title before slash
        multiline_title = "Rolex Submariner\nYear 2020 / 123456 / John"
        self.assertFalse(flask_app.is_valid_foto_studio_caption(multiline_title, "https://example.com/img.jpg"))

        # Invalid: No image URL
        self.assertFalse(flask_app.is_valid_foto_studio_caption("Rolex Submariner / 123456", None))
        self.assertFalse(flask_app.is_valid_foto_studio_caption("Rolex Submariner / 123456", ""))

        # Invalid: Meeting / Chat messages
        self.assertFalse(flask_app.is_valid_foto_studio_caption("Meeting jam 2 / Zoom link", "https://example.com/img.jpg"))

    def test_register_sent_message_id_deduplication(self):
        test_id = "msg-unique-test-999"
        flask_app.register_sent_message_id(test_id)
        self.assertIn(test_id, flask_app.PROCESSED_MESSAGE_IDS)

        payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": test_id,
            "senderData": {"chatId": "test-group@g.us", "senderName": "Dylan Baru"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "sold 123"}}
        }
        flask_app.request.get_json = MagicMock(return_value=payload)
        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "ignored")
        self.assertEqual(res.get("reason"), "Duplicate message ID")

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.identify_watch_with_gemini")
    def test_group_chat_identification_ignored_without_bot_tag(self, mock_gemini, mock_kirim_wa):
        """Di group chat (@g.us), foto + 'identifikasi' tanpa tag kontak bot harus diabaikan."""
        chat_id = "test-group@g.us"

        # 1. Tanpa tag sama sekali
        payload_no_tag = {
            "typeWebhook": "incomingMessageReceived",
            "instanceData": {"wid": "6281234567890@c.us"},
            "idMessage": "msg-notag-001",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "identifikasi"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=payload_no_tag)
        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "ignored")
        self.assertEqual(res.get("reason"), "Bot must be tagged/mentioned for identification in group chat")
        mock_gemini.assert_not_called()
        mock_kirim_wa.assert_not_called()

        # 2. Men-tag orang lain (bukan nomor bot)
        payload_other_tag = {
            "typeWebhook": "incomingMessageReceived",
            "instanceData": {"wid": "6281234567890@c.us"},
            "idMessage": "msg-notag-002",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "@6289999999999 identifikasi"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=payload_other_tag)
        res2, code2 = wa_webhook()
        self.assertEqual(code2, 200)
        self.assertEqual(res2.get("status"), "ignored")
        self.assertEqual(res2.get("reason"), "Bot must be tagged/mentioned for identification in group chat")
        mock_gemini.assert_not_called()

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.get_blogger_service", return_value=None)
    @patch("flask_app.resolve_watch_spreadsheet_location", return_value=("ALL STOCK (Baris 10)", "", "OwnerA", ""))
    @patch("flask_app.find_active_watch_in_shopify")
    @patch("flask_app.identify_watch_with_gemini")
    def test_group_chat_identification_succeeds_with_mentioned_jid_and_lid(self, mock_gemini, mock_shopify, mock_sheet, mock_blog, mock_kirim_wa):
        """Di group chat (@g.us), tag bot via mentionedJid / LID harus berhasil memicu identifikasi."""
        chat_id = "test-group@g.us"
        mock_gemini.return_value = {"brand": "IWC", "model": "Pilot Mark XX"}
        mock_shopify.return_value = {
            "title": "PILOT MARK XX BLUE DIAL (2023)",
            "sku": "7027823",
            "numeric_price": 55800000.0,
            "formatted_price": "Rp 55,800,000",
            "product_node": {"id": "10", "title": "PILOT MARK XX BLUE DIAL (2023)"},
            "variant_node": {"sku": "7027823"}
        }

        payload_lid = {
            "typeWebhook": "incomingMessageReceived",
            "instanceData": {"wid": "6281234567890@c.us", "lid": "215847382910456@lid"},
            "idMessage": "msg-lid-001",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "@215847382910456 identifikasi",
                    "contextInfo": {
                        "mentionedJid": ["215847382910456@lid"]
                    }
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=payload_lid)
        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("action"), "identify_watch")
        mock_gemini.assert_called_once()

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.get_blogger_service", return_value=None)
    @patch("flask_app.resolve_watch_spreadsheet_location", return_value=("ALL STOCK (Baris 11)", "", "OwnerB", ""))
    @patch("flask_app.find_active_watch_in_shopify")
    @patch("flask_app.identify_watch_with_gemini")
    def test_private_chat_identification_succeeds_without_bot_tag(self, mock_gemini, mock_shopify, mock_sheet, mock_blog, mock_kirim_wa):
        """Di private chat (@c.us), identifikasi tetap berjalan langsung tanpa perlu tag kontak bot."""
        chat_id = "628555123456@c.us"
        mock_gemini.return_value = {"brand": "Rolex", "model": "Air King"}
        mock_shopify.return_value = {
            "title": "AIR KING (2025)",
            "sku": "CPO-231026-02",
            "numeric_price": 135000000.0,
            "formatted_price": "Rp 135,000,000",
            "product_node": {"id": "11", "title": "AIR KING (2025)"},
            "variant_node": {"sku": "CPO-231026-02"}
        }

        payload_pc = {
            "typeWebhook": "incomingMessageReceived",
            "instanceData": {"wid": "6281234567890@c.us"},
            "idMessage": "msg-pc-001",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "identifikasi"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=payload_pc)
        with patch.object(flask_app, "TARGET_GROUP_ID", "test-group@g.us, 628555123456@c.us"):
            res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("action"), "identify_watch")
        mock_gemini.assert_called_once()

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.identify_watch_with_gemini")
    def test_group_chat_photo_bare_action_requires_bot_tag(self, mock_gemini, mock_kirim_wa):
        """Di group chat (@g.us), foto + caption 'sold' tanpa SKU dan tanpa tag bot tidak memicu identifikasi AI."""
        chat_id = "test-group@g.us"
        payload_untagged_action = {
            "typeWebhook": "incomingMessageReceived",
            "instanceData": {"wid": "6281234567890@c.us"},
            "idMessage": "msg-act-notag-001",
            "senderData": {"chatId": chat_id, "senderName": "Dylan Baru"},
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/watch.jpg",
                    "caption": "sold"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=payload_untagged_action)
        res, code = wa_webhook()
        self.assertEqual(code, 200)
        mock_gemini.assert_not_called()

    @patch("requests.post")
    def test_history_foto_studio_only_accepts_configured_group_id(self, mock_post):
        """Input GS History Foto Studio hanya boleh diproses dari grup yang terdaftar di HISTORY_FOTO_STUDIO_GROUP_ID."""
        # Verifikasi helper langsung
        self.assertTrue(flask_app.is_chat_allowed_for_history_foto_studio("120363000000000001@g.us"))
        self.assertFalse(flask_app.is_chat_allowed_for_history_foto_studio("120363000000000002@g.us"))
        self.assertFalse(flask_app.is_chat_allowed_for_history_foto_studio("120363000000000003@g.us"))
        self.assertFalse(flask_app.is_chat_allowed_for_history_foto_studio("120363000000000001@c.us"))

        # Kirim foto dengan caption berslash dari grup lain yang ada di TARGET_GROUP_ID -> HARUS DITOLAK
        other_group_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-other-grp-studio-001",
            "senderData": {
                "chatId": "120363000000000002@g.us",
                "senderName": "DUALTIME | KOH RONY"
            },
            "messageData": {
                "typeMessage": "imageMessage",
                "fileMessageData": {
                    "downloadUrl": "https://example.com/other_watch.jpg",
                    "caption": "In Oneluxe from Pak Ferdinan / Bu Maya ( beli sementara )"
                }
            }
        }
        flask_app.request.get_json = MagicMock(return_value=other_group_payload)
        with patch.object(flask_app, "TARGET_GROUP_ID", "120363000000000001@g.us, 120363000000000002@g.us"):
            res, code = wa_webhook()

        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "ignored")
        self.assertEqual(res.get("reason"), "Chat/group not allowed for History Foto Studio input")
        mock_post.assert_not_called()

    def test_webhook_authorization_token_and_fail_closed_whitelist(self):
        """CRIT-01: Memverifikasi autentikasi header Authorization Green API & fail-closed TARGET_GROUP_ID."""
        # 1. Helper validation
        self.assertTrue(flask_app.is_valid_green_api_webhook_auth("Bearer test_webhook_secret_token_32chars"))
        self.assertTrue(flask_app.is_valid_green_api_webhook_auth("bearer test_webhook_secret_token_32chars"))
        self.assertTrue(flask_app.is_valid_green_api_webhook_auth("test_webhook_secret_token_32chars"))
        self.assertFalse(flask_app.is_valid_green_api_webhook_auth("Basic test_webhook_secret_token_32chars"))
        self.assertFalse(flask_app.is_valid_green_api_webhook_auth("Bearer wrong_token"))
        self.assertFalse(flask_app.is_valid_green_api_webhook_auth(""))

        sample_payload = {
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-auth-check-001",
            "senderData": {"chatId": "test-group@g.us", "senderName": "Dylan Baru"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "sold 123"}}
        }
        flask_app.request.get_json = MagicMock(return_value=sample_payload)

        # 2. Request tanpa Authorization header -> HTTP 401
        flask_app.request.headers = {}
        res, code = wa_webhook()
        self.assertEqual(code, 401)
        self.assertEqual(res.get("status"), "unauthorized")

        # 3. Request dengan token salah -> HTTP 401
        flask_app.request.headers = {"Authorization": "Bearer invalid_secret"}
        res2, code2 = wa_webhook()
        self.assertEqual(code2, 401)
        self.assertEqual(res2.get("status"), "unauthorized")

        # 4. GREEN_API_WEBHOOK_TOKEN kosong di env -> fail-closed HTTP 401
        flask_app.request.headers = {"Authorization": "Bearer test_webhook_secret_token_32chars"}
        with patch.object(flask_app, "GREEN_API_WEBHOOK_TOKEN", ""):
            res3, code3 = wa_webhook()
            self.assertEqual(code3, 401)
            self.assertEqual(res3.get("status"), "unauthorized")

        # 5. TARGET_GROUP_ID kosong -> fail-closed (ignored, tidak lolos semua chat)
        with patch.object(flask_app, "TARGET_GROUP_ID", ""):
            res4, code4 = wa_webhook()
            self.assertEqual(code4, 200)
            self.assertEqual(res4.get("status"), "ignored")
            self.assertEqual(res4.get("reason"), "Not target group/chat")

    @patch("flask_app.download_all_images_from_blogspot")
    def test_high01_api_download_photos_requires_auth_and_sanitizes_response(self, mock_dl):
        """HIGH-01: /api/download_photos wajib token dan tidak boleh membocorkan output_dir/post mentah."""
        mock_dl.return_value = {
            "status": "success",
            "sku": "2034349",
            "post_title": "[FOR SALE] ROLEX DATEJUST",
            "publish_date": "1 Dec 2026",
            "total_images": 2,
            "total_downloaded": 2,
            "image_urls": ["https://blogger.googleusercontent.com/img/1.jpg"],
            "downloaded_files": ["/home/server/downloaded_images/2034349/2034349_1.jpg"],
            "output_dir": "/home/server/downloaded_images/2034349",
            "post": {"id": "raw-internal-id", "content": "<p>secret html</p>"}
        }
        flask_app.request.args = {"sku": "2034349"}

        # 1. Tanpa header auth -> HTTP 401
        flask_app.request.headers = {}
        res_unauth, code_unauth = flask_app.api_download_photos()
        self.assertEqual(code_unauth, 401)
        self.assertEqual(res_unauth.get("status"), "unauthorized")
        mock_dl.assert_not_called()

        # 2. Dengan header X-API-Key valid -> HTTP 200 dan field sensitif terhapus
        flask_app.request.headers = {"X-API-Key": "test_webhook_secret_token_32chars"}
        res_ok, code_ok = flask_app.api_download_photos()
        self.assertEqual(code_ok, 200)
        self.assertEqual(res_ok.get("status"), "success")
        self.assertEqual(res_ok.get("sku"), "2034349")
        self.assertNotIn("output_dir", res_ok)
        self.assertNotIn("downloaded_files", res_ok)
        self.assertNotIn("post", res_ok)

    def test_high02_ssrf_url_validation_and_size_limit(self):
        """HIGH-02: Validasi domain allowlist, blokir SSRF/IP privat, redirect jahat, & batas ukuran unduhan."""
        # URL berbahaya harus ditolak
        unsafe_urls = [
            "http://169.254.169.254/latest/meta-data/",
            "http://127.0.0.1:5000/admin",
            "http://localhost/secret",
            "http://10.0.0.5/internal.jpg",
            "file:///etc/passwd",
            "https://evil.com/googleusercontent.com/fake.jpg",
            "https://user:pass@cdn.shopify.com/watch.jpg",
            ""
        ]
        for u in unsafe_urls:
            self.assertFalse(flask_app.is_safe_media_url(u), f"URL tidak aman harus ditolak: {u}")

        # URL CDN media terpercaya harus diterima (mock DNS ke IP publik agar konsisten di offline sandbox)
        safe_urls = [
            "https://do-media-7107.fra1.digitaloceanspaces.com/710700000000/watch.jpg",
            "https://sw-media.storage.greenapi.net/9901742665/watch.jpg",
            "https://sw-media.storage.yandexcloud.net/bucket/watch.jpg",
            "https://cdn.shopify.com/s/files/1/watch.jpg",
            "https://blogger.googleusercontent.com/img/b/watch.jpg"
        ]
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            for u in safe_urls:
                self.assertTrue(flask_app.is_safe_media_url(u), f"URL CDN resmi harus diterima: {u}")

            # DNS rebinding ke IP privat (127.0.0.1) harus ditolak
            with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 0))]):
                self.assertFalse(flask_app.is_safe_media_url("https://cdn.shopify.com/rebind.jpg"))

            # Redirect ke IP metadata (SSRF via 302) harus diblokir
            mock_redir = MagicMock()
            mock_redir.status_code = 302
            mock_redir.headers = {"Location": "http://169.254.169.254/latest/meta-data/"}
            with patch("requests.get", return_value=mock_redir):
                self.assertIsNone(flask_app.safe_download_bytes("https://cdn.shopify.com/redirect.jpg"))

            # File melebihi batas max_bytes harus dibatalkan
            mock_big = MagicMock()
            mock_big.status_code = 200
            mock_big.headers = {"Content-Length": "99999999"}
            with patch("requests.get", return_value=mock_big):
                self.assertIsNone(flask_app.safe_download_bytes("https://cdn.shopify.com/huge.jpg", max_bytes=1024))

    @patch("flask_app.kirim_balasan_wa")
    def test_med03_error_sanitization_and_gemini_header_auth(self, mock_kirim_wa):
        """MED-03: Error tidak boleh membocorkan API key/exception mentah & Gemini memakai header x-goog-api-key."""
        # 1. Uji redaksi sanitizer
        raw_err = "HTTPSConnectionPool: https://generativelanguage.googleapis.com/v1beta?key=AIzaSySecretKey12345678901234567890 and /waInstance7100/downloadFile/secretToken999"
        redacted = flask_app.sanitize_error_message(raw_err)
        self.assertNotIn("AIzaSySecretKey", redacted)
        self.assertNotIn("secretToken999", redacted)
        self.assertIn("[REDACTED]", redacted)

        # 2. Uji wa_webhook exception handler tidak membocorkan raw exception ke WA/HTTP JSON
        flask_app.request.get_json = MagicMock(side_effect=RuntimeError("Secret leak ?key=AIzaSySecretKey12345678901234567890"))
        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "error")
        self.assertEqual(res.get("message"), "Internal server error")
        self.assertNotIn("AIzaSySecretKey", str(res))

        # 3. Uji identify_watch_with_gemini mengirim API key via header x-goog-api-key (bukan ?key= di URL)
        mock_gem_res = MagicMock()
        mock_gem_res.status_code = 200
        mock_gem_res.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": '{"brand": "Rolex", "model": "Air King"}'}]}}]
        }
        with patch.object(flask_app, "GEMINI_API_KEY", "AIzaSyDummyHeaderTestKey1234567890"), \
             patch("requests.post", return_value=mock_gem_res) as mock_post:
            parsed = flask_app.identify_watch_with_gemini(image_bytes=b"fake_jpeg_bytes_1234567890")
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed.get("brand"), "Rolex")
            called_url = mock_post.call_args[0][0]
            called_headers = mock_post.call_args[1].get("headers", {})
            self.assertNotIn("?key=", called_url)
            self.assertNotIn("AIzaSyDummyHeaderTestKey", called_url)
            self.assertEqual(called_headers.get("x-goog-api-key"), "AIzaSyDummyHeaderTestKey1234567890")

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.update_slow_moving_sheet", return_value={"status": "not_found"})
    @patch("flask_app.update_consignment_sheet", return_value={"status": "not_found"})
    @patch("flask_app.update_consignment_ps_sheet", return_value={"status": "success", "row": 100})
    @patch("flask_app.update_blogger_reprice", return_value={"status": "success", "post_title": "TEST WATCH"})
    @patch("flask_app.find_blogger_post_by_code", return_value={"id": "p1", "title": "TEST WATCH", "labels": ["CONSIGNMENT_PS"]})
    @patch("flask_app.get_blogger_service", return_value=MagicMock())
    @patch("flask_app.update_shopify_reprice", return_value={"status": "success", "product_title": "TEST WATCH", "matched_sku": "SKU-999"})
    @patch("flask_app.update_shopify_takedown")
    @patch("flask_app.update_blogger_repost")
    def test_function_group_rules_and_reprice_extra_feedback(
        self, mock_blog_repost, mock_shop_td, mock_shop_rp, mock_blog_svc,
        mock_find_blog, mock_upd_blog_rp, mock_ps_rp, mock_cs_rp, mock_sm_rp, mock_kirim_wa
    ):
        """Memverifikasi pembatasan grup per function (REPRICE/REPOST vs SOLD/TAKEDOWN/ON HOLD) + feedback tambahan REPRICE."""
        reprice_group = "120363000000000002@g.us"
        sold_group = "120363000000000003@g.us"
        feedback_group = "120363000000000004@g.us"

        flask_app.TARGET_GROUP_ID = f"{reprice_group}, {sold_group}"
        flask_app.REPRICE_REPOST_TARGETS = [reprice_group]
        flask_app.SOLD_TAKEDOWN_HOLD_TARGETS = [sold_group]
        flask_app.REPRICE_FEEDBACK_EXTRA_TARGETS = [feedback_group]

        # 1. REPRICE dari grup SOLD -> HARUS DITOLAK
        flask_app.request.get_json = MagicMock(return_value={
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-rule-001",
            "senderData": {"chatId": sold_group, "senderName": "Staff"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "reprice SKU-999 80jt"}}
        })
        res1, code1 = wa_webhook()
        self.assertEqual(code1, 200)
        self.assertEqual(res1.get("status"), "ignored")
        self.assertEqual(res1.get("reason"), "Chat/group not allowed for REPRICE/REPOST")
        mock_shop_rp.assert_not_called()
        mock_kirim_wa.assert_not_called()

        # 2. REPOST dari grup SOLD -> HARUS DITOLAK
        flask_app.request.get_json = MagicMock(return_value={
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-rule-002",
            "senderData": {"chatId": sold_group, "senderName": "Staff"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "repost SKU-999"}}
        })
        res2, code2 = wa_webhook()
        self.assertEqual(code2, 200)
        self.assertEqual(res2.get("status"), "ignored")
        self.assertEqual(res2.get("reason"), "Chat/group not allowed for REPRICE/REPOST")
        mock_blog_repost.assert_not_called()

        # 3. SOLD / TAKEDOWN / ON HOLD dari grup REPRICE -> HARUS DITOLAK
        for idx, cmd_txt in enumerate(["sold SKU-999", "takedown SKU-999", "on hold SKU-999"], 3):
            flask_app.request.get_json = MagicMock(return_value={
                "typeWebhook": "incomingMessageReceived",
                "idMessage": f"msg-rule-00{idx}",
                "senderData": {"chatId": reprice_group, "senderName": "Staff"},
                "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": cmd_txt}}
            })
            res_td, code_td = wa_webhook()
            self.assertEqual(code_td, 200)
            self.assertEqual(res_td.get("status"), "ignored")
            self.assertEqual(res_td.get("reason"), "Chat/group not allowed for SOLD/TAKEDOWN/ON_HOLD")
        mock_shop_td.assert_not_called()
        mock_kirim_wa.assert_not_called()

        # 4. REPRICE dari grup REPRICE -> SUKSES & feedback terkirim ke reprice_group DAN feedback_group!
        flask_app.request.get_json = MagicMock(return_value={
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-rule-006",
            "senderData": {"chatId": reprice_group, "senderName": "Dylan Baru"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "reprice SKU-999 80jt"}}
        })
        res_ok, code_ok = wa_webhook()
        self.assertEqual(code_ok, 200)
        self.assertEqual(res_ok.get("status"), "success")
        mock_shop_rp.assert_called_once()

        # Pastikan kirim_balasan_wa dipanggil untuk grup asal DAN grup feedback tambahan
        sent_targets = [call[0][0] for call in mock_kirim_wa.call_args_list]
        self.assertEqual(sent_targets, [reprice_group, feedback_group])
        self.assertEqual(mock_kirim_wa.call_args_list[0][0][1], mock_kirim_wa.call_args_list[1][0][1])

        # 5. REPOST dari grup REPRICE saat REPRICE_FEEDBACK_EXTRA_TARGETS aktif -> SUKSES tanpa crash
        #    dan feedback hanya dikirim ke grup asal (tidak bocor ke grup feedback REPRICE & tidak kirim pesan error)
        mock_kirim_wa.reset_mock()
        flask_app.request.get_json = MagicMock(return_value={
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-rule-007",
            "senderData": {"chatId": reprice_group, "senderName": "Dylan Baru"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "repost SKU-999"}}
        })
        res_repost, code_repost = wa_webhook()
        self.assertEqual(code_repost, 200)
        self.assertEqual(res_repost.get("status"), "success")
        self.assertEqual(res_repost.get("command"), "REPOST")
        mock_blog_repost.assert_called_once()
        repost_targets = [call[0][0] for call in mock_kirim_wa.call_args_list]
        self.assertEqual(repost_targets, [reprice_group])
        self.assertIn("LAPORAN REPOST IDWX", mock_kirim_wa.call_args_list[0][0][1])

    @patch("flask_app.safe_download_bytes")
    @patch("flask_app.os.makedirs")
    @patch(
        "flask_app.extract_all_images_from_post",
        return_value=[
            "https://blogger.googleusercontent.com/img/b/R29vZ2xl/s1600/watch1.jpg",
            "https://blogger.googleusercontent.com/img/b/R29vZ2xl/s1600/watch2.jpg",
        ],
    )
    @patch("flask_app.find_blogger_post_by_code")
    @patch("flask_app.get_blogger_service")
    @patch("flask_app.kirim_semua_foto_wa", return_value=2)
    def test_foto_command_uses_direct_urls_without_saving_to_disk(
        self, mock_kirim_foto, mock_blog_svc, mock_find_post, mock_extract_imgs, mock_makedirs, mock_dl_bytes
    ):
        """Opsi 1: Perintah WA 'FOTO [SKU]' di private chat harus langsung kirim image_urls tanpa menulis file ke disk server."""
        flask_app.TARGET_GROUP_ID = "test-group@g.us, 120363000000000001@g.us, 6281111111111@c.us"
        mock_blog_svc.return_value = MagicMock()
        mock_find_post.return_value = {
            "id": "post-foto-1",
            "title": "[FOR SALE] ROLEX DATEJUST 41MM (2025)",
            "published": "2026-12-08T10:00:00+07:00",
            "content": (
                '<img src="https://blogger.googleusercontent.com/img/b/R29vZ2xl/s1600/watch1.jpg" />'
                '<img src="https://blogger.googleusercontent.com/img/b/R29vZ2xl/s1600/watch2.jpg" />'
            ),
        }

        flask_app.request.get_json = MagicMock(return_value={
            "typeWebhook": "incomingMessageReceived",
            "idMessage": "msg-foto-001",
            "senderData": {"chatId": "6281111111111@c.us", "senderName": "Staff"},
            "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": "FOTO 2034349"}}
        })

        res, code = wa_webhook()
        self.assertEqual(code, 200)
        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("command"), "DOWNLOAD_FOTO")
        self.assertEqual(res.get("total_images"), 2)
        self.assertEqual(res.get("total_downloaded"), 0)
        self.assertEqual(res.get("total_sent"), 2)

        # Pastikan TIDAK ada direktori dibuat dan TIDAK ada unduhan byte ke disk
        mock_makedirs.assert_not_called()
        mock_dl_bytes.assert_not_called()
        mock_kirim_foto.assert_called_once()
        sent_urls = mock_kirim_foto.call_args[0][1]
        self.assertEqual(len(sent_urls), 2)

    @patch("flask_app.kirim_balasan_wa")
    @patch("flask_app.kirim_semua_foto_wa")
    @patch("flask_app.download_all_images_from_blogspot")
    def test_foto_command_disabled_in_all_groups_private_chat_only(
        self, mock_dl_blogspot, mock_kirim_foto, mock_kirim_wa
    ):
        """Perintah FOTO / DOWNLOAD FOTO dinonaktifkan di semua group chat (@g.us) dan hanya boleh di private chat."""
        self.assertFalse(flask_app.is_chat_allowed_for_foto("test-group@g.us"))
        self.assertFalse(flask_app.is_chat_allowed_for_foto("120363000000000001@g.us"))
        self.assertTrue(flask_app.is_chat_allowed_for_foto("6281111111111@c.us"))

        for idx, (gid, txt) in enumerate([
            ("test-group@g.us", "FOTO 2034349"),
            ("120363000000000001@g.us", "DOWNLOAD FOTO 2034349"),
            ("test-group@g.us", "FOTO"),
        ], 1):
            flask_app.request.get_json = MagicMock(return_value={
                "typeWebhook": "incomingMessageReceived",
                "idMessage": f"msg-foto-grp-block-{idx}",
                "senderData": {"chatId": gid, "senderName": "Staff"},
                "messageData": {"typeMessage": "textMessage", "textMessageData": {"textMessage": txt}},
            })
            res, code = wa_webhook()
            self.assertEqual(code, 200)
            self.assertEqual(res.get("status"), "ignored")
            self.assertIn("private chat only", res.get("reason", ""))

        mock_dl_blogspot.assert_not_called()
        mock_kirim_foto.assert_not_called()
        mock_kirim_wa.assert_not_called()

    def test_blogger_image_url_original_high_res_normalization(self):
        """Pastikan fitur FOTO menormalisasi semua varian URL Blogger ke resolusi asli (/s0/ atau =s0)."""
        u_b_small = "https://blogger.googleusercontent.com/img/b/R29vZ2xl/ABC123/s320/JAM00959.jpg"
        u_b_wh = "https://blogger.googleusercontent.com/img/b/R29vZ2xl/ABC123/w640-h640/JAM01608.jpg"
        u_b_2000 = "https://blogger.googleusercontent.com/img/b/R29vZ2xl/ABC123/s2000/JAM00959.jpg"
        u_a_rw = "https://blogger.googleusercontent.com/img/a/AVvXsEiXYZ=s640-rw"
        u_a_plain = "https://blogger.googleusercontent.com/img/a/AVvXsEiXYZ"

        self.assertEqual(
            flask_app.normalize_blogger_image_url(u_b_small, original_res=True),
            "https://blogger.googleusercontent.com/img/b/R29vZ2xl/ABC123/s0/JAM00959.jpg",
        )
        self.assertEqual(
            flask_app.normalize_blogger_image_url(u_b_wh, original_res=True),
            "https://blogger.googleusercontent.com/img/b/R29vZ2xl/ABC123/s0/JAM01608.jpg",
        )
        self.assertEqual(
            flask_app.normalize_blogger_image_url(u_b_2000, original_res=True),
            "https://blogger.googleusercontent.com/img/b/R29vZ2xl/ABC123/s0/JAM00959.jpg",
        )
        self.assertEqual(
            flask_app.normalize_blogger_image_url(u_a_rw, original_res=True),
            "https://blogger.googleusercontent.com/img/a/AVvXsEiXYZ=s0",
        )
        self.assertEqual(
            flask_app.normalize_blogger_image_url(u_a_plain, original_res=True),
            "https://blogger.googleusercontent.com/img/a/AVvXsEiXYZ=s0",
        )

if __name__ == "__main__":
    unittest.main()
