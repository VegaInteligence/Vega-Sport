import "../../../../../../src/match-analysis.css";
import "../../../../../../src/research.css";
import "../../../../../../src/competition-selector.css";
import Page from "../../../../../../src/views/MatchesPage.jsx";
import {
  buildDynamicEntityMetadata,
  renderEntityRoute,
} from "../../../../../../src/server/entity-route.jsx";

const first = (value) => (Array.isArray(value) ? value[0] : value) || "";

export async function generateMetadata({ params, searchParams }) {
  return buildDynamicEntityMetadata("match", params, searchParams);
}

export default async function MatchDynamicPage({ params, searchParams }) {
  const [resolved, values] = await Promise.all([params, searchParams]);
  return renderEntityRoute("match", Page, {
    lang: resolved?.lang,
    id: first(values?.id),
    season: first(values?.season),
    v: first(values?.v),
  });
}
