// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::collections::BTreeSet;
use std::ffi::OsString;
use std::fs;
use std::io::Read;
use std::path::Path;
use std::path::PathBuf;
use std::time::SystemTime;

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
/// relative paths, symlinks and file mtimes. When `--delete` is passed and an
/// input is a directory, stale entries in the corresponding destination
/// directory are removed after the copy. This replaces the external rsync
/// dependency used on Windows.
pub fn rsync_files(args: RsyncArgs) -> Result<()> {
    let prefix = Path::new(&args.prefix);
    let output_dir = Path::new(&args.output_dir);
    let mut delete = false;
    for arg in &args.extra_args {
        match arg.as_str() {
            "-a" => {}
            "--delete" => delete = true,
            other => bail!("unsupported rsync option: {other}"),
        }
    }
    fs::create_dir_all(output_dir)
        .with_context(|| format!("unable to create directory {}", output_dir.display()))?;
    let canonical_prefix = fs::canonicalize(prefix)
        .with_context(|| format!("unable to resolve build prefix {}", prefix.display()))?;
    let canonical_output = fs::canonicalize(output_dir).with_context(|| {
        format!(
            "unable to resolve output directory {}",
            output_dir.display()
        )
    })?;

    for input in &args.inputs {
        let relative = validated_relative(input)?;
        let source = prefix.join(relative);
        let canonical_source = fs::canonicalize(&source)
            .with_context(|| format!("unable to resolve build input {source:?}"))?;
        if !canonical_source.starts_with(&canonical_prefix) {
            bail!("build input path must stay within the build tree: {input}");
        }
        let destination = canonical_output.join(relative);
        if !destination.starts_with(&canonical_output) {
            bail!("build output path must stay within the output directory: {input}");
        }
        ensure_destination_ancestors_safe(&canonical_output, relative, input)?;
        copy_entry(&source, &destination, &canonical_prefix, delete)?;
    }

    Ok(())
}

fn ensure_destination_ancestors_safe(
    canonical_output: &Path,
    relative: &Utf8Path,
    input: &str,
) -> Result<()> {
    let normal_parts: Vec<&str> = relative
        .components()
        .filter_map(|component| match component {
            Utf8Component::Normal(part) => Some(part),
            _ => None,
        })
        .collect();
    let mut current = PathBuf::from(canonical_output);
    for part in &normal_parts[..normal_parts.len().saturating_sub(1)] {
        current.push(part);
        match fs::symlink_metadata(&current) {
            Ok(metadata) => {
                if is_link_like(&metadata) {
                    bail!("build output path must not traverse a symlink or junction: {input}");
                }
            }
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => break,
            Err(err) => {
                return Err(err).with_context(|| {
                    format!("unable to inspect build output path {}", current.display())
                });
            }
        }
    }
    Ok(())
}

fn is_link_like(metadata: &fs::Metadata) -> bool {
    if metadata.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
        metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
    }
    #[cfg(not(windows))]
    {
        false
    }
}

fn validated_relative(input: &str) -> Result<&Utf8Path> {
    let relative = Utf8Path::new(input);
    if input.is_empty() || relative.is_absolute() {
        bail!("build input path must be relative and stay within the build tree: {input}");
    }
    for component in relative.components() {
        match component {
            Utf8Component::CurDir => {}
            Utf8Component::Normal(part) => {
                if rejected_component(part) {
                    bail!("build input path is not a valid relative path: {input}");
                }
            }
            Utf8Component::Prefix(_) | Utf8Component::RootDir | Utf8Component::ParentDir => {
                bail!("build input path must be relative and stay within the build tree: {input}");
            }
        }
    }
    Ok(relative)
}

fn rejected_component(part: &str) -> bool {
    #[cfg(not(windows))]
    {
        let _ = part;
        false
    }
    #[cfg(windows)]
    {
        let trimmed = part.trim_end_matches([' ', '.']);
        if trimmed.is_empty() || trimmed.len() != part.len() {
            return true;
        }
        let stem = trimmed.split('.').next().unwrap_or(trimmed);
        let upper = stem.to_ascii_uppercase();
        if matches!(upper.as_str(), "CON" | "PRN" | "AUX" | "NUL") {
            return true;
        }
        for prefix in ["COM", "LPT"] {
            if let Some(number) = upper.strip_prefix(prefix) {
                if matches!(number, "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9") {
                    return true;
                }
            }
        }
        false
    }
}

