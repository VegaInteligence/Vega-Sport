import Icon from "./Icon.jsx";
import { useCardFold } from "./PhoneFold.jsx";
import useImageIntent from "../hooks/useImageIntent.js";
import ApiImage from "./ApiImage.jsx";
import DirectMediaImage from "./DirectMediaImage.jsx";
import { useResolvedMedia } from "./MediaContext.jsx";
import mediaStyles from "./Media.module.css";
import React, { useEffect, useRef, useState } from "react";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeServiceError } from "../i18n/domain.js";
import { GRADE_HIGH, matchGrade10 } from "../services/grades.js";
import {
  number,
  safeImageUrl,
  mediaImageSource,
  mediaInitials,
  MEDIA_SIZES,
  title,
} from "../services/format.js";
/** Keep the same space for later list rows, including flags drawn as CSS backgrounds. */
export function NearbyImage({ children, className, size }) {
  const [ref, nearby] = useImageIntent(true, true, "400px 480px");
  return nearby ? children : (
    <span ref={ref} aria-hidden="true" className={className}
      style={size ? { width: size, height: size, flex: "none" } : undefined} />
  );
}

const MEDIA_CLASS = { player: "player-avatar", club: "crest" };
/**
 * A crest or portrait (dashboard/frontend/AGENTS.md, « Images »). `kind`: "player" (round,
 * cover) or "club" (square, contain; competitions and nations too); without it, `className`
 * decides as before. `size`: a side of MEDIA_SIZES, else the CSS of its place sets it.
 * `label`: the name for screen readers when it is not written beside the image (true = `name`).
 * Order: the image, then `fallbackUrl`, then initials; while an image loads, the shell only.
 */
export function Media({
  name = "",
  url,
  fallbackUrl,
  className,
  kind,
  size,
  label,
  initials = true,
  priority = false,
  defer = false,
}) {
  const person =
    kind === "player" ||
    (!kind && /(^|\s)player-avatar(\s|$)/.test(className || ""));
  const base = MEDIA_CLASS[kind] || "";
  const classes =
    [
      base && !(className || "").split(/\s+/).includes(base) ? base : "",
      className ?? (base ? "" : "crest"),
    ]
      .filter(Boolean)
      .join(" ");
  // Source changes remount the attempt state, including a deferred first reveal.
  const image = (
    <MediaSource
      key={`${url || ""}\n${fallbackUrl || ""}`}
      name={name}
      url={url}
      fallbackUrl={fallbackUrl}
      className={classes}
      person={person}
      size={MEDIA_SIZES.includes(size) ? size : undefined}
      label={label === true ? name : label || ""}
      initials={initials}
      priority={priority}
    />
  );
  return defer && !priority && !label
    ? <NearbyImage className={classes} size={size}>{image}</NearbyImage>
    : image;
}
/** A club's crest from its read ({ name, imageUrl }). */
export function ClubCrest({ club, ...props }) {
  return (
    <Media
      name={club?.name || ""}
      url={club?.imageUrl}
      kind="club"
      {...props}
    />
  );
}
/** A player's portrait from its read ({ name, imageUrl }). */
export function PlayerAvatar({ player, ...props }) {
  return (
    <Media
      name={player?.name || ""}
      url={player?.imageUrl}
      kind="player"
      {...props}
    />
  );
}
/**
 * Overlapping portraits or crests: a podium, a line of scorers. The overlap follows the size.
 * `slots`: a fixed number of places, the empty ones dashed (a podium still to reveal);
 * `limit`: at most that many images, then « +N ». Hidden from screen readers unless `label`
 * names the group: the names are normally written beside it.
 */
