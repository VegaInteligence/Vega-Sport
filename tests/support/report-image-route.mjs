// app/api/rapport/image/route.jsx as Next runs it, for the unit tests: compiled with its drawing, fonts and portraits
// stubbed; its report reads (report-data.js) and its language helpers (cards-server.js) are the real ones.
import path from "node:path";
import { compile } from "./render-component.mjs";
import * as reportData from "../../dashboard/frontend/src/server/report-data.js";
import * as reports from "../../dashboard/frontend/src/services/reports.js";
import * as cardsServer from "../../dashboard/frontend/src/i18n/cards-server.js";

/** The route's GET, and `drawn`: what each ImageResponse was asked to draw ({ id, n, lang } of the card). */
export async function compileImageRoute() {
  const drawn = [];
  class ImageResponse extends Response {
    constructor(element, options = {}) {
      super("PNG", { status: 200, headers: { "content-type": "image/png", ...(options.headers || {}) } });
      drawn.push({ element, options });
    }
  }
  const route = await compile("../app/api/rapport/image/route.jsx", {
    "node:fs/promises": { readFile: async () => Buffer.from("font") },
    "node:path": path,
    "next/og": { ImageResponse },
    "../../../../src/server/report-data.js": reportData,
    "../../../../src/server/report-cards.jsx": {
      card: (report, n, images, lang) => ({ id: report.id, n, lang }),
      cardImages: () => [],
      HEIGHT: 1350,
      WIDTH: 1080,
    },
    "../../../../src/i18n/cards-server.js": cardsServer,
    "../../../../src/server/safe-card-image.js": { fetchCardImageDataUrl: async () => null },
    "../../../../src/services/reports.js": reports,
  });
  return { GET: route.GET, drawn };
}
