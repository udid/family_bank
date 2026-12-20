"""Check the same prefix and Origin policy as a reverse proxy."""

import secrets
import tempfile
import unittest
from pathlib import Path

from family_bank import create_app, digest


class GatewayTests(unittest.TestCase):
    origin = "https://bank.example.test"
    prefix = "/demo"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "family.sqlite3"
        self.code = secrets.token_urlsafe(32)
        self.client = self.build_client()

    def build_client(self):
        app = create_app(self.path, prefix=self.prefix, origin=self.origin,
                         setup_digest=digest(self.code))
        return app.test_client()

    def test_gateway_path_and_host(self):
        page = self.client.get(self.prefix + "/", base_url=self.origin)
        self.assertEqual(page.status_code, 200)
        self.assertIn("noindex", page.headers["X-Robots-Tag"])
        self.assertNotIn(b'"/static/', page.data)
        self.assertNotIn(self.code.encode(), page.data)
        self.assertNotIn(digest(self.code).encode(), page.data)
        self.assertEqual(self.client.get("/api/accounts").status_code, 404)
        for path in ["/api/accounts", "/api/history", "/static/style.css", "/static/app.js",
                     "/static/art/savings.svg"]:
            with self.client.get(self.prefix + path, base_url=self.origin) as result:
                self.assertEqual(result.status_code, 200)
        probe = self.client.get(self.prefix + "/api/health", base_url="http://127.0.0.1:8080")
        self.assertEqual(probe.json, {"ok": True})
        self.assertEqual(self.client.get(self.prefix + "/api/history").json["items"], [])

    def test_origin_setup_and_auth_after_restart(self):
        url = self.prefix + "/api/login"
        password = secrets.token_urlsafe(18)
        payload = {"password": password, "setup": self.code}
        for headers in [{}, {"Origin": "https://other.example"}]:
            self.assertEqual(self.client.post(url, json=payload, headers=headers).status_code, 403)
        same_site = {"Origin": self.origin}
        result = self.client.post(url, json=payload, headers=same_site)
        self.assertEqual(result.status_code, 200)
        restarted = self.build_client()
        self.assertEqual(restarted.post(url, json=payload, headers=same_site).status_code, 403)
        result = restarted.post(url, json={"password": password}, headers=same_site)
        self.assertEqual(result.status_code, 200)
        headers = {"Authorization": "Bearer " + result.json["token"]}
        action = self.prefix + "/api/transactions"
        transfer = {"child": "star", "change": 234, "receipt": secrets.token_hex(12)}
        self.assertEqual(restarted.post(action, json=transfer, headers=headers).status_code, 403)
        response = restarted.post(action, json=transfer, headers={**headers, **same_site})
        self.assertEqual(response.json[1]["balance"], 234)
