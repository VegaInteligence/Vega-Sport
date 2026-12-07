"use client";
import { useEffect } from "react";
import {
  SECONDARY_NAV_GAP,
  createSecondaryNavState,
  stepSecondaryNavState,
} from "../services/secondary-nav.js";

const DESKTOP = "(min-width: 641px)";

function findVisibleSecondaryNav(main) {
  if (!main) return null;
  const nodes = main.querySelectorAll("[data-secondary-nav]");
  for (const node of nodes) {
    if (node.hasAttribute("hidden")) continue;
    const style = getComputedStyle(node);
    if (style.display === "none" || style.visibility === "hidden") continue;
    const rect = node.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) return node;
  }
  return null;
}

function measureAnchorDocY(node, unstuckFloor) {
  const scrollY = Math.max(0, window.scrollY || 0);
  const rect = node.getBoundingClientRect();
  // When genuinely unstuck in document flow (strictly below the below-header sticky slot),
  // the live viewport top already equals the natural position.
  if (rect.top > unstuckFloor) return rect.top + scrollY;
  // When stuck or mid-transition, briefly read static flow top synchronously before paint.
  const prevPos = node.style.position;
  node.style.position = "static";
  const staticTop = node.getBoundingClientRect().top + scrollY;
  node.style.position = prevPos;
  return staticTop;
}

function resolvePrevAnchorSibling(node) {
  if (!node) return null;
  if (node.previousElementSibling) return node.previousElementSibling;
  const parent = node.parentElement;
  if (parent && getComputedStyle(parent).display === "contents") {
    return parent.previousElementSibling;
  }
  return parent?.previousElementSibling || null;
}

/**
 * Coordinates the sticky primary header (.topbar) with any page-level [data-secondary-nav]
 * on screens >= 641 px. Updates documentElement dataset flags:
 * - data-subnav-active: page has a visible secondary navbar
 * - data-subnav-stuck: secondary navbar is currently docked while scrolled
 * - data-subnav-takeover: primary header retracted; secondary navbar occupies the top slot
 */
