// The rules that turn the squad, physical and style reads into the pages' sentences: a zone,
// a foot or an age is only given when the numbers clearly say so (docs/calculs 08 § 8).
import test from "node:test";
import assert from "node:assert/strict";
import {
  physicalValue,
  speedZones,
  weightedAge,
} from "../dashboard/frontend/src/services/profile-blocks.js";

const plain = (text) => text.replace(/ | /g, " ");

test("the weighted age needs nine tenths of the minutes and five full matches", () => {
  const ages = [{ age: 24, minutes: 3000 }, { age: 28, minutes: 2000 }, { age: null, minutes: 100 }];
  const value = weightedAge(ages);
  assert.equal(Math.round(value.age * 10) / 10, 26.1);
  assert.equal(weightedAge([{ age: 24, minutes: 3000 }, { age: null, minutes: 2000 }]), null);
  assert.equal(weightedAge([{ age: 24, minutes: 900 }]), null);
});

test("the distance split by pace keeps the rest at zero or more and surfaces walking when tracked", () => {
  const metrics = [{ key: "distance", value: 10500 }, { key: "running", value: 1900 }, { key: "sprinting", value: 230 }];
  assert.deepEqual(speedZones(metrics).map((z) => [z.label, z.value]), [["Sprint", 230], ["Course", 1900], ["Reste de la distance", 8370]]);
  assert.deepEqual(
    speedZones([...metrics, { key: "walking", value: 4000 }]).map((z) => [z.label, z.value]),
    [["Sprint", 230], ["Course", 1900], ["Marche", 4000], ["Reste de la distance", 4370]],
  );
  // When walking + running + sprinting already covers total distance, no zero remainder segment is emitted.
  assert.deepEqual(
    speedZones([{ key: "distance", value: 1000 }, { key: "running", value: 400 }, { key: "sprinting", value: 100 }, { key: "walking", value: 500 }]).map((z) => [z.label, z.value]),
    [["Sprint", 100], ["Course", 400], ["Marche", 500]],
  );
  assert.equal(speedZones([{ key: "distance", value: 100 }, { key: "running", value: 90 }, { key: "sprinting", value: 20 }])[2].value, 0);
  assert.equal(speedZones([{ key: "distance", value: 100 }]), null);
  assert.equal(plain(physicalValue("distance", 10560)), "10,6");
  assert.equal(plain(physicalValue("walking", 4012)), "4 012");
  assert.equal(physicalValue("sprints", null), "—");
});

test("match team physical statistics group under Physique and format in km / m", async () => {
  const { groupedStats, periodStats, statValue } = await import("../dashboard/frontend/src/services/match-data.js");
  const period = {
    period: "All",
    groups: [
      {
        group_name: "Physical",
        items: [
          { key: "physical_metrics_distance_covered", home: "116276", away: "108097", format_type: "distance" },
          { key: "physical_metrics_number_of_sprints", home: "96", away: "97", format_type: "integer" },
          { key: "physical_metrics_running", home: "24904", away: "22307", format_type: "distance" },
          { key: "physical_metrics_sprinting", home: "1731", away: "1702", format_type: "distance" },
          { key: "physical_metrics_walking", home: "41200", away: "39800", format_type: "distance" },
        ],
      },
    ],
  };
  const groups = groupedStats(periodStats(period));
  assert.deepEqual(groups.map((g) => g.title), ["Physique"]);
  assert.deepEqual(
    groups[0].rows.map((r) => [r.label, plain(statValue(r, "home")), plain(statValue(r, "away"))]),
    [
      ["Distance parcourue", "116,3 km", "108,1 km"],
      ["Distance en course", "24,9 km", "22,3 km"],
      ["Distance en sprint", "1 731 m", "1 702 m"],
      ["Distance en marche", "41,2 km", "39,8 km"],
      ["Sprints", "96", "97"],
    ],
  );
});

test("the match load: minutes, starts, rest between matches and the last four weeks", async () => {
  const { matchLoad } = await import("../dashboard/frontend/src/services/profile-blocks.js");
  const rows = [
    { matchId: "m1", date: "2026-09-13", minutes: 90, starter: true, league: "LaLiga" },
    { matchId: "m2", date: "2026-09-16T19:00:00Z", minutes: 75, starter: true, league: "Champions League" },
    { matchId: "m3", date: "2026-09-20", minutes: 20, starter: false, league: "LaLiga" },
    { matchId: "m3", date: "2026-09-20", minutes: 20, starter: false, league: "LaLiga" },
    { matchId: "m4", date: "2026-10-20", minutes: 95, starter: true, league: "LaLiga" },
    { matchId: "m5", date: "2026-10-25", minutes: 0, starter: false, league: "LaLiga" },
  ];
  const load = matchLoad(rows);
  assert.deepEqual(
    [load.matches, load.minutes, load.starts, load.full, load.restMedian, load.shortRest],
    [4, 280, 3, 2, 4, 1],
  );
  // 28 days ending on 20 October: that match alone.
  assert.deepEqual(load.recent, { matches: 1, minutes: 95, until: "2026-10-20" });
  assert.deepEqual(load.games.map((g) => g.rest), [null, 3, 4, 30]);
  assert.equal(matchLoad([{ matchId: "x", date: "2026-09-13", minutes: 90 }]).starts, null);
  assert.equal(matchLoad([]), null);
});
