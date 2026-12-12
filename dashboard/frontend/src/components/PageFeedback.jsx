"use client";
import React, { useEffect, useRef, useState } from "react";
import { Modal } from "./UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { publicPathname } from "../services/route-data.js";
import s from "./PageFeedback.module.css";

const MOODS = Object.freeze([
  { id: "sad", emoji: "😞", labelKey: "feedback.moodSad" },
  { id: "neutral", emoji: "😐", labelKey: "feedback.moodNeutral" },
  { id: "happy", emoji: "😊", labelKey: "feedback.moodHappy" },
]);

export function resolveFeedbackPagePath(fallbackPath = "/") {
  if (typeof window !== "undefined") {
    const pathname = publicPathname(window.location.pathname || fallbackPath);
    const search = window.location.search || "";
    const full = `${pathname}${search}`;
    if (full.startsWith("/") && !full.startsWith("//")) return full;
  }
  return fallbackPath || "/";
}

export function buildFeedbackPrefill(t, pagePath) {
  return t("feedback.prefill", { page: pagePath || "/" });
}

export function hasFeedbackMessage(message, prefill) {
  const trimmed = String(message || "").trim();
  const base = String(prefill || "").trim();
  if (trimmed.length < 3) return false;
  if (base && trimmed === base) return false;
  if (base && trimmed.startsWith(base)) {
    return trimmed.slice(base.length).trim().length >= 2;
  }
  return true;
}

function errorKeyForCode(code) {
  if (code === "RATE_LIMITED") return "feedback.errorRateLimit";
  if (code === "FEEDBACK_UNAVAILABLE") return "feedback.errorUnavailable";
  return "feedback.errorGeneric";
}

export default function PageFeedback({
  entityType = "",
  entityName = "",
  entityId = "",
  fallbackPath = "/",
}) {
  const { lang, t } = useI18n();
  const [open, setOpen] = useState(false);
  const [pagePath, setPagePath] = useState(fallbackPath);
  const [prefill, setPrefill] = useState("");
  const [message, setMessage] = useState("");
  const [mood, setMood] = useState(null);
  const [website, setWebsite] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");
  const textareaRef = useRef(null);
  const seqRef = useRef(0);

  const canSubmit = hasFeedbackMessage(message, prefill);

  useEffect(() => {
    if (!open || sent) return;
    const el = textareaRef.current;
    if (!el) return;
    el.focus({ preventScroll: true });
    const end = el.value.length;
    el.setSelectionRange(end, end);
  }, [open, sent]);

  if (process.env.NEXT_PUBLIC_VEGA_FEEDBACK !== "1") return null;

  const handleOpen = () => {
    const resolved = resolveFeedbackPagePath(fallbackPath);
    const initial = buildFeedbackPrefill(t, resolved);
    seqRef.current += 1;
    setPagePath(resolved);
    setPrefill(initial);
    setMessage(initial);
    setMood(null);
    setWebsite("");
    setError("");
    setSent(false);
    setSubmitting(false);
    setOpen(true);
  };

  const handleClose = () => {
    seqRef.current += 1;
    setOpen(false);
    setSubmitting(false);
  };

  const submitFeedback = async () => {
    if (!canSubmit || submitting) return;
    const seq = ++seqRef.current;
    setSubmitting(true);
    setError("");
    try {
      const response = await fetch("/api/feedback", {
        method: "POST",
        credentials: "same-origin",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          message,
          mood,
          page: pagePath,
          entityType: entityType || undefined,
          entityName: entityName || undefined,
          entityId: entityId || undefined,
          lang,
          website,
        }),
      });
      let payload = null;
      try {
        payload = await response.json();
      } catch {}
      if (seqRef.current !== seq) return;
      if (response.ok && payload?.ok && typeof payload.id === "string" && payload.id.trim()) {
        setSent(true);
      } else {
        setError(t(errorKeyForCode(payload?.error?.code)));
      }
    } catch {
      if (seqRef.current !== seq) return;
      setError(t("feedback.errorGeneric"));
    } finally {
      if (seqRef.current === seq) setSubmitting(false);
    }
  };

  const handleSubmit = (event) => {
    event.preventDefault();
    submitFeedback();
  };

  const handleKeyDown = (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      submitFeedback();
    }
  };

  return (
    <div className={s.footer}>
      <button type="button" className={s.trigger} onClick={handleOpen}>
        {t("feedback.trigger")}
      </button>
      {open && (
        <Modal
          title={t("feedback.title")}
          onClose={handleClose}
          className={s.modal}
          header={
            <div className={s.head}>
              <h2>{t("feedback.title")}</h2>
              {!sent && <p>{t("feedback.subtitle")}</p>}
            </div>
          }
        >
          {sent ? (
            <div className={s.sent} role="status" aria-live="polite">
              <p className={s.sentTitle}>{t("feedback.sentTitle")}</p>
              <p className={s.sentBody}>{t("feedback.sentBody")}</p>
              <div className={s.sentActions}>
                <button
                  type="button"
                  className={s.submit}
                  onClick={handleClose}
                >
                  {t("ui.close")}
                </button>
              </div>
            </div>
          ) : (
            <form className={s.form} onSubmit={handleSubmit}>
              <input
                type="text"
                name="website"
                value={website}
                onChange={(e) => setWebsite(e.target.value)}
                tabIndex={-1}
                autoComplete="off"
                aria-hidden="true"
                className={s.honeypot}
              />
              <textarea
                ref={textareaRef}
                className={s.textarea}
                aria-label={t("feedback.textareaAria")}
                value={message}
                onChange={(e) => {
                  setMessage(e.target.value);
                  if (error) setError("");
                }}
                onKeyDown={handleKeyDown}
                maxLength={4000}
                disabled={submitting}
              />
              {error && (
                <p className={s.error} role="alert">
                  {error}
                </p>
              )}
              <div className={s.actions}>
                <div
                  className={s.moods}
                  role="group"
                  aria-label={t("feedback.moodAria")}
                >
                  {MOODS.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className={s.moodButton}
                      aria-label={t(item.labelKey)}
                      aria-pressed={mood === item.id}
                      disabled={submitting}
                      onClick={() =>
                        setMood((current) =>
                          current === item.id ? null : item.id,
                        )
                      }
                    >
                      <span aria-hidden="true">{item.emoji}</span>
                    </button>
                  ))}
                </div>
                <button
                  type="submit"
                  className={s.submit}
                  disabled={!canSubmit || submitting}
                >
                  {submitting ? t("feedback.submitting") : t("feedback.submit")}
                </button>
              </div>
            </form>
          )}
        </Modal>
      )}
    </div>
  );
}
