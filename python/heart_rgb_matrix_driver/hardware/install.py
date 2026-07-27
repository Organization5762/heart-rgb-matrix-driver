"""Plan and install the packaged RP1 hardware boundary."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from enum import StrEnum
from importlib.metadata import distribution
from pathlib import Path
from typing import Any, Final, Protocol, cast

from ._system import CommandRunner, require_pi5_hardware, require_root, run_command
from .contract import hardware_contract
from .resources import assets, iter_asset_files

INSTALL_PREFIX: Final[Path] = Path("usr/lib/heart-rgb-matrix-driver")
MANIFEST_NAME: Final[str] = "install-manifest.json"
MODULES_LOAD_PATH: Final[Path] = Path("etc/modules-load.d/rp1-hub75.conf")
UDEV_RULE_PATH: Final[Path] = Path("etc/udev/rules.d/99-rp1-hub75.rules")
SYSTEMD_UNIT_PATH: Final[Path] = Path("etc/systemd/system/heart-rgb-matrix-scanner.service")
SUPERVISOR_PATH: Final[Path] = Path("etc/supervisor/conf.d/heart-rgb-matrix-scanner.conf")
LEGACY_HEART_SUPERVISOR_PATH: Final[Path] = Path("etc/supervisor/conf.d/heart-totem.conf")
SCANNER_ENV_PATH: Final[Path] = Path("etc/heart-rgb-matrix-driver/scanner.env")
INSTALL_STATE_PATH: Final[Path] = Path("var/lib/heart-rgb-matrix-driver/install-state.json")
BACKUP_ROOT: Final[Path] = Path("var/lib/heart-rgb-matrix-driver/backups")
HELPER_SOURCES: Final[tuple[str, ...]] = (
    "rp1_core1_launch_mem",
    "rp1_hub75_publish_frame",
    "rp1_sram_counter",
    "rp1_sram_dump",
    "rp1_sram_poke32",
    "rp1_sram_read32",
)
PAYLOAD_SOURCES: Final[tuple[str, ...]] = (
    "rp1_core1_launch_fwcall.s",
    "scanner_pwm6.s",
    "scanner_pwm8.s",
    "scanner_pwm11.s",
)
BUILT_OUTPUTS: Final[tuple[Path, ...]] = (
    Path("assets/kernel/rp1-hub75.ko"),
    *(Path("bin") / helper_name for helper_name in HELPER_SOURCES),
    *(Path("assets/scanner") / f"{Path(source).stem}.bin" for source in PAYLOAD_SOURCES),
)


class ServiceManager(StrEnum):
    NONE = "none"
    SYSTEMD = "systemd"
    SUPERVISOR = "supervisor"


@dataclass(frozen=True, slots=True)
class PlannedFile:
    source: str
    destination: str
    sha256: str


@dataclass(frozen=True, slots=True)
class InstallPlan:
    root: str
    package_origin: str
    package_version: str
    install_state_path: str
    backup_root: str
    scanner_executable: str
    service_manager: str
    assets: tuple[PlannedFile, ...]
    managed_files: tuple[PlannedFile, ...]
    build_commands: tuple[tuple[str, ...], ...]
    rollback_commands: tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class InstalledFile:
    destination: str
    backup: str | None


@dataclass(frozen=True, slots=True)
class RuntimeState:
    module_loaded: bool
    service_enabled: bool
    service_active: bool


class HardwareController(Protocol):
    def capture(self, service_manager: ServiceManager) -> RuntimeState: ...

    def activate(self, service_manager: ServiceManager) -> None: ...

    def deactivate(self, service_manager: ServiceManager) -> None: ...

    def restore(self, service_manager: ServiceManager, state: RuntimeState) -> None: ...


class SimulatedHardwareController:
    """Explicit hardware-free controller for transactional qualification."""

    def __init__(
        self,
        state: RuntimeState,
        *,
        fail_activation: bool = False,
    ) -> None:
        self.state = state
        self.fail_activation = fail_activation

    def capture(self, service_manager: ServiceManager) -> RuntimeState:
        del service_manager
        return self.state

    def activate(self, service_manager: ServiceManager) -> None:
        active = service_manager is not ServiceManager.NONE
        self.state = RuntimeState(True, active, active)
        if self.fail_activation:
            raise RuntimeError("Injected hardware activation failure.")

    def deactivate(self, service_manager: ServiceManager) -> None:
        del service_manager
        self.state = RuntimeState(False, False, False)

    def restore(self, service_manager: ServiceManager, state: RuntimeState) -> None:
        del service_manager
        self.state = state


class _SystemHardwareController:
    def __init__(self, command_runner: CommandRunner) -> None:
        self._command_runner = command_runner

    def capture(self, service_manager: ServiceManager) -> RuntimeState:
        return _capture_runtime_state(service_manager)

    def activate(self, service_manager: ServiceManager) -> None:
        _activate_hardware(service_manager, self._command_runner)

    def deactivate(self, service_manager: ServiceManager) -> None:
        _deactivate_hardware(service_manager, self._command_runner)

    def restore(self, service_manager: ServiceManager, state: RuntimeState) -> None:
        _restore_prior_runtime_state(service_manager, state, self._command_runner)


def build_install_plan(
    root: Path,
    *,
    scanner_executable: Path,
    service_manager: ServiceManager,
) -> InstallPlan:
    """Return a complete, hash-bearing plan without touching the host."""

    executable = _validate_scanner_executable(scanner_executable, require_exists=False)
    hardware_root = root / INSTALL_PREFIX
    scanner_root = hardware_root / "assets/scanner"
    kernel_root = hardware_root / "assets/kernel"
    planned_assets = (
        *(
            PlannedFile(
                source=str(relative_path),
                destination=str(INSTALL_PREFIX / "assets" / relative_path),
                sha256=_sha256_bytes(resource.read_bytes()),
            )
            for relative_path, resource in iter_asset_files()
        ),
        PlannedFile(
            source="kernel/include/uapi/misc/rp1_hub75_if.h",
            destination=str(INSTALL_PREFIX / "include/misc/rp1_hub75_if.h"),
            sha256=_sha256_bytes(
                assets().joinpath("kernel/include/uapi/misc/rp1_hub75_if.h").read_bytes()
            ),
        ),
    )
    managed_files = tuple(
        PlannedFile(
            source=source,
            destination=str(destination),
            sha256=_sha256_bytes(content.encode()),
        )
        for source, destination, content in _render_managed_files(executable, service_manager)
    )
    build_commands = (
        ("make", "-C", str(kernel_root)),
        *tuple(
            (
                "cc",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-I",
                str(hardware_root / "include"),
                "-o",
                str(hardware_root / "bin" / helper_name),
                str(scanner_root / f"{helper_name}.c"),
            )
            for helper_name in HELPER_SOURCES
        ),
        (
            "sh",
            str(scanner_root / "build_payloads.sh"),
            *PAYLOAD_SOURCES,
        ),
    )
    rollback_commands = (
        *(
            (("systemctl", "disable", "--now", "heart-rgb-matrix-scanner"),)
            if service_manager is ServiceManager.SYSTEMD
            else ()
        ),
        *(
            (("supervisorctl", "stop", "heart-rgb-matrix-scanner"),)
            if service_manager is ServiceManager.SUPERVISOR
            else ()
        ),
        ("modprobe", "-r", "rp1-hub75"),
    )
    package = distribution("heart-rgb-matrix-driver")
    return InstallPlan(
        root=str(root),
        package_origin=str(package.locate_file("")),
        package_version=package.version,
        install_state_path=str(INSTALL_STATE_PATH),
        backup_root=str(BACKUP_ROOT),
        scanner_executable=str(executable),
        service_manager=service_manager.value,
        assets=planned_assets,
        managed_files=managed_files,
        build_commands=build_commands,
        rollback_commands=rollback_commands,
    )


def install_hardware(
    root: Path,
    *,
    execute: bool,
    build: bool,
    service_manager: ServiceManager,
    scanner_executable: Path,
    command_runner: CommandRunner = run_command,
    checkpoint: Callable[[str], None] | None = None,
    hardware_controller: HardwareController | None = None,
) -> InstallPlan:
    """Install hardware assets; hardware mutation requires an explicit real-root run."""

    plan = build_install_plan(
        root,
        scanner_executable=scanner_executable,
        service_manager=service_manager,
    )
    if not execute:
        return plan

    state_path = root / INSTALL_STATE_PATH
    if state_path.exists():
        raise RuntimeError(
            f"Hardware install state already exists at {state_path}; uninstall it first."
        )
    if root == Path("/"):
        if not build:
            raise ValueError("A live hardware install requires --build.")
        require_pi5_hardware()
        require_root()
        _require_selected_service_manager(service_manager)
    _validate_service_exclusivity(root, service_manager)
    executable = _validate_scanner_executable(scanner_executable, require_exists=True)

    staging_parent = root / "var/tmp"
    staging_parent.mkdir(parents=True, exist_ok=True)
    controller = hardware_controller or (
        _SystemHardwareController(command_runner) if root == Path("/") and build else None
    )
    with tempfile.TemporaryDirectory(
        prefix="heart-rgb-matrix-driver-", dir=staging_parent
    ) as temporary_directory:
        staging_root = Path(temporary_directory)
        hardware_root = staging_root / INSTALL_PREFIX
        _copy_assets(hardware_root / "assets")
        _copy_userspace_uapi(hardware_root)
        (hardware_root / "bin").mkdir(parents=True, exist_ok=True)
        _write_managed_files(staging_root, executable, service_manager)

        output_hashes: dict[str, str] = {}
        if build:
            staged_plan = build_install_plan(
                staging_root,
                scanner_executable=executable,
                service_manager=service_manager,
            )
            for command in staged_plan.build_commands:
                command_runner(command, cwd=hardware_root / "assets/scanner")
            output_hashes = _collect_build_hashes(hardware_root)
        if checkpoint is not None:
            checkpoint("staged")

        manifest = {
            "plan": asdict(plan),
            "built_outputs": output_hashes,
            "kernel_release": os.uname().release,
        }
        (hardware_root / MANIFEST_NAME).write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        runtime_state = (
            controller.capture(service_manager)
            if controller is not None
            else RuntimeState(False, False, False)
        )
        transaction = _InstallTransaction(root)
        try:
            if controller is not None:
                controller.deactivate(service_manager)
                if checkpoint is not None:
                    checkpoint("hardware_deactivated")
            _commit_staged_files(
                staging_root,
                root,
                transaction,
                include_module=build,
            )
            if checkpoint is not None:
                checkpoint("files_committed")
            if controller is not None:
                controller.activate(service_manager)
                if checkpoint is not None:
                    checkpoint("hardware_activated")
            _write_install_state(
                root,
                transaction,
                service_manager,
                runtime_state,
            )
        except BaseException as install_error:
            rollback_errors: list[BaseException] = []
            if controller is not None:
                try:
                    controller.deactivate(service_manager)
                except BaseException as error:
                    rollback_errors.append(error)
            try:
                transaction.rollback()
            except BaseException as error:
                rollback_errors.append(error)
            if controller is not None:
                try:
                    controller.restore(service_manager, runtime_state)
                except BaseException as error:
                    rollback_errors.append(error)
            if rollback_errors:
                raise BaseExceptionGroup(
                    "Hardware installation and rollback both failed.",
                    [install_error, *rollback_errors],
                ) from None
            raise
    return plan


def uninstall_hardware(
    root: Path,
    *,
    execute: bool,
    command_runner: CommandRunner = run_command,
    hardware_controller: HardwareController | None = None,
    file_restorer: Callable[[Path, list[InstalledFile]], None] | None = None,
) -> dict[str, object]:
    """Best-effort restore every file and runtime state captured by the last install."""

    state_path = root / INSTALL_STATE_PATH
    if not state_path.is_file():
        raise RuntimeError(f"No hardware install state exists at {state_path}.")
    state: Any = json.loads(state_path.read_text(encoding="utf-8"))
    if not execute:
        return cast(dict[str, object], state)
    if root == Path("/"):
        require_pi5_hardware()
        require_root()
    service_manager = ServiceManager(state["service_manager"])
    runtime_state = RuntimeState(**state["runtime_state"])
    controller = hardware_controller or (
        _SystemHardwareController(command_runner) if root == Path("/") else None
    )
    entries = [
        InstalledFile(destination=item["destination"], backup=item["backup"])
        for item in state["files"]
    ]
    restore_files = file_restorer or _restore_installed_files
    errors: list[BaseException] = []
    if controller is not None:
        try:
            controller.deactivate(service_manager)
        except BaseException as error:
            errors.append(error)
    try:
        restore_files(root, entries)
    except BaseException as error:
        errors.append(error)
    if controller is not None:
        try:
            controller.restore(service_manager, runtime_state)
        except BaseException as error:
            errors.append(error)
    if errors:
        if len(errors) == 1:
            raise errors[0]
        raise BaseExceptionGroup(
            "Hardware uninstall could not restore every file and prior runtime state.",
            errors,
        )

    state_path.unlink(missing_ok=True)
    backup_directory = root / state["backup_directory"]
    shutil.rmtree(backup_directory, ignore_errors=True)
    return cast(dict[str, object], state)


def render_plan(plan: InstallPlan) -> str:
    return json.dumps(asdict(plan), indent=2, sort_keys=True)


def verify_installed_build(hardware_root: Path) -> dict[str, str]:
    """Verify every focused build product against the installed hash manifest."""

    manifest_path = hardware_root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise RuntimeError(f"Installed build manifest is missing: {manifest_path}.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    observed_manifest = manifest.get("built_outputs")
    if not isinstance(observed_manifest, dict):
        raise RuntimeError(f"Installed build manifest has no output hashes: {manifest_path}.")
    expected_paths = {str(path) for path in BUILT_OUTPUTS}
    observed_paths = set(observed_manifest)
    if observed_paths != expected_paths:
        raise RuntimeError(
            "Installed build output closure differs: "
            f"missing={sorted(expected_paths - observed_paths)}, "
            f"unexpected={sorted(observed_paths - expected_paths)}."
        )
    verified: dict[str, str] = {}
    for relative_path in BUILT_OUTPUTS:
        path = hardware_root / relative_path
        if not path.is_file():
            raise RuntimeError(f"Installed build output is missing: {path}.")
        observed_hash = _sha256_bytes(path.read_bytes())
        expected_hash = observed_manifest[str(relative_path)]
        if observed_hash != expected_hash:
            raise RuntimeError(
                f"Installed build output {relative_path} hash is {observed_hash}, "
                f"expected {expected_hash}."
            )
        verified[str(relative_path)] = observed_hash
    return verified


def _validate_scanner_executable(path: Path, *, require_exists: bool) -> Path:
    expanded = path.expanduser()
    if not expanded.is_absolute():
        raise ValueError(f"Scanner executable must be an absolute installed path, got {path}.")
    resolved = expanded.resolve(strict=False)
    if any(character.isspace() for character in str(resolved)):
        raise ValueError(f"Scanner executable path must not contain whitespace, got {resolved}.")
    if require_exists and (not resolved.is_file() or not os.access(resolved, os.X_OK)):
        raise ValueError(
            f"Scanner executable must be an installed executable file, got {resolved}."
        )
    return resolved


def _validate_service_exclusivity(root: Path, selected: ServiceManager) -> None:
    conflicts: list[str] = []
    systemd_path = root / SYSTEMD_UNIT_PATH
    supervisor_path = root / SUPERVISOR_PATH
    legacy_heart_path = root / LEGACY_HEART_SUPERVISOR_PATH
    if selected is not ServiceManager.SYSTEMD and systemd_path.is_file():
        conflicts.append(f"systemd definition exists at {systemd_path}")
    if selected is not ServiceManager.SUPERVISOR and supervisor_path.is_file():
        conflicts.append(f"Supervisor definition exists at {supervisor_path}")
    if legacy_heart_path.is_file() and "[program:heart-rp1-scanner]" in legacy_heart_path.read_text(
        encoding="utf-8"
    ):
        conflicts.append(f"legacy Heart scanner definition exists at {legacy_heart_path}")
    if root == Path("/"):
        if selected is not ServiceManager.SYSTEMD and (
            _command_succeeds(("systemctl", "is-enabled", "heart-rgb-matrix-scanner"))
            or _command_succeeds(("systemctl", "is-active", "heart-rgb-matrix-scanner"))
        ):
            conflicts.append("systemd heart-rgb-matrix-scanner is enabled or active")
        if selected is not ServiceManager.SUPERVISOR and _command_succeeds(
            ("supervisorctl", "status", "heart-rgb-matrix-scanner")
        ):
            conflicts.append("Supervisor heart-rgb-matrix-scanner is active")
        if _command_succeeds(("supervisorctl", "status", "heart-rp1-scanner")):
            conflicts.append("legacy Supervisor heart-rp1-scanner is active")
    if conflicts:
        raise RuntimeError(
            "Refusing hardware install because scanner service ownership is not exclusive: "
            + "; ".join(conflicts)
            + ". Stop and remove the conflicting scanner definition before retrying."
        )


def _require_selected_service_manager(
    selected: ServiceManager,
    *,
    find_executable: Callable[[str], str | None] = shutil.which,
) -> None:
    executable = {
        ServiceManager.NONE: None,
        ServiceManager.SYSTEMD: "systemctl",
        ServiceManager.SUPERVISOR: "supervisorctl",
    }[selected]
    if executable is not None and find_executable(executable) is None:
        raise RuntimeError(
            f"Selected service manager {selected.value!r} requires the {executable} executable."
        )


def _copy_assets(target: Path) -> None:
    for relative_path, resource in iter_asset_files():
        destination = target / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(resource.read_bytes())


def _copy_userspace_uapi(hardware_root: Path) -> None:
    source = hardware_root / "assets/kernel/include/uapi/misc/rp1_hub75_if.h"
    destination = hardware_root / "include/misc/rp1_hub75_if.h"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _write_managed_files(
    root: Path, scanner_executable: Path, service_manager: ServiceManager
) -> None:
    for _source, relative_path, content in _render_managed_files(
        scanner_executable, service_manager
    ):
        destination = root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")


def _render_managed_files(
    scanner_executable: Path, service_manager: ServiceManager
) -> tuple[tuple[str, Path, str], ...]:
    service_assets = assets().joinpath("services")
    contract = hardware_contract()

    def render_service_asset(name: str) -> str:
        return (
            service_assets.joinpath(name)
            .read_text(encoding="utf-8")
            .replace("@SCANNER_EXECUTABLE@", str(scanner_executable))
            .replace("@PWM_BITS@", str(max(contract.pwm_bits)))
            .replace("@FRAME_SLOT_OFFSET@", hex(contract.frame_slot_offset))
        )

    managed = [
        (
            "services/rp1-hub75.modules-load.conf",
            MODULES_LOAD_PATH,
            render_service_asset("rp1-hub75.modules-load.conf"),
        ),
        (
            "services/99-rp1-hub75.rules",
            UDEV_RULE_PATH,
            render_service_asset("99-rp1-hub75.rules"),
        ),
        (
            "services/scanner.env",
            SCANNER_ENV_PATH,
            render_service_asset("scanner.env"),
        ),
    ]
    if service_manager is ServiceManager.SYSTEMD:
        managed.append(
            (
                "services/heart-rgb-matrix-scanner.service",
                SYSTEMD_UNIT_PATH,
                render_service_asset("heart-rgb-matrix-scanner.service"),
            )
        )
    elif service_manager is ServiceManager.SUPERVISOR:
        managed.append(
            (
                "services/heart-rgb-matrix-scanner.supervisor.conf",
                SUPERVISOR_PATH,
                render_service_asset("heart-rgb-matrix-scanner.supervisor.conf"),
            )
        )
    return tuple(managed)


def _collect_build_hashes(hardware_root: Path) -> dict[str, str]:
    outputs = [hardware_root / relative_path for relative_path in BUILT_OUTPUTS]
    missing = [path for path in outputs if not path.is_file()]
    if missing:
        joined = ", ".join(str(path) for path in missing)
        raise RuntimeError(f"Hardware build did not produce required outputs: {joined}.")
    return {
        str(path.relative_to(hardware_root)): _sha256_bytes(path.read_bytes()) for path in outputs
    }


def _activate_hardware(service_manager: ServiceManager, command_runner: CommandRunner) -> None:
    command_runner(("depmod", "-a"))
    command_runner(("modprobe", "rp1-hub75"))
    command_runner(("udevadm", "control", "--reload-rules"))
    command_runner(("udevadm", "trigger", "--name-match=rp1-hub75"))
    if service_manager is ServiceManager.SYSTEMD:
        command_runner(("systemctl", "daemon-reload"))
        command_runner(("systemctl", "enable", "--now", "heart-rgb-matrix-scanner"))
    elif service_manager is ServiceManager.SUPERVISOR:
        command_runner(("supervisorctl", "reread"))
        command_runner(("supervisorctl", "update"))


class _InstallTransaction:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.backup_directory = root / BACKUP_ROOT / uuid.uuid4().hex
        self.entries: list[InstalledFile] = []

    def replace(self, source: Path, destination: Path) -> None:
        relative_destination = destination.relative_to(self.root)
        backup: Path | None = None
        if destination.exists():
            if not destination.is_file():
                raise RuntimeError(f"Refusing to replace non-file install target {destination}.")
            backup = self.backup_directory / relative_destination
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, backup)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.install-{os.getpid()}")
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
        self.entries.append(
            InstalledFile(
                destination=str(relative_destination),
                backup=(str(backup.relative_to(self.root)) if backup is not None else None),
            )
        )

    def rollback(self) -> None:
        _restore_installed_files(self.root, self.entries)
        shutil.rmtree(self.backup_directory, ignore_errors=True)


def _commit_staged_files(
    staging_root: Path,
    root: Path,
    transaction: _InstallTransaction,
    *,
    include_module: bool,
) -> None:
    staged_hardware_root = staging_root / INSTALL_PREFIX
    hardware_relative_files = [
        *(Path("assets") / Path(str(relative)) for relative, _ in iter_asset_files()),
        Path("include/misc/rp1_hub75_if.h"),
        Path(MANIFEST_NAME),
    ]
    if include_module:
        hardware_relative_files.extend(
            (
                Path("assets/kernel/rp1-hub75.ko"),
                *(Path("bin") / helper_name for helper_name in HELPER_SOURCES),
                *(
                    Path("assets/scanner") / f"{Path(source).stem}.bin"
                    for source in PAYLOAD_SOURCES
                ),
            )
        )
    for relative in hardware_relative_files:
        source = staged_hardware_root / relative
        transaction.replace(source, root / INSTALL_PREFIX / relative)
    managed_paths = (
        MODULES_LOAD_PATH,
        UDEV_RULE_PATH,
        SCANNER_ENV_PATH,
        SYSTEMD_UNIT_PATH,
        SUPERVISOR_PATH,
    )
    for relative in managed_paths:
        source = staging_root / relative
        if source.is_file():
            transaction.replace(source, root / relative)
    if include_module:
        source = staged_hardware_root / "assets/kernel/rp1-hub75.ko"
        destination = root / "lib/modules" / os.uname().release / "extra/rp1-hub75.ko"
        transaction.replace(source, destination)


def _write_install_state(
    root: Path,
    transaction: _InstallTransaction,
    service_manager: ServiceManager,
    runtime_state: RuntimeState,
) -> None:
    state_path = root / INSTALL_STATE_PATH
    if state_path.exists():
        raise RuntimeError(f"Install state already exists at {state_path}; uninstall it first.")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = state_path.with_name(f".{state_path.name}.install-{os.getpid()}")
    temporary.write_text(
        json.dumps(
            {
                "backup_directory": str(transaction.backup_directory.relative_to(root)),
                "files": [asdict(entry) for entry in transaction.entries],
                "runtime_state": asdict(runtime_state),
                "service_manager": service_manager.value,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, state_path)


def _restore_installed_files(root: Path, entries: list[InstalledFile]) -> None:
    errors: list[BaseException] = []
    for entry in reversed(entries):
        destination = root / entry.destination
        try:
            if entry.backup is None:
                destination.unlink(missing_ok=True)
                _remove_empty_parents(destination.parent, root)
            else:
                backup = root / entry.backup
                if not backup.is_file():
                    raise RuntimeError(f"Install backup is missing: {backup}.")
                temporary = destination.with_name(f".{destination.name}.restore-{os.getpid()}")
                shutil.copy2(backup, temporary)
                os.replace(temporary, destination)
        except BaseException as error:
            errors.append(error)
    if errors:
        raise BaseExceptionGroup("One or more installed files could not be restored.", errors)


def _remove_empty_parents(directory: Path, root: Path) -> None:
    current = directory
    while current != root:
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


def _capture_runtime_state(service_manager: ServiceManager) -> RuntimeState:
    module_loaded = Path("/sys/module/rp1_hub75").is_dir()
    if service_manager is ServiceManager.SYSTEMD:
        enabled = _command_succeeds(("systemctl", "is-enabled", "heart-rgb-matrix-scanner"))
        active = _command_succeeds(("systemctl", "is-active", "heart-rgb-matrix-scanner"))
    elif service_manager is ServiceManager.SUPERVISOR:
        enabled = True
        active = _command_succeeds(("supervisorctl", "status", "heart-rgb-matrix-scanner"))
    else:
        enabled = False
        active = False
    return RuntimeState(module_loaded, enabled, active)


def _deactivate_hardware(
    service_manager: ServiceManager,
    command_runner: CommandRunner,
) -> None:
    if service_manager is ServiceManager.SYSTEMD:
        if _command_succeeds(
            ("systemctl", "is-enabled", "heart-rgb-matrix-scanner")
        ) or _command_succeeds(("systemctl", "is-active", "heart-rgb-matrix-scanner")):
            command_runner(("systemctl", "disable", "--now", "heart-rgb-matrix-scanner"))
    elif service_manager is ServiceManager.SUPERVISOR and _command_succeeds(
        ("supervisorctl", "status", "heart-rgb-matrix-scanner")
    ):
        command_runner(("supervisorctl", "stop", "heart-rgb-matrix-scanner"))
    if Path("/sys/module/rp1_hub75").is_dir():
        command_runner(("modprobe", "-r", "rp1-hub75"))
    command_runner(("udevadm", "control", "--reload-rules"))


def _restore_prior_runtime_state(
    service_manager: ServiceManager,
    state: RuntimeState,
    command_runner: CommandRunner,
) -> None:
    command_runner(("udevadm", "control", "--reload-rules"))
    if state.module_loaded:
        command_runner(("modprobe", "rp1-hub75"))
    command_runner(("udevadm", "trigger", "--name-match=rp1-hub75"))
    if service_manager is ServiceManager.SYSTEMD:
        command_runner(("systemctl", "daemon-reload"))
        if state.service_enabled:
            command_runner(("systemctl", "enable", "heart-rgb-matrix-scanner"))
        if state.service_active:
            command_runner(("systemctl", "start", "heart-rgb-matrix-scanner"))
    elif service_manager is ServiceManager.SUPERVISOR:
        command_runner(("supervisorctl", "reread"))
        command_runner(("supervisorctl", "update"))
        if state.service_active:
            command_runner(("supervisorctl", "start", "heart-rgb-matrix-scanner"))


def _command_succeeds(command: tuple[str, ...]) -> bool:
    try:
        return (
            subprocess.run(
                command,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        )
    except FileNotFoundError:
        return False


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
