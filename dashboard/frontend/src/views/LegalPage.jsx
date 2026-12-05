// The legal pages (/confidentialite, /conditions-utilisation, /conditions-generales-de-vente): a night banner with the title, « En bref », the
// Sommaire and the numbered sections. The text lives in src/content/legal-*.jsx; this view only lays it out.
// A server component: the whole page is in the server's HTML; only the Sommaire's marking runs in the browser.
import "../legal.css";
import Link from "next/link";
import { ArrowRight } from "lucide-react";
import AccountArt from "../components/AccountArt.jsx";
import LegalShell from "../components/LegalShell.jsx";
import LegalToc from "../components/LegalToc.jsx";
import { LegalAsterisk, frenchText, typeset } from "../components/Legal.jsx";
import {
  missingLegalFields,
  missingSaleFields,
} from "../content/legal-identity.js";
import { DEFAULT_LANGUAGE } from "../i18n/config.js";
import {
  formatLegalDate,
  legalChrome,
  legalPageCopy,
  legalSiblingTitle,
} from "../i18n/legal-server.js";

import { SITE_URL as SITE } from "../brand-config.js";

/** The page's metadata: title, description, canonical (the bare address, the one given to Google). */
export function legalMetadata(page, lang = DEFAULT_LANGUAGE) {
  const localized = legalPageCopy(page.path, lang);
  const title = localized ? localized.title : frenchText(page.title),
    description = localized ? localized.description : frenchText(page.description);
  return {
    title,
    description,
    alternates: { canonical: page.path },
    openGraph: {
      title,
      description,
      url: `${SITE}${page.path}`,
      type: "article",
    },
  };
}

export default function LegalPage({ page: source, lang = DEFAULT_LANGUAGE }) {
  const chrome = legalChrome(lang);
  const localized = legalPageCopy(source.path, lang);
  // The text as written in src/content, set in French typography (Legal.jsx); chrome, metadata and summary facts are localized server-side.
  const page = {
    ...source,
    title: localized ? localized.title : frenchText(source.title),
    intro: localized?.intro ? localized.intro : typeset(source.intro),
    siblings: source.siblings.map((sibling) => ({
      ...sibling,
      title:
        lang === "fr"
          ? frenchText(sibling.title)
          : legalSiblingTitle(sibling.path, frenchText(sibling.title), lang),
    })),
    facts: (source.facts || []).map((fact, index) => ({
      ...fact,
      label: localized?.facts?.[index]?.[0] || frenchText(fact.label),
      value: localized?.facts?.[index]?.[1] || frenchText(fact.value),
    })),
    sections: source.sections.map((section) => ({
      ...section,
      title: frenchText(section.title),
      short: section.short && frenchText(section.short),
      body: typeset(section.body),
    })),
  };
  const numbers = new Map(
    page.sections.map((section, index) => [section.id, index + 1]),
  );
  const items = page.sections.map((section) => ({
    id: section.id,
    number: numbers.get(section.id),
    // The Sommaire takes the short form of a long title.
    title: section.short || section.title,
  }));
  // The sales terms (`saleFields`) also wait for their own facts: SIRET, VAT, mediator, prices.
  const provisional =
    missingLegalFields().length > 0 ||
    (source.saleFields && missingSaleFields().length > 0);
  return (
    <LegalShell path={page.path} lang={lang}>
      <article className="legal">
        <header className="legal-hero">
          <AccountArt className="legal-art" />
          <div className="legal-hero-copy">
            <h1 className="legal-title">
              {page.title}
              <LegalAsterisk />
            </h1>
            {page.intro && <p className="legal-intro">{page.intro}</p>}
            <p className="legal-meta">
              <span>
                {chrome.updatedOn}{" "}
                <time dateTime={page.updated}>
                  {formatLegalDate(page.updated, lang)}
                </time>
              </span>
              {page.siblings.map((sibling) => (
                <Link prefetch={false}
                  key={sibling.path}
                  className="legal-sibling"
                  href={sibling.path}
                >
                  {sibling.title}
                  <ArrowRight size={15} strokeWidth={1.8} aria-hidden="true" />
                </Link>
              ))}
            </p>
          </div>
        </header>

        {provisional && (
          <p className="legal-provisional" data-legal-provisional="">
            {chrome.provisional}
          </p>
        )}

        {page.facts.length > 0 && (
          <section className="legal-facts" aria-labelledby="legal-facts-title">
            <h2 id="legal-facts-title" className="legal-facts-title">
              {chrome.inBrief}
            </h2>
            <ul
              data-count={page.facts.length}
              style={{ "--facts": page.facts.length }}
            >
              {page.facts.map(({ icon: Glyph, label, value, section }) => (
                <li key={label}>
                  <a href={`#${section}`}>
                    <span className="legal-fact-head">
                      {Glyph && (
                        <Glyph size={18} strokeWidth={1.6} aria-hidden="true" />
                      )}
                      <span className="legal-fact-label">{label}</span>
                      <span className="legal-fact-ref">
                        {numbers.get(section)}
                      </span>
                    </span>
                    <span className="legal-fact-value">{value}</span>
                  </a>
                </li>
              ))}
            </ul>
          </section>
        )}

        {chrome.referenceNotice && (
          <p className="legal-provisional" data-legal-language-notice="">
            {chrome.referenceNotice}
          </p>
        )}

        <div className="legal-body">
          <LegalToc items={items} />
          <div className="legal-text">
            {page.sections.map((section) => (
              <section
                key={section.id}
                className="legal-section"
                aria-labelledby={section.id}
              >
                <h2 id={section.id} data-legal-section="">
                  <span className="legal-num">{numbers.get(section.id)}</span>
                  <span className="legal-heading">{section.title}</span>
                </h2>
                <div className="legal-prose">{section.body}</div>
              </section>
            ))}
          </div>
        </div>
      </article>
    </LegalShell>
  );
}
