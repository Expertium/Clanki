<!--
Copyright: Ankitects Pty Ltd and contributors
License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
-->
<script>
    import Col from "$lib/components/Col.svelte";
    import ConfigInput from "$lib/components/ConfigInput.svelte";
    import Row from "$lib/components/Row.svelte";

    export let date;
    export let max = undefined;
    // Show the epoch for an empty date without writing it back on mount: that
    // would mark an untouched preset as changed (spec sched.fsrs7-bad-ignore-before-date).
    $: shownDate = date || "1970-01-01";

    function onDateInput(event) {
        const input = event.currentTarget;
        if (!input.value) {
            // An empty date means the epoch (spec sched.fsrs7-bad-ignore-before-date).
            // Refill the field without writing the epoch back, so clearing an
            // untouched date does not mark the preset as changed.
            input.value = "1970-01-01";
            if (date && date !== "1970-01-01") {
                date = "";
            }
            return;
        }
        date = input.value;
    }
</script>

<div>
    <ConfigInput>
        <Row --cols={13}>
            <Col --col-size={7} breakpoint="xs">
                <slot />
            </Col>
            <Col --col-size={6} breakpoint="xs">
                <input value={shownDate} on:input={onDateInput} type="date" {max} />
            </Col>
        </Row>
    </ConfigInput>
</div>

<style>
    input {
        width: 100%;
        -webkit-appearance: none;
        appearance: none;
    }
</style>
