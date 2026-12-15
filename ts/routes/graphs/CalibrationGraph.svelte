<!--
Copyright: Ankitects Pty Ltd and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script lang="ts">
    import type { DeckConfigsForUpdate_SchedulingAlgorithm as SchedulingAlgorithm } from "@generated/anki/deck_config_pb";
    import type { ReviewMetricsProgress } from "@generated/anki/stats_pb";
    import * as tr from "@generated/ftl";
    import { getContext, onDestroy } from "svelte";
    import { type Readable, readable } from "svelte/store";

    import InfoTooltip from "$lib/components/InfoTooltip.svelte";

    import {
        calibrationBounds,
        calibrationSeries,
        chooserOptions,
        chosenAlgorithm,
        renderCalibration,
        tiles,
    } from "./calibration";
    import Graph from "./Graph.svelte";
    import { calibrationExplanation, withNotes } from "./metric-explanations";
    import NoDataOverlay from "./NoDataOverlay.svelte";
    import { chosenCalibrationAlgorithm } from "./metrics-choice";
    import { createReviewMetricsPoller } from "./review-metrics-poller";
    import { dataNotes, overlayText, stillComputing, unavailableNotes } from "./roc";

    const bounds = calibrationBounds();
    const search =
        getContext<Readable<string> | undefined>("graphsSearch") ??
        readable("deck:current");
    const days =
        getContext<Readable<number> | undefined>("graphsDays") ?? readable(365);

    let svg: SVGElement | null = null;
    let progress: ReviewMetricsProgress | null = null;
    const poller = createReviewMetricsPoller((next) => (progress = next));

    $: poller.load($search, $days);
    $: options = chooserOptions(progress);
    $: drawn = chosenAlgorithm(progress, $chosenCalibrationAlgorithm);
    $: series = calibrationSeries(progress, $chosenCalibrationAlgorithm);
    $: panelTiles = tiles(series);
    $: notes = [...dataNotes(progress), ...unavailableNotes(progress)];
    $: if (svg) {
        renderCalibration(svg, bounds, series);
    }
    $: overlay = series ? undefined : overlayText(progress);

    function choose(event: Event): void {
        const value = Number((event.target as HTMLSelectElement).value);
        chosenCalibrationAlgorithm.set(value as SchedulingAlgorithm);
    }

    onDestroy(poller.destroy);

    const title = tr.statisticsCalibrationTitle();
    const subtitle = tr.statisticsCalibrationSubtitle();
</script>

<Graph {title} {subtitle}>
    <InfoTooltip slot="tooltip" text={withNotes(calibrationExplanation(), notes)} />
    <div class="chooser">
        <label>
            {tr.statisticsCalibrationAlgorithm()}
            <select on:change={choose} value={drawn ?? ""}>
                {#each options as option (option.algorithm)}
                    <option value={option.algorithm} disabled={!option.available}>
                        {option.label}
                    </option>
                {/each}
            </select>
        </label>
        {#if stillComputing(progress)}
            <span class="computing">{tr.cardStatsCalculating()}</span>
        {/if}
    </div>
    <div class="tiles">
        {#each panelTiles as tile (tile.label)}
            <div class="tile">
                <div class="value">{tile.value}</div>
                <div class="label">{tile.label}</div>
            </div>
        {/each}
    </div>
    <div class="square">
        <svg bind:this={svg} viewBox={`0 0 ${bounds.width} ${bounds.height}`}>
            <g class="calibration" />
            <!-- only a message: with no text the overlay says "No data" over the graph -->
            {#if overlay}
                <NoDataOverlay {bounds} text={overlay} />
            {/if}
        </svg>
    </div>
</Graph>

<style lang="scss">
    .chooser {
        display: flex;
        gap: 1rem;
        align-items: center;
        justify-content: center;
        margin-top: 0.25rem;
        font-size: 0.9rem;
    }

    .chooser label {
        display: inline-flex;
        gap: 0.35rem;
        align-items: center;
    }

    .tiles {
        display: flex;
        gap: 1.5rem;
        justify-content: center;
        margin: 0.5rem 0;
    }

    .tile {
        text-align: center;
    }

    .tile .value {
        font-size: 1.1rem;
        font-weight: bold;
    }

    .tile .label {
        font-size: 0.8rem;
        opacity: 0.8;
    }

    /* the drawing area keeps its 1:1 shape at every width */
    .square {
        width: 100%;
        margin: 0 auto;
    }

    .square svg {
        width: 100%;
        height: auto;
    }

    .computing {
        opacity: 0.7;
    }
</style>
