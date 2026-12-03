from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

import requests

STORE_BASE_URL = "https://store.steampowered.com/api"
API_KEY = os.getenv("STEAM_API_KEY")
BASE_URL = "https://api.steampowered.com"
DB_PATH = Path(__file__).with_name("steam_library.db")

# Store endpoint allows roughly 200 requests per 5 minutes (one every 1.5 s)
STORE_DELAY_SECONDS = 1.5

# Reuses connections instead of opening a new one for every request
session = requests.Session()

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    steam_id        BIGINT      NOT NULL,
    username        VARCHAR,
    steam_api_key   VARCHAR,
    avatar          VARCHAR,
    PRIMARY KEY (steam_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS game (
    app_id          INTEGER     NOT NULL,
    title           VARCHAR,
    developer       VARCHAR,
    publisher       VARCHAR,
    release_date    TIMESTAMP,
    image_icon      VARCHAR,
    app_type        VARCHAR,
    tags            VARCHAR     NOT NULL,
    PRIMARY KEY (app_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS user_library (
    steam_id        BIGINT      NOT NULL,
    app_id          INTEGER     NOT NULL,
    playtime        INTEGER,
    playtime_2weeks INTEGER,
    comp_percent    FLOAT,
    last_played     TIMESTAMP,
    PRIMARY KEY (steam_id, app_id),
    FOREIGN KEY (steam_id) REFERENCES users (steam_id) ON DELETE CASCADE,
    FOREIGN KEY (app_id)   REFERENCES game (app_id) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS achievement (
    achievement_id      VARCHAR     NOT NULL,
    app_id              INTEGER     NOT NULL,
    name                VARCHAR,
    description         VARCHAR,
    steam_api           VARCHAR,
    global_comp_percent FLOAT,
    image_icon          VARCHAR,
    PRIMARY KEY (app_id, achievement_id),
    FOREIGN KEY (app_id) REFERENCES game (app_id) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS user_achievements (
    steam_id        BIGINT      NOT NULL,
    app_id          INTEGER     NOT NULL,
    achievement_id  VARCHAR     NOT NULL,
    unlocked        BOOLEAN     CHECK (unlocked IN (0, 1)),
    unlock_time     TIMESTAMP,
    PRIMARY KEY (steam_id, app_id, achievement_id),
    FOREIGN KEY (steam_id, app_id) REFERENCES user_library (steam_id, app_id) ON DELETE CASCADE,
    FOREIGN KEY (app_id, achievement_id) REFERENCES achievement (app_id, achievement_id) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_user_library_app_id ON user_library (app_id);
CREATE INDEX IF NOT EXISTS idx_user_achievements_achievement
    ON user_achievements (app_id, achievement_id);
"""


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(SCHEMA_SQL)
    return conn


def to_iso(timestamp: int | None) -> str | None:
    if not timestamp:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


# ---------------------------------------------------------------- API calls

def fetch_player(steam_id: int) -> dict | None:
    resp = session.get(
        f"{BASE_URL}/ISteamUser/GetPlayerSummaries/v2/",
        params={"key": API_KEY, "steamids": str(steam_id)},
        timeout=10,
    )
    resp.raise_for_status()
    players = resp.json().get("response", {}).get("players", [])
    return players[0] if players else None


def fetch_owned_games(steam_id: int) -> list[dict]:
    resp = session.get(
        f"{BASE_URL}/IPlayerService/GetOwnedGames/v1/",
        params={
            "key": API_KEY,
            "steamid": str(steam_id),
            "include_appinfo": 1,
            "include_played_free_games": 1,
        },
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json().get("response", {}).get("games", [])


def fetch_game_schema_achievements(app_id: int) -> list[dict]:
    resp = session.get(
        f"{BASE_URL}/ISteamUserStats/GetSchemaForGame/v2/",
        params={"key": API_KEY, "appid": int(app_id)},
        timeout=10,
    )
    if resp.status_code in (400, 403, 404):
        return []
    resp.raise_for_status()
    return (
        resp.json()
        .get("game", {})
        .get("availableGameStats", {})
        .get("achievements", [])
    )


def fetch_player_achievements(steam_id: int, app_id: int) -> list[dict]:
    resp = session.get(
        f"{BASE_URL}/ISteamUserStats/GetPlayerAchievements/v1/",
        params={"key": API_KEY, "steamid": str(steam_id), "appid": int(app_id)},
        timeout=10,
    )
    # 500 = server error, 502 = bad gateway: problems on the server side
    if resp.status_code in (400, 403, 404, 500, 502):
        return []
    resp.raise_for_status()
    playerstats = resp.json().get("playerstats", {})
    if playerstats.get("success") is False:
        return []
    return playerstats.get("achievements", [])


def fetch_store_app_details(app_id: int, country_code: str = "us", language: str = "english") -> dict | None:
    app_id = int(app_id)
    time.sleep(STORE_DELAY_SECONDS)
    try:
        resp = session.get(
            f"{STORE_BASE_URL}/appdetails",
            params={"appids": app_id, "cc": country_code, "l": language},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        payload = (resp.json() or {}).get(str(app_id), {})
    except (requests.RequestException, ValueError):
        return None
    return payload.get("data") if payload.get("success") else None


def fetch_popular_user_tags(app_id: int, limit: int = 10) -> list[str]:
    """Return popular user-defined tags for an app_id from SteamSpy."""
    try:
        resp = session.get(
            "https://steamspy.com/api.php",
            params={"request": "appdetails", "appid": int(app_id)},
            timeout=10,
        )
        resp.raise_for_status()
        tags_data = resp.json().get("tags", {})
    except (requests.RequestException, ValueError):
        return []

    if not isinstance(tags_data, dict):
        return []
    return list(tags_data.keys())[:limit]


# ---------------------------------------------------------------- syncing

def sync_user_game(conn: sqlite3.Connection, steam_id: int, player: dict, game_info: dict,
                   refresh: bool = False) -> None:
    steam_id = int(steam_id)
    app_id = int(game_info["appid"])

    # Game info rarely changes, so only fetch it if we don't have it yet
    cached = not refresh and conn.execute(
        "SELECT 1 FROM game WHERE app_id = ? AND developer IS NOT NULL AND tags != '[]'",
        (app_id,),
    ).fetchone()

    store_info = None if cached else fetch_store_app_details(app_id)
    tags_list = [] if cached else fetch_popular_user_tags(app_id)
    schema_achs = [] if cached else fetch_game_schema_achievements(app_id)
    player_achs = fetch_player_achievements(steam_id, app_id)

    developers = publishers = release_date = app_type = None
    if store_info:
        developers = ", ".join(store_info.get("developers", [])) or None
        publishers = ", ".join(store_info.get("publishers", [])) or None
        release_date = store_info.get("release_date", {}).get("date")
        app_type = store_info.get("type")

    comp_percent = None
    if player_achs:
        unlocked = sum(1 for a in player_achs if a.get("achieved") == 1)
        comp_percent = round(unlocked / len(player_achs) * 100, 2)

    with conn:
        # 1. users (the API key is deliberately not stored)
        conn.execute(
            """
            INSERT INTO users (steam_id, username, steam_api_key, avatar)
            VALUES (?, ?, NULL, ?)
            ON CONFLICT(steam_id) DO UPDATE SET
                username      = COALESCE(excluded.username, users.username),
                steam_api_key = NULL,
                avatar        = COALESCE(excluded.avatar, users.avatar)
            """,
            (steam_id, player.get("personaname"), player.get("avatarfull")),
        )

        # 2. game (NULLs and empty tags never overwrite stored values)
        conn.execute(
            """
            INSERT INTO game (
                app_id, title, developer, publisher, release_date,
                image_icon, app_type, tags
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(app_id) DO UPDATE SET
                title        = COALESCE(excluded.title, game.title),
                developer    = COALESCE(excluded.developer, game.developer),
                publisher    = COALESCE(excluded.publisher, game.publisher),
                release_date = COALESCE(excluded.release_date, game.release_date),
                image_icon   = COALESCE(excluded.image_icon, game.image_icon),
                app_type     = COALESCE(excluded.app_type, game.app_type),
                tags         = CASE
                                   WHEN excluded.tags != '[]' THEN excluded.tags
                                   ELSE game.tags
                               END
            """,
            (
                app_id,
                game_info.get("name", f"AppID {app_id}"),
                developers,
                publishers,
                release_date,
                game_info.get("img_icon_url"),
                app_type,
                json.dumps(tags_list),
            ),
        )

        # 3. user_library (a failed achievement fetch keeps the old percentage)
        conn.execute(
            """
            INSERT INTO user_library (
                steam_id, app_id, playtime, playtime_2weeks, comp_percent, last_played
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(steam_id, app_id) DO UPDATE SET
                playtime        = excluded.playtime,
                playtime_2weeks = excluded.playtime_2weeks,
                comp_percent    = COALESCE(excluded.comp_percent, user_library.comp_percent),
                last_played     = excluded.last_played
            """,
            (
                steam_id,
                app_id,
                game_info.get("playtime_forever", 0),
                game_info.get("playtime_2weeks", 0),
                comp_percent,
                to_iso(game_info.get("rtime_last_played")),
            ),
        )

        # 4. achievement (must exist before user_achievements due to FK)
        conn.executemany(
            """
            INSERT INTO achievement (
                achievement_id, app_id, name, description, steam_api, image_icon
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(app_id, achievement_id) DO UPDATE SET
                name        = excluded.name,
                description = excluded.description,
                image_icon  = excluded.image_icon
            """,
            [
                (a["name"], app_id, a.get("displayName"), a.get("description"),
                 a["name"], a.get("icon"))
                for a in schema_achs if a.get("name")
            ],
        )

        # Add placeholders for any achievement we haven't seen in a schema
        conn.executemany(
            "INSERT OR IGNORE INTO achievement (achievement_id, app_id, name) VALUES (?, ?, ?)",
            [
                (a["apiname"], app_id, a.get("name") or a["apiname"])
                for a in player_achs if a.get("apiname")
            ],
        )

        # 5. user_achievements
        conn.executemany(
            """
            INSERT INTO user_achievements (
                steam_id, app_id, achievement_id, unlocked, unlock_time
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(steam_id, app_id, achievement_id) DO UPDATE SET
                unlocked    = excluded.unlocked,
                unlock_time = excluded.unlock_time
            """,
            [
                (steam_id, app_id, a["apiname"], 1 if a.get("achieved") == 1 else 0,
                 to_iso(a.get("unlocktime")))
                for a in player_achs if a.get("apiname")
            ],
        )


def print_row(conn: sqlite3.Connection, steam_id: int, app_id: int) -> None:
    row = conn.execute(
        """
        SELECT g.title, ul.playtime, ul.playtime_2weeks, ul.comp_percent, ul.last_played
        FROM user_library ul
        JOIN game g ON g.app_id = ul.app_id
        WHERE ul.steam_id = ? AND ul.app_id = ?
        """,
        (steam_id, app_id),
    ).fetchone()
    print("Stored row:", row)


def populateDatabaseForPlayer(playerID: int, force: bool = False) -> None:
    """Sync a player's library. force=True re-fetches everything, including cached game info."""
    if not API_KEY:
        raise RuntimeError("Set STEAM_API_KEY first.")

    conn = get_connection()
    try:
        player = fetch_player(playerID) or {}
        games = fetch_owned_games(playerID)
        if not games:
            print("No games returned (is the profile private?). Database left unchanged.")
            return

        stored = {
            app_id: (playtime, last_played)
            for app_id, playtime, last_played in conn.execute(
                "SELECT app_id, playtime, last_played FROM user_library WHERE steam_id = ?",
                (playerID,),
            )
        }

        # Drop games that are no longer in the library
        owned_ids = {g["appid"] for g in games}
        with conn:
            conn.executemany(
                "DELETE FROM user_library WHERE steam_id = ? AND app_id = ?",
                [(playerID, app_id) for app_id in stored.keys() - owned_ids],
            )

        skipped = 0
        for game in games:
            app_id = game["appid"]
            current = (game.get("playtime_forever", 0), to_iso(game.get("rtime_last_played")))

            if not force and stored.get(app_id) == current:
                with conn:  # this value changes even when you don't play
                    conn.execute(
                        "UPDATE user_library SET playtime_2weeks = ? WHERE steam_id = ? AND app_id = ?",
                        (game.get("playtime_2weeks", 0), playerID, app_id),
                    )
                skipped += 1
                continue

            try:
                sync_user_game(conn, playerID, player, game, refresh=force)
                print_row(conn, playerID, app_id)
            except requests.RequestException as e:
                # Only the error type: the full message can contain your API key
                print(f"error with appid {app_id}: {type(e).__name__}")

        print(f"Done. {skipped} unchanged games skipped.")
    finally:
        conn.close()


def checkOneGame(playerID: int, gameID: int) -> None:
    if not API_KEY:
        raise RuntimeError("Set STEAM_API_KEY first.")

    conn = get_connection()
    try:
        game = next((g for g in fetch_owned_games(playerID) if g["appid"] == int(gameID)), None)
        if not game:
            print(f"AppID {gameID} not found in owned games for {playerID}.")
            return
        sync_user_game(conn, playerID, fetch_player(playerID) or {}, game)
        print_row(conn, playerID, gameID)
    except requests.RequestException as e:
        print(f"error with appid {gameID}: {type(e).__name__}")
    finally:
        conn.close()


if __name__ == "__main__":
    populateDatabaseForPlayer(76561198874317233)