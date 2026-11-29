# -*- coding: utf-8 -*-
"""Добавляет недостающие колонки в jobs_pro.db (безопасно запускать многократно)."""
import sqlite3, sys

DB = "jobs_pro.db"
conn = sqlite3.connect(DB)
cur = conn.cursor()
existing = {r[1] for r in cur.execute("PRAGMA table_info(users)").fetchall()}
print("Колонки users сейчас:", sorted(existing) or "(таблицы нет)")

MIGRATIONS = {
    "consents":   "TEXT",
    "free_left":  "INTEGER DEFAULT 1",
    "banned":     "INTEGER DEFAULT 0",
    "created_at": "TEXT",
}
added = []
for col, typedef in MIGRATIONS.items():
    if col not in existing:
        try:
            cur.execute(f"ALTER TABLE users ADD COLUMN {col} {typedef}")
            added.append(col)
        except sqlite3.OperationalError as e:
            print("Пропущено", col, ":", e)
    else:
        print("Уже есть:", col)

conn.commit()
conn.close()
print("Добавлено колонок:", added if added else "ничего - база уже актуальна")
print("Готово! Теперь запускайте: python bot.py")
