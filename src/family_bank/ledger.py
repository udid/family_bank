"""SQLite ledger and weekly settlement. Rates are hundredths of a percent."""

import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

CHILDREN = (("moon", "ירח", "fox"), ("star", "כוכב", "koala"),
            ("cloud", "ענן", "frog"), ("sun", "שמש", "bunny"))
IDS = {child[0] for child in CHILDREN}
ZONE = ZoneInfo("Asia/Jerusalem")
WEEK = timedelta(days=7)


def now():
    return int(time.time())


def midnight(day):
    return int(datetime.combine(day, datetime.min.time(), ZONE).timestamp())


def initialize(db):
    # Additive migration. Existing ledger rows and parent credentials are unchanged.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS interest_rates(
            id INTEGER PRIMARY KEY, rate_bp INTEGER NOT NULL CHECK(rate_bp BETWEEN 0 AND 10000),
            effective_on TEXT NOT NULL, changed_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS account_rates(
            id INTEGER PRIMARY KEY, child TEXT NOT NULL,
            rate_bp INTEGER CHECK(rate_bp BETWEEN 0 AND 10000),
            effective_on TEXT NOT NULL, changed_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS rates_by_child ON account_rates(child, id);
        CREATE TABLE IF NOT EXISTS weekly_interest(
            saturday TEXT NOT NULL, child TEXT NOT NULL,
            rate_bp INTEGER NOT NULL, opening_balance INTEGER NOT NULL,
            credit INTEGER NOT NULL, processed_at INTEGER NOT NULL,
            ledger_id INTEGER UNIQUE REFERENCES ledger(id),
            PRIMARY KEY(saturday, child));
    """)
    instant = now()
    today = datetime.fromtimestamp(instant, ZONE).date()
    first = today + timedelta(days=(5 - today.weekday()) % 7 or 7)
    with db:
        db.execute("INSERT OR IGNORE INTO interest_rates VALUES(1,100,?,?)",
                   (first.isoformat(), instant))
    synchronize(db)


def balances(db):
    return dict(db.execute("SELECT child, SUM(change) FROM ledger GROUP BY child"))


def schedule(db):
    row = db.execute("""
        SELECT rate_bp, effective_on, (SELECT MAX(saturday) FROM weekly_interest)
        FROM interest_rates ORDER BY id DESC LIMIT 1
    """).fetchone()
    rate, first, last = row
    return (date.fromisoformat(last) + WEEK if last else date.fromisoformat(first)), rate


def account_rates(db):
    """Only active overrides. A NULL entry returns that account to the default."""
    return dict(db.execute("""
        SELECT child, rate_bp FROM account_rates
        WHERE id IN (SELECT MAX(id) FROM account_rates GROUP BY child)
          AND rate_bp IS NOT NULL
    """))


def interest_credit(balance, rate_bp):
    """Weekly credit in agorot, rounding half an agora up."""
    return (balance * rate_bp + 5000) // 10000


def settle(db, instant):
    """Caller holds BEGIN IMMEDIATE. No change of rate or balance can pass a due week."""
    due, default = schedule(db)
    if midnight(due) > instant:
        return due, default
    overrides = account_rates(db)
    current = balances(db)
    while midnight(due) <= instant:
        day = due.isoformat()
        for child, _, _ in CHILDREN:
            rate = overrides.get(child, default)
            opening = current.get(child, 0)
            credit = interest_credit(opening, rate)
            entry = None
            if credit:
                entry = db.execute("""
                    INSERT INTO ledger(child,change,note,created,receipt) VALUES(?,?,?,?,?)
                """, (child, credit, "ריבית שבועית", midnight(due),
                      f"interest:{day}:{child}")).lastrowid
                current[child] = opening + credit
            # Keep a calculation even for zero balances without cluttering activity.
            db.execute("""
                INSERT INTO weekly_interest(
                    saturday, child, rate_bp, opening_balance, credit, processed_at, ledger_id)
                VALUES(?,?,?,?,?,?,?)
            """, (day, child, rate, opening, credit, instant, entry))
        due += WEEK
    return due, default


def synchronize(db):
    """Cheap read on normal days. Recheck under the write lock if a Saturday is due."""
    due, rate = schedule(db)
    if midnight(due) <= now():
        with db:
            db.execute("BEGIN IMMEDIATE")
            due, rate = settle(db, now())
    return due, rate


def save_rates(db, changes, instant):
    """Apply changes only after all due Saturdays have used the previous rates."""
    due, previous = settle(db, instant)
    rate = changes.get("rate_bp", previous)
    if rate != previous:
        db.execute("INSERT INTO interest_rates(rate_bp,effective_on,changed_at) VALUES(?,?,?)",
                   (rate, due.isoformat(), instant))
    current = account_rates(db)
    for child, value in changes.get("account_rates", {}).items():
        if value != current.get(child):
            db.execute("""
                INSERT INTO account_rates(child,rate_bp,effective_on,changed_at)
                VALUES(?,?,?,?)
            """, (child, value, due.isoformat(), instant))
    return due, rate
