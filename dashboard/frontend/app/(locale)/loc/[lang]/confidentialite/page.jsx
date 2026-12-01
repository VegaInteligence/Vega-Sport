import LegalPage, { legalMetadata } from "../../../../../src/views/LegalPage.jsx";
import { privacy } from "../../../../../src/content/legal-privacy.jsx";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../../../../../src/i18n/config.js";

export const revalidate = 3600;

export async function generateMetadata({ params }) {
  const lang = normalizeLanguage((await params)?.lang) || DEFAULT_LANGUAGE;
  return legalMetadata(privacy, lang);
}

export default async function Page({ params }) {
  const lang = normalizeLanguage((await params)?.lang) || DEFAULT_LANGUAGE;
  return <LegalPage page={privacy} lang={lang} />;
}
