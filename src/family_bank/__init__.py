"""Family ledger. Monetary values are always integer agorot."""

import hashlib
import re
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, current_app, g, jsonify, render_template, request
from werkzeug.exceptions import NotFound
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.security import check_password_hash, generate_password_hash

from . import ledger
from .ledger import CHILDREN, IDS

MAX_BALANCE = 999_999_999
SESSION_SECONDS = 15 * 60
AVATARS = {
    "fox": "שועל", "koala": "קואלה", "frog": "צפרדע", "bunny": "ארנבת",
    "lion": "אריה", "panda": "פנדה", "cat": "חתול", "puppy": "כלבלב",
    "penguin": "פינגווין", "owl": "ינשוף", "tiger": "טיגריס", "monkey": "קוף",
    "dino": "דינוזאור", "unicorn": "חד־קרן", "raccoon": "דביבון", "whale": "לווייתן",
}


def database():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"], timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def prepare_setup(path: Path, url: str, reset=False):
    """Only a local file holder may claim a new installation."""
    db = database()
    with db:
        db.execute("BEGIN IMMEDIATE")
        auth = db.execute("SELECT * FROM parent").fetchone()
        if auth["password"] and not reset:
            return False
        if not reset and path.is_file():
            link = re.search(r"#setup=([\w-]+)", path.read_text(encoding="utf-8"))
            if link and digest(link[1]) == auth["setup"] and url in link.string:
                return True
        code = secrets.token_urlsafe(32)
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(render_template("setup.html", link=f"{url}/#setup={code}"),
                        encoding="utf-8")
        db.execute("UPDATE parent SET password=NULL, setup=?, failures=0, retry_at=0",
                   (digest(code),))
        db.execute("DELETE FROM sessions")
    return True


def accounts():
    db = database()
    # Read the date, balances and rates in a single snapshot. During transfers
    # reuse the existing transaction. Read-only requests close it at teardown.
    if not db.in_transaction:
        db.execute("BEGIN")
    due, default_rate = ledger.schedule(db)
    overrides = ledger.account_rates(db)
    balances = ledger.balances(db)
    choices = dict(db.execute("SELECT child, avatar FROM avatars"))
    result = []
    for key, name, avatar in CHILDREN:
        balance = balances.get(key, 0)
        credit = ledger.interest_credit(balance, overrides.get(key, default_rate))
        result.append(dict(id=key, name=name, avatar=choices.get(key, avatar), balance=balance,
                           next_saturday=due.isoformat(), expected_interest=credit))
    return result


def error(message, status=400):
    return jsonify(error=message), status


def token_hash():
    header = request.headers.get("Authorization", "")
    return digest(header[7:] if header.startswith("Bearer ") else "")


def login_cooldown(seconds):
    minutes = (seconds + 59) // 60
    wait = "דקה" if minutes == 1 else f"{minutes} דקות"
    return jsonify(error=f"יותר מדי ניסיונות. אפשר לנסות שוב בעוד {wait}."), 429, {
        "Retry-After": str(seconds)
    }


def parent_authorized(db):
    return db.execute("SELECT 1 FROM sessions WHERE key=? AND expires>?",
                      (token_hash(), int(time.time()))).fetchone() is not None


def valid_rate(value):
    return type(value) is int and 0 <= value <= 10000


def run_interest_scheduler(app):
    """Runs even when nobody has opened the site. Recover after outages or clock changes."""
    while True:
        try:
            with app.app_context():
                due, _ = ledger.synchronize(database())
            time.sleep(max(1, min(1800, ledger.midnight(due) - time.time())))
        except Exception:
            app.logger.exception("Weekly interest settlement failed, retrying in 60 seconds")
            time.sleep(60)


