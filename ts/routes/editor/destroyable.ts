// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

export interface Destroyable {
    destroy(): void;
}

export function clearableArray<T>(): (T & Destroyable)[] {
    const list: (T & Destroyable)[] = [];

    return new Proxy(list, {
        get: function(target: (T & Destroyable)[], prop: string | symbol) {
            if (typeof prop !== "symbol" && !isNaN(Number(prop)) && !target[prop]) {
                const item = {} as T & Destroyable;
                const destroy = (): void => {
                    list.splice(list.indexOf(item), 1);
                };

                target[prop] = new Proxy(item, {
                    get: (target: T & Destroyable, prop: string | symbol) =>
                        prop === "destroy" ? destroy : target[prop],
                });
            }

            return target[prop];
        },
    });
}
