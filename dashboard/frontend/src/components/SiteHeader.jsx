import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal, flushSync } from "react-dom";
import Link from "next/link";
import AccountEntry from "./AccountEntry.jsx";
import Icon from "./Icon.jsx";
import StatarenaLogo from "./StatarenaLogo.jsx";
import GlobalSearch from "./GlobalSearch.jsx";
import { TopBarSlot } from "./TopBarActions.jsx";
import { HeaderMenus, translateNavSection } from "./SiteNavigation.jsx";
import { SECTIONS } from "./navigation.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { usePhoneTab } from "../hooks/usePhoneTab.js";
import { useSecondaryNavTakeover } from "../hooks/useSecondaryNavTakeover.js";
import { TAB_ROOTS } from "../services/tab-memory.js";
import {
  goBack,
  pageIdentity,
  previousPage,
} from "../services/back-navigation.js";

const PHONE = "(max-width: 640px)";
/* The distinct pages of the site this document has shown, in order (for browsers without the Navigation API).
 * Keyed by pageIdentity (path + item params id/m/cdm), so history.replaceState tab/filter updates on the same
 * page never fabricate a back-history entry (PR #435 Codex P2). */
const trail = [];
let trailIndex = -1;
function stepTrail({ url, entryKey, traversed }) {
  if (!url) return;
  const page = pageIdentity(url);
  if (traversed) {
    if (entryKey) {
      const idx = trail.findIndex((entry) => entry.key === entryKey);
      if (idx >= 0) {
        trailIndex = idx;
        return;
      }
    }
    if (trailIndex > 0 && trail[trailIndex - 1].page === page) {
      trailIndex -= 1;
      return;
    }
    if (trailIndex + 1 < trail.length && trail[trailIndex + 1].page === page) {
      trailIndex += 1;
      return;
    }
  }
  const current = trail[trailIndex];
  if (
    current &&
    current.page === page &&
    (!entryKey || !current.key || current.key === entryKey)
  ) {
    if (entryKey && !current.key) current.key = entryKey;
    return;
  }
  trail.length = trailIndex + 1;
  trail.push({ key: entryKey || "", page });
  trailIndex = trail.length - 1;
}
/* Page names as back-navigation.js keeps them (the French titles of shared/pages.json). */
const TITLE_KEYS = {
  "Vue d’ensemble": "nav.home",
  Compétitions: "nav.competitions",
  Archives: "nav.archives",
  Clubs: "nav.clubs",
  Nations: "nav.nations",
  Joueurs: "nav.players",
  "Power Ranking": "nav.powerRanking",
  Calendrier: "nav.calendar",
  "Classement Ballon d’Or": "nav.playerRanking",
};

/**
 * The phone's back button (GH #422): a round of glass at the top bar's left on a page that is not a
 * tab's root. It goes back in this tab's history when the page before is the site's; otherwise it
 * opens the tab's root. Named after where it leads.
 */
function TopBarBack({ fallback, fallbackLabel, path }) {
  const { t } = useI18n();
  const [previous, setPrevious] = useState(null);
  useEffect(() => {
    let timer;
    const update = () => setPrevious(previousPage());
    // The router writes history from an insertion effect: read it once that commit is over.
    timer = setTimeout(update, 0);
    const navigation = window.navigation;
    const later = () => {
      clearTimeout(timer);
      timer = setTimeout(update, 0);
    };
    navigation?.addEventListener?.("currententrychange", later);
    return () => {
      clearTimeout(timer);
      navigation?.removeEventListener?.("currententrychange", later);
    };
  }, [path]);
  const label = previous?.label
    ? TITLE_KEYS[previous.label]
      ? t(TITLE_KEYS[previous.label])
      : previous.label
    : fallbackLabel;
  return (
    <Link
      prefetch={false}
      className="topbar-back"
      href={fallback}
      aria-label={t("nav.backTo", { label })}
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
        if (previous) {
          event.preventDefault();
          goBack(previous.steps);
        } else if (!window.navigation && trailIndex > 0) {
          event.preventDefault();
          window.history.back();
        }
      }}
    >
      <Icon name="left" />
    </Link>
  );
}

/**
 * The phone's search (GH #422): a round button of the top bar (it was the tab bar's); the search opens
 * as a bar floating over the page, which a touch beside it closes.
 */
