// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

// Print line coverage gaps per file from an istanbul coverage-final.json.
import fs from "node:fs";

const input = process.argv[2] ?? "out/state-coverage-report/coverage-final.json";
const top = Number(process.argv[3] ?? 50);
const only = process.argv[4];
const root = `${process.cwd().replace(/\\/g, "/").replace(/\/$/, "")}/`;
function relativeFile(file) {
    const p = file.replace(/\\/g, "/");
    if (p.startsWith(root)) { return p.slice(root.length); }
    const index = p.indexOf("/ts/");
    return index >= 0 ? p.slice(index + 1) : p.replace(/^\.\//, "");
}
const data = JSON.parse(fs.readFileSync(input, "utf8"));
const rows = [];
for (const [file, cov] of Object.entries(data)) {
    const rel = relativeFile(cov.path ?? file);
    if (only && !rel.includes(only)) { continue; }
    const lines = {};
    for (const [key, location] of Object.entries(cov.statementMap ?? {})) {
        const line = location.start.line;
        const count = cov.s?.[key] ?? 0;
        lines[line] = Math.max(lines[line] ?? 0, count);
    }
    const missed = Object.entries(lines)
        .filter(([, n]) => n === 0)
        .map(([l]) => Number(l))
        .sort((a, b) => a - b);
    const total = Object.keys(lines).length;
    rows.push({
        file: rel,
        missed,
        total,
        pct: total ? (100 * (total - missed.length)) / total : 100,
    });
}
rows.sort((a, b) => b.missed.length - a.missed.length);
for (const r of rows.slice(0, top)) {
    const ranges = [];
    for (const l of r.missed) {
        const last = ranges[ranges.length - 1];
        if (last && l === last[1] + 1) { last[1] = l; }
        else { ranges.push([l, l]); }
    }
    const text = ranges
        .slice(0, 14)
        .map(([a, b]) => (a === b ? `${a}` : `${a}-${b}`))
        .join(",");
    console.log(
        `${String(r.missed.length).padStart(4)} missed ${String(r.total).padStart(4)} lines ${
            r.pct.toFixed(1).padStart(5)
        }% ${r.file}  [${text}${ranges.length > 14 ? ",..." : ""}]`,
    );
}
