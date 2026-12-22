// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { OpChanges } from "@generated/anki/collection_pb";
import { SetConfigJsonRequest } from "@generated/anki/config_pb";
import { Json } from "@generated/anki/generic_pb";

import { expect, test } from "./fixtures";

function configJson(value: unknown): Json {
    return new Json({ json: new TextEncoder().encode(JSON.stringify(value)) });
}

test.describe("preferences page states", () => {
    test("missing experimental config renders unchecked switch", async ({ page, rpc }) => {
        rpc.reply("getConfigJson", configJson(null));
        await page.goto("/preferences");

        const checkbox = page.locator("input[type='checkbox']").first();
        await expect(checkbox).toBeVisible();
        await expect(checkbox).not.toBeChecked();
    });

    test("enabled flag renders checked switch", async ({ page, rpc }) => {
        rpc.reply("getConfigJson", configJson({ "1": true }));
        await page.goto("/preferences");

        await expect(page.locator("input[type='checkbox']").first()).toBeChecked();
    });

    test("toggling saves merged json and preserves other keys", async ({ page, rpc }) => {
        rpc.reply("getConfigJson", configJson({ "1": false, "2": true }));
        rpc.reply("setConfigJson", new OpChanges());
        await page.goto("/preferences");

        const checkbox = page.locator("input[type='checkbox']").first();
        await checkbox.click();
        await expect(checkbox).toBeChecked();

        await expect.poll(() => rpc.callsTo("setConfigJson").length).toBe(1);
        const saved = SetConfigJsonRequest.fromBinary(rpc.callsTo("setConfigJson")[0]);
        expect(saved.key).toBe("experimentalFeatures");
        expect(JSON.parse(new TextDecoder().decode(saved.valueJson))).toEqual({
            "1": true,
            "2": true,
        });
    });
});
