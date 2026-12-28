-- Initial Free and Pro plans. Preserve any limits already configured by the team.
INSERT INTO plans (id, display_name, rate_limit_rpm, daily_char_quota,
                   monthly_char_quota, allow_clone, max_batch_chars)
VALUES ('free', 'Free',  5,   1000,   10000, false,  1000),
       ('pro',  'Pro',  60, 100000, 1000000, true,  50000)
ON CONFLICT (id) DO NOTHING;
