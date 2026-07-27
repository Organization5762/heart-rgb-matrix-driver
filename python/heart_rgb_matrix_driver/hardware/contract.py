"""Authoritative installed ThreePortActive P0/P1 hardware contract."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from typing import Final

from .resources import assets

SCANNER_PROFILE: Final[str] = "state32-regular-p0p1-chain2-oeoffshift-preclk1-unroll8-addr8-lat2"
WIRING_PROFILE: Final[str] = "three-port-active"
_CONTRACT_RESOURCE: Final[str] = "scanner/rp1_core1_hub75_gpio_pins.inc"
_EQU: Final[re.Pattern[str]] = re.compile(
    r"^\.equ\s+(?P<name>[A-Z0-9_]+),\s*(?P<value>0x[0-9a-fA-F]+|[0-9]+)\s*$"
)
_PIN_SYMBOLS: Final[tuple[tuple[str, str], ...]] = (
    ("output-enable", "GPIO_OE"),
    ("clock", "GPIO_CLK"),
    ("latch", "GPIO_LAT"),
    ("address-a", "GPIO_A"),
    ("address-b", "GPIO_B"),
    ("address-c", "GPIO_C"),
    ("address-d", "GPIO_D"),
    ("address-e", "GPIO_E"),
    ("p0-r1", "GPIO_R1"),
    ("p0-g1", "GPIO_G1"),
    ("p0-b1", "GPIO_B1"),
    ("p0-r2", "GPIO_R2"),
    ("p0-g2", "GPIO_G2"),
    ("p0-b2", "GPIO_B2"),
    ("p1-r1", "GPIO_P1_R1"),
    ("p1-g1", "GPIO_P1_G1"),
    ("p1-b1", "GPIO_P1_B1"),
    ("p1-r2", "GPIO_P1_R2"),
    ("p1-g2", "GPIO_P1_G2"),
    ("p1-b2", "GPIO_P1_B2"),
)


@dataclass(frozen=True, slots=True)
class HardwarePin:
    name: str
    gpio: int


@dataclass(frozen=True, slots=True)
class HardwareContract:
    profile: str
    wiring: str
    frame_slot_offset: int
    slot_metadata_base: int
    pwm_bits: tuple[int, ...]
    pins: tuple[HardwarePin, ...]
    source: str
    source_sha256: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def hardware_contract() -> HardwareContract:
    """Return the contract parsed once from the installed scanner include."""

    return _HARDWARE_CONTRACT


def _load_hardware_contract() -> HardwareContract:
    """Parse the same installed assembly include consumed by the scanner."""

    resource = assets().joinpath(_CONTRACT_RESOURCE)
    content = resource.read_bytes()
    values: dict[str, int] = {}
    for raw_line in content.decode().splitlines():
        match = _EQU.fullmatch(raw_line.strip())
        if match is not None:
            values[match.group("name")] = int(match.group("value"), 0)
    required = {
        "HEART_CONTRACT_FRAME_SLOT_OFFSET",
        "HEART_CONTRACT_SLOT_METADATA_BASE",
        "HEART_CONTRACT_PWM6",
        "HEART_CONTRACT_PWM8",
        "HEART_CONTRACT_PWM11",
        *(symbol for _name, symbol in _PIN_SYMBOLS),
    }
    missing = required.difference(values)
    if missing:
        raise RuntimeError(
            f"Installed ThreePortActive contract is missing: {', '.join(sorted(missing))}."
        )
    pins = tuple(HardwarePin(name, values[symbol]) for name, symbol in _PIN_SYMBOLS)
    if len({pin.gpio for pin in pins}) != len(pins):
        raise RuntimeError("Installed ThreePortActive contract aliases active GPIO pins.")
    return HardwareContract(
        profile=SCANNER_PROFILE,
        wiring=WIRING_PROFILE,
        frame_slot_offset=values["HEART_CONTRACT_FRAME_SLOT_OFFSET"],
        slot_metadata_base=values["HEART_CONTRACT_SLOT_METADATA_BASE"],
        pwm_bits=(
            values["HEART_CONTRACT_PWM6"],
            values["HEART_CONTRACT_PWM8"],
            values["HEART_CONTRACT_PWM11"],
        ),
        pins=pins,
        source=_CONTRACT_RESOURCE,
        source_sha256=hashlib.sha256(content).hexdigest(),
    )


_HARDWARE_CONTRACT: Final[HardwareContract] = _load_hardware_contract()
