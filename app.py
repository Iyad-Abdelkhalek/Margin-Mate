import os
import sys
import socket
import logging
import threading
from datetime import datetime, timezone, timedelta

from flask import (Flask, jsonify, request, render_template, send_from_directory,
                   Response, redirect)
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
import db_sync
import drop_recap
import product_images
import product_matcher
import recap_backgrounds


# ── Path setup ────────────────────────────────────────────────────────────────

_RESOURCE_DIR = paths.get_resource_dir()
_DATA_DIR = paths.get_data_dir()
_app_port = None          # set when Flask binds its port
CONFIG_PATH = os.path.join(_DATA_DIR, "config.json")

# Several error paths log through this; it was never defined, so the error
# handling itself would have failed with a NameError.
logger = logging.getLogger("margin_mate")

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

# Courier tracking. It was shelved once because the statuses it produced were
# not reliable enough to act on; it is back on a different footing: Australia
# Post and StarTrack (which refuse automated lookups) are tracked by the emails
# they send, Kmart by its own guest-tracking record, and only the carriers
# whose live tracking was verified against real parcels are polled. The switch
# still turns the tab, its page and the background poll on and off together.
TRACKING_ENABLED = True
email_status = {
    "last_check": None,
    "status": "idle",
    "message": "Not checked yet",
    "found": 0,
    # The last check that actually brought something in. Kept apart from the
    # latest check, because the scan runs every few minutes on its own: a
    # check that imported nine orders was overwritten a minute later by one
    # that found nothing left, and "0 new" read as if nothing had come in.
    "last_import_at": None,
    "last_import_count": 0,
}
_check_lock = threading.Lock()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _now():
    return datetime.now(timezone.utc).isoformat()


def _today():
    return datetime.now(timezone.utc).date().isoformat()


DEFAULT_PORT = 8770


def _port_is_free(port: int) -> bool:
    """Deliberately WITHOUT SO_REUSEADDR.

    On Windows that option behaves like SO_REUSEPORT: the bind succeeds even
    when another process is already listening, so the probe would answer "free"
    for a port in use and two instances would fight over it.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _find_free_port() -> int:
    """The port to serve on: the configured one when it is available.

    A random port each launch makes OAuth impossible -- eBay matches the
    redirect URL exactly against the one registered in the developer console,
    and http://localhost:53421/... is a different URL tomorrow. So prefer a
    stable port and only fall back to a random one if it is genuinely taken.

    Override with MARGIN_MATE_PORT, or config.json {"port": 1234}.
    """
    preferred = os.environ.get("MARGIN_MATE_PORT")
    if not preferred:
        try:
            preferred = (load_config() or {}).get("port")
        except Exception:
            preferred = None
    try:
        preferred = int(preferred) if preferred else DEFAULT_PORT
    except (TypeError, ValueError):
        preferred = DEFAULT_PORT

    if _port_is_free(preferred):
        return preferred
    logging.getLogger("margin_mate").warning(
        "port %s is busy — falling back to a random one, which will break the "
        "eBay callback URL until you free it", preferred)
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


_VALID_THEMES = ("money-ink", "daylight", "midnight", "holo")
_DEFAULT_PREFERENCES = {"currency": "AUD", "locale": "en-AU", "tax_rate": None,
                        "onboarding_complete": False, "theme": "money-ink",
                        "fx_margin_pct": 3.0,
                        "presale_window_business_days": 40}


def load_config():
    import json
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    prefs = cfg.setdefault("preferences", {})
    for k, v in _DEFAULT_PREFERENCES.items():
        prefs.setdefault(k, v)
    return cfg


_config_lock = threading.Lock()


def save_config(cfg):
    """Write the whole file, then swap it in.

    Writing in place let two writers (a token refresh and a settings save)
    interleave, and a shorter file written over a longer one left the old
    tail behind it: invalid JSON, and every job that reads the config --
    email, tracking, reminders -- failing until it was fixed by hand.
    """
    import json
    with _config_lock:
        tmp = f"{CONFIG_PATH}.tmp-{os.getpid()}-{threading.get_ident()}"
        with open(tmp, "w") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, CONFIG_PATH)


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
        if count:
            email_status["last_import_at"] = email_status["last_check"]
            email_status["last_import_count"] = count
            email_status["message"] = f"Done — {count} new or updated"
        else:
            email_status["message"] = "Up to date — nothing new"
        if getattr(checker, "fetch_failures", 0):
            # Gmail dropped the connection for part of the window; what was
            # missed is picked up by the next check.
            email_status["message"] += " · partly checked, will retry"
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
    if TRACKING_ENABLED and tracking.get("auto_check", True):
        hours = max(1, int(tracking.get("check_interval_hours", 6)))
        scheduler.add_job(
            run_courier_check, "interval", hours=hours,
            id="courier_check", misfire_grace_time=600,
        )


def run_ebay_sync():
    """Scheduled eBay pull. Never raises: a scheduler job that throws just
    disappears from the log, so failures are recorded in the sync state where
    the Settings page can show them."""
    try:
        import ebay_sync
        cfg = load_config()
        ebay = _ensure_ebay_token(cfg.get("ebay", {}))
        if ebay.get("needs_reconnect") or not ebay.get("access_token"):
            database.set_ebay_sync_state(
                last_error="eBay needs reconnecting" if ebay.get("needs_reconnect")
                else "eBay not connected")
            return
        cfg["ebay"] = ebay
        result = ebay_sync.run_sync(database, cfg)
        logging.getLogger("margin_mate").info("ebay sync: %s", result)
    except Exception as e:                # noqa: BLE001 - recorded, never raised
        logging.getLogger("margin_mate").warning("ebay sync failed: %s", e)
        try:
            database.set_ebay_sync_state(last_error=str(e))
        except Exception:
            pass


def run_db_sync():
    """Every few minutes while the app is open: send this machine's edits up,
    or bring the other machine's down. Never raises -- it's a scheduler job."""
    try:
        result = db_sync.auto_sync(database.DB_PATH, load_config())
        if result.get("action") or not result.get("ok"):
            logging.getLogger("margin_mate").info("db sync: %s", result)
    except Exception as e:                      # noqa: BLE001 - logged, never raised
        logging.getLogger("margin_mate").warning("db sync failed: %s", e)


def reschedule_db_sync(cfg):
    if scheduler.get_job("db_sync"):
        scheduler.remove_job("db_sync")
    if db_sync.get_backend(cfg) is not None:
        scheduler.add_job(run_db_sync, "interval", minutes=10, id="db_sync",
                          max_instances=1, coalesce=True, misfire_grace_time=600)


_close_push_done = threading.Event()
# How long closing waits on the push. A dead connection must not hold the
# window open; a push cut off part-way is safe, because the marker is only
# replaced after the database has landed.
CLOSE_PUSH_WAIT_SECONDS = 20


def _push_on_exit():
    """Closing the app sends its edits up, so the other machine opens on them.

    Runs once: from the window's closing event, and from atexit for the paths
    that never had a window (browser mode, Ctrl+C)."""
    if _close_push_done.is_set():
        return
    _close_push_done.set()
    try:
        result = db_sync.auto_sync(database.DB_PATH, load_config(), allow_pull=False)
        # Every outcome is written, "nothing to send" included: a close that
        # leaves no line is the only sign the push never ran at all. Flushed,
        # because Quit on macOS ends the process without flushing Python's
        # buffers.
        print(f"Sync on close: {result.get('reason')}", flush=True)
    except Exception as e:                      # noqa: BLE001 - closing must still close
        print(f"Sync on close failed: {e}", file=sys.stderr, flush=True)


def _push_before_close():
    """The window's closing event. Quit (Cmd+Q, the menu, the Dock) ends the
    process from inside macOS without ever returning to Python, so atexit
    never runs and the push on close was silently skipped. This event fires
    for Quit and for the close button, on Mac and Windows, before either goes
    ahead. Returns None: returning False would cancel the close."""
    t = threading.Thread(target=_push_on_exit, daemon=True)
    t.start()
    t.join(CLOSE_PUSH_WAIT_SECONDS)
    if t.is_alive():
        print("Sync on close: still sending after "
              f"{CLOSE_PUSH_WAIT_SECONDS}s, closing anyway", flush=True)


def reschedule_ebay_sync(cfg):
    ebay = cfg.get("ebay", {})
    if scheduler.get_job("ebay_sync"):
        scheduler.remove_job("ebay_sync")
    # Off unless connected: polling with no token just writes errors.
    if ebay.get("sync_auto") and ebay.get("refresh_token"):
        minutes = max(5, int(ebay.get("sync_interval_minutes") or 15))
        scheduler.add_job(
            run_ebay_sync, "interval", minutes=minutes,
            id="ebay_sync", misfire_grace_time=600,
        )


def run_daily_reminders():
    """Discord alerts for presell lead time and upcoming subscription charges."""
    try:
        import discord_notify
        import reminders
        result = reminders.run_daily_reminders(load_config(), database, discord_notify)
        logging.getLogger("margin_mate").info("daily reminders: %s", result)
    except Exception as e:
        logging.getLogger("margin_mate").error("daily reminders failed: %s", e)


def reschedule_reminders(cfg):
    """Daily reminder sweep at a predictable local hour, PLUS a catch-up shortly
    after launch.

    The cron alone isn't enough on the desktop: this app is opened and closed,
    not left running, so a 9am job simply never fires and due subscription
    charges are never posted. The catch-up makes "open the app" the trigger.
    Both paths are idempotent — posting is guarded by the cycle roll and alerts
    by the notifications log — so running twice in a day is harmless."""
    discord = cfg.get("discord", {})
    for job_id in ("daily_reminders", "reminders_catchup"):
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
    if discord.get("enabled", True):
        hour = max(0, min(23, int(discord.get("hour", 9))))
        scheduler.add_job(
            run_daily_reminders, "cron", hour=hour, minute=0,
            id="daily_reminders", misfire_grace_time=6 * 3600,
        )
        # 20s in, so the UI is up first and a slow webhook can't delay launch.
        scheduler.add_job(
            run_daily_reminders, "date",
            run_date=datetime.now(timezone.utc) + timedelta(seconds=20),
            id="reminders_catchup", misfire_grace_time=300,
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
    return render_template("index.html", asset_v=_asset_version(),
                           tracking_enabled=TRACKING_ENABLED)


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
    result = database.update_order(order_id, request.json or {})
    if not result:
        return jsonify({"success": False, "error": "Order not found"}), 404
    # `warning` is set when the edit changed stock we couldn't safely rebuild
    # (e.g. units already sold) — the UI surfaces it rather than failing.
    return jsonify({"success": True, "warning": result.get("warning")})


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
    """Scan the inbox. `since` (YYYY-MM-DD) scans from that date to today;
    `today_only` scans just today; neither uses the configured scan_days_back."""
    data = request.json or {}
    days = None
    if data.get("today_only"):
        days = 0
    elif data.get("since"):
        try:
            start = datetime.strptime(str(data["since"])[:10], "%Y-%m-%d").date()
        except ValueError:
            return jsonify({"error": "since must be YYYY-MM-DD"}), 400
        today = datetime.now(timezone.utc).date()
        if start > today:
            return jsonify({"error": "That date is in the future."}), 400
        days = (today - start).days
    t = threading.Thread(target=run_email_check, kwargs={"days_override": days}, daemon=True)
    t.start()
    return jsonify({"success": True, "days": days})



@app.route("/api/email/status", methods=["GET"])
def api_email_status():
    return jsonify(email_status)


@app.route("/api/ebay/trailing-sales", methods=["GET"])
def api_ebay_trailing_sales():
    """Trailing-12-month eBay sales + the fee tier they imply, so the Settings
    toggle can be checked against reality rather than guessed."""
    return jsonify(database.get_ebay_trailing_sales())


# ── Bot service income ───────────────────────────────────────────────────────

@app.route("/api/bot-income", methods=["GET"])
def api_get_bot_income():
    return jsonify(database.get_bot_income(request.args.get("status")))


@app.route("/api/bot-income/parse", methods=["POST"])
def api_parse_bot_message():
    """Preview a pasted cook report. Parses only — nothing is saved until the
    user confirms, so a misread can't quietly create income rows."""
    import bot_message
    data = request.json or {}
    text = data.get("text", "")
    if not str(text).strip():
        return jsonify({"error": "Paste a message first"}), 400
    # use_ai: None lets the rules parser win when it reads the message cleanly
    # and only pays for a model call when it doesn't; True forces a re-read.
    return jsonify(bot_message.parse_report(
        text, cfg=load_config(), use_ai=data.get("use_ai")))


