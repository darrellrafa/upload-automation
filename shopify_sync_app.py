# ==============================================================================
# SHOPIFY_SYNC_APP.PY - STANDALONE FLASK WEB APP UNTUK SHOPIFY MULTI-STORE SYNC
# ==============================================================================
# Aplikasi Flask mandiri (terpisah dari flask_app.py / WhatsApp Bot) untuk
# di-deploy sebagai Web App tersendiri di PythonAnywhere, misalnya:
#   https://sync-tommyidwx.pythonanywhere.com
#
# Endpoints:
#   GET  /                        -> Status singkat layanan
#   GET  /shopify-sync-health     -> Healthcheck konfigurasi Source & 3 Dest Store
#   POST /shopify-sync-webhook    -> Receiver Real-Time Webhook Shopify (HMAC-SHA256)
#   POST /api/shopify-sync/sync-one -> Trigger manual 1 SKU (terproteksi API token)
# ==============================================================================

import os
from flask import Flask, jsonify
import shopify_sync

app = Flask(__name__)
shopify_sync.register_flask_routes(app)


@app.route("/", methods=["GET"])
def index():
    return jsonify({
        "service": "IDWX Shopify Multi-Store Sync",
        "status": "running",
        "endpoints": [
            "GET /shopify-sync-health",
            "POST /shopify-sync-webhook",
            "POST /api/shopify-sync/sync-one",
        ],
    }), 200


if __name__ == "__main__":
    debug_mode = os.getenv("FLASK_DEBUG", "false").strip().lower() == "true"
    host_addr = os.getenv("FLASK_HOST", "127.0.0.1")
    port_num = int(os.getenv("SHOPIFY_SYNC_PORT", os.getenv("FLASK_PORT", "5001")))
    app.run(host=host_addr, port=port_num, debug=debug_mode)
