/**
 * The link of an archived World Cup match's credit (components/WorldCupArchiveMatch.jsx). Its address comes from the
 * API's data (GET /api/worldcup/matches/{key}, credit.url: https://github.com/jfjelstul/worldcup): the page links it
 * only over https to github.com, and names the source without a link otherwise (never a javascript:, data: or other
 * site's address).
 */
export function creditHref(url) {
  if (typeof url !== "string") return null;
  try {
    const u = new URL(url);
    return u.protocol === "https:" &&
      u.hostname === "github.com" &&
      !u.port &&
      !u.username &&
      !u.password
      ? u.href
      : null;
  } catch {
    return null;
  }
}
