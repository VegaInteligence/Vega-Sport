import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { ImageResponse } from "next/og";
import {
  prepareEntityBootstrap,
  resolveEntityId,
} from "../../../src/server/entity-bootstrap.js";
import {
  HEIGHT,
  WIDTH,
  ogCard,
  ogCardImages,
} from "../../../src/server/og-cards.jsx";
import { requestCardLanguage } from "../../../src/i18n/cards-server.js";

export const dynamic = "force-dynamic";

const FONTS = [
  ["inter-latin-400-normal", 400],
  ["inter-latin-700-normal", 700],
  ["inter-latin-ext-400-normal", 400],
  ["inter-latin-ext-700-normal", 700],
  ["inter-cyrillic-400-normal", 400],
  ["inter-cyrillic-700-normal", 700],
];

let fonts;
async function loadFonts() {
  const read = async (file) => {
    for (const folder of ["src/server/fonts", "frontend/src/server/fonts"]) {
      try {
        return await readFile(join(process.cwd(), folder, `${file}.woff`));
      } catch {}
    }
    throw new Error(`font ${file} not found`);
  };
  fonts ??= Promise.all(
    FONTS.map(async ([file, weight]) => ({
      name: "Inter",
      weight,
      style: "normal",
      data: await read(file),
    })),
  );
  return fonts;
}

const IMAGE_TYPES = /^image\/(?:png|jpeg|webp|gif|svg\+xml)$/;
async function dataUrl(url) {
  if (!url || !url.startsWith("https://")) return null;
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(3000) });
    const type = (response.headers.get("content-type") || "").split(";")[0].trim();
    if (!response.ok || !IMAGE_TYPES.test(type)) return null;
    const bytes = Buffer.from(await response.arrayBuffer());
    if (bytes.length > 2_000_000) return null;
    const sharp = (await import("sharp")).default;
    const png = await sharp(bytes)
      .resize(320, 320, { fit: "inside", withoutEnlargement: true })
      .png()
      .toBuffer();
    return `data:image/png;base64,${png.toString("base64")}`;
  } catch {
    return null;
  }
}

/** GET /api/og?kind=player|club|match&id=…[&season=…]: 1200 × 630 landscape Open Graph PNG. */
export async function GET(request) {
  const params = new URL(request.url).searchParams;
  const kind = params.get("kind");
  if (!["player", "club", "match"].includes(kind)) {
    return new Response("Paramètre kind invalide.", { status: 400 });
  }
  const id = resolveEntityId(kind, params.get("id"));
  if (!id) {
    return new Response("Identifiant invalide.", { status: 400 });
  }
  try {
    const bootstrap = await prepareEntityBootstrap(kind, params, undefined, Date.now(), {
      timeoutMs: 4000,
    });
    if (!bootstrap?.entityReady) {
      return new Response("Fiche introuvable.", {
        status: 404,
        headers: { "Cache-Control": "public, s-maxage=60" },
      });
    }
    const urls = [...new Set(ogCardImages(kind, bootstrap.entityReady))];
    const [loaded, fontData] = await Promise.all([
      Promise.all(urls.map(dataUrl)),
      loadFonts(),
    ]);
    const images = Object.fromEntries(
      urls.map((url, i) => [url, loaded[i]]).filter(([, data]) => data),
    );
    const lang = requestCardLanguage(request);
    const cacheControl =
      !params.get("lang") && lang !== "fr"
        ? "private, max-age=300"
        : "public, s-maxage=3600, stale-while-revalidate=86400";
    return new ImageResponse(ogCard(kind, bootstrap.entityReady, images, lang), {
      width: WIDTH,
      height: HEIGHT,
      fonts: fontData,
      headers: {
        "Cache-Control": cacheControl,
      },
    });
  } catch (error) {
    console.error("og image failed", kind, id, error?.message);
    return new Response("Image momentanément indisponible.", {
      status: 502,
      headers: { "Cache-Control": "no-store" },
    });
  }
}
