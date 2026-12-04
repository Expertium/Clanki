<!--
    Copyright: Ankitects Pty Ltd and contributors
    License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script lang="ts">
    import Tooltip from "bootstrap/js/dist/tooltip";
    import { onDestroy } from "svelte";

    type TriggerType =
        | "hover focus"
        | "click"
        | "hover"
        | "focus"
        | "manual"
        | "click hover"
        | "click focus"
        | "click hover focus";

    export let tooltip: string;
    export let trigger: TriggerType = "hover focus";

    export let placement: "auto" | "top" | "bottom" | "left" | "right" = "top";
    export let html = false;

    let tooltipElement: HTMLElement;

    let tooltipObject: Tooltip;
    function createTooltip(element: HTMLElement): void {
        tooltipElement = element;
        element.title = tooltip;
        tooltipObject = new Tooltip(element, {
            placement,
            html,
            offset: [0, 0],
            delay: { show: 0, hide: 0 },
            trigger,
        });
    }

    onDestroy(() => {
        tooltipElement?.addEventListener("hidden.bs.tooltip", () => {
            tooltipObject?.dispose();
        });
        tooltipObject?.hide();
    });
</script>

<slot {createTooltip} {tooltipObject} />

<style lang="scss">
    /* tooltip is inserted under the body tag
    /* long tooltips can cause x-overflow */
    :global(body) {
        overflow-x: hidden;
    }
</style>
