"use client";
/* Club profile, « Stats avancées » tab: each phase of play read for and
 * against, ranked in the chosen referential. */
import React, { useState } from "react";
import { Segments } from "./UI.jsx";
import { Gauge, PercentileBar } from "./PlayerScoutCharts.jsx";
import { METRICS, PHASES } from "../services/club-scout.js";
import {
  Card,
  Kpis,
  LeaguePlot,
  ExpectedGapTable,
  LeagueTable,
  mixedReferential,
  MetricTable,
  MirrorBars,
  ShotPair,
  SituationTable,
  StyleSpectrum,
  clubStyles as c,
  fmtNum,
  ordinal,
} from "./ClubScoutUI.jsx";
import { seasonTotal, sumKnown } from "../services/club-supported.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  localizeClubMetricLabel,
  localizeClubPhase,
} from "../i18n/details-client.js";
import s from "./ClubScoutAdvanced.module.css";

/** One view of the tab: its blocks stacked, no heading of its own. */
function Section({ children }) {
  return <div className={s.bare}>{children}</div>;
}

export function Synthesis({ dossier }) {
  const { td, lang } = useI18n();
  const self = dossier.self,
    total = dossier.clubs.length;
  return (
    <Section>
      <div className={s.synthesis}>
        <Card
          className={c.grow}
          title={td("club.adv.mapTitle")}
          term="Carte du référentiel"
          text={td("club.adv.mapText")}
        >
          <LeaguePlot
            dossier={dossier}
            fill
            x="xg"
            y="xga"
            invertY
            xLabel={td("club.adv.xgForAxis")}
            yLabel={td("club.adv.xgAgainstAxis")}
            quadrants={[
              [td("club.adv.qSolidSterile"), "top-left"],
              [td("club.adv.qDominates"), "top-right"],
              [td("club.adv.qUnderPressure"), "bottom-left"],
              [td("club.adv.qSpectacular"), "bottom-right"],
            ]}
          />
        </Card>
        <div className={s.phaseGrid}>
          <div className={`${c.card} ${s.gaugeCard}`}>
            <Gauge value={self.vegaIndex ?? 0} label={td("club.hero.vegaIndex")} size={150} />
            <div>
              <strong>
                {td("shared.rankOfTotal", { rank: ordinal(self.vegaRank, lang), total })}
              </strong>
              <p className={c.note}>{td("club.adv.gaugeNote")}</p>
            </div>
          </div>
          {PHASES.map((phase) => {
            const value = self.phases[phase.key];
            const rank =
              value == null
                ? null
                : 1 +
                  dossier.clubs.filter(
                    (club) => (club.phases[phase.key] ?? -1) > value,
                  ).length;
            return (
              <div key={phase.key} className={`${c.card} ${s.phaseTile}`}>
                <span>{localizeClubPhase(phase.key, td, phase.label)}</span>
                <strong>{value ?? "—"}</strong>
                {value != null && <PercentileBar value={value} />}
                <small
                  title={phase.keys
                    .map((key) => localizeClubMetricLabel(key, td, METRICS[key].label))
                    .join(" · ")}
                >
                  {rank
                    ? td("shared.rankOfTotal", { rank: ordinal(rank, lang), total })
                    : td("club.unranked")}
                </small>
              </div>
            );
          })}
        </div>
      </div>
    </Section>
  );
}

export function WithBall({ dossier }) {
  const { td } = useI18n();
  return (
    <Section>
      <Card title={td("club.adv.offProdTitle")} term="Production offensive, pour et contre">
        <MirrorBars
          dossier={dossier}
          rows={[
            { label: td("club.shots.fig.goals"), own: "goalsFor", opp: "goalsAgainst", digits: 2 },
            { label: "xG", own: "xg", opp: "xga", digits: 2 },
            {
              label: td("club.adv.mirror.xgOpen"),
              own: "xgOpen",
              opp: "xgOpenAgainst",
              digits: 2,
            },
            {
              label: td("club.adv.mirror.bigChances"),
              own: "bigChances",
              opp: "bigChancesAgainst",
            },
            { label: td("club.shots.fig.shots"), own: "shots", opp: "shotsAgainst" },
            {
              label: td("club.adv.mirror.sot"),
              own: "shotsOnTarget",
              opp: "shotsOnTargetAgainst",
            },
            {
              label: td("club.adv.mirror.touchesBox"),
              own: "touchesBox",
              opp: "touchesBoxAgainst",
            },
            { label: td("match.passes"), own: "passes", opp: "passesAgainst", digits: 0 },
          ]}
        />
      </Card>
      <div className={c.grid2}>
        <Card
          className={c.grow}
          title={td("club.adv.withBallStyleTitle")}
          term="Manière d’avoir le ballon"
          text={td("club.adv.withBallStyleText")}
        >
          <StyleSpectrum
            dossier={dossier}
            axes={[
              {
                key: "possession",
                low: td("club.axis.possession.low"),
                high: td("club.axis.possession.high"),
              },
              {
                key: "fieldTilt",
                low: td("club.axis.fieldTilt.low"),
                high: td("club.axis.fieldTilt.high"),
              },
              {
                key: "directness",
                low: td("club.axis.directness.low"),
                high: td("club.axis.directness.high"),
              },
              {
                key: "crosses",
                low: td("club.axis.crosses.low"),
                high: td("club.axis.crosses.high"),
              },
            ]}
          />
        </Card>
        <Card className={c.grow} title={td("club.adv.possQualityTitle")} term="Qualité de la possession">
          <MetricTable
            dossier={dossier}
            keys={[
              "passes",
              "passAccuracy",
              "fieldTilt",
              "boxShare",
              "xgOpen",
              "bigChances",
              "xgPerShot",
              "boxShots",
              "touchesBox",
            ]}
          />
        </Card>
      </div>
    </Section>
  );
}

