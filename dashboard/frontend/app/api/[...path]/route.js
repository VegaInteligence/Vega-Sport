import { proxy } from "../../../src/server/bun-proxy.js";
export const dynamic = "force-dynamic";
// Reads only: the read API refuses other methods and the site sends none through here
// (its writes have routes of their own: tests/catch-all-proxy.test.mjs). Others are Next's 405.
export const GET = proxy;
export const HEAD = proxy;
