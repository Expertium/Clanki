<!--
Copyright: Ankitects Pty Ltd and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script lang="ts">
    import {
        DeckConfig_Config_NewCardGatherPriority as GatherOrder,
        DeckConfig_Config_NewCardSortOrder as SortOrder,
    } from "@generated/anki/deck_config_pb";
    import * as tr from "@generated/ftl";
    import { HelpPage } from "@tslib/help-page";
    import type Carousel from "bootstrap/js/dist/carousel";
    import type Modal from "bootstrap/js/dist/modal";

    import DynamicallySlottable from "$lib/components/DynamicallySlottable.svelte";
    import EnumSelectorRow from "$lib/components/EnumSelectorRow.svelte";
    import HelpModal from "$lib/components/HelpModal.svelte";
    import Item from "$lib/components/Item.svelte";
    import SettingTitle from "$lib/components/SettingTitle.svelte";
    import TitledContainer from "$lib/components/TitledContainer.svelte";
    import type { HelpItem } from "$lib/components/types";

    import {
        newGatherPriorityChoices,
        newSortOrderChoices,
        reviewMixChoices,
        reviewOrderChoices,
    } from "./choices";
    import type { DeckOptionsState } from "./lib";
    import { helpForMode } from "./ui-split";

    export let state: DeckOptionsState;
    export let api: Record<string, never>;

    const config = state.currentConfig;
    // which settings show (ui-split.ts)
    const shown = state.settingShown;
    const defaults = state.defaults;
    const fsrs = state.fsrs;
    // newGatherPriority and reviewSortOrder offer retrievability orders:
    // Advanced mode only, with their help (spec ui.retrievability-advanced-only)
    const advancedUi = state.advancedUi;
    $: rwkv = $config.rwkvReviewEnabled || $config.rwkvReviewInstantOrderEnabled;

    const currentDeck = "\n\n" + tr.deckConfigDisplayOrderWillUseCurrentDeck();

    const disabledByGather: Partial<Record<GatherOrder, number[]>> = {
        [GatherOrder.RANDOM_NOTES]: [
            // same as TEMPLATE
            SortOrder.TEMPLATE_THEN_RANDOM,
            // same as NO_SORT
            SortOrder.RANDOM_NOTE_THEN_TEMPLATE,
        ],
        [GatherOrder.RANDOM_CARDS]: [
            // same as TEMPLATE
            SortOrder.TEMPLATE_THEN_RANDOM,
            // not useful if siblings are not gathered together
            SortOrder.RANDOM_NOTE_THEN_TEMPLATE,
            // same as NO_SORT
            SortOrder.RANDOM_CARD,
        ],
    };

    $: reviewOrders = reviewOrderChoices($fsrs, rwkv);
    // reset to default order if the current one isn't offered
    // (e.g. retrievability orders are only offered with FSRS)
    $: if (!reviewOrders.some((c) => c.value === $config.reviewOrder)) {
        $config.reviewOrder = defaults.reviewOrder;
    }

    let disabledNewSortOrders: number[] = [];
    $: {
        disabledNewSortOrders = disabledByGather[$config.newCardGatherPriority] ?? [];

        // disabled options aren't deselected automatically
        if (disabledNewSortOrders.includes($config.newCardSortOrder)) {
            // default option should never be disabled
            $config.newCardSortOrder = 0;
        }

        // check for invalid index from previous version
        if (!($config.newCardSortOrder in SortOrder)) {
            $config.newCardSortOrder = 0;
        }
    }

    $: settings = {
        newGatherPriority: {
            title: tr.deckConfigNewGatherPriority(),
            help: tr.deckConfigNewGatherPriorityTooltip2() + currentDeck,
        },
        newCardSortOrder: {
            title: tr.deckConfigNewCardSortOrder(),
            help: tr.deckConfigNewCardSortOrderTooltip2() + currentDeck,
        },
        newReviewPriority: {
            title: tr.deckConfigNewReviewPriority(),
            help: tr.deckConfigNewReviewPriorityTooltip() + currentDeck,
        },
        interdayStepPriority: {
            title: tr.deckConfigInterdayStepPriority(),
            help: tr.deckConfigInterdayStepPriorityTooltip() + currentDeck,
        },
        reviewSortOrder: {
            title: tr.deckConfigReviewSortOrder(),
            help: tr.deckConfigReviewSortOrderTooltip() + currentDeck,
        },
    };
    $: help = helpForMode<HelpItem>(settings, $advancedUi);
    $: helpSections = Object.values(help);

    let modal: Modal;
    let carousel: Carousel;

    function openHelp(key: keyof typeof settings): void {
        modal.show();
        carousel.to(Object.keys(help).indexOf(key));
    }
</script>

<TitledContainer title={tr.deckConfigOrderingTitle()}>
    <HelpModal
        title={tr.deckConfigOrderingTitle()}
        url={HelpPage.DeckOptions.displayOrder}
        slot="tooltip"
        {helpSections}
        on:mount={(e) => {
            modal = e.detail.modal;
            carousel = e.detail.carousel;
        }}
    />
    <DynamicallySlottable slotHost={Item} {api}>
        {#if $shown("newGatherPriority", "section")}
            <Item>
                <EnumSelectorRow
                    bind:value={$config.newCardGatherPriority}
                    defaultValue={defaults.newCardGatherPriority}
                    choices={newGatherPriorityChoices()}
                >
                    <SettingTitle on:click={() => openHelp("newGatherPriority")}>
                        {settings.newGatherPriority.title}
                    </SettingTitle>
                </EnumSelectorRow>
            </Item>
        {/if}

        {#if $shown("newCardSortOrder", "section")}
            <Item>
                <EnumSelectorRow
                    bind:value={$config.newCardSortOrder}
                    defaultValue={defaults.newCardSortOrder}
                    choices={newSortOrderChoices()}
                    disabledChoices={disabledNewSortOrders}
                >
                    <SettingTitle on:click={() => openHelp("newCardSortOrder")}>
                        {settings.newCardSortOrder.title}
                    </SettingTitle>
                </EnumSelectorRow>
            </Item>
        {/if}

        {#if $shown("newReviewPriority", "section")}
            <Item>
                <EnumSelectorRow
                    bind:value={$config.newMix}
                    defaultValue={defaults.newMix}
                    choices={reviewMixChoices()}
                >
                    <SettingTitle on:click={() => openHelp("newReviewPriority")}>
                        {settings.newReviewPriority.title}
                    </SettingTitle>
                </EnumSelectorRow>
            </Item>
        {/if}

        {#if $shown("interdayStepPriority", "section")}
            <Item>
                <EnumSelectorRow
                    bind:value={$config.interdayLearningMix}
                    defaultValue={defaults.interdayLearningMix}
                    choices={reviewMixChoices()}
                >
                    <SettingTitle on:click={() => openHelp("interdayStepPriority")}>
                        {settings.interdayStepPriority.title}
                    </SettingTitle>
                </EnumSelectorRow>
            </Item>
        {/if}

        {#if $shown("reviewSortOrder", "section")}
            <Item>
                <EnumSelectorRow
                    bind:value={$config.reviewOrder}
                    defaultValue={defaults.reviewOrder}
                    choices={reviewOrders}
                >
                    <SettingTitle on:click={() => openHelp("reviewSortOrder")}>
                        {settings.reviewSortOrder.title}
                    </SettingTitle>
                </EnumSelectorRow>
            </Item>
        {/if}
    </DynamicallySlottable>
</TitledContainer>
