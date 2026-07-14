"""Server-side jobs — the compute that used to run in the local Flask app now runs
against the cloud DB, reusing the same proven modules.

- poll_tracking: courier tracking via `tracking_providers.track()` (GoPeople/CP/
  Shippit/…), writing snapshots and advancing delivered orders.
- sync_catalog: the targeted Kmart sitemap sync via `kmart_catalog`, writing into
  the shared cloud product cache.

These import the repo-root modules (pure logic, no Flask/SQLite coupling), so the
cloud runs from the repo root. Email ingestion (IMAP → orders) is the remaining
piece and is a larger port of EmailChecker onto this DB — tracked separately.
"""
import dataclasses

from .models import EbayListing  # noqa: F401  (ensures table registered)
from .models import Order, ProductCache, TrackingSnapshot


def poll_tracking(session, verify=None, uid=None):
    """Poll open shipped cloud orders with a tracking number; store snapshots;
    advance delivered. Scoped to `uid` when given. Returns {checked, updated,
    delivered, errors}."""
    import tracking_providers

    report = {"checked": 0, "updated": [], "delivered": [], "errors": []}
    q = (session.query(Order)
         .filter(Order.status == "shipped",
                 Order.tracking_number.isnot(None),
                 Order.tracking_number != ""))
    if uid is not None:
        q = q.filter(Order.user_id == uid)
    orders = q.all()
    for o in orders:
        status = tracking_providers.track(o.tracking_number, carrier_hint=o.carrier, verify=verify)
        if status.error:
            report["errors"].append({"order_number": o.order_number, "error": status.error})
            continue
        report["checked"] += 1
        ts = o.tracking or TrackingSnapshot(order_id=o.id)
        prev = ts.status
        ts.tracking_number = status.tracking_number
        ts.carrier = status.carrier
        ts.status = status.status
        ts.last_location = status.last_location
        ts.estimated_delivery = status.estimated_delivery
        ts.events = [dataclasses.asdict(e) for e in (status.events or [])]
        o.tracking = ts
        if prev != status.status:
            report["updated"].append({"order_number": o.order_number, "status": status.status})
        if status.delivered:
            o.status = "delivered"
            report["delivered"].append({"order_number": o.order_number})
    session.commit()
    return report


class _CloudCache:
    """Adapter so `kmart_catalog` (parameterised on a `database`) writes to the
    cloud product cache instead of the Flask SQLite one."""
    def __init__(self, session):
        self.session = session

    def get_cached_product(self, retailer, sku):
        row = self.session.get(ProductCache, {"retailer": retailer, "sku": str(sku)})
        return row.product_name if row else None

    def cache_product(self, retailer, sku, product_name):
        row = self.session.get(ProductCache, {"retailer": retailer, "sku": str(sku)})
        if row:
            row.product_name = product_name
        else:
            self.session.add(ProductCache(retailer=retailer, sku=str(sku), product_name=product_name))
        self.session.commit()


def sync_catalog(session, config=None, fetch=None):
    """Run the targeted Kmart sitemap sync into the shared cloud cache."""
    import kmart_catalog
    return kmart_catalog.sync_categories(config or {}, _CloudCache(session), fetch=fetch)
