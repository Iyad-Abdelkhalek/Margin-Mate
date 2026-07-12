"""Tax-time reporting: P&L statement, GST/BAS estimate, FY helpers, and the
financial-year picker — the accountant-ready export's data layer."""
import database


def _sale(db, price, cost, date, qty=1, shipping=0.0, status="completed", platform=None):
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price,
                              sale_date, status, shipping_cost, platform)
           VALUES ('X', ?, ?, ?, ?, ?, ?, ?)""",
        (qty, price, cost, date, status, shipping, platform),
    )
    conn.commit(); conn.close()


def _expense(db, amount, date, category="General"):
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO expenses (description, amount, category, expense_date) VALUES ('e', ?, ?, ?)",
        (amount, category, date),
    )
    conn.commit(); conn.close()


# ── FY helpers ───────────────────────────────────────────────────────────────

def test_fy_bounds_is_july_to_june():
    assert database.fy_bounds(2025) == ("2025-07-01", "2026-06-30")


def test_current_fy_start_year_straddles_july():
    assert database.current_fy_start_year("2026-06-30") == 2025   # still last FY in June
    assert database.current_fy_start_year("2026-07-01") == 2026   # new FY in July


# ── P&L ──────────────────────────────────────────────────────────────────────

def test_pnl_core_math(db):
    _sale(db, price=100, cost=60, date="2025-08-10", shipping=5)   # in FY25/26
    _sale(db, price=50,  cost=20, date="2025-09-01", shipping=0)
    _expense(db, 30, "2025-08-15", "Postage supplies")
    start, end = database.fy_bounds(2025)
    r = database.get_tax_report(start, end)
    assert r["revenue"] == 150
    assert r["cogs"] == 80
    assert r["gross_profit"] == 70            # 150 - 80
    assert r["shipping_out"] == 5
    assert r["expenses_total"] == 30
    assert r["total_deductions"] == 35        # shipping + expenses
    assert r["net_profit"] == 35              # 70 - 35
    assert r["sales_count"] == 2 and r["units_sold"] == 2


def test_only_completed_sales_in_period_count(db):
    _sale(db, 100, 40, "2025-08-10")                        # counts
    _sale(db, 999, 40, "2025-08-11", status="presale")      # excluded (not completed)
    _sale(db, 200, 40, "2024-08-10")                        # excluded (prior FY)
    start, end = database.fy_bounds(2025)
    r = database.get_tax_report(start, end)
    assert r["revenue"] == 100 and r["sales_count"] == 1


def test_expenses_and_platform_breakdowns(db):
    _sale(db, 100, 10, "2025-08-01", platform="eBay")
    _sale(db, 40, 10, "2025-08-02", platform="Etsy")
    _expense(db, 20, "2025-08-01", "Postage")
    _expense(db, 5, "2025-08-02", "Postage")
    _expense(db, 15, "2025-08-03", "Fees")
    start, end = database.fy_bounds(2025)
    r = database.get_tax_report(start, end)
    cats = {c["category"]: c["total"] for c in r["expenses_by_cat"]}
    assert cats == {"Postage": 25, "Fees": 15}
    plats = {p["platform"]: p["total"] for p in r["revenue_by_platform"]}
    assert plats == {"eBay": 100, "Etsy": 40}


# ── GST/BAS estimate ─────────────────────────────────────────────────────────

def test_gst_estimate_10pct_inclusive(db):
    _sale(db, price=110, cost=55, date="2025-08-10")   # $110 inc GST → $10 GST on sale
    start, end = database.fy_bounds(2025)
    g = database.get_tax_report(start, end)["gst"]
    assert g["rate"] == 0.10
    assert g["gst_on_sales"] == 10.0                    # 110 * 1/11
    assert g["gst_credits"] == 5.0                      # cogs 55 * 1/11
    assert g["net_gst"] == 5.0                          # 10 - 5 payable


# ── Financial-year picker ────────────────────────────────────────────────────

def test_list_financial_years_from_data_plus_current(db):
    _sale(db, 10, 5, "2023-09-01")     # FY2023
    _expense(db, 5, "2024-08-01")      # FY2024
    years = [y["fy_start_year"] for y in database.list_financial_years()]
    assert 2023 in years and 2024 in years
    assert years == sorted(years, reverse=True)          # newest first
    assert years[0] >= database.current_fy_start_year()  # current FY always present


# ── API routes ───────────────────────────────────────────────────────────────

def test_tax_report_json_route(db):
    import app as app_module
    _sale(db, 100, 60, "2025-08-10", shipping=5)
    _expense(db, 30, "2025-08-15")
    client = app_module.app.test_client()
    r = client.get("/api/reports/tax?fy=2025")
    assert r.status_code == 200
    j = r.get_json()
    assert j["label"] == "FY2025/26"
    assert j["revenue"] == 100 and j["net_profit"] == 5   # 100-60-5-30
    assert j["gst"]["gst_on_sales"] > 0


def test_tax_report_csv_download(db):
    import app as app_module
    _sale(db, 110, 55, "2025-08-10")
    client = app_module.app.test_client()
    r = client.get("/api/reports/tax.csv?fy=2025")
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("text/csv")
    assert "attachment" in r.headers["Content-Disposition"]
    body = r.get_data(as_text=True)
    assert "Profit & Loss" in body and "Net profit" in body and "GST" in body


def test_financial_years_route(db):
    import app as app_module
    _sale(db, 10, 5, "2024-09-01")
    client = app_module.app.test_client()
    r = client.get("/api/reports/financial-years")
    assert r.status_code == 200
    assert any(y["fy_start_year"] == 2024 for y in r.get_json())