@app.route("/api/bot-income/import", methods=["POST"])
def api_import_bot_message():
    """Create one income row per job from a reviewed report."""
    data = request.json or {}
    client = (data.get("client") or "").strip()
    jobs = data.get("jobs") or []
    if not jobs:
        return jsonify({"error": "Nothing to import"}), 400
    # A per-checkout report names a different client on every block, so the
    # top-level one is only required when the jobs don't carry their own.
    if not client and not all((j.get("client") or "").strip() for j in jobs):
        return jsonify({"error": "Client is required"}), 400

    created, errors = [], []
    for job in jobs:
        try:
            created.append(database.add_bot_income({
                "client": (job.get("client") or "").strip() or client,
                "drop_name": job.get("drop_name"),
                "fee": job.get("fee"),
                "checkouts": job.get("checkouts"),
                "income_date": data.get("income_date"),
                "status": data.get("status") or "unpaid",
                # Checkout links are used to verify the count at parse time but
                # deliberately not stored — they're dead URLs once the drop is
                # over and only bloat the notes field.
                "notes": job.get("notes") or None,
            }))
        except ValueError as e:
            errors.append(f"{job.get('drop_name', '?')}: {e}")
    return jsonify({"success": True, "created": len(created), "errors": errors}), 201


@app.route("/api/bot-income/stats", methods=["GET"])
def api_bot_income_stats():
    return jsonify(database.get_bot_income_stats(
        request.args.get("start"), request.args.get("end")))


@app.route("/api/bot-income", methods=["POST"])
def api_add_bot_income():
    try:
        new_id = database.add_bot_income(request.json or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True, "id": new_id}), 201


@app.route("/api/bot-income/<int:income_id>", methods=["PUT"])
def api_update_bot_income(income_id):
    try:
        ok = database.update_bot_income(income_id, request.json or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not ok:
        return jsonify({"error": "Entry not found or nothing to update"}), 404
    return jsonify({"success": True})


@app.route("/api/bot-income/<int:income_id>", methods=["DELETE"])
def api_delete_bot_income(income_id):
    if not database.delete_bot_income(income_id):
        return jsonify({"error": "Entry not found"}), 404
    return jsonify({"success": True})


# ── Presales ─────────────────────────────────────────────────────────────────

@app.route("/api/presales/candidates", methods=["GET"])
def api_presale_candidates():
    """Orders you can presell against: shipped, or landing inside the window.

    `?all=1` lists every open order instead, each labelled within / outside the
    window or undated -- what the Presales page shows. Today asks without it.
    """
    cfg = load_config()
    items = database.get_presale_candidates(cfg, include_all=request.args.get("all") == "1")
    # One row per product: what you can presell is a property of the product,
    # not of the order it happens to have arrived on.
    groups = database.group_presale_candidates(items)
    # Claude answers any new "same product?" pairs first, so a confident
    # "same" is already combined below and only unsure ones reach the user.
    matcher = "claude" if product_matcher.has_api_key(cfg) else "no-key"
    try:
        if matcher == "claude" and database.auto_judge_presale_pairs(groups, cfg):
            groups = database.group_presale_candidates(items)
    except product_matcher.MatcherUnavailable:
        matcher = "unavailable"
    except Exception as e:                      # noqa: BLE001 - the page still loads
        logger.warning("auto-matching presale products failed: %s", e)
        matcher = "unavailable"
    return jsonify({
        "window_business_days": database.presale_window_days(cfg),
        "items": items,
        "groups": groups,
        # Wordings that might be one product. Offered, never applied: on this
        # data similarity ranks a genuinely different pair ABOVE the real
        # duplicate, so only the user can settle it.
        "possible_duplicates": database.presale_duplicate_suggestions(groups),
        "matcher": matcher,
    })


@app.route("/api/presales/same-product", methods=["POST"])
def api_presale_same_product():
    """Record that two candidate wordings are (or are not) one product.

    Written to the same store the inventory de-duplicator uses, so a decision
    made here also stops those two rows being offered as a pair there.
    """
    import inventory_dedupe
    data = request.json or {}
    a, b = (data.get("a") or "").strip(), (data.get("b") or "").strip()
    if not a or not b:
        return jsonify({"error": "two product names are required"}), 400
    database.save_dedupe_verdict(
        inventory_dedupe.pair_key(a, b), bool(data.get("same")), 1.0, "user",
        "confirmed on the presales screen")
    return jsonify({"success": True})


@app.route("/api/orders/<int:order_id>/expected-arrival", methods=["PUT"])
def api_set_expected_arrival(order_id):
    """The user's own arrival date, for orders no email or courier dated.
    Empty clears it and hands the order back to the parsed sources."""
    value = (request.json or {}).get("expected_arrival") or None
    if not database.update_order(order_id, {"expected_arrival": value}):
        return jsonify({"error": "Order not found"}), 404
    return jsonify({"success": True, "expected_arrival": value})


@app.route("/api/presales", methods=["GET"])
def api_get_presales():
    return jsonify(database.get_presales(request.args.get("status")))


@app.route("/api/presales", methods=["POST"])
def api_add_presale():
    try:
        pid = database.add_presale(request.json or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True, "id": pid}), 201


