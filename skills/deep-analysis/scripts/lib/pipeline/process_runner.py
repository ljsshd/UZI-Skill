"""Small process scheduler used to enforce hard fetcher timeouts."""
from __future__ import annotations

import multiprocessing as mp
import random
import time
from dataclasses import dataclass, field
from multiprocessing.connection import wait
from typing import Any, Callable


@dataclass(frozen=True)
class ProcessJob:
    key: str
    target: Callable[..., Any]
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    timeout_sec: float = 120.0
    serial_group: str | None = None
    # 2026-12-01 · 按源分流：限流通道（mx / xueqiu / push2 / search / None）。
    # lane=None 表示不限流。通道限流只约束“同时在跑”的 job 数，与
    # serial_group 正交——两个约束同时满足才允许启动。
    lane: str | None = None


@dataclass(frozen=True)
class ProcessOutcome:
    key: str
    value: Any = None
    error: str | None = None
    timed_out: bool = False


def _process_entry(conn, target, args, kwargs) -> None:
    try:
        conn.send((True, target(*args, **kwargs), None))
    except BaseException as exc:
        try:
            conn.send((False, None, f"{type(exc).__name__}: {str(exc)[:300]}"))
        except BaseException:
            pass
    finally:
        conn.close()


def _terminate(process) -> None:
    if process.is_alive():
        process.terminate()
        process.join(timeout=1.0)
    if process.is_alive() and hasattr(process, "kill"):
        process.kill()
        process.join(timeout=1.0)


def run_process_jobs(
    jobs: list[ProcessJob],
    *,
    max_workers: int,
    overall_timeout: float,
    on_outcome: Callable[[ProcessOutcome], None] | None = None,
    lane_limits: dict[str, int] | None = None,
    lane_min_interval_sec: dict[str, float] | None = None,
    lane_jitter_sec: float = 0.5,
) -> list[ProcessOutcome]:
    """Run picklable callables in child processes that can be terminated.

    lane_limits: {lane: max concurrent jobs} · 不传则不限流.
    lane_min_interval_sec: {lane: min seconds between launches} · 同一通道
    两次启动之间至少间隔该秒数，另加 0–lane_jitter_sec 随机抖动。
    """
    if max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    if overall_timeout <= 0:
        raise ValueError("overall_timeout must be > 0")
    keys = [job.key for job in jobs]
    if len(keys) != len(set(keys)):
        raise ValueError("process job keys must be unique")

    ctx = mp.get_context("spawn")
    pending = list(jobs)
    active: dict[str, tuple[ProcessJob, Any, Any, float]] = {}
    outcomes: list[ProcessOutcome] = []
    started = time.monotonic()
    # 2026-12-01 · 按通道限流：同一通道下次最早可启动时间（monotonic 秒）
    lane_next_allowed: dict[str, float] = {}

    def record(outcome: ProcessOutcome) -> None:
        outcomes.append(outcome)
        if on_outcome is not None:
            on_outcome(outcome)

    def _lane_ok(job: ProcessJob, now: float) -> bool:
        """通道限流检查：并发上限 + 最小启动间隔."""
        lane = job.lane
        if not lane:
            return True
        if lane_limits:
            limit = lane_limits.get(lane)
            if limit is not None:
                running = sum(
                    1 for j, _p, _c, _s in active.values() if j.lane == lane
                )
                if running >= limit:
                    return False
        if lane_min_interval_sec:
            interval = lane_min_interval_sec.get(lane)
            if interval is not None and now < lane_next_allowed.get(lane, 0.0):
                return False
        return True

    def launch_available() -> None:
        active_groups = {
            job.serial_group
            for job, _process, _conn, _started in active.values()
            if job.serial_group
        }
        while pending and len(active) < max_workers:
            now = time.monotonic()
            selected = next(
                (
                    index
                    for index, job in enumerate(pending)
                    if (not job.serial_group or job.serial_group not in active_groups)
                    and _lane_ok(job, now)
                ),
                None,
            )
            if selected is None:
                return
            job = pending.pop(selected)
            parent_conn, child_conn = ctx.Pipe(duplex=False)
            process = ctx.Process(
                target=_process_entry,
                args=(child_conn, job.target, job.args, job.kwargs),
                name=f"uzi-fetch-{job.key}",
            )
            process.start()
            child_conn.close()
            active[job.key] = (job, process, parent_conn, time.monotonic())
            if job.serial_group:
                active_groups.add(job.serial_group)
            # 通道最小间隔：记录该通道下次最早启动时间（间隔 + 随机抖动）
            if job.lane and lane_min_interval_sec and job.lane in lane_min_interval_sec:
                lane_next_allowed[job.lane] = (
                    time.monotonic()
                    + lane_min_interval_sec[job.lane]
                    + random.uniform(0, lane_jitter_sec)
                )

    try:
        while pending or active:
            launch_available()
            now = time.monotonic()
            if not active:
                # 全部待启动 job 都被通道间隔挡住（或 pending 已空）：
                # 老代码此处会因 min() 空序列抛错。先守 overall 超时，
                # 未超时则短睡等待间隔过去。
                if not pending:
                    break
                if now - started >= overall_timeout:
                    for job in pending:
                        record(ProcessOutcome(key=job.key, error="overall timeout before start", timed_out=True))
                    pending.clear()
                    break
                time.sleep(0.05)
                continue
            overall_remaining = overall_timeout - (now - started)
            if overall_remaining <= 0:
                for key, (_job, process, conn, _job_started) in list(active.items()):
                    _terminate(process)
                    conn.close()
                    record(ProcessOutcome(key=key, error="overall timeout", timed_out=True))
                for job in pending:
                    record(ProcessOutcome(key=job.key, error="overall timeout before start", timed_out=True))
                active.clear()
                pending.clear()
                break

            nearest_job_timeout = min(
                job.timeout_sec - (now - job_started)
                for job, _process, _conn, job_started in active.values()
            )
            poll_timeout = max(0.0, min(0.05, overall_remaining, nearest_job_timeout))
            ready = wait([item[2] for item in active.values()], timeout=poll_timeout) if active else []

            for conn in ready:
                key = next(key for key, item in active.items() if item[2] is conn)
                job, process, _conn, _job_started = active.pop(key)
                try:
                    ok, value, error = conn.recv()
                except (EOFError, OSError) as exc:
                    ok, value, error = False, None, f"worker pipe failed: {type(exc).__name__}: {exc}"
                finally:
                    conn.close()
                    process.join(timeout=1.0)
                    if process.is_alive():
                        _terminate(process)
                record(ProcessOutcome(key=job.key, value=value if ok else None, error=error))

            now = time.monotonic()
            for key, (job, process, conn, job_started) in list(active.items()):
                if now - job_started >= job.timeout_sec:
                    _terminate(process)
                    conn.close()
                    active.pop(key)
                    record(
                        ProcessOutcome(
                            key=key,
                            error=f"fetcher timeout > {job.timeout_sec:g}s",
                            timed_out=True,
                        )
                    )
    finally:
        for _key, (_job, process, conn, _job_started) in active.items():
            _terminate(process)
            conn.close()

    return outcomes
