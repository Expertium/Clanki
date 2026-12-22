// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

// Merge raw Playwright V8 JS coverage captured by the state e2e fixtures,
// map it back to original TS/Svelte sources through the Vite source maps,
// and print a line/branch/function/statement summary.
//
// Usage: node tools/coverage/state-coverage.mjs [rawDir] [reportDir]
import { convert } from "ast-v8-to-istanbul";
import libCoverage from "istanbul-lib-coverage";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { parseAst } from "vite";

const repoRoot = path.resolve(import.meta.dirname, "../..");
const rawDir = path.resolve(repoRoot, process.argv[2] ?? "out/state-coverage");
const reportDir = path.resolve(
    repoRoot,
    process.argv[3] ?? "out/state-coverage-report",
);
const buildDir = path.resolve(repoRoot, "out/sveltekit");
// Source maps emitted by Vite use paths relative to the intermediate build
// directory, not the copied out/sveltekit directory.
const outputClientDir = path.resolve(repoRoot, "ts/.svelte-kit/output/client");

const rawFiles = fs
    .readdirSync(rawDir)
    .filter((name) => name.startsWith("raw-") && name.endsWith(".jsonl"));
if (rawFiles.length === 0) {
    console.error(`No raw-*.jsonl files in ${rawDir}`);
    process.exit(1);
}

/** @type {Map<string, {mapPath:string, map:any, ast:any, code:string, functions:Map<string, any>}>} */
const scriptCache = new Map();
const seenTests = new Set();
let skippedEntries = 0;

function scriptContext(url) {
    let pathname;
    try {
        pathname = new URL(url).pathname;
    } catch {
        return undefined;
    }
    if (pathname.startsWith("/_anki/sveltekit/")) {
        pathname = pathname.slice("/_anki/sveltekit".length);
    }
    if (!pathname.startsWith("/_app/immutable/") || !pathname.endsWith(".mjs")) {
        return undefined;
    }
    if (scriptCache.has(pathname)) {
        return scriptCache.get(pathname);
    }
    const filePath = path.join(buildDir, pathname);
    const mapPath = `${filePath}.map`;
    if (!fs.existsSync(filePath) || !fs.existsSync(mapPath)) {
        scriptCache.set(pathname, undefined);
        return undefined;
    }
    const code = fs.readFileSync(filePath, "utf8");
    const map = JSON.parse(fs.readFileSync(mapPath, "utf8"));
    const mapDir = path.dirname(path.join(outputClientDir, pathname));
    map.sources = (map.sources ?? []).map((source) => path.resolve(mapDir, source).replaceAll("\\", "/"));
    const ctx = {
        mapPath,
        map,
        code,
        fileUrl: pathToFileURL(filePath).href,
        ast: parseAst(code),
        functions: new Map(),
    };
    scriptCache.set(pathname, ctx);
    return ctx;
}

function mergeFunctions(ctx, functions) {
    for (const fn of functions) {
        const range0 = fn.ranges?.[0];
        if (!range0) { continue; }
        const key = `${fn.functionName}\0${range0.startOffset}\0${range0.endOffset}`;
        let merged = ctx.functions.get(key);
        if (!merged) {
            merged = {
                functionName: fn.functionName,
                isBlockCoverage: fn.isBlockCoverage,
                ranges: fn.ranges.map((range) => ({ ...range })),
            };
            ctx.functions.set(key, merged);
        } else {
            for (const range of fn.ranges) {
                const target = merged.ranges.find(
                    (candidate) =>
                        candidate.startOffset === range.startOffset
                        && candidate.endOffset === range.endOffset,
                );
                if (target) {
                    target.count += range.count;
                } else {
                    merged.ranges.push({ ...range });
                }
            }
        }
    }
}

function loadScriptContext(scriptPath) {
    const filePath = scriptPath;
    if (!filePath.endsWith(".mjs")) { return undefined; }
    const pathname = `/${path.relative(buildDir, filePath).replaceAll("\\", "/")}`;
    if (scriptCache.has(pathname)) { return scriptCache.get(pathname); }
    const mapPath = `${filePath}.map`;
    if (!fs.existsSync(filePath) || !fs.existsSync(mapPath)) {
        scriptCache.set(pathname, undefined);
        return undefined;
    }
    const code = fs.readFileSync(filePath, "utf8");
    const map = JSON.parse(fs.readFileSync(mapPath, "utf8"));
    const mapDir = path.dirname(path.join(outputClientDir, pathname));
    map.sources = (map.sources ?? []).map((source) => path.resolve(mapDir, source).replaceAll("\\", "/"));
    const ctx = {
        mapPath,
        map,
        code,
        fileUrl: pathToFileURL(filePath).href,
        ast: parseAst(code),
        functions: new Map(),
    };
    scriptCache.set(pathname, ctx);
    return ctx;
}

