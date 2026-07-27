# RP1 hardware deployment

The standalone package owns pixels/configuration in and hardware
presentation/statistics out. It does not own Heart scenes, renderers,
navigation, input, or application policy.

## Ownership map

| Former Heart artifact or caller | Installed package replacement | Heart after accepted migration |
| --- | --- | --- |
| `rp1/linux/files/drivers/misc/rp1-hub75.c` | `hardware/assets/kernel/rp1-hub75.c` | Deleted |
| Kernel UAPI copies | Canonical `assets/kernel/include/uapi/misc/rp1_hub75_if.h`; installer creates the deliberate userspace `include/misc` copy | Deleted |
| 4,000+ line multi-candidate runner and experimental payloads | Excluded | Deleted or retained only as historical experiment outside production |
| Production scanner candidate | One installed profile, `state32-regular-p0p1-chain2-oeoffshift-preclk1-unroll8-addr8-lat2`, with PWM 6/8/11 wrappers | Candidate selection removed |
| Launcher, publisher, SRAM read/write/dump/counter helpers | Built into `/usr/lib/heart-rgb-matrix-driver/bin` from packaged sources | Repository-relative helper paths removed |
| `scripts/rp1_hub75_linux_bundle.py` and copy/build/load scripts | `heart-rgb-hardware install` plan/execute and `uninstall` rollback | Deleted |
| `/home/michael/rp1-pio` dependency | Installed resources and absolute console-script path | Removed |
| Module load, udev, modules-load | Installed, hash-bearing managed files | Bootstrap delegates to package installer |
| `heart-supervisor-rp1-scanner.sh` and scanner service stanza | Exclusive `--service-manager systemd` or `supervisor`; both run `heart-rgb-scanner` | Heart supervisor no longer owns scanner logic |
| Cargo-only stats and color-loop diagnostics | `heart-rgb-stats` and `heart-rgb-color-loop` console scripts | Debug adapter removed |
| Direct GPIO diagnostic | `heart-rgb-hardware gpio-diagnostic`; dry plan by default, explicit Pi 5 execution and deterministic cleanup | Lab copy removed |
| totem3 blue script | `heart-rgb-hardware qualify-totem3 known-good-pwm6` | Reproduction points to exact installed package |
| Production scanner/slot handshake | `qualify-totem3 production-pwm11` | Heart only submits frames |

The only intended Heart-specific code after the follow-up is typed
geometry/wiring translation, conversion of a pygame/PIL image to owned RGBA
bytes, `MatrixDriver.submit_rgba`, and one application lifetime boundary.

## Install and rollback

Installation builds in a temporary staging tree before replacing any live
file. Each replacement is atomic and its previous bytes and mode are copied
under `/var/lib/heart-rgb-matrix-driver/backups`. Activation occurs only after
all files and the hash manifest are installed. Any build, replacement, module,
udev, or service failure deactivates the attempted runtime, restores every
file, restores prior module/service state, and removes staging. The durable
install state drives an explicit reversible uninstall:

```console
heart-rgb-hardware install \
  --scanner-executable /opt/heart-driver/bin/heart-rgb-scanner \
  --service-manager systemd
sudo heart-rgb-hardware install \
  --scanner-executable /opt/heart-driver/bin/heart-rgb-scanner \
  --service-manager systemd \
  --execute --build
sudo heart-rgb-hardware uninstall --execute
```

Choose exactly one service manager. `none` installs the module/assets without
starting a scanner. The scanner handles SIGINT/SIGTERM, holds RP1 core1 in
reset, clears the scanner control word, drives active-low OE high, and verifies
the RP1 reset register, status/control SRAM, and OE readback before exiting.

The installer rejects an existing opposite-manager definition and the legacy
Heart `[program:heart-rp1-scanner]` stanza before mutating the host. For the
Heart migration, quiesce the old owner first: `supervisorctl stop
heart-rp1-scanner`, remove only that program stanza from
`/etc/supervisor/conf.d/heart-totem.conf`, then run `supervisorctl reread` and
`supervisorctl update` and verify `supervisorctl status heart-rp1-scanner`
reports no such process. Only then install this package with the chosen manager.
The later Heart cleanup removes the repository stanza and wrapper permanently;
these steps prevent a transition interval with two scanner owners.

## Installed diagnostics

`heart-rgb-hardware contract` prints the installed authoritative
ThreePortActive P0/P1 wiring, scanner profile, PWM values, slot metadata, and
source hash. The scanner profile includes that same packaged contract; direct
GPIO diagnostic and cleanup commands are derived from its pin set.

```console
heart-rgb-hardware contract
heart-rgb-stats --help
heart-rgb-color-loop --help
heart-rgb-hardware gpio-diagnostic --help
heart-rgb-scanner preflight --pwm-bits 11
```

Help and plans are hardware-free. Hardware commands require `--execute`.
Simulation is explicit:

```console
heart-rgb-color-loop --execute --simulate --seconds 1
heart-rgb-scanner run --execute --simulate \
  --install-root /staged/usr/lib/heart-rgb-matrix-driver \
  --pwm-bits 11 --seconds 1
```

## Physical totem3 qualification

Both commands require an exact VCS-installed distribution whose
`direct_url.json` commit matches `--driver-head`, the expected module
srcversion/SHA, installed source/output hashes, and non-empty operator
evidence. A transport-only JSON full of zero counters fails.

Production PWM11 proves that a real driver-submitted 256x64 frame creates a
compatible `0xb800` slot, kernel pack/queue counters advance, the external
scanner counter advances, cleanup is observed, and panel plus signal evidence
is recorded:

```console
sudo heart-rgb-hardware qualify-totem3 \
  production-pwm11 \
  --execute \
  --driver-head <accepted-exact-sha> \
  --observed-panel-result '<operator observation>' \
  --panel-evidence-file /path/to/panel-evidence \
  --observed-signal-result '<probe observation>' \
  --signal-evidence-file /path/to/signal-evidence \
  --output /path/to/pwm11-result.json
```

The separate PWM6 command reproduces the historical known-good blue path and
requires visual evidence:

```console
sudo heart-rgb-hardware qualify-totem3 \
  known-good-pwm6 \
  --execute \
  --driver-head <accepted-exact-sha> \
  --observed-panel-result 'stable blue bands' \
  --panel-evidence-file /path/to/blue-evidence \
  --output /path/to/pwm6-result.json
```

The historical Heart evidence used module srcversion
`DAC57640AA92F9BAD6C30F9` and module SHA-256
`243a23ffb5195c0196cb117b8530c04aa870c2d0a3aa0867b054a794b3d02141`.
That value is a gate, not a value to update from a build alone. A different
external build becomes accepted evidence only after exact kernel/toolchain,
source/UAPI hashes, installed driver commit, PWM11 production proof, and PWM6
visual reproduction are reviewed together.