fn copy_entry(source: &Path, destination: &Path, source_root: &Path, delete: bool) -> Result<()> {
    let metadata = fs::symlink_metadata(source)
        .with_context(|| format!("unable to inspect build input {}", source.display()))?;
    if is_link_like(&metadata) {
        copy_symlink(source, destination, source_root, delete)
    } else if metadata.is_dir() {
        copy_dir(source, destination, source_root, delete)
    } else {
        copy_file(source, destination, metadata)
    }
}

fn copy_dir(source: &Path, destination: &Path, source_root: &Path, delete: bool) -> Result<()> {
    let source_mtime = fs::metadata(source)
        .with_context(|| format!("unable to read metadata of {}", source.display()))?
        .modified()
        .with_context(|| format!("unable to read mtime of {}", source.display()))?;
    if let Ok(existing) = fs::symlink_metadata(destination) {
        if is_link_like(&existing) || !existing.is_dir() {
            remove_path(destination)?;
        }
    }
    fs::create_dir_all(destination)
        .with_context(|| format!("unable to create directory {}", destination.display()))?;

    let mut entries = Vec::new();
    let mut names = BTreeSet::<OsString>::new();
    for entry in fs::read_dir(source)
        .with_context(|| format!("unable to read directory {}", source.display()))?
    {
        let entry = entry?;
        let name = entry.file_name();
        names.insert(name.clone());
        entries.push((name, entry.path()));
    }

    if delete {
        for entry in fs::read_dir(destination)
            .with_context(|| format!("unable to read directory {}", destination.display()))?
        {
            let entry = entry?;
            if !names.contains(&entry.file_name()) {
                remove_path(&entry.path())?;
            }
        }
    }

    for (name, source_path) in entries {
        copy_entry(&source_path, &destination.join(name), source_root, delete)?;
    }
    set_file_mtime(destination, source_mtime, None)
}

fn copy_file(source: &Path, destination: &Path, source_meta: fs::Metadata) -> Result<()> {
    let source_mtime = source_meta
        .modified()
        .with_context(|| format!("unable to read mtime of {}", source.display()))?;
    if let Ok(existing) = fs::symlink_metadata(destination) {
        if is_link_like(&existing) {
            remove_path(destination)?;
        } else if existing.file_type().is_file() && existing.len() == source_meta.len() {
            let existing_mtime = existing.modified().ok();
            if existing_mtime == Some(source_mtime)
                || files_identical(source, destination).unwrap_or(false)
            {
                return set_file_mtime(destination, source_mtime, existing_mtime);
            }
            remove_path(destination)?;
        } else {
            remove_path(destination)?;
        }
    }
    if let Some(parent) = destination.parent() {
        fs::create_dir_all(parent)
            .with_context(|| format!("unable to create directory {}", parent.display()))?;
    }
    fs::copy(source, destination).with_context(|| {
        format!(
            "unable to copy {} to {}",
            source.display(),
            destination.display()
        )
    })?;
    set_file_mtime(destination, source_mtime, None)
}

fn files_identical(left: &Path, right: &Path) -> Result<bool> {
    let mut left_file =
        fs::File::open(left).with_context(|| format!("unable to open {}", left.display()))?;
    let mut right_file =
        fs::File::open(right).with_context(|| format!("unable to open {}", right.display()))?;
    let mut left_buf = [0u8; 8192];
    let mut right_buf = [0u8; 8192];
    loop {
        let left_read = left_file.read(&mut left_buf)?;
        let right_read = right_file.read(&mut right_buf)?;
        if left_read != right_read {
            return Ok(false);
        }
        if left_read == 0 {
            return Ok(true);
        }
        if left_buf[..left_read] != right_buf[..right_read] {
            return Ok(false);
        }
    }
}

fn set_file_mtime(path: &Path, mtime: SystemTime, current: Option<SystemTime>) -> Result<()> {
    if current == Some(mtime) {
        return Ok(());
    }
    filetime::set_file_mtime(path, filetime::FileTime::from_system_time(mtime))
        .with_context(|| format!("unable to set mtime of {}", path.display()))
}

