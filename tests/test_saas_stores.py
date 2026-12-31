"""Run against dedicated services with VIENEU_TEST_DATABASE_URL / VIENEU_TEST_REDIS_URL."""
import os
import sqlite3
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np
from fastapi.testclient import TestClient

from app.auth import RevokedAPIKey, hash_api_key
from app.usage import CharacterQuotaExceeded, Usage

ROOT = Path(__file__).resolve().parents[1]
PG = os.environ.get("VIENEU_TEST_DATABASE_URL")
REDIS = os.environ.get("VIENEU_TEST_REDIS_URL")


def load_server(case, **settings):
    folder = TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    name = "app._saas_" + uuid4().hex
    spec = spec_from_file_location(name, ROOT / "app/server.py")
    server = module_from_spec(spec)
    sys.modules[name] = server
    case.addCleanup(sys.modules.pop, name)
    env = dict(VIENEU_MODE="server", VIENEU_DATA_DIR=folder.name,
               VIENEU_API_KEY="", VIENEU_ADMIN_KEY="test-admin",
               VIENEU_DATABASE_URL="", VIENEU_REDIS_URL="")
    with patch.dict(os.environ, {**env, **settings}):
        spec.loader.exec_module(server)
    if server.REDIS_LIMITER:
        case.addCleanup(server.REDIS_LIMITER.close)
    return server


