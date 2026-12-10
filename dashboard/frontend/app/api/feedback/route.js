// User feedback submission route (`POST /api/feedback`): delivers reports to the team via Resend.
import { metric } from "@vercel/functions";
import { handleFeedbackRequest } from "../../../src/server/feedback.js";

export const dynamic = "force-dynamic";

export async function POST(request) {
  return handleFeedbackRequest(request, {
    recordMetric: (name, value, tags) => metric(name, value, tags),
  });
}
