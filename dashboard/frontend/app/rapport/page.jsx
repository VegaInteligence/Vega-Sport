import Page from "../../src/views/ReportPage.jsx";
import { localizedPageMetadata } from "../../src/i18n/server.js";

export async function generateMetadata() {
  return localizedPageMetadata("report.title", "/rapport", "Rapport");
}

export default Page;
