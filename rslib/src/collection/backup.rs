// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::fs::read_dir;
use std::fs::remove_file;
use std::fs::DirEntry;
use std::path::Path;
use std::path::PathBuf;
use std::thread;
use std::thread::JoinHandle;
use std::time::SystemTime;

use anki_io::copy_locked_db_file;
use anki_io::new_tempfile_in_parent_of;
use anki_proto::config::preferences::BackupLimits;
use chrono::prelude::*;
use itertools::Itertools;
use tempfile::NamedTempFile;
use tracing::error;

use crate::import_export::package::export_colpkg_from_file;
use crate::prelude::*;

const BACKUP_FORMAT_STRING: &str = "backup-%Y-%m-%d-%H.%M.%S.colpkg";

impl Collection {
    /// Create a backup if enough time has elapsed, or if forced.
    /// Returns a handle that can be awaited if a backup was created.
    pub fn maybe_backup(
        &mut self,
        backup_folder: impl AsRef<Path> + Send + 'static,
        force: bool,
    ) -> Result<Option<JoinHandle<Result<()>>>> {
        self.maybe_backup_with_hook(backup_folder, force, || {})
    }

    fn maybe_backup_with_hook(
        &mut self,
        backup_folder: impl AsRef<Path> + Send + 'static,
        force: bool,
        before_export: impl FnOnce() + Send + 'static,
    ) -> Result<Option<JoinHandle<Result<()>>>> {
        if !self.changed_since_last_backup()? {
            return Ok(None);
        }
        let limits = self.get_backup_limits();
        if !force && has_recent_backup(backup_folder.as_ref(), limits.minimum_interval_mins)? {
            return Ok(None);
        }
        let tr = self.tr.clone();
        self.storage.checkpoint()?;
        let snapshot = new_tempfile_in_parent_of(&self.col_path)?;
        copy_locked_db_file(&self.col_path, snapshot.path())?;
        self.update_last_backup_timestamp()?;
        Ok(Some(thread::spawn(move || {
            backup_inner(snapshot, &backup_folder, limits, &tr, before_export)
        })))
    }
}

fn has_recent_backup(backup_folder: &Path, recent_mins: u32) -> Result<bool> {
    let recent_secs = (recent_mins * 60) as u64;
    let now = SystemTime::now();
    Ok(read_dir(backup_folder)?
        .filter_map(|res| res.ok())
        .filter_map(|entry| entry.metadata().ok())
        .filter_map(|meta| {
            // created time unsupported on Android
            #[cfg(target_os = "android")]
            {
                meta.modified().ok()
            }
            #[cfg(not(target_os = "android"))]
            {
                meta.created().ok()
            }
        })
        .filter_map(|time| now.duration_since(time).ok())
        .any(|duration| duration.as_secs() < recent_secs))
}

fn backup_inner<P: AsRef<Path>>(
    snapshot: NamedTempFile,
    backup_folder: P,
    limits: BackupLimits,
    tr: &I18n,
    before_export: impl FnOnce(),
) -> Result<()> {
    before_export();
    let out_path = backup_folder
        .as_ref()
        .join(Local::now().format(BACKUP_FORMAT_STRING).to_string());
    export_colpkg_from_file(out_path, snapshot.path(), tr)?;
    thin_backups(backup_folder, limits)
}

fn thin_backups<P: AsRef<Path>>(backup_folder: P, limits: BackupLimits) -> Result<()> {
    let backups =
        read_dir(backup_folder)?.filter_map(|entry| entry.ok().and_then(Backup::from_entry));
    let obsolete_backups = BackupFilter::new(Local::now(), limits).obsolete_backups(backups);
    for backup in obsolete_backups {
        if let Err(error) = remove_file(&backup.path) {
            error!("failed to remove {:?}: {error:?}", &backup.path);
        };
    }

    Ok(())
}

#[derive(Debug, PartialEq, Eq, Clone)]
struct Backup {
    path: PathBuf,
    datetime: DateTime<Local>,
}

impl Backup {
    /// Serial day number
    fn day(&self) -> i32 {
        self.datetime.num_days_from_ce()
    }

    /// Serial week number, starting on Monday
    fn week(&self) -> i32 {
        // Day 1 (01/01/01) was a Monday, meaning week rolled over on Sunday (when day %
        // 7 == 0). We subtract 1 to shift the rollover to Monday.
        (self.day() - 1) / 7
    }

    /// Serial month number
    fn month(&self) -> u32 {
        self.datetime.year() as u32 * 12 + self.datetime.month()
    }

    fn from_entry(entry: DirEntry) -> Option<Self> {
        let file_name = entry.file_name();
        let datetime = NaiveDateTime::parse_from_str(file_name.to_str()?, BACKUP_FORMAT_STRING)
            .ok()
            .and_then(|datetime| Local.from_local_datetime(&datetime).latest())?;
        Some(Self {
            path: entry.path(),
            datetime,
        })
    }
}

