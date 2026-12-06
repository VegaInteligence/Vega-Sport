"use client";
import React, { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import useImageIntent from "../hooks/useImageIntent.js";
import { apiUrl } from "../data-url.js";
import { safeResolvedMedia } from "../services/resolved-media.js";
import { acquirePublicImage } from "../services/public-api-fetch.js";

/** Only public /api/assets images use this queue; local/external assets stay native. */
export default function ApiImage({
  src,
  onLoad,
  onError,
  loading = "lazy",
  priority = false,
  ...props
}) {
  const directUrl = src ? safeResolvedMedia(src) : "";
  const [visibilityRef, visible] = useImageIntent(src, Boolean(src) && !directUrl && !priority);
  const ready = priority || Boolean(directUrl) || visible;
  const imageRef = useRef(null);
  const requestRef = useRef(null);
  const handlersRef = useRef({ onLoad, onError });
  const ref = useCallback(
    (node) => {
      imageRef.current = node;
      visibilityRef(node);
    },
    [visibilityRef],
  );
  useEffect(() => {
    handlersRef.current = { onLoad, onError };
  }, [onLoad, onError]);
  const settle = useCallback((handler, event) => {
    const request = requestRef.current;
    if (
      !request?.started ||
      request.settled ||
      request.controller.signal.aborted ||
      request.node !== event.currentTarget
    )
      return;
    request.settled = true;
    // The network is finished; decoding must not occupy an API permit.
    request.release?.();
    const current = () =>
      requestRef.current === request && !request.controller.signal.aborted;
    if (handler === "onError") {
      if (current()) handlersRef.current.onError?.(event);
      return;
    }
    Promise.resolve()
      .then(() => request.node.decode?.())
      .then(() => {
        if (current()) handlersRef.current.onLoad?.(event);
      })
      .catch((error) => {
        if (current()) handlersRef.current.onError?.(error);
      });
  }, []);
  useLayoutEffect(() => {
    const node = imageRef.current;
    if (!directUrl || !node) return;
    const controller = new AbortController();
    const request = {
      node,
      controller,
      started: true,
      settled: false,
      release: null,
    };
    requestRef.current = request;
    if (node.complete && node.naturalWidth) {
      settle("onLoad", { currentTarget: node });
    } else if (node.complete && node.currentSrc) {
      settle("onError", { currentTarget: node });
    }
    return () => {
      if (requestRef.current === request) requestRef.current = null;
      controller.abort();
    };
  }, [directUrl, settle]);
  useEffect(() => {
    const node = imageRef.current;
    if (!src || !ready || !node || directUrl) return;
    const controller = new AbortController();
    const request = {
      node,
      controller,
      started: false,
      settled: false,
      release: null,
    };
    requestRef.current = request;
    let url;
    Promise.resolve()
      .then(() => {
        const direct = safeResolvedMedia(src);
        if (direct) {
          url = direct;
          return () => {};
        }
        url = apiUrl(src);
        if (
          new URL(url, "https://statarena.invalid").pathname !== "/api/assets"
        )
          throw new Error("Route d’image invalide.");
        return acquirePublicImage({ signal: controller.signal });
      })
      .then((release) => {
        if (controller.signal.aborted || requestRef.current !== request) {
          release();
          return;
        }
        request.release = release;
        request.started = true;
        // Keep browser image decoding, HTTP caching and cross-origin redirects.
        // React does not own src; this effect removes it before releasing a
        // cancelled request, including when a different source replaces it.
        node.src = url;
      })
      .catch((error) => {
        if (
          !controller.signal.aborted &&
          requestRef.current === request &&
          !request.settled
        ) {
          request.settled = true;
          request.release?.();
          handlersRef.current.onError?.(error);
        }
      });
    return () => {
      if (requestRef.current === request) requestRef.current = null;
      node.removeAttribute("src");
      controller.abort();
      request.release?.();
    };
  }, [src, ready, directUrl]);
  return (
    <img
      {...props}
      key={src}
      ref={ref}
      src={directUrl || undefined}
      loading={priority || visible ? "eager" : loading}
      fetchPriority={priority ? "high" : undefined}
      decoding="async"
      onLoad={(event) => settle("onLoad", event)}
      onError={(event) => settle("onError", event)}
    />
  );
}
