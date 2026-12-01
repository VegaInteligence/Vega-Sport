import LegalPage, { legalMetadata } from "../../../../../src/views/LegalPage.jsx";
import { terms } from "../../../../../src/content/legal-terms.jsx";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../../../../../src/i18n/config.js";

export const revalidate = 3600;

export async function generateMetadata({ params }) {
  const lang = normalizeLanguage((await params)?.lang) || DEFAULT_LANGUAGE;
  return legalMetadata(terms, lang);
}

export default async function Page({ params }) {
  const lang = normalizeLanguage((await params)?.lang) || DEFAULT_LANGUAGE;
  return <LegalPage page={terms} lang={lang} />;
}
