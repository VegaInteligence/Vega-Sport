"use client";
import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import { Check, Link2, RotateCcw, Search, X } from "lucide-react";
import {
  countWikiByCategory,
  filterWikiEntries,
  normalizeWikiText,
  splitHighlightSegments,
} from "../services/wiki-search.js";

function interpolate(template, vars = {}) {
  return String(template || "").replace(/\{([a-zA-Z0-9_]+)\}/g, (_, key) =>
    vars[key] == null ? "" : String(vars[key]),
  );
}

function HighlightedText({ text, query }) {
  const segments = useMemo(
    () => splitHighlightSegments(text, query),
    [text, query],
  );
  if (segments.length === 1 && !segments[0].match) return text;
  return segments.map((seg, index) =>
    seg.match ? (
      <mark key={index} className="wiki-mark">
        {seg.text}
      </mark>
    ) : (
      <React.Fragment key={index}>{seg.text}</React.Fragment>
    ),
  );
}

function WikiRow({
  entry,
  query,
  showCategory,
  entriesById,
  copy,
  copiedId,
  highlightedId,
  onCopyLink,
  onJumpToTerm,
}) {
  const isCopied = copiedId === entry.id;
  const isTarget = highlightedId === entry.id;
  const relatedEntries = (entry.related || [])
    .map((id) => entriesById.get(id))
    .filter(Boolean);

  return (
    <article
      id={entry.id}
      className={`wiki-entry${isTarget ? " is-target" : ""}`}
      aria-labelledby={`${entry.id}-title`}
    >
      <div className="wiki-entry-term">
        <div className="wiki-entry-title-row">
          <h3 id={`${entry.id}-title`} className="wiki-entry-title">
            <HighlightedText text={entry.title} query={query} />
          </h3>
          <button
            type="button"
            className={`wiki-anchor-btn${isCopied ? " is-copied" : ""}`}
            aria-label={interpolate(copy.copyLink, { title: entry.title })}
            title={
              isCopied
                ? copy.copied
                : interpolate(copy.copyLink, { title: entry.title })
            }
            onClick={() => onCopyLink(entry.id)}
          >
            {isCopied ? (
              <Check size={14} strokeWidth={2.2} aria-hidden="true" />
            ) : (
              <Link2 size={14} strokeWidth={1.8} aria-hidden="true" />
            )}
          </button>
        </div>

        <div className="wiki-entry-tags">
          {entry.notation && (
            <span className="wiki-notation">
              <HighlightedText text={entry.notation} query={query} />
            </span>
          )}
          {showCategory && (
            <span className="wiki-entry-cat">{entry.categoryLabel}</span>
          )}
        </div>
      </div>

      <div className="wiki-entry-content">
        <p className="wiki-entry-summary">
          <HighlightedText text={entry.summary} query={query} />
        </p>

        {entry.howToRead && (
          <p className="wiki-entry-guide">
            <HighlightedText text={entry.howToRead} query={query} />
          </p>
        )}

        {(entry.where || relatedEntries.length > 0) && (
          <div className="wiki-entry-meta">
            {entry.where && (
              <span className="wiki-entry-where">
                <HighlightedText text={entry.where} query={query} />
              </span>
            )}
            {relatedEntries.length > 0 && (
              <div className="wiki-related-list" aria-label={copy.relatedLabel}>
                {relatedEntries.map((rel) => (
                  <button
                    key={rel.id}
                    type="button"
                    className="wiki-related-pill"
                    onClick={() => onJumpToTerm(rel.id)}
                  >
                    {rel.title}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </article>
  );
}

export default function WikiExplorer({
  categories,
  entries,
  quickQueries,
  copy,
}) {
  const [query, setQuery] = useState("");
  const [activeCategory, setActiveCategory] = useState("all");
  const [visibleCategory, setVisibleCategory] = useState(
    categories[0]?.id || "vega",
  );
  const [copiedId, setCopiedId] = useState(null);
  const [highlightedId, setHighlightedId] = useState(null);
  const [pendingScrollId, setPendingScrollId] = useState(null);
  const searchInputRef = useRef(null);
  const copyTimerRef = useRef(null);
  const highlightTimerRef = useRef(null);
  const searchId = useId();

  const entriesById = useMemo(
    () => new Map(entries.map((entry) => [entry.id, entry])),
    [entries],
  );

  // Sync optional ?q= or #term-id on mount without breaking SSR hydration.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const initialQ = (params.get("q") || "").trim();
    if (initialQ) setQuery(initialQ);
    const initialHash = decodeURIComponent(
      window.location.hash.replace(/^#/, ""),
    ).trim();
    if (initialHash && entriesById.has(initialHash)) {
      setHighlightedId(initialHash);
      setPendingScrollId(initialHash);
    }
  }, [entriesById]);

  // Keyboard shortcut: press `/` outside form controls to focus wiki search.
  useEffect(() => {
    const onKeyDown = (event) => {
      if (
        event.key !== "/" ||
        event.metaKey ||
        event.ctrlKey ||
        event.altKey
      ) {
        return;
      }
      const target = event.target;
      const tag = target?.tagName?.toLowerCase();
      if (
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        target?.isContentEditable
      ) {
        return;
      }
      event.preventDefault();
      searchInputRef.current?.focus();
      searchInputRef.current?.select();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  // Scroll to target term once filters have updated and the element is in DOM.
  useEffect(() => {
    if (!pendingScrollId) return undefined;
    const frame = requestAnimationFrame(() => {
      const node = document.getElementById(pendingScrollId);
      if (node) {
        const reduced = window.matchMedia?.(
          "(prefers-reduced-motion: reduce)",
        ).matches;
        node.scrollIntoView({
          behavior: reduced ? "auto" : "smooth",
          block: "start",
        });
      }
      setPendingScrollId(null);
    });
    return () => cancelAnimationFrame(frame);
  }, [pendingScrollId, query, activeCategory]);

  useEffect(
    () => () => {
      clearTimeout(copyTimerRef.current);
      clearTimeout(highlightTimerRef.current);
    },
    [],
  );

  const hasQuery = Boolean(normalizeWikiText(query));
  const countsByCategory = useMemo(
    () => countWikiByCategory(entries, query),
    [entries, query],
  );
  const filteredEntries = useMemo(
    () => filterWikiEntries(entries, { query, category: activeCategory }),
    [entries, query, activeCategory],
  );

  const groupedSections = useMemo(() => {
    if (hasQuery) return [];
    const byCat = new Map();
    for (const entry of filteredEntries) {
      if (!byCat.has(entry.category)) byCat.set(entry.category, []);
      byCat.get(entry.category).push(entry);
    }
    return categories
      .filter((cat) => byCat.has(cat.id))
      .map((cat) => ({
        ...cat,
        items: byCat.get(cat.id),
      }));
  }, [categories, filteredEntries, hasQuery]);

  // Track which category section is currently in view for the desktop rail.
  useEffect(() => {
    if (hasQuery || activeCategory !== "all" || typeof window === "undefined") {
      return undefined;
    }
    let frame = 0;
    const measure = () => {
      frame = 0;
      const line = 210;
      let current = categories[0]?.id;
      for (const cat of categories) {
        const section = document.getElementById(`cat-${cat.id}`);
        if (section && section.getBoundingClientRect().top <= line) {
          current = cat.id;
        }
      }
      if (current) {
        setVisibleCategory((prev) => (prev === current ? prev : current));
      }
    };
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(measure);
    };
    measure();
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
    };
  }, [categories, hasQuery, activeCategory]);

  const resultLabel = useMemo(() => {
    const shown = filteredEntries.length;
    const total = entries.length;
    if (hasQuery || activeCategory !== "all") {
      return interpolate(copy.resultsFiltered, { shown, total });
    }
    return interpolate(
      total === 1 ? copy.resultsCountOne : copy.resultsCountOther,
      { count: total },
    );
  }, [filteredEntries.length, entries.length, hasQuery, activeCategory, copy]);

  const handleCopyLink = (id) => {
    const url =
      typeof window !== "undefined"
        ? `${window.location.origin}/wiki#${encodeURIComponent(id)}`
        : `/wiki#${encodeURIComponent(id)}`;
    if (typeof window !== "undefined") {
      window.history.replaceState(null, "", `#${encodeURIComponent(id)}`);
      navigator.clipboard?.writeText(url).catch(() => {});
    }
    setCopiedId(id);
    clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => setCopiedId(null), 1800);
  };

  const handleJumpToTerm = (id) => {
    const target = entriesById.get(id);
    if (!target) return;
    if (hasQuery) setQuery("");
    if (activeCategory !== "all" && activeCategory !== target.category) {
      setActiveCategory("all");
    }
    if (typeof window !== "undefined") {
      window.history.replaceState(null, "", `#${encodeURIComponent(id)}`);
    }
    setHighlightedId(id);
    setPendingScrollId(id);
    clearTimeout(highlightTimerRef.current);
    highlightTimerRef.current = setTimeout(() => setHighlightedId(null), 2400);
  };

  const handleSelectQuick = (term) => {
    setActiveCategory("all");
    setQuery(term);
    searchInputRef.current?.focus();
  };

  const handleReset = () => {
    setQuery("");
    setActiveCategory("all");
    searchInputRef.current?.focus();
  };

  const handleCategoryClick = (categoryId) => {
    setActiveCategory(categoryId);
  };

  const handleTocClick = (categoryId) => {
    setVisibleCategory(categoryId);
    if (activeCategory !== "all" && activeCategory !== categoryId) {
      setActiveCategory(categoryId);
    }
    setPendingScrollId(`cat-${categoryId}`);
  };

  return (
    <div className="wiki-explorer">
      {/* Sticky pill search + category filters */}
      <div className="wiki-controls">
        <div className="wiki-search-row">
          <label htmlFor={searchId} className="sr-only">
            {copy.searchLabel}
          </label>
          <div className="wiki-search-pill">
            <Search
              size={17}
              strokeWidth={1.8}
              className="wiki-search-icon"
              aria-hidden="true"
            />
            <input
              ref={searchInputRef}
              id={searchId}
              type="search"
              className="wiki-search-input"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  if (query) {
                    event.preventDefault();
                    setQuery("");
                  } else {
                    searchInputRef.current?.blur();
                  }
                }
              }}
              placeholder={copy.searchPlaceholder}
              autoComplete="off"
              spellCheck={false}
              aria-label={copy.searchLabel}
            />
            {query ? (
              <button
                type="button"
                className="wiki-search-clear"
                onClick={() => {
                  setQuery("");
                  searchInputRef.current?.focus();
                }}
                aria-label={copy.clearSearch}
              >
                <X size={15} strokeWidth={2} aria-hidden="true" />
              </button>
            ) : (
              <kbd
                className="wiki-search-kbd"
                title={copy.shortcutHint}
                aria-hidden="true"
              >
                /
              </kbd>
            )}
          </div>
          {(hasQuery || activeCategory !== "all") && (
            <p className="wiki-count" aria-live="polite">
              {resultLabel}
            </p>
          )}
        </div>

        <nav className="wiki-pills" aria-label={copy.categoriesAria}>
          <div className="wiki-pills-track">
            <button
              type="button"
              className="wiki-pill"
              aria-pressed={activeCategory === "all"}
              onClick={() => handleCategoryClick("all")}
            >
              <span>{copy.allCategories}</span>
              <span className="wiki-pill-count">{countsByCategory.all ?? 0}</span>
            </button>
            {categories.map((cat) => {
              const count = countsByCategory[cat.id] || 0;
              const disabled = hasQuery && count === 0;
              return (
                <button
                  key={cat.id}
                  type="button"
                  className="wiki-pill"
                  aria-pressed={activeCategory === cat.id}
                  disabled={disabled}
                  onClick={() => handleCategoryClick(cat.id)}
                >
                  <span>{cat.short}</span>
                  <span className="wiki-pill-count">{count}</span>
                </button>
              );
            })}
          </div>
        </nav>
      </div>

      {/* Quiet quick-jump pills when search is empty */}
      {!hasQuery && quickQueries.length > 0 && (
        <div className="wiki-quick" aria-label={copy.quickLabel}>
          <span className="wiki-quick-label">{copy.quickLabel}</span>
          <div className="wiki-quick-list">
            {quickQueries.map((term) => (
              <button
                key={term}
                type="button"
                className="wiki-quick-pill"
                onClick={() => handleSelectQuick(term)}
              >
                {term}
              </button>
            ))}
          </div>
        </div>
      )}

      {copy.referenceNotice && (
        <p className="wiki-notice" data-wiki-language-notice="">
          {copy.referenceNotice}
        </p>
      )}

      {/* Main layout: quiet sticky rail + rounded veil sections */}
      <div className={`wiki-layout${hasQuery ? " is-searching" : ""}`}>
        {!hasQuery && (
          <aside className="wiki-rail" aria-label={copy.tocTitle}>
            <ul className="wiki-rail-list">
              {categories.map((cat) => {
                const count = countsByCategory[cat.id] || 0;
                const isSelected =
                  activeCategory === "all"
                    ? visibleCategory === cat.id
                    : activeCategory === cat.id;
                return (
                  <li key={cat.id}>
                    <button
                      type="button"
                      className="wiki-rail-btn"
                      aria-current={isSelected ? "true" : undefined}
                      onClick={() => handleTocClick(cat.id)}
                    >
                      <span className="wiki-rail-name">{cat.title}</span>
                      <span className="wiki-rail-count">{count}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </aside>
        )}

        <div className="wiki-content">
          {filteredEntries.length === 0 ? (
            <div className="wiki-empty" role="status">
              <p className="wiki-empty-title">
                {interpolate(copy.emptyTitle, { query: query.trim() })}
              </p>
              <p className="wiki-empty-hint">{copy.emptyHint}</p>
              <button
                type="button"
                className="wiki-reset-pill"
                onClick={handleReset}
              >
                <RotateCcw size={14} strokeWidth={1.9} aria-hidden="true" />
                <span>{copy.resetFilters}</span>
              </button>
              {quickQueries.length > 0 && (
                <div className="wiki-empty-suggestions">
                  {quickQueries.slice(0, 6).map((term) => (
                    <button
                      key={term}
                      type="button"
                      className="wiki-quick-pill"
                      onClick={() => handleSelectQuick(term)}
                    >
                      {term}
                    </button>
                  ))}
                </div>
              )}
            </div>
          ) : hasQuery ? (
            <section
              className="wiki-panel"
              aria-labelledby="wiki-search-results-heading"
            >
              <header className="wiki-panel-head wiki-panel-head--search">
                <h2 id="wiki-search-results-heading">
                  {interpolate(copy.searchResultsTitle, {
                    query: query.trim(),
                  })}
                </h2>
                <button
                  type="button"
                  className="wiki-clear-pill"
                  onClick={handleReset}
                >
                  {copy.resetFilters}
                </button>
              </header>
              <div className="wiki-list">
                {filteredEntries.map((entry) => (
                  <WikiRow
                    key={entry.id}
                    entry={entry}
                    query={query}
                    showCategory
                    entriesById={entriesById}
                    copy={copy}
                    copiedId={copiedId}
                    highlightedId={highlightedId}
                    onCopyLink={handleCopyLink}
                    onJumpToTerm={handleJumpToTerm}
                  />
                ))}
              </div>
            </section>
          ) : (
            <div className="wiki-sections">
              {groupedSections.map((section) => (
                <section
                  key={section.id}
                  id={`cat-${section.id}`}
                  className="wiki-section"
                  aria-labelledby={`cat-heading-${section.id}`}
                >
                  <header className="wiki-section-head">
                    <h2 id={`cat-heading-${section.id}`}>{section.title}</h2>
                    {section.lead && (
                      <p className="wiki-section-lead">{section.lead}</p>
                    )}
                  </header>
                  <div className="wiki-panel">
                    <div className="wiki-list">
                      {section.items.map((entry) => (
                        <WikiRow
                          key={entry.id}
                          entry={entry}
                          query=""
                          showCategory={false}
                          entriesById={entriesById}
                          copy={copy}
                          copiedId={copiedId}
                          highlightedId={highlightedId}
                          onCopyLink={handleCopyLink}
                          onJumpToTerm={handleJumpToTerm}
                        />
                      ))}
                    </div>
                  </div>
                </section>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
