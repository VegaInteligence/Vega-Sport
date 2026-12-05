// Centralized brand and site URL configuration (OPT-3C).
// Changing this file (or NEXT_PUBLIC_SITE_URL) updates metadata, SEO, OG/report cards, and legal links in one place.

export const DEFAULT_SITE_URL = "https://vegasport.vercel.app";

export function resolveSiteUrl(env = process.env) {
  const raw = typeof env?.NEXT_PUBLIC_SITE_URL === "string" ? env.NEXT_PUBLIC_SITE_URL.trim() : "";
  if (raw) {
    try {
      const parsed = new URL(raw);
      if (parsed.protocol === "https:" || parsed.protocol === "http:") {
        return parsed.origin;
      }
    } catch {}
  }
  return DEFAULT_SITE_URL;
}

export const SITE_URL = resolveSiteUrl();
export const SITE_HOST = (() => {
  try {
    return new URL(SITE_URL).host;
  } catch {
    return "vegasport.vercel.app";
  }
})();

export const BRAND_NAME = "Vega Intelligence";
export const BRAND_SHORT_NAME = "Vega";
export const BRAND_PRODUCT_NAME = "Vega Sport";
export const BRAND_TAGLINE_EN = "Sports Analytics";
export const BRAND_SHARE_IMAGE = "/branding/vega/share-1200x630.jpg";
export const BRAND_TITLE_TEMPLATE = `%s — ${BRAND_NAME}`;
