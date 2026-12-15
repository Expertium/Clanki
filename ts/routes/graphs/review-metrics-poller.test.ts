// @vitest-environment jsdom
// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import type { ReviewMetricsJob, ReviewMetricsRequest } from "@generated/anki/stats_pb";
import { ReviewMetricsProgress, ReviewMetricsProgress_State as JobState } from "@generated/anki/stats_pb";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const mocks = vi.hoisted(() => ({ postProto: vi.fn() }));
vi.mock("@generated/post", () => ({ postProto: mocks.postProto }));

import { createReviewMetricsPoller } from "./review-metrics-poller";

function at(state: JobState, jobId = 1): ReviewMetricsProgress {
    return new ReviewMetricsProgress({ state, jobId });
}

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
    let resolve!: (value: T) => void;
    return { promise: new Promise<T>((done) => (resolve = done)), resolve };
}

beforeEach(() => {
    vi.useFakeTimers();
    mocks.postProto.mockReset();
});

afterEach(() => {
    vi.useRealTimers();
});

test("load starts, polls every 500 ms, and reports each state", async () => {
    const seen: (ReviewMetricsProgress | null)[] = [];
    const poller = createReviewMetricsPoller((next) => seen.push(next));
    mocks.postProto
        .mockResolvedValueOnce(at(JobState.COMPUTING, 7))
        .mockResolvedValueOnce(at(JobState.COMPUTING, 7))
        .mockResolvedValueOnce(at(JobState.DONE, 7));

    await poller.load("deck:current", 30);

    expect(seen.map((one) => one?.state ?? null)).toEqual([
        null,
        JobState.COMPUTING,
    ]);
    const [method, request, outputType, options] = mocks.postProto.mock.calls[0];
    expect(method).toBe("reviewMetricsStart");
    expect([(request as ReviewMetricsRequest).search, (request as ReviewMetricsRequest).days]).toEqual([
        "deck:current",
        30,
    ]);
    expect([outputType, options]).toEqual([ReviewMetricsProgress, { alertOnError: false }]);
    expect(vi.getTimerCount()).toBe(1);

    await vi.advanceTimersByTimeAsync(499);
    expect(mocks.postProto).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(mocks.postProto.mock.calls[1][0]).toBe("reviewMetricsProgress");
    expect((mocks.postProto.mock.calls[1][1] as ReviewMetricsJob).jobId).toBe(7);
    expect(mocks.postProto.mock.calls[1][3]).toEqual({ alertOnError: false });

    await vi.advanceTimersByTimeAsync(500);
    expect(seen.map((one) => one?.state ?? null)).toEqual([
        null,
        JobState.COMPUTING,
        JobState.COMPUTING,
        JobState.DONE,
    ]);
    expect(vi.getTimerCount()).toBe(0);
});

test("a new load cancels the running job, clears its timer, and replaces the data", async () => {
    const seen: (ReviewMetricsProgress | null)[] = [];
    const poller = createReviewMetricsPoller((next) => seen.push(next));
    const secondStart = deferred<ReviewMetricsProgress>();
    mocks.postProto
        .mockResolvedValueOnce(at(JobState.COMPUTING, 11))
        .mockResolvedValueOnce(at(JobState.DONE, 11))
        .mockReturnValueOnce(secondStart.promise)
        .mockResolvedValueOnce(at(JobState.DONE, 12));

    await poller.load("first", 7);
    const loading = poller.load("second", 30);

    expect(mocks.postProto.mock.calls[1][0]).toBe("reviewMetricsCancel");
    expect((mocks.postProto.mock.calls[1][1] as ReviewMetricsJob).jobId).toBe(11);
    expect(seen.map((one) => one?.state ?? null)).toEqual([
        null,
        JobState.COMPUTING,
        null,
    ]);
    expect(vi.getTimerCount()).toBe(0);

    secondStart.resolve(at(JobState.COMPUTING, 12));
    await loading;
    await vi.advanceTimersByTimeAsync(500);
    expect(mocks.postProto.mock.calls[3][0]).toBe("reviewMetricsProgress");
    expect((mocks.postProto.mock.calls[3][1] as ReviewMetricsJob).jobId).toBe(12);
    expect(seen.at(-1)?.state).toBe(JobState.DONE);
});

test("destroy clears the timer, cancels the job, and ignores late poll responses", async () => {
    const seen: (ReviewMetricsProgress | null)[] = [];
    const poller = createReviewMetricsPoller((next) => seen.push(next));
    const pollResult = deferred<ReviewMetricsProgress>();
    mocks.postProto
        .mockResolvedValueOnce(at(JobState.COMPUTING, 5))
        .mockReturnValueOnce(pollResult.promise)
        .mockResolvedValueOnce(at(JobState.DONE, 5));

    await poller.load("deck:current", 0);
    await vi.advanceTimersByTimeAsync(500);
    poller.destroy();

    expect(mocks.postProto.mock.calls[2][0]).toBe("reviewMetricsCancel");
    expect((mocks.postProto.mock.calls[2][1] as ReviewMetricsJob).jobId).toBe(5);
    expect(vi.getTimerCount()).toBe(0);
    const seenBefore = seen.length;
    pollResult.resolve(at(JobState.DONE, 5));
    await vi.advanceTimersByTimeAsync(1000);
    expect(seen).toHaveLength(seenBefore);
});

test("a failed start or poll is reported as FAILED progress", async () => {
    const seen: (ReviewMetricsProgress | null)[] = [];
    const poller = createReviewMetricsPoller((next) => seen.push(next));
    mocks.postProto.mockRejectedValueOnce(new Error("start broke"));
    await poller.load("deck:current", 365);
    expect([seen[1]?.state, seen[1]?.error]).toEqual([
        JobState.FAILED,
        "Error: start broke",
    ]);

    mocks.postProto
        .mockResolvedValueOnce(at(JobState.COMPUTING, 9))
        .mockRejectedValueOnce(new Error("poll broke"));
    await poller.load("deck:current", 365);
    await vi.advanceTimersByTimeAsync(500);
    expect([seen.at(-1)?.state, seen.at(-1)?.error]).toEqual([
        JobState.FAILED,
        "Error: poll broke",
    ]);
    expect(vi.getTimerCount()).toBe(0);
});
