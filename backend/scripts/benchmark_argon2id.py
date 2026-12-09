"""Standalone reference benchmark for BoundedArgon2idHasher (AUTH-08-T3).

Measures Argon2id hash/verify latency, concurrency=1/4/8/24 behavior, RSS memory,
CPU utilization, and host/cgroup resource limits using the exact production defaults
without requiring PostgreSQL or Redis.

Note: Results are REFERENCE ENVIRONMENT measurements only, not production
target-container sign-off unless executed inside a container with verified target
CPU/memory cgroup limits.

Reproducible invocation (from `backend/`):
    uv run python scripts/benchmark_argon2id.py
    uv run python scripts/benchmark_argon2id.py --iterations 100 --concurrency-rounds 20
    uv run python scripts/benchmark_argon2id.py --format json
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import json
import math
import os
import platform
import resource
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# Allow running directly (`python scripts/benchmark_argon2id.py`) without editable install.
_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from icpe.security.passwords import (  # noqa: E402
    BoundedArgon2idHasher,
    PasswordHasherOverloadedError,
)

# Exact production defaults from `icpe.config.Settings` (do not tune here).
PROD_MEMORY_COST_KIB = 19456
PROD_TIME_COST = 2
PROD_PARALLELISM = 1
PROD_MAX_CONCURRENCY = 4
PROD_QUEUE_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class LatencySummary:
    """Latency and throughput metrics for a benchmark phase."""

    count: int
    succeeded: int
    overloaded_503: int
    other_errors: int
    wall_time_s: float
    cpu_time_s: float
    effective_cpu_cores: float
    throughput_ops_per_sec: float
    min_ms: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    mean_ms: float
    max_ms: float


def _read_text_if_exists(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_cpu_model() -> str:
    cpuinfo = _read_text_if_exists(Path("/proc/cpuinfo"))
    if not cpuinfo:
        return platform.processor() or "unknown"
    for line in cpuinfo.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        if key.strip().lower() in {"model name", "hardware", "processor"} and value.strip():
            return value.strip()
    return platform.processor() or "unknown"


def _read_proc_status_kib() -> dict[str, int | None]:
    status_text = _read_text_if_exists(Path("/proc/self/status"))
    result: dict[str, int | None] = {"vm_rss_kib": None, "vm_hwm_kib": None}
    if not status_text:
        return result
    for line in status_text.splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                result["vm_rss_kib"] = int(parts[1])
        elif line.startswith("VmHWM:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                result["vm_hwm_kib"] = int(parts[1])
    return result


def _read_max_rss_kib() -> int:
    # On Linux, ru_maxrss is reported in KiB.
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def _read_cgroup_limits() -> dict[str, Any]:
    v2_cpu_max = _read_text_if_exists(Path("/sys/fs/cgroup/cpu.max"))
    v2_mem_max = _read_text_if_exists(Path("/sys/fs/cgroup/memory.max"))
    v2_mem_cur = _read_text_if_exists(Path("/sys/fs/cgroup/memory.current"))

    v1_cpu_quota = _read_text_if_exists(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"))
    v1_cpu_period = _read_text_if_exists(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
    v1_mem_limit = _read_text_if_exists(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))

    version = "none"
    if v2_cpu_max is not None or v2_mem_max is not None:
        version = "v2"
    elif v1_cpu_quota is not None or v1_mem_limit is not None:
        version = "v1"

    return {
        "cgroup_version": version,
        "v2": {
            "cpu_max": v2_cpu_max,
            "memory_max": v2_mem_max,
            "memory_current": v2_mem_cur,
        },
        "v1": {
            "cpu_cfs_quota_us": v1_cpu_quota,
            "cpu_cfs_period_us": v1_cpu_period,
            "memory_limit_in_bytes": v1_mem_limit,
        },
    }


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (len(sorted_values) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return sorted_values[low]
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def _summarize_latencies(
    latencies_ms: list[float],
    *,
    succeeded: int,
    overloaded_503: int,
    other_errors: int,
    wall_time_s: float,
    cpu_time_s: float,
) -> LatencySummary:
    ordered = sorted(latencies_ms)
    total = len(ordered)
    safe_wall = max(wall_time_s, 1e-9)
    return LatencySummary(
        count=total,
        succeeded=succeeded,
        overloaded_503=overloaded_503,
        other_errors=other_errors,
        wall_time_s=round(wall_time_s, 4),
        cpu_time_s=round(cpu_time_s, 4),
        effective_cpu_cores=round(cpu_time_s / safe_wall, 3),
        throughput_ops_per_sec=round(succeeded / safe_wall, 2),
        min_ms=round(ordered[0], 3) if ordered else 0.0,
        p50_ms=round(_percentile(ordered, 50.0), 3),
        p95_ms=round(_percentile(ordered, 95.0), 3),
        p99_ms=round(_percentile(ordered, 99.0), 3),
        mean_ms=round(statistics.fmean(ordered), 3) if ordered else 0.0,
        max_ms=round(ordered[-1], 3) if ordered else 0.0,
    )


async def _measure_sequential_hash(
    hasher: BoundedArgon2idHasher,
    *,
    iterations: int,
) -> tuple[LatencySummary, str]:
    latencies_ms: list[float] = []
    last_hash = ""
    cpu_start = os.times()
    wall_start = time.perf_counter()
    for i in range(iterations):
        t0 = time.perf_counter()
        last_hash = await hasher.hash_password(f"BenchPass!{i:04d}_Secure")
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    wall_time_s = time.perf_counter() - wall_start
    cpu_end = os.times()
    cpu_time_s = (cpu_end.user - cpu_start.user) + (cpu_end.system - cpu_start.system)
    return (
        _summarize_latencies(
            latencies_ms,
            succeeded=iterations,
            overloaded_503=0,
            other_errors=0,
            wall_time_s=wall_time_s,
            cpu_time_s=cpu_time_s,
        ),
        last_hash,
    )


async def _measure_concurrent_verify(
    hasher: BoundedArgon2idHasher,
    *,
    encoded_hash: str,
    password: str,
    batch_size: int,
    rounds: int,
) -> LatencySummary:
    latencies_ms: list[float] = []
    succeeded = 0
    overloaded_503 = 0
    other_errors = 0

    async def _one_verify() -> tuple[float, str]:
        t0 = time.perf_counter()
        try:
            ok = await hasher.verify_password(password, encoded_hash)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return elapsed_ms, "ok" if ok else "err"
        except PasswordHasherOverloadedError:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return elapsed_ms, "503"
        except Exception:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return elapsed_ms, "err"

    cpu_start = os.times()
    wall_start = time.perf_counter()
    for _ in range(rounds):
        outcomes = await asyncio.gather(*(_one_verify() for _ in range(batch_size)))
        for elapsed_ms, status in outcomes:
            latencies_ms.append(elapsed_ms)
            if status == "ok":
                succeeded += 1
            elif status == "503":
                overloaded_503 += 1
            else:
                other_errors += 1
    wall_time_s = time.perf_counter() - wall_start
    cpu_end = os.times()
    cpu_time_s = (cpu_end.user - cpu_start.user) + (cpu_end.system - cpu_start.system)

    return _summarize_latencies(
        latencies_ms,
        succeeded=succeeded,
        overloaded_503=overloaded_503,
        other_errors=other_errors,
        wall_time_s=wall_time_s,
        cpu_time_s=cpu_time_s,
    )


async def run_benchmark(
    *,
    iterations: int,
    concurrency_rounds: int,
    warmup: int,
    overload_concurrency: int,
) -> dict[str, Any]:
    """Execute the full Argon2id reference benchmark and return structured metrics."""
    baseline_status = _read_proc_status_kib()
    baseline_max_rss_kib = _read_max_rss_kib()

    hasher = BoundedArgon2idHasher(
        memory_cost_kib=PROD_MEMORY_COST_KIB,
        time_cost=PROD_TIME_COST,
        parallelism=PROD_PARALLELISM,
        max_concurrency=PROD_MAX_CONCURRENCY,
        queue_timeout_seconds=PROD_QUEUE_TIMEOUT_SECONDS,
    )
    try:
        sample_password = "BenchPass!0000_Secure"
        sample_hash = await hasher.hash_password(sample_password)
        for _ in range(warmup):
            await hasher.verify_password(sample_password, sample_hash)

        seq_hash_summary, _ = await _measure_sequential_hash(hasher, iterations=iterations)
        seq_verify_summary = await _measure_concurrent_verify(
            hasher,
            encoded_hash=sample_hash,
            password=sample_password,
            batch_size=1,
            rounds=iterations,
        )
        conc4_verify_summary = await _measure_concurrent_verify(
            hasher,
            encoded_hash=sample_hash,
            password=sample_password,
            batch_size=4,
            rounds=concurrency_rounds,
        )
        queue8_verify_summary = await _measure_concurrent_verify(
            hasher,
            encoded_hash=sample_hash,
            password=sample_password,
            batch_size=8,
            rounds=max(1, concurrency_rounds // 4),
        )
        overload24_verify_summary = await _measure_concurrent_verify(
            hasher,
            encoded_hash=sample_hash,
            password=sample_password,
            batch_size=overload_concurrency,
            rounds=1,
        )

        # Wait briefly if any background callback is settling, then verify permit recovery.
        await asyncio.sleep(0)
        sem = hasher._get_semaphore()
        permits_after = sem._value
        permits_recovered = permits_after == PROD_MAX_CONCURRENCY

        post_status = _read_proc_status_kib()
        peak_max_rss_kib = _read_max_rss_kib()
    finally:
        await hasher.aclose()

    return {
        "measurement_classification": "REFERENCE ENVIRONMENT (NOT TARGET-CONTAINER SIGN-OFF)",
        "parameters": {
            "memory_cost_kib": PROD_MEMORY_COST_KIB,
            "time_cost": PROD_TIME_COST,
            "parallelism": PROD_PARALLELISM,
            "max_concurrency": PROD_MAX_CONCURRENCY,
            "queue_timeout_seconds": PROD_QUEUE_TIMEOUT_SECONDS,
            "theoretical_argon2_arena_mib_per_worker": round(
                (PROD_MEMORY_COST_KIB * PROD_MAX_CONCURRENCY) / 1024.0, 2
            ),
        },
        "environment": {
            "os": platform.platform(),
            "kernel": platform.release(),
            "architecture": platform.machine(),
            "python_version": platform.python_version(),
            "argon2_cffi_version": importlib.metadata.version("argon2-cffi"),
            "cpu_count": os.cpu_count(),
            "cpu_model": _read_cpu_model(),
            "cgroup": _read_cgroup_limits(),
        },
        "memory_kib": {
            "baseline_vm_rss_kib": baseline_status["vm_rss_kib"],
            "baseline_ru_maxrss_kib": baseline_max_rss_kib,
            "peak_vm_hwm_kib": post_status["vm_hwm_kib"],
            "peak_ru_maxrss_kib": peak_max_rss_kib,
            "post_workload_vm_rss_kib": post_status["vm_rss_kib"],
            "rss_growth_kib": (
                (post_status["vm_rss_kib"] - baseline_status["vm_rss_kib"])
                if post_status["vm_rss_kib"] is not None
                and baseline_status["vm_rss_kib"] is not None
                else None
            ),
        },
        "workloads": {
            "sequential_hash_c1": asdict(seq_hash_summary),
            "sequential_verify_c1": asdict(seq_verify_summary),
            "concurrent_verify_c4": asdict(conc4_verify_summary),
            "queued_verify_c8": asdict(queue8_verify_summary),
            "overload_verify_c24": asdict(overload24_verify_summary),
        },
        "permit_recovery": {
            "expected_permits": PROD_MAX_CONCURRENCY,
            "observed_permits_after_overload": permits_after,
            "recovered": permits_recovered,
        },
    }


def _print_summary(report: dict[str, Any]) -> None:
    env = report["environment"]
    mem = report["memory_kib"]
    workloads = report["workloads"]
    permits = report["permit_recovery"]

    print(f"=== Argon2id Reference Benchmark: {report['measurement_classification']} ===")
    print(
        f"Environment: {env['os']} | Python {env['python_version']} | "
        f"argon2-cffi {env['argon2_cffi_version']} | CPUs={env['cpu_count']} ({env['cpu_model']})"
    )
    print(f"Cgroup: version={env['cgroup']['cgroup_version']} | v2={env['cgroup']['v2']}")
    print(
        f"Memory (KiB): baseline_rss={mem['baseline_vm_rss_kib']} | "
        f"peak_maxrss={mem['peak_ru_maxrss_kib']} | "
        f"post_rss={mem['post_workload_vm_rss_kib']} | delta={mem['rss_growth_kib']}"
    )
    for name, metrics in workloads.items():
        print(
            f"  {name}: n={metrics['count']} ok={metrics['succeeded']} "
            f"503={metrics['overloaded_503']} | "
            f"p50={metrics['p50_ms']}ms p95={metrics['p95_ms']}ms p99={metrics['p99_ms']}ms "
            f"mean={metrics['mean_ms']}ms max={metrics['max_ms']}ms | "
            f"tput={metrics['throughput_ops_per_sec']} ops/s | "
            f"cores={metrics['effective_cpu_cores']}"
        )
    print(
        f"Permit recovery: {permits['observed_permits_after_overload']}/"
        f"{permits['expected_permits']} (recovered={permits['recovered']})"
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run standalone Argon2id reference benchmark for BoundedArgon2idHasher."
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=100,
        help="Sequential hash/verify iterations (default: 100).",
    )
    parser.add_argument(
        "--concurrency-rounds",
        type=int,
        default=20,
        help="Number of concurrency=4 rounds (default: 20).",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=5,
        help="Warmup verify iterations before timing (default: 5).",
    )
    parser.add_argument(
        "--overload-concurrency",
        type=int,
        default=24,
        help="Concurrent requests for overload/permit-recovery check (default: 24).",
    )
    parser.add_argument(
        "--format",
        choices=("both", "json", "summary"),
        default="both",
        help="Output format (default: both).",
    )
    args = parser.parse_args()
    if args.iterations < 1 or args.concurrency_rounds < 1 or args.warmup < 0:
        parser.error("iterations and concurrency-rounds must be >= 1; warmup must be >= 0.")
    if args.overload_concurrency < 1:
        parser.error("overload-concurrency must be >= 1.")
    return args


def main() -> None:
    args = _parse_args()
    report = asyncio.run(
        run_benchmark(
            iterations=args.iterations,
            concurrency_rounds=args.concurrency_rounds,
            warmup=args.warmup,
            overload_concurrency=args.overload_concurrency,
        )
    )
    if args.format in ("both", "summary"):
        _print_summary(report)
    if args.format == "both":
        print("\n--- JSON ---")
    if args.format in ("both", "json"):
        print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
