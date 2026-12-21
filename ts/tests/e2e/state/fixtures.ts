// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { Json } from "@generated/anki/generic_pb";
import { CongratsInfoResponse } from "@generated/anki/scheduler_pb";
import type { Browser, BrowserContext, Page } from "@playwright/test";
import { expect as baseExpect, test as base } from "@playwright/test";
import { appendFileSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { startStateCoverage, stopStateCoverage } from "./coverage";

let cachedI18n: Json | undefined;

function defaultI18n(): Json {
    if (!cachedI18n) {
        const resources = ["core", "qt"]
            .flatMap((dir) =>
                readdirSync(join(process.cwd(), "ftl", dir))
                    .filter((name) => name.endsWith(".ftl"))
                    .map((name) => readFileSync(join(process.cwd(), "ftl", dir, name), "utf8"))
            )
            .join("\n");
        cachedI18n = new Json({
            json: new TextEncoder().encode(
                JSON.stringify({ langs: ["en-US"], resources: [resources] }),
            ),
        });
    }
    return cachedI18n;
}

interface BinaryMessage {
    toBinary(): Uint8Array;
}

export type RpcReply = Uint8Array | BinaryMessage | { status: number; text: string };

export type RpcHandler = (requestBody: Uint8Array) => RpcReply | Promise<RpcReply>;

export class MockRpc {
    private handlers = new Map<string, RpcHandler>();
    private transitHandlers = new Map<string, () => RpcReply>();
    readonly calls = new Map<string, Uint8Array[]>();
    readonly unexpected: string[] = [];

    beginTransit(handlers: Map<string, () => RpcReply>): void {
        this.transitHandlers = new Map(handlers);
    }

    endTransit(): void {
        this.transitHandlers = new Map();
    }

    /** Always answer this RPC with the same message (or message factory). */
    reply(method: string, message: RpcReply | (() => RpcReply)): void {
        if (typeof message === "function") {
            this.handlers.set(method, () => message());
        } else {
            this.handlers.set(method, () => message);
        }
    }

    /** Answer this RPC dynamically. */
    on(method: string, handler: RpcHandler): void {
        this.handlers.set(method, handler);
    }

    callsTo(method: string): Uint8Array[] {
        return this.calls.get(method) ?? [];
    }

    async handle(method: string, body: Uint8Array): Promise<RpcReply> {
        const transit = this.transitHandlers.get(method);
        if (transit) {
            return await transit();
        }
        const { calls } = this;
        const list = calls.get(method) ?? [];
        list.push(body);
        calls.set(method, list);
        const handler = this.handlers.get(method);
        if (!handler) {
            this.unexpected.push(method);
            return { status: 404, text: `No mock handler for RPC ${method}` };
        }
        return await handler(body);
    }
}

function mockFetchInit(): void {
    function toBase64(bytes: Uint8Array): string {
        let binary = "";
        for (let i = 0; i < bytes.length; i += 0x8000) {
            binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
        }
        return btoa(binary);
    }

    interface StateWindow extends Window {
        __stateMockRpc: (
            method: string,
            bodyBase64: string,
        ) => Promise<{ status: number; bodyBase64?: string; text?: string }>;
        __stateStopTimers?: () => void;
        __stateResumeTimers?: () => void;
        __stateGoto?: unknown;
    }

    const state = window as unknown as StateWindow;

    let stopped = false;
    const nativeSetTimeout = window.setTimeout.bind(window);
    const nativeClearTimeout = window.clearTimeout.bind(window);
    const nativeSetInterval = window.setInterval.bind(window);
    const nativeClearInterval = window.clearInterval.bind(window);
    const timeouts = new Set<number>();
    const intervals = new Set<number>();

    window.setTimeout = ((
        handler: TimerHandler,
        timeout?: number,
        ...args: unknown[]
    ) => {
        if (stopped || typeof handler !== "function") {
            return 0;
        }
        const id = nativeSetTimeout(() => {
            timeouts.delete(id);
            handler(...args);
        }, timeout);
        timeouts.add(id);
        return id;
    }) as typeof window.setTimeout;

    window.clearTimeout = ((id?: number) => {
        if (typeof id === "number") {
            timeouts.delete(id);
        }
        nativeClearTimeout(id);
    }) as typeof window.clearTimeout;

    window.setInterval = ((
        handler: TimerHandler,
        timeout?: number,
        ...args: unknown[]
    ) => {
        if (stopped || typeof handler !== "function") {
            return 0;
        }
        const id = nativeSetInterval(handler, timeout, ...args);
        intervals.add(id);
        return id;
    }) as typeof window.setInterval;

    window.clearInterval = ((id?: number) => {
        if (typeof id === "number") {
            intervals.delete(id);
        }
        nativeClearInterval(id);
    }) as typeof window.clearInterval;

    state.__stateStopTimers = () => {
        stopped = true;
        for (const id of timeouts) {
            nativeClearTimeout(id);
        }
        for (const id of intervals) {
            nativeClearInterval(id);
        }
        timeouts.clear();
        intervals.clear();
    };

    state.__stateResumeTimers = () => {
        stopped = false;
    };

    const nativeFetch = window.fetch.bind(window);
    window.fetch = async (
        input: RequestInfo | URL,
        init?: RequestInit,
    ): Promise<Response> => {
        let rawUrl: string;
        if (typeof input === "string") {
            rawUrl = input;
        } else if (input instanceof URL) {
            rawUrl = input.href;
        } else {
            rawUrl = input.url;
        }
        const url = new URL(rawUrl, location.href);
        if (!url.pathname.startsWith("/_anki/")) {
            return nativeFetch(input, init);
        }
        if (stopped) {
            return new Promise<Response>(() => undefined);
        }
        const method = decodeURIComponent(url.pathname.slice("/_anki/".length));
        let body = new Uint8Array();
        const initBody = init?.body;
        if (initBody instanceof Uint8Array) {
            body = initBody;
        } else if (initBody instanceof ArrayBuffer) {
            body = new Uint8Array(initBody);
        } else if (typeof initBody === "string") {
            body = new TextEncoder().encode(initBody);
        }
        const reply = await state.__stateMockRpc(method, toBase64(body));
        if (stopped) {
            return new Promise<Response>(() => undefined);
        }
        if (reply.status !== 200 || reply.bodyBase64 === undefined) {
            return new Response(reply.text ?? "", { status: reply.status });
        }
        const binary = atob(reply.bodyBase64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) {
            bytes[i] = binary.charCodeAt(i);
        }
        return new Response(bytes, {
            status: 200,
            headers: { "content-type": "application/binary" },
        });
    };
}

function disableAnimations(): void {
    const addStyle = () => {
        const style = document.createElement("style");
        style.textContent =
            "*,*::before,*::after{animation-duration:.001s!important;animation-delay:0s!important;transition-duration:.001s!important;transition-delay:0s!important}";
        document.head.append(style);
    };
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", addStyle);
    } else {
        addStyle();
    }
}

