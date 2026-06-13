def _add_sale(db, product, qty, price, cost, sale_date, status="completed", shipping=0):
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price,
                              sale_date, status, shipping_cost)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (product, qty, price, cost, sale_date, status, shipping),
    )
    conn.commit()
    conn.close()


def _add_inv(db, name, qty, cost=0):
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO inventory (product_name, quantity, cost_price) VALUES (?, ?, ?)",
        (name, qty, cost),
    )
    conn.commit()
    conn.close()


def test_today_week_month_aggregates(db):
    _add_sale(db, "A", 1, 100, 60, "2026-06-13", shipping=5)  # today
    _add_sale(db, "B", 2,  50, 20, "2026-06-10")              # within week & month
    _add_sale(db, "C", 1,  80, 80, "2026-05-30")              # last month

    d = db.get_dashboard(today="2026-06-13")

    assert d["today"]["revenue"] == 100
    assert d["today"]["profit"] == 35           # 100 - 60 - 5
    assert d["today"]["sales_count"] == 1
    assert d["week"]["revenue"] == 200          # A(100) + B(2*50)
    assert d["month"]["revenue"] == 200         # June only
    assert d["month"]["profit"] == 95           # A:35 + B:(100-40)=60


def test_presales_excluded_from_revenue_and_listed_to_ship(db):
    _add_sale(db, "Pre", 1, 100, 40, "2026-06-13", status="presale")

    d = db.get_dashboard(today="2026-06-13")

    assert d["today"]["revenue"] == 0
    assert d["to_ship_count"] == 1
    assert d["to_ship"][0]["product_name"] == "Pre"


def test_low_stock_threshold(db):
    _add_inv(db, "Low", 2)
    _add_inv(db, "Plenty", 50)
    _add_inv(db, "Zero", 0)

    d = db.get_dashboard(today="2026-06-13", low_stock_threshold=3)

    names = [x["product_name"] for x in d["low_stock"]]
    assert "Low" in names
    assert "Plenty" not in names   # above threshold
    assert "Zero" not in names     # 0 = out of stock, not "low"
    assert d["low_stock_count"] == 1


def test_top_sellers_and_30_day_trend(db):
    _add_sale(db, "Hot",  3, 100, 50, "2026-06-12")  # profit 150
    _add_sale(db, "Mild", 1, 100, 90, "2026-06-12")  # profit 10

    d = db.get_dashboard(today="2026-06-13")

    assert d["top_sellers"][0]["product_name"] == "Hot"
    assert d["top_sellers"][0]["profit"] == 150
    assert len(d["trend"]) == 30
    assert d["trend"][-1]["date"] == "2026-06-13"
    assert d["trend"][-1]["profit"] == 0            # nothing sold today
    assert d["trend"][-2]["date"] == "2026-06-12"
    assert d["trend"][-2]["profit"] == 160          # 150 + 10


def test_dashboard_route_smoke(db):
    import app as app_module
    client = app_module.app.test_client()
    r = client.get("/api/dashboard")
    assert r.status_code == 200
    j = r.get_json()
    for k in ("today", "week", "month", "low_stock", "low_stock_count",
              "to_ship", "to_ship_count", "top_sellers", "trend"):
        assert k in j