@app.route("/api/presales/<int:presale_id>/status", methods=["POST"])
def api_set_presale_status(presale_id):
    status = (request.json or {}).get("status", "")
    try:
        ok = database.set_presale_status(presale_id, status)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not ok:
        return jsonify({"error": "Presale not found"}), 404
    return jsonify({"success": True})


@app.route("/api/presales/bundle", methods=["POST"])
def api_add_presale_bundle():
    """Several items sold to one customer for one price."""
    try:
        result = database.add_presale_bundle(request.json or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True, **result}), 201


@app.route("/api/presales/<int:presale_id>", methods=["PUT"])
def api_update_presale(presale_id):
    """Edit a presale that has not arrived yet."""
    row, err = database.update_presale(presale_id, request.json or {})
    if err:
        return jsonify({"error": err}), 400 if row is None else 200
    return jsonify(row)


@app.route("/api/presales/<int:presale_id>/arrived", methods=["POST"])
def api_presale_arrived(presale_id):
    """The goods landed: stock comes in and the presold units become a sale."""
    data = request.json or {}
    raw_ship = data.get("shipping_cost")
    result, err = database.mark_presale_arrived(
        presale_id, data.get("sale_date"),
        shipping_cost=None if raw_ship in (None, "") else float(raw_ship))
    if err:
        return jsonify({"error": err}), 400
    return jsonify(result)


@app.route("/api/presales/<int:presale_id>", methods=["DELETE"])
def api_delete_presale(presale_id):
    if not database.delete_presale(presale_id):
        return jsonify({"error": "Presale not found"}), 404
    return jsonify({"success": True})


# ── Product name matching ────────────────────────────────────────────────────

@app.route("/api/matching/queue", methods=["GET"])
def api_match_queue():
    """Names the matcher wasn't confident enough to link on its own."""
    return jsonify(database.get_match_queue(request.args.get("status", "pending")))


@app.route("/api/matching/queue/<int:queue_id>/resolve", methods=["POST"])
def api_resolve_match(queue_id):
    """Apply the user's choice. inventory_id null records a confirmed 'no match'
    so the same wording is never queued again."""
    data = request.json or {}
    inv_id = data.get("inventory_id")
    if not database.resolve_match(queue_id, inv_id):
        return jsonify({"error": "Queue item not found"}), 404
    return jsonify({"success": True})