function PhoneSearch() {
  const { t } = useI18n();
  const [searching, setSearching] = useState(false);
  const trigger = useRef(null);
  const close = (reason) => {
    setSearching(false);
    if (reason === "keyboard") trigger.current?.focus();
  };
  useEffect(() => {
    if (!searching) return undefined;
    // The page behind the sheet does not scroll.
    const root = document.documentElement,
      before = root.style.overflow;
    root.style.overflow = "hidden";
    // The sheet only exists on a phone-wide screen (a phone turned sideways closes it).
    const wide = window.matchMedia("(min-width: 641px)"),
      onWide = () => wide.matches && setSearching(false);
    wide.addEventListener("change", onWide);
    return () => {
      root.style.overflow = before;
      wide.removeEventListener("change", onWide);
    };
  }, [searching]);
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="topbar-search"
        aria-label={t("nav.searchAria")}
        aria-haspopup="dialog"
        aria-expanded={searching}
        // Rendered within the tap, so the field's focus opens the keyboard.
        onClick={() => flushSync(() => setSearching(true))}
      >
        <Icon name="search" />
      </button>
      {/* On the page's top layer (body): above the tab bar, outside the header's own stacking. */}
      {searching &&
        createPortal(
          <div
            className="search-sheet"
            role="dialog"
            aria-modal="true"
            aria-label={t("nav.search")}
            onPointerDown={(event) => {
              if (event.target === event.currentTarget) close();
            }}
          >
            <GlobalSearch
              sheet
              onClose={close}
              placeholder={t("nav.searchPlaceholder")}
              ariaLabel={t("nav.searchAria")}
            />
          </div>,
          document.body,
        )}
    </>
  );
}

/** Whether the page has scrolled, and the page's heading once it lies under the bar (the bar shows it). */
function useCondensed(header, path) {
  const [state, setState] = useState({ scrolled: false, title: "" });
  useEffect(() => {
    const phone = window.matchMedia(PHONE);
    let frame = 0;
    const measure = () => {
      frame = 0;
      if (!phone.matches) {
        setState((current) =>
          current.scrolled || current.title
            ? { scrolled: false, title: "" }
            : current,
        );
        return;
      }
      const heading = document.querySelector("#main h1");
      const anchorSelector = heading?.dataset.phoneAnchor;
      const anchor =
        (anchorSelector && document.querySelector(anchorSelector)) || heading;
      const bottom = header.current?.getBoundingClientRect().bottom || 0;
      const under =
        Boolean(anchor) && anchor.getBoundingClientRect().bottom <= bottom;
      // A page may name itself differently on a phone (data-phone-title: the calendar is « Matchs » there).
      const title = under
        ? (heading.dataset.phoneTitle || heading.textContent)
            .replace(/\s+/g, " ")
            .trim()
        : "";
      const scrolled = window.scrollY > 4;
      setState((current) =>
        current.scrolled === scrolled && current.title === title
          ? current
          : { scrolled, title },
      );
    };
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(measure);
    };
    const main = document.getElementById("main");
    let watch = null;
    const syncObserver = () => {
      if (phone.matches && main && typeof MutationObserver !== "undefined") {
        if (!watch) {
          watch = new MutationObserver(schedule);
          watch.observe(main, {
            subtree: true,
            attributes: true,
            attributeFilter: ["data-phone-title", "data-phone-anchor"],
          });
        }
      } else if (watch) {
        watch.disconnect();
        watch = null;
      }
    };
    const onPhoneChange = () => {
      syncObserver();
      schedule();
    };
    measure();
    syncObserver();
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    phone.addEventListener("change", onPhoneChange);
    return () => {
      cancelAnimationFrame(frame);
      watch?.disconnect();
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      phone.removeEventListener("change", onPhoneChange);
    };
  }, [header, path]);
  return state;
}
/** The search opened beside the track (§ 76.1): the field takes 380 px from its icon leftwards; where that would
 *  cover the track, the track slides left (down to 16 px after the logo), then the field narrows (to 220 px), then
 *  the track shows its sections' symbols alone. Nothing is hidden. Returns the header's class and style. */
const FIELD = 380,
  FIELD_MIN = 220,
  GAP = 12;
