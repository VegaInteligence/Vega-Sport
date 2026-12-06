"use client";
/* A detail page's usual actions as top-bar icons (GH #422; TopBarActions.jsx says where they are drawn). Kept apart
 * from TopBarActions.jsx so the top bar, on every page, does not load the research buttons. */
import Link from "next/link";
import Icon from "./Icon.jsx";
import TopBarActions from "./TopBarActions.jsx";
import { BookmarkButton, ComparePlayerButton } from "./ResearchUI.jsx";

/**
 * A detail page's usual actions, as top-bar icons: its bookmark (the props of BookmarkButton), a player's
 * compare toggle (the props of ComparePlayerButton), its report (`{ href, label }`).
 */
export default function TopBarDetailActions({ bookmark, compare, report }) {
  return (
    <TopBarActions>
      {bookmark && <BookmarkButton {...bookmark} compact />}
      {compare && <ComparePlayerButton {...compare} compact />}
      {report && (
        <Link
          prefetch={false}
          className="icon-button topbar-report"
          href={report.href}
          aria-label={report.label}
          title={report.label}
        >
          <Icon name="report" />
        </Link>
      )}
    </TopBarActions>
  );
}
