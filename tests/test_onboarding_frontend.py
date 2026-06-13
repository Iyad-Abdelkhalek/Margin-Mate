import pathlib

HTML = pathlib.Path("templates/index.html").read_text(encoding="utf-8")
JS = pathlib.Path("static/js/app.js").read_text(encoding="utf-8")


def test_wizard_markup_present():
    assert 'id="onboarding-overlay"' in HTML
    assert HTML.count("wiz-step") >= 2
    assert 'data-step="1"' in HTML and 'data-step="2"' in HTML
    assert 'data-step="3"' not in HTML          # demo-load slide removed
    assert 'id="wiz-currency"' in HTML and 'id="wiz-locale"' in HTML and 'id="wiz-tax"' in HTML


def test_boot_gate_and_controller_present():
    assert "openOnboarding" in JS
    assert "onboarding_complete" in JS
    assert "function taxLabel" in JS


def test_finish_persists_flag():
    assert "onboarding_complete: true" in JS


def test_settings_demo_card_present():
    assert 'id="demo-data-control"' in HTML
    assert "Re-run setup" in HTML
    assert "loadDemoControl" in JS and "clearDemoData" in JS and "loadDemoFromSettings" in JS


def test_onboarding_overlay_hides_via_overlay_hidden():
    # Regression guard: the wizard must hide through `.overlay.hidden { display:none }`.
    # An ID-level `#onboarding-overlay { display: ... }` rule (specificity 1,0,0) outranks
    # `.overlay.hidden` (0,2,0) and stops the overlay ever hiding — Finish/Skip become no-ops.
    import re
    css = pathlib.Path("static/css/style.css").read_text(encoding="utf-8")
    m = re.search(r"#onboarding-overlay\s*\{([^}]*)\}", css)
    assert not (m and "display" in m.group(1)), \
        "#onboarding-overlay must not set `display` (it overrides .overlay.hidden and breaks dismissal)"
    assert 'id="onboarding-overlay" class="overlay hidden"' in HTML


def test_wizard_footer_buttons_toggle_via_inline_display():
    # There is NO general `.hidden { display:none }` rule (only `.overlay.hidden`), and
    # `.btn { display:inline-flex }`, so toggling a `hidden` class on the footer buttons is a
    # no-op (Back/Next/Finish stay visible). They must hide via inline style.display instead.
    assert 'getElementById("wiz-next").style.display' in JS
    assert 'getElementById("wiz-finish").style.display' in JS
    assert 'getElementById("wiz-back").style.display' in JS
