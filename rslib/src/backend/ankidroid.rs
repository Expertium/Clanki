// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::generic;

use super::Backend;
use crate::ankidroid::db;
use crate::ankidroid::error::debug_produce_error;
use crate::prelude::*;
use crate::scheduler::timing;
use crate::scheduler::timing::fixed_offset_from_minutes;
use crate::services::BackendAnkidroidService;

impl BackendAnkidroidService for Backend {
    fn sched_timing_today_legacy(
        &self,
        input: anki_proto::ankidroid::SchedTimingTodayLegacyRequest,
    ) -> Result<anki_proto::scheduler::SchedTimingTodayResponse> {
        timing::sched_timing_today(
            TimestampSecs::from(input.created_secs),
            TimestampSecs::from(input.now_secs),
            input.created_mins_west.map(fixed_offset_from_minutes),
            fixed_offset_from_minutes(input.now_mins_west),
            Some(input.rollover_hour as u8),
        )
        .map(Into::into)
    }

    fn local_minutes_west_legacy(&self, input: generic::Int64) -> Result<generic::Int32> {
        Ok(generic::Int32 {
            val: timing::local_minutes_west_for_stamp(input.val.into())?,
        })
    }

    fn set_page_size(&self, input: generic::Int64) -> Result<()> {
        // we don't require an open collection, but should avoid modifying this
        // concurrently
        let _guard = self.col.lock();
        db::set_max_page_size(input.val as usize);
        Ok(())
    }

    fn debug_produce_error(&self, input: generic::String) -> Result<()> {
        Err(debug_produce_error(&input.val))
    }
}

impl From<crate::scheduler::timing::SchedTimingToday>
    for anki_proto::scheduler::SchedTimingTodayResponse
{
    fn from(
        t: crate::scheduler::timing::SchedTimingToday,
    ) -> anki_proto::scheduler::SchedTimingTodayResponse {
        anki_proto::scheduler::SchedTimingTodayResponse {
            days_elapsed: t.days_elapsed,
            next_day_at: t.next_day_at.0,
        }
    }
}

#[cfg(test)]
mod tests {
    use anki_i18n::I18n;

    use super::*;

    #[test]
    fn backend_ankidroid_wrappers() -> Result<()> {
        let backend = Backend::new(I18n::template_only(), false);
        let timing = BackendAnkidroidService::sched_timing_today_legacy(
            &backend,
            anki_proto::ankidroid::SchedTimingTodayLegacyRequest {
                created_secs: 0,
                now_secs: 1_700_000_000,
                created_mins_west: Some(0),
                now_mins_west: 0,
                rollover_hour: 4,
            },
        )?;
        assert!(timing.next_day_at > 0);
        let local = BackendAnkidroidService::local_minutes_west_legacy(
            &backend,
            generic::Int64 { val: 1_700_000_000 },
        )?;
        assert!(local.val.abs() < 24 * 60);
        {
            let _lock = db::PAGE_SIZE_TEST_LOCK.lock().unwrap();
            let _restore = db::PageSizeGuard::capture();
            BackendAnkidroidService::set_page_size(&backend, generic::Int64 { val: 500 })?;
            assert_eq!(db::get_max_page_size(), 500);
        }
        let err = BackendAnkidroidService::debug_produce_error(
            &backend,
            generic::String { val: "db".into() },
        );
        assert!(err.is_err());
        Ok(())
    }
}
