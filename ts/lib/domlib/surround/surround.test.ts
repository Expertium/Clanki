// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
// @vitest-environment jsdom

import { beforeEach, describe, expect, test } from "vitest";

import { surround } from "./surround";
import { easyBold, easyUnderline, p } from "./test-utils";

function surroundNode(body: HTMLBodyElement, node: Node, style = easyBold): Range {
    const range = new Range();
    range.selectNode(node);
    return surround(range, body, style);
}

function surroundText(body: HTMLBodyElement, start: number, end: number): Range {
    const range = new Range();
    range.setStart(body.firstChild!, start);
    range.setEnd(body.firstChild!, end);
    return surround(range, body, easyBold);
}

function surroundSpan(body: HTMLBodyElement, start: Node, end: Node): Range {
    const range = new Range();
    range.setStartBefore(start);
    range.setEndAfter(end);
    return surround(range, body, easyBold);
}

describe("surround text", () => {
    let body: HTMLBodyElement;

    beforeEach(() => {
        body = p("111222");
    });

    test("all text", () => {
        const surroundedRange = surroundNode(body, body.firstChild!);

        expect(body).toHaveProperty("innerHTML", "<b>111222</b>");
        expect(surroundedRange.toString()).toEqual("111222");
    });

    test("first half", () => {
        const surroundedRange = surroundText(body, 0, 3);

        expect(body).toHaveProperty("innerHTML", "<b>111</b>222");
        expect(surroundedRange.toString()).toEqual("111");
    });

    test("second half", () => {
        const surroundedRange = surroundText(body, 3, 6);

        expect(body).toHaveProperty("innerHTML", "111<b>222</b>");
        expect(surroundedRange.toString()).toEqual("222");
    });
});

describe("surround text next to nested", () => {
    describe("before", () => {
        let body: HTMLBodyElement;

        beforeEach(() => {
            body = p("before<u><b>after</b></u>");
        });

        test("enlarges bottom tag of nested", () => {
            surroundNode(body, body.firstChild!, easyUnderline);

            expect(body).toHaveProperty("innerHTML", "<u>before<b>after</b></u>");
        });

        test("moves nested down", () => {
            surroundNode(body, body.firstChild!);

            expect(body).toHaveProperty("innerHTML", "<b>before<u>after</u></b>");
        });
    });

    describe("after", () => {
        let body: HTMLBodyElement;

        beforeEach(() => {
            body = p("<u><b>before</b></u>after");
        });

        test("enlarges bottom tag of nested", () => {
            surroundNode(body, body.childNodes[1], easyUnderline);

            expect(body).toHaveProperty("innerHTML", "<u><b>before</b>after</u>");
        });

        test("moves nested down", () => {
            surroundNode(body, body.childNodes[1]);

            expect(body).toHaveProperty("innerHTML", "<b><u>before</u>after</b>");
        });
    });

    describe("two nested", () => {
        let body: HTMLBodyElement;

        beforeEach(() => {
            body = p("aaa<i><b>bbb</b></i><i><b>ccc</b></i>");
        });

        test("extends to both", () => {
            surroundNode(body, body.firstChild!);

            expect(body).toHaveProperty("innerHTML", "<b>aaa<i>bbb</i><i>ccc</i></b>");
        });
    });
});

describe("surround across block element", () => {
    let body: HTMLBodyElement;

    beforeEach(() => {
        body = p("Before<br><ul><li>First</li><li>Second</li></ul>");
    });

    test("does not insert empty elements", () => {
        const surroundedRange = surroundSpan(
            body,
            body.firstChild!,
            body.lastChild!,
        );

        expect(body).toHaveProperty(
            "innerHTML",
            "<b>Before</b><br><ul><li><b>First</b></li><li><b>Second</b></li></ul>",
        );
        expect(surroundedRange.toString()).toEqual("BeforeFirstSecond");
    });
});

describe("next to nested", () => {
    let body: HTMLBodyElement;

    beforeEach(() => {
        body = p("111<b>222<b>333<b>444</b></b></b>555");
    });

    test("surround after", () => {
        surroundNode(body, body.lastChild!);

        expect(body).toHaveProperty("innerHTML", "111<b>222333444555</b>");
    });
});

describe("next to element with nested non-matching", () => {
    let body: HTMLBodyElement;

    beforeEach(() => {
        body = p("111<b>222<i>333<i>444</i></i></b>555");
    });

    test("surround after", () => {
        surroundNode(body, body.lastChild!);

        expect(body).toHaveProperty(
            "innerHTML",
            "111<b>222<i>333<i>444</i></i>555</b>",
        );
    });
});

describe("next to element with text element text", () => {
    let body: HTMLBodyElement;

    beforeEach(() => {
        body = p("111<b>222<b>333</b>444</b>555");
    });

    test("surround after", () => {
        surroundNode(body, body.lastChild!);

        expect(body).toHaveProperty("innerHTML", "111<b>222333444555</b>");
    });
});

describe("surround elements that already have nested block", () => {
    let body: HTMLBodyElement;

    beforeEach(() => {
        body = p("<b>1<b>2</b></b><br>");
    });

    test("normalizes nodes", () => {
        surroundNode(body, body.children[0]);

        expect(body).toHaveProperty("innerHTML", "<b>12</b><br>");
    });
});

describe("surround complicated nested structure", () => {
    let body: HTMLBodyElement;

    beforeEach(() => {
        body = p("<i>1</i><b><i>2</i>3<i>4</i></b><i>5</i>");
    });

    test("normalize nodes", () => {
        const surroundedRange = surroundSpan(
            body,
            body.firstElementChild!.firstChild!,
            body.lastElementChild!.firstChild!,
        );

        expect(body).toHaveProperty(
            "innerHTML",
            "<b><i>1</i><i>2</i>3<i>4</i><i>5</i></b>",
        );
        expect(surroundedRange.toString()).toEqual("12345");
    });
});

describe("skips over empty elements", () => {
    describe("joins two newly created", () => {
        let body: HTMLBodyElement;

        beforeEach(() => {
            body = p("before<br>after");
        });

        test("normalize nodes", () => {
            const surroundedRange = surroundSpan(
                body,
                body.firstChild!,
                body.childNodes[2]!,
            );

            expect(body).toHaveProperty("innerHTML", "<b>before<br>after</b>");
            expect(surroundedRange.toString()).toEqual("beforeafter");
        });
    });

    describe("joins with already existing", () => {
        let body: HTMLBodyElement;

        beforeEach(() => {
            body = p("before<br><b>after</b>");
        });

        test("normalize nodes", () => {
            surroundNode(body, body.firstChild!);

            expect(body).toHaveProperty("innerHTML", "<b>before<br>after</b>");
        });

        test("normalize node contents", () => {
            const range = new Range();
            range.selectNodeContents(body.firstChild!);
            const surroundedRange = surround(range, body, easyBold);

            expect(body).toHaveProperty("innerHTML", "<b>before<br>after</b>");
            expect(surroundedRange.toString()).toEqual("before");
        });
    });
});
