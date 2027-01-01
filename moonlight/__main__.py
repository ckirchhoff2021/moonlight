"""Module entrypoint for `python -m moonlight`."""

from __future__ import annotations

import argparse
import sys

from rich.console import Console


def _fallback_main(argv: list[str] | None = None) -> int:
    """Minimal read-only M0 entrypoint before `moonlight.cli.app` is installed."""
    parser = argparse.ArgumentParser(prog="moonlight")
    sub = parser.add_subparsers(dest="command")
    doctor_parser = sub.add_parser("doctor", help="Run read-only environment diagnostics")
    doctor_parser.add_argument("--json", action="store_true", help="Output JSON report")
    doctor_parser.add_argument(
        "--no-probe-clis",
        action="store_true",
        help="Skip running external CLI version subprocesses",
    )

    args = parser.parse_args(argv)
    if args.command == "doctor":
        from moonlight.capabilities.doctor import format_doctor_report, run_doctor

        report = run_doctor(probe_clis=not args.no_probe_clis)
        if args.json:
            sys.stdout.write(report.model_dump_json(indent=2) + "\n")
        else:
            Console().print(format_doctor_report(report), markup=False)
        return 0 if report.ok else 1

    parser.print_help()
    return 0


def main() -> None:
    try:
        from moonlight.cli.app import main as cli_main
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("moonlight.cli"):
            raise SystemExit(_fallback_main()) from None
        raise
    cli_main()


if __name__ == "__main__":
    main()