function preloadAllScripts(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) { preloadAllScripts(full); }
        else if (entry.name.endsWith(".mjs.map")) { loadScriptContext(full.slice(0, -4)); }
    }
}
preloadAllScripts(path.join(buildDir, "_app/immutable"));

for (const rawFile of rawFiles) {
    for (
        const line of fs
            .readFileSync(path.join(rawDir, rawFile), "utf8")
            .split("\n")
    ) {
        if (!line.trim()) { continue; }
        let record;
        try {
            record = JSON.parse(line);
        } catch {
            continue;
        }
        if (record.test) { seenTests.add(record.test); }
        for (const entry of record.entries ?? []) {
            const ctx = scriptContext(entry.url);
            if (!ctx || !Array.isArray(entry.functions)) {
                skippedEntries++;
                continue;
            }
            mergeFunctions(ctx, entry.functions);
        }
    }
}

const merged = libCoverage.createCoverageMap({});
let converted = 0;
for (const [pathname, ctx] of scriptCache) {
    if (!ctx) { continue; }
    let data;
    try {
        data = await convert({
            ast: ctx.ast,
            code: ctx.code,
            coverage: {
                scriptId: "0",
                url: ctx.fileUrl,
                functions: [...ctx.functions.values()],
            },
            sourceMap: ctx.map,
            wrapperLength: 0,
        });
    } catch (err) {
        console.error(`convert failed for ${pathname}: ${err.message}`);
        continue;
    }
    converted++;
    const kept = {};
    for (const [filePath, fileCov] of Object.entries(data)) {
        const rel = path
            .relative(repoRoot, path.resolve(repoRoot, filePath))
            .replaceAll("\\", "/");
        if (
            rel.startsWith("ts/")
            && !rel.startsWith("ts/tests/")
            && !rel.startsWith("ts/.svelte-kit/")
            && !rel.startsWith("ts/src/")
        ) {
            kept[rel] = fileCov;
        }
    }
    if (Object.keys(kept).length > 0) {
        merged.merge(kept);
    }
}

const summary = merged.getCoverageSummary();
const pct = (s) => (typeof s.pct === "number" ? Math.round(s.pct * 10) / 10 : 0);
const rows = [];
for (const file of merged.files()) {
    const cov = merged.fileCoverageFor(file);
    const s = cov.toSummary();
    rows.push({
        file,
        lines: pct(s.lines),
        statements: pct(s.statements),
        branches: pct(s.branches),
        functions: pct(s.functions),
        linesTotal: s.lines.total,
        linesCovered: s.lines.covered,
        branchesTotal: s.branches.total,
        branchesCovered: s.branches.covered,
    });
}
rows.sort((a, b) => a.lines - b.lines || a.file.localeCompare(b.file));

fs.mkdirSync(reportDir, { recursive: true });
const report = {
    generatedAt: new Date().toISOString(),
    tests: seenTests.size,
    convertedScripts: converted,
    skippedEntries,
    scripts: scriptCache.size,
    summary: {
        lines: {
            pct: pct(summary.lines),
            covered: summary.lines.covered,
            total: summary.lines.total,
        },
        statements: {
            pct: pct(summary.statements),
            covered: summary.statements.covered,
            total: summary.statements.total,
        },
        branches: {
            pct: pct(summary.branches),
            covered: summary.branches.covered,
            total: summary.branches.total,
        },
        functions: {
            pct: pct(summary.functions),
            covered: summary.functions.covered,
            total: summary.functions.total,
        },
    },
    files: rows,
};
fs.writeFileSync(path.join(reportDir, "summary.json"), JSON.stringify(report, null, 2));
fs.writeFileSync(
    path.join(reportDir, "coverage-final.json"),
    JSON.stringify(merged.toJSON(), null, 2),
);

console.log(
    `tests=${report.tests} scripts=${report.scripts} converted=${converted} skipped=${skippedEntries}`,
);
console.log(
    `lines ${pct(summary.lines)}% (${summary.lines.covered}/${summary.lines.total}) `
        + `statements ${pct(summary.statements)}% (${summary.statements.covered}/${summary.statements.total}) `
        + `branches ${pct(summary.branches)}% (${summary.branches.covered}/${summary.branches.total}) `
        + `functions ${pct(summary.functions)}% (${summary.functions.covered}/${summary.functions.total})`,
);
console.log("lowest-covered files:");
for (const row of rows.slice(0, 40)) {
    console.log(
        `${String(row.lines).padStart(5)}% lines ${String(row.linesCovered).padStart(4)}/${
            String(row.linesTotal).padEnd(4)
        } `
            + `${String(row.branches).padStart(5)}% br ${row.file}`,
    );
}
