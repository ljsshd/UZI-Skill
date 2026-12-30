#!/usr/bin/env python3
"""Ledger 薄客户端（本地 SQLite outbox，零第三方依赖）。

设计要点：
- 入队函数只写本地 SQLite outbox，绝不发 HTTP；失败抛异常由调用方留痕。
- worker 用 urllib.request 发送，禁用代理与重定向；单条失败不阻塞其他条目。
- 时间统一使用 epoch float（秒），见 outbox.created_at/updated_at/next_attempt_at。
- 金额字段不做 float 转换，原样 JSON 透传（调用方传十进制字符串）。
- entry_confirm 端点 /api/v1/entries/confirm 后端已实现：{code,name,entry_date,quantity,price,confirmed:true}；
  未确认（confirmed 非 True）入队即抛 ValueError，未确认不记成交。
- 未接入任何实盘脚本；接入待双跑批准。

环境变量：
  LEDGER_API_URL       例 http://127.0.0.1:18080
  LEDGER_API_TOKEN     Bearer token
  LEDGER_OUTBOX_PATH   outbox sqlite 路径（默认：模块同目录 ledger_outbox.sqlite3）
  LEDGER_SOURCE        默认 uzi
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Optional

logger = logging.getLogger("ledger_client")

ENDPOINTS = {
    "candidates": "/api/v1/candidates/batch",
    "settlement": "/api/v1/settlements/submit",
    "entry_confirm": "/api/v1/entries/confirm",
}

VALID_STATES = ("pending", "sent", "terminal", "blocked")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    endpoint TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending','sent','terminal','blocked')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL,
    last_status INTEGER,
    last_error TEXT,
    receipt_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_outbox_state_next ON outbox(state, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_outbox_created ON outbox(created_at, id);
"""


# ---------------------------------------------------------------------------
# Config / DB helpers
# ---------------------------------------------------------------------------

def _module_dir() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def default_outbox_path() -> str:
    env = os.environ.get("LEDGER_OUTBOX_PATH", "").strip()
    if env:
        return os.path.expanduser(env)
    return os.path.join(_module_dir(), "ledger_outbox.sqlite3")


def _resolve_outbox_path(outbox_path: Optional[os.PathLike | str] = None) -> str:
    if outbox_path is not None:
        return os.path.expanduser(os.fspath(outbox_path))
    return default_outbox_path()


def _resolve_source(source: Optional[str] = None) -> str:
    if source is not None:
        value = str(source).strip()
        if value:
            return value
    env = os.environ.get("LEDGER_SOURCE", "").strip()
    return env or "uzi"


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    # WAL + synchronous=FULL as required by the batch brief.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# Canonical JSON / idempotency
# ---------------------------------------------------------------------------

def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _derive_key(kind: str, source: str, payload_without_key: dict[str, Any]) -> str:
    preimage = _canonical_json(
        {"kind": kind, "source": source, "payload": payload_without_key}
    )
    return _sha256_hex(preimage)


