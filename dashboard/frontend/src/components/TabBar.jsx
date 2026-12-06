"use client";
import React, {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { SECTIONS } from "./navigation.js";
import { NavIcon, translateNavSection } from "./SiteNavigation.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { usePhoneTab } from "../hooks/usePhoneTab.js";
import { TAB_ROOTS, chooseTab, lastPage } from "../services/tab-memory.js";

/* The tabs, in the bar's order. */
const TABS = ["overview", "calendar", "competitions", "teams", "players"].map(
  (key) => SECTIONS.find((section) => section.key === key),
);
const PHONE = "(max-width: 640px)";
/* Scrolled down past MINI_AFTER by more than STEP, the bar shrinks; up by STEP, or near the top, it comes back. */
const MINI_AFTER = 140;
const EXPAND_BEFORE = 60;
const STEP = 8;
/* A press that moves further than this is a drag across the tabs. */
const DRAG_AFTER = 5;

const bare = (value = "") => value.replace(/\/+$/, "") || "/";
const reducedMotion = () =>
  typeof window !== "undefined" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Chromium draws an SVG filter behind an element: the bar's edges then bend what lies under them. */
function canRefract() {
  if (typeof navigator === "undefined" || !navigator.userAgentData?.brands)
    return false;
  if (navigator.deviceMemory && navigator.deviceMemory < 4) return false;
  return navigator.userAgentData.brands.some((brand) =>
    /Chromium/.test(brand.brand),
  );
}
/** The displacement map of a capsule W × H: pixels near the edge move outwards, more so the closer. */
function refractionMap(width, height) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  const image = context.createImageData(width, height);
  const radius = height / 2;
  const band = 16;
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      const cx = Math.min(Math.max(x + 0.5, radius), width - radius);
      const dx = x + 0.5 - cx;
      const dy = y + 0.5 - radius;
      const distance = Math.hypot(dx, dy);
      const inside = radius - distance;
      let ox = 0;
      let oy = 0;
      if (inside > 0 && inside < band && distance > 0) {
        const k = (1 - inside / band) ** 2;
        ox = (dx / distance) * k;
        oy = (dy / distance) * k;
      }
      const i = (y * width + x) * 4;
      image.data[i] = 128 + ox * 127;
      image.data[i + 1] = 128 + oy * 127;
      image.data[i + 2] = 128;
      image.data[i + 3] = 255;
    }
  }
  context.putImageData(image, 0, 0);
  return canvas.toDataURL();
}

/**
 * The phone's navigation (GH #422, validated on the prototype docs/maquettes/mobile-app-a-b.html): a
 * floating capsule of liquid glass with the five sections, each named. A lens lies under the current
 * tab, follows a finger dragged across the bar and sets the tab where it is lifted. Scrolling down
 * shrinks the bar to the current tab; scrolling up, a touch on it or another page brings it back.
 * Each tab reopens the page it was left on (tab-memory.js); the current tab opens its section's root,
 * or scrolls it to the top. Shown under 640px (app-shell.css); wider screens keep the header.
 */