#[derive(Debug)]
struct BackupFilter {
    yesterday: i32,
    last_kept_day: i32,
    last_kept_week: i32,
    last_kept_month: u32,
    limits: BackupLimits,
    obsolete: Vec<Backup>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum BackupStage {
    Daily,
    Weekly,
    Monthly,
}

impl BackupFilter {
    fn new(today: DateTime<Local>, limits: BackupLimits) -> Self {
        Self {
            yesterday: today.num_days_from_ce() - 1,
            last_kept_day: i32::MAX,
            last_kept_week: i32::MAX,
            last_kept_month: u32::MAX,
            limits,
            obsolete: Vec::new(),
        }
    }

    fn obsolete_backups(mut self, backups: impl Iterator<Item = Backup>) -> Vec<Backup> {
        use BackupStage::*;

        for backup in backups
            .sorted_unstable_by_key(|b| b.datetime.timestamp())
            .rev()
        {
            if self.is_recent(&backup) {
                self.mark_fresh(None, backup);
            } else if self.remaining(Daily) {
                self.mark_fresh_or_obsolete(Daily, backup);
            } else if self.remaining(Weekly) {
                self.mark_fresh_or_obsolete(Weekly, backup);
            } else if self.remaining(Monthly) {
                self.mark_fresh_or_obsolete(Monthly, backup);
            } else {
                self.mark_obsolete(backup);
            }
        }

        self.obsolete
    }

    fn is_recent(&self, backup: &Backup) -> bool {
        backup.day() >= self.yesterday
    }

    fn remaining(&self, stage: BackupStage) -> bool {
        match stage {
            BackupStage::Daily => self.limits.daily > 0,
            BackupStage::Weekly => self.limits.weekly > 0,
            BackupStage::Monthly => self.limits.monthly > 0,
        }
    }

    fn mark_fresh_or_obsolete(&mut self, stage: BackupStage, backup: Backup) {
        let keep = match stage {
            BackupStage::Daily => backup.day() < self.last_kept_day,
            BackupStage::Weekly => backup.week() < self.last_kept_week,
            BackupStage::Monthly => backup.month() < self.last_kept_month,
        };
        if keep {
            self.mark_fresh(Some(stage), backup);
        } else {
            self.mark_obsolete(backup);
        }
    }

    /// Adjusts limits as per the stage of the kept backup, and last kept times.
    fn mark_fresh(&mut self, stage: Option<BackupStage>, backup: Backup) {
        self.last_kept_day = backup.day();
        self.last_kept_week = backup.week();
        self.last_kept_month = backup.month();
        match stage {
            None => (),
            Some(BackupStage::Daily) => self.limits.daily -= 1,
            Some(BackupStage::Weekly) => self.limits.weekly -= 1,
            Some(BackupStage::Monthly) => self.limits.monthly -= 1,
        }
    }

    fn mark_obsolete(&mut self, backup: Backup) {
        self.obsolete.push(backup);
    }
}

#[cfg(test)]
mod test {
    use std::fs::File;

    use tempfile::tempdir;
    use zip::ZipArchive;

    use super::*;
    use crate::collection::CollectionBuilder;

    macro_rules! backup {
        ($num_days_from_ce:expr) => {
            Backup {
                datetime: Local
                    .from_local_datetime(
                        &NaiveDate::from_num_days_from_ce_opt($num_days_from_ce)
                            .unwrap()
                            .and_hms_opt(0, 0, 0)
                            .unwrap(),
                    )
                    .latest()
                    .unwrap(),
                path: PathBuf::new(),
            }
        };
        ($year:expr, $month:expr, $day:expr) => {
            Backup {
                datetime: Local
                    .with_ymd_and_hms($year, $month, $day, 0, 0, 0)
                    .latest()
                    .unwrap(),
                path: PathBuf::new(),
            }
        };
        ($year:expr, $month:expr, $day:expr, $hour:expr, $min:expr, $sec:expr) => {
            Backup {
                datetime: Local
                    .with_ymd_and_hms($year, $month, $day, $hour, $min, $sec)
                    .latest()
                    .unwrap(),
                path: PathBuf::new(),
            }
        };
    }

    #[test]
    fn backup_writes_a_collection_snapshot_and_removes_the_temp_file() -> Result<()> {
        let dir = tempdir()?;
        let col_path = dir.path().join("collection.anki2");
        let backup_folder = dir.path().join("backups");
        std::fs::create_dir_all(&backup_folder)?;
        let mut col = CollectionBuilder::new(&col_path).build()?;

        let task = col.maybe_backup(backup_folder.clone(), true)?.unwrap();
        task.join().unwrap()?;

        let entries: Vec<_> = read_dir(&backup_folder)?
            .map(|entry| entry.unwrap().file_name())
            .collect();
        assert_eq!(entries.len(), 1, "only the backup should remain");
        let backup_name = entries[0].to_string_lossy();
        assert!(backup_name.starts_with("backup-"));
        assert!(backup_name.ends_with(".colpkg"));
        let archive = ZipArchive::new(File::open(backup_folder.join(backup_name.as_ref()))?)?;
        assert!(archive
            .file_names()
            .filter_map(|name| name.ok())
            .any(|name| name == "collection.anki21b"));
        Ok(())
    }

