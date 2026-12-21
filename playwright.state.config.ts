// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { defineConfig } from "@playwright/test";

// Keep this below the Linux/macOS/Windows ephemeral port ranges, so a
// lingering client socket from the regular e2e suite cannot collide with us.
const STATE_PORT = process.env.ANKI_STATE_PORT ?? "30100";

export default defineConfig({
    testDir: "./ts/tests/e2e/state",
    outputDir: "./out/e2e-state-report/",
    fullyParallel: true,
    workers: process.env.CI ? 4 : undefined,
    forbidOnly: !!process.env.CI,
    retries: 0,
    timeout: 45_000,
    expect: { timeout: 10_000 },
    reporter: process.env.CI
        ? [
            ["github"],
            ["html", { open: "never", outputFolder: "out/e2e-state-report" }],
        ]
        : "list",
    use: {
        baseURL: `http://127.0.0.1:${STATE_PORT}`,
        trace: process.env.STATE_TRACE ? "retain-on-failure" : "off",
        screenshot: "only-on-failure",
    },
    webServer: {
        command: `"${process.execPath}" ts/tests/e2e/state/server.mjs`,
        url: `http://127.0.0.1:${STATE_PORT}/`,
        timeout: 15_000,
        reuseExistingServer: !process.env.CI,
        stdout: "pipe",
        stderr: "pipe",
        env: {
            ANKI_STATE_PORT: STATE_PORT,
        },
    },
});
