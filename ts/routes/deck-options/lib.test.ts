// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

/* eslint
@typescript-eslint/no-explicit-any: "off",
 */

import { protoBase64 } from "@bufbuild/protobuf";
import {
    DeckConfig_Config_FsrsVersion,
    DeckConfig_Config_LeechAction,
    DeckConfigsForUpdate,
    DeckConfigsForUpdate_SchedulingAlgorithm,
    UpdateDeckConfigsMode,
} from "@generated/anki/deck_config_pb";
import { get } from "svelte/store";
import { expect, test } from "vitest";

import { DeckOptionsState } from "./lib";

const exampleData = {
    allConfig: [
        {
            config: {
                id: 1n,
                name: "Default",
                mtimeSecs: 1618570764n,
                usn: -1,
                config: {
                    learnSteps: [1, 10],
                    relearnSteps: [10],
                    newPerDay: 10,
                    reviewsPerDay: 200,
                    initialEase: 2.5,
                    easyMultiplier: 1.2999999523162842,
                    hardMultiplier: 1.2000000476837158,
                    intervalMultiplier: 1,
                    maximumReviewInterval: 36500,
                    minimumLapseInterval: 1,
                    graduatingIntervalGood: 1,
                    graduatingIntervalEasy: 4,
                    leechAction: DeckConfig_Config_LeechAction.TAG_ONLY,
                    leechThreshold: 8,
                    capAnswerTimeToSecs: 60,
                    other: protoBase64.dec(
                        "eyJuZXciOnsic2VwYXJhdGUiOnRydWV9LCJyZXYiOnsiZnV6eiI6MC4wNSwibWluU3BhY2UiOjF9fQ==",
                    ),
                },
            },
            useCount: 1,
        },
        {
            config: {
                id: 1618570764780n,
                name: "another one",
                mtimeSecs: 1618570781n,
                usn: -1,
                config: {
                    learnSteps: [1, 10, 20, 30],
                    relearnSteps: [10],
                    newPerDay: 40,
                    reviewsPerDay: 200,
                    initialEase: 2.5,
                    easyMultiplier: 1.2999999523162842,
                    hardMultiplier: 1.2000000476837158,
                    intervalMultiplier: 1,
                    maximumReviewInterval: 36500,
                    minimumLapseInterval: 1,
                    graduatingIntervalGood: 1,
                    graduatingIntervalEasy: 4,
                    leechAction: DeckConfig_Config_LeechAction.TAG_ONLY,
                    leechThreshold: 8,
                    capAnswerTimeToSecs: 60,
                },
            },
            useCount: 1,
        },
    ],
    currentDeck: {
        name: "Default::\"child\"",
        configId: 1618570764780n,
        subtreeConfigIds: [1n, 1618570764780n],
    },
    defaults: {
        config: {
            learnSteps: [1, 10],
            relearnSteps: [10],
            newPerDay: 20,
            reviewsPerDay: 200,
            initialEase: 2.5,
            easyMultiplier: 1.2999999523162842,
            hardMultiplier: 1.2000000476837158,
            intervalMultiplier: 1,
            maximumReviewInterval: 36500,
            minimumLapseInterval: 1,
            graduatingIntervalGood: 1,
            graduatingIntervalEasy: 4,
            leechAction: DeckConfig_Config_LeechAction.TAG_ONLY,
            leechThreshold: 8,
            capAnswerTimeToSecs: 60,
        },
    },
};

function startingState(): DeckOptionsState {
    return new DeckOptionsState(123n, new DeckConfigsForUpdate(exampleData));
}

function configList(
    ...entries: [name: string, useCount: number, current: boolean][]
): { current: boolean; idx: number; name: string; useCount: number }[] {
    return entries.map(([name, useCount, current], idx) => ({
        current,
        idx,
        name,
        useCount,
    }));
}

test("start", () => {
    const state = startingState();
    expect(state.currentDeck.name).toBe("Default::\"child\"");
});

test("subtree presets and search names", () => {
    const state = startingState();
    expect(state.getSubtreeConfigIds()).toStrictEqual([1n, 1618570764780n]);
    expect(state.getConfigById(1n)?.name).toBe("Default");
    expect(state.getCurrentNameForSearch()).toBe("another one");
    expect(state.getCurrentDeckNameForSearch()).toBe("Default::\\\"child\\\"");
});

