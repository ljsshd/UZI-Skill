#!/usr/bin/env python3
"""Offline sandbox tests for ledger_client.py (no real network)."""

import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ledger_client as lc  # noqa: E402


class FakeResponse:
    def __init__(self, status=200, body='{"status":"accepted"}', headers=None):
        self.status = status
        self.code = status
        self.headers = headers or {}
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def getcode(self):
        return self.status

    def close(self):
        pass


class FakeOpener:
    def __init__(self, results):
        self.results = list(results)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append((req, timeout))
        if not self.results:
            raise AssertionError("unexpected extra HTTP call")
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def open(self, req, timeout=None):
        return self(req, timeout=timeout)


def http_error(code, body='{"error":"x"}', headers=None):
    return urllib.error.HTTPError(
        "http://fake.invalid/api/v1/x",
        code,
        f"HTTP {code}",
        headers or {},
        io.BytesIO(body.encode("utf-8")),
    )


class LedgerClientSandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.outbox = os.path.join(self.tmp.name, "outbox.sqlite3")
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "LEDGER_OUTBOX_PATH": self.outbox,
                "LEDGER_SOURCE": "uzi",
                "LEDGER_API_URL": "http://127.0.0.1:18080",
                "LEDGER_API_TOKEN": "test-token",
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        self.tmp.cleanup()

    def connect(self):
        conn = sqlite3.connect(self.outbox)
        conn.row_factory = sqlite3.Row
        return conn

    def rows(self):
        conn = self.connect()
        try:
            return conn.execute("SELECT * FROM outbox ORDER BY id").fetchall()
        finally:
            conn.close()

    def test_enqueue_persistence_and_sqlite_pragmas(self):
        candidates = [
            {
                "date": "2026-12-30",
                "code": "600000",
                "name": "测试",
                "score": "66.50",
                "coverage": "0.85",
                "band": ">65",
                "buy_price": "10.50",
                "stop": "9.80",
                "target": "12.00",
            }
        ]
        key1 = lc.enqueue_candidates(candidates)
        key2 = lc.enqueue_candidates([dict(candidates[0])])
        self.assertEqual(key1, key2)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["kind"], "candidates")
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["endpoint"], "/api/v1/candidates/batch")
        payload = json.loads(row["payload_json"])
        self.assertEqual(payload["source"], "uzi")
        self.assertEqual(payload["idempotency_key"], key1)
        self.assertEqual(payload["candidates"][0]["buy_price"], "10.50")
        self.assertEqual(payload["candidates"][0]["score"], "66.50")
        self.assertEqual(row["attempts"], 0)
        self.assertIsInstance(row["created_at"], float)
        self.assertEqual(row["next_attempt_at"], row["created_at"])
        self.assertEqual(len(key1), 64)

        conn = self.connect()
        try:
            self.assertEqual(
                conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal"
            )
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
        finally:
            conn.close()

    def test_same_key_same_content_no_duplicate_and_different_content_raises(self):
        s = {
            "code": "600000",
            "entry_date": "2026-12-30",
            "price_date": "2026-12-31",
            "exit_price": "11.20",
        }
        k1 = lc.enqueue_settlement(s, idempotency_key="fixed-key-1")
        k2 = lc.enqueue_settlement(dict(s), idempotency_key="fixed-key-1")
        self.assertEqual(k1, "fixed-key-1")
        self.assertEqual(k2, "fixed-key-1")
        self.assertEqual(len(self.rows()), 1)

        changed = dict(s)
        changed["exit_price"] = "11.30"
        with self.assertRaises(ValueError):
            lc.enqueue_settlement(changed, idempotency_key="fixed-key-1")
        self.assertEqual(len(self.rows()), 1)

    def test_three_payload_shapes_and_source_override(self):
        k_c = lc.enqueue_candidates(
            [{"date": "2026-12-30", "code": "000001"}],
            source="uzi",
            idempotency_key="k-c",
        )
        k_s = lc.enqueue_settlement(
            {
                "code": "000001",
                "entry_date": "2026-12-30",
                "expected_exit_date": "2026-12-31",
                "price_date": "2026-12-31",
                "exit_price": "10.00",
                "source": "ignored",
            },
            source="uzi",
            idempotency_key="k-s",
        )
        k_e = lc.enqueue_entry_confirm(
            {
                "code": "000001",
                "entry_date": "2026-12-30",
                "shares": "100",
                "buy_price": "9.90",
                "confirm_id": "c1",
                "confirmed": True,
            },
            source="uzi",
            idempotency_key="k-e",
        )
        rows = self.rows()
        by_key = {r["idempotency_key"]: r for r in rows}
        self.assertEqual(set(by_key), {k_c, k_s, k_e})
        self.assertEqual(by_key[k_c]["endpoint"], "/api/v1/candidates/batch")
        self.assertEqual(by_key[k_s]["endpoint"], "/api/v1/settlements/submit")
        self.assertEqual(by_key[k_e]["endpoint"], "/api/v1/entries/confirm")

        p_c = json.loads(by_key[k_c]["payload_json"])
        self.assertEqual(set(p_c), {"source", "idempotency_key", "candidates"})
        p_s = json.loads(by_key[k_s]["payload_json"])
        self.assertEqual(
            set(p_s),
            {
                "source",
                "idempotency_key",
                "code",
                "entry_date",
                "expected_exit_date",
                "price_date",
                "exit_price",
            },
        )
        self.assertEqual(p_s["source"], "uzi")
        self.assertEqual(p_s["exit_price"], "10.00")
        p_e = json.loads(by_key[k_e]["payload_json"])
        self.assertEqual(
            set(p_e),
            {"source", "idempotency_key", "code", "name", "entry_date", "quantity", "price", "confirmed"},
        )
        self.assertEqual(p_e["price"], "9.90")
        self.assertEqual(p_e["quantity"], 100)
        self.assertIs(p_e["confirmed"], True)

    def test_entry_confirm_unconfirmed_rejected_not_enqueued(self):
        for bad in (
            {"code": "000001", "entry_date": "2026-12-30", "quantity": 100, "price": "9.90"},
            {"code": "000001", "entry_date": "2026-12-30", "quantity": 100, "price": "9.90", "confirmed": False},
            {"code": "000001", "entry_date": "2026-12-30", "quantity": 0, "price": "9.90", "confirmed": True},
            {"code": "000001", "entry_date": "2026-12-30", "quantity": 100, "price": "", "confirmed": True},
        ):
            with self.assertRaises(ValueError):
                lc.enqueue_entry_confirm(bad)
        # 未落盘：outbox 文件不存在，或表中无行
        import os
        if os.path.exists(self.outbox):
            self.assertEqual(self.rows(), [])

    def test_2xx_marks_sent_and_headers(self):
        key = lc.enqueue_candidates([{"date": "2026-12-30", "code": "000001"}])
        opener = FakeOpener([FakeResponse(201, '{"status":"accepted"}')])
        now = time.time() + 1
        stats = lc.run_worker_once(opener=opener, now=now, timeout=3, jitter=lambda *_: 0.0)
        self.assertEqual(stats["sent"], 1)
        self.assertEqual(stats["processed"], 1)
        self.assertEqual(len(opener.requests), 1)
        req, timeout = opener.requests[0]
        self.assertEqual(timeout, 3)
        headers = {k.lower(): v for k, v in req.headers.items()}
        self.assertEqual(headers["authorization"], "Bearer test-token")
        self.assertEqual(headers["idempotency-key"], key)
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(req.get_method(), "POST")
        row = self.rows()[0]
        self.assertEqual(row["state"], "sent")
        self.assertEqual(row["last_status"], 201)
        self.assertIsNone(row["last_error"])
        self.assertIsNone(row["next_attempt_at"])
        self.assertIn("accepted", row["receipt_json"])

        # Already sent: never resent.
        opener2 = FakeOpener([])
        stats2 = lc.run_worker_once(opener=opener2, now=now + 100)
        self.assertEqual(stats2["processed"], 0)

    def test_422_and_409_are_terminal_not_retried(self):
        lc.enqueue_settlement(
            {"code": "A", "entry_date": "2026-12-30", "price_date": "2026-12-31", "exit_price": "1"},
            idempotency_key="k422",
        )
        lc.enqueue_candidates(
            [{"date": "2026-12-30", "code": "B"}], idempotency_key="k409"
        )
        opener = FakeOpener(
            [
                http_error(422, '{"error":"settlement_date_mismatch"}'),
                http_error(409, '{"error":"idempotency_conflict"}'),
            ]
        )
        now = time.time() + 1
        stats = lc.run_worker_once(opener=opener, now=now)
        self.assertEqual(stats["processed"], 2)
        self.assertEqual(stats["terminal"], 2)
        self.assertEqual(stats["retried"], 0)
        rows = self.rows()
        self.assertEqual([r["state"] for r in rows], ["terminal", "terminal"])
        self.assertEqual([r["last_status"] for r in rows], [422, 409])
        self.assertTrue(all(r["next_attempt_at"] is None for r in rows))
        self.assertIn("settlement_date_mismatch", rows[0]["last_error"])

        # No further HTTP calls even far in the future.
        opener2 = FakeOpener([])
        stats2 = lc.run_worker_once(opener=opener2, now=now + 100000)
        self.assertEqual(stats2["processed"], 0)

    def test_401_403_blocked_not_auto_retried(self):
        lc.enqueue_candidates(
            [{"date": "2026-12-30", "code": "A"}], idempotency_key="k401"
        )
        lc.enqueue_candidates(
            [{"date": "2026-12-30", "code": "B"}], idempotency_key="k403"
        )
        opener = FakeOpener([http_error(401), http_error(403)])
        now = time.time() + 1
        stats = lc.run_worker_once(opener=opener, now=now)
        self.assertEqual(stats["blocked"], 2)
        rows = self.rows()
        self.assertEqual([r["state"] for r in rows], ["blocked", "blocked"])
        self.assertEqual([r["last_status"] for r in rows], [401, 403])

        opener2 = FakeOpener([])
        stats2 = lc.run_worker_once(opener=opener2, now=now + 100000)
        self.assertEqual(stats2["processed"], 0)

        status = lc._status_payload()
        self.assertEqual(status["counts"]["blocked"], 2)
        self.assertEqual(len(status["blocked"]), 2)

    def test_network_failure_backoff_and_retry_after_due(self):
        lc.enqueue_candidates(
            [{"date": "2026-12-30", "code": "A"}], idempotency_key="k-net"
        )
        now = time.time() + 1
        opener = FakeOpener([urllib.error.URLError("connection refused")])
        stats = lc.run_worker_once(
            opener=opener, now=now, jitter=lambda delay, attempts, key: 0.0
        )
        self.assertEqual(stats["retried"], 1)
        row = self.rows()[0]
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["attempts"], 1)
        self.assertAlmostEqual(row["next_attempt_at"], now + 2.0, places=6)
        self.assertIn("network_error", row["last_error"])

        # Not due yet: no send.
        opener_early = FakeOpener([])
        stats_early = lc.run_worker_once(opener=opener_early, now=now + 1.0)
        self.assertEqual(stats_early["processed"], 0)
        self.assertEqual(self.rows()[0]["attempts"], 1)

        # Due: retry succeeds.
        opener_due = FakeOpener([FakeResponse(200, '{"status":"accepted"}')])
        stats_due = lc.run_worker_once(opener=opener_due, now=now + 2.0)
        self.assertEqual(stats_due["sent"], 1)
        row = self.rows()[0]
        self.assertEqual(row["state"], "sent")
        self.assertEqual(row["attempts"], 2)

    def test_jitter_injection_and_429_retry_after(self):
        lc.enqueue_candidates(
            [{"date": "2026-12-30", "code": "A"}], idempotency_key="k-jitter"
        )
        now = time.time() + 1
        opener = FakeOpener([urllib.error.URLError("down")])
        lc.run_worker_once(
            opener=opener, now=now, jitter=lambda delay, attempts, key: 1.25
        )
        row = self.rows()[0]
        self.assertAlmostEqual(row["next_attempt_at"], now + 3.25, places=6)

        # Reset to pending due and test 429 Retry-After.
        conn = self.connect()
        try:
            conn.execute(
                "UPDATE outbox SET state='pending', next_attempt_at=?, attempts=0 WHERE id=?",
                (now, row["id"]),
            )
            conn.commit()
        finally:
            conn.close()
        opener_429 = FakeOpener([http_error(429, '{"error":"rate"}', {"Retry-After": "10"})])
        stats = lc.run_worker_once(opener=opener_429, now=now)
        self.assertEqual(stats["retried"], 1)
        row = self.rows()[0]
        self.assertAlmostEqual(row["next_attempt_at"], now + 10.0, places=6)
        self.assertEqual(row["last_status"], 429)

    def test_exponential_backoff_cap_and_base(self):
        self.assertEqual(lc.compute_backoff(1, jitter=lambda *_: 0.0), 2.0)
        self.assertEqual(lc.compute_backoff(2, jitter=lambda *_: 0.0), 4.0)
        self.assertEqual(lc.compute_backoff(3, jitter=lambda *_: 0.0), 8.0)
        self.assertEqual(lc.compute_backoff(20, jitter=lambda *_: 0.0), 300.0)
        self.assertEqual(lc.compute_backoff(200, jitter=lambda *_: 0.0), 300.0)
        self.assertEqual(lc.compute_backoff(1, retry_after=12.5, jitter=lambda *_: 0.0), 12.5)

    def test_unconfigured_worker_skips_and_marks_last_error(self):
        with mock.patch.dict(os.environ, {"LEDGER_API_URL": "", "LEDGER_API_TOKEN": ""}):
            key = lc.enqueue_candidates(
                [{"date": "2026-12-30", "code": "A"}], idempotency_key="k-unconf"
            )
            self.assertEqual(self.rows()[0]["idempotency_key"], key)
            opener = FakeOpener([])  # Must never be called.
            stats = lc.run_worker_once(opener=opener, now=time.time() + 1)
            self.assertEqual(stats["skipped_unconfigured"], 1)
            self.assertEqual(stats["processed"], 0)
            self.assertEqual(len(opener.requests), 0)
            row = self.rows()[0]
            self.assertEqual(row["state"], "pending")
            self.assertEqual(row["attempts"], 0)
            self.assertIn("api_unconfigured", row["last_error"])

    def test_missing_token_only_also_skips(self):
        with mock.patch.dict(os.environ, {"LEDGER_API_TOKEN": ""}):
            lc.enqueue_candidates(
                [{"date": "2026-12-30", "code": "A"}], idempotency_key="k-notoken"
            )
            opener = FakeOpener([])
            stats = lc.run_worker_once(opener=opener, now=time.time() + 1)
            self.assertEqual(stats["skipped_unconfigured"], 1)
            self.assertEqual(self.rows()[0]["state"], "pending")

    def test_single_failure_does_not_block_other_rows_and_ordering(self):
        lc.enqueue_candidates(
            [{"date": "2026-12-30", "code": "FIRST"}], idempotency_key="k-first"
        )
        lc.enqueue_candidates(
            [{"date": "2026-12-30", "code": "SECOND"}], idempotency_key="k-second"
        )
        opener = FakeOpener(
            [
                http_error(422, '{"error":"bad"}'),
                FakeResponse(200, '{"status":"accepted"}'),
            ]
        )
        stats = lc.run_worker_once(opener=opener, now=time.time() + 1)
        self.assertEqual(stats["processed"], 2)
        self.assertEqual(stats["terminal"], 1)
        self.assertEqual(stats["sent"], 1)
        # Verify order of requests by Idempotency-Key header.
        order = []
        for req, _ in opener.requests:
            headers = {k.lower(): v for k, v in req.headers.items()}
            order.append(headers["idempotency-key"])
        self.assertEqual(order, ["k-first", "k-second"])
        states = {r["idempotency_key"]: r["state"] for r in self.rows()}
        self.assertEqual(states["k-first"], "terminal")
        self.assertEqual(states["k-second"], "sent")

    def test_default_outbox_path_and_source_env(self):
        with mock.patch.dict(os.environ, {"LEDGER_SOURCE": "custom-src"}):
            key = lc.enqueue_settlement(
                {"code": "A", "entry_date": "2026-12-30", "price_date": "2026-12-31", "exit_price": "1"},
                idempotency_key="k-src",
            )
            self.assertEqual(key, "k-src")
            payload = json.loads(self.rows()[0]["payload_json"])
            self.assertEqual(payload["source"], "custom-src")
        with mock.patch.dict(os.environ, {"LEDGER_OUTBOX_PATH": ""}):
            self.assertEqual(
                lc.default_outbox_path(),
                os.path.join(HERE, "ledger_outbox.sqlite3"),
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)