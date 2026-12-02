import os
import sqlite3
from flask import Flask, g

app = Flask(__name__)
DATABASE = os.path.join(os.path.dirname(__file__), "app.db")
SCHEMA = os.path.join(os.path.dirname(__file__), "schema.sql")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON;")
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    with sqlite3.connect(DATABASE) as conn:
        with open(SCHEMA, "r", encoding="utf-8") as f:
            conn.executescript(f.read())


@app.route("/")
def index():
    db = get_db()
    version = db.execute("SELECT sqlite_version() AS v").fetchone()["v"]
    tables = [
        row["name"]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    ]
    return (
        f"<h1>Flask + SQLite is running!</h1>"
        f"<p>SQLite version: {version}</p>"
        f"<p>Tables in app.db: {', '.join(tables) if tables else '(none)'}</p>"
    )


if __name__ == "__main__":
    if not os.path.exists(DATABASE):
        init_db()
    app.run(debug=True)
