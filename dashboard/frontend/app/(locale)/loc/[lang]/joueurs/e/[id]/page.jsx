import "../../../../../../../src/research.css";
import Page from "../../../../../../../src/views/PlayersPage.jsx";
import {
  buildStaticEntityMetadata,
  renderEntityRoute,
} from "../../../../../../../src/server/entity-route.jsx";

export const dynamic = "force-static";
export const revalidate = 120;
export const dynamicParams = true;

export function generateStaticParams() {
  return [];
}

export async function generateMetadata({ params }) {
  return buildStaticEntityMetadata("player", params);
}

export default async function PlayerEntityPage({ params }) {
  const { lang, id } = await params;
  return renderEntityRoute("player", Page, { lang, id });
}
