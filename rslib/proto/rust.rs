// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::Path;
use std::path::PathBuf;
use std::time::Duration;
use std::time::SystemTime;

use anki_io::create_dir_all;
use anki_io::read_file;
use anki_io::write_file_if_changed;
use anki_proto_gen::add_must_use_annotations;
use anki_proto_gen::determine_if_message_is_empty;
use anyhow::Context;
use anyhow::Result;
use prost_reflect::DescriptorPool;

pub fn write_rust_protos(descriptors_path: PathBuf) -> Result<DescriptorPool> {
    set_protoc_path();
    let proto_dir = PathBuf::from("../../proto");
    let paths = gather_proto_paths(&proto_dir)?;
    let out_dir = PathBuf::from(env::var("OUT_DIR").unwrap());
    let tmp_descriptors = out_dir.join("descriptors.tmp");
    let previous_outputs = snapshot_outputs(&out_dir)?;
    prost_build::Config::new()
        .out_dir(&out_dir)
        .file_descriptor_set_path(&tmp_descriptors)
        .type_attribute(
            "Deck.Filtered.SearchTerm.Order",
            "#[derive(strum::EnumIter)]",
        )
        .type_attribute(
            "Deck.Normal.DayLimit",
            "#[derive(Eq, serde::Deserialize, serde::Serialize)]",
        )
        .type_attribute("HelpPageLinkRequest.HelpPage", "#[derive(strum::EnumIter)]")
        .type_attribute("CsvMetadata.Delimiter", "#[derive(strum::EnumIter)]")
        .type_attribute(
            "Preferences.BackupLimits",
            "#[derive(serde::Deserialize, serde::Serialize)]",
        )
        .type_attribute(
            "CsvMetadata.DupeResolution",
            "#[derive(serde::Deserialize, serde::Serialize)]",
        )
        .type_attribute(
            "CsvMetadata.MatchScope",
            "#[derive(serde::Deserialize, serde::Serialize)]",
        )
        .type_attribute(
            "ImportAnkiPackageUpdateCondition",
            "#[derive(serde::Deserialize, serde::Serialize)]",
        )
        .compile_protos(paths.as_slice(), &[proto_dir])
        .context("prost build")?;

    let descriptors = read_file(&tmp_descriptors)?;
    create_dir_all(
        descriptors_path
            .parent()
            .context("missing parent of descriptor")?,
    )?;
    write_file_if_changed(descriptors_path, &descriptors)?;

    let pool = DescriptorPool::decode(descriptors.as_ref())?;
    add_must_use_annotations(
        &out_dir,
        |path| path.file_name().unwrap().starts_with("anki."),
        |path, name| determine_if_message_is_empty(&pool, path, name),
    )?;
    restore_unchanged_output_mtimes(&out_dir, &previous_outputs)?;
    Ok(pool)
}

/// prost_build always rewrites its generated files, which makes cargo treat
/// the build script as permanently stale. Put back the old timestamps for
/// files whose contents did not change so cargo can reuse cached artifacts.
fn restore_unchanged_output_mtimes(
    out_dir: &Path,
    previous: &BTreeMap<PathBuf, (Vec<u8>, SystemTime)>,
) -> Result<()> {
    let reference = out_dir
        .parent()
        .map(|parent| parent.join("output"))
        .and_then(|path| fs::metadata(path).ok())
        .and_then(|meta| meta.modified().ok())
        .unwrap_or_else(SystemTime::now)
        .checked_sub(Duration::from_secs(1))
        .unwrap_or(SystemTime::UNIX_EPOCH);
    for entry in fs::read_dir(out_dir)? {
        let path = entry?.path();
        let Some((old_contents, old_mtime)) = previous.get(&path) else {
            continue;
        };
        if fs::read(&path).ok().as_ref() != Some(old_contents) {
            continue;
        }
        let mtime = old_mtime.min(&reference).to_owned();
        let file = fs::OpenOptions::new().write(true).open(&path)?;
        file.set_times(fs::FileTimes::new().set_modified(mtime))?;
    }
    Ok(())
}

fn snapshot_outputs(out_dir: &Path) -> Result<BTreeMap<PathBuf, (Vec<u8>, SystemTime)>> {
    let mut snapshot = BTreeMap::new();
    if out_dir.is_dir() {
        for entry in fs::read_dir(out_dir)? {
            let path = entry?.path();
            if path.is_file() {
                let contents = fs::read(&path)?;
                let mtime = fs::metadata(&path)?.modified()?;
                snapshot.insert(path, (contents, mtime));
            }
        }
    }
    Ok(snapshot)
}

fn gather_proto_paths(proto_dir: &Path) -> Result<Vec<PathBuf>> {
    let mut paths = vec![];
    for entry in proto_dir.join("anki").read_dir().unwrap() {
        let path = entry.unwrap().path();
        if path
            .file_name()
            .unwrap()
            .to_str()
            .unwrap()
            .ends_with(".proto")
        {
            println!("cargo:rerun-if-changed={}", path.to_str().unwrap());
            paths.push(path);
        }
    }
    paths.sort();
    Ok(paths)
}

/// Set PROTOC to the custom path provided by PROTOC_BINARY, or add .exe to
/// the standard path if on Windows.
fn set_protoc_path() {
    if let Ok(custom_protoc) = env::var("PROTOC_BINARY") {
        env::set_var("PROTOC", custom_protoc);
    } else if let Ok(bundled_protoc) = env::var("PROTOC") {
        if cfg!(windows) && !bundled_protoc.ends_with(".exe") {
            env::set_var("PROTOC", format!("{bundled_protoc}.exe"));
        }
    }
}