@app.route("/api/matching/test", methods=["POST"])
def api_match_test():
    """Resolve a single name — used by the UI to preview a match."""
    import product_matcher
    data = request.json or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        return jsonify(product_matcher.match_product(
            database, name, retailer=data.get("retailer"), cfg=load_config()))
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/inventory/duplicates", methods=["GET"])
def api_inventory_duplicates():
    """Inventory rows that look like the same product split across two lines."""
    import inventory_dedupe
    try:
        return jsonify(inventory_dedupe.find_duplicates(
            database, cfg=load_config(),
            recheck=request.args.get("recheck") == "1"))
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/inventory/merge", methods=["POST"])
def api_inventory_merge():
    """Fold one inventory row into another. Destructive, so the UI confirms."""
    data = request.json or {}
    try:
        return jsonify(database.merge_inventory_items(
            data.get("keep_id"), data.get("drop_id")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/inventory/not-duplicate", methods=["POST"])
def api_inventory_not_duplicate():
    """Remember that two names are different products, so the scan drops them."""
    data = request.json or {}
    a, b = (data.get("name_a") or "").strip(), (data.get("name_b") or "").strip()
    if not a or not b:
        return jsonify({"error": "name_a and name_b are required"}), 400
    database.reject_duplicate(a, b)
    return jsonify({"success": True})


# ── Fetcher: review order emails before importing ────────────────────────────

@app.route("/api/fetcher/merchants", methods=["GET"])
def api_fetcher_merchants():
    """The retailers we have parsers for, for the Fetcher's dropdown."""
    cfg = load_config()
    names = [m for m in cfg.get("merchants", {}).keys()
             if ep.PARSERS.get(m.lower()) or ep.rp.find_parser is not None]
    return jsonify(sorted(names))


@app.route("/api/fetcher/accounts", methods=["GET"])
def api_fetcher_accounts():
    """The configured mailboxes, for the Fetcher's account picker. Usernames
    only — passwords never leave the config."""
    accounts = ep._get_imap_accounts(load_config().get("imap", {}))
    return jsonify([{"username": a.get("username"), "host": a.get("host")}
                    for a in accounts])


@app.route("/api/fetcher/fetch", methods=["POST"])
def api_fetcher_fetch():
    """Dry-run: fetch + parse order emails for a date range / retailer / mailbox
    and return them for review. Writes nothing."""
    data = request.json or {}
    since = data.get("since")
    before = data.get("before")
    merchant = data.get("merchant") or None
    account = data.get("account") or None
    for label, val in (("since", since), ("before", before)):
        if val:
            try:
                datetime.strptime(str(val)[:10], "%Y-%m-%d")
            except ValueError:
                return jsonify({"error": f"{label} must be YYYY-MM-DD"}), 400
    try:
        checker = ep.EmailChecker(load_config())
        candidates = checker.collect_candidates(
            merchant_filter=merchant, since=since, before=before,
            account_filter=account)
        return jsonify({"candidates": candidates, "count": len(candidates)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"Fetch failed: {e}"}), 502


@app.route("/api/fetcher/commit", methods=["POST"])
def api_fetcher_commit():
    """Import the rows the user ticked, by carrying out each email's plan --
    the same thing the inbox scan does with it. A row stands for one order and
    holds every email about it; they are applied oldest first. Rows with no
    plan (an old client) are refused rather than saved without the rules."""
    data = request.json or {}
    selected = data.get("orders") or []
    checker = ep.EmailChecker(load_config())
    plans, skipped = [], 0
    for entry in selected:
        got = [p for p in (entry.get("plans") or []) if p.get("email_uid") and p.get("action")]
        if not got:
            skipped += 1
            continue
        plans.extend(got)
    plans.sort(key=lambda p: p.get("received_at") or "")
    added = 0
    for plan in plans:
        if plan.get("action") not in ep._CHANGES:
            continue
        try:
            if checker._apply(plan):
                added += 1
            else:
                skipped += 1          # already in the ledger
        except Exception as e:      # noqa: BLE001 - one bad email must not stop the rest
            logging.getLogger("margin_mate").warning("fetcher import failed for %s: %s",
                                                     plan.get("email_uid"), e)
            skipped += 1
    return jsonify({"success": True, "added": added, "skipped": skipped})



# ── Database sync (two machines, one ledger) ──────────────────────────────────

@app.route("/api/sync/status", methods=["GET"])
def api_sync_status():
    return jsonify(db_sync.status(database.DB_PATH, load_config()))


def _sync_reply(result):
    """409 only for a real conflict; any other failure says what went wrong.

    Every failure used to come back as 409 with the reason in a field the page
    doesn't read, so a misnamed bucket showed up as "CONFLICT".
    """
    if result.get("ok"):
        return jsonify(result), 200
    result = {**result, "error": result.get("reason") or "Sync failed"}
    return jsonify(result), (409 if result.get("conflict") else 400)


@app.route("/api/sync/pull", methods=["POST"])
def api_sync_pull():
    """Bring the shared copy down. Refuses on a conflict unless forced; a
    backup of the local database is taken either way."""
    force = bool((request.json or {}).get("force"))
    result = db_sync.pull(database.DB_PATH, load_config(), force=force)
    if result.get("ok") and result.get("changed"):
        database.init_db()      # a pulled file may predate a schema change
    return _sync_reply(result)


@app.route("/api/sync/push", methods=["POST"])
def api_sync_push():
    force = bool((request.json or {}).get("force"))
    result = db_sync.push(database.DB_PATH, load_config(), force=force)
    return _sync_reply(result)




@app.route("/api/ebay/listing-image", methods=["GET"])
def api_ebay_listing_image():
    """Redirect to a sold listing's own eBay photo, cached by listing id.

    Same contract as /api/product-image: a missing picture 404s quietly and the
    UI drops the tile. Cached in product_cache under the "eBay" retailer so a
    queue of twenty costs at most twenty lookups once, ever.
    """
    listing_id = (request.args.get("listing_id") or "").strip()
    if not listing_id:
        return ("", 404)

    cached = database.get_cached_product("eBay", listing_id)
    if cached == "-":                      # remembered miss; do not ask again
        return ("", 404)
    if cached:
        return redirect(cached, code=302)

    cfg = load_config()
    ebay = cfg.get("ebay", {})
    if not (ebay.get("client_id") and ebay.get("client_secret")):
        return ("", 404)
    try:
        import ebay_api
        # _ensure_app_token returns the token STRING and caches it with its
        # expiry; get_app_token returns the whole response dict, which is what
        # a Bearer header must never be handed.
        token = _ensure_app_token(ebay)
        url = ebay_api.listing_image(token, listing_id,
                                     ebay.get("environment", "sandbox"))
    except Exception as e:                 # noqa: BLE001 -- never break the queue
        logging.getLogger("margin_mate").info("listing image lookup failed: %s", e)
        return ("", 404)
    database.cache_product("eBay", listing_id, url or "-")
    return redirect(url, code=302) if url else ("", 404)


@app.route("/api/product-image", methods=["GET"])
def api_product_image():
    """This product's thumbnail, fetched from the retailer on first request.

    A missing picture is normal — most products won't have one — so this 404s
    quietly rather than erroring, and the UI just shows a placeholder.
    """
    name = (request.args.get("name") or "").strip()
    if not name:
        return ("", 404)
    path = product_images.thumbnail(database, name)
    if not path or not os.path.exists(path):
        return ("", 404)
    return send_from_directory(os.path.dirname(path), os.path.basename(path),
                               max_age=86400)


# ── Drop recap card ───────────────────────────────────────────────────────────

def _recap_args():
    """(since, before, merchant) from the query string; a drop is one day by
    default, so `before` falls back to `since`."""
    since = (request.args.get("since") or "").strip()
    before = (request.args.get("before") or "").strip() or since
    merchant = (request.args.get("merchant") or "").strip() or None
    for label, val in (("since", since), ("before", before)):
        try:
            datetime.strptime(val[:10], "%Y-%m-%d")
        except ValueError:
            raise ValueError(f"{label} must be YYYY-MM-DD")
    return since, before, merchant


@app.route("/api/recap/stats", methods=["GET"])
def api_recap_stats():
    try:
        since, before, merchant = _recap_args()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(database.get_drop_recap(since, before, merchant))


def _recap_image_search(ebay, token):
    """search(name) for product_images.find: eBay's live listings, best match first."""
    import re as _re

    def search(name):
        q = _re.sub(r"[^A-Za-z0-9 .&'/-]+", " ", name or "").strip()
        items = ebay_api.search_active(token, q, ebay.get("environment", "sandbox"),
                                       ebay.get("marketplace", "EBAY_AU"), limit=25)
        return product_images.rank_images(name, items)
    return search


def _recap_images(stats, cfg):
    """image_for(name, merchant) for the card: each product's picture, from its
    order email or else an eBay search, fetched side by side."""
    from concurrent.futures import ThreadPoolExecutor
    ebay = (cfg or {}).get("ebay") or {}
    search = None
    if ebay.get("client_id") and ebay.get("client_secret"):
        try:
            # Once, up front: several threads refreshing it would race on config.json.
            search = _recap_image_search(ebay, _ensure_app_token(ebay))
        except Exception as e:                  # noqa: BLE001 - email pictures still work
            logger.info("recap image search unavailable: %s", e)
    names = [(p.get("name"), p.get("merchant")) for p in stats.get("products") or []]
    with ThreadPoolExecutor(max_workers=4) as pool:
        found = list(pool.map(lambda nm: product_images.find(database, nm[0], nm[1], search=search), names))
    paths_by_name = {n: f for (n, _), f in zip(names, found)}
    return lambda name, merchant=None: paths_by_name.get(name)


_RECAP_CACHE = {}


def _recap_render(kind):
    """The card as `kind` ("png" or "gif") for the query string's drop and background."""
    data, name = _recap_bytes(kind)
    disposition = "attachment" if request.args.get("download") else "inline"
    return Response(data, mimetype=f"image/{kind}", headers={
        "Content-Disposition": f'{disposition}; filename="{name}"',
        "Cache-Control": "no-store",
    })


def _recap_bytes(kind):
    """(bytes, filename) of the card for the query string's drop and background."""
    since, before, merchant = _recap_args()
    bg = (request.args.get("bg") or "").strip() or None
    title = (request.args.get("title") or "").strip()[:40] or None
    cfg = load_config()
    stats = database.get_drop_recap(since, before, merchant)
    # Preview then download asks for the same card twice; the second is free.
    key = (kind, since, before, merchant, bg, title, repr(stats), repr(cfg.get("recap")))
    if key not in _RECAP_CACHE:
        image_for = _recap_images(stats, cfg)
        if kind == "gif":
            data = drop_recap.render_gif(stats, cfg, bg=bg or "synthwave", image_for=image_for, title=title)
        else:
            data = drop_recap.render(stats, cfg, bg=bg, image_for=image_for, title=title)
        if len(_RECAP_CACHE) > 6:
            _RECAP_CACHE.clear()
        _RECAP_CACHE[key] = data
    name = f"drop-recap-{since}{'' if since == before else '_' + before}.{kind}"
    return _RECAP_CACHE[key], name


@app.route("/api/recap.png", methods=["GET"])
def api_recap_png():
    """The still card. Rendered server-side so it's a real file at exact
    dimensions rather than a screenshot the user has to crop."""
    try:
        return _recap_render("png")
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:                      # noqa: BLE001 - reported, not hidden
        logger.exception("recap render failed")
        return jsonify({"error": f"Couldn't render the card: {e}"}), 500


@app.route("/api/recap.gif", methods=["GET"])
def api_recap_gif():
    """The animated card, which is what Discord plays inline."""
    try:
        return _recap_render("gif")
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:                      # noqa: BLE001 - reported, not hidden
        logger.exception("recap render failed")
        return jsonify({"error": f"Couldn't render the card: {e}"}), 500


def _downloads_dir():
    d = os.path.join(os.path.expanduser("~"), "Downloads")
    return d if os.path.isdir(d) else paths.get_data_dir()


@app.route("/api/recap/save", methods=["POST"])
def api_recap_save():
    """Save the card into the Downloads folder.

    The desktop window is a web view, not a browser: sent to a file it just
    shows the file in place of the app -- full screen, no back button, nothing
    saved. So the server writes it, and the page never leaves.
    """
    kind = "png" if request.args.get("kind") == "png" else "gif"
    try:
        data, name = _recap_bytes(kind)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:                      # noqa: BLE001 - reported to the user
        logger.exception("saving the recap failed")
        return jsonify({"error": f"Couldn't render the card: {e}"}), 500
    folder = _downloads_dir()
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 2
    while os.path.exists(path):                 # never overwrite an earlier save
        path, n = os.path.join(folder, f"{stem} ({n}){ext}"), n + 1
    with open(path, "wb") as f:
        f.write(data)
    return jsonify({"saved": True, "name": os.path.basename(path), "folder": folder})


@app.route("/api/recap/reveal", methods=["POST"])
def api_recap_reveal():
    """Show a saved recap in Finder (or Explorer). Only files in Downloads, by name."""
    import subprocess
    name = os.path.basename((request.get_json(silent=True) or {}).get("name") or "")
    path = os.path.join(_downloads_dir(), name)
    if not name.startswith("drop-recap-") or not os.path.isfile(path):
        return jsonify({"error": "That file isn't there any more"}), 404
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])
    return jsonify({"ok": True})


_RECAP_LINKS = {}


@app.route("/api/recap/link", methods=["POST"])
def api_recap_link():
    """Upload the GIF -- the one the preview shows -- and return a public link
    that plays inline when pasted into any Discord chat. The same card asked
    for twice gets the same link rather than a second upload."""
    import hashlib
    import gif_host
    keep = "72h" if request.args.get("keep") == "72h" else "forever"
    try:
        data, name = _recap_bytes("gif")
        key = (hashlib.sha1(data).hexdigest(), keep)
        if key not in _RECAP_LINKS:
            _RECAP_LINKS[key] = gif_host.upload(data, name, keep)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:                      # noqa: BLE001 - reported to the user
        logger.exception("uploading the recap failed")
        return jsonify({"error": f"Couldn't make a link: {e}"}), 500
    return jsonify({"url": _RECAP_LINKS[key], "keep": keep})


