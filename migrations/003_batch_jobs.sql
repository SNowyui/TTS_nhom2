-- Apply after 001 and 002, with psql -X -v ON_ERROR_STOP=1 --single-transaction.
CREATE TABLE IF NOT EXISTS batch_jobs (
    id                 text PRIMARY KEY CHECK (id ~ '^[0-9a-f]{32}$'),
    client_id          varchar(128) NOT NULL,
    state              text NOT NULL DEFAULT 'queued'
                       CHECK (state IN ('queued', 'running', 'ready', 'error', 'cancelled')),
    total              integer NOT NULL CHECK (total > 0),
    completed          integer NOT NULL DEFAULT 0 CHECK (completed BETWEEN 0 AND total),
    overflow_cues      integer NOT NULL DEFAULT 0 CHECK (overflow_cues BETWEEN 0 AND total),
    audio_format       text NOT NULL CHECK (audio_format IN ('wav', 'mp3', 'ogg')),
    output             text NOT NULL CHECK (output IN ('wav', 'zip')),
    input_object_key   text NOT NULL,
    object_key         text,
    error              text,
    cancel_requested   boolean NOT NULL DEFAULT false,
    dispatch_after     timestamptz NOT NULL DEFAULT (now() + interval '5 seconds'),
    lease_id           text,
    lease_until        timestamptz,
    webhook_url        text,
    webhook_secret     bytea,
    webhook_attempts   integer NOT NULL DEFAULT 0 CHECK (webhook_attempts BETWEEN 0 AND 3),
    webhook_due        timestamptz,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    finished_at        timestamptz,
    CHECK (state <> 'ready' OR (completed = total AND object_key IS NOT NULL)),
    CHECK ((state = 'running') = (lease_id IS NOT NULL AND lease_until IS NOT NULL)),
    CHECK ((state IN ('ready', 'error', 'cancelled')) = (finished_at IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS batch_jobs_active_dispatch
    ON batch_jobs (dispatch_after) WHERE state IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS batch_jobs_finished
    ON batch_jobs (finished_at) WHERE finished_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS batch_jobs_webhook_due
    ON batch_jobs (webhook_due) WHERE webhook_due IS NOT NULL;