class ModeTests(unittest.TestCase):
    def test_request_id_in_response_log_and_existing_sqlite_database(self):
        server = load_server(self, VIENEU_CORS_ORIGINS="https://ui.example")
        with closing(sqlite3.connect(server.usage_store.path)) as db, db:
            db.execute("""CREATE TABLE usage (timestamp REAL, client_id TEXT, endpoint TEXT,
                          status_code INTEGER, latency_ms REAL, text_chars INTEGER, voice TEXT, lang TEXT)""")
            db.execute("INSERT INTO usage VALUES (?, 'old', '/api/status', 200, 1, 0, NULL, NULL)",
                       (time.time(),))
        client = TestClient(server.app, raise_server_exceptions=False)

        @server.app.get("/api/qa-error")
        def fail():
            raise RuntimeError("QA error")

        with self.assertLogs("uvicorn.error.vieneu.requests", level="INFO") as logs:
            health = client.get("/api/health", headers={"Origin": "https://ui.example"})
            denied = client.get("/api/status")
            failed = client.get("/api/qa-error", headers={"X-API-Key": server.KEY_STORE.create_key("qa")[0]})
        self.assertEqual([r.status_code for r in (health, denied, failed)], [200, 401, 500])
        self.assertIn("X-Request-ID", health.headers["Access-Control-Expose-Headers"])
        ids = [r.headers["X-Request-ID"] for r in (health, denied, failed)]
        self.assertEqual(len(set(ids)), 3)
        for response, request_id in zip((health, denied, failed), ids):
            self.assertRegex(request_id, r"^[0-9a-f]{32}$")
            self.assertTrue(any(f"request_id={request_id} " in line and
                                f"status={response.status_code}" in line for line in logs.output))
        with closing(sqlite3.connect(server.usage_store.path)) as db:
            self.assertEqual(db.execute("SELECT request_id FROM usage ORDER BY rowid").fetchall(),
                             [(None,), (ids[1],), (ids[2],)])

    def test_desktop_ignores_service_urls(self):
        api = load_server(self, VIENEU_MODE="desktop", VIENEU_DATABASE_URL="unused",
                          VIENEU_REDIS_URL="unused", VIENEU_IP_RPM="unused")
        self.assertIsNone(api.KEY_STORE)
        self.assertIsNone(api.REDIS_LIMITER)
        self.assertEqual(TestClient(api.app).get("/api/admin/keys").status_code, 404)
        self.assertEqual(TestClient(api.app).post("/api/admin/keys/test/plan",
                         json={"plan_id": "pro"}).status_code, 404)

    def test_local_server_keeps_custom_limits(self):
        api = load_server(self)
        key, row = api.KEY_STORE.create_key("test", rate_limit_rpm=7, daily_char_quota=50)
        self.assertEqual(row["rate_limit_rpm"], 7)
        self.assertEqual(api.KEY_STORE.authenticate(key).daily_char_quota, 50)
        self.assertTrue((api.DATA / "api_keys.json").is_file())
        self.assertIsNone(api.REDIS_LIMITER)
        response = TestClient(api.app).post("/api/admin/keys/test/plan",
                        headers={"X-Admin-Key": "test-admin"}, json={"plan_id": "pro"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(api.KEY_STORE.authenticate(key).rate_limit_rpm, 7)

    def test_local_rate_retry_after_downgrade(self):
        from app.rate_limit import RateLimiter

        limiter = RateLimiter(window_seconds=60)
        with patch("app.rate_limit.time.time", side_effect=[1, 2, 6, 10, 62, 66]):
            for _ in range(3):
                self.assertTrue(limiter.check("one", 5).allowed)
            self.assertEqual(limiter.check("one", 1).retry_after, 56)
            self.assertFalse(limiter.check("one", 1).allowed)
            self.assertTrue(limiter.check("one", 1).allowed)


@unittest.skipUnless(PG, "Set VIENEU_TEST_DATABASE_URL for isolated PostgreSQL tests")
class PostgresTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        from app.postgres import PostgresAPIKeyStore, PostgresUsageStore

        self.schema = "qa_" + uuid4().hex
        self.control = psycopg.connect(PG, autocommit=True)
        self.addCleanup(self.control.close)
        schema = sql.Identifier(self.schema)
        self.control.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        self.addCleanup(self.control.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
        self.url = make_conninfo(PG, options="-c search_path=" + self.schema)
        self.db = psycopg.connect(self.url, autocommit=True)
        self.addCleanup(self.db.close)
        self.migrate()
        self.first = PostgresAPIKeyStore(self.url)
        self.second = PostgresAPIKeyStore(self.url)
        self.usage = PostgresUsageStore(self.url)

    def migrate(self):
        with self.db.transaction():
            for filename in ("001_auth_usage.sql", "002_plans.sql"):
                self.db.execute((ROOT / "migrations" / filename).read_text(encoding="utf-8"))

    def test_migration_rerun_preserves_limits_and_keys(self):
        self.assertFalse(self.first.has_any_auth())
        raw, rec = self.first.create_key("service", scopes=["tts", "tts"])
        self.assertEqual(rec["scopes"], ["tts"])
        self.assertEqual(rec["plan_id"], "free")
        self.assertEqual(rec["rate_limit_rpm"], 5)
        self.db.execute("UPDATE plans SET rate_limit_rpm=17 WHERE id='free'")
        self.migrate()
        self.assertEqual(self.second.authenticate(raw).rate_limit_rpm, 17)
        self.assertEqual(self.db.execute("SELECT key_hash FROM api_keys").fetchone()[0], hash_api_key(raw))
        with self.assertRaises(ValueError):
            self.second.create_key("service")
        with self.assertRaises(ValueError):
            self.second.create_key("legacy")
        with self.assertRaises(ValueError):
            self.second.create_key("other", rate_limit_rpm=99)

    def test_rotate_revoke_and_legacy(self):
        from app.postgres import PostgresAPIKeyStore

        store = PostgresAPIKeyStore(self.url, "env-test")
        self.assertEqual(store.authenticate("env-test").client_id, "legacy")
        self.assertIsNone(store.rotate_key("legacy"))
        self.assertIsNone(store.revoke_key("legacy"))
        old, _ = self.first.create_key("one", plan_id="pro", scopes=["tts"])
        self.assertTrue(self.second.has_any_auth())
        new, rec = self.second.rotate_key("one")
        self.assertIsNone(self.first.authenticate(old))
        self.assertEqual(self.first.authenticate(new).scopes, ("tts",))
        self.assertEqual(rec["plan_id"], "pro")
        self.assertTrue(all("key_hash" not in r and "api_key" not in r for r in store.list_keys()))
        self.first.revoke_key("one")
        self.assertIsNone(self.second.authenticate(new))
        with self.assertRaises(RevokedAPIKey):
            self.second.rotate_key("one")

    def test_concurrent_rotation_keeps_exactly_one_key(self):
        self.first.create_key("shared")
        with ThreadPoolExecutor(max_workers=4) as pool:
            keys = list(pool.map(lambda _: self.second.rotate_key("shared")[0], range(4)))
        self.assertEqual(sum(self.first.authenticate(k) is not None for k in keys), 1)

    def test_usage_reloads_and_counts_success_only(self):
        from app.postgres import PostgresUsageStore

        raw, _ = self.first.create_key("one")
        client = self.first.authenticate(raw)
        now = time.time()
        usage = Usage(1000, started_at=now)
        self.usage.reserve_quota(client, usage)
        with self.assertRaises(CharacterQuotaExceeded):
            self.usage.reserve_quota(client, Usage(1, started_at=now))
        self.usage.record(now, "one", "/api/speech", 499, 1, usage)
        self.usage.reserve_quota(client, usage)
        self.usage.record(now + 1, "one", "/api/batch", 202, 2, usage)
        self.usage.record(now, "anonymous", "/api/status", 401, 3, Usage())
        restarted = PostgresUsageStore(self.url)
        self.assertEqual(restarted.summary("one", None, None),
                         {"total_calls": 2, "total_chars": 1000, "error_rate": 0.5})
        self.assertEqual(restarted.summary("one", now, now + 1)["total_chars"], 0)
        with self.assertRaises(CharacterQuotaExceeded):
            restarted.reserve_quota(client, Usage(1, started_at=now + 1))

    def test_batch_response_id_matches_postgres_event_and_log(self):
        api = load_server(self, VIENEU_DATABASE_URL=self.url)
        api.STATE.state = "ready"
        api.STATE.runtime = Mock()
        api.app.state.batches = Mock()
        api.app.state.batches.start.return_value = {"id": "qa"}
        key, _ = self.first.create_key("batch")
        with self.assertLogs("uvicorn.error.vieneu.requests", level="INFO") as logs:
            response = TestClient(api.app).post("/api/batch", headers={"X-API-Key": key},
                                                data={"text": "Xin", "voice": "test"})
        self.assertEqual(response.status_code, 202, response.text)
        request_id = response.headers["X-Request-ID"]
        row = self.db.execute("SELECT request_id, text_chars FROM usage_events WHERE client_id='batch' "
                              "AND endpoint='/api/batch' AND status_code=202").fetchone()
        self.assertEqual(row, (request_id, 3))
        self.assertTrue(any(f"request_id={request_id} " in line for line in logs.output))

    def test_http_plan_limits_and_storage_failure(self):
        api = load_server(self, VIENEU_DATABASE_URL=self.url)
        api.STATE.state = "ready"
        api.STATE.runtime = Mock()
        api.STATE.runtime.resolve_voice.return_value = "test"
        api.STATE.runtime.synth.return_value = np.zeros(12, dtype=np.float32)
        c = TestClient(api.app)
        admin = {"X-Admin-Key": "test-admin"}
        self.assertEqual(c.get("/api/status").status_code, 401)
        created = c.post("/api/admin/keys", headers=admin, json={"client_id": "one"})
        self.assertEqual(created.status_code, 201)
        k = {"X-API-Key": created.json()["api_key"]}
        self.assertEqual(c.post("/api/admin/keys", headers=admin,
                                json={"client_id": "custom", "daily_char_quota": 42}).status_code, 400)
        pro = c.post("/api/admin/keys", headers=admin,
                     json={"client_id": "two", "plan_id": "pro", "scopes": ["tts"]})
        self.assertEqual(pro.json()["rate_limit_rpm"], 60)
        denied = c.post("/api/voices", headers={"X-API-Key": pro.json()["api_key"]})
        self.assertEqual(denied.json()["code"], "insufficient_scope")
        self.assertEqual(c.post("/api/voices", headers=k).status_code, 403)
        self.assertEqual(c.post("/api/batch", headers=k,
                                data={"text": "a" * 1001, "voice": "test"}).status_code, 413)
        speech = {"text": "a" * 1000, "stream": False, "voice": "test"}
        self.assertEqual(c.post("/api/speech", headers=k, json=speech).status_code, 200)
        denied = c.post("/api/speech", headers=k, json=speech)
        self.assertEqual(denied.status_code, 429)
        self.assertEqual(denied.json()["code"], "character_quota_exceeded")
        self.assertGreater(int(denied.headers["Retry-After"]), 0)
        self.db.execute("ALTER TABLE api_keys RENAME TO offline_keys")
        self.assertEqual(c.post("/api/admin/keys/one/plan", headers=admin,
                                json={"plan_id": "pro"}).status_code, 503)
        self.assertEqual(c.get("/api/status", headers=k).status_code, 503)
        self.assertEqual(c.get("/api/admin/keys", headers=admin).status_code, 503)
        self.assertFalse((api.DATA / "api_keys.json").exists())
        self.assertFalse((api.DATA / "usage.db").exists())

    def test_change_plan_validation_and_revoked_key(self):
        server = load_server(self, VIENEU_DATABASE_URL=self.url, VIENEU_API_KEY="legacy-test")
        client = TestClient(server.app)
        raw, record = self.first.create_key("one", scopes=["tts"])
        path = "/api/admin/keys/one/plan"
        admin = {"X-Admin-Key": "test-admin"}
        pro = {"plan_id": "pro"}
        self.assertEqual(client.post(path, headers={"X-API-Key": raw}, json=pro).status_code, 403)
        for invalid in ({}, {"plan_id": "other"}, {"plan_id": None}):
            self.assertEqual(client.post(path, headers=admin, json=invalid).status_code, 422)
        for cid in ("unknown", "legacy"):
            self.assertEqual(client.post(f"/api/admin/keys/{cid}/plan", headers=admin,
                                         json=pro).status_code, 404)
        self.assertEqual(self.first.list_keys(), [record])
        self.first.revoke_key("one")
        self.assertEqual(client.post(path, headers=admin, json=pro).status_code, 409)
        self.assertEqual(self.first.list_keys(), [{**record, "status": "revoked"}])

    @unittest.skipUnless(REDIS, "Set VIENEU_TEST_REDIS_URL for shared plan limits")
    def test_change_plan_applies_to_next_request_on_another_replica(self):
        cid = uuid4().hex
        peer = "test-" + cid
        settings = dict(VIENEU_DATABASE_URL=self.url, VIENEU_REDIS_URL=REDIS)
        writer, reader = (load_server(self, **settings) for _ in range(2))
        reader.STATE.state = "ready"
        reader.STATE.runtime = Mock()
        reader.STATE.runtime.resolve_voice.return_value = "test"
        reader.STATE.runtime.synth.return_value = np.zeros(12, dtype=np.float32)
        a, b = (TestClient(api.app, client=(peer, 6510)) for api in (writer, reader))
        redis = reader.REDIS_LIMITER.client
        self.addCleanup(redis.delete, "rl:" + cid, "rl:ip:" + peer)
        admin = {"X-Admin-Key": "test-admin"}
        key, free = self.first.create_key(cid, scopes=["tts"])
        auth = {"X-API-Key": key}
        path = f"/api/admin/keys/{cid}/plan"

        def change(plan):
            response = a.post(path, headers=admin, json={"plan_id": plan})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        def speak(n):
            return b.post("/api/speech", headers=auth,
                          json={"text": "a" * n, "voice": "test", "stream": False})

        self.assertEqual(speak(1000).status_code, 200)
        self.addCleanup(redis.delete, *redis.scan_iter(match=f"quota:{cid}:*"))
        self.assertEqual(speak(1).json()["code"], "character_quota_exceeded")
        pro = {**free, "plan_id": "pro", "rate_limit_rpm": 60, "daily_char_quota": 100000,
               "monthly_char_quota": 1000000}
        self.assertEqual(change("pro"), pro)
        self.assertEqual(change("pro"), pro)
        self.assertEqual(b.get("/api/admin/keys", headers=admin).json()["keys"], [pro])
        self.assertEqual(speak(1).status_code, 200)
        self.assertEqual(change("free"), free)
        denied = speak(1)
        self.assertEqual(denied.status_code, 429)
        self.assertEqual(denied.json()["code"], "character_quota_exceeded")
        self.assertEqual(a.get("/api/status", headers=auth).status_code, 200)
        denied = a.get("/api/status", headers=auth)
        self.assertEqual(denied.status_code, 429)
        self.assertEqual(denied.json()["code"], "rate_limit_exceeded")
        self.assertEqual(change("pro"), pro)
        self.assertEqual(a.get("/api/status", headers=auth).status_code, 200)
        self.assertEqual(change("free"), free)
        self.assertEqual(a.get("/api/status", headers=auth).json()["code"], "rate_limit_exceeded")
        usage = b.get("/api/admin/usage", headers=admin, params={"client_id": cid})
        self.assertEqual(usage.json()["total_chars"], 1001)

    @unittest.skipUnless(REDIS, "Set VIENEU_TEST_REDIS_URL for shared quota")
    def test_shared_quota_race_refund_and_cold_start(self):
        from redis import Redis
        from app.postgres import PostgresUsageStore
        from app.redis_limit import RedisQuota

        redis = Redis.from_url(REDIS)
        self.addCleanup(redis.close)
        cid = uuid4().hex
        raw, _ = self.first.create_key(cid)
        client = self.first.authenticate(raw)
        stores = [PostgresUsageStore(self.url, RedisQuota(redis)) for _ in range(2)]
        now = time.time()
        self.usage.record(now, cid, "/api/batch", 202, 1, Usage(990))

        gate = threading.Barrier(20, timeout=30)

        def compete(i):
            gate.wait()
            return attempt(i)

        def attempt(i):
            usage = Usage(10, started_at=now)
            try:
                stores[i % 2].reserve_quota(client, usage)
                return usage
            except CharacterQuotaExceeded as exc:
                self.assertEqual(exc.period, "daily")
                return None

        with ThreadPoolExecutor(max_workers=20) as pool:
            winners = [u for u in pool.map(compete, range(20)) if u]
        self.assertEqual(len(winners), 1)
        keys = winners[0].reserved_keys
        self.addCleanup(redis.delete, *keys)
        self.assertEqual(redis.mget(keys), [b"1000", b"1000"])
        self.assertTrue(all(redis.ttl(k) >= 0 for k in keys))
        stores[0].record(now, cid, "/api/speech", 499, 1, winners[0])
        self.assertEqual(redis.mget(keys), [b"990", b"990"])
        again = attempt(1)
        self.assertIsNotNone(again)
        stores[1].record(now, cid, "/api/speech", 200, 1, again)
        redis.delete(*keys)
        self.assertIsNone(attempt(0))
        self.assertEqual(self.usage.summary(cid, None, None)["total_chars"], 1000)

    @unittest.skipUnless(REDIS, "Set VIENEU_TEST_REDIS_URL for two API replicas")
    def test_two_servers_share_keys_limits_and_usage(self):
        servers = [load_server(self, VIENEU_DATABASE_URL=self.url, VIENEU_REDIS_URL=REDIS)
                   for _ in range(2)]
        cid = uuid4().hex
        peer = "test-" + uuid4().hex
        redis = servers[0].REDIS_LIMITER.client
        self.addCleanup(redis.delete, "rl:" + cid, "rl:ip:" + peer)
        a, b = [TestClient(api.app, client=(peer, 6510)) for api in servers]
        admin = {"X-Admin-Key": "test-admin"}
        issued = a.post("/api/admin/keys", headers=admin, json={"client_id": cid})
        self.assertEqual(issued.status_code, 201)
        old = {"X-API-Key": issued.json()["api_key"]}
        self.assertEqual(b.get("/api/status", headers=old).status_code, 200)
        new = b.post(f"/api/admin/keys/{cid}/rotate", headers=admin).json()["api_key"]
        self.assertEqual(a.get("/api/status", headers=old).status_code, 401)
        headers = {"X-API-Key": new}
        statuses = [s.get("/api/status", headers=headers).status_code for s in (a, b, a, b, a)]
        self.assertEqual(statuses, [200, 200, 200, 200, 429])
        usage = b.get("/api/admin/usage", headers=admin, params={"client_id": cid}).json()
        self.assertEqual(usage["total_calls"], 6)
        self.assertEqual(usage["error_rate"], 1 / 6)
        self.assertEqual(redis.zcard("rl:ip:" + peer), 5)

    @unittest.skipUnless(REDIS, "Set VIENEU_TEST_REDIS_URL for monthly budget")
    def test_monthly_quota_rejection_does_not_debit_daily_counter(self):
        from redis import Redis
        from app.postgres import PostgresUsageStore
        from app.redis_limit import RedisQuota

        redis = Redis.from_url(REDIS)
        self.addCleanup(redis.close)
        store = PostgresUsageStore(self.url, RedisQuota(redis))
        self.db.execute("UPDATE plans SET monthly_char_quota=10 WHERE id='free'")
        cid = uuid4().hex
        key, _ = self.first.create_key(cid)
        client = self.first.authenticate(key)
        used = Usage(10, started_at=time.time())
        store.reserve_quota(client, used)
        self.addCleanup(redis.delete, *used.reserved_keys)
        store.record(used.started_at, cid, "/api/batch", 202, 1, used)
        with self.assertRaises(CharacterQuotaExceeded) as ctx:
            store.reserve_quota(client, Usage(1, started_at=used.started_at))
        self.assertEqual(ctx.exception.period, "monthly")
        self.assertEqual(redis.mget(used.reserved_keys), [b"10", b"10"])


@unittest.skipUnless(REDIS, "Set VIENEU_TEST_REDIS_URL for isolated Redis tests")
class RedisTests(unittest.TestCase):
    def setUp(self):
        from app.redis_limit import RedisRateLimiter

        self.cid, self.ip = uuid4().hex, uuid4().hex
        self.a = RedisRateLimiter(REDIS, ip_rpm=3)
        self.b = RedisRateLimiter(REDIS, ip_rpm=3)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.addCleanup(self.a.client.delete, "rl:" + self.cid, "rl:" + self.cid + "b",
                        "rl:ip:" + self.ip, "rl:ip:" + self.ip + "b")

    def test_ip_and_client_windows_are_shared_and_do_not_charge_denials(self):
        self.assertTrue(self.a.check(self.cid, 1, self.ip).allowed)
        self.assertFalse(self.b.check(self.cid, 1, self.ip + "b").allowed)
        self.assertFalse(self.b.client.exists("rl:ip:" + self.ip + "b"))
        for _ in range(2):
            self.assertTrue(self.b.check(self.cid + "b", 10, self.ip).allowed)
        denied = self.a.check(self.cid + "b", 10, self.ip)
        self.assertFalse(denied.allowed)
        self.assertGreater(int(self.a.headers(denied)["Retry-After"]), 0)
        self.assertEqual(self.a.client.zcard("rl:" + self.cid + "b"), 2)
        self.assertGreater(self.a.client.ttl("rl:" + self.cid), 0)

    def test_twenty_concurrent_requests_share_one_client_limit(self):
        def attempt(i):
            return (self.a if i % 2 else self.b).check(self.cid, 5).allowed
        with ThreadPoolExecutor(max_workers=10) as pool:
            self.assertEqual(sum(pool.map(attempt, range(20))), 5)

    def test_redis_error_does_not_bypass_limiting(self):
        from redis.exceptions import ConnectionError

        api = load_server(self, VIENEU_REDIS_URL=REDIS)
        key, _ = api.KEY_STORE.create_key(self.cid)
        with patch.object(api.REDIS_LIMITER, "_check", side_effect=ConnectionError()):
            r = TestClient(api.app).get("/api/status", headers={"X-API-Key": key})
        self.assertEqual(r.status_code, 503)
