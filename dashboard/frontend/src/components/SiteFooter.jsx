"use client";
import Link from "next/link";
import StatarenaLogo from "./StatarenaLogo.jsx";
import ConsentSettingsLink from "./ConsentSettingsLink.jsx";
import LanguagePicker from "./LanguagePicker.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

/** Pages without the football context (404, error) link to plain paths. */
const plainHref = (page) => page;

export default function SiteFooter({ href = plainHref, path }) {
  const { t } = useI18n();
  const currentPath = path?.replace(/\/$/, "");
  const links = [
    [t("footer.wiki"), "/wiki/"],
    [t("footer.terms"), "/conditions-utilisation/"],
    [t("footer.privacy"), "/confidentialite/"],
  ];

  return (
    <footer className="site-footer" aria-label={t("footer.aria")}>
      <div className="site-footer-inner">
        <div className="site-footer-brand">
          <Link
            className="site-footer-home"
            href={href("/")}
            prefetch={false}
            aria-label={t("nav.brandAria")}
          >
            <StatarenaLogo
              className="site-footer-logo"
              width={72}
              height={38}
              loading="lazy"
            />
          </Link>
          <p className="site-footer-tagline">{t("footer.tagline")}</p>
        </div>
        <nav className="site-footer-nav" aria-label={t("footer.info")}>
          <ul className="site-footer-links">
            {links.map(([label, destination]) => (
              <li key={destination}>
                <Link
                  href={destination}
                  prefetch={false}
                  aria-current={
                    currentPath === destination.replace(/\/$/, "")
                      ? "page"
                      : undefined
                  }
                >
                  {label}
                </Link>
              </li>
            ))}
            <li>
              <ConsentSettingsLink />
            </li>
            <li className="site-footer-lang">
              <LanguagePicker variant="footer" />
            </li>
          </ul>
        </nav>
      </div>
    </footer>
  );
}