test("deck list", () => {
    const state = startingState();
    expect(get(state.configList)).toStrictEqual(
        configList(["another one", 1, true], ["Default", 1, false]),
    );
    expect(get(state.currentConfig).newPerDay).toBe(40);

    // rename
    state.setCurrentName("zzz");
    expect(get(state.configList)).toStrictEqual(
        configList(["Default", 1, false], ["zzz", 1, true]),
    );

    // add
    state.addConfig("hello");
    expect(get(state.configList)).toStrictEqual(
        configList(["Default", 1, false], ["hello", 1, true], ["zzz", 0, false]),
    );
    expect(get(state.currentConfig).newPerDay).toBe(20);

    // change current
    state.setCurrentIndex(0);
    expect(get(state.configList)).toStrictEqual(
        configList(["Default", 2, true], ["hello", 0, false], ["zzz", 0, false]),
    );
    expect(get(state.currentConfig).newPerDay).toBe(10);

    // can't delete default
    expect(() => state.removeCurrentConfig()).toThrow();

    // deleting old deck should work
    state.setCurrentIndex(1);
    state.removeCurrentConfig();
    expect(get(state.currentConfig).newPerDay).toBe(10);

    // as should newly added one
    state.setCurrentIndex(1);
    state.removeCurrentConfig();
    expect(get(state.currentConfig).newPerDay).toBe(10);

    // only the pre-existing deck should be listed for removal
    const out = state.dataForSaving(UpdateDeckConfigsMode.NORMAL);
    expect(out.removedConfigIds).toStrictEqual([1618570764780n]);
});

test("duplicate name", () => {
    const state = startingState();

    // duplicate will get renamed
    state.addConfig("another one");
    expect(get(state.configList).find((e) => e.current)?.name).toMatch(/another.*\d+$/);

    // should handle renames too
    state.setCurrentName("Default");
    expect(get(state.configList).find((e) => e.current)?.name).toMatch(/Default\d+$/);
});

test("saving", () => {
    let state = startingState();
    let out = state.dataForSaving(UpdateDeckConfigsMode.NORMAL);
    expect(out.removedConfigIds).toStrictEqual([]);
    expect(out.targetDeckId).toBe(123n);
    // in no-changes case, currently selected config should
    // be returned
    expect(out.configs!.length).toBe(1);
    expect(out.configs![0].name).toBe("another one");
    expect(out.mode).toBe(UpdateDeckConfigsMode.NORMAL);
    expect(out.fsrsShortTermWithStepsEnabled).toBe(false);

    state.fsrsShortTermWithStepsEnabled.set(true);
    out = state.dataForSaving(UpdateDeckConfigsMode.NORMAL);
    expect(out.fsrsShortTermWithStepsEnabled).toBe(true);

    // rename, then change current deck
    state.setCurrentName("zzz");
    out = state.dataForSaving(UpdateDeckConfigsMode.APPLY_TO_CHILDREN);
    state.setCurrentIndex(0);

    // renamed deck should be in changes, with current deck as last element
    out = state.dataForSaving(UpdateDeckConfigsMode.APPLY_TO_CHILDREN);
    expect(out.configs!.map((c) => c.name)).toStrictEqual(["zzz", "Default"]);
    expect(out.mode).toBe(UpdateDeckConfigsMode.APPLY_TO_CHILDREN);

    // start again, adding new deck
    state = startingState();
    state.addConfig("hello");

    // deleting it should not change removedConfigs
    state.removeCurrentConfig();
    out = state.dataForSaving(UpdateDeckConfigsMode.APPLY_TO_CHILDREN);
    expect(out.removedConfigIds).toStrictEqual([]);

    // select the other non-default deck & remove
    state.setCurrentIndex(0);
    state.removeCurrentConfig();

    // should be listed in removedConfigs, and modified should
    // only contain Default, which is the new current deck
    out = state.dataForSaving(UpdateDeckConfigsMode.APPLY_TO_CHILDREN);
    expect(out.removedConfigIds).toStrictEqual([1618570764780n]);
    expect(out.configs!.map((c) => c.name)).toStrictEqual(["Default"]);
});

// Pins spec/deck-options.md#deck-options.scheduler-choice
test("the algorithm is one value for every preset, sent only when changed", () => {
    const state = startingState();
    // a collection without an algorithm field reads as FSRS-7
    expect(get(state.schedulingAlgorithm)).toBe(DeckConfigsForUpdate_SchedulingAlgorithm.FSRS7);
    expect(state.dataForSaving(UpdateDeckConfigsMode.NORMAL).schedulingAlgorithm).toBeUndefined();

    state.setSchedulingAlgorithm(DeckConfigsForUpdate_SchedulingAlgorithm.RWKV_INSTANT);
    for (const id of [1n, 1618570764780n]) {
        const inner = state.getConfigById(id)!.config!;
        expect([inner.rwkvReviewEnabled, inner.rwkvReviewInstantOrderEnabled]).toEqual([false, true]);
    }
    expect(get(state.currentConfig).rwkvReviewInstantOrderEnabled).toBe(true);
    // Add preset takes it too
    state.addConfig("new");
    expect(get(state.currentConfig).rwkvReviewInstantOrderEnabled).toBe(true);
    expect(state.dataForSaving(UpdateDeckConfigsMode.NORMAL).schedulingAlgorithm).toBe(
        DeckConfigsForUpdate_SchedulingAlgorithm.RWKV_INSTANT,
    );

    // back to the stored value: nothing to send
    state.setSchedulingAlgorithm(DeckConfigsForUpdate_SchedulingAlgorithm.FSRS7);
    expect(state.dataForSaving(UpdateDeckConfigsMode.NORMAL).schedulingAlgorithm).toBeUndefined();
});

