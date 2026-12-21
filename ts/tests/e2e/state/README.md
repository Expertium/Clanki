# Fast mocked-state e2e tests

These tests exercise every SvelteKit route of Clanki in a real browser with the
backend mocked. No Qt window and no Anki process are started, so the whole
suite runs in a few seconds.

## How it works

- `server.mjs` is a tiny static server for `out/sveltekit` and
  `qt/aqt/data/web`.
- `fixtures.ts` installs a Playwright route for `/_anki/**` and answers each
  protobuf RPC with a generated message supplied by the test. Unhandled RPCs
  fail the test after it finishes.
- Each `*.test.ts` loads one route and drives it through a set of backend
  states by changing the mocked replies.

## Run

```sh
just test-e2e-state      # build the web frontend, then run the suite
just test-e2e-state --ui # open Playwright UI mode
```

Locally (without `just`):

```sh
./ninja sveltekit
out/node_modules/.bin/playwright test --config playwright.state.config.ts
```

## Add a test

```ts
import { GetImageForOcclusionResponse } from "@generated/anki/image_occlusion_pb";
import { expect, test } from "./fixtures";

test("route shows an image", async ({ page, rpc }) => {
    rpc.reply(
        "getImageForOcclusion",
        new GetImageForOcclusionResponse({ name: "x.svg" }),
    );
    await page.goto("/image-occlusion/x.svg");
    await expect(page.locator("img")).toBeVisible();
});
```

Replies must be generated protobuf messages, raw `Uint8Array`s, or
`{ status, text }` for an HTTP error. Larger routes keep their helpers in a
module next to the tests that use them.