export function WithoutBall({ dossier }) {
  const { td } = useI18n();
  return (
    <Section>
      <div className={c.grid2}>
        <Card
          className={c.grow}
          title={td("club.adv.defStyleTitle")}
          term="Carte des styles défensifs"
          text={td("club.adv.defStyleText")}
        >
          <LeaguePlot
            dossier={dossier}
            x="possession"
            y="ppda"
            invertY
            fill
            yLabel={td("club.style.ppdaAxis")}
            quadrants={[
              [td("club.style.qPressNoBall"), "top-left"],
              [td("club.style.qDomPress"), "top-right"],
              [td("club.style.qLowBlock"), "bottom-left"],
              [td("club.style.qPatientPoss"), "bottom-right"],
            ]}
          />
        </Card>
        <Card title={td("club.adv.withoutBallTitle")} term="Indicateurs sans ballon">
          <MetricTable
            dossier={dossier}
            keys={[
              "ppda",
              "defActions",
              "duels",
              "aerials",
              "fouls",
              "xga",
              "shotsAgainst",
              "bigChancesAgainst",
              "touchesBoxAgainst",
              "cleanSheets",
            ]}
          />
        </Card>
      </div>
    </Section>
  );
}

// Unknown as soon as one category's xG is (a bucket with a shot without xG has none).
const setXg = (side) =>
  sumKnown(["corner", "setPiece", "freeKick"].map((k) => side[k].xg));

export function SetPieces({ dossier }) {
  const { td, locale } = useI18n();
  const p = dossier.shotsAll;
  const fast = p.for.fastBreak,
    fastAgainst = p.against.fastBreak;
  const setFor = ["corner", "setPiece", "freeKick"].reduce(
    (t, k) => t + p.for[k].goals,
    0,
  );
  const setAgainst = ["corner", "setPiece", "freeKick"].reduce(
    (t, k) => t + p.against[k].goals,
    0,
  );
  return (
    <Section>
      <Kpis
        items={[
          [
            td("club.adv.fastBreakShots"),
            `${fast.shots} – ${fastAgainst.shots}`,
            td("club.hero.forAgainst"),
            undefined,
            "Contre-attaques : tirs",
          ],
          [
            td("club.adv.fastBreakGoals"),
            `${fast.goals} – ${fastAgainst.goals}`,
            `${fmtNum(fast.xg, 1, false, locale)} – ${fmtNum(fastAgainst.xg, 1, false, locale)} xG`,
            undefined,
            "Contre-attaques : buts",
          ],
          [
            td("club.adv.setPieceGoalsNoPen"),
            `${setFor} – ${setAgainst}`,
            td("club.adv.setPieceTypes"),
            undefined,
            "Buts sur CPA (hors penalty)",
          ],
          [
            td("club.adv.penalties"),
            `${p.for.penalty.goals}/${p.for.penalty.shots} – ${p.against.penalty.goals}/${p.against.penalty.shots}`,
            td("club.adv.penaltiesNote"),
            undefined,
            "Penalties",
          ],
        ]}
      />
      <div className={c.grid2}>
        <Card
          className={c.grow}
          title={td("club.adv.shotSitTitle")}
          term="Situations de tir"
          text={td("club.adv.shotSitText")}
        >
          <SituationTable profile={p} />
          <p className={c.note}>
            {td("club.adv.setShareNote", {
              share: fmtNum(dossier.self.values.setShare, 0, false, locale),
              median: fmtNum(dossier.stats.setShare?.median, 0, false, locale),
              forXg: fmtNum(sumKnown([fast.xg, setXg(p.for)]), 1, false, locale),
              againstXg: fmtNum(sumKnown([fastAgainst.xg, setXg(p.against)]), 1, false, locale),
            })}
          </p>
        </Card>
        <Card
          title={td("club.adv.setPiecesForAgainstTitle")}
          term="Coups de pied arrêtés, pour et contre"
          text={td("club.adv.inLeaguePerMatch")}
        >
          <MirrorBars
            dossier={dossier}
            rows={[
              {
                label: td("club.adv.mirror.xgSet"),
                own: "xgSet",
                opp: "xgSetAgainst",
                digits: 2,
              },
              { label: td("club.adv.mirror.corners"), own: "corners", opp: "cornersAgainst" },
            ]}
          />
          <div style={{ marginTop: 16 }}>
            <MetricTable
              dossier={dossier}
              keys={["setShare", "xgSet", "xgSetAgainst"]}
            />
          </div>
        </Card>
      </div>
    </Section>
  );
}

