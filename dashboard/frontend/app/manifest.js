import { BRAND_NAME, BRAND_SHORT_NAME } from "../src/brand-config.js";

export default function manifest() {
  return {
    name: BRAND_NAME,
    short_name: BRAND_SHORT_NAME,
    start_url: "/",
    display: "standalone",
    background_color: "#0E0F12",
    theme_color: "#0E0F12",
    icons: [
      {
        src: "/api/vega-image?kind=icon&size=192",
        sizes: "192x192",
        type: "image/png",
        purpose: "any maskable",
      },
      {
        src: "/api/vega-image?kind=icon&size=512",
        sizes: "512x512",
        type: "image/png",
        purpose: "any maskable",
      },
    ],
  };
}
