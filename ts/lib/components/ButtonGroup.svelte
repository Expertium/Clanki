<!--
Copyright: Ankitects Pty Ltd and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script lang="ts">
    export let id: string | undefined = undefined;
    let className: string = "";
    export { className as class };

    export let size: number | undefined = undefined;
    export let wrap: boolean | undefined = undefined;

    $: style =
        (size ? `--buttons-size: ${size}rem; ` : "") +
        (wrap === undefined ? "" : `--buttons-wrap: ${wrap ? "wrap" : "nowrap"}; `);
</script>

<div {id} class="button-group btn-group {className}" {style} dir="ltr" role="group">
    <slot />
</div>

<style lang="scss">
    .button-group {
        display: flex;
        flex-flow: row var(--buttons-wrap);
    }
</style>