def create_app(path: Path, *, prefix="", origin="", setup_digest=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    app = Flask(__name__)
    hosts = ["localhost", "127.0.0.1"]
    if origin:
        hosts.append(urlsplit(origin).hostname)
    app.config.update(DATABASE=path, MAX_CONTENT_LENGTH=8192, TRUSTED_HOSTS=hosts)
    if prefix:
        app.wsgi_app = DispatcherMiddleware(NotFound(), {prefix: app.wsgi_app})
    with app.app_context():
        db = database()
        db.executescript("""
            CREATE TABLE IF NOT EXISTS parent(
                id INTEGER PRIMARY KEY CHECK (id=1), password TEXT, setup TEXT,
                failures INTEGER DEFAULT 0, retry_at INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS sessions(
                key TEXT PRIMARY KEY, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS avatars(
                child TEXT PRIMARY KEY, avatar TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ledger(
                id INTEGER PRIMARY KEY, child TEXT NOT NULL, change INTEGER NOT NULL,
                note TEXT NOT NULL, created INTEGER NOT NULL, receipt TEXT UNIQUE NOT NULL);
            CREATE INDEX IF NOT EXISTS by_child ON ledger(child, id);
        """)
        # Only a brand new database can use the provisioned one-time link.
        if setup_digest and not re.fullmatch("[0-9a-f]{64}", setup_digest):
            raise ValueError("Invalid setup digest")
        with db:
            db.execute("INSERT OR IGNORE INTO parent(id,setup) VALUES(1,?)", (setup_digest,))
        ledger.initialize(db)
        db.close()

    @app.teardown_appcontext
    def close(_):
        if db := g.pop("db", None):
            db.close()

    @app.before_request
    def json_posts():
        if request.method == "POST" and origin and request.headers.get("Origin") != origin:
            return error("מקור הבקשה אינו מורשה.", 403)
        if request.method == "POST" and not isinstance(request.get_json(silent=True), dict):
            return error("בקשה לא תקינה", 400)

        if request.endpoint in {"index", "summary", "history"}:
            ledger.synchronize(database())

    @app.after_request
    def headers(response):
        response.headers.update({
            "Cache-Control": "no-store" if request.endpoint != "static" else "no-cache",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; "
                                       "object-src 'none'; base-uri 'none'; form-action 'self'",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Robots-Tag": "noindex, nofollow, noarchive",
        })
        return response

    @app.get("/")
    def index():
        return render_template("index.html", accounts=accounts(), avatars=AVATARS)

    @app.get("/api/health")
    def health():
        db = database()
        db.execute("SELECT id FROM ledger LIMIT 1").fetchone()
        if db.execute("SELECT id FROM parent WHERE id=1").fetchone() is None:
            return jsonify(ok=False), 503
        due, _ = ledger.schedule(db)
        if ledger.midnight(due) + 120 < ledger.now():
            return jsonify(ok=False), 503
        return jsonify(ok=True)

    @app.get("/api/accounts")
    def summary():
        return jsonify(accounts())

    @app.post("/api/avatar")
    def choose_avatar():
        # The public picker can only select a bundled illustration for a known child.
        data = request.json
        child, avatar = data.get("child"), data.get("avatar")
        if set(data) != {"child", "avatar"} or not isinstance(child, str) or child not in IDS:
            return error("בחירת חשבון לא תקינה.")
        if not isinstance(avatar, str) or avatar not in AVATARS:
            return error("יש לבחור אווטאר מהרשימה.")
        db = database()
        with db:
            db.execute("""
                INSERT INTO avatars(child, avatar) VALUES(?, ?)
                ON CONFLICT(child) DO UPDATE SET avatar=excluded.avatar
                WHERE avatars.avatar <> excluded.avatar
            """, (child, avatar))
        return jsonify(child=child, avatar=avatar)

    @app.get("/api/history")
    def history():
        child = request.args.get("child")
        before = request.args.get("before", default=2**63 - 1, type=int)
        if (child and child not in IDS) or not 0 < before < 2**63:
            return error("פרטי חשבון לא תקינים")
        rows = database().execute("""
            SELECT l.id, l.child, l.change, l.note, l.created, w.rate_bp, w.opening_balance,
                   CASE WHEN w.ledger_id IS NOT NULL THEN 'interest'
                        WHEN l.change > 0 THEN 'deposit' ELSE 'withdrawal' END AS kind
            FROM ledger l LEFT JOIN weekly_interest w ON w.ledger_id=l.id
            WHERE (? IS NULL OR l.child=?) AND l.id<? ORDER BY l.id DESC LIMIT 31
        """, (child, child, before)).fetchall()
        return jsonify(items=[dict(row) for row in rows[:30]], more=len(rows) > 30)

    @app.post("/api/login")
    def login():
        password = request.json.get("password")
        code = request.json.get("setup")
        if not isinstance(password, str) or not 1 <= len(password) <= 128:
            return error("יש להזין סיסמה באורך עד 128 תווים")
        db = database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            auth = db.execute("SELECT * FROM parent").fetchone()
            now = int(time.time())
            if code is not None:
                if (not auth["setup"] or not isinstance(code, str) or
                        not secrets.compare_digest(auth["setup"], digest(code))):
                    return error("קישור ההגדרה כבר נוצל או אינו תקין.", 403)
                if len(password.strip()) < 8 and not re.fullmatch(r"[0-9]{4}", password):
                    return error("יש לבחור קוד בן 4 ספרות או סיסמה של 8 תווים לפחות.")
                db.execute("UPDATE parent SET password=?, setup=NULL",
                           (generate_password_hash(password),))
            elif not auth["password"]:
                return error("לפני הכניסה הראשונה יש לפתוח את קובץ הגדרת הסיסמה במחשב ההורים.", 403)
            elif auth["retry_at"] > now:
                return login_cooldown(auth["retry_at"] - now)
            elif not check_password_hash(auth["password"], password):
                failures = auth["failures"] + 1
                delay = 0 if failures < 5 else min(900, 60 * 2 ** min(failures - 5, 4))
                db.execute("UPDATE parent SET failures=?, retry_at=?",
                           (failures, now + delay if delay else 0))
                if delay:
                    return login_cooldown(delay)
                return error("הסיסמה שגויה. נסו שוב.", 401)
            token = secrets.token_urlsafe(32)
            db.execute("UPDATE parent SET failures=0, retry_at=0")
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            db.execute("INSERT INTO sessions VALUES (?, ?)", (digest(token), now + SESSION_SECONDS))
        return jsonify(token=token, seconds=SESSION_SECONDS)

    @app.post("/api/logout")
    def logout():
        db = database()
        with db:
            db.execute("DELETE FROM sessions WHERE key=?", (token_hash(),))
        return "", 204

    @app.route("/api/settings", methods=["GET", "POST"])
    def settings():
        db = database()
        with db:
            # Read authorization, the default and account overrides in one transaction.
            db.execute("BEGIN IMMEDIATE")
            if not parent_authorized(db):
                return error("נדרשת כניסה מחדש עם סיסמת ההורים.", 401)
            if request.method == "POST":
                changes = request.json
                overrides = changes.get("account_rates", {})
                if (not changes or set(changes) - {"rate_bp", "account_rates"}
                        or not isinstance(overrides, dict) or set(overrides) - IDS):
                    return error("הגדרות החשבונות אינן תקינות.")
                if (("rate_bp" in changes and not valid_rate(changes["rate_bp"]))
                        or any(v is not None and not valid_rate(v) for v in overrides.values())):
                    return error("יש לבחור ריבית שבועית בין 0% ל־100%.")
                due, rate = ledger.save_rates(db, changes, ledger.now())
            else:
                due, rate = ledger.settle(db, ledger.now())
            return jsonify(rate_bp=rate, account_rates=ledger.account_rates(db),
                           next_saturday=due.isoformat())

    @app.post("/api/transactions")
    def transact():
        data = request.json
        db = database()
        # Serialize the balance check and insert, including across browser tabs.
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not parent_authorized(db):
                return error("נדרשת כניסה מחדש עם סיסמת ההורים.", 401)
            instant = ledger.now()
            ledger.settle(db, instant)
            change = data.get("change")
            note, receipt = data.get("note", ""), data.get("receipt")
            if type(change) is not int or not 1 <= abs(change) <= MAX_BALANCE:
                return error("יש להזין סכום תקין.")
            if "children" in data and "child" in data:
                return error("בחירת חשבונות לא תקינה.")
            children = data.get("children", [data.get("child")])
            if (not isinstance(children, list) or not 1 <= len(children) <= len(IDS)
                    or any(not isinstance(key, str) or key not in IDS for key in children)
                    or len(set(children)) != len(children)):
                return error("יש לבחור חשבונות שונים מהרשימה.")
            if change < 0 and len(children) != 1:
                return error("משיכה אפשרית מחשבון אחד בכל פעם.")
            if not isinstance(note, str) or len(note) > 100:
                return error("אפשר להוסיף תיאור באורך עד 100 תווים.")
            if not isinstance(receipt, str) or not re.fullmatch("[a-zA-Z0-9-]{16,64}", receipt):
                return error("מזהה פעולה לא תקין.")
            # Keep the original receipt for the first entry. The reserved colon
            # suffix groups subsequent entries without changing legacy receipts.
            entries = [(key, change, note.strip()) for key in sorted(children)]
            previous = db.execute("""
                SELECT child, change, note FROM ledger
                WHERE receipt=? OR receipt GLOB ? ORDER BY child
            """, (receipt, receipt + ":*")).fetchall()
            if previous:
                if [tuple(row) for row in previous] != entries:
                    return error("מזהה הפעולה כבר נמצא בשימוש.", 409)
                return jsonify(accounts())

            # Check every recipient before writing any credit. The enclosing
            # transaction also rolls back the entire group on a database error.
            balances = ledger.balances(db)
            for key in children:
                new_balance = balances.get(key, 0) + change
                if new_balance < 0:
                    return error("אין מספיק כסף בחשבון למשיכה הזו.", 409)
                if change > 0 and new_balance > MAX_BALANCE:
                    name = next(name for child, name, _ in CHILDREN if child == key)
                    return error(f"ההפקדה לא בוצעה. היתרה של {name} תעבור את התקרה של 9,999,999.99 ₪.", 409)
            db.executemany("""
                INSERT INTO ledger(child, change, note, created, receipt) VALUES (?, ?, ?, ?, ?)
            """, [(*entry, instant, receipt if i == 0 else f"{receipt}:{entry[0]}")
                  for i, entry in enumerate(entries)])
            return jsonify(accounts())

    return app
