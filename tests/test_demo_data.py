def _add_real_sale(db):
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price, sale_date, status) "
        "VALUES ('REAL ITEM', 1, 100, 50, '2026-06-01', 'completed')"
    )
    conn.commit()
    conn.close()


def test_load_demo_tags_rows_and_is_idempotent(db):
    counts1 = db.load_demo_data()
    assert counts1["orders"] > 0 and counts1["sales"] > 0 and counts1["inventory"] > 0
    conn = db.get_conn()
    untagged = conn.execute("SELECT COUNT(*) FROM orders WHERE is_demo = 0").fetchone()[0]
    tagged = conn.execute("SELECT COUNT(*) FROM orders WHERE is_demo = 1").fetchone()[0]
    conn.close()
    assert untagged == 0
    assert tagged == counts1["orders"]
    counts2 = db.load_demo_data()
    assert all(v == 0 for v in counts2.values())


def test_demo_status_reflects_presence(db):
    assert db.demo_status()["present"] is False
    db.load_demo_data()
    assert db.demo_status()["present"] is True


def test_clear_demo_removes_only_demo_rows(db):
    _add_real_sale(db)
    db.load_demo_data()
    db.clear_demo_data()
    conn = db.get_conn()
    real = conn.execute("SELECT COUNT(*) FROM sales WHERE product_name = 'REAL ITEM'").fetchone()[0]
    demo_sales = conn.execute("SELECT COUNT(*) FROM sales WHERE is_demo = 1").fetchone()[0]
    demo_batches = conn.execute("SELECT COUNT(*) FROM inventory_batches WHERE is_demo = 1").fetchone()[0]
    conn.close()
    assert real == 1
    assert demo_sales == 0
    assert demo_batches == 0
    assert db.demo_status()["present"] is False


def test_demo_routes_smoke(db):
    import app as app_module
    c = app_module.app.test_client()
    assert c.get("/api/demo/status").get_json()["present"] is False
    assert c.post("/api/demo/load").status_code == 200
    assert c.get("/api/demo/status").get_json()["present"] is True
    assert c.post("/api/demo/clear").status_code == 200
    assert c.get("/api/demo/status").get_json()["present"] is False