    #[test]
    fn backup_snapshot_temp_file_is_beside_collection_not_in_backup_folder() -> Result<()> {
        let dir = tempdir()?;
        let col_path = dir.path().join("collection.anki2");
        let backup_folder = dir.path().join("backups");
        std::fs::create_dir_all(&backup_folder)?;
        let mut col = CollectionBuilder::new(&col_path).build()?;

        let mid = col.basic_notetype().id.0;
        let mut big = vec![0u8; 32 * 1024 * 1024];
        let mut state = 0x1234_5678u32;
        for chunk in big.chunks_mut(4) {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            let bytes = state.to_le_bytes();
            chunk.copy_from_slice(&bytes[..chunk.len()]);
        }
        col.storage.db.execute(
            "insert into notes (guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) \
             values ('g', ?1, 0, 0, '', ?2, '', 0, 0, '')",
            rusqlite::params![mid, big],
        )?;

        let barrier = std::sync::Arc::new(std::sync::Barrier::new(2));
        let thread_barrier = barrier.clone();
        let task = col
            .maybe_backup_with_hook(backup_folder.clone(), true, move || {
                thread_barrier.wait();
                thread_barrier.wait();
            })?
            .unwrap();
        barrier.wait();
        let mut saw_root_temp = false;
        let mut saw_backup_temp = false;
        for entry in read_dir(dir.path())? {
            if entry?.file_name().to_string_lossy().starts_with(".tmp") {
                saw_root_temp = true;
            }
        }
        for entry in read_dir(&backup_folder)? {
            if entry?.file_name().to_string_lossy().starts_with(".tmp") {
                saw_backup_temp = true;
            }
        }
        barrier.wait();
        task.join().unwrap()?;

        assert!(
            saw_root_temp,
            "snapshot temp file should be beside collection"
        );
        assert!(
            !saw_backup_temp,
            "snapshot temp file must never be created in backups folder"
        );
        assert!(read_dir(dir.path())?.all(|entry| {
            !entry
                .unwrap()
                .file_name()
                .to_string_lossy()
                .starts_with(".tmp")
        }));
        Ok(())
    }

    #[test]
    fn thinning_manual() {
        let today = Local
            .with_ymd_and_hms(2022, 2, 22, 0, 0, 0)
            .latest()
            .unwrap();
        let limits = BackupLimits {
            daily: 3,
            weekly: 2,
            monthly: 1,
            ..Default::default()
        };

        // true => should be removed
        let backups = [
            // grace period
            (backup!(2022, 2, 22), false),
            (backup!(2022, 2, 22), false),
            (backup!(2022, 2, 21), false),
            // daily
            (backup!(2022, 2, 20, 6, 0, 0), true),
            (backup!(2022, 2, 20, 18, 0, 0), false),
            (backup!(2022, 2, 10), false),
            (backup!(2022, 2, 9), false),
            // weekly
            (backup!(2022, 2, 7), true), // Monday, week already backed up
            (backup!(2022, 2, 6, 1, 0, 0), true),
            (backup!(2022, 2, 6, 2, 0, 0), false),
            (backup!(2022, 1, 6), false),
            // monthly
            (backup!(2022, 1, 5), true),
            (backup!(2021, 12, 24), false),
            (backup!(2021, 12, 1), true),
            (backup!(2021, 11, 1), true),
        ];

        let expected: Vec<_> = backups
            .iter()
            .filter(|b| b.1)
            .map(|b| b.0.clone())
            .collect();
        let obsolete_backups =
            BackupFilter::new(today, limits).obsolete_backups(backups.into_iter().map(|b| b.0));

        assert_eq!(obsolete_backups, expected);
    }

    #[test]
    fn thinning_generic() {
        let today = Local
            .with_ymd_and_hms(2022, 1, 1, 0, 0, 0)
            .latest()
            .unwrap();
        let today_ce_days = today.num_days_from_ce();
        let limits = BackupLimits {
            // config defaults
            daily: 12,
            weekly: 10,
            monthly: 9,
            ..Default::default()
        };
        let backups: Vec<_> = (1..366).map(|i| backup!(today_ce_days - i)).collect();
        let mut expected = Vec::new();

        // one day grace period, then daily backups
        let mut backup_iter = backups.iter().skip(1 + limits.daily as usize);

        // weekly backups from the last day of the week (Sunday)
        for _ in 0..limits.weekly {
            for backup in backup_iter.by_ref() {
                if backup.datetime.weekday() == Weekday::Sun {
                    break;
                } else {
                    expected.push(backup.clone())
                }
            }
        }

        // monthly backups from the last day of the month
        for _ in 0..limits.monthly {
            for backup in backup_iter.by_ref() {
                if backup.datetime.month()
                    != backup.datetime.date_naive().succ_opt().unwrap().month()
                {
                    break;
                } else {
                    expected.push(backup.clone())
                }
            }
        }

        // limits reached; collect rest
        expected.extend(backup_iter.cloned());

        let obsolete_backups =
            BackupFilter::new(today, limits).obsolete_backups(backups.into_iter());
        assert_eq!(obsolete_backups, expected);
    }
}