@app.route("/api/recap/backgrounds", methods=["GET"])
def api_recap_backgrounds():
    return jsonify(recap_backgrounds.choices())


@app.route("/api/recap/backgrounds", methods=["POST"])
def api_recap_add_background():
    """Add a GIF: an uploaded file, or a link to one (Giphy, Tenor, or a .gif)."""
    try:
        f = request.files.get("file")
        if f:
            data, name = f.read(recap_backgrounds.MAX_GIF_BYTES + 1), os.path.splitext(f.filename or "gif")[0]
        else:
            body = request.get_json(silent=True) or {}
            url = (body.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                return jsonify({"error": "Paste a link to a GIF, or upload one"}), 400
            gif_url = recap_backgrounds.resolve_gif_url(url)
            data = recap_backgrounds.download(gif_url)
            if not data:
                return jsonify({"error": "Couldn't download that GIF"}), 400
            name = body.get("name") or url.rstrip("/").split("/")[-1].split("?")[0].rsplit(".", 1)[0]
        bg_id = recap_backgrounds.add_gif(data, name)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:                      # noqa: BLE001 - reported to the user
        logger.exception("adding a recap GIF failed")
        return jsonify({"error": f"Couldn't add that GIF: {e}"}), 400
    return jsonify({"id": bg_id, "choices": recap_backgrounds.choices()}), 201


@app.route("/api/recap/backgrounds/<path:bg_id>", methods=["DELETE"])
def api_recap_remove_background(bg_id):
    if not recap_backgrounds.remove_gif(bg_id):
        return jsonify({"error": "Only GIFs you added can be removed"}), 404
    return jsonify({"choices": recap_backgrounds.choices()})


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


@app.route("/api/inventory/<int:item_id>/write-off", methods=["POST"])
def api_write_off_inventory(item_id):
    """Units opened rather than sold: they leave stock at what they cost, oldest
    lots first, and that cost is booked as a "Stock write-off" expense so the
    loss shows in the profit. `preview` returns the cost without writing it."""
    data = request.json or {}
    try:
        qty = int(data.get("quantity") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "Quantity must be a whole number"}), 400
    reason = str(data.get("reason") or "Opened").strip()[:80] or "Opened"
    try:
        result = database.write_off_stock(item_id, qty, reason, data.get("date"),
                                          dry_run=bool(data.get("preview")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True, **result})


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


@app.route("/api/sales/<int:sale_id>", methods=["PUT"])
def api_update_sale(sale_id):
    sale, err = database.update_sale(sale_id, request.json or {})
    if err:
        return jsonify({"success": False, "error": err}), 404 if err == "Sale not found" else 400
    return jsonify({"success": True, "sale": sale})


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


@app.route("/api/preorders/sync-ebgames", methods=["POST"])
def api_sync_ebgames_preorders():
    """Import every EB Games account's order history: online orders from their
    invoices, in-store purchases and deposits from their transactions."""
    import ebgames_account as ebg
    cfg = load_config()
    since = (cfg.get("ebgames") or {}).get("history_since") or \
        (datetime.now(timezone.utc) - timedelta(days=120)).strftime("%Y-%m-%d")
    accounts = ebg.account_configs(cfg)
    result = {"created": 0, "updated": 0, "flagged": [], "accounts": {}, "failed": []}
    for name, acc_cfg in accounts:
        try:
            cards = ebg.fetch_history(acc_cfg, since)
        except ebg.EbGamesError as e:
            result["failed"].append({"account": name, "error": str(e)})
            continue
        except Exception as e:
            result["failed"].append({"account": name, "error": f"EB Games sync failed: {e}"})
            continue
        import ledger_rules
        report = database.apply_ebgames_history(name, cards, ledger_rules.rules(cfg))
        result["accounts"][name] = report
        result["updated"] += report["orders"] + report["in_store"]
    if len(result["failed"]) == len(accounts):
        msg = "; ".join(f"{f['account']}: {f['error']}" for f in result["failed"]) \
            if len(accounts) > 1 else result["failed"][0]["error"]
        return jsonify({"error": msg, "failed": result["failed"]}), 400
    result["fetched"] = sum(r["orders"] + r["in_store"] for r in result["accounts"].values())
    return jsonify(result)


@app.route("/api/ebgames/status", methods=["GET"])
def api_ebgames_status():
    """Whether each account's managed Chrome profile exists and is running.

    There are no stored credentials — the EB World session lives in Chrome's own
    profile, created when the user signs in once via /api/ebgames/connect.
    """
    import os

    import ebgames_account as ebg
    cfg = load_config()
    accounts = [{
        "name": name,
        "connected": os.path.isdir(ebg._profile_dir(acc_cfg)),
        "chrome_running": ebg._port_open(ebg._cdp_port(acc_cfg)),
        "profile": ebg._profile_dir(acc_cfg),
    } for name, acc_cfg in ebg.account_configs(cfg)]
    first = accounts[0]
    return jsonify({
        "connected": first["connected"],
        "chrome_running": first["chrome_running"],
        "background": bool(cfg.get("ebgames", {}).get("background")),
        "profile": first["profile"],
        "accounts": accounts,
    })


@app.route("/api/ebgames/connect", methods=["POST"])
def api_ebgames_connect():
    """Open EB Games sign-in in an account's managed Chrome so the user can log
    in once. We never receive or store the password."""
    import ebgames_account as ebg
    account = (request.json or {}).get("account")
    try:
        return jsonify({"message": ebg.open_signin(ebg.account_config(load_config(), account))})
    except ebg.EbGamesError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"Could not open Chrome: {e}"}), 502


# ── Preorder payments (incremental pay-off) ──────────────────────────────────

@app.route("/api/preorders/<int:item_id>/payments", methods=["GET"])
def api_get_preorder_payments(item_id):
    return jsonify(database.get_preorder_payments(item_id))


@app.route("/api/preorders/<int:item_id>/payments", methods=["POST"])
def api_add_preorder_payment(item_id):
    data = request.json or {}
    try:
        result = database.add_preorder_payment(
            item_id,
            data.get("amount"),
            paid_date=data.get("paid_date"),
            notes=data.get("notes"),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if result is None:
        return jsonify({"error": "Pre-order not found"}), 404
    return jsonify({"success": True, **result}), 201


@app.route("/api/preorder-payments/<int:payment_id>", methods=["DELETE"])
def api_delete_preorder_payment(payment_id):
    if not database.delete_preorder_payment(payment_id):
        return jsonify({"error": "Payment not found"}), 404
    return jsonify({"success": True})


# ── Subscriptions ────────────────────────────────────────────────────────────

@app.route("/api/subscriptions", methods=["GET"])
def api_get_subscriptions():
    return jsonify(database.get_subscriptions())


@app.route("/api/subscriptions", methods=["POST"])
def api_add_subscription():
    data = request.json or {}
    if not (data.get("name") or "").strip():
        return jsonify({"error": "name is required"}), 400
    return jsonify({"success": True, "id": database.add_subscription(data)}), 201


@app.route("/api/subscriptions/<int:sub_id>", methods=["PUT"])
def api_update_subscription(sub_id):
    if not database.update_subscription(sub_id, request.json or {}):
        return jsonify({"error": "Subscription not found or nothing to update"}), 404
    return jsonify({"success": True})


@app.route("/api/subscriptions/<int:sub_id>", methods=["DELETE"])
def api_delete_subscription(sub_id):
    if not database.delete_subscription(sub_id):
        return jsonify({"error": "Subscription not found"}), 404
    return jsonify({"success": True})


@app.route("/api/subscriptions/<int:sub_id>/advance", methods=["POST"])
def api_advance_subscription(sub_id):
    nxt = database.advance_subscription(sub_id)
    if nxt is None:
        return jsonify({"error": "Subscription not found or has no charge date"}), 404
    return jsonify({"success": True, "next_charge_date": nxt})


# ── Discord reminders ────────────────────────────────────────────────────────

@app.route("/api/discord/status", methods=["GET"])
def api_discord_status():
    import discord_notify
    cfg = load_config()
    return jsonify({
        "configured": bool(discord_notify.webhook_url(cfg)),
        "expenses_configured": bool(discord_notify.webhook_url(cfg, "expenses")),
        "enabled": bool(cfg.get("discord", {}).get("enabled", True)),
        "hour": int(cfg.get("discord", {}).get("hour", 9)),
    })


@app.route("/api/discord/test", methods=["POST"])
def api_discord_test():
    import discord_notify
    kind = (request.json or {}).get("kind", "default")
    if not discord_notify.send_test(load_config(), kind):
        return jsonify({"error": "Could not post to Discord — check the webhook URL."}), 400
    return jsonify({"success": True})


@app.route("/api/reminders/run", methods=["POST"])
def api_run_reminders():
    """Run the daily sweep now (the scheduled job calls the same code)."""
    import discord_notify
    import reminders
    try:
        return jsonify(reminders.run_daily_reminders(load_config(), database, discord_notify))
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


# ── Analytics API ────────────────────────────────────────────────────────────

@app.route("/api/analytics/profit", methods=["GET"])
def api_analytics_profit():
    top_n = int(request.args.get("top_n", 5))
    trend_months = int(request.args.get("trend_months", 6))
    return jsonify(database.get_profit_analytics(top_n=top_n, trend_months=trend_months))


@app.route("/api/analytics/product", methods=["GET"])
def api_analytics_product():
    """One product's history over a window. Keyed on the stock row where there
    is one, because the same goods sell under several spellings."""
    inv_id = request.args.get("inventory_id")
    name = request.args.get("name")
    if not inv_id and not name:
        return jsonify({"error": "inventory_id or name is required"}), 400
    try:
        return jsonify(database.get_product_performance(
            inventory_id=int(inv_id) if inv_id else None,
            name=name,
            date_from=request.args.get("from") or None,
            date_to=request.args.get("to") or None))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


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
    try:
        expense_id = database.add_expense(request.json or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"success": True, "id": expense_id}), 201

