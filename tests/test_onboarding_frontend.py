import pathlib

HTML = pathlib.Path("templates/index.html").read_text(encoding="utf-8")
JS = pathlib.Path("static/js/app.js").read_text(encoding="utf-8")


def test_wizard_markup_present():
    assert 'id="onboarding-overlay"' in HTML
    assert HTML.count("wiz-step") >= 3
    assert 'data-step="1"' in HTML and 'data-step="2"' in HTML and 'data-step="3"' in HTML
    assert 'id="wiz-currency"' in HTML and 'id="wiz-locale"' in HTML and 'id="wiz-tax"' in HTML


def test_boot_gate_and_controller_present():
    assert "openOnboarding" in JS
    assert "onboarding_complete" in JS
    assert "function taxLabel" in JS
    assert "/api/demo/load" in JS


def test_finish_persists_flag():
    assert "onboarding_complete: true" in JS


def test_settings_demo_card_present():
    assert 'id="demo-data-control"' in HTML
    assert "Re-run setup" in HTML
    assert "loadDemoControl" in JS and "clearDemoData" in JS and "loadDemoFromSettings" in JS
