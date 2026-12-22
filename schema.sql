CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 100),
    category TEXT NOT NULL CHECK (length(trim(category)) BETWEEN 1 AND 60),
    amount INTEGER NOT NULL CHECK (amount BETWEEN 1 AND 99999999999),
    period TEXT NOT NULL CHECK (period IN ('month', 'year')),
    first_date TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    demo_key TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id INTEGER NOT NULL REFERENCES subscriptions(id),
    planned_date TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount BETWEEN 1 AND 99999999999),
    actual_date TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'paid', 'skipped')),
    CHECK ((status = 'paid' AND actual_date IS NOT NULL)
           OR (status <> 'paid' AND actual_date IS NULL)),
    UNIQUE (subscription_id, planned_date)
);

CREATE INDEX IF NOT EXISTS payments_schedule ON payments (status, planned_date);
CREATE INDEX IF NOT EXISTS payments_actual ON payments (status, actual_date);
