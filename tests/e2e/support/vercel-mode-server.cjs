// Next.js as Vercel runs it (« minimal mode »): the proxy does not run and the server is asked for the matched
// internal path (`/loc/<lang>/…`, header `x-matched-path`), so a static page is rendered with that path.
// `next start` cannot show this: it always goes through the proxy and renders with the public address, and
// `usePathname()` then answers `/joueurs` where Vercel's render answers `/loc/fr/joueurs/e/<id>`.
// Documents only: scripts, styles and data come from a normal `next start` of the same build.
//
//   NODE_ENV=production node tests/e2e/support/vercel-mode-server.cjs <dashboard dir> [port, default 3421]
//   curl -H 'x-matched-path: /loc/[lang]/joueurs/e/[id]' http://127.0.0.1:3421/loc/fr/joueurs/e/<player id>
const http = require("node:http");
const path = require("node:path");

const [dashboard = path.join(__dirname, "../../../dashboard"), port = "3421"] = process.argv.slice(2);
const next = (file) => require(path.join(path.resolve(dashboard), "node_modules/next/dist", file));

(async () => {
  const dir = path.join(path.resolve(dashboard), "frontend");
  const { PHASE_PRODUCTION_SERVER } = next("shared/lib/constants.js");
  const conf = await next("server/config.js").default(PHASE_PRODUCTION_SERVER, dir, { silent: true });
  const NextNodeServer = next("server/next-server.js").default;
  const server = new NextNodeServer({
    dir,
    conf,
    dev: false,
    minimalMode: true,
    customServer: false,
    hostname: "127.0.0.1",
    port: Number(port),
  });
  await server.prepare();
  const handle = server.getRequestHandler();
  http
    .createServer((request, response) =>
      handle(request, response).catch((error) => {
        console.error(error);
        response.statusCode = 500;
        response.end(String(error));
      }),
    )
    .listen(Number(port), "127.0.0.1", () => console.log(`vercel-mode server ready on http://127.0.0.1:${port}`));
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
