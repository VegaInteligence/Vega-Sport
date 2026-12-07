"use client";
import React, { useEffect, useMemo, useState } from "react";
import { apiUrl } from "../data-url.js";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { json, useResource } from "../services/resources.js";
import {
  fetchVisitorCountry,
  readCachedVisitorCountry,
} from "../services/visitor-country.js";
import {
  formatHighlightDuration,
  highlightEmbedUrl,
  highlightKey,
  highlightPlatform,
  highlightThumbnailUrl,
  highlightWatchUrl,
  selectMatchHighlight,
} from "../services/match-highlights.js";
import { Card } from "./UI.jsx";
import DirectMediaImage from "./DirectMediaImage.jsx";
import NationalFlag from "./NationalFlag.jsx";
import styles from "./MatchHighlights.module.css";

function PlayIcon() {
  return (
    <svg
      width="20"
      height="20"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
    >
      <path d="M8 5.14v13.72a1 1 0 0 0 1.52.85l11-6.86a1 1 0 0 0 0-1.7l-11-6.86A1 1 0 0 0 8 5.14Z" />
    </svg>
  );
}

function flagCodeForTerritory(territory) {
  if (!territory || territory === "GLOBAL") return null;
  return /^[A-Z]{2}$/.test(territory) ? territory.toLowerCase() : null;
}

/**
 * Click-to-play YouTube highlight card for finished matches.
 * Loads zero third-party YouTube iframe/cookies until the user explicitly clicks Play
 * (`youtube-nocookie.com`). Falls back to a direct YouTube link when a broadcaster
 * disables embedding.
 */
export default function MatchHighlights({ match }) {
  const f = useFootballData();
  const { td, lang } = useI18n();
  const enabled = Boolean(match?.id && match.status === "finished");
  const [detectedIso, setDetectedIso] = useState(
    () => readCachedVisitorCountry().country,
  );
  const [pickedVideoId, setPickedVideoId] = useState(null);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    setPickedVideoId(null);
    setPlaying(false);
  }, [match?.id]);

  useEffect(() => {
    if (!enabled) return undefined;
    const controller = new AbortController();
    fetchVisitorCountry({ signal: controller.signal }).then((iso) => {
      if (iso) setDetectedIso(iso);
    });
    return () => controller.abort();
  }, [enabled]);

  const resource = useResource(
    enabled ? `match-highlights:${match.id}` : null,
    ({ signal }) =>
      json(apiUrl(`/api/matches/${encodeURIComponent(match.id)}/highlights`), {
        signal,
      }).then((body) => body?.data?.highlights || []),
    enabled,
  );

  const selection = useMemo(
    () =>
      selectMatchHighlight(resource.value || [], {
        detectedIso,
        homeCountry: f.preferences?.homeCountry || "",
        lang,
      }),
    [resource.value, detectedIso, f.preferences?.homeCountry, lang],
  );

  const active =
    selection.options.find((item) => highlightKey(item) === pickedVideoId) ||
    selection.selected;

  if (!enabled || !active) return null;

  const platform = highlightPlatform(active);
  const embedUrl = highlightEmbedUrl(active);
  const watchUrl = highlightWatchUrl(active);
  const thumbUrl = highlightThumbnailUrl(active);
  const duration = formatHighlightDuration(active.duration_seconds);
  const flagCode = flagCodeForTerritory(active.matchedTerritory);

  if (!watchUrl) return null;

  return (
    <Card
      title={td("match.highlights.title")}
      className={`match-overview-wide ${styles.card}`}
      action={
        <div className={styles.headerActions}>
          <span className={styles.broadcasterBadge}>
            {flagCode && <NationalFlag code={flagCode} />}
            <span>{active.broadcaster_name}</span>
          </span>
          <a
            className={styles.youtubeLink}
            href={watchUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            {platform === "youtube"
              ? td("match.highlights.watchOnYoutube")
              : active.broadcaster_name}{" "}
            <span aria-hidden="true">↗</span>
          </a>
        </div>
      }
    >
      <div className={styles.layout}>
        <div className={styles.stage}>
          {playing && embedUrl ? (
            <iframe
              className={styles.frame}
              src={embedUrl}
              title={active.title}
              allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
              referrerPolicy="strict-origin-when-cross-origin"
              allowFullScreen
            />
          ) : embedUrl ? (
            <button
              type="button"
              className={styles.poster}
              onClick={() => setPlaying(true)}
              aria-label={td("match.highlights.playAria", {
                broadcaster: active.broadcaster_name,
              })}
            >
              {thumbUrl && (
                <DirectMediaImage
                  className={styles.thumb}
                  src={thumbUrl}
                  alt={active.title}
                  width={640}
                  height={360}
                  referrerPolicy="no-referrer"
                />
              )}
              <span className={styles.scrim} aria-hidden="true" />
              <span className={styles.playButton} aria-hidden="true">
                <PlayIcon />
              </span>
              {duration && <span className={styles.duration}>{duration}</span>}
            </button>
          ) : (
            <a
              className={styles.poster}
              href={watchUrl}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={td("match.highlights.playAria", {
                broadcaster: active.broadcaster_name,
              })}
            >
              {thumbUrl && (
                <DirectMediaImage
                  className={styles.thumb}
                  src={thumbUrl}
                  alt={active.title}
                  width={640}
                  height={360}
                  referrerPolicy="no-referrer"
                />
              )}
              <span className={styles.scrim} aria-hidden="true" />
              <span className={styles.playButton} aria-hidden="true">
                <PlayIcon />
              </span>
              {duration && <span className={styles.duration}>{duration}</span>}
            </a>
          )}
        </div>
        <div className={styles.meta}>
          <p className={styles.videoTitle}>{active.title}</p>
          <p className={styles.note}>
            {embedUrl
              ? td("match.highlights.embedNotice")
              : td("match.highlights.externalOnly")}
          </p>
          {selection.options.length > 1 && (
            <div
              className={styles.switcher}
              role="group"
              aria-label={td("match.highlights.broadcasterAria")}
            >
              {selection.options.map((item) => {
                const code = flagCodeForTerritory(item.matchedTerritory);
                const key = highlightKey(item);
                const selected = key === highlightKey(active);
                return (
                  <button
                    key={key}
                    type="button"
                    className={styles.switchBtn}
                    aria-pressed={selected}
                    onClick={() => {
                      setPickedVideoId(key);
                      setPlaying(false);
                    }}
                  >
                    {code && <NationalFlag code={code} />}
                    <span>
                      {item.broadcaster_name}
                      {item.matchedTerritory === "GLOBAL"
                        ? ` · ${td("match.highlights.officialChannel")}`
                        : ""}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </Card>
  );
}