export default function TabBar({ href }) {
  const { t, lang } = useI18n();
  const router = useRouter();
  const { active, root, path, visits, entryKey, watcher } = usePhoneTab();
  const bar = useRef(null);
  const lens = useRef(null);
  const map = useRef(null);
  const press = useRef(null);
  const swallow = useRef(false);
  const [mini, setMini] = useState(false);
  const [expanding, setExpanding] = useState(false);
  const [refract, setRefract] = useState(false);
  const [memory, setMemory] = useState({});

  const atRoot = (key) => root && bare(path) === bare(TAB_ROOTS[key]);
  const target = (key) => {
    const home = href(TAB_ROOTS[key]);
    return key === active ? home : memory[key] || home;
  };
  const isCurrentLocation = (destination) => {
    if (typeof window === "undefined" || !destination) return false;
    try {
      const next = new URL(destination, window.location.href);
      return (
        next.origin === window.location.origin &&
        bare(next.pathname) === bare(window.location.pathname) &&
        next.search === window.location.search
      );
    } catch {
      return false;
    }
  };
  const toTop = () =>
    window.scrollTo({ top: 0, behavior: reducedMotion() ? "auto" : "smooth" });

  // The pages each tab reopens, once this page is recorded.
  useEffect(() => {
    setMemory(
      Object.fromEntries(
        TABS.map((item) => [item.key, lastPage(lang, item.key)]),
      ),
    );
  }, [lang, visits]);

  const placeLens = useCallback((squish) => {
    const nav = bar.current;
    const glass = lens.current;
    const current = nav?.querySelector(".tabbar-item[aria-current='page']");
    if (!nav || !glass || !current || nav.classList.contains("is-mini")) return;
    glass.style.width = `${current.offsetWidth}px`;
    glass.style.transform = `translateX(${current.offsetLeft}px)`;
    if (squish && !reducedMotion()) {
      glass.classList.remove("is-squishing");
      void glass.offsetWidth;
      glass.classList.add("is-squishing");
    }
  }, []);

  // The lens follows the current tab.
  useLayoutEffect(() => placeLens(true), [active, placeLens]);

  // Another page: the bar whole again.
  useEffect(() => setMini(false), [path, visits]);

  // Back from its shrunken state, the bar shows its lens once it has its width again.
  const wasMini = useRef(false);
  useEffect(() => {
    if (mini) {
      wasMini.current = true;
      return undefined;
    }
    if (!wasMini.current) return undefined;
    wasMini.current = false;
    setExpanding(true);
    const nav = bar.current;
    let done = false;
    const onEnd = (event) =>
      event.target === nav && event.propertyName === "right" && settle();
    const settle = () => {
      if (done) return;
      done = true;
      nav?.removeEventListener("transitionend", onEnd);
      placeLens(false);
      requestAnimationFrame(() => setExpanding(false));
    };
    nav?.addEventListener("transitionend", onEnd);
    const timer = setTimeout(settle, reducedMotion() ? 0 : 520);
    return () => {
      clearTimeout(timer);
      nav?.removeEventListener("transitionend", onEnd);
    };
  }, [mini, placeLens]);

  // Scrolling down shrinks the bar, scrolling up brings it back.
  useEffect(() => {
    const phone = window.matchMedia(PHONE);
    let last = window.scrollY;
    const onScroll = () => {
      const y = window.scrollY;
      const dy = y - last;
      if (!phone.matches) {
        last = y;
        return;
      }
      if (y < EXPAND_BEFORE || dy < -STEP) {
        setMini(false);
        last = y;
      } else if (dy > STEP) {
        if (y > MINI_AFTER) setMini(true);
        last = y;
      }
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  // The lens and the refraction follow the bar's size.
  useEffect(() => {
    const nav = bar.current;
    if (!nav || typeof ResizeObserver === "undefined") return undefined;
    const refracting =
      canRefract() &&
      !window.matchMedia("(prefers-reduced-transparency: reduce)").matches;
    let frame = 0;
    let built = "";
    const update = () => {
      placeLens(false);
      if (
        !refracting ||
        nav.classList.contains("is-mini") ||
        !window.matchMedia(PHONE).matches
      )
        return;
      const width = Math.round(nav.offsetWidth);
      const height = Math.round(nav.offsetHeight);
      const size = `${width}x${height}`;
      if (width < 100 || size === built) return;
      built = size;
      const image = map.current;
      image.setAttribute("width", width);
      image.setAttribute("height", height);
      image.setAttribute("href", refractionMap(width, height));
      setRefract(true);
    };
    const watch = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    });
    watch.observe(nav);
    return () => {
      cancelAnimationFrame(frame);
      watch.disconnect();
    };
  }, [placeLens]);

  /* ---------- A finger on the bar ---------- */
  const tabAt = (x) => {
    const items = [...bar.current.querySelectorAll(".tabbar-item")];
    return items.reduce(
      (best, item) => {
        const box = item.getBoundingClientRect();
        const distance = Math.abs(x - (box.left + box.width / 2));
        return distance < best.distance ? { item, distance } : best;
      },
      { item: items[0], distance: Infinity },
    ).item;
  };
  const followLens = (x) => {
    const nav = bar.current;
    const glass = lens.current;
    const under = tabAt(x);
    const width = under.offsetWidth;
    const left = Math.min(
      nav.clientWidth - 4 - width,
      Math.max(4, x - nav.getBoundingClientRect().left - width / 2),
    );
    glass.style.width = `${width}px`;
    glass.style.transform = `translateX(${left}px)`;
    nav
      .querySelectorAll(".tabbar-item")
      .forEach((item) => item.classList.toggle("is-under", item === under));
  };
  const release = () => {
    lens.current?.classList.remove("is-lifted", "is-dragging");
    bar.current
      ?.querySelectorAll(".is-under")
      .forEach((item) => item.classList.remove("is-under"));
  };
  const swallowClick = () => {
    swallow.current = true;
    setTimeout(() => {
      swallow.current = false;
    }, 80);
  };

  const onPointerDown = (event) => {
    if (event.button > 0 || !window.matchMedia(PHONE).matches) return;
    if (mini) {
      press.current = { mini: true };
      return;
    }
    press.current = { x: event.clientX, id: event.pointerId, moved: false };
    lens.current?.classList.add("is-lifted");
    followLens(event.clientX);
  };
  const onPointerMove = (event) => {
    const state = press.current;
    if (!state || state.mini) return;
    if (!state.moved && Math.abs(event.clientX - state.x) > DRAG_AFTER) {
      state.moved = true;
      lens.current?.classList.add("is-dragging");
      try {
        bar.current.setPointerCapture(state.id);
      } catch {
        // The pointer is already gone.
      }
    }
    if (state.moved) followLens(event.clientX);
  };
  const onPointerUp = (event) => {
    const state = press.current;
    press.current = null;
    if (!state) return;
    release();
    if (state.mini) {
      swallowClick();
      setMini(false);
      return;
    }
    if (!state.moved) {
      // A tap: the link's own click opens the page; the lens settles back meanwhile.
      placeLens(false);
      return;
    }
    swallowClick();
    const key = tabAt(event.clientX)?.dataset.tab;
    if (!key) return placeLens(false);
    if (key === active && atRoot(key)) {
      placeLens(true);
      toTop();
      return;
    }
    const destination = target(key);
    if (isCurrentLocation(destination)) {
      chooseTab(lang, key, entryKey);
      placeLens(true);
      return;
    }
    chooseTab(lang, key);
    router.push(destination);
    placeLens(false);
  };
  const onPointerCancel = () => {
    press.current = null;
    release();
    placeLens(false);
  };

  return (
    <nav
      ref={bar}
      className={`tabbar${mini ? " is-mini" : ""}${expanding ? " is-expanding" : ""}${refract ? " is-refracting" : ""}`}
      aria-label={t("nav.mainNavAria")}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerCancel}
      onFocus={() => {
        // Keyboard users tabbing into the minimised bar expand it immediately (PR #435 Codex P2).
        if (mini && !press.current) setMini(false);
      }}
      onClickCapture={(event) => {
        // After a drag, or on the shrunken bar (which only opens), the tab's own click does nothing.
        if (!swallow.current && !mini) return;
        swallow.current = false;
        event.preventDefault();
        event.stopPropagation();
        if (mini) setMini(false);
      }}
    >
      {watcher}
      <span ref={lens} className="tabbar-lens" aria-hidden="true" />
      {TABS.map((item) => {
        const current = item.key === active;
        return (
          <Link
            key={item.key}
            prefetch={false}
            className="tabbar-item"
            data-tab={item.key}
            aria-current={current ? "page" : undefined}
            aria-hidden={mini && !current ? "true" : undefined}
            tabIndex={mini && !current ? -1 : undefined}
            href={target(item.key)}
            // A finger or a mouse dragged across the bar moves the lens, never the link itself.
            draggable={false}
            onClick={(event) => {
              if (
                event.defaultPrevented ||
                event.button !== 0 ||
                event.metaKey ||
                event.ctrlKey ||
                event.shiftKey ||
                event.altKey
              )
                return;
              // The current tab, already at its root: back to the top of the page.
              if (current && atRoot(item.key)) {
                event.preventDefault();
                toTop();
                return;
              }
              const destination = target(item.key);
              if (isCurrentLocation(destination)) {
                event.preventDefault();
                chooseTab(lang, item.key, entryKey);
                return;
              }
              chooseTab(lang, item.key);
            }}
          >
            <NavIcon name={item.icon} size={22} />
            <span className="tabbar-label">
              {item.key === "overview"
                ? t("nav.homeShort")
                : item.key === "calendar"
                  ? t("nav.matches")
                  : translateNavSection(item, t)}
            </span>
          </Link>
        );
      })}
      <svg
        className="tabbar-filters"
        width="0"
        height="0"
        aria-hidden="true"
        focusable="false"
      >
        <filter
          id="tabbar-refract"
          x="0"
          y="0"
          width="100%"
          height="100%"
          colorInterpolationFilters="sRGB"
        >
          <feImage
            ref={map}
            x="0"
            y="0"
            width="1"
            height="1"
            preserveAspectRatio="none"
            result="map"
          />
          <feDisplacementMap
            in="SourceGraphic"
            in2="map"
            scale="36"
            xChannelSelector="R"
            yChannelSelector="G"
          />
        </filter>
      </svg>
    </nav>
  );
}
