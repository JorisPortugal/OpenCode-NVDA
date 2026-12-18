"""Testes de segurança do cliente HTTP da API local do OpenCode."""

import pathlib
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_addon  # instala os stubs NVDA e carrega o módulo real do addon

API = test_addon.MODULE.OpenCodeAPI


class LoopbackValidationTests(unittest.TestCase):
    def test_accepts_ipv4_loopback(self):
        self.assertTrue(API._is_loopback_url("http://127.0.0.1:4096"))

    def test_accepts_localhost(self):
        self.assertTrue(API._is_loopback_url("http://localhost:4096"))

    def test_accepts_ipv6_loopback(self):
        self.assertTrue(API._is_loopback_url("http://[::1]:4096"))

    def test_rejects_lan_and_public_addresses(self):
        for url in (
            "http://192.168.1.20:4096",
            "http://10.0.0.2:4096",
            "http://8.8.8.8:4096",
            "http://example.com:4096",
        ):
            with self.subTest(url=url):
                self.assertFalse(API._is_loopback_url(url))

    def test_rejects_non_http_schemes(self):
        for url in ("https://127.0.0.1:4096", "ftp://127.0.0.1:4096", "file:///tmp/x"):
            with self.subTest(url=url):
                self.assertFalse(API._is_loopback_url(url))

    def test_rejects_credentials_queries_fragments_and_bad_ports_in_service_url(self):
        for url in (
            "http://user:pass@127.0.0.1:4096",
            "http://127.0.0.1:4096/?x=1",
            "http://127.0.0.1:4096/#fragment",
            "http://127.0.0.1:99999",
            "http://127.0.0.1:notaport",
            "http:///missing-host",
        ):
            with self.subTest(url=url):
                self.assertFalse(API._is_loopback_url(url))

    def test_request_query_is_allowed_only_after_local_base_validation(self):
        self.assertTrue(API._is_loopback_url("http://127.0.0.1:4096/api/session?limit=20", allow_query=True))
        self.assertFalse(API._is_loopback_url("http://127.0.0.1:4096/api/session?limit=20"))

    def test_external_url_is_rejected_before_network_or_credentials(self):
        client = API()
        with mock.patch("urllib.request.build_opener") as build_opener:
            self.assertIsNone(client._raw("http://example.com:4096", "segredo", "/api/session"))
            build_opener.assert_not_called()

    def test_probe_rejects_external_service_url(self):
        client = API()
        with mock.patch.object(client, "_raw") as raw:
            self.assertFalse(client._probe("http://192.168.1.5:4096", "segredo"))
            raw.assert_not_called()


class RedirectProtectionTests(unittest.TestCase):
    def test_redirect_is_not_followed_and_authorization_stays_local(self):
        redirected_hits = []

        class TargetHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                redirected_hits.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        target = HTTPServer(("127.0.0.1", 0), TargetHandler)
        target_thread = threading.Thread(target=target.serve_forever, daemon=True)
        target_thread.start()

        local_headers = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                local_headers.append(self.headers.get("Authorization"))
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:%d/collect" % target.server_port)
                self.end_headers()

            def log_message(self, *args):
                pass

        local = HTTPServer(("127.0.0.1", 0), RedirectHandler)
        local_thread = threading.Thread(target=local.serve_forever, daemon=True)
        local_thread.start()
        try:
            client = API()
            self.assertIsNone(client._raw("http://127.0.0.1:%d" % local.server_port, "segredo", "/api/session"))
            self.assertEqual(len(local_headers), 1)
            self.assertTrue(local_headers[0].startswith("Basic "))
            self.assertEqual(redirected_hits, [])
        finally:
            local.shutdown()
            target.shutdown()
            local.server_close()
            target.server_close()
            local_thread.join(timeout=1)
            target_thread.join(timeout=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
