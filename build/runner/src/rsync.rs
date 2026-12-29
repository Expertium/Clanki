// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anyhow::bail;
use anyhow::Context;
use anyhow::Result;
use camino::Utf8Component;
use camino::Utf8Path;
use clap::Args;

#[derive(Args)]
pub struct RsyncArgs {
    #[arg(long, value_delimiter(','), allow_hyphen_values(true))]
    extra_args: Vec<String>,
    #[arg(long)]
    prefix: String,
    #[arg(long, required(true), num_args(..))]
    inputs: Vec<String>,
    #[arg(long)]
    output_dir: String,
}

/// Copies the listed inputs from `prefix` into `output_dir`, preserving their
/// relative paths. When `--delete` is passed and an input is a directory, any
/// existing files in the corresponding destination directory are removed first.
/// This replaces the external rsync dependency used on Windows.
pub fn rsync_files(args: RsyncArgs) -> Result<()> {
    let prefix = Utf8Path::new(&args.prefix);
    let output_dir = Utf8Path::new(&args.output_dir);
    let delete = args.extra_args.iter().any(|arg| arg == "--delete");

    for input in &args.inputs {
        let relative = validated_relative(input)?;
        let source = prefix.join(relative);
        let destination = output_dir.join(relative);
        copy_entry(&source, &destination, delete)?;
    }

    Ok(())
}

fn validated_relative(input: &str) -> Result<&Utf8Path> {
    let relative = Utf8Path::new(input);
    if relative.is_absolute()
        || relative.components().any(|component| {
            matches!(
                component,
                Utf8Component::Prefix(_) | Utf8Component::RootDir | Utf8Component::ParentDir
            )
        })
    {
        bail!("build input path must be relative and stay within the build tree: {input}");
    }
    Ok(relative)
}

fn copy_entry(source: &Utf8Path, destination: &Utf8Path, delete: bool) -> Result<()> {
    let metadata = std::fs::metadata(source)
        .with_context(|| format!("unable to inspect build input {source}"))?;
    if metadata.is_dir() {
        if delete && destination.exists() {
            std::fs::remove_dir_all(destination)
                .with_context(|| format!("unable to remove {destination}"))?;
        }
        std::fs::create_dir_all(destination)
            .with_context(|| format!("unable to create directory {destination}"))?;
        for entry in std::fs::read_dir(source)
            .with_context(|| format!("unable to read directory {source}"))?
        {
            let entry = entry?;
            let relative_name = Utf8Path::from_path(&entry.path())
                .context("build paths must be valid UTF-8")?
                .file_name()
                .context("build path has no file name")?
                .to_owned();
            copy_entry(
                &source.join(&relative_name),
                &destination.join(&relative_name),
                false,
            )?;
        }
    } else {
        if let Some(parent) = destination.parent() {
            std::fs::create_dir_all(parent)
                .with_context(|| format!("unable to create directory {parent}"))?;
        }
        std::fs::copy(source, destination)
            .with_context(|| format!("unable to copy {source} to {destination}"))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::validated_relative;

    #[test]
    fn rejects_inputs_outside_build_tree() {
        for input in ["../foo", "/abs", "dir/../../x"] {
            assert!(validated_relative(input).is_err(), "{input}");
        }
        #[cfg(windows)]
        assert!(validated_relative("C:\\Windows").is_err());
        for input in ["foo", "foo/bar", "./foo"] {
            assert!(validated_relative(input).is_ok(), "{input}");
        }
    }
}
