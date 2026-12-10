"""Worker subcommands for the ICPE CLI (`icpe worker ...`)."""

from __future__ import annotations

import argparse
import asyncio
import http.client
import logging
import sys
import urllib.error
import urllib.request

WORKER_NAMES: tuple[str, ...] = (
    "wp-sync",
    "wp-media-sync",
    "media-process",
    "media-retention",
    "workflow-coordinator",
    "all",
)
DEFAULT_DRAIN_TIMEOUT_SECONDS = 30.0


def register_worker_subcommands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    worker_parser = commands.add_parser("worker", help="Run or probe ICPE background workers.")
    worker_sub = worker_parser.add_subparsers(dest="worker_command", required=True)

    run_parser = worker_sub.add_parser("run", help="Run a supervised ICPE worker process.")
    run_parser.add_argument(
        "name",
        choices=list(WORKER_NAMES),
        help="Worker to execute (`all` is restricted to development/test environments).",
    )
    run_parser.add_argument(
        "--poll-interval",
        type=float,
        default=None,
        help="Override worker polling interval in seconds.",
    )
    run_parser.add_argument(
        "--drain-timeout",
        type=float,
        default=DEFAULT_DRAIN_TIMEOUT_SECONDS,
        help="Maximum seconds to wait for in-flight tasks during shutdown (default: 30).",
    )
    run_parser.add_argument(
        "--health-host",
        default="127.0.0.1",
        help="Bind host for /livez and /readyz HTTP probes (default: 127.0.0.1).",
    )
    run_parser.add_argument(
        "--health-port",
        type=int,
        default=8081,
        help="Bind port for /livez and /readyz HTTP probes; set 0 for ephemeral or -1 to disable.",
    )
    run_parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Python logging level (default: INFO).",
    )

    hc_parser = worker_sub.add_parser(
        "healthcheck", help="Check worker /livez or /readyz HTTP endpoint."
    )
    hc_parser.add_argument(
        "--url",
        default="http://127.0.0.1:8081/readyz",
        help="Probe URL (default: http://127.0.0.1:8081/readyz).",
    )
    hc_parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="HTTP request timeout in seconds (default: 3.0).",
    )


def run_healthcheck(*, url: str, timeout: float = 3.0) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 0 if 200 <= resp.status < 300 else 1
    except (
        urllib.error.URLError,
        urllib.error.HTTPError,
        http.client.HTTPException,
        OSError,
        ValueError,
    ):
        return 1


def handle_worker_command(args: argparse.Namespace) -> int:
    if args.worker_command == "healthcheck":
        return run_healthcheck(url=args.url, timeout=args.timeout)

    if args.worker_command == "run":
        import icpe.repositories  # noqa: F401
        from icpe.workers.runner import WorkerRunner

        logging.basicConfig(
            level=getattr(logging, args.log_level),
            format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        )
        health_port = None if args.health_port < 0 else args.health_port
        try:
            runner = WorkerRunner(
                worker_name=args.name,
                poll_interval_seconds=args.poll_interval,
                drain_timeout_seconds=args.drain_timeout,
                health_host=args.health_host,
                health_port=health_port,
            )
            asyncio.run(runner.run())
            return 0
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2

    return 2
