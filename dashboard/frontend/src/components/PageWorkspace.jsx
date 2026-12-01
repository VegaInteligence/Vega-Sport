"use client";
import React, { useEffect, useRef } from "react";
import { useResourceBootstrap } from "../services/resource-bootstrap.js";
import { isMeasurementGranted, measureContentReadyMs } from "../services/consent.js";

let initialNavigationRecorded = false;

/**
 * Progressive-reveal workspace (#340 / VI-187): renders data immediately without locking
 * `<main inert>` behind image-decode or MutationObserver gates while existing `<Media>`
 * components fill in their shells smoothly.
 */
export default function PageWorkspace({ className = "", loader, children }) {
  const main = useRef(null);
  const marked = useRef(false);
  const isInitialRef = useRef(!initialNavigationRecorded);
  const mountedAtRef = useRef(
    typeof performance !== "undefined" ? performance.now() : 0,
  );
  const bootstrap = useResourceBootstrap();
  const serverHome = Boolean(
    bootstrap?.homeReady && className.includes("home-page"),
  );
  const serverEntity = Boolean(
    bootstrap?.entityReady &&
      (typeof window === "undefined" ||
        new URLSearchParams(window.location.search).get("id") ===
          bootstrap.entityReady.id),
  );
  useEffect(() => {
    if (marked.current || typeof window === "undefined") return;
    marked.current = true;
    const isInitial = isInitialRef.current;
    initialNavigationRecorded = true;
    try {
      performance.mark("vega:content");
    } catch {}
    if (
      !isMeasurementGranted() ||
      new URLSearchParams(window.location.search).get("acceptance") === "1"
    )
      return;
    const ms = measureContentReadyMs(
      performance.now(),
      mountedAtRef.current,
      isInitial,
    );
    const route = window.location.pathname || "/";
    void import("@vercel/analytics")
      .then(({ track }) => track("content_ready", { route, ms }))
      .catch(() => {});
  }, []);
  return (
    <div className="page-presentation">
      {serverHome && loader && (
        <div className="server-home-loader" aria-hidden="true">
          {loader}
        </div>
      )}
      <main
        ref={main}
        id="main"
        className={`workspace ${className}`}
        tabIndex="-1"
        data-page-ready="true"
        data-server-home={serverHome || undefined}
        data-server-entity={serverEntity || undefined}
      >
        {children}
      </main>
    </div>
  );
}
