"use client";
import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { prepareInitialPage } from "../services/initial-page.js";
import PageLoader from "./PageLoader.jsx";
import { useResourceBootstrap } from "../services/resource-bootstrap.js";
import { isMeasurementGranted, measureContentReadyMs } from "../services/consent.js";

let initialNavigationRecorded = false;

/** Keep the shared navigation available while the first viewport is prepared. */
export default function PageWorkspace({ className = "", loader, children }) {
  const main = useRef(null);
  const marked = useRef(false);
  const isInitialRef = useRef(!initialNavigationRecorded);
  const mountedAtRef = useRef(
    typeof performance !== "undefined" ? performance.now() : 0,
  );
  const [ready, setReady] = useState(false);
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
  const serverVisible = serverHome || serverEntity;
  useLayoutEffect(
    () => prepareInitialPage(main.current, () => setReady(true)),
    [],
  );
  useEffect(() => {
    if (!ready || marked.current || typeof window === "undefined") return;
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
  }, [ready]);
  return (
    <div className="page-presentation">
      {!serverEntity &&
        (!ready || serverHome) &&
        (loader && !serverHome ? (
          <div className="workspace page-skeleton-overlay">{loader}</div>
        ) : (
          <div className={serverHome ? "server-home-loader" : undefined}>
            {/* The home redrawn for another visitor's choices: its skeleton, not the logo (§ 84). */}
            {loader ? (
              <div className="workspace page-skeleton-overlay">{loader}</div>
            ) : (
              <PageLoader overlay />
            )}
          </div>
        ))}
      <main
        ref={main}
        id="main"
        className={`workspace ${className}`}
        tabIndex="-1"
        data-page-ready={ready}
        data-server-home={serverHome || undefined}
        data-server-entity={serverEntity || undefined}
        aria-busy={!ready}
        aria-hidden={(!ready && !serverVisible) || undefined}
        inert={!ready && !serverVisible}
      >
        {children}
      </main>
    </div>
  );
}
