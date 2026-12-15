<!--
Copyright: Ankitects Pty Ltd and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script lang="ts">
    import type { ReviewMetricsProgress } from "@generated/anki/stats_pb";
    import * as tr from "@generated/ftl";
    import { getContext, onDestroy } from "svelte";
    import { type Readable, readable } from "svelte/store";

    import InfoTooltip from "$lib/components/InfoTooltip.svelte";

    import Graph from "./Graph.svelte";
    import { rocExplanation, rocVerdict } from "./metric-explanations";
    import NoDataOverlay from "./NoDataOverlay.svelte";
    import { createReviewMetricsPoller } from "./review-metrics-poller";
    import {
        chanceLabel,
        dataNotes,
        overlayText,
        renderRoc,
        rocBounds,
        rocCurves,
        stillComputing,
        unavailableNotes,
    } from "./roc";

    const bounds = rocBounds();
    const search =
        getContext<Readable<string> | undefined>("graphsSearch") ??
        readable("deck:current");
    const days =
        getContext<Readable<number> | undefined>("graphsDays") ?? readable(365);

    let svg: SVGElement | null = null;
    let progress: ReviewMetricsProgress | null = null;
    const poller = createReviewMetricsPoller((next) => (progress = next));

    $: poller.load($search, $days);
    $: curves = rocCurves(progress);
    $: notes = [...dataNotes(progress), ...unavailableNotes(progress)];
    $: if (svg) {
        renderRoc(svg, bounds, curves);
    }
    $: overlay = overlayText(progress);

    onDestroy(poller.destroy);

    const title = tr.statisticsRocTitle();
    const subtitle = tr.statisticsRocSubtitle();
</script>

<Graph {title} {subtitle}>
    <InfoTooltip slot="tooltip" text={rocExplanation()} />
    <div class="legend">
        {#each curves as curve (curve.algorithm)}
            <span>
                <span class="swatch" style={`background-color: ${curve.colour}`}></span>
                {curve.label}
            </span>
        {/each}
        <span>
            <span class="swatch chance"></span>
            {chanceLabel()}
        </span>
        {#if stillComputing(progress)}
            <span class="computing">{tr.cardStatsCalculating()}</span>
        {/if}
    </div>
    <div class="square">
        <svg bind:this={svg} viewBox={`0 0 ${bounds.width} ${bounds.height}`}>
            <g class="roc" />
            <!-- only a message: with no text the overlay says "No data" over the graph -->
            {#if overlay}
                <NoDataOverlay {bounds} text={overlay} />
            {/if}
        </svg>
    </div>
    <div class="description">
        <div>{rocVerdict()}</div>
        {#each notes as note}
            <div class="note">{note}</div>
        {/each}
    </div>
</Graph>

<style lang="scss">
    .legend {
        display: flex;
        flex-wrap: wrap;
        gap: 1rem;
        align-items: center;
        justify-content: center;
        margin-top: 0.25rem;
        font-size: 0.9rem;
    }

    .legend span {
        display: inline-flex;
        gap: 0.35rem;
        align-items: center;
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

    .swatch {
        width: 0.8rem;
        height: 0.8rem;
        border-radius: 2px;
    }

    .swatch.chance {
        height: 0;
        border-top: 2px dashed #8a8a8a;
        border-radius: 0;
    }

    .description {
        margin-top: 0.5rem;
        text-align: center;
        font-size: 0.85rem;
        opacity: 0.8;
    }

    .note {
        margin-top: 0.25rem;
        opacity: 0.9;
    }

    .computing {
        opacity: 0.7;
    }
</style>