export function useSecondaryNavTakeover(headerRef, routeKey) {
  useEffect(() => {
    if (typeof window === "undefined") return undefined;
    const root = document.documentElement;
    const desktopQuery = window.matchMedia(DESKTOP);
    let state = createSecondaryNavState();
    let activeEl = null;
    let anchorDocY = Infinity;
    let frame = 0;
    let mainObserver = null;
    let headerObserver = null;
    let siblingResizeObserver = null;
    let observedSibling = null;
    let observedSiblingHeight = null;

    const applyDom = (next, el) => {
      if (next.active) root.dataset.subnavActive = "true";
      else delete root.dataset.subnavActive;
      if (next.stuck) root.dataset.subnavStuck = "true";
      else delete root.dataset.subnavStuck;
      if (next.takeover) root.dataset.subnavTakeover = "true";
      else delete root.dataset.subnavTakeover;

      if (activeEl && activeEl !== el) delete activeEl.dataset.stuck;
      if (el) {
        if (next.stuck) el.dataset.stuck = "true";
        else delete el.dataset.stuck;
      }
    };

    const isTopbarBusy = () => {
      const top = headerRef.current;
      if (!top) return false;
      return Boolean(
        top.classList.contains("is-searching") ||
        top.matches(":focus-within") ||
        top.querySelector(".nav-panel.is-open, .account-menu"),
      );
    };

    const readHeaderHeight = () => {
      const h = headerRef.current?.getBoundingClientRect().height;
      return h && h > 0 ? Math.round(h) : 56;
    };

    const watchSibling = (el) => {
      const sibling = resolvePrevAnchorSibling(el);
      if (sibling === observedSibling) return;
      siblingResizeObserver?.disconnect();
      observedSibling = sibling;
      observedSiblingHeight = sibling
        ? Math.round(sibling.getBoundingClientRect().height)
        : null;
      if (sibling && typeof ResizeObserver !== "undefined") {
        siblingResizeObserver = new ResizeObserver((entries) => {
          const entry = entries[entries.length - 1];
          const nextHeight = entry
            ? Math.round(
                entry.borderBoxSize?.[0]?.blockSize ?? entry.contentRect.height,
              )
            : Math.round(sibling.getBoundingClientRect().height);
          if (
            observedSiblingHeight !== null &&
            Math.abs(nextHeight - observedSiblingHeight) < 1
          ) {
            return;
          }
          observedSiblingHeight = nextHeight;
          remeasureAnchor = true;
          schedule();
        });
        siblingResizeObserver.observe(sibling);
      }
    };

    let remeasureAnchor = true;

    const evaluate = () => {
      frame = 0;
      const desktop = desktopQuery.matches;
      const main = document.getElementById("main");
      const found = desktop ? findVisibleSecondaryNav(main) : null;
      const headerHeight = readHeaderHeight();
      // Always compare against the unstuck floor (below header + gap) so a mid-transition
      // top value between 64 px and 8 px is never mistaken for an unstuck in-flow position.
      const unstuckFloor = headerHeight + SECONDARY_NAV_GAP + 2;

      if (found !== activeEl) {
        if (activeEl) delete activeEl.dataset.stuck;
        activeEl = found;
        watchSibling(found);
        remeasureAnchor = true;
        if (!found) {
          anchorDocY = Infinity;
        }
      }

      const scrollY = Math.max(0, window.scrollY || 0);
      const maxScroll = Math.max(
        0,
        (document.documentElement.scrollHeight || 0) -
          (window.innerHeight || 0),
      );

      if (activeEl) {
        if (remeasureAnchor || !Number.isFinite(anchorDocY)) {
          anchorDocY = measureAnchorDocY(activeEl, unstuckFloor);
          remeasureAnchor = false;
        } else if (!state.stuck && !state.takeover) {
          // Keep anchor fresh passively only while genuinely unstuck in document flow.
          const liveTop = activeEl.getBoundingClientRect().top;
          if (liveTop > unstuckFloor) {
            anchorDocY = liveTop + scrollY;
          }
        }
      }

      const naturalTop = activeEl ? anchorDocY - scrollY : Infinity;
      const next = stepSecondaryNavState(state, {
        desktop,
        hasNav: Boolean(activeEl),
        scrollY,
        maxScroll,
        naturalTop,
        headerHeight,
        topbarBusy: isTopbarBusy(),
      });
      state = next;
      applyDom(next, activeEl);
    };

    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(evaluate);
    };

    const onResize = () => {
      remeasureAnchor = true;
      schedule();
    };

    const onHeaderFocusIn = () => schedule();
    const onHeaderFocusOut = () => requestAnimationFrame(schedule);

    const syncMainObserver = () => {
      const main = document.getElementById("main");
      if (
        desktopQuery.matches &&
        main &&
        typeof MutationObserver !== "undefined"
      ) {
        if (!mainObserver) {
          mainObserver = new MutationObserver(schedule);
          mainObserver.observe(main, {
            childList: true,
            subtree: true,
            attributes: true,
            attributeFilter: ["data-secondary-nav", "hidden"],
          });
        }
      } else if (mainObserver) {
        mainObserver.disconnect();
        mainObserver = null;
      }
    };

    const top = headerRef.current;
    if (top && typeof MutationObserver !== "undefined") {
      headerObserver = new MutationObserver(schedule);
      headerObserver.observe(top, {
        subtree: true,
        attributes: true,
        attributeFilter: ["class"],
        childList: true,
      });
    }

    const onDesktopChange = () => {
      syncMainObserver();
      remeasureAnchor = true;
      schedule();
    };

    syncMainObserver();
    evaluate();

    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", onResize);
    desktopQuery.addEventListener("change", onDesktopChange);
    top?.addEventListener("focusin", onHeaderFocusIn);
    top?.addEventListener("focusout", onHeaderFocusOut);

    return () => {
      cancelAnimationFrame(frame);
      mainObserver?.disconnect();
      headerObserver?.disconnect();
      siblingResizeObserver?.disconnect();
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", onResize);
      desktopQuery.removeEventListener("change", onDesktopChange);
      top?.removeEventListener("focusin", onHeaderFocusIn);
      top?.removeEventListener("focusout", onHeaderFocusOut);
      if (activeEl) delete activeEl.dataset.stuck;
      delete root.dataset.subnavActive;
      delete root.dataset.subnavStuck;
      delete root.dataset.subnavTakeover;
    };
  }, [headerRef, routeKey]);
}
