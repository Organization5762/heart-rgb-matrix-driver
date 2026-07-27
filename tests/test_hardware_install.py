from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path
from typing import NoReturn

import pytest
from heart_rgb_matrix_driver.hardware.install import (
    INSTALL_PREFIX,
    INSTALL_STATE_PATH,
    LEGACY_HEART_SUPERVISOR_PATH,
    SCANNER_ENV_PATH,
    SUPERVISOR_PATH,
    SYSTEMD_UNIT_PATH,
    UDEV_RULE_PATH,
    InstalledFile,
    RuntimeState,
    ServiceManager,
    SimulatedHardwareController,
    _command_succeeds,
    _require_selected_service_manager,
    build_install_plan,
    install_hardware,
    uninstall_hardware,
    verify_installed_build,
)


def _executable(tmp_path: Path) -> Path:
    executable = tmp_path / "bin/heart-rgb-scanner"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    return executable


def test_plan_records_hashes_destinations_commands_and_exclusive_service(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    plan = build_install_plan(
        tmp_path,
        scanner_executable=executable,
        service_manager=ServiceManager.SYSTEMD,
    )

    assert plan.scanner_executable == str(executable)
    assert plan.service_manager == "systemd"
    assert all(len(item.sha256) == 64 for item in plan.assets)
    assert all(len(item.sha256) == 64 for item in plan.managed_files)
    destinations = {item.destination for item in plan.managed_files}
    assert str(SYSTEMD_UNIT_PATH) in destinations
    assert str(SUPERVISOR_PATH) not in destinations
    assert any(command[:2] == ("make", "-C") for command in plan.build_commands)
    assert ("modprobe", "-r", "rp1-hub75") in plan.rollback_commands


def test_staged_install_round_trips_service_content_and_restores_prior_files(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    prior_rule = "# prior deployment rule\n"
    prior_rule_path = tmp_path / UDEV_RULE_PATH
    prior_rule_path.parent.mkdir(parents=True)
    prior_rule_path.write_text(prior_rule, encoding="utf-8")

    install_hardware(
        tmp_path,
        execute=True,
        build=False,
        service_manager=ServiceManager.SYSTEMD,
        scanner_executable=executable,
    )

    service_path = tmp_path / SYSTEMD_UNIT_PATH
    service_text = service_path.read_text(encoding="utf-8")
    assert f"ExecStart={executable} run --execute" in service_text
    assert "TimeoutStopSec=10" in service_text
    assert (
        (tmp_path / SCANNER_ENV_PATH).read_text(encoding="utf-8")
        == "# SPDX-License-Identifier: Apache-2.0\n"
        "HEART_RP1_HUB75_PWM_BITS=11\n"
        "HEART_RP1_HUB75_FRAME_SLOT_OFFSET=0xb800\n"
        "HEART_RP1_HUB75_SCANNER_SECONDS=86400\n"
    )
    assert not (tmp_path / SUPERVISOR_PATH).exists()
    assert (tmp_path / INSTALL_PREFIX / "install-manifest.json").is_file()
    state = json.loads((tmp_path / INSTALL_STATE_PATH).read_text(encoding="utf-8"))
    assert state["service_manager"] == "systemd"

    uninstall_hardware(tmp_path, execute=True)

    assert prior_rule_path.read_text(encoding="utf-8") == prior_rule
    assert not service_path.exists()
    assert not (tmp_path / INSTALL_STATE_PATH).exists()


def test_preloaded_active_upgrade_deactivates_before_replacement_and_new_activation(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    prior_rule_path = tmp_path / UDEV_RULE_PATH
    prior_rule_path.parent.mkdir(parents=True)
    prior_rule_path.write_text("prior\n", encoding="utf-8")
    controller = _UpgradeController(
        prior_rule_path,
        RuntimeState(module_loaded=True, service_enabled=True, service_active=True),
    )

    install_hardware(
        tmp_path,
        execute=True,
        build=False,
        service_manager=ServiceManager.SYSTEMD,
        scanner_executable=executable,
        hardware_controller=controller,
    )

    assert controller.events == ["capture", "deactivate", "activate"]
    assert controller.state == RuntimeState(True, True, True)
    assert prior_rule_path.read_text(encoding="utf-8") != "prior\n"


def test_supervisor_content_uses_the_installed_executable_and_hardware_contract(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)

    install_hardware(
        tmp_path,
        execute=True,
        build=False,
        service_manager=ServiceManager.SUPERVISOR,
        scanner_executable=executable,
    )

    content = (tmp_path / SUPERVISOR_PATH).read_text(encoding="utf-8")
    assert f"command={executable} run --execute" in content
    assert (
        'environment=HEART_RP1_HUB75_PWM_BITS="11",'
        'HEART_RP1_HUB75_FRAME_SLOT_OFFSET="0xb800"' in content
    )
    assert not (tmp_path / SYSTEMD_UNIT_PATH).exists()


def test_partial_install_failure_restores_every_replaced_file(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    prior_rule_path = tmp_path / UDEV_RULE_PATH
    prior_rule_path.parent.mkdir(parents=True)
    prior_rule_path.write_text("prior\n", encoding="utf-8")
    prior_rule_path.chmod(0o600)
    initial_state = RuntimeState(True, True, True)
    controller = SimulatedHardwareController(initial_state)

    def fail_after_replacement(checkpoint: str) -> None:
        if checkpoint == "files_committed":
            raise RuntimeError("Injected post-commit failure.")

    with pytest.raises(RuntimeError, match="Injected post-commit failure"):
        install_hardware(
            tmp_path,
            execute=True,
            build=False,
            service_manager=ServiceManager.SUPERVISOR,
            scanner_executable=executable,
            checkpoint=fail_after_replacement,
            hardware_controller=controller,
        )

    assert prior_rule_path.read_text(encoding="utf-8") == "prior\n"
    assert stat.S_IMODE(prior_rule_path.stat().st_mode) == 0o600
    assert not (tmp_path / SUPERVISOR_PATH).exists()
    assert not (tmp_path / INSTALL_PREFIX).exists()
    assert not any((tmp_path / "var/tmp").glob("heart-rgb-matrix-driver-*"))
    assert controller.state == initial_state


def test_activation_failure_restores_files_module_and_service_state(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    prior_rule_path = tmp_path / UDEV_RULE_PATH
    prior_rule_path.parent.mkdir(parents=True)
    prior_rule_path.write_text("prior\n", encoding="utf-8")
    prior_service_path = tmp_path / SYSTEMD_UNIT_PATH
    prior_service_path.parent.mkdir(parents=True)
    prior_service_path.write_text("prior service\n", encoding="utf-8")
    prior_service_path.chmod(0o640)
    initial_state = RuntimeState(
        module_loaded=True,
        service_enabled=True,
        service_active=False,
    )
    controller = SimulatedHardwareController(
        initial_state,
        fail_activation=True,
    )

    with pytest.raises(RuntimeError, match="Injected hardware activation failure"):
        install_hardware(
            tmp_path,
            execute=True,
            build=False,
            service_manager=ServiceManager.SYSTEMD,
            scanner_executable=executable,
            hardware_controller=controller,
        )

    assert prior_rule_path.read_text(encoding="utf-8") == "prior\n"
    assert prior_service_path.read_text(encoding="utf-8") == "prior service\n"
    assert stat.S_IMODE(prior_service_path.stat().st_mode) == 0o640
    assert controller.state == initial_state
    assert not (tmp_path / INSTALL_PREFIX).exists()
    assert not any((tmp_path / "var/tmp").glob("heart-rgb-matrix-driver-*"))


def test_deactivation_failure_restores_prior_runtime_without_replacing_files(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    prior_rule_path = tmp_path / UDEV_RULE_PATH
    prior_rule_path.parent.mkdir(parents=True)
    prior_rule_path.write_text("prior\n", encoding="utf-8")
    initial_state = RuntimeState(True, True, True)
    controller = _FailOnceDeactivateController(initial_state)

    with pytest.raises(RuntimeError, match="Injected hardware deactivation failure"):
        install_hardware(
            tmp_path,
            execute=True,
            build=False,
            service_manager=ServiceManager.SYSTEMD,
            scanner_executable=executable,
            hardware_controller=controller,
        )

    assert controller.deactivate_count == 2
    assert controller.restore_attempted
    assert controller.state == initial_state
    assert prior_rule_path.read_text(encoding="utf-8") == "prior\n"
    assert not (tmp_path / INSTALL_PREFIX).exists()


def test_uninstall_attempts_runtime_restore_after_file_restore_failure_and_keeps_state(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    prior_rule_path = tmp_path / UDEV_RULE_PATH
    prior_rule_path.parent.mkdir(parents=True)
    prior_rule_path.write_text("prior\n", encoding="utf-8")
    initial_state = RuntimeState(True, True, False)
    install_controller = SimulatedHardwareController(initial_state)
    install_hardware(
        tmp_path,
        execute=True,
        build=False,
        service_manager=ServiceManager.SYSTEMD,
        scanner_executable=executable,
        hardware_controller=install_controller,
    )
    state_path = tmp_path / INSTALL_STATE_PATH
    state = json.loads(state_path.read_text(encoding="utf-8"))
    backup_directory = tmp_path / state["backup_directory"]
    uninstall_controller = _FailingRestoreController()

    def fail_file_restore(_root: Path, _entries: list[InstalledFile]) -> NoReturn:
        raise RuntimeError("Injected file restoration failure.")

    with pytest.raises(BaseExceptionGroup) as raised:
        uninstall_hardware(
            tmp_path,
            execute=True,
            hardware_controller=uninstall_controller,
            file_restorer=fail_file_restore,
        )

    assert [str(error) for error in raised.value.exceptions] == [
        "Injected file restoration failure.",
        "Injected runtime restoration failure.",
    ]
    assert uninstall_controller.deactivated
    assert uninstall_controller.restore_attempted
    assert state_path.is_file()
    assert backup_directory.is_dir()


def test_uninstall_keeps_retry_state_when_runtime_restore_fails_after_files_restore(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    prior_rule_path = tmp_path / UDEV_RULE_PATH
    prior_rule_path.parent.mkdir(parents=True)
    prior_rule_path.write_text("prior\n", encoding="utf-8")
    install_hardware(
        tmp_path,
        execute=True,
        build=False,
        service_manager=ServiceManager.SYSTEMD,
        scanner_executable=executable,
        hardware_controller=SimulatedHardwareController(RuntimeState(True, True, True)),
    )
    state_path = tmp_path / INSTALL_STATE_PATH
    state = json.loads(state_path.read_text(encoding="utf-8"))
    backup_directory = tmp_path / state["backup_directory"]
    controller = _FailingRestoreController()

    with pytest.raises(RuntimeError, match="Injected runtime restoration failure"):
        uninstall_hardware(
            tmp_path,
            execute=True,
            hardware_controller=controller,
        )

    assert prior_rule_path.read_text(encoding="utf-8") == "prior\n"
    assert controller.restore_attempted
    assert state_path.is_file()
    assert backup_directory.is_dir()


def test_plan_rejects_relative_scanner_executable(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="absolute installed path"):
        build_install_plan(
            tmp_path,
            scanner_executable=Path("heart-rgb-scanner"),
            service_manager=ServiceManager.NONE,
        )


def test_plan_rejects_space_bearing_scanner_executable(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must not contain whitespace"):
        build_install_plan(
            tmp_path,
            scanner_executable=tmp_path / "space bearing/heart-rgb-scanner",
            service_manager=ServiceManager.NONE,
        )


@pytest.mark.parametrize(
    ("existing_path", "selected"),
    (
        (SYSTEMD_UNIT_PATH, ServiceManager.SUPERVISOR),
        (SUPERVISOR_PATH, ServiceManager.SYSTEMD),
        (SUPERVISOR_PATH, ServiceManager.NONE),
    ),
)
def test_install_rejects_opposite_or_unmanaged_service_definition_before_mutation(
    tmp_path: Path,
    existing_path: Path,
    selected: ServiceManager,
) -> None:
    executable = _executable(tmp_path)
    conflict = tmp_path / existing_path
    conflict.parent.mkdir(parents=True)
    conflict.write_text("existing scanner owner\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="service ownership is not exclusive"):
        install_hardware(
            tmp_path,
            execute=True,
            build=False,
            service_manager=selected,
            scanner_executable=executable,
        )

    assert conflict.read_text(encoding="utf-8") == "existing scanner owner\n"
    assert not (tmp_path / INSTALL_PREFIX).exists()
    assert not (tmp_path / INSTALL_STATE_PATH).exists()


def test_install_rejects_legacy_heart_supervisor_owner_before_mutation(
    tmp_path: Path,
) -> None:
    executable = _executable(tmp_path)
    legacy = tmp_path / LEGACY_HEART_SUPERVISOR_PATH
    legacy.parent.mkdir(parents=True)
    legacy.write_text("[program:heart-rp1-scanner]\ncommand=legacy\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="legacy Heart scanner definition"):
        install_hardware(
            tmp_path,
            execute=True,
            build=False,
            service_manager=ServiceManager.SUPERVISOR,
            scanner_executable=executable,
        )

    assert not (tmp_path / INSTALL_PREFIX).exists()
    assert not (tmp_path / INSTALL_STATE_PATH).exists()


def test_systemd_selection_does_not_require_opposite_supervisor_executable() -> None:
    requested: list[str] = []

    def find_executable(name: str) -> str | None:
        requested.append(name)
        return "/usr/bin/systemctl" if name == "systemctl" else None

    _require_selected_service_manager(
        ServiceManager.SYSTEMD,
        find_executable=find_executable,
    )

    assert requested == ["systemctl"]
    assert not _command_succeeds(("definitely-absent-supervisorctl", "status"))


def test_supervisor_selection_requires_its_executable_before_mutation() -> None:
    with pytest.raises(RuntimeError, match="requires the supervisorctl executable"):
        _require_selected_service_manager(
            ServiceManager.SUPERVISOR,
            find_executable=lambda _name: None,
        )


def test_userspace_uapi_copy_matches_kernel_uapi(tmp_path: Path) -> None:
    executable = _executable(tmp_path)
    install_hardware(
        tmp_path,
        execute=True,
        build=False,
        service_manager=ServiceManager.NONE,
        scanner_executable=executable,
    )

    installed = tmp_path / INSTALL_PREFIX
    kernel_uapi = installed / "assets/kernel/include/uapi/misc/rp1_hub75_if.h"
    userspace_uapi = installed / "include/misc/rp1_hub75_if.h"
    assert (
        hashlib.sha256(kernel_uapi.read_bytes()).digest()
        == hashlib.sha256(userspace_uapi.read_bytes()).digest()
    )


def test_installed_build_verification_rejects_extra_or_mismatched_outputs(
    tmp_path: Path,
) -> None:
    hardware_root = tmp_path / INSTALL_PREFIX
    outputs = {
        "assets/kernel/rp1-hub75.ko",
        "bin/rp1_core1_launch_mem",
        "bin/rp1_hub75_publish_frame",
        "bin/rp1_sram_counter",
        "bin/rp1_sram_dump",
        "bin/rp1_sram_poke32",
        "bin/rp1_sram_read32",
        "assets/scanner/rp1_core1_launch_fwcall.bin",
        "assets/scanner/scanner_pwm6.bin",
        "assets/scanner/scanner_pwm8.bin",
        "assets/scanner/scanner_pwm11.bin",
    }
    hashes: dict[str, str] = {}
    for relative in outputs:
        path = hardware_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.encode())
        hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    (hardware_root / "install-manifest.json").write_text(
        json.dumps({"built_outputs": hashes}),
        encoding="utf-8",
    )

    assert verify_installed_build(hardware_root) == hashes

    hashes["unexpected.bin"] = "0" * 64
    (hardware_root / "install-manifest.json").write_text(
        json.dumps({"built_outputs": hashes}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="unexpected"):
        verify_installed_build(hardware_root)


class _FailingRestoreController:
    def __init__(self) -> None:
        self.deactivated = False
        self.restore_attempted = False

    def capture(self, service_manager: ServiceManager) -> RuntimeState:
        del service_manager
        return RuntimeState(False, False, False)

    def activate(self, service_manager: ServiceManager) -> None:
        del service_manager

    def deactivate(self, service_manager: ServiceManager) -> None:
        del service_manager
        self.deactivated = True

    def restore(self, service_manager: ServiceManager, state: RuntimeState) -> NoReturn:
        del service_manager, state
        self.restore_attempted = True
        raise RuntimeError("Injected runtime restoration failure.")


class _UpgradeController:
    def __init__(self, watched_path: Path, state: RuntimeState) -> None:
        self.watched_path = watched_path
        self.state = state
        self.events: list[str] = []

    def capture(self, service_manager: ServiceManager) -> RuntimeState:
        del service_manager
        self.events.append("capture")
        return self.state

    def activate(self, service_manager: ServiceManager) -> None:
        del service_manager
        assert self.watched_path.read_text(encoding="utf-8") != "prior\n"
        self.events.append("activate")
        self.state = RuntimeState(True, True, True)

    def deactivate(self, service_manager: ServiceManager) -> None:
        del service_manager
        assert self.watched_path.read_text(encoding="utf-8") == "prior\n"
        self.events.append("deactivate")
        self.state = RuntimeState(False, False, False)

    def restore(self, service_manager: ServiceManager, state: RuntimeState) -> None:
        del service_manager
        self.events.append("restore")
        self.state = state


class _FailOnceDeactivateController:
    def __init__(self, state: RuntimeState) -> None:
        self.state = state
        self.deactivate_count = 0
        self.restore_attempted = False

    def capture(self, service_manager: ServiceManager) -> RuntimeState:
        del service_manager
        return self.state

    def activate(self, service_manager: ServiceManager) -> None:
        del service_manager
        self.state = RuntimeState(True, True, True)

    def deactivate(self, service_manager: ServiceManager) -> None:
        del service_manager
        self.deactivate_count += 1
        if self.deactivate_count == 1:
            raise RuntimeError("Injected hardware deactivation failure.")
        self.state = RuntimeState(False, False, False)

    def restore(self, service_manager: ServiceManager, state: RuntimeState) -> None:
        del service_manager
        self.restore_attempted = True
        self.state = state
