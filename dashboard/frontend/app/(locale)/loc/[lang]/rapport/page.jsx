import "../../../../../src/reports.css";
import Page from "../../../../../src/views/ReportPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("report.title", "/rapport", "Rapport", (await params)?.lang);
}

export default Page;