def _enqueue(
    kind: str,
    payload_without_key: dict[str, Any],
    *,
    source: Optional[str],
    idempotency_key: Optional[str],
    outbox_path: Optional[os.PathLike | str],
) -> str:
    src = _resolve_source(source)
    body = dict(payload_without_key)
    body["source"] = src

    key = str(idempotency_key).strip() if idempotency_key is not None else ""
    if not key:
        key = _derive_key(kind, src, body)

    full_payload = dict(body)
    full_payload["idempotency_key"] = key
    payload_json = _canonical_json(full_payload)
    payload_hash = _sha256_hex(payload_json)
    endpoint = ENDPOINTS[kind]

    path = _resolve_outbox_path(outbox_path)
    now = time.time()
    conn = _connect(path)
    try:
        existing = conn.execute(
            "SELECT id, idempotency_key, payload_hash FROM outbox WHERE idempotency_key = ?",
            (key,),
        ).fetchone()
        if existing is not None:
            if existing["payload_hash"] != payload_hash:
                raise ValueError(
                    f"idempotency_key {key!r} already used with different content"
                )
            return existing["idempotency_key"]

        try:
            conn.execute(
                """
                INSERT INTO outbox (
                    kind, idempotency_key, endpoint, payload_json, payload_hash,
                    state, attempts, next_attempt_at, last_status, last_error,
                    receipt_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, NULL, NULL, NULL, ?, ?)
                """,
                (kind, key, endpoint, payload_json, payload_hash, now, now, now),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            # Concurrent enqueue race: re-check content equality.
            existing = conn.execute(
                "SELECT idempotency_key, payload_hash FROM outbox WHERE idempotency_key = ?",
                (key,),
            ).fetchone()
            if existing is None:
                raise
            if existing["payload_hash"] != payload_hash:
                raise ValueError(
                    f"idempotency_key {key!r} already used with different content"
                )
            return existing["idempotency_key"]
        return key
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Enqueue API (local DB only, never HTTP)
# ---------------------------------------------------------------------------

def enqueue_candidates(
    candidates: list[dict[str, Any]],
    *,
    source: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    outbox_path: Optional[os.PathLike | str] = None,
) -> str:
    if not isinstance(candidates, (list, tuple)):
        raise ValueError("candidates must be a list")
    return _enqueue(
        "candidates",
        {"candidates": list(candidates)},
        source=source,
        idempotency_key=idempotency_key,
        outbox_path=outbox_path,
    )


def enqueue_settlement(
    settlement: dict[str, Any],
    *,
    source: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    outbox_path: Optional[os.PathLike | str] = None,
) -> str:
    if not isinstance(settlement, dict):
        raise ValueError("settlement must be a dict")
    body = dict(settlement)
    embedded_key = body.pop("idempotency_key", None)
    body.pop("source", None)
    key = idempotency_key
    if key is None and isinstance(embedded_key, str) and embedded_key.strip():
        key = embedded_key
    return _enqueue(
        "settlement",
        body,
        source=source,
        idempotency_key=key,
        outbox_path=outbox_path,
    )


def enqueue_entry_confirm(
    entry: dict[str, Any],
    *,
    source: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    outbox_path: Optional[os.PathLike | str] = None,
) -> str:
    if not isinstance(entry, dict):
        raise ValueError("entry must be a dict")
    raw = dict(entry)
    embedded_key = raw.pop("idempotency_key", None)
    raw.pop("source", None)
    # 后端契约：confirmed 必须显式 True，未确认不记成交（入队即拒，不落盘）。
    if raw.get("confirmed") is not True:
        raise ValueError("entry confirmed must be True; unconfirmed entry is not recorded")
    quantity = raw.get("quantity", raw.get("shares"))
    if isinstance(quantity, str) and quantity.strip().isdigit():
        quantity = int(quantity.strip())
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise ValueError("entry quantity must be a positive integer")
    price = raw.get("price", raw.get("buy_price"))
    if not isinstance(price, str) or not price.strip():
        raise ValueError("entry price must be a non-empty decimal string")
    code = str(raw.get("code") or "").strip()
    entry_date = str(raw.get("entry_date") or "").strip()
    if not code or not entry_date:
        raise ValueError("entry code and entry_date are required")
    body = {
        "code": code,
        "name": str(raw.get("name") or ""),
        "entry_date": entry_date,
        "quantity": quantity,
        "price": price.strip(),
        "confirmed": True,
    }
    key = idempotency_key
    if key is None and isinstance(embedded_key, str) and embedded_key.strip():
        key = embedded_key
    return _enqueue(
        "entry_confirm",
        body,
        source=source,
        idempotency_key=key,
        outbox_path=outbox_path,
    )


# ---------------------------------------------------------------------------
# Worker: network delivery
# ---------------------------------------------------------------------------

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never follow redirects; a redirect surfaces as HTTPError."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _default_opener() -> urllib.request.OpenerDirector:
    # ProxyHandler({}) explicitly disables all system/env proxies.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())


def _default_jitter(delay: float, attempts: int, key: str) -> float:
    """Deterministic jitter in [0, 0.2 * delay], testable and reproducible."""
    digest = hashlib.sha256(f"{key}:{attempts}:{delay}".encode("utf-8")).digest()
    fraction = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
    return delay * 0.2 * fraction


def compute_backoff(
    attempts: int,
    *,
    retry_after: Optional[float] = None,
    jitter: Optional[Callable[[float, int, str], float]] = None,
    key: str = "",
) -> float:
    """Exponential backoff starting at 2s, capped at 300s, with injectable jitter."""
    if retry_after is not None and retry_after > 0:
        return float(retry_after)
    exponent = max(0, int(attempts) - 1)
    base = min(300.0, 2.0 * (2 ** min(exponent, 20)))
    if jitter is not None:
        try:
            extra = float(jitter(base, attempts, key))
        except Exception:
            extra = 0.0
    else:
        extra = _default_jitter(base, attempts, key)
    return min(300.0, base + max(0.0, extra))


def _parse_retry_after(value: Any, now: float) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, dt.timestamp() - now)
    except Exception:
        return None


