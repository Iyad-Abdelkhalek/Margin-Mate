import os
import sys
import socket
import logging
import threading
from datetime import datetime, timezone

from flask import Flask, jsonify, request, render_template, send_from_directory, Response
from flask_cors import CORS
from apscheduler.schedulers.background import BackgroundScheduler

import paths
import database
import email_parser as ep
import ebay_api
import ebay_listing
import listing_ai
import kmart_tracker
import courier_tracker


# ── Path setup ────────────────────────────────────────────────────────────────

_RESOURCE_DIR = paths.get_resource_dir()
_DATA_DIR = paths.get_data_dir()
_app_port = None          # set when Flask binds its port
CONFIG_PATH = os.path.join(_DATA_DIR, "config.json")

# ── Logging (write to file when running as a frozen exe with no console) ──────
if getattr(sys, "frozen", False):
    _log_path = os.path.join(_DATA_DIR, "margin_mate.log")
    logging.basicConfig(
        filename=_log_path,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    sys.stdout = open(_log_path, "a", buffering=1)
    sys.stderr = sys.stdout

# On first run copy the example config so the user has something to edit
if not os.path.exists(CONFIG_PATH):
    import shutil
    example = os.path.join(_RESOURCE_DIR, "config.example.json")
    if os.path.exists(example):
        shutil.copy(example, CONFIG_PATH)


# ── Flask app ─────────────────────────────────────────────────────────────────

app = Flask(
    __name__,
    template_folder=os.path.join(_RESOURCE_DIR, "templates"),
    static_folder=os.path.join(_RESOURCE_DIR, "static"),
)
CORS(app)

scheduler = BackgroundScheduler(daemon=True)
email_status = {
    "last_check": None,
    "status": "idle",
    "message": "Not checked yet",
    "found": 0,
}
_check_lock = threading.Lock()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _now():
    return datetime.now(timezone.utc).isoformat()


def _today():
    return datetime.now(timezone.utc).date().isoformat()


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return s.getsockname()[1]


def _wait_for_flask(port: int, timeout: float = 10.0) -> bool:
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("localhost", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


_DEFAULT_PREFERENCES = {"currency": "AUD", "locale": "en-AU", "tax_rate": None, "onboarding_complete": False}


def load_config():
    import json
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    prefs = cfg.setdefault("preferences", {})
    for k, v in _DEFAULT_PREFERENCES.items():
        prefs.setdefault(k, v)
    return cfg


def save_config(cfg):
    import json
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


# ── Background jobs ───────────────────────────────────────────────────────────

def run_email_check(days_override=None):
    global email_status
    if not _check_lock.acquire(blocking=False):
        return
    try:
        email_status["status"] = "running"
        email_status["message"] = "Checking emails..." if days_override is None else "Checking today's emails..."
        cfg = load_config()
        checker = ep.EmailChecker(cfg, days_override=days_override)
        count = checker.check_and_process()
        email_status["last_check"] = _now()
        email_status["status"] = "idle"
        email_status["found"] = count
        email_status["message"] = f"Done — {count} new/updated order(s)"
    except Exception as e:
        email_status["status"] = "error"
        email_status["message"] = str(e)
        email_status["last_check"] = _now()
    finally:
        _check_lock.release()


def reschedule_checker(cfg):
    imap = cfg.get("imap", {})
    if scheduler.get_job("email_check"):
        scheduler.remove_job("email_check")
    if imap.get("auto_check", True):
        interval = imap.get("check_interval_seconds", 300)
        scheduler.add_job(
            run_email_check, "interval", seconds=interval,
            id="email_check", misfire_grace_time=60,
        )


def run_kmart_check():
    try:
        result = kmart_tracker.check_open_orders(load_config(), database)
        logging.getLogger("margin_mate").info("kmart tracker run: %s", result)
    except Exception as e:
        logging.getLogger("margin_mate").error("kmart tracker run failed: %s", e)


def reschedule_kmart_tracker(cfg):
    kmart = cfg.get("kmart", {})
    if scheduler.get_job("kmart_check"):
        scheduler.remove_job("kmart_check")
    if kmart.get("auto_check") and kmart.get("email") and kmart.get("password"):
        hours = max(1, int(kmart.get("check_interval_hours", 6)))
        scheduler.add_job(
            run_kmart_check, "interval", hours=hours,
            id="kmart_check", misfire_grace_time=600,
        )


def run_courier_check():
    try:
        verify = load_config().get("tracking", {}).get("verify")
        result = courier_tracker.poll_open_trackings(database, verify=verify)
        logging.getLogger("margin_mate").info("courier tracker run: %s", result)
    except Exception as e:
        logging.getLogger("margin_mate").error("courier tracker run failed: %s", e)


def reschedule_courier_tracker(cfg):
    tracking = cfg.get("tracking", {})
    if scheduler.get_job("courier_check"):
        scheduler.remove_job("courier_check")
    if tracking.get("auto_check", True):
        hours = max(1, int(tracking.get("check_interval_hours", 6)))
        scheduler.add_job(
            run_courier_check, "interval", hours=hours,
            id="courier_check", misfire_grace_time=600,
        )


def run_kmart_catalog_sync():
    try:
        import kmart_catalog
        result = kmart_catalog.sync_categories(load_config(), database)
        logging.getLogger("margin_mate").info("kmart catalog sync: %s", result)
    except Exception as e:
        logging.getLogger("margin_mate").error("kmart catalog sync failed: %s", e)


def reschedule_kmart_catalog_sync(cfg):
    sync = cfg.get("kmart", {}).get("catalog_sync", {})
    if scheduler.get_job("kmart_catalog_sync"):
        scheduler.remove_job("kmart_catalog_sync")
    if sync.get("enabled"):
        hours = max(6, int(sync.get("interval_hours", 24)))
        scheduler.add_job(
            run_kmart_catalog_sync, "interval", hours=hours,
            id="kmart_catalog_sync", misfire_grace_time=3600,
        )


# ── Frontend ──────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/sw.js")
def service_worker():
    """Serve the service worker from the root so its scope covers the whole app
    (a worker under /static/ could only control /static/)."""
    resp = send_from_directory(app.static_folder + "/js", "sw.js",
                               mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"      # always revalidate the worker itself
    return resp


# ── Orders API ────────────────────────────────────────────────────────────────

@app.route("/api/orders", methods=["GET"])
def api_get_orders():
    orders = database.get_orders(
        status=request.args.get("status"),
        merchant=request.args.get("merchant"),
        search=request.args.get("search"),
    )
    return jsonify(orders)


@app.route("/api/orders", methods=["POST"])
def api_add_order():
    data = request.json or {}
    if not data.get("email_uid"):
        data["email_uid"] = f"manual:{_now()}"
    if not data.get("order_date"):
        data["order_date"] = _today()
    database.upsert_order_by_uid(data)
    return jsonify({"success": True}), 201


@app.route("/api/orders/<int:order_id>", methods=["PUT"])
def api_update_order(order_id):
    ok = database.update_order(order_id, request.json or {})
    return jsonify({"success": ok})


@app.route("/api/orders/<int:order_id>", methods=["DELETE"])
def api_delete_order(order_id):
    database.delete_order(order_id)
    return jsonify({"success": True})


@app.route("/api/orders/bulk-delete", methods=["POST"])
def api_bulk_delete_orders():
    ids = request.json.get("ids", []) if request.json else []
    ids = [int(i) for i in ids if str(i).isdigit()]
    count = database.bulk_delete_orders(ids)
    return jsonify({"success": True, "deleted": count})


@app.route("/api/orders/bulk-update", methods=["POST"])
def api_bulk_update_orders():
    data = request.json or {}
    ids = [int(i) for i in data.get("ids", []) if str(i).isdigit()]
    status = data.get("status", "")
    count = database.bulk_update_order_status(ids, status)
    return jsonify({"success": True, "updated": count})


@app.route("/api/orders/<int:order_id>/duplicate", methods=["POST"])
def api_duplicate_order(order_id):
    new_id = database.duplicate_order(order_id)
    if new_id is None:
        return jsonify({"success": False, "error": "Not found"}), 404
    return jsonify({"success": True, "id": new_id}), 201


# ── Stats API ─────────────────────────────────────────────────────────────────

@app.route("/api/stats", methods=["GET"])
def api_stats():
    return jsonify(database.get_stats())


@app.route("/api/dashboard", methods=["GET"])
def api_dashboard():
    return jsonify(database.get_dashboard())


@app.route("/api/demo/load", methods=["POST"])
def api_demo_load():
    return jsonify({"success": True, "counts": database.load_demo_data()})


@app.route("/api/demo/clear", methods=["POST"])
def api_demo_clear():
    return jsonify({"success": True, "counts": database.clear_demo_data()})


@app.route("/api/demo/status", methods=["GET"])
def api_demo_status():
    return jsonify(database.demo_status())


# ── Parse-failure review queue ───────────────────────────────────────────────

@app.route("/api/review", methods=["GET"])
def api_review_list():
    return jsonify(database.get_parse_failures())


@app.route("/api/review/<int:failure_id>/resolve", methods=["POST"])
def api_review_resolve(failure_id):
    database.resolve_parse_failure(failure_id)
    return jsonify({"success": True})


# ── Email API ─────────────────────────────────────────────────────────────────

@app.route("/api/email/check", methods=["POST"])
def api_email_check():
    data = request.json or {}
    days = 0 if data.get("today_only") else None
    t = threading.Thread(target=run_email_check, kwargs={"days_override": days}, daemon=True)
    t.start()
    return jsonify({"success": True})



@app.route("/api/email/status", methods=["GET"])
def api_email_status():
    return jsonify(email_status)


# ── Inventory API ─────────────────────────────────────────────────────────────

@app.route("/api/inventory", methods=["GET"])
def api_get_inventory():
    return jsonify(database.get_inventory())


@app.route("/api/inventory/suggestions", methods=["GET"])
def api_inventory_suggestions():
    return jsonify(database.get_untracked_order_items())


@app.route("/api/inventory", methods=["POST"])
def api_add_inventory():
    item_id = database.add_inventory_item(request.json or {})
    return jsonify({"success": True, "id": item_id}), 201


@app.route("/api/inventory/<int:item_id>", methods=["PUT"])
def api_update_inventory(item_id):
    ok = database.update_inventory_item(item_id, request.json or {})
    return jsonify({"success": ok})


@app.route("/api/inventory/<int:item_id>", methods=["DELETE"])
def api_delete_inventory(item_id):
    database.delete_inventory_item(item_id)
    return jsonify({"success": True})


@app.route("/api/inventory/<int:item_id>/fifo-cost", methods=["GET"])
def api_fifo_cost(item_id):
    qty = max(1, int(request.args.get("qty", 1)))
    total = database.get_fifo_cost(item_id, qty)
    return jsonify({"total_cost": total})


# ── Sales API ─────────────────────────────────────────────────────────────────

@app.route("/api/sales", methods=["GET"])
def api_get_sales():
    return jsonify(database.get_sales())


@app.route("/api/sales", methods=["POST"])
def api_record_sale():
    sale_id, err = database.record_sale(request.json or {})
    if err:
        return jsonify({"success": False, "error": err}), 400
    return jsonify({"success": True, "id": sale_id}), 201


@app.route("/api/sales/<int:sale_id>", methods=["DELETE"])
def api_delete_sale(sale_id):
    database.delete_sale(sale_id)
    return jsonify({"success": True})


@app.route("/api/sales/<int:sale_id>/fulfill", methods=["POST"])
def api_fulfill_presale(sale_id):
    data = request.json or {}
    ok, result = database.fulfill_presale(sale_id, data.get("shipping_cost"))
    if not ok:
        return jsonify({"success": False, "error": result}), 400
    return jsonify({"success": True, **(result or {})})


# ── Pre-orders API ───────────────────────────────────────────────────────────

@app.route("/api/preorders", methods=["GET"])
def api_get_preorders():
    return jsonify(database.get_preorders())


@app.route("/api/preorders/stats", methods=["GET"])
def api_preorder_stats():
    return jsonify(database.get_preorder_stats())


@app.route("/api/preorders", methods=["POST"])
def api_add_preorder():
    item_id = database.add_preorder(request.json or {})
    return jsonify({"success": True, "id": item_id}), 201


@app.route("/api/preorders/<int:item_id>", methods=["PUT"])
def api_update_preorder(item_id):
    ok = database.update_preorder(item_id, request.json or {})
    return jsonify({"success": ok})


@app.route("/api/preorders/<int:item_id>", methods=["DELETE"])
def api_delete_preorder(item_id):
    database.delete_preorder(item_id)
    return jsonify({"success": True})


@app.route("/api/preorders/parse-email", methods=["POST"])
def api_parse_email_for_preorder():
    data = request.json or {}
    result = ep.parse_email_for_preorder(data.get("text", ""), data.get("html", ""))
    return jsonify(result)


@app.route("/api/preorders/scan-emails", methods=["POST"])
def api_scan_emails_for_preorders():
    data = request.json or {}
    from_date = data.get("from_date")
    to_date   = data.get("to_date")
    if not from_date or not to_date:
        return jsonify({"error": "from_date and to_date are required"}), 400
    try:
        cfg     = load_config()
        results = ep.scan_emails_for_preorders(cfg, from_date, to_date, data.get("keyword", ""))
        return jsonify(results)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/preorders/<int:item_id>/duplicate", methods=["POST"])
def api_duplicate_preorder(item_id):
    new_id = database.duplicate_preorder(item_id)
    if new_id is None:
        return jsonify({"success": False, "error": "Not found"}), 404
    return jsonify({"success": True, "id": new_id}), 201


# ── Summary API ──────────────────────────────────────────────────────────────

@app.route("/api/summary", methods=["GET"])
def api_summary():
    now = datetime.now(timezone.utc)
    year  = int(request.args.get("year",  now.year))
    month = int(request.args.get("month", now.month))
    return jsonify(database.get_summary(year, month))


@app.route("/api/summary/fy", methods=["GET"])
def api_fy_summary():
    now = datetime.now(timezone.utc)
    year  = int(request.args.get("year",  now.year))
    month = int(request.args.get("month", now.month))
    return jsonify(database.get_fy_summary(year, month))


# ── Tax reports API ──────────────────────────────────────────────────────────

def _resolve_report_period(args):
    """Return (start, end, label, gst_rate) from request args. Accepts either
    ?fy=<start-year> (AU financial year) or ?start=&end= (custom range).
    Defaults to the current financial year."""
    gst_rate = float(args.get("gst_rate", 0.10))
    start, end = args.get("start"), args.get("end")
    if start and end:
        return start, end, f"{start} to {end}", gst_rate
    fy = int(args.get("fy", database.current_fy_start_year()))
    s, e = database.fy_bounds(fy)
    return s, e, f"FY{fy}/{str(fy + 1)[-2:]}", gst_rate


@app.route("/api/reports/financial-years", methods=["GET"])
def api_report_financial_years():
    return jsonify(database.list_financial_years())


@app.route("/api/reports/tax", methods=["GET"])
def api_tax_report():
    start, end, label, gst_rate = _resolve_report_period(request.args)
    report = database.get_tax_report(start, end, gst_rate=gst_rate)
    report["label"] = label
    return jsonify(report)


@app.route("/api/reports/tax.csv", methods=["GET"])
def api_tax_report_csv():
    import csv
    import io
    start, end, label, gst_rate = _resolve_report_period(request.args)
    r = database.get_tax_report(start, end, gst_rate=gst_rate)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Margin Mate — Tax Report"])
    w.writerow(["Period", label, f"{r['start']} to {r['end']}"])
    w.writerow([])
    w.writerow(["Profit & Loss", "Amount"])
    w.writerow(["Revenue (sales)", r["revenue"]])
    w.writerow(["Cost of goods sold", -r["cogs"]])
    w.writerow(["Gross profit", r["gross_profit"]])
    w.writerow(["Postage / shipping", -r["shipping_out"]])
    w.writerow(["Expenses", -r["expenses_total"]])
    w.writerow(["Net profit", r["net_profit"]])
    w.writerow(["Units sold", r["units_sold"]])
    w.writerow(["Sales count", r["sales_count"]])
    w.writerow([])
    w.writerow(["Expenses by category", "Amount"])
    for cat in r["expenses_by_cat"]:
        w.writerow([cat["category"], cat["total"]])
    w.writerow([])
    w.writerow(["Revenue by platform", "Amount"])
    for p in r["revenue_by_platform"]:
        w.writerow([p["platform"], p["total"]])
    w.writerow([])
    w.writerow([f"GST estimate ({int(r['gst']['rate'] * 100)}% inclusive — confirm with your accountant)", "Amount"])
    w.writerow(["GST collected on sales", r["gst"]["gst_on_sales"]])
    w.writerow(["GST credits (purchases & expenses)", r["gst"]["gst_credits"]])
    w.writerow(["Net GST", r["gst"]["net_gst"]])

    fname = "margin-mate-tax-" + label.replace("/", "-").replace(" ", "") + ".csv"
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


# ── Analytics API ────────────────────────────────────────────────────────────

@app.route("/api/analytics/profit", methods=["GET"])
def api_analytics_profit():
    top_n = int(request.args.get("top_n", 5))
    trend_months = int(request.args.get("trend_months", 6))
    return jsonify(database.get_profit_analytics(top_n=top_n, trend_months=trend_months))


@app.route("/api/analytics/inventory", methods=["GET"])
def api_analytics_inventory():
    aging_days = int(request.args.get("aging_days", 60))
    low = int(request.args.get("low_stock_threshold", 3))
    return jsonify(database.get_inventory_intelligence(aging_days=aging_days, low_stock_threshold=low))


# ── Dev: product-name cache manager ──────────────────────────────────────────

@app.route("/api/dev/product-cache", methods=["GET"])
def api_dev_product_cache_list():
    return jsonify(database.list_cached_products(
        retailer=request.args.get("retailer") or None,
        search=request.args.get("search") or None))


@app.route("/api/dev/product-cache", methods=["POST"])
def api_dev_product_cache_add():
    data = request.get_json(force=True) or {}
    retailer = (data.get("retailer") or "").strip()
    sku = str(data.get("sku") or "").strip()
    name = (data.get("product_name") or "").strip()
    if not (retailer and sku and name):
        return jsonify({"error": "retailer, sku and product_name are required"}), 400
    database.cache_product(retailer, sku, name)
    return jsonify({"ok": True, "retailer": retailer, "sku": sku, "product_name": name})


@app.route("/api/dev/product-cache/<retailer>/<sku>", methods=["DELETE"])
def api_dev_product_cache_delete(retailer, sku):
    return jsonify({"deleted": database.delete_cached_product(retailer, sku)})


@app.route("/api/dev/kmart-catalog-sync", methods=["POST"])
def api_dev_kmart_catalog_sync():
    """Manually trigger a targeted Kmart category sync (reseller niches only)."""
    try:
        import kmart_catalog
        return jsonify(kmart_catalog.sync_categories(load_config(), database))
    except Exception as e:
        return jsonify({"error": str(e)}), 502


# ── Expenses API ─────────────────────────────────────────────────────────────

@app.route("/api/expenses", methods=["GET"])
def api_get_expenses():
    return jsonify(database.get_expenses())

@app.route("/api/expenses/stats", methods=["GET"])
def api_expense_stats():
    return jsonify(database.get_expense_stats())

@app.route("/api/expenses", methods=["POST"])
def api_add_expense():
    expense_id = database.add_expense(request.json or {})
    return jsonify({"success": True, "id": expense_id}), 201

@app.route("/api/expenses/<int:expense_id>", methods=["PUT"])
def api_update_expense(expense_id):
    database.update_expense(expense_id, request.json or {})
    return jsonify({"success": True})

@app.route("/api/expenses/<int:expense_id>", methods=["DELETE"])
def api_delete_expense(expense_id):
    database.delete_expense(expense_id)
    return jsonify({"success": True})


# ── Config API ────────────────────────────────────────────────────────────────

@app.route("/api/config", methods=["GET"])
def api_get_config():
    import copy
    cfg = load_config()
    masked = copy.deepcopy(cfg)
    imap = masked.get("imap", {})
    if imap.get("password"):
        imap["password"] = "••••••••"
    for acc in imap.get("accounts", []):
        if acc.get("password"):
            acc["password"] = "••••••••"
    if masked.get("anthropic", {}).get("api_key"):
        masked["anthropic"]["api_key"] = "••••••••"
    if masked.get("kmart", {}).get("password"):
        masked["kmart"]["password"] = "••••••••"
    return jsonify(masked)


@app.route("/api/config", methods=["PUT"])
def api_update_config():
    cfg = load_config()
    data = request.json or {}
    if "imap" in data:
        incoming = data["imap"]
        # Shared settings
        for k in ("check_interval_seconds", "scan_days_back", "auto_check"):
            if k in incoming:
                cfg["imap"][k] = incoming[k]
        # Multi-account array
        if "accounts" in incoming:
            existing = cfg["imap"].get("accounts", [])
            merged = []
            for i, acc in enumerate(incoming["accounts"]):
                saved_pw = existing[i]["password"] if i < len(existing) else ""
                merged.append({
                    "host":     acc.get("host", "imap.gmail.com"),
                    "port":     int(acc.get("port", 993)),
                    "username": acc.get("username", ""),
                    "password": saved_pw if acc.get("password") == "••••••••" else acc.get("password", ""),
                })
            cfg["imap"]["accounts"] = merged
    if "merchants" in data:
        cfg["merchants"] = data["merchants"]
    if "preferences" in data:
        incoming = data["preferences"] or {}
        prefs = cfg.setdefault("preferences", {})
        if incoming.get("currency"):
            prefs["currency"] = str(incoming["currency"])[:8]
        if incoming.get("locale"):
            prefs["locale"] = str(incoming["locale"])[:16]
        if "tax_rate" in incoming:
            tr = incoming["tax_rate"]
            if tr in (None, ""):
                prefs["tax_rate"] = None
            else:
                try:
                    prefs["tax_rate"] = max(0.0, min(100.0, float(tr)))
                except (TypeError, ValueError):
                    prefs["tax_rate"] = None
        if "onboarding_complete" in incoming:
            prefs["onboarding_complete"] = bool(incoming["onboarding_complete"])
    if "anthropic" in data:
        incoming = data["anthropic"] or {}
        anth = cfg.setdefault("anthropic", {})
        # The masked placeholder from GET must never clobber the stored key
        if "api_key" in incoming and incoming["api_key"] != "••••••••":
            anth["api_key"] = incoming["api_key"] or ""
        if incoming.get("model"):
            anth["model"] = str(incoming["model"])[:64]
    if "kmart" in data:
        incoming = data["kmart"] or {}
        kmart = cfg.setdefault("kmart", {})
        if "email" in incoming:
            kmart["email"] = incoming["email"] or ""
        if "password" in incoming and incoming["password"] != "••••••••":
            kmart["password"] = incoming["password"] or ""
        if "auto_check" in incoming:
            kmart["auto_check"] = bool(incoming["auto_check"])
        if "check_interval_hours" in incoming:
            try:
                kmart["check_interval_hours"] = max(1, int(incoming["check_interval_hours"]))
            except (TypeError, ValueError):
                pass
    if "tracking" in data:
        incoming = data["tracking"] or {}
        tracking = cfg.setdefault("tracking", {})
        if "auto_check" in incoming:
            tracking["auto_check"] = bool(incoming["auto_check"])
        if "check_interval_hours" in incoming:
            try:
                tracking["check_interval_hours"] = max(1, int(incoming["check_interval_hours"]))
            except (TypeError, ValueError):
                pass
    save_config(cfg)
    reschedule_checker(cfg)
    reschedule_kmart_tracker(cfg)
    reschedule_courier_tracker(cfg)
    reschedule_kmart_catalog_sync(cfg)
    return jsonify({"success": True})


# ── eBay API ──────────────────────────────────────────────────────────────────

import re as _re_ebay

# Matches multi-pack / case listings that should be excluded from price stats.
# Deliberately conservative to avoid flagging single boxes (e.g. "Box (36 packs)"
# must NOT match, so bare "packs"/"Nx" are excluded).
_MULTIPACK_RE = _re_ebay.compile(
    r"\bcases?\b"                       # case / cases / sealed case
    r"|\bcarton\b"
    r"|\blot\s+of\b"
    r"|\bbundle\s+of\b"
    r"|\bset\s+of\s+\d+\b"
    r"|\b([2-9]|\d{2,})\s*(?:x\s*)?(?:booster\s+)?boxes\b"   # "6 boxes", "2 booster boxes"
    r"|\bx\s*([2-9]|\d{2,})\s*(?:booster\s+)?boxes\b",       # "x6 boxes"
    _re_ebay.IGNORECASE,
)


def _ebay_cfg():
    return load_config().get("ebay", {})


def _ebay_callback_url():
    port = _app_port or request.host.split(":")[-1]
    return f"http://localhost:{port}/api/ebay/callback"


def _ensure_ebay_token(ebay):
    """Refresh the access token if it's expired or about to expire. Returns updated ebay dict."""
    expiry = ebay.get("token_expiry", "")
    if not expiry:
        return ebay
    exp_dt = datetime.fromisoformat(expiry)
    if exp_dt.tzinfo is None:
        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
    if exp_dt <= datetime.now(timezone.utc):
        tokens = ebay_api.refresh_access_token(
            ebay["client_id"], ebay["client_secret"],
            ebay["refresh_token"], ebay.get("environment", "sandbox"),
        )
        ebay["access_token"] = tokens["access_token"]
        if "refresh_token" in tokens:
            ebay["refresh_token"] = tokens["refresh_token"]
        from datetime import timedelta
        ebay["token_expiry"] = (
            datetime.now(timezone.utc) + timedelta(seconds=tokens.get("expires_in", 7200))
        ).isoformat()
        cfg = load_config()
        cfg["ebay"] = ebay
        save_config(cfg)
    return ebay


@app.route("/api/ebay/status", methods=["GET"])
def api_ebay_status():
    ebay = _ebay_cfg()
    return jsonify({
        "connected":    bool(ebay.get("access_token") and ebay.get("refresh_token")),
        "environment":  ebay.get("environment", "sandbox"),
        "callback_url": _ebay_callback_url(),
    })


@app.route("/api/ebay/auth-url", methods=["GET"])
def api_ebay_auth_url():
    ebay = _ebay_cfg()
    if not ebay.get("client_id"):
        return jsonify({"error": "eBay Client ID not set"}), 400
    if not ebay.get("ru_name"):
        return jsonify({"error": "eBay RuName not set"}), 400
    url = ebay_api.get_auth_url(
        ebay["client_id"], ebay["ru_name"], ebay.get("environment", "sandbox")
    )
    return jsonify({"url": url})


@app.route("/api/ebay/callback", methods=["GET"])
def api_ebay_callback():
    code  = request.args.get("code", "")
    error = request.args.get("error", "")
    if error:
        return f"<html><body><h3>eBay auth error: {error}</h3><p>Close this tab and try again.</p></body></html>", 400
    if not code:
        return "<html><body><h3>No code received.</h3><p>Close this tab and try again.</p></body></html>", 400
    try:
        ebay = _ebay_cfg()
        tokens = ebay_api.exchange_code(
            ebay["client_id"], ebay["client_secret"],
            code, ebay["ru_name"], ebay.get("environment", "sandbox"),
        )
        from datetime import timedelta
        expiry = (
            datetime.now(timezone.utc) + timedelta(seconds=tokens.get("expires_in", 7200))
        ).isoformat()
        ebay["access_token"]  = tokens["access_token"]
        ebay["refresh_token"] = tokens.get("refresh_token", ebay.get("refresh_token", ""))
        ebay["token_expiry"]  = expiry
        cfg = load_config()
        cfg["ebay"] = ebay
        save_config(cfg)
        return (
            "<html><body style='font-family:sans-serif;padding:40px;text-align:center'>"
            "<h2>✅ eBay Connected!</h2>"
            "<p>You can close this tab and return to Margin Mate.</p>"
            "<script>setTimeout(()=>window.close(),2000)</script>"
            "</body></html>"
        )
    except Exception as e:
        return f"<html><body><h3>Error: {e}</h3></body></html>", 500


@app.route("/api/ebay/save-settings", methods=["POST"])
def api_ebay_save_settings():
    data = request.json or {}
    cfg  = load_config()
    ebay = cfg.get("ebay", {})
    # Changing environment or credentials invalidates any cached app token.
    if (("environment" in data and data["environment"] != ebay.get("environment"))
            or ("client_id" in data and data["client_id"] != ebay.get("client_id"))
            or ("client_secret" in data and data["client_secret"] not in ("", "••••••••", ebay.get("client_secret")))):
        ebay["app_token"] = ""
        ebay["app_token_expiry"] = ""
        ebay["app_token_env"] = ""
        ebay["app_token_client"] = ""
    for k in ("client_id", "client_secret", "ru_name", "environment", "marketplace",
              "selling_plan", "below_standard", "abn_exempt"):
        if k in data:
            ebay[k] = data[k]
    cfg["ebay"] = ebay
    save_config(cfg)
    return jsonify({"success": True})


@app.route("/api/ebay/sync", methods=["POST"])
def api_ebay_sync():
    cfg  = load_config()
    ebay = cfg.get("ebay", {})
    if not ebay.get("access_token"):
        return jsonify({"error": "eBay not connected — click Connect first"}), 400
    try:
        ebay     = _ensure_ebay_token(ebay)
        days     = int((request.json or {}).get("days_back", 30))
        orders   = ebay_api.get_orders(ebay["access_token"], ebay.get("environment", "sandbox"), days)
        imported = 0
        updated  = 0
        for o in orders:
            mapped = ebay_api.map_order(o)
            added  = database.upsert_order_by_uid(mapped)
            if added:
                imported += 1
            else:
                updated += 1
        return jsonify({"success": True, "imported": imported, "updated": updated, "total": len(orders)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/ebay/disconnect", methods=["POST"])
def api_ebay_disconnect():
    cfg  = load_config()
    ebay = cfg.get("ebay", {})
    ebay["access_token"]  = ""
    ebay["refresh_token"] = ""
    ebay["token_expiry"]  = ""
    cfg["ebay"] = ebay
    save_config(cfg)
    return jsonify({"success": True})


def _ebay_key_mismatch(ebay):
    """Return a helpful message if the stored keys don't match the environment."""
    env = ebay.get("environment", "sandbox")
    cid = ebay.get("client_id", "")
    if env == "production" and "-SBX-" in cid:
        return ("You're set to Production but your App ID is a Sandbox key (contains "
                "“-SBX-”). Enter your Production App ID and Cert ID from "
                "developer.ebay.com (the keys under the Production tab).")
    if env == "sandbox" and "-PRD-" in cid:
        return ("You're set to Sandbox but your App ID is a Production key (contains "
                "“-PRD-”). Switch Environment to Production, or enter your Sandbox keys.")
    return None


def _ensure_app_token(ebay, force=False):
    """Fetch/refresh the client-credentials app token used for Browse research.

    The cached token is only reused if it hasn't expired AND was minted for the
    same environment + client_id it's about to be used against (switching from
    sandbox to production must not reuse the old token)."""
    env = ebay.get("environment", "sandbox")
    expiry = ebay.get("app_token_expiry", "")
    same_env = ebay.get("app_token_env") == env
    same_app = ebay.get("app_token_client") == ebay.get("client_id")
    if not force and ebay.get("app_token") and expiry and same_env and same_app:
        exp_dt = datetime.fromisoformat(expiry)
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        if exp_dt > datetime.now(timezone.utc):
            return ebay["app_token"]
    # (re)fetch
    tok = ebay_api.get_app_token(ebay["client_id"], ebay["client_secret"], env)
    ebay["app_token"] = tok["access_token"]
    ebay["app_token_env"] = env
    ebay["app_token_client"] = ebay.get("client_id")
    from datetime import timedelta
    ebay["app_token_expiry"] = (
        datetime.now(timezone.utc) + timedelta(seconds=tok.get("expires_in", 7200) - 60)
    ).isoformat()
    cfg = load_config()
    cfg["ebay"] = ebay
    save_config(cfg)
    return ebay["app_token"]


@app.route("/api/ebay/test-connection", methods=["POST"])
def api_ebay_test_connection():
    cfg  = load_config()
    ebay = cfg.get("ebay", {})
    if not ebay.get("client_id") or not ebay.get("client_secret"):
        return jsonify({"error": "Enter and save your App ID and Cert ID first"}), 400
    mismatch = _ebay_key_mismatch(ebay)
    if mismatch:
        return jsonify({"error": mismatch}), 400
    try:
        token = _ensure_app_token(ebay, force=True)
        return jsonify({"success": True, "message": "Credentials valid — app token acquired",
                        "token_preview": token[:12] + "…"})
    except Exception as e:
        msg = str(e)
        if "invalid_client" in msg:
            msg = "eBay rejected these credentials (invalid_client). Double-check the App ID and Cert ID match your selected environment."
        return jsonify({"error": msg}), 502


@app.route("/api/ebay/research", methods=["GET"])
def api_ebay_research():
    item = (request.args.get("item") or "").strip()
    if not item:
        return jsonify({"error": "item is required"}), 400
    cfg  = load_config()
    ebay = cfg.get("ebay", {})
    if not ebay.get("client_id") or not ebay.get("client_secret"):
        return jsonify({"error": "eBay API credentials not set — configure them in Settings"}), 400
    mismatch = _ebay_key_mismatch(ebay)
    if mismatch:
        return jsonify({"error": mismatch}), 400

    env = ebay.get("environment", "sandbox")
    mkt = ebay.get("marketplace", "EBAY_AU")

    # Clean the query: drop parentheticals and overly long tails that hurt matching
    import re as _re
    clean = _re.sub(r"\(.*?\)", " ", item)
    clean = _re.sub(r"\s+", " ", clean).strip()
    words = clean.split()
    if len(words) > 8:
        clean = " ".join(words[:8])
    query = clean or item

    try:
        token = _ensure_app_token(ebay)
    except Exception as e:
        return jsonify({"error": f"Could not authenticate with eBay: {e}"}), 502

    def summarise(rows):
        """Tag outliers and summarise on the remaining 'normal' prices.

        Two-stage filter so high-priced multi-packs (e.g. a case of 6 booster
        boxes) never inflate the average:
          1. Title keywords flag obvious multi-packs/cases — reliable even when
             they make up a large share of results (where IQR alone fails).
          2. IQR removes any remaining statistical outliers from what's left.
        Flagged items still appear in the list, just excluded from the stats."""
        priced = [r for r in rows if r.get("price")]
        for r in rows:
            r["outlier"] = False
        if not priced:
            return {"count": 0, "avg": 0, "min": 0, "max": 0, "median": 0, "excluded": 0}

        def _quantile(data, q):
            if len(data) == 1:
                return data[0]
            pos = (len(data) - 1) * q
            lo = int(pos)
            frac = pos - lo
            if lo + 1 < len(data):
                return data[lo] + (data[lo + 1] - data[lo]) * frac
            return data[lo]

        # Stage 1 — keyword-based multipack/case detection
        for r in priced:
            if _MULTIPACK_RE.search(r.get("title", "")):
                r["outlier"] = True

        # Stage 2 — ratio-to-median band on the remaining prices.
        # The median is robust to outliers, so anything priced far below or above
        # it is almost certainly a different product (a single promo card, loose
        # cards, a half box, or a case) rather than the item being researched.
        normal = [r for r in priced if not r["outlier"]]
        nprices = sorted(r["price"] for r in normal)
        if len(nprices) >= 4:
            med = _quantile(nprices, 0.5)
            if med > 0:
                lower, upper = med * 0.4, med * 2.5
                for r in normal:
                    if r["price"] < lower or r["price"] > upper:
                        r["outlier"] = True

        kept = sorted(r["price"] for r in priced if not r["outlier"])
        if not kept:                       # everything flagged — fall back to all
            for r in priced:
                r["outlier"] = False
            kept = sorted(r["price"] for r in priced)

        return {
            "count":    len(kept),
            "avg":      round(sum(kept) / len(kept), 2),
            "min":      round(kept[0], 2),
            "max":      round(kept[-1], 2),
            "median":   round(_quantile(kept, 0.5), 2),
            "excluded": len(priced) - len(kept),
        }

    result = {"ok": True, "item": item, "query": query, "marketplace": mkt, "environment": env}

    def _search(fn):
        """Run a search; on a 401 (stale token) refetch the token once and retry."""
        nonlocal token
        try:
            return fn(token)
        except Exception as e:
            if "401" in str(e):
                token = _ensure_app_token(ebay, force=True)
                return fn(token)
            raise

    # Active listings (Browse API — generally available)
    try:
        active = _search(lambda t: ebay_api.search_active(t, query, env, mkt, 10))
        result["active"] = {"items": active, "summary": summarise(active)}
    except Exception as e:
        result["active"] = {"error": str(e)}

    # Sold listings — try the Insights API first, then fall back to scraping
    # eBay's public "sold listings" page (works without special API access).
    try:
        sold = _search(lambda t: ebay_api.search_sold(t, query, env, mkt, 10))
        result["sold"] = {"items": sold, "summary": summarise(sold), "source": "api"}
    except Exception:
        try:
            sold = ebay_api.scrape_sold(query, mkt, 10)
            result["sold"] = {"items": sold, "summary": summarise(sold), "source": "scrape"}
        except Exception as e2:
            result["sold"] = {"error": str(e2)}

    return jsonify(result)


# ── Listings API (eBay listing pipeline) ─────────────────────────────────────

def _ebay_user_ctx():
    """Return (access_token, environment, marketplace, ebay_cfg) or raise."""
    ebay = _ebay_cfg()
    if not ebay.get("access_token"):
        raise ebay_listing.EbayListingError(
            None, "eBay not connected — connect in Settings. (Listing needs new "
                  "permissions, so reconnect even if orders sync already works.)")
    ebay = _ensure_ebay_token(ebay)
    return (ebay["access_token"], ebay.get("environment", "sandbox"),
            ebay.get("marketplace", "EBAY_AU"), ebay)


@app.route("/api/listings", methods=["GET"])
def api_get_listings():
    return jsonify(database.get_listings(request.args.get("status")))


@app.route("/api/listings", methods=["POST"])
def api_create_listing():
    try:
        listing_id = database.save_listing(request.json or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True, "id": listing_id}), 201


def _try_autofill_category(draft):
    """Best-effort: use the product title to grab the eBay category and its
    required/recommended item specifics, so a from-inventory draft comes back
    with the impersonal listing details already filled. Silently leaves the
    draft blank if eBay isn't configured/reachable."""
    ebay = _ebay_cfg()
    if not ebay.get("client_id") or not draft.get("title"):
        return
    try:
        env = ebay.get("environment", "sandbox")
        mkt = ebay.get("marketplace", "EBAY_AU")
        token = _ensure_app_token(ebay)
        cat = ebay_listing.best_category(token, env, mkt, draft["title"])
        if not cat:
            return
        draft["category_id"] = cat["id"]
        aspects = ebay_listing.get_item_aspects(token, env, mkt, cat["id"])
        seeded = {a["name"]: "" for a in aspects if a.get("required") or a.get("recommended")}
        if seeded:
            draft["aspects"] = seeded
    except Exception as e:
        logging.getLogger("margin_mate").info("category auto-fill skipped: %s", e)


@app.route("/api/listings/from-inventory/<int:inv_id>", methods=["POST"])
def api_listing_from_inventory(inv_id):
    """Draft an eBay listing from an inventory item — reuses an existing open
    draft for that item rather than creating duplicates."""
    inv = database.get_inventory_item(inv_id)
    if not inv:
        return jsonify({"error": "Inventory item not found"}), 404
    existing = database.get_listing_for_inventory(inv_id)
    if existing:
        return jsonify({"success": True, "listing": existing, "reused": True}), 201
    draft = database.build_listing_from_inventory(inv)
    _try_autofill_category(draft)
    listing_id = database.save_listing(draft)
    return jsonify({"success": True, "listing": database.get_listing(listing_id)}), 201


@app.route("/api/listings/<int:listing_id>", methods=["PUT"])
def api_update_listing(listing_id):
    data = dict(request.json or {})
    data["id"] = listing_id
    database.save_listing(data)
    return jsonify({"success": True})


@app.route("/api/listings/<int:listing_id>", methods=["DELETE"])
def api_delete_listing(listing_id):
    database.delete_listing(listing_id)
    return jsonify({"success": True})


@app.route("/api/listings/<int:listing_id>/images", methods=["POST"])
def api_listing_upload_image(listing_id):
    listing = database.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Listing not found"}), 404
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "No file supplied"}), 400
    try:
        token, env, marketplace, _ = _ebay_user_ctx()
        url = ebay_listing.upload_picture(token, env, f.read(),
                                          filename=f.filename, marketplace=marketplace)
    except ebay_listing.EbayListingError as e:
        return jsonify({"error": str(e)}), 502
    urls = (listing.get("image_urls") or []) + [url]
    database.save_listing({"id": listing_id, "image_urls": urls})
    return jsonify({"success": True, "image_urls": urls})


@app.route("/api/listings/<int:listing_id>/generate-description", methods=["POST"])
def api_listing_generate_description(listing_id):
    listing = database.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Listing not found"}), 404
    try:
        description = listing_ai.generate_description(
            listing, listing.get("image_urls") or [], load_config())
    except listing_ai.ListingAiError as e:
        return jsonify({"error": str(e)}), 502
    database.save_listing({"id": listing_id, "description": description})
    return jsonify({"success": True, "description": description})


def _publish_one(listing):
    token, env, _, ebay = _ebay_user_ctx()
    location = ebay_listing.ensure_location(
        token, env, ebay.get("location_postcode", "3000"))
    result = ebay_listing.publish_listing(token, env, listing, location)
    database.mark_listing_published(listing["id"], result["offer_id"], result["listing_id"])
    return result


@app.route("/api/listings/<int:listing_id>/publish", methods=["POST"])
def api_listing_publish(listing_id):
    listing = database.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Listing not found"}), 404
    try:
        result = _publish_one(listing)
    except ebay_listing.EbayListingError as e:
        database.mark_listing_error(listing_id, str(e))
        return jsonify({"error": str(e)}), 502
    return jsonify({"success": True, **result})


@app.route("/api/listings/bulk-publish", methods=["POST"])
def api_listing_bulk_publish():
    ids = (request.json or {}).get("ids", [])
    succeeded, failed = [], []
    for listing_id in ids:
        listing = database.get_listing(listing_id)
        if not listing:
            failed.append({"id": listing_id, "sku": None, "error": "Listing not found"})
            continue
        try:
            result = _publish_one(listing)
            succeeded.append({"id": listing_id, "sku": listing["sku"],
                              "listing_id": result["listing_id"]})
        except ebay_listing.EbayListingError as e:
            database.mark_listing_error(listing_id, str(e))
            failed.append({"id": listing_id, "sku": listing["sku"], "error": str(e)})
    return jsonify({"succeeded": succeeded, "failed": failed})


@app.route("/api/listings/<int:listing_id>/end", methods=["POST"])
def api_listing_end(listing_id):
    listing = database.get_listing(listing_id)
    if not listing:
        return jsonify({"error": "Listing not found"}), 404
    if not listing.get("offer_id"):
        return jsonify({"error": "Listing was never published"}), 400
    try:
        token, env, _, _ = _ebay_user_ctx()
        ebay_listing.end_listing(token, env, listing["offer_id"])
    except ebay_listing.EbayListingError as e:
        return jsonify({"error": str(e)}), 502
    database.mark_listing_ended(listing_id)
    return jsonify({"success": True})


@app.route("/api/listing-templates", methods=["GET"])
def api_get_listing_templates():
    return jsonify(database.get_listing_templates())


@app.route("/api/listing-templates", methods=["POST"])
def api_save_listing_template():
    tpl_id = database.save_listing_template(request.json or {})
    return jsonify({"success": True, "id": tpl_id})


@app.route("/api/ebay/category-suggestions", methods=["GET"])
def api_ebay_category_suggestions():
    query = (request.args.get("q") or "").strip()
    if not query:
        return jsonify({"error": "q is required"}), 400
    ebay = _ebay_cfg()
    try:
        token = _ensure_app_token(ebay)
        suggestions = ebay_listing.suggest_categories(
            token, ebay.get("environment", "sandbox"),
            ebay.get("marketplace", "EBAY_AU"), query)
    except (ebay_listing.EbayListingError, Exception) as e:
        return jsonify({"error": str(e)}), 502
    return jsonify(suggestions)


@app.route("/api/ebay/category-aspects", methods=["GET"])
def api_ebay_category_aspects():
    category_id = (request.args.get("category_id") or "").strip()
    if not category_id:
        return jsonify({"error": "category_id is required"}), 400
    ebay = _ebay_cfg()
    try:
        token = _ensure_app_token(ebay)
        aspects = ebay_listing.get_item_aspects(
            token, ebay.get("environment", "sandbox"),
            ebay.get("marketplace", "EBAY_AU"), category_id)
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    return jsonify(aspects)


@app.route("/api/ebay/policies", methods=["GET"])
def api_ebay_policies():
    try:
        token, env, marketplace, _ = _ebay_user_ctx()
        return jsonify(ebay_listing.get_policies(token, env, marketplace))
    except ebay_listing.EbayListingError as e:
        return jsonify({"error": str(e)}), 502


# ── Utilities API ────────────────────────────────────────────────────────────

# State → representative (capital city) postcode for Click & Collect lookups
_KMART_STATE_POSTCODES = {
    "NSW": "2000", "VIC": "3000", "QLD": "4000", "SA": "5000",
    "WA":  "6000", "TAS": "7000", "NT":  "0800", "ACT": "2600",
}
_KMART_GQL = "https://api.kmart.com.au/gateway/graphql"
_kmart_session = None


def _kmart_prime():
    """Create a curl_cffi session impersonating Chrome and prime Akamai cookies."""
    from curl_cffi import requests as creq
    sess = creq.Session(impersonate="chrome")
    sess.get("https://www.kmart.com.au/", timeout=20)
    return sess


def _kmart_query(keycode, postcode):
    """Run getProductAvailability for one keycode + postcode. Returns availability dict."""
    import json as _json, urllib.parse
    global _kmart_session

    query = ("query getProductAvailability($input:ProductAvailabilityQueryInput!)"
             "{getProductAvailability(input:$input){availability{"
             "HOME_DELIVERY{keycode poolName stock{available}} "
             "CLICK_AND_COLLECT{stock{totalAvailable} locations{location{state postcode}}}}}}")
    variables = {"input": {
        "country": "AU",
        "fulfilmentMethods": ["HOME_DELIVERY", "CLICK_AND_COLLECT"],
        "products": [{
            # quantity caps the returned "available" figure, so request a huge
            # number to surface the true national stock level.
            "keycode": keycode, "quantity": 999999,
            "isClickAndCollectOnly": False, "isNationalInventory": True,
        }],
        "postcode": postcode,
    }}
    qs = urllib.parse.urlencode({
        "operationName": "getProductAvailability",
        "query": query,
        "variables": _json.dumps(variables),
    })
    url = f"{_KMART_GQL}?{qs}"
    headers = {"Referer": "https://www.kmart.com.au/", "accept": "*/*"}

    def _do():
        return _kmart_session.get(url, headers=headers, timeout=25)

    if _kmart_session is None:
        _kmart_session = _kmart_prime()
    resp = _do()
    # Re-prime once if Akamai blocked (cookies expired)
    if resp.status_code == 403:
        _kmart_session = _kmart_prime()
        resp = _do()

    if resp.status_code != 200:
        raise RuntimeError(f"Kmart returned HTTP {resp.status_code}")
    data = _json.loads(resp.text)
    if "errors" in data:
        raise RuntimeError(data["errors"][0].get("message", "GraphQL error"))
    avail = data.get("data", {}).get("getProductAvailability", {}).get("availability")
    if avail is None:
        raise RuntimeError("No availability data — SKU may not exist")
    return avail


@app.route("/api/tracking", methods=["GET"])
def api_tracking_timeline():
    """Unified 'all orders + latest status' view — email/scrape data + courier
    snapshot per order."""
    return jsonify(courier_tracker.get_order_timeline(database))


@app.route("/api/tracking/check", methods=["POST"])
def api_tracking_check():
    """Poll couriers for every open shipped order with a tracking number."""
    try:
        verify = load_config().get("tracking", {}).get("verify")
        return jsonify(courier_tracker.poll_open_trackings(database, verify=verify))
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/kmart/check-orders", methods=["POST"])
def api_kmart_check_orders():
    """Poll the user's own Kmart account for status changes on open orders."""
    try:
        result = kmart_tracker.check_open_orders(load_config(), database)
    except kmart_tracker.KmartTrackerError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    return jsonify(result)


@app.route("/api/utilities/kmart-stock", methods=["GET"])
def api_kmart_stock():
    sku    = (request.args.get("sku")    or "").strip()
    region = (request.args.get("region") or "National").strip()
    if not sku:
        return jsonify({"error": "SKU is required"}), 400

    try:
        # National Home Delivery number (postcode-independent pool).
        base = _kmart_query(sku, "3000")
    except Exception as e:
        return jsonify({"error": str(e)}), 502

    hd_list = base.get("HOME_DELIVERY") or []
    hd = hd_list[0] if hd_list else {}
    home_delivery = hd.get("stock", {}).get("available", 0)
    pool = hd.get("poolName")

    # Click & Collect per state (each state queried at its capital postcode).
    states_to_check = (
        list(_KMART_STATE_POSTCODES.items())
        if region == "National"
        else [(region, _KMART_STATE_POSTCODES.get(region, "3000"))]
    )

    state_rows = []
    for st, pc in states_to_check:
        try:
            avail = _kmart_query(sku, pc)
            cnc_list = avail.get("CLICK_AND_COLLECT") or []
            cnc = cnc_list[0] if cnc_list else {}
            total = cnc.get("stock", {}).get("totalAvailable", 0)
            stores = len(cnc.get("locations") or [])
        except Exception:
            total, stores = None, None
        state_rows.append({"state": st, "postcode": pc, "cnc_total": total, "stores": stores})

    return jsonify({
        "ok":            True,
        "sku":           sku,
        "region":        region,
        "home_delivery": home_delivery,
        "pool":          pool,
        "states":        state_rows,
    })


# ── Startup ───────────────────────────────────────────────────────────────────

def _start():
    database.init_db()
    fixed = database.rebuild_tracking_urls()
    if fixed:
        print(f"Rebuilt tracking URLs for {fixed} order(s)")
    try:
        reschedule_courier_tracker(load_config())
    except Exception as e:
        logging.getLogger("margin_mate").warning("courier tracker not scheduled at boot: %s", e)
scheduler.start()


if __name__ == "__main__":
    _start()

    # ── Desktop app mode ──────────────────────────────────────────────────────
    # Skip desktop mode only when explicitly requested (dev/debug use)
    _browser_only = os.environ.get("MARGIN_MATE_BROWSER") or "--browser" in sys.argv
    if not _browser_only:
        port = _find_free_port()
        _app_port = port

        flask_thread = threading.Thread(
            target=lambda: app.run(debug=False, port=port, use_reloader=False),
            daemon=True,
        )
        flask_thread.start()

        if not _wait_for_flask(port):
            print("Flask did not start in time", file=sys.stderr)
            sys.exit(1)

        url = f"http://localhost:{port}"

        # ── Attempt 1: pywebview native window ────────────────────────────────
        _webview_ok = False
        os.environ.setdefault("PYWEBVIEW_GUI", "edgechromium")
        try:
            import webview
            window = webview.create_window(
                "Margin Mate", url,
                width=1280, height=820, min_size=(900, 600),
            )
            webview.start()
            _webview_ok = True
        except Exception as e:
            print(f"pywebview failed ({e}), trying Edge app-mode", file=sys.stderr)

        if _webview_ok:
            sys.exit(0)

        # ── Attempt 2: Edge / Chrome in --app mode (no address bar) ──────────
        import subprocess
        _edge_candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            "msedge",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "chrome",
        ]
        _app_opened = False
        for _browser in _edge_candidates:
            try:
                subprocess.Popen(
                    [_browser, f"--app={url}",
                     "--no-first-run", "--disable-extensions",
                     f"--window-size=1280,820"],
                )
                _app_opened = True
                print(f"Opened in app-mode window via {_browser}", file=sys.stderr)
                break
            except (FileNotFoundError, OSError):
                continue

        if not _app_opened:
            # ── Attempt 3: plain browser fallback ─────────────────────────────
            print("No app-mode browser found, opening in default browser", file=sys.stderr)
            import webbrowser
            webbrowser.open(url)

        # Keep Flask alive while the window is open
        flask_thread.join()

    # ── Browser / dev mode (MARGIN_MATE_BROWSER=1 or --browser flag) ─────────
    else:
        port = _find_free_port()
        print(f"Order Tracker running at http://localhost:{port}")
        app.run(debug=False, port=port, use_reloader=False)
