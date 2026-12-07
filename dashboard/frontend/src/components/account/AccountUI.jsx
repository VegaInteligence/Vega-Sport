"use client";
// /compte design primitives shared by the five tabs: the editorial section head (Garamond title + Inter lede),
// the icon tile that leads a list row, and the two assistant marks drawn for the AI tab.

/** A section's title (Garamond) and one-line lede, an optional action on the right. */
export function SectionHead({ id, title, lede, action, tone }) {
  return (
    <div className={`account-section-head${tone ? ` is-${tone}` : ""}`}>
      <div className="account-section-heading">
        <h2 id={id} className="account-section-title">
          {title}
        </h2>
        {lede && <p className="account-section-lede">{lede}</p>}
      </div>
      {action && <div className="account-section-action">{action}</div>}
    </div>
  );
}

/** The soft square that carries a row's icon (`tone`: accent, ok, danger). */
export function IconTile({ icon: Icon, tone, size = 17 }) {
  return (
    <span className={`account-tile${tone ? ` is-${tone}` : ""}`} aria-hidden="true">
      <Icon size={size} strokeWidth={1.7} />
    </span>
  );
}

// Claude's spark: twelve rounded rays of alternating length around the centre, rounded to two decimals so the
// server and the browser draw the same path.
const SPARK_RAYS = Array.from({ length: 12 }, (_, index) => {
  const angle = ((index * 30 - 90 + (index % 2 ? 6 : 0)) * Math.PI) / 180;
  const outer = index % 3 === 0 ? 10.2 : index % 2 ? 8 : 9.1;
  const inner = 2.6;
  const at = (radius, fn) => Number((12 + radius * fn(angle)).toFixed(2));
  return { x1: at(inner, Math.cos), y1: at(inner, Math.sin), x2: at(outer, Math.cos), y2: at(outer, Math.sin) };
});

function ClaudeMark() {
  return (
    <svg viewBox="0 0 24 24" width="20" height="20" focusable="false">
      <g stroke="currentColor" strokeWidth="2.15" strokeLinecap="round">
        {SPARK_RAYS.map((ray, index) => (
          <line key={index} {...ray} />
        ))}
      </g>
    </svg>
  );
}

/** ChatGPT's knot, drawn as six petals turning around the centre. */
function ChatGptMark() {
  return (
    <svg viewBox="0 0 24 24" width="20" height="20" fill="none" focusable="false">
      <g stroke="currentColor" strokeWidth="1.55" strokeLinejoin="round">
        {[0, 60, 120, 180, 240, 300].map((angle) => (
          <rect key={angle} x="9.15" y="2.6" width="5.7" height="11.2" rx="2.85" transform={`rotate(${angle} 12 12)`} />
        ))}
      </g>
    </svg>
  );
}

/** The assistant's mark on its tile. */
export function AssistantMark({ id }) {
  return (
    <span className={`account-tile account-mark account-mark-${id}`} aria-hidden="true">
      {id === "claude" ? <ClaudeMark /> : <ChatGptMark />}
    </span>
  );
}
