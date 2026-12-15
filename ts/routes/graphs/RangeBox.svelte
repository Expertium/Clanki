<!--
Copyright: Ankitects Pty Ltd and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script lang="ts">
    import * as tr from "@generated/ftl";
    import type { Writable } from "svelte/store";

    import UiModeSwitch from "$lib/components/UiModeSwitch.svelte";

    import { daysToRevlogRange, RevlogRange } from "./graph-helpers";
    import InputBox from "./InputBox.svelte";

    enum SearchRange {
        Deck = 1,
        Collection = 2,
        Custom = 3,
    }

    export let loading: boolean;

    export let days: Writable<number>;
    export let search: Writable<string>;
    /** The Simple | Advanced switch, when the page has a Simple view. */
    export let advancedUi: Writable<boolean> | null = null;

    let revlogRange = daysToRevlogRange($days);
    let searchRange: SearchRange;

    if ($search === "deck:current") {
        searchRange = SearchRange.Deck;
    } else if ($search === "") {
        searchRange = SearchRange.Collection;
    } else {
        searchRange = SearchRange.Custom;
    }

    let displayedSearch = $search;

    $: if (searchRange === SearchRange.Deck) {
        $search = displayedSearch = "deck:current";
    } else if (searchRange === SearchRange.Collection) {
        $search = displayedSearch = "";
    }

    $: if (revlogRange === RevlogRange.Year) {
        $days = 365;
    } else if (revlogRange === RevlogRange.All) {
        $days = 0;
    }

    function updateSearch(): void {
        $search = displayedSearch;
    }
</script>

<div class="range-box">
    <div class="spin" class:loading>◐</div>
    {#if advancedUi}
        <div class="ui-mode-corner">
            <UiModeSwitch {advancedUi} tooltip={tr.statisticsUiModeTooltip()} />
        </div>
    {/if}

    <InputBox>
        <label>
            <input type="radio" bind:group={searchRange} value={SearchRange.Deck} />
            {tr.statisticsRangeDeck()}
        </label>
        <label>
            <input
                type="radio"
                bind:group={searchRange}
                value={SearchRange.Collection}
            />
            {tr.statisticsRangeCollection()}
        </label>

        <!-- This form is an external API and care should be taken when changed -
	other clients e.g. AnkiDroid programmatically update this form by id -->
        <input
            type="text"
            id="statisticsSearchText"
            bind:value={displayedSearch}
            on:change={updateSearch}
            on:focus={() => {
                searchRange = SearchRange.Custom;
            }}
            placeholder={tr.statisticsRangeSearch()}
        />
    </InputBox>

    <InputBox>
        <label>
            <input type="radio" bind:group={revlogRange} value={RevlogRange.Year} />
            {tr.statisticsRange1YearHistory()}
        </label>
        <label>
            <input type="radio" bind:group={revlogRange} value={RevlogRange.All} />
            {tr.statisticsRangeAllHistory()}
        </label>
    </InputBox>
</div>

<div class="range-box-pad"></div>

<style lang="scss">
    label {
        display: inline-flex;
        align-items: center;
    }

    input[type="radio"] {
        margin-inline-end: 0.3em;
    }

    .range-box {
        position: sticky;
        z-index: 1;
        top: 0;
        width: 100vw;
        color: var(--fg);
        background: var(--canvas);
        padding: 0.5em;
        border-bottom: 1px solid var(--border);

        @media print {
            position: absolute;
        }
    }

    @keyframes spin {
        0% {
            -webkit-transform: rotate(0deg);
        }
        100% {
            -webkit-transform: rotate(360deg);
        }
    }

    .spin {
        display: inline-block;
        position: absolute;
        font-size: 2em;
        animation: spin;
        animation-duration: 1s;
        animation-iteration-count: infinite;
        z-index: -1;

        opacity: 0;

        &.loading {
            opacity: 0.5;
            z-index: 1;
            transition: opacity var(--transition-slow);
        }
    }

    .range-box-pad {
        height: 1.5em;
    }

    /* top right, like the switch in deck options and the main window */
    .ui-mode-corner {
        position: absolute;
        top: 0.5em;
        inset-inline-end: 1.5em;
    }
</style>