test("clears incompatible FSRS params across presets for optimize all", () => {
    const state = startingState();
    const defaultConfig = state.getConfigById(1n)!;
    const otherConfig = state.getConfigById(1618570764780n)!;

    defaultConfig.config!.fsrsParams7 = Array(35).fill(1);
    // FSRS-7 only: the stored version does not matter, and FSRS-6 params are
    // neither checked nor cleared (spec sched.fsrs7-only)
    otherConfig.config!.fsrsVersion = DeckConfig_Config_FsrsVersion.SIX;
    otherConfig.config!.fsrsParams6 = [Number.NaN, ...Array(20).fill(1)];
    otherConfig.config!.fsrsParams7 = [Number.NaN, ...Array(33).fill(1)];

    expect(state.incompatibleFsrsParamPresetNames()).toStrictEqual([
        "another one",
        "Default",
    ]);
    expect(state.clearIncompatibleFsrsParams()).toBe(2);
    expect(state.incompatibleFsrsParamPresetNames()).toStrictEqual([]);
    expect(get(state.currentConfig).fsrsParams7).toStrictEqual([]);

    const out = state.dataForSaving(UpdateDeckConfigsMode.COMPUTE_ALL_PARAMS);
    expect(out.configs!.map((config) => config.name)).toStrictEqual([
        "Default",
        "another one",
    ]);
    expect(out.configs![0].config!.fsrsParams7).toStrictEqual([]);
    expect(out.configs![1].config!.fsrsParams7).toStrictEqual([]);
    expect(out.configs![1].config!.fsrsParams6).toHaveLength(21);
});

test("aux data", () => {
    const state = startingState();
    expect(get(state.currentAuxData)).toStrictEqual({});
    state.currentAuxData.update((val) => ({ ...val, hello: "world" }));

    // check default
    state.setCurrentIndex(1);
    expect(get(state.currentAuxData)).toStrictEqual({
        new: {
            separate: true,
        },
        rev: {
            fuzz: 0.05,
            minSpace: 1,
        },
    });
    state.currentAuxData.update((val) => ({ ...val, defaultAddition: true }));

    // ensure changes serialize
    const out = state.dataForSaving(UpdateDeckConfigsMode.APPLY_TO_CHILDREN);
    expect(out.configs!.length).toBe(2);
    const json = out.configs!.map((c) => JSON.parse(new TextDecoder().decode(c.config!.other)));
    expect(json).toStrictEqual([
        // other deck comes first
        {
            hello: "world",
        },
        // default is selected, so comes last
        {
            defaultAddition: true,
            new: {
                separate: true,
            },
            rev: {
                fuzz: 0.05,
                minSpace: 1,
            },
        },
    ]);
});

// Pins spec/deck-options.md#deck-options.optimize-all-clears-bad-params:
// Optimize All Presets replaces the parameters the optimizer cannot use with
// the defaults, and asks nothing.
test("optimize_all_presets_clears_the_parameters_it_cannot_use", () => {
    const state = startingState();
    const configs = (state as any).configs;
    // 3 values is not a valid FSRS-7 parameter set (34 values).
    configs[0].config.config.fsrsParams7 = [0.1, 0.2, 0.3];
    configs[1].config.config.fsrsParams7 = [];

    expect(state.incompatibleFsrsParamPresetNames().length).toBe(1);

    const cleared = state.prepareComputeAllParams();

    expect(cleared).toBe(1);
    expect(configs[0].config.config.fsrsParams7).toStrictEqual([]);
    expect(configs[1].config.config.fsrsParams7).toStrictEqual([]);
    expect(state.incompatibleFsrsParamPresetNames()).toStrictEqual([]);
});

test("presets without an inner config are skipped when checking invalid FSRS params", () => {
    const raw = {
        ...exampleData,
        allConfig: exampleData.allConfig.map((entry) => ({
            ...entry,
            config: {
                ...entry.config,
                config: entry.config.config && { ...entry.config.config },
            },
        })),
    } as any;
    // Default (index 0) has no inner DeckConfig_Config at all.
    delete raw.allConfig[0].config.config;
    const state = new DeckOptionsState(123n, new DeckConfigsForUpdate(raw));
    const configs = (state as any).configs;
    const withoutInnerConfig = configs.find((c: any) => c.config.name === "Default");
    const selected = configs.find((c: any) => c.config.name === "another one");
    // The selected "another one" preset has unusable FSRS-7 parameters.
    selected.config.config.fsrsParams7 = [0.1, 0.2, 0.3];

    expect(state.incompatibleFsrsParamPresetNames()).toStrictEqual(["another one"]);
    expect(state.clearIncompatibleFsrsParams()).toBe(1);
    expect(withoutInnerConfig.config.config).toBeUndefined();
    expect(selected.config.config.fsrsParams7).toStrictEqual([]);
    expect(state.incompatibleFsrsParamPresetNames()).toStrictEqual([]);
    expect(state.dataForSaving(UpdateDeckConfigsMode.NORMAL).configs!.map((c) => c.id)).not
        .toContain(withoutInnerConfig.config.id);
});
