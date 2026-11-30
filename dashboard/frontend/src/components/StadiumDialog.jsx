"use client";
import React, { useState } from "react";
import { stadiumPath } from "../services/api-routes.js";
import { Modal, AsyncState } from "./UI.jsx";
import { useResource, json } from "../services/resources.js";
import StadiumMap from "./StadiumMap.jsx";
import ApiImage from "./ApiImage.jsx";
import { apiUrl } from "../data-url.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  formatLocalizedDate,
  localizeStadiumPlan,
} from "../i18n/details-client.js";

function stadiumDate(value, locale, td) {
  if (!value) return td("club.facts.notSpecifiedFem");
  const match = /^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$/.exec(value);
  if (!match) return td("club.facts.notSpecifiedFem");
  const options = { year: "numeric", timeZone: "UTC" };
  if (match[2]) options.month = "long";
  if (match[3]) options.day = "numeric";
  return formatLocalizedDate(
    new Date(
      Date.UTC(
        Number(match[1]),
        Number(match[2] || 1) - 1,
        Number(match[3] || 1),
      ),
    ),
    locale,
    options,
  );
}

function PlanImage({ plan }) {
  const { td } = useI18n();
  const [failed, setFailed] = useState(false);
  if (failed) {
    return (
      <p className="stadium-plan-unavailable" role="status">
        {td("stadium.previewUnavailable")}{" "}
        <a href={plan.url} target="_blank" rel="noopener noreferrer">
          {td("stadium.visitOfficial")}
        </a>
      </p>
    );
  }
  return (
    <a
      className="stadium-plan-image-link"
      href={apiUrl(`/api/assets?url=${encodeURIComponent(plan.imageUrl)}`)}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={td("stadium.enlargePlanAria")}
    >
      <ApiImage
        className="stadium-plan-image"
        src={apiUrl(`/api/assets?url=${encodeURIComponent(plan.imageUrl)}`)}
        alt={td("stadium.planAlt")}
        loading="lazy"
        onError={() => setFailed(true)}
      />
    </a>
  );
}

function StadiumPlans({ plans }) {
  const { td } = useI18n();
  return (
    <section className="stadium-plans">
      <h3>{td("stadium.officialPlans")}</h3>
      {plans.length ? (
        <>
          <p>{td("stadium.plansSubtitle")}</p>
          <ul className="stadium-plan-list">
            {plans.map((rawPlan) => {
              const plan = localizeStadiumPlan(rawPlan, td);
              return (
                <li key={plan.url}>
                  {plan.embedded || plan.imageUrl ? (
                    <div className="stadium-embedded-plan">
                      <div className="stadium-embedded-heading">
                        <div className="stadium-plan-copy">
                          <strong>{plan.title}</strong>
                          <small>{plan.detail}</small>
                        </div>
                        <div className="stadium-embedded-actions">
                          <a
                            href={plan.imageUrl || plan.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {td("stadium.openLarge")} <span aria-hidden="true">↗</span>
                          </a>
                        </div>
                      </div>
                      {plan.imageUrl ? (
                        <PlanImage plan={plan} />
                      ) : (
                        <iframe
                          className="stadium-official-frame"
                          src={plan.url}
                          title={plan.title}
                          loading="lazy"
                          referrerPolicy="no-referrer"
                          allow={
                            plan.allowGeolocation ? "geolocation" : undefined
                          }
                          allowFullScreen
                        />
                      )}
                    </div>
                  ) : (
                    <a
                      className="stadium-plan-link"
                      href={plan.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      aria-label={td("stadium.openNewTabAria", { title: plan.title })}
                    >
                      <span className="stadium-plan-format">{plan.format}</span>
                      <span className="stadium-plan-copy">
                        <strong>{plan.title}</strong>
                        <small>{plan.detail}</small>
                      </span>
                      <span className="stadium-plan-open">
                        {td("stadium.open")} <span aria-hidden="true">↗</span>
                      </span>
                    </a>
                  )}
                </li>
              );
            })}
          </ul>
          <p>{td("stadium.sectorsNote")}</p>
        </>
      ) : (
        <p>{td("stadium.noPlan")}</p>
      )}
    </section>
  );
}

export default function StadiumDialog({ name, id, clubId, onClose }) {
  const { td, locale, formatNumber } = useI18n();
  const resource = useResource(
    `stadium:${clubId || "unknown"}`,
    () => json(stadiumPath(clubId)),
    Boolean(id && clubId),
  );
  return (
    <Modal title={name} onClose={onClose} className="stadium-dialog">
      {!id ? (
        <p>{td("stadium.noDetails")}</p>
      ) : (
        <AsyncState resource={resource}>
          {(stadium) => (
            <>
              <StadiumPlans plans={stadium.plans || []} />
              <div className="stadium-overview">
                <div className="stadium-capacity">
                  <span>{td("stadium.maxCapacity")}</span>
                  <strong>
                    {stadium.capacity == null
                      ? td("club.facts.notSpecifiedFem")
                      : formatNumber(stadium.capacity)}
                  </strong>
                  {stadium.capacity != null && <span>{td("stadium.seats")}</span>}
                  {stadium.capacityAsOf && (
                    <small>
                      {td("stadium.asOfDate", {
                        date: stadiumDate(stadium.capacityAsOf, locale, td),
                      })}
                    </small>
                  )}
                </div>
                <dl className="stadium-dates">
                  <div>
                    <dt>{td("stadium.created")}</dt>
                    <dd>{stadiumDate(stadium.created, locale, td)}</dd>
                  </div>
                  <div>
                    <dt>{td("stadium.opened")}</dt>
                    <dd>{stadiumDate(stadium.opened, locale, td)}</dd>
                  </div>
                </dl>
              </div>
              <p className="stadium-capacity-note">{td("stadium.capacityNote")}</p>
              <section className="stadium-location">
                <div className="stadium-location-heading">
                  <div>
                    <h3>{td("stadium.around3d")}</h3>
                    <p>{td("stadium.explore3d")}</p>
                  </div>
                </div>
                {stadium.coordinates ? (
                  <>
                    <StadiumMap name={name} coordinates={stadium.coordinates} />
                    <p className="stadium-map-note">{td("stadium.volumesNote")}</p>
                  </>
                ) : (
                  <p className="stadium-map-empty">{td("stadium.noCoords")}</p>
                )}
              </section>
            </>
          )}
        </AsyncState>
      )}
    </Modal>
  );
}
