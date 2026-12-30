"""No VMware network access: only a local MOCK subprocess and synthetic SDKs."""
import http.client
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import time
import unittest
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

import app
import inventory
from sessions import Sessions

SITE = "https://inventory.example.invalid"
COOKIE = "__Host-inventory"
ROUTES = ("/", "/vms", "/hosts", "/datastores", "/export/excel",
          "/export/vms.xlsx", "/export/hosts.xlsx", "/export/datastores.xlsx")


def settings():
    return dict(FLASK_SECRET_KEY=secrets.token_hex(32), APP_HOST="inventory.example.invalid",
                VC_HOST="vc.example.invalid")


def csrf(body):
    return re.search(rb'name="csrf" value="([^"]+)"', body)[1].decode()


class Web(unittest.TestCase):
    def setUp(self):
        self.app = app.create_app(settings())
        self.client = self.app.test_client()
        self.store = self.app.extensions["inventory_sessions"]
        stub = patch("inventory.fetch", return_value=inventory.demo())
        self.fetch = stub.start()
        self.addCleanup(stub.stop)
        self.pwd = " " + secrets.token_urlsafe() + " "

    def get(self, path, client=None):
        return (client or self.client).get(path, base_url=SITE)

    def post(self, path, fields, client=None):
        return (client or self.client).post(path, base_url=SITE, data=fields)

    def cookie(self, client=None):
        return (client or self.client).get_cookie(COOKIE, domain="inventory.example.invalid").value

    def replay(self, value):
        self.client.set_cookie(COOKIE, value, domain="inventory.example.invalid")

    def fields(self, client=None):
        return dict(csrf=csrf(self.get("/login", client).data), user="sample-user", password=self.pwd)

    def login(self, client=None):
        response = self.post("/login", self.fields(client), client)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/")
        return response

    def test_all_routes_deny_without_session(self):
        for path in ROUTES:
            self.assertEqual(self.get(path).location, "/login")
            self.assertEqual(self.client.head(path, base_url=SITE).status_code, 303)
        self.assertEqual(self.get("/logout").status_code, 405)
        self.fetch.assert_not_called()

    def test_transport_host_body_and_input(self):
        self.assertFalse(self.app.debug)
        self.assertEqual(self.client.get("/login", base_url=SITE.replace("https:", "http:"),
                                         headers={"X-Forwarded-Proto": "https"}).status_code, 403)
        self.assertEqual(self.client.get("/login", base_url="https://other.invalid").status_code, 400)
        self.assertEqual(self.get("/login?q=test").status_code, 400)
        self.assertEqual(self.client.post("/login", base_url=SITE, json={}).status_code, 415)
        fields = self.fields()
        for extra in ({"insecure": "on"}, {"host": "other.invalid"}, {"port": "-443"},
                      {"user": ["a", "b"]}, {"next": "//other.invalid"}):
            self.assertEqual(self.post("/login", fields | extra).status_code, 400)
        for extra in ({"user": ""}, {"user": "abc\n"}, {"password": ""},
                      {"password": "x"*1025}, {"password": "\x00"}):
            self.assertEqual(self.post("/login", self.fields() | extra).status_code, 400)
        self.assertEqual(self.post("/login", self.fields() | {"password": "x"*9000}).status_code, 413)
        self.fetch.assert_not_called()

    def test_csrf_rotation_single_use_and_logout(self):
        fields = self.fields()
        old = self.cookie()
        other = self.app.test_client()
        for invalid in ("", "ñ", self.fields(other)["csrf"]):
            self.assertEqual(self.post("/login", fields | {"csrf": invalid}).status_code, 403)
        self.assertEqual(self.post("/login", {"user": "a", "password": "b"}).status_code, 400)
        self.fetch.assert_not_called()
        self.assertEqual(self.post("/login", fields).status_code, 303)
        current = self.cookie()
        self.assertNotEqual(old, current)
        token = csrf(self.get("/").data)
        self.assertEqual(self.post("/logout", {"csrf": fields["csrf"]}).status_code, 403)
        self.assertEqual(self.get("/").status_code, 200)
        self.assertEqual(self.post("/logout", {"csrf": token}).status_code, 303)
        self.replay(current)
        for route in ROUTES:
            self.assertEqual(self.get(route).location, "/login")
        self.replay(old)
        self.assertEqual(self.post("/login", fields).status_code, 403)
        self.fetch.assert_called_once()

    def test_cookie_contains_only_opaque_id(self):
        response = self.login()
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, response.headers["Set-Cookie"])
        serializer = self.app.session_interface.get_signing_serializer(self.app)
        payload = serializer.loads(self.cookie())
        self.assertEqual(list(payload), ["sid"])
        self.assertNotIn(self.pwd, repr(self.store.entries))
        self.assertNotIn("sample-user", repr(self.store.entries))
        self.assertEqual(self.fetch.call_args.args[2], self.pwd)
        self.replay("x" + self.cookie())
        self.assertEqual(self.get("/").location, "/login")
        self.replay(serializer.dumps({"vc_user": "demo", "vc_pass": "unused"}))
        self.assertEqual(self.get("/").location, "/login")

    def test_isolation_html_headers_and_downloads(self):
        first = inventory.demo()
        first["vms"][0]["Name"] = "<synthetic>"
        self.fetch.side_effect = [first, inventory.demo()]
        self.login()
        other = self.app.test_client()
        self.login(other)
        self.assertNotIn(b"synthetic", self.get("/vms", other).data)
        self.assertIn(b"&lt;synthetic&gt;", self.get("/vms").data)
        for path in ROUTES:
            response = self.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
            if path.startswith("/export"):
                self.assertIn("attachment", response.headers["Content-Disposition"])
                with ZipFile(BytesIO(response.data)) as z:
                    sheets = [n for n in z.namelist() if n.startswith("xl/worksheets/")]
                    self.assertEqual(len(sheets), 3 if path == "/export/excel" else 1)
        self.assertEqual(self.fetch.call_count, 2)

    def test_expiry_not_extended(self):
        self.store.clock = lambda: 0
        self.login()
        self.store.clock = lambda: 599
        self.assertEqual(self.get("/").status_code, 200)
        self.store.clock = lambda: 600
        self.assertEqual(self.get("/export/excel").location, "/login")
        self.assertFalse(self.store.entries)

    def test_no_leak_on_failure_or_tls_fallback(self):
        for error, expected in ((RuntimeError, 401), (ssl.SSLError, 502)):
            self.fetch.side_effect = error(self.pwd)
            with self.assertLogs(self.app.logger, "WARNING") as logs:
                result = self.post("/login", self.fields())
            self.assertEqual(result.status_code, expected)
            self.assertNotIn(self.pwd, result.get_data(as_text=True) + repr(logs.output))
            self.assertEqual(self.get("/").location, "/login")
        self.assertEqual(self.fetch.call_count, 2)

    def test_rate_limit(self):
        self.store.clock = lambda: 0
        for _ in range(10):
            self.assertTrue(self.store.allow_attempt())
        self.assertEqual(self.post("/login", self.fields()).status_code, 429)
        self.fetch.assert_not_called()
        self.store.clock = lambda: 60
        self.assertTrue(self.store.allow_attempt())

    def test_mock_no_secrets(self):
        client = app.create_app({"MOCK": "1"}).test_client()
        page = client.get("/login")
        self.assertNotIn(b"password", page.data)
        self.assertEqual(client.get("/vms").status_code, 303)
        self.assertEqual(client.post("/login", data={"csrf": csrf(page.data), "password": "unused"}).status_code, 400)
        self.assertEqual(client.get("/login", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code, 403)
        self.fetch.assert_not_called()


class Units(unittest.TestCase):
    def test_configuration_fails_closed(self):
        for value in ("", "short", "a"*64):
            with self.assertRaises(ValueError):
                app.create_app(settings() | {"FLASK_SECRET_KEY": value})
        for host in ("", "https://vc.invalid", "vc.invalid:443", "a@vc.invalid",
                     "127.0.0.1", "169.254.0.1", "localhost", "vc.invalid/path", "0x7f000001"):
            with self.assertRaises(ValueError):
                app.create_app(settings() | {"VC_HOST": host})
        with self.assertRaises(OSError):
            app.create_app(settings() | {"VC_CA_FILE": "nonexistent-test-ca.pem"})
        with self.assertRaises(ValueError):
            app.create_app({"MOCK": "true"})

    def test_purge_capacity(self):
        store = Sessions(lambda: 0)
        for _ in range(32):
            self.assertTrue(store.create({}))
        self.assertIsNone(store.create({}))
        anon = store.create(None)
        store.clock = lambda: 300
        store.purge()
        self.assertIsNone(store.get(anon))
        self.assertEqual(len(store.entries), 32)
        store.clock = lambda: 615
        store.purge()
        self.assertFalse(store.entries)

    def test_tls_sdk_and_cleanup(self):
        target = inventory.configure_target(settings())
        self.assertTrue(target[1].check_hostname)
        self.assertEqual(target[1].verify_mode, ssl.CERT_REQUIRED)
        with patch("inventory.SoapStubAdapter") as stub, patch.object(inventory.vim, "ServiceInstance") as si:
            content = si.return_value.RetrieveContent.return_value
            content.viewManager.CreateContainerView.return_value.view = []
            result = inventory.fetch(target, "sample", "unused")
            self.assertEqual(result, {"vms": [], "hosts": [], "datastores": []})
            self.assertIs(stub.call_args.kwargs["sslContext"], target[1])
            self.assertEqual(stub.call_args.kwargs["port"], 443)
            self.assertEqual(stub.call_args.kwargs["host"], target[0])
            self.assertEqual(content.viewManager.CreateContainerView.return_value.Destroy.call_count, 3)
            content.viewManager.CreateContainerView.side_effect = RuntimeError
            with self.assertRaises(RuntimeError):
                inventory.fetch(target, "sample", "unused")
            self.assertEqual(content.sessionManager.Logout.call_count, 2)
            self.assertEqual(stub.return_value.DropConnections.call_count, 2)

    def test_real_adapter_rejects_tls_without_retry(self):
        target = inventory.configure_target(settings())
        with patch.object(http.client.HTTPSConnection, "connect", autospec=True,
                          side_effect=ssl.SSLCertVerificationError("synthetic")) as connect:
            with self.assertRaises(ssl.SSLCertVerificationError):
                inventory.fetch(target, "sample", "unused")
            connect.assert_called_once()
            connection = connect.call_args.args[0]
            self.assertIs(connection._context, target[1])
            self.assertTrue(connection._context.check_hostname)
            self.assertEqual(connection.port, 443)
            self.assertEqual(connection.timeout, 10)

    def test_sheet_text_only(self):
        output, _ = inventory.export_excel({"vms": [{"Name": s} for s in
                              ("=1+1", "+1", "@text", "https://example.invalid", "-2")]}, "demo")
        with ZipFile(output) as book:
            sheet = book.read("xl/worksheets/sheet1.xml")
            self.assertNotIn(b"<f>", sheet)
            self.assertNotIn(b"hyperlink", sheet)
            self.assertIn(b"=1+1", book.read("xl/sharedStrings.xml"))


class EntryPoint(unittest.TestCase):
    def exercise(self, demo):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = str(sock.getsockname()[1])
        env = {"MOCK": "1", "PORT": port, "PATH": os.environ["PATH"]}
        if "SYSTEMROOT" in os.environ:
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        if not demo:
            env.update(settings(), MOCK="0", PROXY_IP="127.0.0.1")
        proc = subprocess.Popen([sys.executable, "app.py"], env=env)
        try:
            base = "http://127.0.0.1:" + port
            client = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                urllib.request.HTTPCookieProcessor(CookieJar()))

            def visit(path, token=None):
                data = None if not token else urllib.parse.urlencode({"csrf": token}).encode()
                req = urllib.request.Request(base + path, data, headers=dict(client.addheaders))
                with client.open(req, timeout=5) as resp:
                    return resp.url, resp.read()

            if not demo:
                client.addheaders = [("Host", "inventory.example.invalid"), ("X-Forwarded-Proto", "https")]
            for _ in range(100):
                if proc.poll() is not None:
                    self.fail("Server failed to start")
                try:
                    url, page = visit("/login")
                    break
                except urllib.error.HTTPError:
                    raise
                except urllib.error.URLError:
                    time.sleep(.1)
            else:
                self.fail("Startup timeout")
            if not demo:
                self.assertIn(b'name="password"', page)
                self.assertNotIn(b'name="host"', page)
                client.addheaders = [("Host", "inventory.example.invalid")]
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    visit("/login")
                caught.exception.close()
                self.assertEqual(caught.exception.code, 403)
                return
            url, home = visit("/login", csrf(page))
            self.assertEqual(url, base + "/")
            self.assertIn(b"Demo", home)
            for path in ROUTES:
                url, body = visit(path)
                self.assertEqual(url, base + path)
                if path.startswith("/export"):
                    self.assertTrue(body.startswith(b"PK"))
            self.assertIn(b"VM-App-01", visit("/vms")[1])
            self.assertIn(b"filter", visit("/static/filter.js")[1])
            visit("/logout", csrf(home))
            self.assertEqual(visit("/export/excel")[0], base + "/login")
        finally:
            proc.terminate()
            proc.wait(timeout=10)

    def test_python_app_local_http(self):
        self.exercise(True)

    def test_python_app_proxy_get_only(self):
        self.exercise(False)
