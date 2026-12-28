-- Bản thử ngày 1, chỉ dùng trên PostgreSQL thử nghiệm với một phiên mới.
-- Dùng bảng tạm để xem cấu trúc và dữ liệu mẫu. ROLLBACK ở cuối tệp.
BEGIN;

CREATE TEMP TABLE plans (
    id                  text PRIMARY KEY CHECK (id IN ('free', 'pro')),
    display_name        text NOT NULL,
    rate_limit_rpm      integer NOT NULL CHECK (rate_limit_rpm > 0),
    daily_char_quota    bigint CHECK (daily_char_quota >= 0),
    monthly_char_quota  bigint CHECK (monthly_char_quota >= 0),
    allow_clone         boolean NOT NULL,
    max_batch_chars     integer NOT NULL CHECK (max_batch_chars > 0)
);

-- Các con số chỉ phục vụ thảo luận. NULL là không giới hạn, 0 là hết hạn mức.
INSERT INTO plans (id, display_name, rate_limit_rpm, daily_char_quota,
                   monthly_char_quota, allow_clone, max_batch_chars)
VALUES ('free', 'Free',  5,   1000,   10000, false,  1000),
       ('pro',  'Pro',  60, 100000, 1000000, true,  50000);

CREATE TEMP TABLE api_keys (
    key_hash    text PRIMARY KEY CHECK (key_hash ~ '^[0-9a-f]{64}$'),
    client_id   varchar(128) UNIQUE NOT NULL
                CHECK (client_id = btrim(client_id) AND client_id NOT IN ('', 'legacy')
                       AND octet_length(client_id) = char_length(client_id)),
    project     text NOT NULL DEFAULT 'default',
    plan_id     text NOT NULL DEFAULT 'free' REFERENCES plans(id),
    status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    scopes      jsonb NOT NULL
                CHECK (jsonb_typeof(scopes) = 'array'
                       AND scopes <@ '["tts","batch","voices:clone"]'::jsonb),
    created_at  timestamptz NOT NULL DEFAULT now(),
    rotated_at  timestamptz
);

-- Các lượt 401 và khóa môi trường có thể không có hàng tương ứng trong api_keys.
CREATE TEMP TABLE usage_events (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    client_id    varchar(128) NOT NULL,
    endpoint     text NOT NULL,
    status_code  smallint NOT NULL CHECK (status_code BETWEEN 100 AND 599),
    latency_ms   double precision NOT NULL CHECK (latency_ms >= 0),
    text_chars   integer NOT NULL DEFAULT 0 CHECK (text_chars >= 0),
    voice        text,
    lang         text,
    request_id   text,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX usage_events_client_time ON usage_events (client_id, created_at DESC);

-- Đề xuất để TTS-3 rà soát. Giữ mã job dạng uuid4().hex của app/batch.py.
CREATE TEMP TABLE batch_jobs (
    id             text PRIMARY KEY CHECK (id ~ '^[0-9a-f]{32}$'),
    client_id      varchar(128) NOT NULL,
    state          text NOT NULL DEFAULT 'queued'
                   CHECK (state IN ('queued','running','ready','error','cancelled')),
    total          integer NOT NULL CHECK (total > 0),
    completed      integer NOT NULL DEFAULT 0 CHECK (completed BETWEEN 0 AND total),
    overflow_cues  integer NOT NULL DEFAULT 0 CHECK (overflow_cues BETWEEN 0 AND total),
    audio_format   text NOT NULL CHECK (audio_format IN ('wav','mp3','ogg')),
    object_key     text,
    error          text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz,
    CHECK (state <> 'ready' OR (completed = total AND object_key IS NOT NULL))
);

-- Dữ liệu minh họa chỉ dùng mã băm giả.
INSERT INTO api_keys (key_hash, client_id, project, scopes)
VALUES (repeat('a',64), 'demo-01', 'nhom2', '["tts","batch"]');
INSERT INTO usage_events (client_id, endpoint, status_code, latency_ms, text_chars)
VALUES ('demo-01', '/api/speech', 200, 420, 1000),
       ('demo-01', '/api/speech', 429,   2,    0);
INSERT INTO batch_jobs (id, client_id, total, audio_format)
VALUES ('0123456789abcdef0123456789abcdef', 'demo-01', 2, 'mp3');

-- Cùng client, cùng lịch sử. Chuyển gói chỉ thay trần ký tự.
CREATE TEMP VIEW demo_quota AS
SELECT k.client_id, p.id AS plan_id, p.rate_limit_rpm, p.daily_char_quota,
       sum(u.text_chars) AS used_today,
       p.daily_char_quota - sum(u.text_chars) AS remaining_today
FROM api_keys k
JOIN plans p ON p.id = k.plan_id
JOIN usage_events u ON u.client_id = k.client_id
WHERE u.status_code BETWEEN 200 AND 299
  AND (u.created_at AT TIME ZONE 'UTC')::date = (now() AT TIME ZONE 'UTC')::date
GROUP BY k.client_id, p.id, p.rate_limit_rpm, p.daily_char_quota;

SELECT * FROM demo_quota;
UPDATE api_keys SET plan_id = 'pro' WHERE client_id = 'demo-01';
SELECT * FROM demo_quota;

ROLLBACK;