fn copy_symlink(source: &Path, destination: &Path, source_root: &Path, delete: bool) -> Result<()> {
    let metadata = fs::symlink_metadata(source)
        .with_context(|| format!("unable to inspect link {}", source.display()))?;
    let target = fs::read_link(source)
        .with_context(|| format!("unable to read symlink {}", source.display()))?;
    let resolved_target = if target.is_absolute() {
        target.clone()
    } else {
        source
            .parent()
            .unwrap_or_else(|| Path::new(""))
            .join(&target)
    };
    let canonical_target = fs::canonicalize(&resolved_target).with_context(|| {
        format!(
            "unable to resolve link target {} of {}",
            resolved_target.display(),
            source.display()
        )
    })?;
    if !canonical_target.starts_with(source_root) {
        bail!(
            "build input symlink target must stay within the build tree: {}",
            source.display()
        );
    }
    if let Ok(existing) = fs::symlink_metadata(destination) {
        if is_link_like(&existing) && fs::read_link(destination).ok().as_ref() == Some(&target) {
            return Ok(());
        }
        remove_path(destination)?;
    }
    if let Some(parent) = destination.parent() {
        fs::create_dir_all(parent)
            .with_context(|| format!("unable to create directory {}", parent.display()))?;
    }
    #[cfg(unix)]
    {
        let _ = (&metadata, delete);
        std::os::unix::fs::symlink(&target, destination)
            .with_context(|| format!("unable to create symlink {}", destination.display()))?;
    }
    #[cfg(windows)]
    {
        use std::io::ErrorKind;
        use std::os::windows::fs::FileTypeExt;

        let target_is_dir =
            metadata.file_type().is_symlink_dir() || (metadata.is_dir() && is_link_like(&metadata));
        let result = if metadata.file_type().is_symlink() {
            if target_is_dir {
                std::os::windows::fs::symlink_dir(&target, destination)
            } else {
                std::os::windows::fs::symlink_file(&target, destination)
            }
        } else {
            // A junction can be recreated without symlink privileges.
            junction::create(&target, destination)
        };
        if let Err(err) = result {
            if err.kind() != ErrorKind::PermissionDenied {
                return Err(err).with_context(|| {
                    format!("unable to create symlink {}", destination.display())
                });
            }
            if target_is_dir {
                return copy_dir(source, destination, source_root, delete);
            }
            let followed = fs::metadata(source).with_context(|| {
                format!("unable to inspect symlink target {}", source.display())
            })?;
            return copy_file(source, destination, followed);
        }
    }
    #[cfg(not(any(unix, windows)))]
    {
        let _ = (&metadata, delete);
        bail!("symlinks are not supported on this platform");
    }
    Ok(())
}

fn remove_path(path: &Path) -> Result<()> {
    let metadata = match fs::symlink_metadata(path) {
        Ok(metadata) => metadata,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(err) => {
            return Err(err).with_context(|| format!("unable to inspect {}", path.display()));
        }
    };
    if is_directory_link(&metadata) {
        fs::remove_dir(path)
            .with_context(|| format!("unable to remove directory link {}", path.display()))
    } else if metadata.is_dir() {
        fs::remove_dir_all(path)
            .with_context(|| format!("unable to remove directory {}", path.display()))
    } else {
        fs::remove_file(path).with_context(|| format!("unable to remove {}", path.display()))
    }
}

