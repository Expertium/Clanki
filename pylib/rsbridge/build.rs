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
        use std::path::PathBuf;
        use std::process::Command;

        let out = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../out");
        let python = if cfg!(windows) {
            out.join("pyenv").join("Scripts").join("python.exe")
        } else {
            out.join("pyenv").join("bin").join("python")
        };
        let lib_dir = if python.is_file() {
            // Run Python to get sysconfig paths
            let output = Command::new(&python)
                .args([
                    "-c",
                    "import sysconfig; print(sysconfig.get_paths()['stdlib'])",
                ])
                .output()
                .expect("Failed to execute Python");
            assert!(
                output.status.success(),
                "Python at {} failed: {}",
                python.display(),
                String::from_utf8_lossy(&output.stderr)
            );

            let stdlib_path = String::from_utf8(output.stdout)
                .expect("Failed to parse Python output")
                .trim()
                .to_string();
            PathBuf::from(format!("{stdlib_path}s"))
        } else {
            // Coverage jobs do not restore the full build cache; their coverage
            // cache bundles the small set of Python link libraries instead.
            let bundled = out.join("python-libs");
            assert!(
                bundled.is_dir(),
                "neither {} nor {} exists",
                python.display(),
                bundled.display()
            );
            bundled
        };

        println!("cargo:rustc-link-search={}", lib_dir.display());
    }
}
