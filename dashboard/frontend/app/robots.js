import { SITE_URL } from "../src/server/seo.js";

export default function robots() {
  return {
    rules: [
      {
        userAgent: "*",
        allow: "/",
        disallow: ["/api/", "/compte", "/connexion", "/rapport", "/data/"],
      },
    ],
    sitemap: `${SITE_URL}/sitemap.xml`,
  };
}