fn is_directory_link(metadata: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::FileTypeExt;
        metadata.file_type().is_symlink_dir() || (metadata.is_dir() && is_link_like(metadata))
    }
    #[cfg(not(windows))]
    {
        let _ = metadata;
        false
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::time::Duration;
    use std::time::SystemTime;

    use super::validated_relative;
    use super::RsyncArgs;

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
        #[cfg(windows)]
        for input in ["foo. ", "foo ", "dir/CON", "dir/NUL.txt", "dir/COM1"] {
            assert!(validated_relative(input).is_err(), "{input}");
        }
    }

    #[test]
    fn syncs_directories_preserves_mtimes_and_deletes_stale_entries() {
        let root = std::env::temp_dir().join(format!(
            "clanki-rsync-test-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let prefix = root.join("src");
        let output = root.join("out");
        fs::create_dir_all(prefix.join("sub").join("nested")).unwrap();
        fs::create_dir_all(output.join("sub")).unwrap();
        let source_file = prefix.join("sub").join("keep.txt");
        let destination_file = output.join("sub").join("keep.txt");
        let stale_file = output.join("sub").join("stale.txt");
        let untouched_file = output.join("other.txt");
        fs::write(&source_file, "old").unwrap();
        let first_mtime = SystemTime::UNIX_EPOCH + Duration::from_secs(1_000_000);
        set_mtime(&source_file, first_mtime);
        set_mtime(&prefix.join("sub").join("nested"), first_mtime);
        set_mtime(&prefix.join("sub"), first_mtime);
        fs::write(&destination_file, "different").unwrap();
        fs::write(&stale_file, "stale").unwrap();
        fs::write(&untouched_file, "outside input").unwrap();

        let args = || RsyncArgs {
            extra_args: vec!["-a".into(), "--delete".into()],
            prefix: prefix.to_string_lossy().into_owned(),
            inputs: vec!["sub".into()],
            output_dir: output.to_string_lossy().into_owned(),
        };
        super::rsync_files(args()).unwrap();
        assert_eq!(fs::read_to_string(&destination_file).unwrap(), "old");
        assert_eq!(
            fs::metadata(&destination_file).unwrap().modified().unwrap(),
            first_mtime
        );
        assert_eq!(
            fs::metadata(output.join("sub").join("nested"))
                .unwrap()
                .modified()
                .unwrap(),
            first_mtime
        );
        assert_eq!(
            fs::metadata(output.join("sub"))
                .unwrap()
                .modified()
                .unwrap(),
            first_mtime
        );
        assert!(!stale_file.exists());
        assert!(untouched_file.exists());

        fs::write(&source_file, "new").unwrap();
        let second_mtime = SystemTime::UNIX_EPOCH + Duration::from_secs(2_000_000);
        set_mtime(&source_file, second_mtime);
        super::rsync_files(args()).unwrap();
        assert_eq!(fs::read_to_string(&destination_file).unwrap(), "new");
        assert_eq!(
            fs::metadata(&destination_file).unwrap().modified().unwrap(),
            second_mtime
        );
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn rejects_destination_ancestor_that_is_a_link() {
        let root = unique_temp_root("ancestor-link");
        let prefix = root.join("src");
        let output = root.join("out");
        let escaped = root.join("escaped");
        fs::create_dir_all(prefix.join("sub").join("nested")).unwrap();
        fs::write(prefix.join("sub").join("nested").join("leak.txt"), "leak").unwrap();
        fs::create_dir_all(&output).unwrap();
        fs::create_dir_all(&escaped).unwrap();
        create_directory_link(&escaped, &output.join("sub"));

        let error = super::rsync_files(RsyncArgs {
            extra_args: Vec::new(),
            prefix: prefix.to_string_lossy().into_owned(),
            inputs: vec!["sub/nested".into()],
            output_dir: output.to_string_lossy().into_owned(),
        })
        .unwrap_err();
        assert!(error.to_string().contains("symlink or junction"), "{error}");
        assert!(!escaped.join("nested").join("leak.txt").exists());
        remove_directory_link(&output.join("sub"));
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn replaces_linked_destination_root_without_following_it() {
        let root = unique_temp_root("root-link");
        let prefix = root.join("src");
        let output = root.join("out");
        let escaped = root.join("escaped");
        fs::create_dir_all(prefix.join("sub")).unwrap();
        fs::write(prefix.join("sub").join("kept.txt"), "kept").unwrap();
        fs::create_dir_all(&output).unwrap();
        fs::create_dir_all(&escaped).unwrap();
        create_directory_link(&escaped, &output.join("sub"));

        super::rsync_files(RsyncArgs {
            extra_args: Vec::new(),
            prefix: prefix.to_string_lossy().into_owned(),
            inputs: vec!["sub".into()],
            output_dir: output.to_string_lossy().into_owned(),
        })
        .unwrap();
        assert!(!escaped.join("kept.txt").exists());
        assert!(output.join("sub").is_dir());
        assert!(!output.join("sub").is_symlink());
        assert_eq!(
            fs::read_to_string(output.join("sub").join("kept.txt")).unwrap(),
            "kept"
        );
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn preserves_source_directory_links() {
        let root = unique_temp_root("source-link");
        let prefix = root.join("src");
        let output = root.join("out");
        let shared = prefix.join("shared");
        fs::create_dir_all(&shared).unwrap();
        fs::write(shared.join("marker.txt"), "shared").unwrap();
        fs::create_dir_all(prefix.join("sub")).unwrap();
        create_directory_link(&shared, &prefix.join("sub").join("link"));

        super::rsync_files(RsyncArgs {
            extra_args: Vec::new(),
            prefix: prefix.to_string_lossy().into_owned(),
            inputs: vec!["sub".into()],
            output_dir: output.to_string_lossy().into_owned(),
        })
        .unwrap();

        let copied_link = output.join("sub").join("link");
        let metadata = fs::symlink_metadata(&copied_link).unwrap();
        assert!(super::is_link_like(&metadata));
        assert_eq!(
            fs::read_to_string(copied_link.join("marker.txt")).unwrap(),
            "shared"
        );
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn rejects_source_link_escaping_build_tree() {
        let root = unique_temp_root("escaping-link");
        let prefix = root.join("src");
        let output = root.join("out");
        let escaped = root.join("escaped");
        fs::create_dir_all(&escaped).unwrap();
        fs::write(escaped.join("secret.txt"), "secret").unwrap();
        fs::create_dir_all(prefix.join("sub")).unwrap();
        create_directory_link(&escaped, &prefix.join("sub").join("link"));

        let error = super::rsync_files(RsyncArgs {
            extra_args: Vec::new(),
            prefix: prefix.to_string_lossy().into_owned(),
            inputs: vec!["sub".into()],
            output_dir: output.to_string_lossy().into_owned(),
        })
        .unwrap_err();
        assert!(
            error
                .to_string()
                .contains("symlink target must stay within the build tree"),
            "{error}"
        );
        assert!(!output.join("sub").join("link").exists());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn rejects_unknown_extra_args() {
        let error = super::rsync_files(RsyncArgs {
            extra_args: vec!["--exclude".into()],
            prefix: "prefix".into(),
            inputs: Vec::new(),
            output_dir: "out".into(),
        })
        .unwrap_err();
        assert!(
            error.to_string().contains("unsupported rsync option"),
            "{error}"
        );
    }

    #[cfg(windows)]
    #[test]
    fn replaces_same_size_same_mtime_file_link_without_following_it() {
        let root = unique_temp_root("file-link-same");
        let prefix = root.join("src");
        let output = root.join("out");
        let escaped = root.join("escaped.txt");
        let source = prefix.join("sub").join("same.txt");
        let destination = output.join("sub").join("same.txt");
        fs::create_dir_all(prefix.join("sub")).unwrap();
        fs::create_dir_all(output.join("sub")).unwrap();
        fs::write(&source, "same content").unwrap();
        fs::write(&escaped, "same content").unwrap();
        let mtime = SystemTime::UNIX_EPOCH + Duration::from_secs(1_500_000);
        set_mtime(&source, mtime);
        set_mtime(&escaped, mtime);
        create_file_link(&escaped, &destination);

        super::rsync_files(RsyncArgs {
            extra_args: Vec::new(),
            prefix: prefix.to_string_lossy().into_owned(),
            inputs: vec!["sub/same.txt".into()],
            output_dir: output.to_string_lossy().into_owned(),
        })
        .unwrap();

        let metadata = fs::symlink_metadata(&destination).unwrap();
        assert!(!super::is_link_like(&metadata));
        assert!(metadata.file_type().is_file());
        assert_eq!(fs::read_to_string(&destination).unwrap(), "same content");
        assert_eq!(
            fs::symlink_metadata(&escaped).unwrap().modified().unwrap(),
            mtime
        );
        assert_eq!(fs::read_to_string(&escaped).unwrap(), "same content");
        fs::remove_dir_all(&root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn preserves_source_file_symlinks() {
        let root = unique_temp_root("file-link");
        let prefix = root.join("src");
        let output = root.join("out");
        fs::create_dir_all(prefix.join("sub")).unwrap();
        fs::write(prefix.join("sub").join("target.txt"), "target").unwrap();
        std::os::unix::fs::symlink("target.txt", prefix.join("sub").join("link.txt")).unwrap();

        super::rsync_files(RsyncArgs {
            extra_args: Vec::new(),
            prefix: prefix.to_string_lossy().into_owned(),
            inputs: vec!["sub".into()],
            output_dir: output.to_string_lossy().into_owned(),
        })
        .unwrap();

        let copied_link = output.join("sub").join("link.txt");
        assert!(fs::symlink_metadata(&copied_link)
            .unwrap()
            .file_type()
            .is_symlink());
        assert_eq!(fs::read_to_string(&copied_link).unwrap(), "target");
        fs::remove_dir_all(&root).unwrap();
    }

    fn unique_temp_root(label: &str) -> std::path::PathBuf {
        let path = std::env::temp_dir().join(format!(
            "clanki-rsync-{label}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir_all(&path).unwrap();
        path
    }

    fn create_directory_link(target: &std::path::Path, link: &std::path::Path) {
        #[cfg(unix)]
        std::os::unix::fs::symlink(target, link).unwrap();
        #[cfg(windows)]
        junction::create(target, link).unwrap();
        #[cfg(not(any(unix, windows)))]
        panic!("directory links are not supported on this platform");
    }

    fn create_file_link(target: &std::path::Path, link: &std::path::Path) {
        #[cfg(unix)]
        std::os::unix::fs::symlink(target, link).unwrap();
        #[cfg(windows)]
        std::os::windows::fs::symlink_file(target, link).unwrap();
        #[cfg(not(any(unix, windows)))]
        panic!("file links are not supported on this platform");
    }

    fn remove_directory_link(link: &std::path::Path) {
        #[cfg(unix)]
        fs::remove_file(link).unwrap();
        #[cfg(windows)]
        fs::remove_dir(link).unwrap();
    }

    fn set_mtime(path: &std::path::Path, time: SystemTime) {
        filetime::set_file_mtime(path, filetime::FileTime::from_system_time(time)).unwrap();
    }
}
