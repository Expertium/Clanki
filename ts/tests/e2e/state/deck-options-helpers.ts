// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { OpChanges } from "@generated/anki/collection_pb";
import {
    DeckConfig,
    DeckConfig_Config,
    DeckConfigsForUpdate,
    DeckConfigsForUpdate_ConfigWithExtra,
    DeckConfigsForUpdate_CurrentDeck,
    DeckConfigsForUpdate_SchedulingAlgorithm,
} from "@generated/anki/deck_config_pb";
import { Empty, Json, StringList } from "@generated/anki/generic_pb";
import type { Page } from "@playwright/test";

import { allSettings, CURATED, deckOptionsItemId } from "../../../routes/deck-options/ui-split";
import type { MockRpc } from "./fixtures";

export interface DeckOptionsFixtureOptions {
    advancedUi?: boolean;
    fsrs?: boolean;
    schedulingAlgorithm?: DeckConfigsForUpdate_SchedulingAlgorithm;
    currentConfigId?: bigint;
    desiredRetention?: number;
    newPerDay?: number;
    daysSinceLastFsrsOptimize?: number;
    fsrsReschedule?: boolean;
    autoOptimizeDays?: number;
    config?: Partial<DeckConfig_Config>;
    subtreeConfigIds?: bigint[];
}

const encoder = new TextEncoder();

export function jsonBytes(value: unknown): Uint8Array {
    return encoder.encode(JSON.stringify(value));
}

export function defaultSimpleItems(
    options: { all?: boolean } = {},
): Record<string, boolean> {
    const items: Record<string, boolean> = {};
    const curated = new Set<string>(CURATED);
    for (const key of allSettings()) {
        items[deckOptionsItemId(key)] = options.all ? true : curated.has(key);
    }
    return items;
}

function makeConfig(
    id: bigint,
    name: string,
    config: Partial<DeckConfig_Config> = {},
): DeckConfig {
    return new DeckConfig({
        id,
        name,
        mtimeSecs: 1700000000n,
        usn: -1,
        config: new DeckConfig_Config({
            newPerDay: 10,
            reviewsPerDay: 200,
            newPerDayMinimum: 0,
            learnSteps: [1, 10],
            relearnSteps: [10],
            desiredRetention: 0.9,
            ...config,
        }),
    });
}

export function makeDeckConfigs(
    options: DeckOptionsFixtureOptions = {},
): DeckConfigsForUpdate {
    const schedulingAlgorithm = options.schedulingAlgorithm
        ?? DeckConfigsForUpdate_SchedulingAlgorithm.FSRS7;
    const rwkvFlags = {
        rwkvReviewEnabled: schedulingAlgorithm === DeckConfigsForUpdate_SchedulingAlgorithm.RWKV_CURVE,
        rwkvReviewInstantOrderEnabled: schedulingAlgorithm
            === DeckConfigsForUpdate_SchedulingAlgorithm.RWKV_INSTANT,
    };
    const defaultConfig = makeConfig(1n, "Default", rwkvFlags);
    const currentConfig = makeConfig(options.currentConfigId ?? 2n, "My Preset", {
        newPerDay: options.newPerDay ?? 40,
        desiredRetention: options.desiredRetention ?? 0.9,
        fsrsAutoOptimizeDays: options.autoOptimizeDays,
        ...options.config,
        ...rwkvFlags,
    });
    return new DeckConfigsForUpdate({
        allConfig: [
            new DeckConfigsForUpdate_ConfigWithExtra({
                config: defaultConfig,
                useCount: 1,
            }),
            new DeckConfigsForUpdate_ConfigWithExtra({
                config: currentConfig,
                useCount: 3,
            }),
        ],
        currentDeck: new DeckConfigsForUpdate_CurrentDeck({
            name: "Default",
            configId: currentConfig.id,
            subtreeConfigIds: options.subtreeConfigIds ?? [currentConfig.id],
        }),
        defaults: defaultConfig,
        fsrs: options.fsrs ?? true,
        fsrsShortTermWithStepsEnabled: false,
        fsrsReschedule: options.fsrsReschedule ?? false,
        loadBalancerEnabled: false,
        newCardsIgnoreReviewLimit: false,
        applyAllParentLimits: false,
        cardStateCustomizer: "",
        daysSinceLastFsrsOptimize: options.daysSinceLastFsrsOptimize ?? 30,
        reviewFuzzEnabled: false,
        advancedUi: options.advancedUi ?? false,
        schedulingAlgorithm,
    });
}

export interface DeckOptionsBackend {
    data: DeckConfigsForUpdate;
    saved: Json | null;
}

export function setupDeckOptionsBackend(
    rpc: MockRpc,
    options: DeckOptionsFixtureOptions & {
        simpleItems?: Record<string, boolean> | null;
        loadError?: boolean;
    } = {},
): DeckOptionsBackend {
    const data = makeDeckConfigs(options);
    rpc.reply("getDeckConfigsForUpdate", data);
    const items = options.simpleItems === undefined ? defaultSimpleItems() : options.simpleItems;
    rpc.reply("getUiSplit", new Json({ json: jsonBytes(items) }));
    rpc.reply("deckOptionsReady", new Empty());
    rpc.reply("deckOptionsRequireClose", new Empty());
    rpc.reply("setConfigBool", new OpChanges());
    rpc.reply("updateDeckConfigs", new OpChanges());
    rpc.reply("updateDeckConfigsAndClose", new OpChanges());
    rpc.reply(
        "getFsrsNewCardIntervals",
        new StringList({ vals: ["1m", "10m", "1d", "3d"] }),
    );
    return { data, saved: null };
}

export async function openDeckOptions(page: Page, did = "123"): Promise<void> {
    await page.goto(`/deck-options/${did}`);
    await page.locator(".deck-options-page").waitFor();
    await page.waitForFunction(() => Boolean((globalThis as any).anki));
}