let activeRpc: MockRpc | undefined;
const loadedPages = new WeakSet<Page>();
const wrappedPages = new WeakSet<Page>();

const transitCongrats = new Map<string, () => RpcReply>([
    [
        "congratsInfo",
        () =>
            new CongratsInfoResponse({
                secsUntilNextLearn: 0,
                learnRemaining: 0,
                reviewRemaining: false,
                newRemaining: false,
                bridgeCommandsSupported: false,
                haveSchedBuried: false,
                haveUserBuried: false,
                isFilteredDeck: false,
                deckDescription: "",
            }),
    ],
]);

const transitPreferences = new Map<string, () => RpcReply>([
    ["getConfigJson", () => new Json({ json: new TextEncoder().encode("null") })],
]);

function wrapPageNavigation(page: Page, baseURL: string): void {
    if (wrappedPages.has(page)) {
        return;
    }
    wrappedPages.add(page);
    const nativeGoto = page.goto.bind(page);

    page.goto = async (url, options) => {
        const target = new URL(url, baseURL);
        const currentPath = await page
            .evaluate(() => location.pathname)
            .catch(() => "");
        const needsFullReload = !loadedPages.has(page)
            || target.origin !== new URL(baseURL).origin
            || target.pathname.startsWith("/editor")
            || currentPath.startsWith("/editor");

        if (needsFullReload) {
            const result = await nativeGoto(url, options);
            loadedPages.add(page);
            return result;
        }

        const rpc = activeRpc;
        const transit = target.pathname.startsWith("/congrats")
            ? "/preferences"
            : "/congrats";
        try {
            rpc?.beginTransit(
                transit === "/congrats" ? transitCongrats : transitPreferences,
            );
            await page.evaluate(
                async ({ transitPath, href }) => {
                    const w = window as unknown as Window & {
                        __stateResumeTimers?: () => void;
                        __stateGoto?: (url: string) => Promise<void>;
                    };
                    w.__stateResumeTimers?.();
                    if (!w.__stateGoto) {
                        const urls = performance
                            .getEntriesByType("resource")
                            .map((e) => (e as PerformanceResourceTiming).name)
                            .filter(
                                (n) =>
                                    n.includes("/_app/immutable/")
                                    && n.endsWith(".mjs"),
                            );
                        for (const moduleUrl of urls) {
                            try {
                                const mod = (await import(moduleUrl)) as Record<
                                    string,
                                    unknown
                                >;
                                if (
                                    Object.keys(mod).sort().join(",") === "a,g,i,s"
                                    && typeof mod.g === "function"
                                ) {
                                    w.__stateGoto = mod.g as (
                                        url: string,
                                    ) => Promise<void>;
                                    break;
                                }
                            } catch {
                                // not a SvelteKit runtime chunk
                            }
                        }
                    }
                    if (!w.__stateGoto) {
                        throw new Error("SvelteKit navigation module not found");
                    }
                    await w.__stateGoto(transitPath);
                    await w.__stateGoto(href);
                },
                {
                    transitPath: transit,
                    href: target.pathname + target.search + target.hash,
                },
            );
            rpc?.endTransit();
            return null;
        } catch {
            rpc?.endTransit();
            const result = await nativeGoto(url, options);
            loadedPages.add(page);
            return result;
        }
    };
}

