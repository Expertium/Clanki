<!--
Copyright: Ankitects Pty Ltd and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script lang="ts">
    import * as tr from "@generated/ftl";
    import { chromiumVersion, isApplePlatform } from "@tslib/platform";
    import { getPlatformString } from "@tslib/shortcuts";
    import { createEventDispatcher } from "svelte";
    import { get } from "svelte/store";

    import ButtonGroup from "$lib/components/ButtonGroup.svelte";
    import Icon from "$lib/components/Icon.svelte";
    import IconButton from "$lib/components/IconButton.svelte";
    import { clozeIcon, incrementClozeIcon } from "$lib/components/icons";
    import Shortcut from "$lib/components/Shortcut.svelte";

    import { context as noteEditorContext } from "./NoteEditor.svelte";
    import { editingInputIsRichText } from "./rich-text-input";

    export let alwaysEnabled = false;

    const { focusedInput, fields } = noteEditorContext.get();

    // Workaround for Cmd+Option+Shift+C not working on macOS on older Chromium
    // versions.
    const chromiumVer = chromiumVersion();
    const event =
        isApplePlatform() && chromiumVer != null && chromiumVer <= 112
            ? "keyup"
            : "keydown";

    const clozePattern = /\{\{c(\d+)::/gu;
    function getCurrentHighestCloze(increment: boolean): number {
        let highest = 0;

        for (const field of fields) {
            const content = field.editingArea?.content;
            const fieldHTML = content ? get(content) : "";
            let match: RegExpMatchArray | null = null;

            while ((match = clozePattern.exec(fieldHTML))) {
                highest = Math.max(highest, Number(match[1]));
            }
        }

        return Math.max(1, increment ? highest + 1 : highest);
    }

    const dispatch = createEventDispatcher();

    function surroundCloze(increment: boolean): void {
        const highestCloze = getCurrentHighestCloze(increment);
        dispatch("surround", {
            prefix: `{{c${highestCloze}::`,
            suffix: "}}",
        });
    }

    $: enabled =
        alwaysEnabled ||
        ($focusedInput &&
            editingInputIsRichText($focusedInput) &&
            $focusedInput.isClozeField);
    $: disabled = !enabled;

    const incrementKeyCombination = "Control+Shift+C";
    const sameKeyCombination = "Control+Alt+Shift+C";
</script>

<ButtonGroup>
    <IconButton
        tooltip="{tr.editingClozeDeletion()} ({getPlatformString(
            incrementKeyCombination,
        )})"
        {disabled}
        on:click={() => surroundCloze(true)}
        --border-left-radius="5px"
    >
        <Icon icon={incrementClozeIcon} />
    </IconButton>

    <Shortcut
        keyCombination={incrementKeyCombination}
        event="keydown"
        on:action={() => surroundCloze(true)}
    />

    <IconButton
        tooltip="{tr.editingClozeDeletionRepeat()} ({getPlatformString(
            sameKeyCombination,
        )})"
        {disabled}
        on:click={() => surroundCloze(false)}
        --border-right-radius="5px"
    >
        <Icon icon={clozeIcon} />
    </IconButton>

    <Shortcut
        keyCombination={sameKeyCombination}
        {event}
        on:action={() => surroundCloze(false)}
    />
</ButtonGroup>
