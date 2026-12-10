/**
 * Pure search, relevance ranking, and accent-insensitive highlighting for the Vega Wiki (/wiki).
 * Kept free of React and server imports so both the interactive client explorer and unit tests share it.
 */

const COMBINING_MARKS = /[\u0300-\u036f]/g;
const PUNCT_SEPARATORS = /[’'`´"«»“”()[\]{},;:!?·•—–\-\u2212\u2260_/\\|+]+/g;

/** Normalize a string for accent-insensitive, case-insensitive matching. */
export function normalizeWikiText(value) {
  return String(value ?? "")
    .normalize("NFD")
    .replace(COMBINING_MARKS, "")
    .replace(/œ/gi, "oe")
    .replace(/æ/gi, "ae")
    .toLowerCase()
    .replace(PUNCT_SEPARATORS, " ")
    .replace(/\s+/g, " ")
    .trim();
}

/** Compact form without spaces or punctuation for shorthand matching (e.g. "xG + xA" -> "xgxa", "ballon d'or" -> "ballondor"). */
export function compactWikiText(value) {
  return normalizeWikiText(value).replace(/\s+/g, "");
}

/** Split a raw user query into normalized search tokens. */
export function tokenizeWikiQuery(rawQuery) {
  const normalized = normalizeWikiText(rawQuery);
  if (!normalized) return [];
  return [...new Set(normalized.split(" ").filter(Boolean))];
}

function fieldHasWord(haystack, token) {
  if (!haystack || !token) return false;
  return ` ${haystack} `.includes(` ${token} `);
}

function fieldHasWordPrefix(haystack, token) {
  if (!haystack || !token) return false;
  return ` ${haystack}`.includes(` ${token}`);
}

/**
 * Score an entry against a raw query. Returns 0 when the entry does not match every query token,
 * or a positive relevance score so exact symbol/title matches rank above prose mentions.
 */
export function rankWikiEntry(entry, rawQuery) {
  const fullQuery = normalizeWikiText(rawQuery);
  if (!fullQuery) return 1;
  const compactQuery = compactWikiText(rawQuery);
  const tokens = tokenizeWikiQuery(rawQuery);
  if (tokens.length === 0) return 1;

  const title = normalizeWikiText(entry.title);
  const notation = normalizeWikiText(entry.notation);
  const aliases = (entry.aliases || []).map(normalizeWikiText).filter(Boolean);
  const summary = normalizeWikiText(entry.summary);
  const howToRead = normalizeWikiText(entry.howToRead);
  const categoryLabel = normalizeWikiText(entry.categoryLabel);
  const where = normalizeWikiText(entry.where);

  const titleCompact = compactWikiText(entry.title);
  const notationCompact = compactWikiText(entry.notation);
  const aliasCompacts = (entry.aliases || []).map(compactWikiText).filter(Boolean);
  const combined = [title, notation, ...aliases, summary, howToRead, where, categoryLabel]
    .filter(Boolean)
    .join(" ");
  const combinedCompact = combined.replace(/\s+/g, "");

  // Every query token must match somewhere (or match as a compact compound query like "fieldtilt" / "ballondor").
  const allTokensPresent = tokens.every((token) => {
    if (token.length === 1) {
      return (
        fieldHasWord(notation, token) ||
        fieldHasWord(title, token) ||
        aliases.some((alias) => fieldHasWord(alias, token))
      );
    }
    return combined.includes(token);
  });
  const compactWholeMatch =
    compactQuery.length >= 2 &&
    (notationCompact === compactQuery ||
      titleCompact === compactQuery ||
      aliasCompacts.includes(compactQuery) ||
      titleCompact.includes(compactQuery) ||
      aliasCompacts.some((alias) => alias.includes(compactQuery)) ||
      combinedCompact.includes(compactQuery));

  if (!allTokensPresent && !compactWholeMatch) return 0;

  let score = 0;

  // Strong full-query boosts
  if (notation === fullQuery || (compactQuery && notationCompact === compactQuery)) score += 140;
  else if (title === fullQuery || (compactQuery && titleCompact === compactQuery)) score += 130;
  else if (aliases.includes(fullQuery) || (compactQuery && aliasCompacts.includes(compactQuery))) {
    score += 115;
  } else if (
    notation.startsWith(fullQuery) ||
    title.startsWith(fullQuery) ||
    (compactQuery && (notationCompact.startsWith(compactQuery) || titleCompact.startsWith(compactQuery)))
  ) {
    score += 95;
  } else if (
    aliases.some(
      (alias) => alias.startsWith(fullQuery) || (compactQuery && compactWikiText(alias).startsWith(compactQuery)),
    )
  ) {
    score += 80;
  } else if (title.includes(fullQuery) || notation.includes(fullQuery)) {
    score += 70;
  } else if (aliases.some((alias) => alias.includes(fullQuery))) {
    score += 55;
  } else if (compactWholeMatch && !allTokensPresent) {
    score += 45;
  }

  // Per-token scoring
  for (const token of tokens) {
    if (fieldHasWord(notation, token) || notation === token) score += 40;
    else if (fieldHasWord(title, token)) score += 34;
    else if (aliases.some((alias) => alias === token || fieldHasWord(alias, token))) score += 28;
    else if (fieldHasWordPrefix(title, token) || fieldHasWordPrefix(notation, token)) score += 24;
    else if (aliases.some((alias) => fieldHasWordPrefix(alias, token))) score += 20;
    else if (title.includes(token) || notation.includes(token)) score += 16;
    else if (aliases.some((alias) => alias.includes(token))) score += 14;
    else if (summary.includes(token)) score += 10;
    else if (howToRead.includes(token)) score += 7;
    else if (where.includes(token) || categoryLabel.includes(token)) score += 5;
  }

  return Math.max(1, score);
}

/**
 * Filter entries by category and optional query.
 * - Without query: keeps the curated catalog order.
 * - With query: sorts by relevance score descending, then curated order.
 */
export function filterWikiEntries(entries, { query = "", category = "all" } = {}) {
  const list = Array.isArray(entries) ? entries : [];
  const hasQuery = Boolean(normalizeWikiText(query));
  const scoped =
    category && category !== "all"
      ? list.filter((entry) => entry.category === category)
      : list;

  if (!hasQuery) return scoped;

  return scoped
    .map((entry, index) => ({
      entry,
      index,
      score: rankWikiEntry(entry, query),
    }))
    .filter((item) => item.score > 0)
    .sort((a, b) => b.score - a.score || a.index - b.index)
    .map((item) => item.entry);
}

/** Count how many entries match the current query within each category. */
export function countWikiByCategory(entries, query = "") {
  const matched = filterWikiEntries(entries, { query, category: "all" });
  const counts = { all: matched.length };
  for (const entry of matched) {
    counts[entry.category] = (counts[entry.category] || 0) + 1;
  }
  return counts;
}

/**
 * Split `text` into safe highlight segments for React rendering, handling accents and case.
 * Single-character tokens are highlighted only on word boundaries to prevent noisy highlighting.
 */
export function splitHighlightSegments(text, rawQuery) {
  const source = String(text ?? "");
  const tokens = tokenizeWikiQuery(rawQuery);
  if (!source || tokens.length === 0) return [{ text: source, match: false }];

  // Build normalized string with source-index mapping for each normalized character.
  let norm = "";
  const starts = [];
  const ends = [];
  let index = 0;
  for (const ch of source) {
    const start = index;
    const end = index + ch.length;
    index = end;
    const folded = ch
      .normalize("NFD")
      .replace(COMBINING_MARKS, "")
      .replace(/œ/gi, "oe")
      .replace(/æ/gi, "ae")
      .toLowerCase();
    for (const unit of folded) {
      norm += unit;
      starts.push(start);
      ends.push(end);
    }
  }

  const isWordChar = (ch) => Boolean(ch && /[\p{L}\p{N}]/u.test(ch));
  const ranges = [];
  for (const token of tokens) {
    if (!token) continue;
    let pos = norm.indexOf(token);
    while (pos !== -1) {
      const endPos = pos + token.length;
      const wholeWordOnly = token.length === 1;
      const boundaryOk =
        !wholeWordOnly ||
        (!isWordChar(norm[pos - 1]) && !isWordChar(norm[endPos]));
      if (boundaryOk && starts[pos] != null && ends[endPos - 1] != null) {
        ranges.push([starts[pos], ends[endPos - 1]]);
      }
      pos = norm.indexOf(token, pos + 1);
    }
  }

  if (ranges.length === 0) return [{ text: source, match: false }];
  ranges.sort((a, b) => a[0] - b[0] || a[1] - b[1]);

  const merged = [ranges[0]];
  for (let i = 1; i < ranges.length; i += 1) {
    const prev = merged[merged.length - 1];
    const curr = ranges[i];
    if (curr[0] <= prev[1]) {
      prev[1] = Math.max(prev[1], curr[1]);
    } else {
      merged.push(curr);
    }
  }

  const segments = [];
  let cursor = 0;
  for (const [start, end] of merged) {
    if (start > cursor) segments.push({ text: source.slice(cursor, start), match: false });
    segments.push({ text: source.slice(start, end), match: true });
    cursor = end;
  }
  if (cursor < source.length) {
    segments.push({ text: source.slice(cursor), match: false });
  }
  return segments;
}
