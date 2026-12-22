import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

import click
from flask import (
    Flask, abort, flash, g, redirect, render_template, request, session, url_for,
)

from ledger import MONTHS, expense_summary, generate_schedule, overview_totals, seed_demo, shift_month, transaction


STATUSES = {"pending": "Ожидается", "paid": "Оплачен", "skipped": "Пропущен"}
PERIODS = {"month": "Ежемесячно", "year": "Ежегодно"}
PAYMENTS = """
    SELECT p.*, s.name, s.category, s.demo_key
    FROM payments p JOIN subscriptions s ON s.id = p.subscription_id
"""


def money(amount):
    rubles = (Decimal(amount) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{rubles:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def month_label(value):
    return f"{MONTHS[value.month - 1]} {value.year}"


def parse_date(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError
    return date.fromisoformat(value)


def parse_price(value):
    value = value.strip()
    if not re.fullmatch(r"[0-9]{1,9}([,.][0-9]{1,2})?", value):
        raise ValueError
    amount = int(Decimal(value.replace(",", ".")) * 100)
    if not amount:
        raise ValueError
    return amount


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.getenv("PULSE_SECRET_KEY"),
        DATABASE=os.getenv("PULSE_DATABASE") or str(Path(app.instance_path) / "pulse.sqlite3"),
        TODAY=lambda: datetime.now(ZoneInfo("Europe/Moscow")).date(),
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=64 * 1024,
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
    )
    if config:
        app.config.update(config)
    if not app.secret_key:
        raise RuntimeError("Укажите PULSE_SECRET_KEY в окружении или в файле .env (см. README.md).")
    app.jinja_env.filters.update(
        money=money, ru_date=lambda value: date.fromisoformat(value).strftime("%d.%m.%Y"),
        month_label=month_label,
    )

    def database():
        if "db" not in g:
            g.db = sqlite3.connect(app.config["DATABASE"])
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
        return g.db

    @app.teardown_appcontext
    def close_database(_error):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    with app.app_context():
        Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
        database().executescript(Path(app.root_path, "schema.sql").read_text(encoding="utf-8"))

    @app.before_request
    def prepare_request():
        if request.endpoint == "static":
            return
        if request.method == "POST":
            expected = session.get("csrf")
            given = request.form.get("csrf_token", "")
            if not expected or not secrets.compare_digest(expected.encode(), given.encode()):
                abort(400, "Проверка формы не пройдена. Откройте страницу заново и повторите действие.")
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        g.today = app.config["TODAY"]()

    @app.context_processor
    def ui_context():
        analysis_date = getattr(g, "today", None) or app.config["TODAY"]()
        return dict(csrf_token=session.get("csrf"), statuses=STATUSES, periods=PERIODS,
                    today=analysis_date.isoformat())

    @app.errorhandler(400)
    @app.errorhandler(404)
    def invalid_request(error):
        return render_template("error.html", error=error), error.code

    @app.get("/")
    def overview():
        db = database()
        today = g.today.isoformat()
        with transaction(db):
            generate_schedule(db, g.today)
            normalized, active = overview_totals(db)
            upcoming = db.execute(PAYMENTS + """
                WHERE p.status = 'pending' AND p.planned_date BETWEEN ? AND ?
                ORDER BY p.planned_date, p.id
            """, (today, (g.today + timedelta(days=30)).isoformat())).fetchall()
            overdue = db.execute("""
                SELECT COUNT(*) AS count, COALESCE(SUM(amount), 0) AS total FROM payments
                WHERE status = 'pending' AND planned_date < ?
            """, (today,)).fetchone()
            start = g.today.replace(day=1)
            spent, _count = expense_summary(db, start, g.today).get(today[:7], (0, 0))
        return render_template(
            "overview.html", normalized=normalized, active=active, upcoming=upcoming,
            upcoming_total=sum(row["amount"] for row in upcoming), overdue=overdue, spent=spent,
            current_month=month_label(start),
        )

    @app.get("/subscriptions")
    def subscriptions():
        rows = database().execute("SELECT * FROM subscriptions ORDER BY active DESC, id DESC").fetchall()
        return render_template("subscriptions.html", subscriptions=rows)

    @app.route("/subscriptions/new", methods=["GET", "POST"])
    def new_subscription():
        values = dict(name="", category="", amount="", period="month", first_date=g.today.isoformat())
        errors = {}
        if request.method == "POST":
            values = {key: request.form.get(key, "").strip() for key in values}
            for key, limit, label in (("name", 100, "название"), ("category", 60, "категорию")):
                if not 1 <= len(values[key]) <= limit:
                    errors[key] = f"Укажите {label} (от 1 до {limit} символов)."
            try:
                amount = parse_price(values["amount"])
            except ValueError:
                errors["amount"] = "Введите сумму больше нуля с точностью до двух знаков (до 999 999 999,99 ₽)."
            if values["period"] not in PERIODS:
                errors["period"] = "Выберите месяц или год."
            try:
                first = parse_date(values["first_date"])
            except ValueError:
                errors["first_date"] = "Укажите действительную дату первого списания."
            if not errors:
                db = database()
                with transaction(db):
                    db.execute("""
                        INSERT INTO subscriptions (name, category, amount, period, first_date)
                        VALUES (?, ?, ?, ?, ?)
                    """, (values["name"], values["category"], amount, values["period"], first.isoformat()))
                    generate_schedule(db, g.today)
                flash("Подписка добавлена. График платежей рассчитан.", "success")
                return redirect(url_for("subscriptions"), code=303)
        return render_template("subscription_form.html", values=values, errors=errors), 422 if errors else 200

    @app.route("/subscriptions/<int:subscription_id>/price", methods=["GET", "POST"])
    def edit_price(subscription_id):
        db = database()
        row = db.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
        if row is None:
            abort(404)
        value = f"{Decimal(row['amount']) / 100:.2f}"
        error = None
        if request.method == "POST":
            value = request.form.get("amount", "")
            try:
                amount = parse_price(value)
            except ValueError:
                error = "Введите сумму больше нуля с точностью до двух знаков (до 999 999 999,99 ₽)."
            else:
                with transaction(db):
                    generate_schedule(db, g.today)
                    db.execute("UPDATE subscriptions SET amount = ? WHERE id = ?", (amount, subscription_id))
                    db.execute("""
                        UPDATE payments SET amount = ? WHERE subscription_id = ?
                        AND status = 'pending' AND planned_date > ?
                    """, (amount, subscription_id, g.today.isoformat()))
                flash("Цена обновлена для будущих ожидаемых платежей.", "success")
                return redirect(url_for("subscriptions"), code=303)
        return render_template("price.html", subscription=row, amount=value, error=error), 422 if error else 200

    @app.post("/subscriptions/<int:subscription_id>/pause")
    def pause(subscription_id):
        db = database()
        with transaction(db):
            if db.execute("SELECT id FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone() is None:
                abort(404)
            generate_schedule(db, g.today)
            db.execute("UPDATE subscriptions SET active = 0 WHERE id = ?", (subscription_id,))
            db.execute("""
                DELETE FROM payments WHERE subscription_id = ? AND status = 'pending' AND planned_date > ?
            """, (subscription_id, g.today.isoformat()))
        flash("Подписка приостановлена. Будущие ожидаемые платежи убраны.", "success")
        return redirect(url_for("subscriptions"), code=303)

    @app.get("/calendar")
    def calendar():
        db = database()
        today = g.today.isoformat()
        with transaction(db):
            generate_schedule(db, g.today)
            rows = db.execute(PAYMENTS + " ORDER BY p.planned_date, p.id").fetchall()
        return render_template(
            "calendar.html", overdue=[row for row in rows if row["status"] == "pending" and row["planned_date"] < today],
            upcoming=[row for row in rows if row["planned_date"] >= today],
            history=[row for row in reversed(rows) if row["planned_date"] < today and row["status"] != "pending"],
        )

    @app.route("/payments/<int:payment_id>/<any(pay,skip):action>", methods=["GET", "POST"])
    def payment(payment_id, action):
        db = database()
        row = db.execute(PAYMENTS + " WHERE p.id = ?", (payment_id,)).fetchone()
        if row is None:
            abort(404)
        if row["status"] != "pending":
            flash("Этот платёж уже обработан.", "notice")
            return redirect(url_for("calendar"), code=303)
        actual = g.today.isoformat()
        error = None
        if request.method == "POST":
            if action == "pay":
                actual = request.form.get("actual_date", "")
                try:
                    if parse_date(actual) > g.today:
                        raise ValueError
                except ValueError:
                    error = "Укажите действительную дату оплаты не позднее сегодняшней."
            if not error:
                with transaction(db):
                    changed = db.execute("""
                        UPDATE payments SET status = ?, actual_date = ? WHERE id = ? AND status = 'pending'
                    """, ("paid" if action == "pay" else "skipped", actual if action == "pay" else None, payment_id))
                if not changed.rowcount:
                    flash("Этот платёж уже обработан.", "notice")
                else:
                    flash("Оплата отмечена." if action == "pay" else "Платёж отмечен как пропущенный.", "success")
                return redirect(url_for("calendar"), code=303)
        return render_template("payment.html", payment=row, action=action, actual=actual, error=error), 422 if error else 200

    @app.get("/expenses")
    def expenses():
        db = database()
        summary = expense_summary(db, date.min, g.today)
        current = g.today.replace(day=1)
        recent = [shift_month(current, offset) for offset in range(-5, 1)]
        chart = [(MONTHS[month.month - 1][:3], *summary.get(month.isoformat()[:7], (0, 0))) for month in recent]
        peak = max(total for _, total, _ in chart)
        bars = [(label, total, count, round(100 * total / peak) if peak else 0) for label, total, count in chart]
        history = [
            (month_label(date.fromisoformat(key + "-01")), total, count)
            for key, (total, count) in sorted(summary.items(), reverse=True)
        ]
        return render_template(
            "expenses.html", chart=bars, history=history, total=sum(total for total, _ in summary.values()),
            current_total=chart[-1][1], current_month=month_label(current),
            chart_range=f"{month_label(recent[0])} — {month_label(current)}",
        )

    @app.cli.command("seed-demo")
    def seed_command():
        count = seed_demo(database(), app.config["TODAY"]())
        click.echo(f"Добавлено учебных подписок: {count}." if count else "Учебные подписки уже загружены.")

    return app
