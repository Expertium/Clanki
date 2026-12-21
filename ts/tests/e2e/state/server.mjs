// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

// Minimal static server for the fast state-driven e2e tests. It serves the
// built SvelteKit SPA and lets Playwright route handlers simulate the backend.
// No Qt process or real collection is started.

import { existsSync, readFileSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, normalize, resolve, sep } from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const port = Number(process.env.ANKI_STATE_PORT ?? "30100");
const repoRoot = resolve(fileURLToPath(new URL("../../../..", import.meta.url)));
const sveltekitRoot = join(repoRoot, "out", "sveltekit");
const webRoot = join(repoRoot, "qt", "aqt", "data", "web");

const mimeTypes = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".ico": "image/x-icon",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
};

function safeJoin(root, path) {
    const full = normalize(join(root, path));
    return full === root || full.startsWith(root + sep) ? full : null;
}

const sveltekitRoutes = new Set([
    "graphs",
    "congrats",
    "card-info",
    "change-notetype",
    "deck-options",
    "import-anki-package",
    "import-csv",
    "import-page",
    "image-occlusion",
    "preferences",
    "editor",
]);

function findFile(urlPath) {
    if (urlPath === "/favicon.ico") {
        return safeJoin(webRoot, "imgs/favicon.ico");
    }
    if (urlPath.startsWith("/_app/")) {
        return safeJoin(sveltekitRoot, urlPath);
    }
    if (sveltekitRoutes.has(urlPath.split("/")[1] ?? "")) {
        return join(sveltekitRoot, "index.html");
    }
    if (urlPath.startsWith("/_anki/sveltekit/_app/")) {
        return safeJoin(sveltekitRoot, urlPath.slice("/_anki/sveltekit".length));
    }
    if (extname(urlPath)) {
        for (const root of [sveltekitRoot, webRoot]) {
            const candidate = safeJoin(root, urlPath);
            if (candidate && existsSync(candidate) && statSync(candidate).isFile()) {
                return candidate;
            }
        }
        return null;
    }
    return join(sveltekitRoot, "index.html");
}

const fileCache = new Map();
const pathCache = new Map();

function resolveFile(urlPath) {
    if (!pathCache.has(urlPath)) {
        pathCache.set(urlPath, findFile(urlPath));
    }
    return pathCache.get(urlPath);
}

function readFileCached(file) {
    let body = fileCache.get(file);
    if (!body) {
        body = readFileSync(file);
        fileCache.set(file, body);
    }
    return body;
}

const server = createServer((req, res) => {
    const url = new URL(req.url ?? "/", `http://127.0.0.1:${port}`);
    if (process.env.STATE_LOG_REQUESTS) {
        console.log(`${req.method} ${url.pathname}`);
    }
    if (req.method !== "GET" && req.method !== "HEAD") {
        res.writeHead(405, { "Content-Type": "text/plain" });
        res.end("Method not allowed");
        return;
    }
    if (
        url.pathname.startsWith("/_anki/")
        && !url.pathname.startsWith("/_anki/sveltekit/_app/")
    ) {
        res.writeHead(404, { "Content-Type": "text/plain" });
        res.end(`No static handler for ${url.pathname}`);
        return;
    }
    let pathname;
    try {
        pathname = decodeURIComponent(url.pathname);
    } catch {
        res.writeHead(400, { "Content-Type": "text/plain" });
        res.end("Bad Request");
        return;
    }
    const file = resolveFile(pathname);
    if (!file || !existsSync(file) || !statSync(file).isFile()) {
        res.writeHead(404, { "Content-Type": "text/plain" });
        res.end(`Not found: ${url.pathname}`);
        return;
    }
    const body = readFileCached(file);
    const immutable = url.pathname.startsWith("/_app/immutable/")
        || url.pathname.startsWith("/_anki/sveltekit/_app/immutable/");
    res.writeHead(200, {
        "Content-Type": mimeTypes[extname(file)] ?? "application/octet-stream",
        "Content-Length": body.length,
        "Cache-Control": immutable ? "public, max-age=31536000, immutable" : "no-store",
    });
    res.end(req.method === "HEAD" ? undefined : body);
});

server.listen(port, "127.0.0.1", () => {
    console.log(`Fast e2e state server listening on http://127.0.0.1:${port}`);
});
