// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

/**
 * Drives one review-metrics job for the model-quality graphs: starts it for
 * the given search and period, polls it every 500 ms while it computes,
 * cancels it when the search changes or the graph leaves the page, and
 * reports every state through the callback.
 */

import {
    ReviewMetricsJob,
    ReviewMetricsProgress,
    ReviewMetricsProgress_State as JobState,
    ReviewMetricsRequest,
} from "@generated/anki/stats_pb";
import { postProto } from "@generated/post";

import { stillComputing } from "./roc";

const pollDelayMs = 500;

export interface ReviewMetricsPoller {
    load(search: string, days: number): Promise<void>;
    destroy(): void;
}

export function createReviewMetricsPoller(
    onProgress: (progress: ReviewMetricsProgress | null) => void,
): ReviewMetricsPoller {
    let progress: ReviewMetricsProgress | null = null;
    let requestId = 0;
    let pollTimer: number | undefined;

    function stopPolling(): void {
        if (pollTimer !== undefined) {
            window.clearTimeout(pollTimer);
            pollTimer = undefined;
        }
    }

    function cancelJob(): void {
        if (stillComputing(progress) && progress) {
            postProto(
                "reviewMetricsCancel",
                new ReviewMetricsJob({ jobId: progress.jobId }),
                ReviewMetricsProgress,
                { alertOnError: false },
            ).catch(() => undefined);
        }
    }

    function failed(error: unknown): ReviewMetricsProgress {
        return new ReviewMetricsProgress({
            state: JobState.FAILED,
            error: String(error),
        });
    }

    async function load(search: string, days: number): Promise<void> {
        const id = ++requestId;
        stopPolling();
        cancelJob();
        progress = null;
        onProgress(null);
        let started: ReviewMetricsProgress;
        try {
            started = await postProto(
                "reviewMetricsStart",
                new ReviewMetricsRequest({ search, days }),
                ReviewMetricsProgress,
                { alertOnError: false },
            );
        } catch (error) {
            started = failed(error);
        }
        show(started, id);
    }

    function show(next: ReviewMetricsProgress, id: number): void {
        if (id !== requestId) {
            return;
        }
        progress = next;
        onProgress(next);
        if (stillComputing(next)) {
            pollTimer = window.setTimeout(() => poll(next.jobId, id), pollDelayMs);
        }
    }

    async function poll(jobId: number, id: number): Promise<void> {
        pollTimer = undefined;
        let next: ReviewMetricsProgress;
        try {
            next = await postProto(
                "reviewMetricsProgress",
                new ReviewMetricsJob({ jobId }),
                ReviewMetricsProgress,
                { alertOnError: false },
            );
        } catch (error) {
            next = failed(error);
        }
        show(next, id);
    }

    // leaving the page stops the job
    function destroy(): void {
        requestId++;
        stopPolling();
        cancelJob();
    }

    return { load, destroy };
}
