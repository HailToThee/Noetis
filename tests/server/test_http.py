import datetime
import os
import ssl
import tempfile
import threading
import types
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from noetis.server import http


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


class HTTPSVerificationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cert = Path(cls.tmp.name) / "cert.pem"
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Noetis test root CA")])
        now = datetime.datetime.now(datetime.timezone.utc)
        ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
              .not_valid_after(now + datetime.timedelta(days=1))
              .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
              .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, None, None), critical=True)
              .sign(ca_key, hashes.SHA256()))
        cls.cert.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(ca_name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
                .not_valid_after(now + datetime.timedelta(days=1))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
                .sign(ca_key, hashes.SHA256()))
        server_cert = Path(cls.tmp.name) / "server.pem"
        server_cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path = Path(cls.tmp.name) / "key.pem"
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                               serialization.NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(server_cert, key_path)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        cls.srv.socket = context.wrap_socket(cls.srv.socket, server_side=True)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()
        http._context.cache_clear()

    def test_untrusted_certificate_is_rejected(self):
        with patch.dict(os.environ, {"SSL_CERT_FILE": "", "SSL_CERT_DIR": ""}):
            with self.assertRaises(urllib.error.URLError):
                http.urlopen(f"https://localhost:{self.srv.server_port}", timeout=5)

    def test_explicit_trusted_certificate_is_used(self):
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(self.cert), "SSL_CERT_DIR": ""}):
            with http.urlopen(f"https://localhost:{self.srv.server_port}", timeout=5) as response:
                self.assertEqual(response.read(), b"ok")

    def test_hostname_mismatch_is_rejected(self):
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(self.cert), "SSL_CERT_DIR": ""}):
            with self.assertRaises(urllib.error.URLError):
                http.urlopen(f"https://127.0.0.1:{self.srv.server_port}", timeout=5)


