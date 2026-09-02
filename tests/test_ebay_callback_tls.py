"""The eBay OAuth redirect has to land on something that speaks TLS.

eBay sends the browser to https:// regardless of how the redirect URL was
registered. Against a plain-HTTP Flask server that dies with
ERR_SSL_PROTOCOL_ERROR after the user has already approved on eBay -- the
consent succeeds and the token is lost at the last hop.

The cert is self-signed on purpose. The only client is this machine's browser,
for one redirect; the token exchange itself goes out over eBay's own HTTPS.
"""
import os

import app as mm


def test_the_callback_url_is_https():
    url = mm._ebay_callback_url()
    assert url.startswith("https://"), "an http callback guarantees a handshake failure"
    assert str(mm.TLS_PORT) in url


def test_the_callback_is_not_on_the_main_port():
    """The desktop shell cannot click through a certificate warning, so the app
    itself stays plain HTTP and only this listener is encrypted."""
    assert mm.TLS_PORT != mm.DEFAULT_PORT


def test_the_cert_covers_localhost():
    from cryptography import x509

    cert_path, _ = mm._self_signed_cert()
    cert = x509.load_pem_x509_certificate(open(cert_path, "rb").read())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    names = [str(g.value) for g in san]
    assert "localhost" in names
    assert "127.0.0.1" in names


def test_the_cert_is_reused_not_regenerated():
    """Regenerating each launch would re-prompt the browser every time."""
    first_cert, first_key = mm._self_signed_cert()
    stamp = os.path.getmtime(first_cert)
    again_cert, again_key = mm._self_signed_cert()
    assert (again_cert, again_key) == (first_cert, first_key)
    assert os.path.getmtime(again_cert) == stamp, "the cert was rewritten"


def test_a_busy_tls_port_does_not_stop_the_app(monkeypatch):
    """Losing the callback listener is recoverable; failing to boot is not."""
    monkeypatch.setattr(mm, "_port_is_free", lambda p: False)
    mm._start_tls_callback_listener()          # must simply return


def test_a_cert_failure_does_not_stop_the_app(monkeypatch):
    monkeypatch.setattr(mm, "_port_is_free", lambda p: True)

    def boom():
        raise RuntimeError("no cryptography")

    monkeypatch.setattr(mm, "_self_signed_cert", boom)
    mm._start_tls_callback_listener()          # must simply return
