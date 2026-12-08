"""Command line entry point for ICPE operator tasks."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import stat
import sys
from collections.abc import Sequence

from icpe.cli.worker import handle_worker_command, register_worker_subcommands
from icpe.db.session import dispose_engine
from icpe.services.operator_auth_service import OperatorAuthError, OperatorAuthService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="icpe")
    commands = parser.add_subparsers(dest="command", required=True)
    auth = commands.add_parser("auth", help="Internal authentication operator commands")
    sub = auth.add_subparsers(dest="auth_command", required=True)
    bootstrap = sub.add_parser("bootstrap-admin", help="Create the initial tenant owner")
    bootstrap.add_argument("--email", required=True)
    bootstrap.add_argument("--tenant-id", required=True)
    bootstrap.add_argument("--tenant-name", required=True)
    bootstrap.add_argument("--display-name")
    bootstrap.add_argument("--ensure", action="store_true")
    _add_password_source(bootstrap)
    reset = sub.add_parser("reset-password", help="Reset a user's password")
    reset.add_argument("--email", required=True)
    reset.add_argument("--operator", required=True)
    reset.add_argument("--reason", required=True)
    reset.add_argument("--no-must-change-password", action="store_true")
    _add_password_source(reset)
    register_worker_subcommands(commands)
    return parser


def _add_password_source(parser: argparse.ArgumentParser) -> None:
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--password-stdin", action="store_true")
    source.add_argument("--password-file")


def _ensure_safe_password_source(args: argparse.Namespace) -> None:
    if args.password_stdin and sys.stdin.isatty():
        raise ValueError(
            "--password-stdin cannot be used from an interactive terminal; "
            "omit --password-stdin to use the masked prompt."
        )


def _read_password(args: argparse.Namespace, *, prompt_prefix: str = "") -> str:
    if args.password_stdin:
        _ensure_safe_password_source(args)
        password = sys.stdin.readline().rstrip("\r\n")
    elif args.password_file:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(args.password_file, flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("Password file must be a regular file.")
            if stat.S_IMODE(st.st_mode) & 0o077:
                raise ValueError("Password file permissions must restrict access to its owner.")
        except Exception:
            os.close(fd)
            raise
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            password = handle.read().rstrip("\r\n")
    else:
        label = f"{prompt_prefix}Password: " if prompt_prefix else "Password: "
        confirm_label = (
            f"Confirm {prompt_prefix.lower()}password: " if prompt_prefix else "Confirm password: "
        )
        password = getpass.getpass(label)
        confirmation = getpass.getpass(confirm_label)
        if password != confirmation:
            raise ValueError("Passwords do not match.")
    if not password:
        raise ValueError("Password cannot be empty.")
    return password


async def _run(args: argparse.Namespace) -> str:
    password: str | None = None
    try:
        async with OperatorAuthService() as service:
            if args.auth_command == "bootstrap-admin":
                state = await service.inspect_bootstrap_admin(
                    email=args.email,
                    tenant_id=args.tenant_id,
                    tenant_name=args.tenant_name,
                    ensure=args.ensure,
                )
                if state == "noop_ensured":
                    return "Admin ensured."
                password = _read_password(args)
                result = await service.bootstrap_admin(
                    email=args.email,
                    tenant_id=args.tenant_id,
                    tenant_name=args.tenant_name,
                    display_name=args.display_name,
                    password=password,
                    ensure=args.ensure,
                )
                return "Admin ensured." if result.ensured else "Admin bootstrapped."
            password = _read_password(args, prompt_prefix="New ")
            reset_result = await service.reset_password(
                email=args.email,
                operator=args.operator,
                reason=args.reason,
                new_password=password,
                must_change_password=not args.no_must_change_password,
            )
            return f"Password reset completed. Revoked sessions: {reset_result.revoked_sessions}."
    finally:
        password = None
        del password
        await dispose_engine()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "worker":
        return handle_worker_command(args)
    try:
        _ensure_safe_password_source(args)
        message = asyncio.run(_run(args))
    except (OperatorAuthError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("Operator authentication command failed.", file=sys.stderr)
        return 1
    print(message)
    return 0


__all__ = ["build_parser", "main"]