export async function installClock(page: Page): Promise<void> {
    await page.clock.install();
}

interface StateSession {
    context: BrowserContext;
}

interface StateSessionHolder {
    session: StateSession;
}

async function createSession(browser: Browser, baseURL: string): Promise<StateSession> {
    const context = await browser.newContext({ baseURL });
    await context.exposeBinding(
        "__stateMockRpc",
        async (_source, method: string, bodyBase64: string) => {
            const rpc = activeRpc;
            if (!rpc) {
                return { status: 404, text: `No active mock for RPC ${method}` };
            }
            const body = new Uint8Array(Buffer.from(bodyBase64, "base64"));
            const reply = await rpc.handle(method, body);
            let result: { status: number; bodyBase64?: string; text?: string };
            if (reply instanceof Uint8Array) {
                result = { status: 200, bodyBase64: Buffer.from(reply).toString("base64") };
            } else if ("toBinary" in reply) {
                result = {
                    status: 200,
                    bodyBase64: Buffer.from(reply.toBinary()).toString("base64"),
                };
            } else {
                result = { status: reply.status, text: reply.text };
            }
            const logPath = process.env.STATE_RPC_LOG;
            if (logPath) {
                appendFileSync(
                    `${logPath}.${process.pid}.jsonl`,
                    JSON.stringify({ method, request: bodyBase64, ...result }) + "\n",
                );
            }
            return result;
        },
    );
    await context.addInitScript(mockFetchInit);
    await context.addInitScript(disableAnimations);
    return { context };
}

export const test = base.extend<{ rpc: MockRpc; stateSession: StateSessionHolder }>(
    {
        stateSession: async ({ browser }, use) => {
            const baseURL = test.info().project.use.baseURL as string;
            const holder: StateSessionHolder = {
                session: await createSession(browser, baseURL),
            };
            await use(holder);
            await holder.session.context.close();
        },
        page: async ({ stateSession }, use) => {
            // One context per test: clock installations and other browser state
            // cannot leak between tests.
            const page = await stateSession.session.context.newPage();
            const baseURL = test.info().project.use.baseURL as string;
            wrapPageNavigation(page, baseURL);
            await startStateCoverage(page);
            await use(page);
            await stopStateCoverage(page, test.info().titlePath.join(" > "));
            page.removeAllListeners("dialog");
            await page.close();
        },
        rpc: async ({ page }, use) => {
            const rpc = new MockRpc();
            rpc.reply("i18nResources", defaultI18n());
            activeRpc = rpc;
            await use(rpc);
            await page
                .evaluate(() =>
                    (
                        window as unknown as { __stateStopTimers?: () => void }
                    ).__stateStopTimers?.()
                )
                .catch(() => undefined);
            activeRpc = undefined;
            baseExpect(rpc.unexpected, "unhandled RPC calls").toEqual([]);
        },
    },
);

export const expect = Object.assign(
    ((...args: Parameters<typeof baseExpect>) => baseExpect(...args)) as typeof baseExpect,
    baseExpect,
    {
        poll: (
            fn: Parameters<typeof baseExpect.poll>[0],
            options?: Parameters<typeof baseExpect.poll>[1],
        ) => baseExpect.poll(
            fn,
            {
                intervals: [5, 10, 20, 50, 100, 250, 500],
                ...(options as Record<string, unknown>),
            } as Parameters<typeof baseExpect.poll>[1],
        ),
    },
);
