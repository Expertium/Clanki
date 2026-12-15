<!--
Copyright: Ankitects Pty Ltd and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script lang="ts">
    import * as tr from "@generated/ftl";
    import { HelpPage } from "@tslib/help-page";
    import type Carousel from "bootstrap/js/dist/carousel";
    import type Modal from "bootstrap/js/dist/modal";

    import DynamicallySlottable from "$lib/components/DynamicallySlottable.svelte";
    import EnumSelectorRow from "$lib/components/EnumSelectorRow.svelte";
    import HelpModal from "$lib/components/HelpModal.svelte";
    import Item from "$lib/components/Item.svelte";
    import SettingTitle from "$lib/components/SettingTitle.svelte";
    import SwitchRow from "$lib/components/SwitchRow.svelte";
    import TitledContainer from "$lib/components/TitledContainer.svelte";
    import type { HelpItem } from "$lib/components/types";

    import { answerChoices, questionActionChoices } from "./choices";
    import type { DeckOptionsState } from "./lib";
    import SpinBoxFloatRow from "./SpinBoxFloatRow.svelte";

    export let state: DeckOptionsState;
    export let api: Record<string, never>;

    const config = state.currentConfig;
    // which settings show (ui-split.ts)
    const shown = state.settingShown;
    const defaults = state.defaults;

    const settings = {
        secondsToShowQuestion: {
            title: tr.deckConfigSecondsToShowQuestion(),
            help: tr.deckConfigSecondsToShowQuestionTooltip3(),
        },
        secondsToShowAnswer: {
            title: tr.deckConfigSecondsToShowAnswer(),
            help: tr.deckConfigSecondsToShowAnswerTooltip2(),
        },
        waitForAudio: {
            title: tr.deckConfigWaitForAudio(),
            help: tr.deckConfigWaitForAudioTooltip2(),
        },
        questionAction: {
            title: tr.deckConfigQuestionAction(),
            help: tr.deckConfigQuestionActionToolTip(),
        },
        answerAction: {
            title: tr.deckConfigAnswerAction(),
            help: tr.deckConfigAnswerActionTooltip2(),
        },
    };
    const helpSections: HelpItem[] = Object.values(settings);

    let modal: Modal;
    let carousel: Carousel;

    function openHelp(key: keyof typeof settings): void {
        modal.show();
        carousel.to(Object.keys(settings).indexOf(key));
    }
</script>

<TitledContainer title={tr.actionsAutoAdvance()}>
    <HelpModal
        title={tr.actionsAutoAdvance()}
        url={HelpPage.DeckOptions.autoAdvance}
        slot="tooltip"
        {helpSections}
        on:mount={(e) => {
            modal = e.detail.modal;
            carousel = e.detail.carousel;
        }}
    />
    <DynamicallySlottable slotHost={Item} {api}>
        {#if $shown("secondsToShowQuestion", "section")}
            <Item>
                <SpinBoxFloatRow
                    bind:value={$config.secondsToShowQuestion}
                    defaultValue={defaults.secondsToShowQuestion}
                    step={0.1}
                >
                    <SettingTitle on:click={() => openHelp("secondsToShowQuestion")}>
                        {settings.secondsToShowQuestion.title}
                    </SettingTitle>
                </SpinBoxFloatRow>
            </Item>
        {/if}

        {#if $shown("secondsToShowAnswer", "section")}
            <Item>
                <SpinBoxFloatRow
                    bind:value={$config.secondsToShowAnswer}
                    defaultValue={defaults.secondsToShowAnswer}
                    step={0.1}
                >
                    <SettingTitle on:click={() => openHelp("secondsToShowAnswer")}>
                        {settings.secondsToShowAnswer.title}
                    </SettingTitle>
                </SpinBoxFloatRow>
            </Item>
        {/if}

        {#if $shown("waitForAudio", "section")}
            <Item>
                <SwitchRow
                    bind:value={$config.waitForAudio}
                    defaultValue={defaults.waitForAudio}
                >
                    <SettingTitle on:click={() => openHelp("waitForAudio")}>
                        {settings.waitForAudio.title}
                    </SettingTitle>
                </SwitchRow>
            </Item>
        {/if}

        {#if $shown("questionAction", "section")}
            <Item>
                <EnumSelectorRow
                    bind:value={$config.questionAction}
                    defaultValue={defaults.questionAction}
                    choices={questionActionChoices()}
                >
                    <SettingTitle on:click={() => openHelp("questionAction")}>
                        {settings.questionAction.title}
                    </SettingTitle>
                </EnumSelectorRow>
            </Item>
        {/if}
        {#if $shown("answerAction", "section")}
            <Item>
                <EnumSelectorRow
                    bind:value={$config.answerAction}
                    defaultValue={defaults.answerAction}
                    choices={answerChoices()}
                >
                    <SettingTitle on:click={() => openHelp("answerAction")}>
                        {settings.answerAction.title}
                    </SettingTitle>
                </EnumSelectorRow>
            </Item>
        {/if}
    </DynamicallySlottable>
</TitledContainer>
