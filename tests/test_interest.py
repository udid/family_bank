"""Simulated Saturdays, using only disposable SQLite databases."""

import sqlite3
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from family_bank import create_app, database, digest, ledger, run_interest_scheduler


class InterestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "bank.db"
        self.clock = self.enterContext(patch("family_bank.ledger.now"))
        self.at("2026-12-18 23:59:59")
        code = uuid.uuid4().hex
        self.app = create_app(self.path, setup_digest=digest(code))
        self.app.testing = True
        self.client = self.app.test_client()
        response = self.client.post("/api/login", json={"password": uuid.uuid4().hex, "setup": code})
        self.headers = {"Authorization": "Bearer " + response.json["token"]}

    def at(self, when):
        self.clock.return_value = int(datetime.fromisoformat(when).replace(tzinfo=ledger.ZONE).timestamp())

    def transfer(self, child, amount):
        data = {"child": child, "change": amount, "receipt": uuid.uuid4().hex}
        result = self.client.post("/api/transactions", json=data, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        return result.json

    def rate(self, points):
        return self.client.post("/api/settings", json={"rate_bp": points}, headers=self.headers)

    def balances(self):
        return [item["balance"] for item in self.client.get("/api/accounts").json]

    def rows(self, sql):
        with self.app.app_context():
            return [tuple(r) for r in database().execute(sql)]

    def test_all_accounts_rounding_and_single_issuance(self):
        for child, amount in zip(ledger.CHILDREN, [10_000, 50, 49, 12345]):
            self.transfer(child[0], amount)
        self.assertEqual(self.balances(), [10000, 50, 49, 12345])
        self.assertEqual(self.rows("SELECT * FROM weekly_interest"), [])
        self.at("2026-12-19 00:00")
        self.assertEqual(self.balances(), [10100, 51, 49, 12468])
        self.at("2026-12-19 23:59")
        self.assertEqual(self.balances(), [10100, 51, 49, 12468])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM weekly_interest"), [(4,)])
        history = self.client.get("/api/history?child=moon").json["items"]
        self.assertEqual([r["kind"] for r in history], ["interest", "deposit"])
        self.assertEqual(history[0]["rate_bp"], 100)
        self.assertEqual(history[0]["opening_balance"], 10000)
        self.assertEqual(history[0]["change"], 100)
        self.assertEqual(history[0]["created"], ledger.midnight(date(2026, 12, 19)))

    def test_public_forecast_matches_real_credit_then_rolls_forward(self):
        for child, amount in zip(ledger.CHILDREN, (100, 10000, 99, 20000)):
            self.transfer(child[0], amount)
        changes = {"rate_bp": 50, "account_rates": {"star": 250, "sun": 0}}
        self.client.post("/api/settings", json=changes, headers=self.headers)
        guest = self.app.test_client()
        accounts = guest.get("/api/accounts").json
        self.assertEqual([a["expected_interest"] for a in accounts], [1, 250, 0, 0])
        self.assertTrue(all(a["next_saturday"] == "2026-12-19" for a in accounts))
        self.assertEqual(self.rows("SELECT count(*) FROM ledger"), [(4,)])
        self.assertEqual(self.rows("SELECT count(*) FROM weekly_interest"), [(0,)])
        self.at("2026-12-19 00:00")
        updated = guest.get("/api/accounts").json
        for before, after in zip(accounts, updated):
            self.assertEqual(after["balance"], before["balance"] + before["expected_interest"])
            self.assertEqual(after["next_saturday"], "2026-12-26")
        self.assertEqual(updated[1]["expected_interest"], 256)
        self.assertEqual(self.rows("SELECT count(*) FROM weekly_interest"), [(4,)])

    def test_dashboard_shows_each_forecast_and_the_next_saturday(self):
        self.transfer("star", 12345)
        self.transfer("sun", 21000)
        guest = self.app.test_client()
        page = guest.get("/").get_data(as_text=True)
        self.assertIn('id="table-forecast-date" dir="ltr" datetime="2026-12-19">19.12</time>', page)
        cells = page.split('<td class="interest">')[1:]
        amounts = [cell.split("<bdi>", 1)[1].split("</bdi>", 1)[0] for cell in cells]
        self.assertEqual(amounts, ["0", "1.23", "0", "2.10"])
        self.at("2026-12-19 00:00")
        updated = guest.get("/").get_data(as_text=True)
        self.assertIn('datetime="2026-12-26">26.12</time>', updated)

    def test_forecast_follows_movements_and_rate_changes(self):
        empty = self.client.get("/api/accounts").json
        self.assertEqual([a["expected_interest"] for a in empty], [0] * 4)
        self.assertEqual(self.transfer("cloud", 15000)[2]["expected_interest"], 150)
        self.assertEqual(self.transfer("cloud", -5000)[2]["expected_interest"], 100)
        self.rate(50)
        for value, expected in [(0, 0), (125, 125), (None, 50)]:
            self.client.post("/api/settings", json={"account_rates": {"cloud": value}}, headers=self.headers)
            item = self.client.get("/api/accounts").json[2]
            self.assertEqual((item["balance"], item["expected_interest"]), (10000, expected))
        self.assertEqual(self.rows("SELECT count(*) FROM ledger"), [(2,)])

    def test_tuesday_reboot_credits_saturday_before_any_visitors(self):
        for child, _, _ in ledger.CHILDREN:
            self.transfer(child, 10_000)
        rates = {"rate_bp": 50, "account_rates": {"star": 125, "cloud": 0}}
        result = self.client.post("/api/settings", json=rates, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.at("2026-12-22 14:30")
        restarted = create_app(self.path)
        # Inspect SQLite directly. A request to the dashboard would itself settle arrears.
        self.assertEqual(self.rows("""
            SELECT child, rate_bp, credit FROM weekly_interest ORDER BY child
        """), [("cloud", 0, 0), ("moon", 50, 50), ("star", 125, 125), ("sun", 50, 50)])
        self.assertEqual(self.rows("SELECT DISTINCT saturday, processed_at FROM weekly_interest"),
                         [("2026-12-19", self.clock.return_value)])
        self.assertEqual(self.rows("""
            SELECT created, COUNT(*) FROM ledger WHERE receipt LIKE 'interest:%' GROUP BY created
        """), [(ledger.midnight(date(2026, 12, 19)), 3)])
        self.assertEqual(restarted.test_client().get("/api/health").status_code, 200)
        self.at("2026-12-25 23:59:59")
        again = create_app(self.path)
        accounts = again.test_client().get("/api/accounts").json
        self.assertEqual([item["balance"] for item in accounts], [10050, 10125, 10000, 10050])
        self.assertTrue(all(item["next_saturday"] == "2026-12-26" for item in accounts))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM weekly_interest"), [(4,)])

    def test_interrupted_catch_up_rolls_back_and_retries_once(self):
        for child, _, _ in ledger.CHILDREN:
            self.transfer(child, 10_000)
        self.at("2026-12-28 10:00")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                CREATE TRIGGER interrupt_recovery AFTER INSERT ON weekly_interest
                WHEN NEW.saturday = '2026-12-26' AND NEW.child = 'star'
                BEGIN SELECT RAISE(ABORT, 'interrupted recovery'); END
            """)
        with self.app.app_context(), self.assertRaisesRegex(sqlite3.IntegrityError, "interrupted recovery"):
            ledger.synchronize(database())
        self.assertEqual(self.rows("SELECT COUNT(*) FROM ledger"), [(4,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM weekly_interest"), [(0,)])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TRIGGER interrupt_recovery")
        for _ in range(2):
            create_app(self.path)
            self.assertEqual(self.rows("""
                SELECT saturday, COUNT(*), SUM(credit) FROM weekly_interest GROUP BY saturday ORDER BY saturday
            """), [("2026-12-19", 4, 400), ("2026-12-26", 4, 404)])
            self.assertEqual(self.rows("SELECT COUNT(*), SUM(change) FROM ledger"), [(12, 40804)])

    def test_offline_compounding_and_restart(self):
        self.transfer("star", 10000)
        self.at("2027-01-02 18:05")
        for _ in range(2):
            app = create_app(self.path)
            accounts = app.test_client().get("/api/accounts").json
            self.assertEqual(accounts[1]["balance"], 10303)
        records = self.rows("SELECT saturday,credit FROM weekly_interest WHERE child='star' ORDER BY saturday")
        self.assertEqual(records, [("2026-12-19", 100), ("2026-12-26", 101), ("2027-01-02", 102)])
        self.assertEqual(self.rows("SELECT count(*) FROM ledger"), [(4,)])

    def test_protected_settings_and_prospective_rate(self):
        self.assertEqual(self.client.get("/api/settings").status_code, 401)
        self.assertEqual(self.client.post("/api/settings", json={"rate_bp": 0}).status_code, 401)
        for invalid in (True, -1, 10001, 1.5, None, "10"):
            self.assertEqual(self.rate(invalid).status_code, 400)
        status = self.client.get("/api/settings", headers=self.headers)
        self.assertEqual(status.json, {"rate_bp": 100, "account_rates": {}, "next_saturday": "2026-12-19"})
        self.transfer("sun", 10000)
        self.at("2026-12-19 00:00")
        self.assertEqual(self.rate(250).json, {"rate_bp": 250, "account_rates": {}, "next_saturday": "2026-12-26"})
        self.assertEqual(self.balances()[3], 10100)
        self.at("2026-12-26 00:00")
        self.assertEqual(self.balances()[3], 10353)
        self.assertEqual(self.rate(0).status_code, 200)
        self.at("2027-01-02 00:00")
        self.assertEqual(self.balances()[3], 10353)
        self.assertEqual(self.rows("SELECT rate_bp FROM interest_rates ORDER BY id"), [(100,), (250,), (0,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM weekly_interest WHERE credit=0"), [(10,)])

    def test_individual_rates_with_zero_and_shared_default(self):
        for child, _, _ in ledger.CHILDREN:
            self.transfer(child, 10_000)
        changes = {"rate_bp": 50, "account_rates": {"star": 250, "sun": 0, "cloud": 50}}
        response = self.client.post("/api/settings", json=changes, headers=self.headers)
        self.assertEqual(response.json, {**changes, "next_saturday": "2026-12-19"})
        # A rate explicitly set to the previous default stays fixed.
        self.assertEqual(self.rate(75).json["account_rates"], changes["account_rates"])
        self.at("2026-12-19 00:00")
        self.assertEqual(self.balances(), [10075, 10250, 10050, 10000])
        item = self.client.get("/api/history?child=star").json["items"][0]
        self.assertEqual((item["kind"], item["rate_bp"], item["change"]), ("interest", 250, 250))
        self.assertEqual(self.rows("SELECT rate_bp,credit FROM weekly_interest WHERE child='sun'"),
                         [(0, 0)])
        self.assertEqual(self.rows("SELECT count(*) FROM weekly_interest"), [(4,)])

    def test_reset_after_missed_saturdays_and_restart(self):
        self.transfer("star", 10000)
        self.transfer("cloud", 10000)
        data = {"account_rates": {"star": 250, "cloud": 0}}
        for _ in range(2):
            self.assertEqual(self.client.post("/api/settings", json=data, headers=self.headers).status_code, 200)
        self.at("2026-12-26 01:00")
        changed = {"rate_bp": 50, "account_rates": {"star": None}}
        result = self.client.post("/api/settings", json=changed, headers=self.headers)
        self.assertEqual(result.json, {"account_rates": {"cloud": 0}, "rate_bp": 50, "next_saturday": "2027-01-02"})
        self.assertEqual(self.balances(), [0, 10506, 10000, 0])
        self.assertEqual(self.rows("SELECT child, rate_bp, effective_on FROM account_rates ORDER BY id"),
                         [("cloud", 0, "2026-12-19"), ("star", 250, "2026-12-19"), ("star", None, "2027-01-02")])
        self.at("2027-01-02 00:00")
        restarted = create_app(self.path).test_client()
        self.assertEqual([a["balance"] for a in restarted.get("/api/accounts").json], [0, 10559, 10000, 0])
        self.assertEqual(self.rows("SELECT rate_bp FROM weekly_interest WHERE child='star' ORDER BY saturday"),
                         [(250,), (250,), (50,)])

    def test_reject_invalid_account_rates_without_partial_changes(self):
        data = {"account_rates": {"star": 250}}
        self.assertEqual(self.client.post("/api/settings", json=data).status_code, 401)
        for invalid in (None, [], "10", {"unknown": 20}, {"star": False}, {"star": "1"},
                        {"star": 10001}, {"star": -1}, {"star": 1.25}, {"star": 60, "sun": []}):
            with self.subTest(invalid=invalid):
                data = {"rate_bp": 50, "account_rates": invalid}
                self.assertEqual(self.client.post("/api/settings", json=data, headers=self.headers).status_code, 400)
        self.assertEqual(self.rows("SELECT * FROM account_rates"), [])
        self.assertEqual(self.rows("SELECT rate_bp FROM interest_rates"), [(100,)])

    def test_upgrade_from_global_only_keeps_rate_and_ledger(self):
        self.rate(50)
        self.transfer("star", 10_000)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE account_rates")
        app = create_app(self.path)
        client = app.test_client()
        result = client.get("/api/settings", headers=self.headers)
        self.assertEqual(result.json, {"rate_bp": 50, "account_rates": {}, "next_saturday": "2026-12-19"})
        self.assertEqual(self.balances(), [0, 10000, 0, 0])
        self.at("2026-12-19 00:00")
        self.assertEqual(self.balances(), [0, 10050, 0, 0])

    def test_movement_at_midnight_comes_after_interest(self):
        self.transfer("star", 20000)
        self.transfer("star", -10000)
        self.at("2026-12-19 00:00")
        self.transfer("star", 30000)
        self.transfer("cloud", 10000)
        self.assertEqual(self.balances(), [0, 40100, 10000, 0])
        self.assertEqual(self.rows("SELECT opening_balance,credit FROM weekly_interest WHERE child='cloud'"),
                         [(0, 0)])

    def test_concurrent_settlement(self):
        self.transfer("sun", 20000)
        self.at("2026-12-19 00:00")
        def trigger(_):
            with self.app.app_context():
                return ledger.synchronize(database())
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(trigger, range(16)))
        self.assertTrue(all(r == (date(2026, 12, 26), 100) for r in results))
        self.assertEqual(self.balances(), [0, 0, 0, 20200])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM weekly_interest"), [(4,)])

    def test_scheduler_without_visitors_and_health_is_read_only(self):
        self.transfer("moon", 10000)
        self.at("2026-12-19 00:04")
        self.assertEqual(self.client.get("/api/health").status_code, 503)
        self.assertEqual(self.rows("SELECT * FROM weekly_interest"), [])
        with patch("family_bank.time.sleep", side_effect=SystemExit), self.assertRaises(SystemExit):
            run_interest_scheduler(self.app)
        self.assertEqual(self.rows("SELECT SUM(change) FROM ledger"), [(10100,)])
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_time_zone_and_existing_ledger_migration(self):
        self.at("2026-03-20 10:00")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE weekly_interest")
            db.execute("DROP TABLE interest_rates")
            db.execute("INSERT INTO ledger VALUES(1,'star',10000,'old',1,'existing')")
        app = create_app(self.path)
        self.at("2026-03-28 00:00")
        items = app.test_client().get("/api/history").json["items"]
        self.assertEqual([r["change"] for r in items], [101, 100, 10000])
        self.assertEqual(items[0]["created"] - items[1]["created"], 167 * 3600)
        self.assertEqual(items[-1]["note"], "old")
        self.assertEqual(app.test_client().get("/api/settings", headers=self.headers).status_code, 200)
