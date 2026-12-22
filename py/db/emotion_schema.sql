-- 大肥鱼情绪系统 · 建表
-- 首次由 core/emotion.py 自动执行，也可以手动：sqlite3 db/emotion.db < db/emotion_schema.sql
--
-- 状态按人设分桶：每个人设一行，互不串账。
-- 切到"恋人模式"不会把"主人模式"里被凶出来的生气带过去。

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 当前状态：一个人设一行（persona 是主键）
CREATE TABLE IF NOT EXISTS emotion_state (
    persona        TEXT PRIMARY KEY,

    joy            REAL NOT NULL DEFAULT 0.3 CHECK (joy          >= 0.01 AND joy          <= 0.9),
    sadness        REAL NOT NULL DEFAULT 0.3 CHECK (sadness      >= 0.01 AND sadness      <= 0.9),
    wronged        REAL NOT NULL DEFAULT 0.3 CHECK (wronged      >= 0.01 AND wronged      <= 0.9),
    anger          REAL NOT NULL DEFAULT 0.3 CHECK (anger        >= 0.01 AND anger        <= 0.9),
    irritability   REAL NOT NULL DEFAULT 0.3 CHECK (irritability >= 0.01 AND irritability <= 0.9),
    contentment    REAL NOT NULL DEFAULT 0.3 CHECK (contentment  >= 0.01 AND contentment  <= 0.9),
    melancholy     REAL NOT NULL DEFAULT 0.3 CHECK (melancholy   >= 0.01 AND melancholy   <= 0.9),
    closeness      REAL NOT NULL DEFAULT 0.3 CHECK (closeness    >= 0.01 AND closeness    <= 0.9),

    updated_at     TEXT NOT NULL,          -- 这条状态最后一次写库的时间（ISO8601）
    last_trigger   TEXT,                   -- 上一次命中的 trigger
    last_reason    TEXT,                   -- 上一次为什么变了，人看的
    last_neg_source TEXT,                  -- 最近一次把她惹毛的是谁（情绪定向用）
    last_neg_at    TEXT                    -- 那次是什么时候
);

-- 事件流水：每一次情绪变化留一行，用来回答"她为什么生气"
-- persona 一起记，否则回溯时会把两个角色的账混在一起
CREATE TABLE IF NOT EXISTS emotion_event (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT NOT NULL,
    source_id     TEXT,        -- 谁说的话（平台 + 用户 id）
    event_type    TEXT,        -- mention / reply / name_call / keyword / idle
    trigger       TEXT,        -- 命中的 trigger 名
    matched_text  TEXT,        -- 原来那句话
    deltas        TEXT,        -- JSON，实际落下去的增量
    before_state  TEXT,        -- JSON
    after_state   TEXT,        -- JSON
    dominant      TEXT,        -- 主导情绪通道名
    secondary     TEXT,        -- 次要情绪通道名
    is_normal     INTEGER,     -- 1 = 正常，不注入
    persona       TEXT NOT NULL DEFAULT 'yu'   -- 哪个人设的账
);

CREATE INDEX IF NOT EXISTS idx_event_persona_ts ON emotion_event(persona, ts);
CREATE INDEX IF NOT EXISTS idx_event_ts         ON emotion_event(ts);
CREATE INDEX IF NOT EXISTS idx_event_source_ts  ON emotion_event(source_id, ts);
CREATE INDEX IF NOT EXISTS idx_event_trigger_ts ON emotion_event(trigger, ts);

-- 记仇要记具体的事：谁、为了什么、什么时候、有没有被哄好
CREATE TABLE IF NOT EXISTS emotion_grudge (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  persona    TEXT NOT NULL DEFAULT 'yu',
  target_id  TEXT NOT NULL DEFAULT '',
  reason     TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  soothed    INTEGER NOT NULL DEFAULT 0,
  soothed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_grudge_open ON emotion_grudge(persona, target_id, soothed);