export function AvatarGroup({
  members = [],
  kind = "player",
  size = 28,
  slots,
  limit,
  label,
  className = "",
}) {
  const side = MEDIA_SIZES.includes(size) ? size : 28;
  const extra = limit && members.length > limit ? members.length - limit : 0;
  const shown = extra ? members.slice(0, limit) : members;
  const empty = slots ? Math.max(0, slots - shown.length) : 0;
  return (
    <span
      className={`avatar-group ${className}`.trim()}
      data-avatar-group=""
      style={{
        "--avatar-size": `${side}px`,
        "--avatar-overlap": `${Math.round(side * 0.3)}px`,
      }}
      {...(label
        ? { role: "img", "aria-label": label }
        : { "aria-hidden": "true" })}
    >
      {shown.map((member, index) => (
        <Media
          key={member.id ?? member.rank ?? index}
          name={member.name}
          url={member.imageUrl}
          kind={kind}
          size={side}
        />
      ))}
      {Array.from({ length: empty }, (_, index) => (
        <i key={`empty-${index}`} className="avatar-group-empty" />
      ))}
      {extra ? <span className="avatar-group-more">+{extra}</span> : null}
    </span>
  );
}
function MediaSource({
  name,
  url,
  fallbackUrl,
  className,
  person,
  size,
  label,
  initials,
  priority = false,
}) {
  const [failed, setFailed] = useState(false);
  const [directFailed, setDirectFailed] = useState(false);
  const [fallbackFailed, setFallbackFailed] = useState(false);
  const [deferred, setDeferred] = useState(false);
  const [loaded, setLoaded] = useState(null);
  const element = useRef(null);
  useEffect(() => {
    const node = element.current;
    const defer = () => setDeferred(true);
    node.addEventListener("vega:defer-image", defer);
    return () => node.removeEventListener("vega:defer-image", defer);
  }, []);
  const source = failed ? fallbackUrl : url;
  const direct = useResolvedMedia(source);
  const legacy = mediaImageSource(url, fallbackUrl, failed, fallbackFailed);
  const src = deferred
    ? null
    : !directFailed && direct && legacy
      ? direct
      : legacy;
  return (
    <span
      ref={element}
      className={`${className} ${mediaStyles.media}${!initials && (!src || loaded !== src) ? " " + mediaStyles.empty : ""}`}
      style={
        size
          ? { width: size, height: size, "--media-side": `${size}px` }
          : undefined
      }
      {...(label
        ? { role: "img", "aria-label": label }
        : { "aria-hidden": "true" })}
      data-page-media=""
      data-media-kind={person ? "player" : "club"}
      data-media-size={size}
      data-media-state={
        !src ? "fallback" : loaded === src ? "ready" : "loading"
      }
    >
      {initials && !src ? (
        <span className={`image-fallback ${mediaStyles.fallback}`}>
          {mediaInitials(name, { person })}
        </span>
      ) : null}
      {src ? (
        <MediaImage
          direct={src === direct}
          priority={priority}
          dimension={
            size ||
            (/season-player-portrait|pc-portrait/.test(className)
              ? 192
              : /home-avatar-xl/.test(className)
                ? 96
                : 64)
          }
          className={
            loaded === src ? mediaStyles.imageReady : mediaStyles.imagePending
          }
          src={src}
          alt=""
          loading={priority ? "eager" : "lazy"}
          decoding="async"
          referrerPolicy="no-referrer"
          onLoad={() => setLoaded(src)}
          onError={() => {
            if (src === direct) setDirectFailed(true);
            else if (!failed && src === safeImageUrl(url)) {
              setFailed(true);
              setDirectFailed(false);
            } else setFallbackFailed(true);
          }}
        />
      ) : null}
    </span>
  );
}
function MediaImage({ direct, dimension, priority = false, ...props }) {
  return direct ? (
    <DirectMediaImage key={props.src} {...props} dimension={dimension} priority={priority} />
  ) : (
    <ApiImage {...props} priority={priority} />
  );
}
/** `fold`: on a phone the card shows closed, its heading alone (PhoneFold). */
export function Card({
  title,
  children,
  action,
  footer,
  className = "",
  fold = false,
  ...rest
}) {
  const f = useCardFold(fold && Boolean(title), title);
  return (
    <section className={`card ${className}`} {...rest} {...f.section}>
      {title && (
        <div className="card-header" {...f.head}>
          <h2 className="card-title">{title}</h2>
          {action && (
            <div className={`card-actions ${f.part}`.trim()}>{action}</div>
          )}
          {f.button}
        </div>
      )}
      <div className={`card-body ${f.part}`.trim()}>{children}</div>
      {footer && <div className={`card-footer ${f.part}`.trim()}>{footer}</div>}
    </section>
  );
}
export function Empty({ children }) {
  const { t } = useI18n();
  return <div className="chart-empty">{children ?? t("ui.noData")}</div>;
}
const SKELETON_WIDTHS = ["92%", "76%", "84%", "62%", "88%", "70%"];
/**
 * The shape of what is loading: grey lines in place of the content, its label read by
 * screen readers only. `kind`: "block" (lines of text), "table" (full rows) or "inline" (a
 * short line inside a sentence). Extra props (data-page-loading…) go to the outer element.
 */
