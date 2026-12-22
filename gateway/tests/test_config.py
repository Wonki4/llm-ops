"""TLS settings of the connections to LiteLLM and the backend."""

import ssl

import certifi

from app.config import Settings


def test_the_certificates_are_read_once():
    one = Settings()
    assert one.ssl_context is one.ssl_context
    assert one.ssl_context.verify_mode == ssl.CERT_REQUIRED


def test_checking_can_be_switched_off_or_given_a_bundle():
    off = Settings(ssl_verify_setting="false").ssl_context
    assert (off.verify_mode, off.check_hostname) == (ssl.CERT_NONE, False)
    own = Settings(ssl_verify_setting=certifi.where()).ssl_context
    assert (own.verify_mode, own.check_hostname) == (ssl.CERT_REQUIRED, True)
    assert own.get_ca_certs()