function useSearchRoom(header) {
  const [room, setRoom] = useState(null);
  const compact = Boolean(room?.compact);
  const measure = useRef(() => {});
  measure.current = () => {
    const top = header.current;
    const search = top?.querySelector(".global-search"),
      nav = top?.querySelector(".main-nav"),
      brand = top?.querySelector(".brand");
    if (!search || !nav || !brand) return;
    const engaged =
      search.classList.contains("is-engaged") ||
      search.contains(document.activeElement);
    if (!engaged || !window.matchMedia("(min-width: 641px)").matches) {
      setRoom((current) => (current ? null : current));
      return;
    }
    // The track's own place, without its slide (read while it moves: the box and the transform of the same moment).
    const box = nav.getBoundingClientRect();
    const moved = new DOMMatrixReadOnly(
      getComputedStyle(nav).transform === "none"
        ? undefined
        : getComputedStyle(nav).transform,
    ).m41;
    const left = box.left - moved,
      right = box.right - moved;
    const end = search.getBoundingClientRect().right;
    const most = Math.max(0, left - (brand.getBoundingClientRect().right + 16));
    const need = right + GAP + FIELD - end;
    let next;
    if (need <= most)
      next = { shift: Math.max(0, need), width: FIELD, compact };
    else {
      const width = Math.round(end - (right - most) - GAP);
      if (width < FIELD_MIN && !compact)
        next = { shift: 0, width: FIELD, compact: true };
      else
        next = {
          shift: most,
          width: Math.max(
            width,
            Math.min(
              FIELD_MIN,
              end - (brand.getBoundingClientRect().right + 16),
            ),
          ),
          compact,
        };
    }
    setRoom((current) =>
      current &&
      current.shift === next.shift &&
      current.width === next.width &&
      current.compact === next.compact
        ? current
        : next,
    );
  };
  useEffect(() => {
    const search = header.current?.querySelector(".global-search");
    if (!search) return undefined;
    const run = () => measure.current();
    const later = () => requestAnimationFrame(run);
    const watch = new MutationObserver(run);
    watch.observe(search, { attributes: true, attributeFilter: ["class"] });
    search.addEventListener("focusin", run);
    search.addEventListener("focusout", later);
    window.addEventListener("resize", run);
    return () => {
      watch.disconnect();
      search.removeEventListener("focusin", run);
      search.removeEventListener("focusout", later);
      window.removeEventListener("resize", run);
    };
  }, [header]);
  // The symbols alone make the track narrower: measured again once drawn.
  useLayoutEffect(() => measure.current(), [compact]);
  return {
    className: `topbar${room ? " is-searching" : ""}${compact ? " is-track-compact" : ""}`,
    style: room
      ? {
          "--track-shift": `${-room.shift}px`,
          "--search-open": `${room.width}px`,
        }
      : undefined,
  };
}

/* The pages are grouped under menus by use (VI-41, SiteNavigation). */
export default function SiteHeader({ path, href }) {
  const { t } = useI18n();
  const header = useRef(null);
  const room = useSearchRoom(header);
  const phone = usePhoneTab();
  const condensed = useCondensed(header, `${phone.path}|${phone.visits}`);
  useSecondaryNavTakeover(
    header,
    `${path}|${pageIdentity(phone.visitUrl || phone.path || path)}`,
  );
  useEffect(() => {
    stepTrail({
      url: phone.visitUrl,
      entryKey: phone.entryKey,
      traversed: phone.traversed,
    });
  }, [phone.visits, phone.visitUrl, phone.entryKey, phone.traversed]);
  const tabSection = SECTIONS.find((section) => section.key === phone.active);
  const className = [
    room.className,
    phone.root ? "is-tab-root" : "is-detail",
    condensed.scrolled ? "is-scrolled" : "",
    condensed.title ? "is-condensed" : "",
  ]
    .filter(Boolean)
    .join(" ");

  function spinBrand(event) {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    const mark = event.currentTarget.querySelector(".brand-mark");
    if (
      !mark?.animate ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    )
      return;
    mark.animate(
      [{ transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }],
      { duration: 360, easing: "cubic-bezier(.24,.06,.35,1)" },
    );
  }

  return (
    <header className={className} style={room.style} ref={header}>
      {phone.watcher}
      {!phone.root && (
        <TopBarBack
          path={`${phone.path}|${phone.visits}`}
          fallback={href(TAB_ROOTS[phone.active] || "/")}
          fallbackLabel={
            phone.active === "overview"
              ? t("nav.homeShort")
              : phone.active === "calendar"
                ? t("nav.matches")
                : tabSection
                  ? translateNavSection(tabSection, t)
                  : t("nav.homeShort")
          }
        />
      )}
      <span className="topbar-title" aria-hidden="true">
        {condensed.title}
      </span>
      <Link
        prefetch={false}
        className="brand"
        aria-label={t("nav.brandAria")}
        href={href("/")}
        onClick={spinBrand}
      >
        {/* The asterisk alone, at every width (the wordmark is the footer's). */}
        <StatarenaLogo
          layout="symbol"
          className="brand-mark"
          width={25}
          height={28}
        />
      </Link>
      <HeaderMenus path={path} href={href} />
      <div className="topbar-actions">
        {/* A detail page's actions on a phone (TopBarActions.jsx); empty elsewhere. */}
        <TopBarSlot />
        <GlobalSearch
          placeholder={t("nav.searchPlaceholder")}
          ariaLabel={t("nav.searchAria")}
        />
        {/* The phone's search and account share one capsule of glass (app-shell.css). */}
        <PhoneSearch />
        <AccountEntry />
      </div>
    </header>
  );
}
