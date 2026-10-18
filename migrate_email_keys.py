"""One-off: carry already-imported emails over to their permanent names.

Emails used to be remembered by their position in the inbox ("Kmart:1234").
They are now remembered by their own Message-ID. Without this step the first
scan after the change would meet every email in its window under a new name
and apply it again -- harmless for a confirmation or a dispatch, but a refund
would be added to its order a second time.

For every email in both inboxes since the ledger starts, this works out what
the scan would do with it. Where that is already in the ledger -- the email
was recorded under its old name, or what it says (a status reached, a refund
counted) is already on the order -- its new name is recorded as applied. What
is not yet in the ledger is listed, and left for the next scan to apply.

    python migrate_email_keys.py            # dry run: report only
    python migrate_email_keys.py --apply    # record the names

Read-only on the mailboxes. Run it with the app closed, before starting the
new version.
"""
import argparse
import email
import imaplib
import json
import os
import ssl
import sys
import time
from collections import defaultdict
from datetime import datetime

import database
import email_parser as ep
import retailer_parsers as rp

_RANK = {"preorder": 1, "confirmed": 1, "shipped": 2, "delivered": 3, "cancelled": 4, "refunded": 4}


def _old_targets(old_uid):
    """The order ids an email was recorded against under its old name."""
    conn = database.get_conn()
    ids = [r[0] for r in conn.execute("SELECT order_id FROM order_emails WHERE email_uid = ?", (old_uid,))]
    ids += [r[0] for r in conn.execute("SELECT id FROM orders WHERE email_uid = ?", (old_uid,))]
    conn.close()
    return ids


def _has_cancelled_lines(order_id):
    conn = database.get_conn()
    row = conn.execute("SELECT 1 FROM order_items WHERE order_id = ? AND COALESCE(quantity_cancelled, 0) > 0",
                       (order_id,)).fetchone()
    conn.close()
    return row is not None


def _reflected(existing, plan, refunds_left):
    """Whether what this email says is already on the order."""
    status = plan["status"]
    if status == "refunded":
        amt = (plan.get("order") or {}).get("refund_amount")
        if amt is None:
            return existing["status"] in ("refunded", "cancelled") or (existing.get("amount_refunded") or 0) > 0
        left = refunds_left[existing["id"]]
        if amt <= left + 0.01:
            refunds_left[existing["id"]] = left - amt
            return True
        return False
    if status == "cancelled":
        return existing["status"] in ("cancelled", "refunded") or _has_cancelled_lines(existing["id"])
    return _RANK.get(existing["status"] or "", 0) >= _RANK.get(status or "", 0)


def _connect(account):
    # A stalled connection must fail, not hang the carry-over for good.
    mail = imaplib.IMAP4_SSL(account.get("host", "imap.gmail.com"), int(account.get("port", 993)),
                             ssl_context=ssl.create_default_context(), timeout=60)
    mail.login(account["username"], account["password"])
    mail.select("INBOX", readonly=True)
    return mail


def _bodies(checker, account, holder, seqs, out, tries=5):
    """Full messages for these sequence numbers, reconnecting when Gmail drops
    the connection -- which it does after a heavy hour of downloads."""
    for attempt in range(tries):
        try:
            _, resp = holder[0].fetch(",".join(seqs).encode(), "(BODY.PEEK[])")
            got = {}
            for part in resp or []:
                if isinstance(part, tuple) and len(part) >= 2:
                    seq = checker._seq_of(part[0])
                    if seq is not None:
                        got[seq] = email.message_from_bytes(part[1])
            return got
        except Exception as e:                       # noqa: BLE001
            wait = 5 * (attempt + 1)
            out(f"  download dropped ({e}); reconnecting in {wait}s")
            time.sleep(wait)
            try:
                holder[0] = _connect(account)
            except Exception as e2:                  # noqa: BLE001
                out(f"  reconnect failed: {e2}")
    return {}


