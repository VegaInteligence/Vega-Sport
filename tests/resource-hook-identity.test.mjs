import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { createResourceCache } from "../dashboard/frontend/src/services/resource-cache.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), ".."),
  requireLocal = createRequire(path.join(root, "dashboard/package.json")),
  babel = requireLocal("next/dist/compiled/babel/core"),
  commonjs = requireLocal(
    "next/dist/compiled/babel/plugin-transform-modules-commonjs",
  ),
  flush = () => new Promise((resolve) => setImmediate(resolve));

// Render and commit are separate so the tests can reproduce a route change
// before a queued loader runs, including a render that never commits.
async function withResourceHook(run, bootstrap = null) {
  const previousWindow = globalThis.window,
    previousDocument = globalThis.document,
    slots = [];
  let cursor = 0,
    pending = [],
    cache;
  const equal = (left, right) =>
    left?.length === right?.length &&
    left.every((value, index) => Object.is(value, right[index]));
  globalThis.window = {
    addEventListener() {},
    removeEventListener() {},
  };
  globalThis.document = {
    visibilityState: "visible",
    addEventListener() {},
    removeEventListener() {},
  };
  try {
    const filename = path.join(
        root,
        "dashboard/frontend/src/services/resources.js",
      ),
      code = babel.transformSync(await fs.readFile(filename, "utf8"), {
        plugins: [commonjs],
        babelrc: false,
        configFile: false,
        filename,
      }).code,
      mod = { exports: {} },
      stubs = {
        react: {
          useState(initial) {
            const index = cursor++,
              slot = (slots[index] ||= { value: initial });
            return [slot.value, (value) => (slot.value = value)];
          },
          useRef(initial) {
            const index = cursor++;
            return (slots[index] ||= { current: initial });
          },
          useEffect(effect, deps) {
            const index = cursor++;
            if (!equal(slots[index]?.deps, deps))
              pending.push({ index, effect, deps });
          },
          useCallback(callback, deps) {
            const index = cursor++;
            if (equal(slots[index]?.deps, deps)) return slots[index].callback;
            pending.push({ index, callback, deps });
            return callback;
          },
          useMemo(factory, deps) {
            const index = cursor++;
            if (equal(slots[index]?.deps, deps)) return slots[index].value;
            const value = factory();
            pending.push({ index, value, deps });
            return value;
          },
          useSyncExternalStore(subscribe, getSnapshot) {
            const index = cursor++;
            if (!equal(slots[index]?.deps, [subscribe]))
              pending.push({
                index,
                deps: [subscribe],
                effect: () => subscribe(() => {}),
              });
            // Identity tests explicitly render and commit. Actual React store
            // consistency checks/render counts live in the ReactDOM suite.
            return getSnapshot();
          },
        },
        "../data-url.js": { apiUrl: (url) => url },
        "./public-api-fetch.js":
          await import("../dashboard/frontend/src/services/public-api-fetch.js"),
        "./resource-bootstrap.js": { useResourceBootstrap: () => bootstrap },
        "./media-registry.js": { acceptMediaPayload: () => {} },
        "./acceptance-bridge.js":
          await import("../dashboard/frontend/src/services/acceptance-bridge.js"),
        "./resource-cache.js": {
          createResourceCache: (options) =>
            (cache = createResourceCache(options)),
        },
        "./bootstrap-manifest.js":
          await import("../dashboard/frontend/src/services/bootstrap-manifest.js"),
      };
    vm.runInThisContext("(function(require,module,exports){" + code + "\n})", {
      filename,
    })(
      (name) => {
        if (!(name in stubs)) throw new Error("Unexpected import " + name);
        return stubs[name];
      },
      mod,
      mod.exports,
    );
    await run({
      cache,
      render(key, loader) {
        cursor = 0;
        pending = [];
        return mod.exports.useResource(key, loader);
      },
      commit() {
        for (const change of pending) slots[change.index]?.cleanup?.();
        for (const change of pending) {
          slots[change.index] = {
            ...change,
            cleanup: change.effect?.(),
          };
        }
        pending = [];
      },
    });
  } finally {
    for (const slot of slots) slot?.cleanup?.();
    await flush();
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  }
}

test("a route change cannot store its response under the previous shared key", async () => {
  await withResourceHook(async ({ cache, render, commit }) => {
    const requested = [],
      loader = (key) => () => {
        requested.push(key);
        return key;
      };
    render("A", loader("A"));
    commit();
    // Another mounted consumer still needs A while this component moves to B.
    const unsubscribeOther = cache.subscribe("A", () => {});
    render("B", loader("B"));
    commit();
    await flush();
    assert.deepEqual(requested, ["A", "B"]);
    assert.equal(cache.peek("A").value, "A");
    assert.equal(cache.peek("B").value, "B");
    unsubscribeOther();
  });
});

test("uncommitted renders cannot replace a committed key's refresh loader", async () => {
  await withResourceHook(async ({ cache, render, commit }) => {
    const first = render("A", () => "A1");
    commit();
    await flush();
    const latest = render("A", () => "A2");
    commit();
    assert.equal(latest.revalidate, first.revalidate);
    render("B", () => "B"); // This speculative route never commits.
    await first.revalidate();
    assert.equal(cache.peek("A").value, "A2");
    assert.equal(cache.peek("B"), undefined);
  });
});

test("a retained callback keeps its key after a different route commits", async () => {
  await withResourceHook(async ({ cache, render, commit }) => {
    const previous = render("A", () => "A");
    commit();
    await flush();
    const unsubscribeOther = cache.subscribe("A", () => {});
    render("B", () => "B");
    commit();
    await previous.revalidate();
    await flush();
    assert.equal(cache.peek("A").value, "A");
    assert.equal(cache.peek("B").value, "B");
    unsubscribeOther();
  });
});

test("request bootstrap renders without mutating cache until commit", async () => {
  const bootstrap = {
    createdAt: Date.now(),
    resources: { home: { marker: "SSR" } },
  };
  await withResourceHook(async ({ cache, render, commit }) => {
    let calls = 0;
    const result = render("home", () => {
      calls++;
      return { marker: "network" };
    });
    assert.deepEqual(result.value, { marker: "SSR" });
    assert.equal(cache.peek("home"), undefined);
    commit();
    await flush();
    assert.deepEqual(cache.peek("home").value, { marker: "SSR" });
    assert.equal(calls, 0);
  }, bootstrap);
});

test("a cached route's older bootstrap cannot replace a newer publication already in memory", async () => {
  const createdAt = Date.now() - 120000;
  const bootstrap = {
    createdAt,
    resources: {
      manifest: { publicationVersion: "42" },
      "compact:home:generation=42": { marker: "old home" },
    },
  };
  await withResourceHook(async ({ cache, render, commit }) => {
    let loads = 0;
    cache.seed(
      "manifest",
      { publicationVersion: "43" },
      { updatedAt: createdAt + 60000 },
    );
    cache.seed(
      "compact:home:generation=43",
      { marker: "new home" },
      { updatedAt: createdAt + 60000 },
    );
    const loader = () => {
      loads++;
      throw new Error("Unexpected warm read");
    };
    assert.equal(render("manifest", loader).value.publicationVersion, "43");
    commit();
    await flush();
    assert.equal(cache.peek("manifest").value.publicationVersion, "43");
    assert.equal(
      render("compact:home:generation=43", loader).value.marker,
      "new home",
    );
    commit();
    await flush();
    assert.equal(loads, 0);
    assert.equal(cache.peek("compact:home:generation=42"), undefined);
  }, bootstrap);
});