export function Skeleton({ label, lines = 3, kind = "block", className = "", ...rest }) {
  const { t } = useI18n();
  const resolvedLabel = label ?? t("ui.loading");
  if (kind === "inline")
    return (
      <span className={`skeleton-inline ${className}`.trim()} role="status" {...rest}>
        <span className="sr-only">{resolvedLabel}</span>
        <span className="skeleton-line" aria-hidden="true" />
      </span>
    );
  return (
    <div className={`skeleton skeleton-${kind} ${className}`.trim()} role="status" aria-busy="true" {...rest}>
      <span className="sr-only">{resolvedLabel}</span>
      {Array.from({ length: lines }, (_, i) => (
        <span
          key={i}
          className="skeleton-line"
          aria-hidden="true"
          style={kind === "table" ? undefined : { width: SKELETON_WIDTHS[i % SKELETON_WIDTHS.length] }}
        />
      ))}
    </div>
  );
}
export function AsyncState({ resource, children, loading }) {
  const { t } = useI18n();
  return resource.loading ? (
    <div data-page-loading="">{loading || <Skeleton />}</div>
  ) : resource.error ? (
    <div role="alert" className="notice notice-warning">
      {localizeServiceError(resource.error, t)}{" "}
      <button className="button button-secondary" onClick={resource.retry}>
        {t("errors.retry")}
      </button>
    </div>
  ) : (
    children(resource.value)
  );
}
/** Vega's score (/100) or match grade (/10 when scale === 10). */
export function Grade({ value, title, scale = 100 }) {
  const { t } = useI18n();
  const shown = scale === 10 ? number(matchGrade10(value), 1) : number(value, 0);
  const fallbackTitle = scale === 10 ? t("ui.vegaGradeOutOf10") : t("ui.vegaGradeOutOf100");
  return (
    <span className={`rating-pill${value >= GRADE_HIGH ? " rating-high" : ""}`} title={title ?? fallbackTitle}>
      {shown}
    </span>
  );
}
/** Single-match grade displayed on the 0–10 scale (1 decimal). */
export function MatchGrade({ value, title }) {
  return <Grade value={value} title={title} scale={10} />;
}
export function Segments({ label, value, items, onChange }) {
  return (
    <div className="segmented-control" role="group" aria-label={label}>
      {items.map(([id, text]) => (
        <button
          key={id}
          aria-pressed={value === id}
          onClick={() => onChange(id)}
        >
          {text}
        </button>
      ))}
    </div>
  );
}
export function Pager({ page, total, onChange, label }) {
  const { t } = useI18n();
  if (total <= 1) return null;
  const maxPages = Math.max(1, total);
  return (
    <nav className="pagination" aria-label={label ?? t("ui.pagination")}>
      <button
        className="button button-secondary"
        disabled={page <= 1}
        onClick={() => onChange(page - 1)}
      >
        {t("ui.previous")}
      </button>
      <span
        aria-label={t("ui.pageOf", { page, total: maxPages })}
        aria-live="polite"
      >
        {page} / {maxPages}
      </span>
      <button
        className="button button-secondary"
        disabled={page >= total}
        onClick={() => onChange(page + 1)}
      >
        {t("ui.next")}
      </button>
    </nav>
  );
}
export function Modal({
  title: label,
  onClose,
  children,
  header,
  footer,
  className = "",
}) {
  const { t } = useI18n();
  const ref = useRef();
  useEffect(() => {
    const dialog = ref.current;
    const previous = document.body.style.overflow;
    const opener = document.activeElement;
    document.body.style.overflow = "hidden";
    dialog.showModal();
    return () => {
      dialog.close();
      document.body.style.overflow = previous;
      queueMicrotask(() => {
        if (opener?.isConnected && typeof opener.focus === "function")
          opener.focus({ preventScroll: true });
      });
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className={`modal ${className}`}
      aria-label={label}
      onCancel={onClose}
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          const r = e.currentTarget.getBoundingClientRect();
          if (
            e.clientX < r.left ||
            e.clientX > r.right ||
            e.clientY < r.top ||
            e.clientY > r.bottom
          )
            onClose();
        }
      }}
    >
      <div className={`modal-header${header ? " modal-custom-header" : ""}`}>
        {header || <h2>{label}</h2>}
        <button className="modal-close" onClick={onClose} aria-label={t("ui.close")}>
          <Icon name="close" />
        </button>
      </div>
      <div className="modal-body">{children}</div>
      {footer && <div className="modal-footer">{footer}</div>}
    </dialog>
  );
}
function DataRecord({ label, open: initiallyOpen, lazy, children }) {
  const [open, setOpen] = useState(initiallyOpen);
  return (
    <details
      className="data-record"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>{label}</summary>
      {(!lazy || open) && children}
    </details>
  );
}
function DataSequence({ value, depth, lazy }) {
  const { t } = useI18n();
  const [page, setPage] = useState(1);
  const size = 50,
    total = Math.ceil(value.length / size),
    current = Math.min(page, total),
    start = (current - 1) * size;
  return (
    <div className="data-sequence">
      <div className="data-sequence-count" role="status">
        {number(start + 1)}–{number(Math.min(start + size, value.length))} /{" "}
        {number(value.length)}
      </div>
      {value.slice(start, start + size).map((item, offset) => (
        <DataRecord
          key={start + offset}
          open={value.length < 5}
          lazy={lazy}
          label={
            <>
              <span className="data-record-index">{start + offset + 1}.</span>{" "}
              {item?.player?.name ||
                item?.team?.name ||
                item?.name ||
                t("ui.itemIndex", { index: start + offset + 1 })}
            </>
          }
        >
          <StructuredData value={item} depth={depth + 1} lazy={lazy} />
        </DataRecord>
      ))}
      {total > 1 && <Pager page={current} total={total} onChange={setPage} />}
    </div>
  );
}
export function StructuredData({ value, depth = 0, lazy = false }) {
  const { t } = useI18n();
  if (value == null) return <span className="missing-value">—</span>;
  if (typeof value !== "object")
    return (
      <span>
        {typeof value === "boolean"
          ? value
            ? t("ui.yes")
            : t("ui.no")
          : typeof value === "number"
            ? number(value, 4)
            : String(value)}
      </span>
    );
  if (depth > 6)
    return <pre className="json-view">{JSON.stringify(value, null, 2)}</pre>;
  if (Array.isArray(value))
    return value.length ? (
      <DataSequence value={value} depth={depth} lazy={lazy} />
    ) : (
      <Empty>{t("ui.noItems")}</Empty>
    );
  const simple = Object.entries(value).filter(
      ([, v]) => v === null || typeof v !== "object",
    ),
    nested = Object.entries(value).filter(
      ([, v]) => v !== null && typeof v === "object",
    );
  if (!simple.length && !nested.length) return <code>{"{}"}</code>;
  return (
    <>
      <dl className="data-fields">
        {simple.map(([key, v]) => (
          <div key={key}>
            <dt>{title(key)}</dt>
            <dd>
              {key === "image_url" && safeImageUrl(v) ? (
                <Media name="Image" url={v} />
              ) : (
                <StructuredData value={v} depth={depth + 1} lazy={lazy} />
              )}
            </dd>
          </div>
        ))}
      </dl>
      {nested.map(([key, v]) => (
        <DataRecord key={key} open={depth < 1} label={title(key)} lazy={lazy}>
          <StructuredData value={v} depth={depth + 1} lazy={lazy} />
        </DataRecord>
      ))}
    </>
  );
}