def _header_get(headers: Any, name: str) -> Optional[str]:
    if headers is None:
        return None
    try:
        if hasattr(headers, "get"):
            value = headers.get(name)
            if value is None:
                value = headers.get(name.lower())
            if value is not None:
                return str(value)
    except Exception:
        pass
    try:
        lowered = name.lower()
        for k, v in dict(headers).items():
            if str(k).lower() == lowered:
                return str(v)
    except Exception:
        pass
    return None


def _read_body(resp: Any) -> str:
    try:
        raw = resp.read()
    except Exception:
        return ""
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def _receipt_json(status: int, body: str) -> str:
    text = body.strip()
    if text:
        try:
            json.loads(text)
            return text
        except Exception:
            return json.dumps({"status": status, "body": text}, ensure_ascii=False)
    return json.dumps({"status": status})


def _invoke_opener(opener: Any, req: urllib.request.Request, timeout: float) -> Any:
    target = _default_opener() if opener is None else opener
    if hasattr(target, "open") and callable(getattr(target, "open")):
        return target.open(req, timeout=timeout)
    return target(req, timeout=timeout)


def _extract_response(resp: Any) -> tuple[int, str, Any]:
    status: Any = None
    if getattr(resp, "status", None) is not None:
        status = resp.status
    elif hasattr(resp, "getcode"):
        try:
            status = resp.getcode()
        except Exception:
            status = None
    elif getattr(resp, "code", None) is not None:
        status = resp.code
    try:
        status_int = int(status) if status is not None else 0
    except Exception:
        status_int = 0
    body = _read_body(resp)
    headers = getattr(resp, "headers", None)
    return status_int, body, headers


def _api_config() -> tuple[str, str]:
    url = os.environ.get("LEDGER_API_URL", "").strip()
    token = os.environ.get("LEDGER_API_TOKEN", "").strip()
    return url, token