/** Up or down only for a known, non-zero total. */
const toneOf = (value) =>
  Number.isFinite(value) ? (value >= 0 ? "up" : "down") : undefined;

export function Finishing({ dossier }) {
  const { td, lang, locale } = useI18n();
  const self = dossier.self;
  const pctSep = lang === "fr" ? " %" : "%";
  // Season totals on each indicator's own matches (club-supported.js), not mean × every match.
  const finishing = seasonTotal(self, "finishing").value,
    placement = seasonTotal(self, "placement").value,
    keeper = seasonTotal(self, "keeper").value;
  return (
    <Section>
      <Kpis
        items={[
          [
            td("club.adv.goalsMinusXg"),
            fmtNum(finishing, 1, true, locale),
            td("shared.rankOfTotal", {
              rank: ordinal(self.ranks.finishing, lang),
              total: dossier.clubs.length,
            }),
            toneOf(finishing),
            "Buts − xG",
          ],
          [
            td("club.adv.shotQuality"),
            fmtNum(placement, 1, true, locale),
            td("club.adv.xgotMinusXgSeason"),
            toneOf(placement),
            "Qualité de frappe",
          ],
          [
            td("club.adv.goalsPrevented"),
            fmtNum(keeper, 1, true, locale),
            td("shared.rankOfTotal", {
              rank: ordinal(self.ranks.keeper, lang),
              total: dossier.clubs.length,
            }),
            toneOf(keeper),
            "Buts évités (gardien)",
          ],
          [
            td("club.adv.conversion"),
            Number.isFinite(self.values.conversion)
              ? `${fmtNum(self.values.conversion, 1, false, locale)}${pctSep}`
              : "—",
            td("club.adv.goalsPerShots"),
            undefined,
            "Conversion",
          ],
        ]}
      />
      <div className={c.stack}>
        <Card
          title={td("club.adv.bothBoxesTitle")}
          term="Efficacité des deux surfaces"
          text={td("club.adv.bothBoxesText")}
        >
          <LeaguePlot
            dossier={dossier}
            x="finishing"
            y="keeper"
            xLabel={td("club.adv.goalsMinusXgAxis")}
            yLabel={td("club.adv.goalsPreventedAxis")}
            ratio="21 / 8"
            quadrants={[
              [td("club.adv.qDecisiveKeeper"), "top-left"],
              [td("club.adv.qEfficientEverywhere"), "top-right"],
              [td("club.adv.qUnderperforming"), "bottom-left"],
              [td("club.adv.qClinicalAttack"), "bottom-right"],
            ]}
          />
        </Card>
        <Card title={td("club.matches.shotMapsTitle")} term="Cartes des tirs" text={td("club.matches.allComps")}>
          <ShotPair profile={dossier.shotsAll} />
        </Card>
      </div>
    </Section>
  );
}

export function Standings({ dossier }) {
  const { td } = useI18n();
  const [sort, setSort] = useState("points");
  if (mixedReferential(dossier))
    return (
      <Section>
        <Card
          title={td("club.adv.gapTableTitle")}
          term="Écart aux points attendus, par match"
          text={td("club.adv.gapTableText")}
        >
          <ExpectedGapTable dossier={dossier} />
        </Card>
      </Section>
    );
  return (
    <Section>
      <Card
        title={
          sort === "xpts" ? td("club.adv.xptsStandingsTitle") : td("club.adv.standingsTitle")
        }
        term={sort === "xpts" ? "Classement aux points attendus" : "Classement"}
        action={
          <Segments
            label={td("club.adv.standingsOrderAria")}
            value={sort}
            onChange={setSort}
            items={[
              ["points", td("club.adv.orderPoints")],
              ["xpts", td("club.adv.orderXpts")],
            ]}
          />
        }
      >
        <LeagueTable dossier={dossier} sort={sort} />
      </Card>
    </Section>
  );
}