@app.route("/api/expenses/<int:expense_id>", methods=["PUT"])
def api_update_expense(expense_id):
    try:
        updated = database.update_expense(expense_id, request.json or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not updated:
        return jsonify({"error": "Expense not found or nothing to update"}), 404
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
    for _k in ("webhook_url", "expenses_webhook_url"):
        if masked.get("discord", {}).get(_k):
            masked["discord"][_k] = "••••••••"
    if masked.get("sync", {}).get("supabase_key"):
        masked["sync"]["supabase_key"] = "••••••••"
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
        # Stored server-side, not just in localStorage: the desktop app binds a
        # new random port each launch, and localStorage is keyed by origin
        # (port included), so a browser-only preference is lost every restart.
        if incoming.get("theme") in _VALID_THEMES:
            prefs["theme"] = incoming["theme"]
        # Same reason: the install banner was dismissed per-session, so it came
        # back on every launch.
        if "install_prompt_dismissed" in incoming:
            prefs["install_prompt_dismissed"] = bool(incoming["install_prompt_dismissed"])
        # Card/PayPal international margin on top of the mid-market FX rate.
        if "presale_window_business_days" in incoming:
            try:
                prefs["presale_window_business_days"] = max(1, min(365, int(
                    incoming["presale_window_business_days"])))
            except (TypeError, ValueError):
                pass
        if "fx_margin_pct" in incoming:
            try:
                prefs["fx_margin_pct"] = max(0.0, min(15.0, float(incoming["fx_margin_pct"])))
            except (TypeError, ValueError):
                pass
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
    if "ebgames" in data:
        # No credentials here by design: the EB World session lives in the
        # managed Chrome profile, so the app never handles the password.
        incoming = data["ebgames"] or {}
        ebg = cfg.setdefault("ebgames", {})
        if "background" in incoming:
            ebg["background"] = bool(incoming["background"])
    if "sync" in data:
        incoming = data["sync"] or {}
        sync = cfg.setdefault("sync", {})
        for key in ("supabase_url", "bucket"):
            if key in incoming:
                sync[key] = (incoming[key] or "").strip().rstrip("/")
        if sync.get("supabase_url"):
            sync["supabase_url"] = db_sync.project_url(sync["supabase_url"])
        # The masked placeholder from GET must never clobber the stored key
        if incoming.get("supabase_key") and incoming["supabase_key"] != "••••••••":
            sync["supabase_key"] = incoming["supabase_key"].strip()
        try:
            reschedule_db_sync(cfg)
        except Exception as e:                  # noqa: BLE001 - logged, not fatal
            logging.getLogger("margin_mate").warning("db sync not rescheduled: %s", e)
    if "discord" in data:
        incoming = data["discord"] or {}
        dis = cfg.setdefault("discord", {})
        # The masked placeholder from GET must never clobber a stored URL
        for key in ("webhook_url", "expenses_webhook_url"):
            if key in incoming and incoming[key] != "••••••••":
                dis[key] = (incoming[key] or "").strip()
        if "enabled" in incoming:
            dis["enabled"] = bool(incoming["enabled"])
        if "hour" in incoming:
            try:
                dis["hour"] = max(0, min(23, int(incoming["hour"])))
            except (TypeError, ValueError):
                pass
        if "cdp_port" in incoming:
            try:
                ebg["cdp_port"] = int(incoming["cdp_port"])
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
    reschedule_reminders(cfg)
    reschedule_kmart_catalog_sync(cfg)
    return jsonify({"success": True})


# ── eBay API ──────────────────────────────────────────────────────────────────

# The sold-comps outlier filter + summary live in ebay_api.summarise_sold, shared
# with the cloud API so both surfaces agree.


def _ebay_cfg():
    return load_config().get("ebay", {})


TLS_PORT = 8771


def _self_signed_cert():
    """A long-lived self-signed cert for localhost, generated once.

    eBay redirects the browser to https:// even when the redirect is registered
    as http, so the callback has to speak TLS or the handshake dies with
    ERR_SSL_PROTOCOL_ERROR. A self-signed cert is enough: the only client is
    this machine's browser, for one redirect, and the token exchange itself
    goes out over eBay's own HTTPS.

    Kept OFF the main port on purpose -- the desktop shell (pywebview) has no
    way to click through a certificate warning, so the app itself stays plain
    HTTP and only this callback listener is encrypted.
    """
    import datetime as _dt

    import paths
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    d = paths.get_data_dir()
    cert_path = os.path.join(d, "localhost-cert.pem")
    key_path = os.path.join(d, "localhost-key.pem")
    if os.path.exists(cert_path) and os.path.exists(key_path):
        return cert_path, key_path

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = _dt.datetime.now(_dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(days=1))
        .not_valid_after(now + _dt.timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName([
            x509.DNSName("localhost"), x509.IPAddress(__import__("ipaddress").IPv4Address("127.0.0.1")),
        ]), critical=False)
        .sign(key, hashes.SHA256())
    )
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.TraditionalOpenSSL,
                                  serialization.NoEncryption()))
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    logging.getLogger("margin_mate").info("generated a self-signed cert for the eBay callback")
    return cert_path, key_path


def _start_tls_callback_listener():
    """Serve the same app over TLS, purely so the eBay redirect can land."""
    if not _port_is_free(TLS_PORT):
        logging.getLogger("margin_mate").warning(
            "port %s busy — the eBay callback listener did not start", TLS_PORT)
        return
    try:
        cert, key = _self_signed_cert()
    except Exception as e:                # noqa: BLE001 - never block startup
        logging.getLogger("margin_mate").warning("no TLS cert for the eBay callback: %s", e)
        return
    threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=TLS_PORT, debug=False,
                               use_reloader=False, ssl_context=(cert, key)),
        daemon=True,
    ).start()


