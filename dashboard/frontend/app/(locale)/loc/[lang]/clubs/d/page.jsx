import "../../../../../../src/research.css";
import "../../../../../../src/club-profile.css";
import Page from "../../../../../../src/views/ClubsPage.jsx";
import {
  buildDynamicEntityMetadata,
  renderEntityRoute,
} from "../../../../../../src/server/entity-route.jsx";

const first = (value) => (Array.isArray(value) ? value[0] : value) || "";

export async function generateMetadata({ params, searchParams }) {
  return buildDynamicEntityMetadata("club", params, searchParams);
}

export default async function ClubDynamicPage({ params, searchParams }) {
  const [resolved, values] = await Promise.all([params, searchParams]);
  return renderEntityRoute("club", Page, {
    lang: resolved?.lang,
    id: first(values?.id),
    season: first(values?.season),
    v: first(values?.v),
  });
}