def run_worker_once(
    *,
    opener: Any = None,
    now: Optional[float] = None,
    timeout: float = 5,
    jitter: Optional[Callable[[float, int, str], float]] = None,
) -> dict[str, int]:
    """Send due pending outbox rows once and return stats."""
    stats = {
        "processed": 0,
        "sent": 0,
        "terminal": 0,
        "blocked": 0,
        "retried": 0,
        "skipped_unconfigured": 0,
    }
    current = float(now) if now is not None else time.time()
    api_url, token = _api_config()
    path = default_outbox_path()
    conn = _connect(path)

    try:
        if not api_url or not token:
            message = "api_unconfigured: LEDGER_API_URL or LEDGER_API_TOKEN is missing"
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM outbox WHERE state = 'pending'"
            ).fetchone()["c"]
            if count:
                conn.execute(
                    "UPDATE outbox SET last_error = ?, updated_at = ? WHERE state = 'pending'",
                    (message, current),
                )
                conn.commit()
            stats["skipped_unconfigured"] = int(count)
            logger.warning("%s; skipped %d pending row(s)", message, count)
            return stats

        rows = conn.execute(
            """
            SELECT id, kind, idempotency_key, endpoint, payload_json, attempts
            FROM outbox
            WHERE state = 'pending' AND next_attempt_at IS NOT NULL AND next_attempt_at <= ?
            ORDER BY created_at ASC, id ASC
            """,
            (current,),
        ).fetchall()

        for row in rows:
            row_id = row["id"]
            key = row["idempotency_key"]
            endpoint = row["endpoint"]
            payload_json = row["payload_json"]
            attempts = int(row["attempts"]) + 1
            stats["processed"] += 1
            status: Optional[int] = None
            body = ""
            headers: Any = None
            network_error: Optional[str] = None

            url = api_url.rstrip("/") + endpoint
            req = urllib.request.Request(
                url,
                data=payload_json.encode("utf-8"),
                method="POST",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )

            try:
                resp = _invoke_opener(opener, req, timeout)
                try:
                    status, body, headers = _extract_response(resp)
                finally:
                    close = getattr(resp, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            pass
            except urllib.error.HTTPError as exc:
                status = int(getattr(exc, "code", 0) or 0)
                headers = getattr(exc, "headers", None) or getattr(exc, "hdrs", None)
                body = _read_body(exc)
            except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                network_error = f"network_error: {reason}"
            except Exception as exc:  # noqa: BLE001 - single row failure must not stop worker
                network_error = f"unexpected_error: {exc}"

            if network_error is not None:
                stats["retried"] += 1
                message = network_error[:1000]
                delay = compute_backoff(
                    attempts, jitter=jitter, key=key
                )
                conn.execute(
                    """
                    UPDATE outbox
                    SET state='pending', attempts=?, next_attempt_at=?, last_status=NULL,
                        last_error=?, receipt_json=NULL, updated_at=?
                    WHERE id=?
                    """,
                    (attempts, current + delay, message, current, row_id),
                )
                conn.commit()
                logger.warning("row %s retry in %.2fs: %s", row_id, delay, message)
                continue

            status_code = int(status or 0)
            error_snippet = body.strip()[:1000]
            last_error = f"http_{status_code}: {error_snippet}" if error_snippet else f"http_{status_code}"

            if 200 <= status_code < 300:
                receipt = _receipt_json(status_code, body)
                conn.execute(
                    """
                    UPDATE outbox
                    SET state='sent', attempts=?, next_attempt_at=NULL, last_status=?,
                        last_error=NULL, receipt_json=?, updated_at=?
                    WHERE id=?
                    """,
                    (attempts, status_code, receipt, current, row_id),
                )
                conn.commit()
                stats["sent"] += 1
                continue

            if status_code in (401, 403):
                conn.execute(
                    """
                    UPDATE outbox
                    SET state='blocked', attempts=?, next_attempt_at=NULL, last_status=?,
                        last_error=?, updated_at=?
                    WHERE id=?
                    """,
                    (attempts, status_code, last_error, current, row_id),
                )
                conn.commit()
                stats["blocked"] += 1
                logger.error("row %s blocked (HTTP %d)", row_id, status_code)
                continue

            if status_code in (408, 429) or status_code >= 500:
                retry_after = None
                if status_code in (429, 503):
                    retry_after = _parse_retry_after(
                        _header_get(headers, "Retry-After"), current
                    )
                delay = compute_backoff(
                    attempts, retry_after=retry_after, jitter=jitter, key=key
                )
                conn.execute(
                    """
                    UPDATE outbox
                    SET state='pending', attempts=?, next_attempt_at=?, last_status=?,
                        last_error=?, receipt_json=NULL, updated_at=?
                    WHERE id=?
                    """,
                    (attempts, current + delay, status_code, last_error, current, row_id),
                )
                conn.commit()
                stats["retried"] += 1
                logger.warning("row %s retry in %.2fs: HTTP %d", row_id, delay, status_code)
                continue

            # All other 4xx (and unexpected redirects/status) are terminal.
            conn.execute(
                """
                UPDATE outbox
                SET state='terminal', attempts=?, next_attempt_at=NULL, last_status=?,
                    last_error=?, updated_at=?
                WHERE id=?
                """,
                (attempts, status_code, last_error, current, row_id),
            )
            conn.commit()
            stats["terminal"] += 1
            logger.error("row %s terminal: HTTP %d", row_id, status_code)
        return stats
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _status_payload() -> dict[str, Any]:
    path = default_outbox_path()
    api_url, token = _api_config()
    conn = _connect(path)
    try:
        counts = {state: 0 for state in VALID_STATES}
        for row in conn.execute("SELECT state, COUNT(*) AS c FROM outbox GROUP BY state"):
            counts[row["state"]] = int(row["c"])
        due = conn.execute(
            "SELECT COUNT(*) AS c FROM outbox WHERE state='pending' AND next_attempt_at IS NOT NULL AND next_attempt_at <= ?",
            (time.time(),),
        ).fetchone()["c"]
        blocked_rows = conn.execute(
            "SELECT id, kind, idempotency_key, last_status, last_error, updated_at FROM outbox WHERE state='blocked' ORDER BY id"
        ).fetchall()
        return {
            "outbox_path": path,
            "configured": bool(api_url and token),
            "counts": counts,
            "pending_due": int(due),
            "blocked": [dict(r) for r in blocked_rows],
        }
    finally:
        conn.close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Ledger thin client outbox worker")
    sub = parser.add_subparsers(dest="command", required=True)

    worker = sub.add_parser("worker", help="run delivery worker")
    mode = worker.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="process due rows once")
    mode.add_argument("--loop", action="store_true", help="run continuously")
    worker.add_argument("--interval", type=float, default=60.0, help="loop interval seconds")
    worker.add_argument("--timeout", type=float, default=5.0, help="per-request timeout seconds")

    sub.add_parser("status", help="show outbox status")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.command == "status":
        print(json.dumps(_status_payload(), ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    if args.command == "worker":
        if args.loop:
            try:
                while True:
                    stats = run_worker_once(timeout=args.timeout)
                    print(json.dumps(stats, ensure_ascii=False, sort_keys=True), flush=True)
                    time.sleep(max(0.0, args.interval))
            except KeyboardInterrupt:
                logger.info("worker loop interrupted")
                return 0
        stats = run_worker_once(timeout=args.timeout)
        print(json.dumps(stats, ensure_ascii=False, sort_keys=True))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())