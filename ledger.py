from calendar import monthrange
from contextlib import contextmanager
from datetime import date
from decimal import Decimal


MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)


def shift_month(anchor, offset):
    month_index = (anchor.year - 1) * 12 + anchor.month - 1 + offset
    year, month = divmod(month_index, 12)
    year += 1
    month += 1
    return date(year, month, min(anchor.day, monthrange(year, month)[1]))


@contextmanager
def transaction(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


def generate_schedule(db, today):
    """Run inside the same write transaction as subscription changes."""
    horizon = shift_month(today, 12)
    subscriptions = db.execute("""
        SELECT s.*, (SELECT MAX(p.planned_date) FROM payments p
                     WHERE p.subscription_id = s.id) AS last_date
        FROM subscriptions s WHERE active = 1
    """).fetchall()
    for subscription in subscriptions:
        anchor = date.fromisoformat(subscription["first_date"])
        if anchor > horizon:
            continue
        step = 1 if subscription["period"] == "month" else 12
        offset = 0
        if subscription["last_date"]:
            last = date.fromisoformat(subscription["last_date"])
            offset = (last.year - anchor.year) * 12 + last.month - anchor.month + step
        last_offset = (horizon.year - anchor.year) * 12 + horizon.month - anchor.month
        rows = []
        for month_offset in range(offset, last_offset + 1, step):
            planned = shift_month(anchor, month_offset)
            if planned <= horizon:
                rows.append((subscription["id"], planned.isoformat(), subscription["amount"]))
        db.executemany("""
            INSERT INTO payments (subscription_id, planned_date, amount) VALUES (?, ?, ?)
            ON CONFLICT (subscription_id, planned_date) DO NOTHING
        """, rows)


def overview_totals(db):
    monthly_twelfths = 0
    count = 0
    for row in db.execute("SELECT period, amount FROM subscriptions WHERE active = 1"):
        monthly_twelfths += row["amount"] * (12 if row["period"] == "month" else 1)
        count += 1
    return Decimal(monthly_twelfths) / 12, count


def expense_summary(db, start, end):
    rows = db.execute("""
        SELECT substr(actual_date, 1, 7) AS month, SUM(amount) AS total, COUNT(*) AS count
        FROM payments WHERE status = 'paid' AND actual_date BETWEEN ? AND ?
        GROUP BY month
    """, (start.isoformat(), end.isoformat())).fetchall()
    return {row["month"]: (row["total"], row["count"]) for row in rows}


def seed_demo(db, today):
    demo = (
        ("screen", "Киноклуб", "Развлечения", 49900, "month", 3),
        ("audio", "Аудиоволна", "Музыка", 24900, "month", 7),
        ("cloud", "Облако 100", "Хранилище", 19900, "month", 11),
        ("fit", "Фитнес дома", "Здоровье", 79900, "month", 15),
        ("language", "Словарь+", "Обучение", 39000, "month", 19),
        ("design", "Студия цвета", "Работа", 65000, "month", 23),
        ("library", "Читальный зал", "Книги", 240000, "year", 8),
        ("files", "Архив Про", "Работа", 360000, "year", 21),
    )
    with transaction(db):
        created = []
        for key, name, category, amount, period, day in demo:
            first = shift_month(today.replace(day=day), -3 if key != "files" else -2)
            row = db.execute("""
                INSERT INTO subscriptions (name, category, amount, period, first_date, demo_key)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (demo_key) DO NOTHING RETURNING id
            """, (name, category, amount, period, first.isoformat(), key)).fetchone()
            if row:
                created.append((row["id"], key))
        if not created:
            return 0
        generate_schedule(db, today)
        unpaid = shift_month(today.replace(day=1), -1).isoformat()
        for subscription_id, key in created:
            db.execute("""
                UPDATE payments SET status = 'paid', actual_date = planned_date
                WHERE subscription_id = ? AND planned_date < ? AND status = 'pending'
            """, (subscription_id, unpaid if key == "screen" else today.isoformat()))
            if key == "language":
                db.execute("""
                    UPDATE payments SET status = 'skipped', actual_date = NULL
                    WHERE subscription_id = ? AND planned_date = ?
                """, (subscription_id, shift_month(today.replace(day=19), -2).isoformat()))
        return len(created)
