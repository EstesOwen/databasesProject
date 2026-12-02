PRAGMA foreign_keys = ON;

BEGIN;

CREATE TABLE users (
    steam_id        BIGINT      NOT NULL,
    username        VARCHAR,
    steam_api_key   VARCHAR,
    avatar          VARCHAR,
    PRIMARY KEY (steam_id)
) WITHOUT ROWID;

CREATE TABLE game (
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

CREATE TABLE user_library (
    steam_id        BIGINT      NOT NULL,
    app_id          INTEGER     NOT NULL,
    playtime        INTEGER,
    playtime_2weeks INTEGER,
    comp_percent    FLOAT,
    last_played     TIMESTAMP,
    PRIMARY KEY (steam_id, app_id),
    FOREIGN KEY (steam_id) REFERENCES users (steam_id),
    FOREIGN KEY (app_id)   REFERENCES game (app_id)
) WITHOUT ROWID;

CREATE TABLE dlc (
    dlc_app_id      INTEGER     NOT NULL,
    app_id          INTEGER     NOT NULL,
    dlc_title       VARCHAR,
    PRIMARY KEY (dlc_app_id),
    FOREIGN KEY (dlc_app_id) REFERENCES game (app_id),
    FOREIGN KEY (app_id)     REFERENCES game (app_id)
) WITHOUT ROWID;

CREATE TABLE hltb_game_stats (
    app_id          INTEGER     NOT NULL,
    hltb_api_key    VARCHAR,
    main_story_hrs  FLOAT,
    main_side_hrs   FLOAT,
    comp_hrs        FLOAT,
    PRIMARY KEY (app_id),
    FOREIGN KEY (app_id) REFERENCES game (app_id)
) WITHOUT ROWID;

CREATE TABLE achievement (
    achievement_id      VARCHAR     NOT NULL,
    app_id              INTEGER     NOT NULL,
    name                VARCHAR,
    description         VARCHAR,
    steam_api           VARCHAR,
    global_comp_percent FLOAT,
    image_icon          VARCHAR,
    PRIMARY KEY (achievement_id),
    UNIQUE (app_id, achievement_id),
    FOREIGN KEY (app_id) REFERENCES game (app_id)
) WITHOUT ROWID;

CREATE TABLE user_achievements (
    steam_id        BIGINT      NOT NULL,
    app_id          INTEGER     NOT NULL,
    achievement_id  VARCHAR     NOT NULL,
    unlocked        BOOLEAN     CHECK (unlocked IN (0, 1)),
    unlock_time     TIMESTAMP,
    PRIMARY KEY (steam_id, app_id, achievement_id),
    FOREIGN KEY (steam_id, app_id)
        REFERENCES user_library (steam_id, app_id),
    FOREIGN KEY (app_id, achievement_id)
        REFERENCES achievement (app_id, achievement_id)
) WITHOUT ROWID;

CREATE INDEX idx_user_library_app_id ON user_library (app_id);
CREATE INDEX idx_dlc_app_id ON dlc (app_id);
CREATE INDEX idx_user_achievements_achievement
    ON user_achievements (app_id, achievement_id);

COMMIT;
