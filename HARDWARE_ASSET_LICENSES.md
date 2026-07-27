# Packaged hardware asset licenses

The Python and Rust runtime remains licensed under Apache-2.0. The installed
RP1 kernel, scanner, helper, and deployment assets under
`python/heart_rgb_matrix_driver/hardware/assets` are an aggregate with their
own licenses:

| Assets | License |
| --- | --- |
| `assets/kernel/rp1-hub75.c` and `assets/scanner/rp1_hub75_publish_frame.c` | GPL-2.0-only, preserving their existing `GPL-2.0` SPDX identifiers |
| `assets/kernel/include/uapi/misc/rp1_hub75_if.h` | GPL-2.0-only WITH Linux-syscall-note |
| Other `assets/scanner/*` sources | Apache-2.0; these files had no SPDX header in Heart and were covered by Heart's repository-level Apache-2.0 license. Explicit headers were added during this move. |
| `assets/services/*` | Apache-2.0 |

The scanner sources were moved from Heart's Linux selftest-derived RP1 bundle.
Each corresponding source file carries its SPDX identifier. Generated payload
binaries are built during explicit hardware installation, are recorded with
their source and output SHA-256 values, and are not shipped asymmetrically in
the wheel or source distribution.

The full license and exception texts are shipped in `LICENSES/`:

- `LICENSES/Apache-2.0.txt`
- `LICENSES/GPL-2.0-only.txt`
- `LICENSES/Linux-syscall-note.txt`
