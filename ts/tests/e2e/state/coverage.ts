// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import type { Page } from "@playwright/test";
import { appendFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";

let coverageDir: string | undefined;

function dir(): string | undefined {
    if (coverageDir === undefined) {
        coverageDir = process.env.STATE_COVERAGE_DIR;
        if (coverageDir) {
            mkdirSync(coverageDir, { recursive: true });
            coverageDir = join(coverageDir);
        }
    }
    return coverageDir || "";
}

export async function startStateCoverage(page: Page): Promise<void> {
    if (!process.env.STATE_COVERAGE_DIR) {
        return;
    }
    await page.coverage.startJSCoverage({
        resetOnNavigation: false,
        reportAnonymousScripts: false,
    });
}

export async function stopStateCoverage(page: Page, testTitle: string): Promise<void> {
    const targetDir = dir();
    if (!targetDir) {
        return;
    }
    try {
        const entries = await page.coverage.stopJSCoverage();
        const file = join(targetDir, `raw-${process.pid}.jsonl`);
        appendFileSync(file, JSON.stringify({ test: testTitle, entries }) + "\n");
    } catch {
        // Page may already be closed after a failed test.
    }
}