def _headers(checker, account, holder, clause, gmail_window, out, batch=200, tries=5):
    """(seq, headers) for the window, reconnecting when a batch is dropped."""
    seqs = checker._window_seqs(holder[0], clause, gmail_window)
    for i in range(0, len(seqs), batch):
        chunk = seqs[i:i + batch]
        for attempt in range(tries):
            try:
                _, resp = holder[0].fetch(b",".join(chunk),
                                          "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
                break
            except Exception as e:                   # noqa: BLE001
                wait = 5 * (attempt + 1)
                out(f"  header download dropped ({e}); reconnecting in {wait}s")
                time.sleep(wait)
                try:
                    holder[0] = _connect(account)
                except Exception as e2:              # noqa: BLE001
                    out(f"  reconnect failed: {e2}")
        else:
            out(f"  gave up on {len(chunk)} headers -- run again")
            continue
        for part in resp or []:
            if isinstance(part, tuple) and len(part) >= 2:
                seq = checker._seq_of(part[0])
                if seq is not None:
                    yield seq, email.message_from_bytes(part[1])


def _messages(checker, account, since, out=print):
    """(seq, merchant key, message) for every retailer email in the window that
    is not carried over yet."""
    holder = [_connect(account)]
    try:
        wanted = []
        clause = f"SINCE {datetime.strptime(since, '%Y-%m-%d').strftime('%d-%b-%Y')}"
        for seq, head in _headers(checker, account, holder, clause, ep._gmail_window(since=since), out):
            found = rp.find_parser(head)
            if found is None:
                if rp.is_forward(head):
                    wanted.append((seq, ep._FORWARD))
                continue
            name = checker._merchant_key(found)
            cfg = checker.merchants.get(name)
            if cfg is not None and not cfg.get("enabled", True):
                continue
            if database.email_applied(f"{name}:{ep.email_key(head, seq)}"):
                yield seq, name, None                # already carried over
                continue
            wanted.append((seq, name))
        out(f"  {len(wanted)} emails to read")
        for i in range(0, len(wanted), 10):
            chunk = wanted[i:i + 10]
            bodies = _bodies(checker, account, holder, [seq for seq, _ in chunk], out)
            for seq, name in chunk:
                yield seq, name, bodies.get(seq, False)
    finally:
        try:
            holder[0].logout()
        except Exception:
            pass


def migrate(cfg, since, apply=False, out=print):
    checker = ep.EmailChecker(cfg)
    refunds_left = defaultdict(float)
    conn = database.get_conn()
    for r in conn.execute("SELECT id, COALESCE(amount_refunded, 0) FROM orders"):
        refunds_left[r[0]] = float(r[1])
    conn.close()

    tally = defaultdict(int)
    pending = []
    seen = 0
    for account in ep._get_imap_accounts(cfg.get("imap", {})):
        out(f"Reading {account['username']}…")
        for seq, name, msg in _messages(checker, account, since, out):
            seen += 1
            if seen % 200 == 0:
                out(f"  {seen} emails looked at")
            if msg is None:
                tally["already carried over"] += 1
                continue
            if msg is False:
                tally["could not download -- run again"] += 1
                continue
            try:
                plan = checker._plan(msg, seq, name, enrich=False)
            except Exception as e:                        # noqa: BLE001
                tally["unreadable"] += 1
                out(f"  could not read {name}:{seq}: {e}")
                continue
            if plan is None or plan["action"] != "save":
                tally["nothing to carry over"] += 1       # re-read harmlessly every scan
                continue
            new_uid = plan["email_uid"]
            if database.email_applied(new_uid):
                tally["already carried over"] += 1
                continue
            old_uid = f"{new_uid.split(':', 1)[0]}:{seq}"
            existing = database.find_order(plan["merchant"], plan["order_number"])
            olds = _old_targets(old_uid)
            target = None
            if existing and existing["id"] in olds:
                target, why = existing["id"], "same email, old name"
            elif existing and _reflected(existing, plan, refunds_left):
                target, why = existing["id"], "already on the order"
            elif not existing and olds:
                target, why = olds[0], "order since deleted; keep it deleted"
            if target is None:
                pending.append(plan)
                continue
            tally[why] += 1
            if apply:
                database.mark_email_applied(new_uid, target)

    out(f"{'Recorded' if apply else 'Would record'} permanent names:")
    for k, v in sorted(tally.items()):
        out(f"  {v:4d}  {k}")
    out(f"Not yet in the ledger -- the next scan applies these if within its window ({len(pending)}):")
    for p in sorted(pending, key=lambda p: p.get("received_at") or ""):
        out(f"  {(p.get('received_at') or '')[:10]}  {p['merchant']} #{p['order_number']}  "
            f"{p['status']}  {p['note']}  | {p['subject'][:60]}")
    return tally, pending


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="record the names (default: report only)")
    ap.add_argument("--since", default="2026-07-01", help="first day to carry over (YYYY-MM-DD)")
    args = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "config.json"), encoding="utf-8") as f:
        config = json.load(f)
    database.init_db()
    migrate(config, args.since, apply=args.apply)
    sys.exit(0)
