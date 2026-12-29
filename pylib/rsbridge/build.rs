// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

fn main() {
    // macOS needs special link flags for PyO3
    if cfg!(target_os = "macos") {
        println!("cargo:rustc-link-arg=-undefined");
        println!("cargo:rustc-link-arg=dynamic_lookup");
        println!("cargo:rustc-link-arg=-mmacosx-version-min=11");
    }

    // On Windows, we need to be able to link with python3.lib
    if cfg!(windows) {
        use std::path::Path;
        use std::process::Command;

        let python = Path::new("../../out/pyenv/scripts/python");
        let lib_dir = if python.exists() {
            // Run Python to get sysconfig paths
            let output = Command::new(python)
                .args([
                    "-c",
                    "import sysconfig; print(sysconfig.get_paths()['stdlib'])",
                ])
                .output()
                .expect("Failed to execute Python");

            let stdlib_path = String::from_utf8(output.stdout)
                .expect("Failed to parse Python output")
                .trim()
                .to_string();

            format!("{stdlib_path}s")
        } else {
            // Coverage jobs do not restore the full build cache; their coverage
            // cache bundles the small set of Python link libraries instead.
            Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../out/python-libs")
                .display()
                .to_string()
        };

        println!("cargo:rustc-link-search={lib_dir}");
    }
}
