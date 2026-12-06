import "../../../../../../../src/research.css";
import "../../../../../../../src/club-profile.css";
import Page from "../../../../../../../src/views/ClubsPage.jsx";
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
  return buildStaticEntityMetadata("club", params);
}

export default async function ClubEntityPage({ params }) {
  const { lang, id } = await params;
  return renderEntityRoute("club", Page, { lang, id });
}
