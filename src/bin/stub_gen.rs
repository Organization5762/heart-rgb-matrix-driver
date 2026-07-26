use std::fs;
use std::io;
use std::path::Path;

use pyo3_stub_gen::Result;

const NATIVE_STUB_ALL: &str = r#"__all__ = [
    "ColorOrder",
    "NativeMatrixDriver",
    "NativeMatrixStats",
    "Rp1Hub75PresentStats",
    "Rp1Hub75Stats",
    "Rp1Hub75WorkerStatus",
    "WiringProfile",
    "bridge_version",
    "rp1_hub75_get_present_stats",
    "rp1_hub75_get_stats",
    "rp1_hub75_get_worker_status",
]"#;

fn main() -> Result<()> {
    let stub = heart_rgb_matrix_driver::stub_info()?;
    stub.generate()?;

    let package_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("python/heart_rgb_matrix_driver");
    let generated_stub_path = package_dir.join("__init__.pyi");
    let native_stub_path = package_dir.join("_heart_rgb_matrix_driver.pyi");
    let generated_package_stub = fs::read_to_string(&generated_stub_path)?;
    let generated_native_stub = fs::read_to_string(&native_stub_path)?;
    let native_function_offset = generated_native_stub
        .find("\ndef ")
        .map(|offset| offset + 1)
        .ok_or_else(|| io::Error::other("generated native stub contains no functions"))?;
    let native_functions = &generated_native_stub[native_function_offset..];
    let stub_header = format!("import typing\n\n{NATIVE_STUB_ALL}\n");
    let stubtest_compatible_classes = generated_package_stub
        .replace("import typing\n", &stub_header)
        .replace("from . import _heart_rgb_matrix_driver\n", "")
        .replace(
            "def __eq__(self, other:builtins.object)",
            "def __eq__(self, other: builtins.object, /)",
        );
    fs::write(
        native_stub_path,
        format!(
            "{}\n\n{}\n",
            stubtest_compatible_classes.trim_end(),
            native_functions.trim()
        ),
    )?;
    fs::remove_file(generated_stub_path)?;

    Ok(())
}
