// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

// Union line coverage of the mocked browser state suite (state-coverage.mjs)
// and the fast Vitest suite. The denominator is the state report's source-line
// universe; Vitest adds hits on lines that no browser test reaches.
//
// Usage:
//   node tools/coverage/frontend-union-coverage.mjs [state-final.json] [vitest-final.json] [out.json]
import libCoverage from "istanbul-lib-coverage";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

const statePath = process.argv[2] ?? "out/state-coverage-report/coverage-final.json";
const vitestPath = process.argv[3] ?? "ts/coverage/coverage-final.json";
const outPath = process.argv[4] ?? "out/state-coverage-report/summary-union.json";

const stateMap = libCoverage.createCoverageMap(
    JSON.parse(readFileSync(statePath, "utf8")),
);
const vitestMap = libCoverage.createCoverageMap(
    JSON.parse(readFileSync(vitestPath, "utf8")),
);
function normalizeFile(file) {
    const p = file.replace(/\\/g, "/").replace(/^\.\//, "");
    const root = `${process.cwd().replace(/\\/g, "/").replace(/\/$/, "")}/`;
    if (p.startsWith(root)) {
        return p.slice(root.length);
    }
    const marker = "/ts/";
    const index = p.indexOf(marker);
    return index >= 0 ? p.slice(index + 1) : p;
}

function coverageByFile(map) {
    return new Map(
        map.files().map((file) => [
            normalizeFile(file),
            map.fileCoverageFor(file).getLineCoverage(),
        ]),
    );
}

const stateFiles = coverageByFile(stateMap);
const vitestFiles = coverageByFile(vitestMap);

let totalLines = 0;
let stateCoveredLines = 0;
let unionCoveredLines = 0;
let addedByVitest = 0;
const addedByFile = [];

for (const [file, stateLines] of stateFiles) {
    const vitestLines = vitestFiles.get(file) ?? {};
    let addedHere = 0;
    for (const [line, hits] of Object.entries(stateLines)) {
        totalLines++;
        const stateHit = hits > 0;
        const vitestHit = (vitestLines[line] ?? 0) > 0;
        if (stateHit) { stateCoveredLines++; }
        if (stateHit || vitestHit) {
            unionCoveredLines++;
            if (!stateHit && vitestHit) { addedHere++; }
        }
    }
    addedByVitest += addedHere;
    if (addedHere > 0) {
        addedByFile.push({ lines: addedHere, file });
    }
}

addedByFile.sort((a, b) => b.lines - a.lines);
const result = {
    totalLines,
    stateCoveredLines,
    stateLinePct: Number(((stateCoveredLines / totalLines) * 100).toFixed(2)),
    unionCoveredLines,
    unionLinePct: Number(((unionCoveredLines / totalLines) * 100).toFixed(2)),
    addedByVitest,
    addedByFile: addedByFile.slice(0, 25),
};
mkdirSync(dirname(outPath), { recursive: true });
writeFileSync(outPath, JSON.stringify(result, null, 2) + "\n");
console.log(
    `frontend union: ${result.unionCoveredLines}/${result.totalLines} lines = ${result.unionLinePct}% (state ${result.stateLinePct}%, +${result.addedByVitest} lines from Vitest)`,
);
