import pathlib

from nav import assert_reachable

HTML = pathlib.Path("templates/index.html").read_text(encoding="utf-8")
JS   = pathlib.Path("static/js/app.js").read_text(encoding="utf-8")


def test_dashboard_is_reachable():
    assert_reachable("dashboard", "money")


def test_today_is_the_landing_pane_not_the_dashboard():
    """The app opens on outstanding work, not on a summary of finished work.

    The dashboard is still the first page of the Money section — it just is
    not what you are shown before you have asked for it."""
    assert 'id="tab-today" class="tab-pane active"' in HTML
    for not_landing in ("dashboard", "orders"):
        assert f'id="tab-{not_landing}" class="tab-pane active"' not in HTML
    assert 'switchTab("today");' in JS, "boot must route through switchTab"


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
