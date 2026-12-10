import { loadReport, reportQuery } from "../../../src/server/report-data.js";

export const dynamic = "force-dynamic";

/** GET /api/rapport?id=p_…|t_…|m_…[&season=2026/2027]: what the report of a player, a club or a match says.
 * A query the site does not write is refused before any read (400); an id or a season unknown answers 404,
 * the same for everyone a minute. */
export async function GET(request) {
  const query = reportQuery(new URL(request.url), "report");
  if (!query)
    return Response.json(
      { error: "Paramètres invalides." },
      { status: 400, headers: { "Cache-Control": "no-store" } },
    );
  try {
    const report = await loadReport(query.id, { season: query.season });
    if (!report)
      return Response.json(
        { error: "Rapport indisponible." },
        { status: 404, headers: { "Cache-Control": "public, s-maxage=60" } },
      );
    return Response.json(report, {
      headers: {
        "Cache-Control": "public, s-maxage=600, stale-while-revalidate=3600",
      },
    });
  } catch (error) {
    console.error("report failed", query.id, error?.message);
    return Response.json(
      { error: "Rapport momentanément indisponible." },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}
