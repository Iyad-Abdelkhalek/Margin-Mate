import pathlib

HTML = pathlib.Path("templates/index.html").read_text(encoding="utf-8")
JS   = pathlib.Path("static/js/app.js").read_text(encoding="utf-8")


def test_dashboard_nav_and_pane_present():
    assert 'data-tab="dashboard"' in HTML
    assert 'id="tab-dashboard"' in HTML


def test_dashboard_is_default_active_pane():
    assert 'id="tab-dashboard" class="tab-pane active"' in HTML
    # Orders must no longer be the default landing pane
    assert 'id="tab-orders" class="tab-pane active"' not in HTML


def test_currency_picker_present():
    assert 'id="cfg-currency"' in HTML
    assert 'id="cfg-locale"' in HTML


def test_money_formatter_is_config_driven():
    assert "loadMoneyPrefs" in JS
    assert "_money.currency" in JS and "_money.locale" in JS
    assert "fmtAUD" not in JS, "fmtAUD must be renamed to fmtMoney"


def test_dashboard_endpoint_and_loader_wired():
    assert "/api/dashboard" in JS
    assert "function loadDashboard" in JS
