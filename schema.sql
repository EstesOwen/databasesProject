PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS games (
    app_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL
);
