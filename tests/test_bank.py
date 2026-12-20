"""Exercise the real SQLite ledger in disposable installations."""

import re
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from family_bank import create_app, database, prepare_setup


class FamilyBankTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.path = self.dir / "data" / "family.sqlite3"
        self.app = create_app(self.path)
        self.app.testing = True
        self.client = self.app.test_client()
        self.file = self.dir / "secrets" / "parents.html"
        self.url = "http://127.0.0.1:8765"
        with self.app.app_context():
            prepare_setup(self.file, self.url)
        self.code = self.read_link()
        self.password = uuid.uuid4().hex

    def read_link(self):
        html = self.file.read_text(encoding="utf-8")
        return re.search(r"#setup=([\w-]+)", html)[1]

    def authorize(self):
        response = self.client.post("/api/login", json={
            "setup": self.code, "password": self.password,
        })
        self.assertEqual(response.status_code, 200)
        self.headers = {"Authorization": "Bearer " + response.json["token"]}

    def post(self, amount, **overrides):
        data = {"child": "sun", "change": amount, "receipt": uuid.uuid4().hex}
        return self.app.test_client().post("/api/transactions", headers=self.headers,
                                           json={**data, **overrides})

    def test_public_dashboard(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'dir="rtl"', page.data)
        self.assertNotIn(self.code.encode(), page.data)
        items = self.client.get("/api/accounts").json
        self.assertEqual([(child["name"], child["balance"]) for child in items],
                         [("ירח", 0), ("כוכב", 0), ("ענן", 0), ("שמש", 0)])
        self.assertEqual(self.client.get("/api/history").json["items"], [])
        self.assertEqual(self.client.get("/secrets/parents.html").status_code, 404)
        self.assertEqual(self.client.get("/data/family.sqlite3").status_code, 404)
        self.assertEqual(self.client.get("/", headers={"Host": "other.example"}).status_code, 400)

    def test_initial_setup_is_private_and_single_use(self):
        with self.app.app_context():
            prepare_setup(self.file, self.url)
        self.assertEqual(self.read_link(), self.code)
        for invalid in [None, "incorrect"]:
            payload = {"password": self.password, "setup": invalid}
            self.assertEqual(self.client.post("/api/login", json=payload).status_code, 403)
        self.authorize()
        payload = {"setup": self.code, "password": "replacement"}
        self.assertEqual(self.client.post("/api/login", json=payload).status_code, 403)
        self.assertEqual(self.client.post("/api/login", json={"password": "wrong"}).status_code, 401)
        self.assertEqual(self.client.post("/api/login", json={"password": self.password}).status_code, 200)
        with self.app.app_context():
            self.assertFalse(prepare_setup(self.file, self.url))
            row = database().execute("SELECT * FROM parent").fetchone()
            self.assertIsNone(row["setup"])
            self.assertNotEqual(row["password"], self.password)

    def test_four_digit_parent_code_and_progressive_cooldown(self):
        for value in ("abc1", "000", "12345", " 0000"):
            result = self.client.post("/api/login", json={"password": value, "setup": self.code})
            self.assertEqual(result.status_code, 400)
        self.password = "0" + str(uuid.uuid4().int % 1000).zfill(3)
        self.authorize()
        with self.app.app_context():
            row = database().execute("SELECT * FROM parent").fetchone()
            self.assertNotEqual(row["password"], self.password)
            self.assertIsNone(row["setup"])
        with patch("family_bank.time.time", return_value=1900000000) as clock:
            for _ in range(4):
                self.assertEqual(self.client.post("/api/login", json={"password": "x"}).status_code, 401)
            for delay in (60, 120):
                blocked = self.client.post("/api/login", json={"password": "x"})
                self.assertEqual(blocked.status_code, 429)
                self.assertEqual(blocked.headers["Retry-After"], str(delay))
                self.assertEqual(self.client.post("/api/login", json={"password": self.password}).status_code, 429)
                clock.return_value += delay
            self.assertEqual(self.client.post("/api/login", json={"password": self.password}).status_code, 200)
            self.assertEqual(self.client.post("/api/login", json={"password": "x"}).status_code, 401)

    def test_no_writes_without_valid_session(self):
        self.headers = {}
        self.assertEqual(self.post(100).status_code, 401)
        self.headers = {"Authorization": "Bearer invalid"}
        self.assertEqual(self.post(100).status_code, 401)
        self.authorize()
        self.client.post("/api/logout", json={}, headers=self.headers)
        self.assertEqual(self.post(100).status_code, 401)
        token = self.client.post("/api/login", json={"password": self.password}).json["token"]
        self.headers = {"Authorization": "Bearer " + token}
        with self.app.app_context(), database() as db:
            db.execute("UPDATE sessions SET expires=0")
        self.assertEqual(self.post(100).status_code, 401)
        self.assertEqual(self.client.get("/api/history").json["items"], [])

    def test_validation_and_idempotent_retries(self):
        self.authorize()
        for invalid in (None, False, True, 0, 2.25, "100", 10**10):
            self.assertEqual(self.post(invalid).status_code, 400)
        self.assertEqual(self.post(100, child="other").status_code, 400)
        self.assertEqual(self.post(100, note="a" * 101).status_code, 400)
        self.assertEqual(self.post(-1).status_code, 409)
        key = uuid.uuid4().hex
        for _ in range(2):
            self.assertEqual(self.post(1250, receipt=key).json[3]["balance"], 1250)
        self.assertEqual(self.post(10, receipt=key).status_code, 409)
        self.assertEqual(self.post(-25).json[3]["balance"], 1225)
        self.assertEqual(self.post(-1226).status_code, 409)
        self.assertEqual(self.post(500, child="cloud").json[2]["balance"], 500)
        ledger = self.client.get("/api/history?child=sun").json
        self.assertEqual([item["change"] for item in ledger["items"]], [-25, 1250])
        again = create_app(self.path).test_client()
        self.assertEqual([item["balance"] for item in again.get("/api/accounts").json],
                         [0, 0, 500, 1225])

    def test_concurrent_withdrawals_and_password_reset(self):
        self.authorize()
        self.post(1000)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.post, [-600, -600]))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409])
        with self.app.app_context():
            prepare_setup(self.file, self.url, reset=True)
        self.assertNotEqual(self.read_link(), self.code)
        self.assertEqual(self.post(1).status_code, 401)
        self.assertEqual(self.client.get("/api/accounts").json[3]["balance"], 400)

    def test_optional_deposit_and_withdrawal_notes_saved_with_the_right_entries(self):
        self.authorize()
        deposit_note = "דמי כיס\nעל השבוע האחרון"
        self.assertEqual(self.post(4500, note=deposit_note).status_code, 200)
        self.assertEqual(self.post(500).status_code, 200)
        note = "קניית ספר\nמתנה ליום הולדת"
        self.assertEqual(self.post(-1000, note=note).status_code, 200)
        self.assertEqual(self.post(-500).status_code, 200)
        self.assertEqual(self.post(-500, note="א" * 101).status_code, 400)
        self.assertEqual(self.post(-4000, note="אין יתרה מספקת").status_code, 409)
        again = create_app(self.path).test_client()
        for query in ("", "?child=sun"):
            entries = again.get("/api/history" + query).json["items"]
            self.assertEqual([(r["change"], r["note"]) for r in entries],
                             [(-500, ""), (-1000, note), (500, ""), (4500, deposit_note)])
        self.assertEqual(again.get("/api/accounts").json[3]["balance"], 3500)

    def test_group_deposit_and_receipt_replay(self):
        self.authorize()
        children = ["sun", "star", "cloud"]
        data = {"children": children, "change": 5015, "note": "מתנה משותפת",
                "receipt": uuid.uuid4().hex}
        def submit(payload):
            return self.app.test_client().post("/api/transactions", json=payload, headers=self.headers)

        self.assertEqual(self.client.post("/api/transactions", json=data).status_code, 401)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, [data, dict(data, children=children[::-1])]))
        for result in results:
            self.assertEqual(result.status_code, 200)
            self.assertEqual([child["balance"] for child in result.json], [0, 5015, 5015, 5015])
        for update in ({"change": 5000}, {"note": "שונה"}, {"children": children[:2]}):
            self.assertEqual(submit({**data, **update}).status_code, 409)
        self.assertEqual(self.post(5015, child="cloud", receipt=data["receipt"],
                                   note=data["note"]).status_code, 409)
        client = create_app(self.path).test_client()
        entries = client.get("/api/history").json["items"]
        self.assertCountEqual([r["child"] for r in entries], children)
        self.assertEqual(len({r["created"] for r in entries}), 1)
        for child in children:
            rows = client.get("/api/history?child=" + child).json["items"]
            self.assertEqual([(r["kind"], r["change"], r["note"]) for r in rows],
                             [("deposit", 5015, data["note"])])

    def test_group_validation_and_all_or_nothing(self):
        self.authorize()
        self.post(999_999_990)
        data = {"children": ["star", "sun"], "change": 10, "receipt": uuid.uuid4().hex}
        def submit(**changes):
            return self.client.post("/api/transactions", json={**data, **changes}, headers=self.headers)

        for invalid in (None, [], ["star", "missing"], ["star", "star"], "sun", [[], "sun"]):
            self.assertEqual(submit(children=invalid).status_code, 400)
        self.assertEqual(submit(child="cloud").status_code, 400)
        self.assertEqual(submit(change=-1).status_code, 400)
        self.assertEqual(submit(change=0).status_code, 400)
        self.assertEqual(submit().status_code, 409)
        self.assertEqual(len(self.client.get("/api/history").json["items"]), 1)
        result = submit(children=["moon", "star", "cloud", "sun"], change=9)
        self.assertEqual([c["balance"] for c in result.json], [9, 9, 9, 999_999_999])
        self.assertEqual(self.client.get("/api/history?child=cloud").json["items"][0]["note"], "")

    def test_history_pagination(self):
        self.authorize()
        for n in range(32):
            self.post(n + 1)
        ledger = self.client.get("/api/history").json
        self.assertTrue(ledger["more"])
        self.assertEqual(len(ledger["items"]), 30)
        cursor = ledger["items"][-1]["id"]
        rest = self.client.get(f"/api/history?before={cursor}").json
        self.assertFalse(rest["more"])
        self.assertEqual([item["change"] for item in rest["items"]], [2, 1])