def _asset_version():
    """A cache-busting stamp taken from the asset files' own mtimes.

    The service worker caches CSS and JS, and a replacement worker only takes
    over on a LATER load -- so an edit could survive an app restart and still
    render the old page. That cost real confusion more than once. A URL that
    changes cannot be served from a cache keyed on the old one.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    stamp = 0
    for rel in ("static/css/style.css", "static/js/app.js"):
        try:
            stamp = max(stamp, int(os.path.getmtime(os.path.join(here, rel))))
        except OSError:
            pass
    return stamp or int(datetime.now(timezone.utc).timestamp())


def _ebay_callback_url():
    """Always HTTPS on the TLS listener.

    eBay sends the browser to https:// regardless of how the redirect was
    registered, so handing out an http:// URL guarantees an SSL handshake
    failure at the last hop of the connect flow.
    """
    return f"https://localhost:{TLS_PORT}/api/ebay/callback"


def _ensure_ebay_token(ebay):
    """Refresh the access token when it is missing, expired, or nearly so.

    A refresh token is scope-bound and revocable; when it stops working the only
    fix is the user reconnecting. Say so on the dict rather than raising, so a
    background sync degrades into a visible "reconnect" state instead of a 500
    nobody is watching.

    Refreshes 5 minutes early: a token that expires mid-sync fails the run for
    no reason.
    """
    from datetime import timedelta
    expiry = ebay.get("token_expiry", "")
    due = True
    if expiry:
        exp_dt = datetime.fromisoformat(expiry)
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        due = exp_dt <= datetime.now(timezone.utc) + timedelta(minutes=5)
    if not due or not ebay.get("refresh_token"):
        return ebay

    try:
        tokens = ebay_api.refresh_access_token(
            ebay["client_id"], ebay["client_secret"],
            ebay["refresh_token"], ebay.get("environment", "sandbox"),
            # no more than this token was granted, or eBay refuses the refresh
            scope=ebay.get("granted_scope") or None,
        )
    except Exception as e:                # noqa: BLE001 - surfaced to the UI instead
        ebay["needs_reconnect"] = True
        ebay["last_auth_error"] = str(e)
        cfg = load_config()
        cfg["ebay"] = ebay
        save_config(cfg)
        return ebay

    ebay["access_token"] = tokens["access_token"]
    if "refresh_token" in tokens:
        ebay["refresh_token"] = tokens["refresh_token"]
    ebay["token_expiry"] = (
        datetime.now(timezone.utc) + timedelta(seconds=tokens.get("expires_in", 7200))
    ).isoformat()
    ebay["needs_reconnect"] = False
    ebay["last_auth_error"] = ""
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
        "connected_at": ebay.get("connected_at") or "",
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


@app.route("/api/ebay/open-login", methods=["POST"])
def api_ebay_open_login():
    """Open eBay's sign-in in the system browser.

    The desktop shell is a webview that refuses a window.open made after an
    await -- the button just did nothing -- and eBay's redirect back lands on
    the TLS listener, which only a real browser can reach anyway.
    """
    ebay = _ebay_cfg()
    if not ebay.get("client_id"):
        return jsonify({"error": "eBay Client ID not set"}), 400
    if not ebay.get("ru_name"):
        return jsonify({"error": "eBay RuName not set"}), 400
    import webbrowser
    url = ebay_api.get_auth_url(ebay["client_id"], ebay["ru_name"], ebay.get("environment", "sandbox"))
    return jsonify({"opened": bool(webbrowser.open(url))})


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
        # What this consent covered; refreshes must not ask for more.
        ebay["granted_scope"] = ebay_api._SCOPE
        ebay["needs_reconnect"] = False
        # so the Connect button can tell this sign-in from one made months ago
        ebay["connected_at"] = datetime.now(timezone.utc).isoformat()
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
              "selling_plan", "below_standard", "abn_exempt",
              "below_standard_severe", "ad_rate_pct"):
        if k in data:
            ebay[k] = data[k]
    cfg["ebay"] = ebay
    save_config(cfg)
    return jsonify({"success": True})


@app.route("/api/ebay/sync-now", methods=["POST"])
def api_ebay_sync_now():
    import ebay_sync
    cfg  = load_config()
    ebay = _ensure_ebay_token(cfg.get("ebay", {}))
    if ebay.get("needs_reconnect"):
        return jsonify({"error": "eBay needs reconnecting — click Connect",
                        "needs_reconnect": True}), 401
    if not ebay.get("access_token"):
        return jsonify({"error": "eBay not connected — click Connect first"}), 400
    cfg["ebay"] = ebay
    result = ebay_sync.run_sync(database, cfg)
    if result.get("error"):
        return jsonify(result), 502
    return jsonify(result)


@app.route("/api/ebay/sync-status", methods=["GET"])
def api_ebay_sync_status():
    cfg   = load_config()
    ebay  = cfg.get("ebay", {})
    state = database.get_ebay_sync_state()
    return jsonify({
        "connected":        bool(ebay.get("refresh_token")),
        "needs_reconnect":  bool(ebay.get("needs_reconnect")),
        "last_auth_error":  ebay.get("last_auth_error") or "",
        "auto":             bool(ebay.get("sync_auto")),
        "interval_minutes": int(ebay.get("sync_interval_minutes") or 15),
        "last_success_at":  state.get("last_success_at"),
        "last_run_at":      state.get("last_run_at"),
        "last_error":       state.get("last_error") or "",
        "review_open":      len(database.get_review_items()),
        # Postage from labels bought through eBay needs the finances scope,
        # which a connection made before it was asked for does not have.
        "postage_labels":   ebay_api.has_scope(ebay.get("granted_scope"), ebay_api.FINANCES_SCOPE),
        "labels_checked_at": state.get("labels_checked_at"),
        "labels_error":     state.get("labels_error") or "",
    })


@app.route("/api/ebay/sync-settings", methods=["PUT"])
def api_ebay_sync_settings():
    cfg  = load_config()
    ebay = cfg.get("ebay", {})
    data = request.json or {}
    if "auto" in data:
        ebay["sync_auto"] = bool(data["auto"])
    if "interval_minutes" in data:
        ebay["sync_interval_minutes"] = max(5, int(data["interval_minutes"] or 15))
    cfg["ebay"] = ebay
    save_config(cfg)
    reschedule_ebay_sync(cfg)
    return jsonify({"success": True})


def _incoming_for_review():
    """Orders whose goods have not landed yet -- what a presale is sold against."""
    return [o for o in database.get_orders()
            if (o.get("status") or "") in ("preorder", "confirmed", "shipped")]


def _group_incoming(rows):
    """One option per product, not per order.

    Nine Elite Trainer Boxes bought as three separate BigW orders showed up as
    three identical lines in the match dropdown: same name, same merchant, same
    "3 left", same score, and nothing on the row to tell them apart. Of 21
    options only 16 were distinct products. Grouped, they read as one pile of
    nine, which is the question the screen is actually asking -- what was this
    sale, not which purchase order should wear it.

    The orders stay inside the group, earliest-arriving first, because the
    answer still has to resolve to real ones: a presale row carries a single
    order_id, and the sale is allocated across them in that order -- the same
    rule the Presales tab commits stock by, so the buyer gets what lands
    soonest. That allocation is the whole reason the total on the label is
    honest. Advertising nine while a pick could only ever draw on three would
    be worse than the three lines it replaces.

    Merchant is part of the key. Every repeat on this ledger is same-shop, and
    a group spanning shops could not name one in its label without lying.
    """
    groups = {}
    for r in rows:
        key = (" ".join((r["name"] or "").lower().split()), (r["merchant"] or "").lower())
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"name": r["name"], "merchant": r["merchant"],
                               "status": r["status"], "remaining": 0,
                               "score": r["score"], "orders": []}
        g["remaining"] += r["remaining"]
        g["score"] = max(g["score"], r["score"])
        g["orders"].append({"id": r["id"], "remaining": r["remaining"],
                            "expected_arrival": r.get("expected_arrival")})

    out = []
    for g in groups.values():
        # Undated last rather than first: an empty date sorts before every real
        # one, which would hand the sale to the order nobody can put a day on.
        g["orders"].sort(key=lambda o: (o["expected_arrival"] is None,
                                        o["expected_arrival"] or "", o["id"]))
        g["id"] = g["orders"][0]["id"]
        out.append(g)
    out.sort(key=lambda g: (-g["score"], (g["name"] or "").lower()))
    return out


@app.route("/api/review-items", methods=["GET"])
def api_review_items():
    """Queued lines, each with inventory suggestions ranked by title similarity.

    Suggestions only -- nothing is applied without the user choosing. A wrong
    match consumes the wrong FIFO lot, which is not something a confidence
    score should be allowed to decide.
    """
    import difflib
    import json as _json

    # Only what can actually be sold. Offering something with nothing left is a
    # choice that can only fail -- an inventory item at 0 has no FIFO lot to
    # consume, and an order already fully presold is rejected by
    # _prepare_presale_line the moment it is picked.
    inventory = database.get_inventory()
    names = [(i["id"], i.get("product_name") or "", i.get("quantity") or 0)
             for i in inventory if (i.get("quantity") or 0) > 0]
    remaining = database.presellable_remaining()

    out = []
    for r in database.get_review_items():
        title = (r.get("title") or "").lower()
        scored = []
        for inv_id, name, qty in names:
            ratio = difflib.SequenceMatcher(None, title, name.lower()).ratio()
            # Containment matters more than raw similarity here: eBay titles are
            # the inventory name plus a paragraph of keywords.
            short, long_ = sorted((title, name.lower()), key=len)
            if short and short in long_:
                ratio = max(ratio, 0.9)
            scored.append({"id": inv_id, "name": name, "quantity": qty,
                           "score": round(ratio, 3)})
        scored.sort(key=lambda x: -x["score"])

        # Most of these are presales for goods still on their way, so an
        # inventory-only list suggests confident nonsense ("Xbox Series X" ->
        # "Mega Evolutions", 0.28). Offer what is actually arriving too.
        incoming = []
        for o in _incoming_for_review():
            left = remaining.get(o["id"], 0)
            if left <= 0:
                continue
            name = (o.get("item_description") or "").lower()
            ratio = difflib.SequenceMatcher(None, title, name).ratio()
            short, long_ = sorted((title, name), key=len)
            if short and short in long_:
                ratio = max(ratio, 0.9)
            incoming.append({"id": o["id"], "name": o.get("item_description") or "",
                             "merchant": o.get("merchant"), "status": o.get("status"),
                             "expected_arrival": o.get("expected_arrival"),
                             "remaining": left, "score": round(ratio, 3)})
        incoming = _group_incoming(incoming)
        payload = {}
        try:
            payload = _json.loads(r.get("payload") or "{}")
        except ValueError:
            pass
        r["shipped"] = payload.get("lineItemFulfillmentStatus") == "FULFILLED"
        # A "5x ..." bundle sells as eBay quantity 1. Offered as a default the
        # user can correct, never applied on its own.
        import ebay_sync as _es
        r["pack_hint"] = _es.pack_size_hint(r.get("title"))
        # What eBay's postage label cost, for a line already posted with one:
        # offered in the postage field so it need not be typed in.
        r["label_postage"] = database.label_postage_share(r.get("ref")) if r["shipped"] else None
        # Everything, ranked -- not a top-5. Capping it hid 21 of 26 incoming
        # orders, so the right answer was often simply absent from the list
        # with no sign that anything had been left out.
        r["suggestions"] = scored
        r["incoming"] = incoming
        out.append(r)
    return jsonify(out)


@app.route("/api/review-items/<int:item_id>", methods=["POST"])
def api_resolve_review_item(item_id):
    import ebay_sync
    data = request.json or {}
    cfg = load_config()
    # Several products sold under one listing: a bundle. Handled before the
    # single-target branches, which cannot express more than one.
    targets = [t for t in (data.get("targets") or [])
               if t and (t.get("order_id") or t.get("inventory_id"))]
    # Blank means "not known yet" and must stay NULL; a typed 0 is a real
    # answer (a free satchel) and is kept as one.
    raw_ship = data.get("shipping_cost")
    ship = None if raw_ship in (None, "") else float(raw_ship)
    if len(targets) > 1:
        result = ebay_sync.apply_review_item(database, cfg, item_id, targets=targets)
        return (jsonify(result), 400) if result.get("error") else jsonify(result)
    if data.get("order_id"):
        return jsonify(ebay_sync.apply_review_item(
            database, cfg, item_id, order_id=int(data["order_id"]),
            units_per_sale=int(data.get("units_per_sale") or 1),
            shipping_cost=ship))
    if data.get("ignore") or not data.get("inventory_id"):
        return jsonify(ebay_sync.apply_review_item(database, cfg, item_id, ignore=True))
    cfg["ebay"] = _ensure_ebay_token(cfg.get("ebay", {}))
    if cfg["ebay"].get("needs_reconnect"):
        return jsonify({"error": "eBay needs reconnecting"}), 401
    result = ebay_sync.apply_review_item(
        database, cfg, item_id, inventory_id=int(data["inventory_id"]),
        units_per_sale=int(data.get("units_per_sale") or 1),
        shipping_cost=ship)
    return (jsonify(result), 502) if result.get("error") else jsonify(result)


@app.route("/api/review-items/dismiss-shipped", methods=["POST"])
def api_dismiss_shipped_review_items():
    """Clear the backlog eBay had already shipped.

    Those were entered by hand long before sync existed; importing them would
    double the ledger. Judged per line, so a part-shipped order keeps the line
    still sitting on the shelf.
    """
    n = database.dismiss_review_items(shipped_only=True)
    return jsonify({"dismissed": n})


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

    summarise = ebay_api.summarise_sold   # shared with the cloud API (tags outliers in place)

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
# Kmart stock lookup lives in kmart_stock.py (shared with the cloud API).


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
    import kmart_stock
    sku    = (request.args.get("sku")    or "").strip()
    region = (request.args.get("region") or "National").strip()
    if not sku:
        return jsonify({"error": "SKU is required"}), 400
    try:
        return jsonify(kmart_stock.check_stock(sku, region))
    except Exception as e:
        return jsonify({"error": str(e)}), 502


# ── Startup ───────────────────────────────────────────────────────────────────

def _start():
    # Pull before init_db, so schema migrations run against whatever the other
    # machine last pushed rather than a stale local file. Never fatal: losing
    # the network must not stop the app opening on the data you already have.
    try:
        boot = db_sync.pull(database.DB_PATH, load_config())
        if boot.get("unsent"):
            # The last close didn't push. Send that work now, rather than
            # leaving the other machine to open without it.
            boot = db_sync.auto_sync(database.DB_PATH, load_config(), allow_pull=False)
            print(f"Startup sync: {boot.get('reason')}", flush=True)
        if boot.get("changed"):
            logger.info("startup sync: %s", boot.get("reason"))
        elif boot.get("conflict"):
            logger.warning("startup sync held back: %s", boot.get("reason"))
    except Exception as e:                      # noqa: BLE001 - logged, not fatal
        logger.warning("startup sync failed: %s", e)

    database.init_db()
    # Kmart cuts product names at 50 characters even in its own records; the
    # hand-supplied full names are re-applied at every start, so a fresh
    # database (or a re-import) never stocks "...30th Celebration Pokemo".
    try:
        import json as _json
        names_file = os.path.join(_RESOURCE_DIR, "data", "kmart_product_names.json")
        if os.path.exists(names_file):
            with open(names_file, encoding="utf-8") as f:
                database.apply_product_names(_json.load(f))
    except Exception as e:
        logging.getLogger("margin_mate").warning("kmart product names not applied: %s", e)
    # The inbox is where every status change arrives -- a dispatch, a courier's
    # "delivered" -- so it is checked on a schedule from the moment the app
    # starts. It was only scheduled when Settings were saved, so after a
    # restart nothing new came in until someone happened to press Save.
    try:
        reschedule_checker(load_config())
    except Exception as e:
        logging.getLogger("margin_mate").warning("email check not scheduled at boot: %s", e)
    fixed = database.rebuild_tracking_urls()
    if fixed:
        print(f"Rebuilt tracking URLs for {fixed} order(s)")
    try:
        reschedule_courier_tracker(load_config())
    except Exception as e:
        logging.getLogger("margin_mate").warning("courier tracker not scheduled at boot: %s", e)
    try:
        reschedule_reminders(load_config())
    except Exception as e:
        logging.getLogger("margin_mate").warning("reminders not scheduled at boot: %s", e)
    try:
        reschedule_ebay_sync(load_config())
    except Exception as e:
        logging.getLogger("margin_mate").warning("ebay sync not scheduled at boot: %s", e)
    try:
        reschedule_db_sync(load_config())
    except Exception as e:
        logging.getLogger("margin_mate").warning("db sync not scheduled at boot: %s", e)
scheduler.start()


if __name__ == "__main__":
    _start()
    # The window's closing event pushes for the desktop app (see
    # _push_before_close: Quit on macOS skips atexit entirely). This catches
    # the ways out that have no window -- browser mode, Ctrl+C. It runs once,
    # so a close that already pushed doesn't push again.
    import atexit
    atexit.register(_push_on_exit)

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

        # TLS side-door for the eBay OAuth redirect only (see _ebay_callback_url).
        _start_tls_callback_listener()

        url = f"http://localhost:{port}"

        # ── Attempt 1: pywebview native window ────────────────────────────────
        _webview_ok = False
        # edgechromium is a Windows-only backend; forcing it on macOS made
        # pywebview fail and fall through to a browser list that was also
        # Windows-only. Let pywebview pick Cocoa/WebKit there.
        if sys.platform == "win32":
            os.environ.setdefault("PYWEBVIEW_GUI", "edgechromium")
        try:
            import webview
            window = webview.create_window(
                "Margin Mate", url,
                width=1280, height=820, min_size=(900, 600),
            )
            window.events.closing += _push_before_close
            webview.start()
            _webview_ok = True
        except Exception as e:
            print(f"pywebview failed ({e}), trying Edge app-mode", file=sys.stderr)

        if _webview_ok:
            sys.exit(0)

        # ── Attempt 2: Edge / Chrome in --app mode (no address bar) ──────────
        import subprocess
        if sys.platform == "darwin":
            _edge_candidates = [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            ]
        else:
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
        _app_port = port
        _start_tls_callback_listener()
        print(f"Order Tracker running at http://localhost:{port}")
        app.run(debug=False, port=port, use_reloader=False)
