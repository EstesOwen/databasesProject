from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import requests
import json

STORE_BASE_URL = "https://store.steampowered.com/api"
API_KEY = os.getenv("STEAM_API_KEY")
BASE_URL = "https://api.steampowered.com"
DB_PATH = Path(__file__).with_name("steam_library.db")


#if os.path.exists(DB_PATH):
#    os.remove(DB_PATH)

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


def fetch_player(steam_id: int) -> dict | None:
    resp = requests.get(
        f"{BASE_URL}/ISteamUser/GetPlayerSummaries/v2/",
        params={"key": API_KEY, "steamids": str(steam_id)},
        timeout=10,
    )
    resp.raise_for_status()
    players = resp.json().get("response", {}).get("players", [])
    return players[0] if players else None


def fetch_owned_game(steam_id: int, app_id: int) -> dict | None:
    resp = requests.get(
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
    games = resp.json().get("response", {}).get("games", [])
    return next((g for g in games if int(g.get("appid", -1)) == int(app_id)), None)

def fetch_game_schema_achievements(app_id: int) -> list[dict]:
    resp = requests.get(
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
    resp = requests.get(
        f"{BASE_URL}/ISteamUserStats/GetPlayerAchievements/v1/",
        params={"key": API_KEY, "steamid": str(steam_id), "appid": int(app_id)},
        timeout=10,
    )
    if resp.status_code in (400, 403, 404, 500, 502): # idek what a 500 or a 502 error is
        return []
    resp.raise_for_status()
    playerstats = resp.json().get("playerstats", {})
    if playerstats.get("success") is False:
        return []
    return playerstats.get("achievements", [])


def sync_user_game(conn: sqlite3.Connection, steam_id: int, app_id: int) -> None:
    steam_id = int(steam_id)
    app_id = int(app_id)

    player = fetch_player(steam_id) or {}
    game_info = fetch_owned_game(steam_id, app_id)
    game_store_info = fetch_store_app_details(app_id)
    if not game_info:
        print(f"AppID {app_id} not found in owned games for {steam_id}.")
        return

    developers = None
    publishers = None
    release_date = None
    app_type = None

    if game_store_info:
        developers = ", ".join(game_store_info.get("developers", [])) or None
        publishers = ", ".join(game_store_info.get("publishers", [])) or None
        release_date = game_store_info.get("release_date", {}).get("date")
        app_type = game_store_info.get("type")

    tags_list = fetch_popular_user_tags(app_id)
    tags_json = json.dumps(tags_list)  # e.g. '["Action", "Single-player"]' or '[]'

    schema_achs = fetch_game_schema_achievements(app_id)
    player_achs = fetch_player_achievements(steam_id, app_id)

    # Calculate completion percentage from player achievements if available
    if player_achs:
        unlocked_count = sum(1 for a in player_achs if a.get("achieved") == 1)
        comp_percent = round((unlocked_count / len(player_achs)) * 100, 2)
    else:
        comp_percent = None

    last_played_ts = game_info.get("rtime_last_played", 0)
    last_played_iso = (
        datetime.fromtimestamp(last_played_ts, tz=timezone.utc).isoformat()
        if last_played_ts
        else None
    )

    with conn:
        # 1. users
        conn.execute(
            """
            INSERT INTO users (steam_id, username, steam_api_key, avatar)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(steam_id) DO UPDATE SET
                username = COALESCE(excluded.username, users.username),
                avatar   = COALESCE(excluded.avatar, users.avatar)
            """,
            (
                steam_id,
                player.get("personaname"),
                API_KEY,
                player.get("avatarfull"),
            ),
        )

        # 2. game (tags is NOT NULL in your schema, so default to "[]" when unknown)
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
                app_type or "game",
                tags_json,
            ),
        )

        # 3. user_library
        conn.execute(
            """
            INSERT INTO user_library (
                steam_id, app_id, playtime, playtime_2weeks, comp_percent, last_played
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(steam_id, app_id) DO UPDATE SET
                playtime        = excluded.playtime,
                playtime_2weeks = excluded.playtime_2weeks,
                comp_percent    = excluded.comp_percent,
                last_played     = excluded.last_played
            """,
            (
                steam_id,
                app_id,
                game_info.get("playtime_forever", 0),
                game_info.get("playtime_2weeks", 0),
                comp_percent,
                last_played_iso,
            ),
        )

        # 4. achievement (must exist before user_achievements due to FK)
        for ach in schema_achs:
            ach_id = ach.get("name")  # Internal API identifier in GetSchemaForGame
            if not ach_id:
                continue
            conn.execute(
                """
                INSERT INTO achievement (
                    achievement_id, app_id, name, description,
                    steam_api, global_comp_percent, image_icon
                )
                VALUES (?, ?, ?, ?, ?, NULL, ?)
                ON CONFLICT(app_id, achievement_id) DO UPDATE SET
                    name        = excluded.name,
                    description = excluded.description,
                    image_icon  = excluded.image_icon
                """,
                (
                    ach_id,
                    app_id,
                    ach.get("displayName"),
                    ach.get("description"),
                    ach_id,
                    ach.get("icon"),
                ),
            )

        # 5. user_achievements
        schema_ids = {ach.get("name") for ach in schema_achs if ach.get("name")}
        for pach in player_achs:
            ach_id = pach.get("apiname")
            # Ensure referenced achievement row exists even if omitted from schema
            if ach_id and ach_id not in schema_ids:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO achievement (achievement_id, app_id, name)
                    VALUES (?, ?, ?)
                    """,
                    (ach_id, app_id, pach.get("name") or ach_id),
                )

            if ach_id:
                unlock_ts = pach.get("unlocktime", 0)
                unlock_iso = (
                    datetime.fromtimestamp(unlock_ts, tz=timezone.utc).isoformat()
                    if unlock_ts
                    else None
                )
                conn.execute(
                    """
                    INSERT INTO user_achievements (
                        steam_id, app_id, achievement_id, unlocked, unlock_time
                    )
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(steam_id, app_id, achievement_id) DO UPDATE SET
                        unlocked    = excluded.unlocked,
                        unlock_time = excluded.unlock_time
                    """,
                    (
                        steam_id,
                        app_id,
                        ach_id,
                        1 if pach.get("achieved") == 1 else 0,
                        unlock_iso,
                    ),
                )

def playersGames(steam_id):
    resp = requests.get(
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
    games = resp.json()["response"]["games"]
    gameIDs = []
    gameNames = []
    for game in games:
        gameNames.append(game["name"])
        gameIDs.append(game["appid"])
    return gameIDs, gameNames

def clear_db(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute(
            """
            DELETE FROM users;
            """
        )
        conn.execute(
            """
            DELETE FROM game;
            """
        )
        conn.execute(
            """
            DELETE FROM user_library;
            """
        )
        conn.execute(
            """
            DELETE FROM achievement;
            """
        )
        conn.execute(
            """
            DELETE FROM user_achievements;
            """
        )
        
def populateDatabaseForPlayer(playerID):
    if not API_KEY:
        raise RuntimeError("Set STEAM_API_KEY first.")
    conn = get_connection()
    #clear_db(conn) # comment this out

    IDrows = conn.execute(
            """
            SELECT app_id
            FROM game
            """
        ).fetchall()
    cachedGames = []
    for row in IDrows:
        cachedGames.append(row[0])

    playerGameIDs, _ = playersGames(playerID)
    for gameID in playerGameIDs:
        try:
            sync_user_game(conn, steam_id=playerID, app_id=gameID)
            row = conn.execute(
                """
                SELECT g.title, ul.playtime, ul.playtime_2weeks, ul.comp_percent, ul.last_played
                FROM user_library ul
                JOIN game g ON g.app_id = ul.app_id
                WHERE ul.steam_id = ? AND ul.app_id = ?
                """,
                (playerID, gameID),
            ).fetchone()
            print("Stored row:", row)
        except requests.RequestException as e:
            print(f"error with appid {gameID}\nError: {type(e).__name__}")
    conn.close()
    return bool(playerGameIDs)  # True if there were games to sync

def checkOneGame(playerID, gameID):
    if not API_KEY:
        raise RuntimeError("Set STEAM_API_KEY first.")
    
    conn = get_connection()
    try:
        sync_user_game(conn, steam_id=playerID, app_id=gameID)
        row = conn.execute(
            """
            SELECT g.title, ul.playtime, ul.playtime_2weeks, ul.comp_percent, ul.last_played
            FROM user_library ul
            JOIN game g ON g.app_id = ul.app_id
            WHERE ul.steam_id = ? AND ul.app_id = ?
            """,
            (playerID, gameID),
        ).fetchone()
        print("Stored row:", row)
    except requests.RequestException as e:
        print(f"error with appid {gameID}\nError: {e}")
    conn.close()

def fetch_store_app_details(app_id: int, country_code: str = "us", language: str = "english") -> dict | None:
    app_id = int(app_id)
    try:
        resp = requests.get(
            f"{STORE_BASE_URL}/appdetails",
            params={"appids": app_id, "cc": country_code, "l": language},
            timeout=10,
        )
    except Exception:
        return None
    payload = resp.json().get(str(app_id), {})
    if not payload.get("success"):
        return None
    return payload.get("data")

def fetch_popular_user_tags(app_id: int, limit: int = 10) -> list[str]:
    """Return popular user-defined tags for an app_id from SteamSpy."""
    try:
        resp = requests.get(
            "https://steamspy.com/api.php",
            params={"request": "appdetails", "appid": int(app_id)},
            timeout=10,
        )
        resp.raise_for_status()
        tags_data = resp.json().get("tags", {})
    except requests.RequestException:
        return []

    if not isinstance(tags_data, dict):
        return []

    # SteamSpy returns tags ordered by popularity; keep up to `limit` tags
    return list(tags_data.keys())[:limit]

def removeUserGame(steamID, appID):
    conn = get_connection()
    try:
        with conn:
            conn.execute(
                """
                DELETE FROM user_library
                WHERE steam_id = ? AND app_id = ?
                """,
                (int(steamID), int(appID)),
            )
    finally:
        conn.close()

def markAchievementCompleted(steamID, appID, achievementID):
    conn = get_connection()
    try:
        with conn:
            conn.execute(
                """
                UPDATE user_achievements
                SET unlocked = 1,
                    unlock_time = ?
                WHERE steam_id = ? AND app_id = ? AND achievement_id = ?
                """,
                (
                    datetime.now(timezone.utc).isoformat(),
                    int(steamID),
                    int(appID),
                    str(achievementID),
                ),
            )
    finally:
        conn.close()

if __name__ == "__main__":
    # 76561199484614946
    # 76561199073816440
    #populateDatabaseForPlayer(76561198874317233)
    conn = get_connection()
    try:
        with conn:
            clear_db(conn)
    finally:
        conn.close()
    populateDatabaseForPlayer(76561199073816440)
    markAchievementCompleted(76561199073816440, 400, "PORTAL_BEAT_GAME")