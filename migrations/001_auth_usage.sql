-- PostgreSQL 16. Run with psql -X -v ON_ERROR_STOP=1 --single-transaction.
-- Plan limits are supplied separately. Reapplying this file never resets them.
CREATE TABLE IF NOT EXISTS plans (
    id                 text PRIMARY KEY CHECK (id IN ('free', 'pro')),
    display_name       text NOT NULL CHECK (btrim(display_name) <> ''),
    rate_limit_rpm     integer NOT NULL CHECK (rate_limit_rpm > 0),
    daily_char_quota   bigint CHECK (daily_char_quota >= 0),
    monthly_char_quota bigint CHECK (monthly_char_quota >= 0),
    allow_clone        boolean NOT NULL,
    max_batch_chars    integer NOT NULL CHECK (max_batch_chars > 0)
);

CREATE TABLE IF NOT EXISTS api_keys (
    key_hash   text PRIMARY KEY CHECK (key_hash ~ '^[0-9a-f]{64}$'),
    client_id  varchar(128) NOT NULL UNIQUE
               CHECK (client_id = btrim(client_id) AND client_id NOT IN ('', 'legacy')
                      AND octet_length(client_id) = char_length(client_id)),
    project    text NOT NULL DEFAULT 'default',
    plan_id    text NOT NULL DEFAULT 'free' REFERENCES plans(id),
    status     text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    scopes     jsonb NOT NULL
               CHECK (jsonb_typeof(scopes) = 'array'
                      AND scopes <@ '["tts","batch","voices:clone"]'::jsonb),
    created_at timestamptz NOT NULL DEFAULT now(),
    rotated_at timestamptz
);

-- Keep history across rotations, including unauthenticated requests and legacy keys.
CREATE TABLE IF NOT EXISTS usage_events (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    client_id   varchar(128) NOT NULL,
    endpoint    text NOT NULL,
    status_code smallint NOT NULL CHECK (status_code BETWEEN 100 AND 599),
    latency_ms  double precision NOT NULL CHECK (latency_ms >= 0),
    text_chars  integer NOT NULL DEFAULT 0 CHECK (text_chars >= 0),
    voice       text,
    lang        text,
    request_id  text,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS usage_events_client_time
    ON usage_events (client_id, created_at DESC);
CREATE INDEX IF NOT EXISTS usage_events_time ON usage_events (created_at);
