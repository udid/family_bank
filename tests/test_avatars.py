"""Only bundled avatars may be chosen without parent credentials."""

import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from family_bank import AVATARS, create_app, database


class AvatarTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.sqlite3"
        self.app = create_app(self.path)
        self.client = self.app.test_client()

    def test_gallery_and_defaults(self):
        children = self.client.get("/api/accounts").json
        self.assertEqual([item["avatar"] for item in children], ["fox", "koala", "frog", "bunny"])
        page = self.client.get("/").get_data(as_text=True)
        self.assertEqual(page.count('name="avatar"'), len(AVATARS))
        for key, name in AVATARS.items():
            with self.subTest(avatar=key):
                self.assertIn(f'value="{key}" aria-label="{name}"', page)
                with self.client.get(f"/static/art/{key}.svg") as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(ElementTree.fromstring(response.data).get("viewBox"), "0 0 64 64")

    def test_choice_persists_without_parent_or_financial_changes(self):
        with self.app.app_context(), database() as db:
            db.execute("INSERT INTO ledger VALUES(1,'sun',199,'old',1,'test')")
        old_history = self.client.get("/api/history").json
        expected = self.client.get("/api/accounts").json
        for key in ("unicorn", "lion", "lion"):
            data = {"child": "sun", "avatar": key}
            self.assertEqual(self.client.post("/api/avatar", json=data).json, data)
        expected[3]["avatar"] = "lion"
        other = create_app(self.path).test_client()
        self.assertEqual(other.get("/api/accounts").json, expected)
        self.assertIn('data-avatar-for="sun" src="static/art/lion.svg"', other.get("/").get_data(as_text=True))
        self.assertEqual(other.get("/api/history").json, old_history)
        self.assertEqual(other.post("/api/transactions", json={}).status_code, 401)
        self.assertEqual(other.post("/api/settings", json={"rate_bp": 10}).status_code, 401)
        with self.app.app_context():
            self.assertEqual(database().execute("SELECT COUNT(*) FROM avatars").fetchone()[0], 1)

    def test_reject_other_changes_and_unlisted_images(self):
        original = self.client.get("/api/accounts").json
        for payload in [{}, {"child": "other", "avatar": "cat"}, {"child": [], "avatar": "cat"},
                        {"child": "sun", "avatar": "lion", "change": 1},
                        *({"child": "sun", "avatar": value} for value in
                          ["", None, {}, "savings", "../fox", "https://example.org/image.png"])]:
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post("/api/avatar", json=payload).status_code, 400)
        self.assertEqual(self.client.get("/api/accounts").json, original)

    def test_gateway_origin_and_prefix(self):
        origin = "https://bank.example.test"
        client = create_app(self.path, prefix="/demo", origin=origin).test_client()
        data = {"child": "cloud", "avatar": "penguin"}
        url = "/demo/api/avatar"
        for headers in ({}, {"Origin": "https://other.example"}):
            self.assertEqual(client.post(url, json=data, headers=headers).status_code, 403)
        self.assertEqual(client.post(url, json=data, headers={"Origin": origin}).json, data)
        self.assertEqual(self.client.get("/api/accounts").json[2]["avatar"], "penguin")
