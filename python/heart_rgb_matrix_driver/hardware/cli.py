"""Console entrypoint for installed RP1 hardware ownership."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from .contract import hardware_contract
from .diagnostics import main as diagnostics_main
from .install import (
    INSTALL_PREFIX,
    ServiceManager,
    install_hardware,
    render_plan,
    uninstall_hardware,
    verify_installed_build,
)
from .qualification import main as qualification_main


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install and qualify heart-rgb-matrix-driver hardware assets."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    install_parser = subparsers.add_parser("install")
    install_parser.add_argument("--root", type=Path, default=Path("/"))
    install_parser.add_argument("--execute", action="store_true")
    install_parser.add_argument("--build", action="store_true")
    install_parser.add_argument(
        "--service-manager",
        type=ServiceManager,
        choices=tuple(ServiceManager),
        default=ServiceManager.NONE,
    )
    install_parser.add_argument("--scanner-executable", type=Path)
    uninstall_parser = subparsers.add_parser("uninstall")
    uninstall_parser.add_argument("--root", type=Path, default=Path("/"))
    uninstall_parser.add_argument("--execute", action="store_true")
    verify_parser = subparsers.add_parser("verify-install")
    verify_parser.add_argument(
        "--install-root",
        type=Path,
        default=Path("/") / INSTALL_PREFIX,
    )
    subparsers.add_parser("contract")
    subparsers.add_parser("gpio-diagnostic", add_help=False)
    subparsers.add_parser("qualify-totem3", add_help=False)
    args, delegated_args = parser.parse_known_args(argv)
    if args.command not in {"gpio-diagnostic", "qualify-totem3"} and delegated_args:
        parser.error(f"unrecognized arguments: {' '.join(delegated_args)}")
    if args.command == "install":
        scanner_executable = args.scanner_executable or _installed_scanner_path()
        plan = install_hardware(
            args.root,
            execute=args.execute,
            build=args.build,
            service_manager=args.service_manager,
            scanner_executable=scanner_executable,
        )
        print(render_plan(plan))
        return 0
    if args.command == "gpio-diagnostic":
        return diagnostics_main(delegated_args)
    if args.command == "uninstall":
        print(
            uninstall_hardware(
                args.root,
                execute=args.execute,
            )
        )
        return 0
    if args.command == "verify-install":
        print(json.dumps(verify_installed_build(args.install_root), indent=2, sort_keys=True))
        return 0
    if args.command == "contract":
        print(json.dumps(hardware_contract().as_dict(), indent=2, sort_keys=True))
        return 0
    if args.command == "qualify-totem3":
        return qualification_main(delegated_args)
    raise AssertionError(args.command)


def _installed_scanner_path() -> Path:
    executable = shutil.which("heart-rgb-scanner")
    if executable is None:
        raise RuntimeError(
            "Could not resolve the installed heart-rgb-scanner console script; "
            "pass --scanner-executable with its absolute path."
        )
    return Path(executable)


if __name__ == "__main__":
    sys.exit(main())
