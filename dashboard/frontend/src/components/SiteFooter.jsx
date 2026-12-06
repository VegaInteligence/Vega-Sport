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
  const groups = [
    {
      key: "explore",
      title: t("footer.explore"),
      links: [
        [t("nav.home"), "/"],
        [t("nav.competitions"), "/competitions/"],
        [t("nav.clubs"), "/clubs/"],
        [t("nav.calendar"), "/matchs/"],
      ],
    },
    {
      key: "players",
      title: t("footer.players"),
      links: [
        [t("footer.performance"), "/joueurs/"],
        [t("nav.playerRanking"), "/classement-joueurs/"],
        [t("nav.powerRanking"), "/power-ranking/"],
      ],
    },
    {
      // Static public pages (Wiki + LegalPage): one address each, never carrying
      // the season or focus parameters that football pages keep in their links.
      key: "info",
      title: t("footer.info"),
      plain: true,
      links: [
        [t("footer.wiki"), "/wiki/"],
        [t("footer.privacy"), "/confidentialite/"],
        [t("footer.terms"), "/conditions-utilisation/"],
        [t("footer.sales"), "/conditions-generales-de-vente/"],
      ],
      // Reopens the consent banner (Consent.jsx) and opens the site-wide language switcher (#111).
      after: [
        <ConsentSettingsLink key="cookies" />,
        <LanguagePicker key="language" variant="footer" />,
      ],
    },
  ];
  return (
    <footer className="site-footer" aria-label={t("footer.aria")}>
      <div className="site-footer-inner">
        <div className="site-footer-main">
          <div className="site-footer-identity">
            <Link
              className="site-footer-home"
              href={href("/")}
              prefetch={false}
              aria-label={t("nav.brandAria")}
            >
              <StatarenaLogo
                className="site-footer-logo"
                width={105}
                height={56}
                loading="lazy"
              />
            </Link>
          </div>
          {groups.map((group) => (
            <nav
              className="site-footer-column"
              aria-label={group.title}
              key={group.key}
            >
              <h2>{group.title}</h2>
              <ul>
                {group.links.map(([label, destination]) => {
                  const external = destination.startsWith("https:");
                  const target =
                    external || group.plain ? destination : href(destination);
                  return (
                    <li key={destination}>
                      <Link
                        href={target}
                        prefetch={false}
                        aria-current={
                          !external &&
                          path?.replace(/\/$/, "") ===
                            destination.replace(/\/$/, "")
                            ? "page"
                            : undefined
                        }
                        {...(external
                          ? { target: "_blank", rel: "noreferrer" }
                          : {})}
                      >
                        {label}
                      </Link>
                    </li>
                  );
                })}
                {group.after?.map((node) => (
                  <li key={node.key}>{node}</li>
                ))}
              </ul>
            </nav>
          ))}
        </div>
      </div>
    </footer>
  );
}
