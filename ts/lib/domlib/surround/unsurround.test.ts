// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
// @vitest-environment jsdom

import { describe, expect, test } from "vitest";

import { unsurround } from "./surround";
import { easyBold, p } from "./test-utils";

describe("unsurround text", () => {
    test("normalizes nodes", () => {
        const body = p("<b>test</b>");
        const range = new Range();
        range.selectNode(body.firstChild!);

        unsurround(range, body, easyBold);
        expect(body).toHaveProperty("innerHTML", "test");
    });
});

describe("unsurround element with surrounding text", () => {
    test("normalizes nodes", () => {
        const body = p("11<b>22</b>33");
        const range = new Range();
        range.selectNode(body.firstElementChild!);

        unsurround(range, body, easyBold);

        expect(body).toHaveProperty("innerHTML", "112233");
    });
});

describe("with bold around block item", () => {
    test("unsurround list item", () => {
        const body = p("<b>111<br><ul><li>222</li></ul></b>");
        const range = new Range();
        range.selectNodeContents(
            body.firstChild!.childNodes[2].firstChild!.firstChild!,
        );

        unsurround(range, body, easyBold);

        expect(body).toHaveProperty("innerHTML", "<b>111</b><br><ul><li>222</li></ul>");
    });
});

describe("with two double nested and one single nested", () => {
    test("unsurround single and one double nested", () => {
        const body = p("<b>aaa<b>bbb</b><b>ccc</b></b>");
        const range = new Range();
        range.setStartBefore(body.firstChild!.firstChild!);
        range.setEndAfter(body.firstChild!.childNodes[1].firstChild!);

        const surroundedRange = unsurround(range, body, easyBold);
        expect(body).toHaveProperty("innerHTML", "aaabbb<b>ccc</b>");
        expect(surroundedRange.toString()).toEqual("aaabbb");
    });
});