class GnomeProxyTest(unittest.TestCase):
    SAMPLE = (
        "org.gnome.system.proxy mode 'manual'\n"
        "org.gnome.system.proxy use-same-proxy true\n"
        "org.gnome.system.proxy ignore-hosts ['*zhihu.com', 'localhost', '127.*', '192.168.*']\n"
        "org.gnome.system.proxy.http host '127.0.0.1'\n"
        "org.gnome.system.proxy.http port 7897\n"
        "org.gnome.system.proxy.https host '127.0.0.1'\n"
        "org.gnome.system.proxy.https port 7897\n"
    )

    def test_parse_gnome_manual_proxy_and_ignore_hosts(self):
        proxies, ignore = http._parse_gnome_proxies(self.SAMPLE)
        self.assertEqual(proxies, {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})
        self.assertIn("*zhihu.com", ignore)
        self.assertTrue(http._host_ignored("127.0.0.1", ignore))
        self.assertTrue(http._host_ignored("localhost", ignore))
        self.assertTrue(http._host_ignored("www.zhihu.com", ignore))
        self.assertTrue(http._host_ignored("192.168.1.5", ignore))
        self.assertFalse(http._host_ignored("arxiv.org", ignore))

    def test_parse_gnome_none_mode_returns_empty(self):
        proxies, ignore = http._parse_gnome_proxies(self.SAMPLE.replace("'manual'", "'none'"))
        self.assertEqual(proxies, {})
        self.assertEqual(ignore, [])

    def test_urlopen_routes_external_url_via_gnome_proxy_and_skips_ignored(self):
        gnome = ({"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"}, ["*zhihu.com"])
        with patch("urllib.request.getproxies", return_value={}), \
             patch.object(http, "_gnome_proxies", return_value=gnome), \
             patch("urllib.request.build_opener") as build_opener, \
             patch("urllib.request.urlopen", return_value="direct") as direct_open:
            build_opener.return_value.open.return_value = "proxied"
            req = urllib.request.Request("https://arxiv.org/pdf/1802.01557")
            self.assertEqual(http.urlopen(req, timeout=5), "proxied")
            build_opener.assert_called_once()
            self.assertEqual(http.urlopen("https://www.zhihu.com/", timeout=5), "direct")
            self.assertEqual(http.urlopen("http://127.0.0.1:8766/translate", timeout=5), "direct")
            self.assertEqual(direct_open.call_count, 2)

    def test_netcheck_proxy_env_uses_gnome_system_proxies(self):
        from noetis.engines import netcheck
        clean_env = {k: v for k, v in os.environ.items()
                     if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
        with patch.dict(os.environ, clean_env, clear=True), \
             patch.object(http, "system_proxies", return_value={"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897", "no": "localhost,127.0.0.1"}):
            env = netcheck.proxy_env()
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:7897")
        self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:7897")
        self.assertIn("127.0.0.1", env["NO_PROXY"])


class KdeProxyTest(unittest.TestCase):
    SAMPLE = (
        "[Proxy Settings]\n"
        "ProxyType=1\n"
        'httpProxy="127.0.0.1 7897"\n'
        "httpsProxy=http://127.0.0.1:7897\n"
        "NoProxyFor=localhost,127.0.0.1,*.internal.example\n"
        "ReversedException=false\n"
    )

    def setUp(self):
        http._kde_cache = (0.0, {}, [])

    def test_parse_kde_space_and_url_formats_none_and_no_proxy(self):
        proxies, ignore = http._parse_kde_proxies(self.SAMPLE)
        self.assertEqual(proxies, {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})
        self.assertIn("*.internal.example", ignore)
        for host in ("localhost", "127.0.0.1", "127.1.2.3", "::1", "host.local"):
            self.assertTrue(http._host_ignored(host, ignore), host)
        self.assertTrue(http._host_ignored("api.internal.example", ignore))
        self.assertFalse(http._host_ignored("arxiv.org", ignore))
        # 只填 httpProxy 时 https 复用 http
        only_http = "ProxyType=1\nhttpProxy=10.0.0.1 8888\n"
        self.assertEqual(http._parse_kde_proxies(only_http)[0],
                         {"http": "http://10.0.0.1:8888", "https": "http://10.0.0.1:8888"})
        self.assertEqual(http._parse_kde_proxies("ProxyType=0\nhttpProxy=127.0.0.1 7897\n"), ({}, []))

    def test_parse_kde_reversed_exception_uses_allow_list(self):
        text = ("ProxyType=1\nhttpProxy=127.0.0.1 7897\nNoProxyFor=intranet.example,*.corp.test\n"
                "ReversedException=true\n")
        proxies, ignore = http._parse_kde_proxies(text)
        self.assertEqual(proxies["https"], "http://127.0.0.1:7897")
        self.assertFalse(http._host_ignored("intranet.example", ignore))
        self.assertFalse(http._host_ignored("app.corp.test", ignore))
        self.assertTrue(http._host_ignored("external.example", ignore))
        self.assertTrue(http._host_ignored("127.0.0.1", ignore))
        # system_proxies 无法用 NO_PROXY 表达反转白名单：不把代理暴露给全局环境变量。
        with patch("urllib.request.getproxies", return_value={}), \
                patch.object(http, "_gnome_proxies", return_value=({}, [])), \
                patch.object(http, "_kde_proxies", return_value=(proxies, ignore)):
            self.assertEqual(http.system_proxies(), {})

    def test_kde_non_http_proxy_scheme_is_not_rewritten(self):
        proxies, ignore = http._parse_kde_proxies(
            "ProxyType=1\nhttpProxy=socks5://127.0.0.1:1080\nhttpsProxy=socks5://127.0.0.1:1080\n"
        )
        self.assertEqual(proxies, {})
        self.assertEqual(ignore, [])

    def test_netcheck_proxy_env_uses_kde_system_proxies_without_proxy_env(self):
        from noetis.engines import netcheck
        clean_env = {k: v for k, v in os.environ.items()
                     if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
        with patch.dict(os.environ, clean_env, clear=True), \
             patch.object(http, "system_proxies", return_value={
                 "http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897",
                 "no": "localhost,127.0.0.1,ignored.example"}):
            env = netcheck.proxy_env()
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:7897")
        self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:7897")
        self.assertIn("ignored.example", env["NO_PROXY"])

    def test_kde_probe_order_cache_and_system_urlopen_routing(self):
        values = {
            "ProxyType": "1",
            "httpProxy": '"127.0.0.1 7897"',
            "httpsProxy": "http://127.0.0.1:7897",
            "NoProxyFor": "localhost,ignored.example",
            "ReversedException": "false",
        }
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            key = argv[argv.index("--key") + 1]
            return types.SimpleNamespace(returncode=0, stdout=values[key] + "\n")

        def which(name):
            return "/usr/bin/kreadconfig6" if name == "kreadconfig6" else None

        with patch.object(http.sys, "platform", "linux"), \
                patch.object(http.shutil, "which", side_effect=which), \
                patch.object(http.subprocess, "run", side_effect=fake_run):
            proxies, ignore = http._kde_proxies()
            self.assertEqual(proxies["http"], "http://127.0.0.1:7897")
            self.assertIn("ignored.example", ignore)
            self.assertEqual(calls[0][0], "/usr/bin/kreadconfig6")
            self.assertIn("ProxyType", calls[0])
            count = len(calls)
            again, _ = http._kde_proxies()
            self.assertEqual(again, proxies)
            self.assertEqual(len(calls), count)  # 10 秒 TTL 缓存

        with patch("urllib.request.getproxies", return_value={}), \
                patch.object(http, "_gnome_proxies", return_value=({}, [])), \
                patch.object(http, "_kde_proxies", return_value=(proxies, ignore)), \
                patch("urllib.request.build_opener") as build_opener, \
                patch("urllib.request.urlopen", return_value="direct") as direct_open:
            build_opener.return_value.open.return_value = "proxied"
            self.assertEqual(http.system_proxies()["http"], "http://127.0.0.1:7897")
            self.assertIn("ignored.example", http.system_proxies()["no"])
            self.assertEqual(http.urlopen("https://arxiv.org/pdf/1.pdf", timeout=5), "proxied")
            self.assertEqual(http.urlopen("https://ignored.example/", timeout=5), "direct")
            self.assertEqual(http.urlopen("http://127.0.0.1:8765/", timeout=5), "direct")
            self.assertEqual(direct_open.call_count, 2)


class KeepAlivePoolTest(unittest.TestCase):
    def setUp(self):
        http._clear_pool()

    def tearDown(self):
        http._clear_pool()

    def test_keep_alive_reuses_same_socket_across_chunked_sse_requests(self):
        client_ports = []

        class SSEHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                client_ports.append(self.client_address[1])
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                for chunk in (b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n', b"data: [DONE]\n\n"):
                    self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), SSEHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_port}/v1/chat/completions"

        for _ in range(2):
            req = urllib.request.Request(
                url,
                data=b"{}",
                headers={"Content-Type": "application/json", "Connection": "keep-alive"},
            )
            with http.urlopen(req, timeout=5, direct=True) as resp:
                for raw in resp:
                    if b"[DONE]" in raw:
                        break  # Exit before consuming trailing chunked 0\r\n\r\n

        self.assertEqual(len(client_ports), 2)
        self.assertEqual(client_ports[0], client_ports[1])
