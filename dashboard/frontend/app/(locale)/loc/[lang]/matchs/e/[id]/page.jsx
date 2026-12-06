import "../../../../../../../src/match-analysis.css";
import "../../../../../../../src/research.css";
import "../../../../../../../src/competition-selector.css";
import Page from "../../../../../../../src/views/MatchesPage.jsx";
import {
  buildStaticEntityMetadata,
  renderEntityRoute,
} from "../../../../../../../src/server/entity-route.jsx";

export const dynamic = "force-static";
export const revalidate = 300;
export const dynamicParams = true;

export function generateStaticParams() {
  return [];
}

export async function generateMetadata({ params }) {
  return buildStaticEntityMetadata("match", params);
}

export default async function MatchEntityPage({ params }) {
  const { lang, id } = await params;
  return renderEntityRoute("match", Page, { lang, id });
}
