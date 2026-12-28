"""Explicit CI service checks. No app migrations or model downloads required."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
import redis


class Services(unittest.TestCase):
    def test_postgres_commit_and_rollback_across_connections(self):
        dsn = os.environ["VIENEU_DATABASE_URL"]
        with (psycopg.connect(dsn, connect_timeout=5, autocommit=True) as writer,
              psycopg.connect(dsn, connect_timeout=5, autocommit=True) as reader):
            # Never touch the application's tables or assume migrations exist.
            table = psycopg.sql.Identifier("tts5_" + uuid4().hex)
            writer.execute(psycopg.sql.SQL("CREATE TABLE {} (event jsonb)").format(table))
            try:
                insert = psycopg.sql.SQL("INSERT INTO {} VALUES (%s)").format(table)
                select = psycopg.sql.SQL("SELECT event FROM {}").format(table)
                event = {"client_id": "tts5", "text_chars": len("Tiếng Việt")}
                with writer.transaction():
                    writer.execute(insert, (Jsonb(event),))
                    self.assertEqual(reader.execute(select).fetchall(), [])
                with writer.transaction(force_rollback=True):
                    writer.execute(insert, (Jsonb(event),))
                self.assertEqual(reader.execute(select).fetchall(), [(event,)])
            finally:
                writer.execute(psycopg.sql.SQL("DROP TABLE {}").format(table))

    def test_redis_shared_counter_and_queue(self):
        url = os.environ["VIENEU_REDIS_URL"]
        clients = [self.enterContext(redis.Redis.from_url(url, socket_timeout=5)) for _ in range(2)]
        name = "tts5:" + uuid4().hex
        queue = name + ":queue"
        self.assertTrue(clients[0].set(name, 0, nx=True, ex=60))
        try:
            with ThreadPoolExecutor(max_workers=20) as pool:
                counts = list(pool.map(lambda i: clients[i % 2].incr(name), range(20)))
            self.assertEqual(sorted(counts), list(range(1, 21)))
            self.assertGreater(clients[1].ttl(name), 0)
            with clients[0].pipeline() as pipe:
                pipe.rpush(queue, "job-1", "job-2").expire(queue, 60).execute()
            self.assertEqual(clients[1].lpop(queue), b"job-1")
            self.assertEqual(clients[0].lpop(queue), b"job-2")
            self.assertIsNone(clients[1].lpop(queue))
        finally:
            clients[0].delete(name, queue)


if __name__ == "__main__":
    unittest.main()
