// Lambda entry of GET /live/matches/{id} (backend/api/src/live.mjs) and the signed webhook
// receiver (backend/api/src/webhooks.mjs): both read/write DynamoDB with the Node.js runtime's
// AWS SDK (loaded lazily on first invocation, so the offline packaging check needs none).
// Outside the private network: no database.
import { adapt } from "./transport.mjs";
import { createLiveHandler } from "../../backend/api/src/live.mjs";
import { createWebhookHandler } from "../../backend/api/src/webhooks.mjs";

const TABLES = {
  state: process.env.V2_LIVE_STATE_TABLE,
  events: process.env.V2_LIVE_EVENTS_TABLE,
  stats: process.env.V2_LIVE_STATS_TABLE,
};
let sdk;
async function dynamo() {
  if (!sdk) {
    const [client, util] = await Promise.all([import("@aws-sdk/client-dynamodb"), import("@aws-sdk/util-dynamodb")]);
    sdk = {
      client: new client.DynamoDBClient({}),
      GetItemCommand: client.GetItemCommand,
      PutItemCommand: client.PutItemCommand,
      QueryCommand: client.QueryCommand,
      ScanCommand: client.ScanCommand,
      unmarshall: util.unmarshall,
    };
  }
  return sdk;
}
async function query(table, match) {
  const { client, QueryCommand, unmarshall } = await dynamo();
  const items = [];
  let start;
  do {
    const page = await client.send(new QueryCommand({
      TableName: TABLES[table], KeyConditionExpression: "#m = :m", ExpressionAttributeNames: { "#m": "match" },
      ExpressionAttributeValues: { ":m": { S: match } }, ExclusiveStartKey: start, ConsistentRead: true,
    }));
    items.push(...(page.Items || []).map((item) => unmarshall(item)));
    start = page.LastEvaluatedKey;
  } while (start);
  return items;
}
export const SCORE_PROJECTION =
  "#m, #s, #susp, status_reason, revision, generation, #min, minute_added, #p, home_score, away_score, home_penalty_score, away_penalty_score, home_red_cards, away_red_cards, kickoff_at, finished_at, updated_at, last_fresh_at, core_families, replaced_by, staging, key_retired, out_of_scope, expires_at";
const SCORE_NAMES = { "#m": "match", "#s": "status", "#susp": "suspended", "#min": "minute", "#p": "period" };
const VIEW_PREFIX = "backup#view#";
const VIEW_TTL_SECONDS = 120;
const VIEW_THROTTLE_SECONDS = 30;

const read = {
  async state(match) {
    const { client, GetItemCommand, unmarshall } = await dynamo();
    const out = await client.send(new GetItemCommand({ TableName: TABLES.state, Key: { match: { S: match } }, ConsistentRead: true }));
    return out.Item ? unmarshall(out.Item) : null;
  },
  async states() {
    const { client, ScanCommand, unmarshall } = await dynamo();
    const items = [];
    let start;
    do {
      const page = await client.send(new ScanCommand({
        TableName: TABLES.state,
        ProjectionExpression: SCORE_PROJECTION,
        ExpressionAttributeNames: SCORE_NAMES,
        ExclusiveStartKey: start,
        ConsistentRead: false,
      }));
      items.push(...(page.Items || []).map((item) => unmarshall(item)));
      start = page.LastEvaluatedKey;
    } while (start);
    return items;
  },
  async touchDetailView(match, nowSec, { signal } = {}) {
    const { client, PutItemCommand } = await dynamo();
    const ts = Math.floor(nowSec);
    try {
      await client.send(
        new PutItemCommand({
          TableName: TABLES.state,
          Item: {
            match: { S: `${VIEW_PREFIX}${match}` },
            target: { S: match },
            detail_viewed_at: { N: String(ts) },
            expires_at: { N: String(ts + VIEW_TTL_SECONDS) },
          },
          ConditionExpression: "attribute_not_exists(detail_viewed_at) OR detail_viewed_at <= :cutoff",
          ExpressionAttributeValues: { ":cutoff": { N: String(ts - VIEW_THROTTLE_SECONDS) } },
        }),
        signal ? { abortSignal: signal } : undefined,
      );
    } catch (error) {
      if (error?.name === "ConditionalCheckFailedException") return;
      throw error;
    }
  },
  events: (match) => query("events", match),
  stats: (match) => query("stats", match),
};
// GET /live/config: the provider and the browsers' settings, given by the stack only when a
// provider is chosen (live.yaml).
const config = {
  exposure: process.env.V2_LIVE_EXPOSURE || "off",
  provider: process.env.V2_LIVE_PROVIDER || "",
  http: process.env.V2_LIVE_EVENTS_HTTP || "",
  realtime: process.env.V2_LIVE_EVENTS_REALTIME || "",
  key: process.env.V2_LIVE_BROWSER_KEY || "",
};
export const handler = adapt(createLiveHandler(read, { config }));

// --- Signed PitchAPI webhook receiver (vega-v2-live-webhook) ---
const WEBHOOK_TABLE = process.env.V2_WEBHOOK_TABLE || "";
const WEBHOOK_SECRET_PARAM = process.env.V2_WEBHOOK_SECRET_PARAM || "";
const SECRET_CACHE_MS = 300_000;
const SECRET_MIN_REFRESH_MS = 10_000;
let ssmSdk;
let secretCache = { value: "", fetchedAt: 0 };

async function getWebhookSecrets({ forceRefresh = false } = {}) {
  if (process.env.V2_WEBHOOK_SECRET) return process.env.V2_WEBHOOK_SECRET;
  if (!WEBHOOK_SECRET_PARAM) return "";
  const now = Date.now();
  const age = now - secretCache.fetchedAt;
  if (secretCache.value && ((!forceRefresh && age < SECRET_CACHE_MS) || (forceRefresh && age < SECRET_MIN_REFRESH_MS))) {
    return secretCache.value;
  }
  if (!ssmSdk) {
    const mod = await import("@aws-sdk/client-ssm");
    ssmSdk = { client: new mod.SSMClient({}), GetParameterCommand: mod.GetParameterCommand };
  }
  try {
    const out = await ssmSdk.client.send(new ssmSdk.GetParameterCommand({ Name: WEBHOOK_SECRET_PARAM, WithDecryption: true }));
    secretCache = { value: out?.Parameter?.Value || "", fetchedAt: now };
    return secretCache.value;
  } catch (error) {
    if (error?.name === "ParameterNotFound") {
      secretCache = { value: "", fetchedAt: now };
      return "";
    }
    throw error;
  }
}

async function enqueueWebhookEvent(item) {
  if (!WEBHOOK_TABLE) throw new Error("V2_WEBHOOK_TABLE not configured");
  const { client, PutItemCommand } = await dynamo();
  const record = {
    event_id: { S: item.eventId },
    state: { S: "pending" },
    event_type: { S: item.eventType },
    match_key: { S: item.matchKey },
    received_at: { N: String(item.receivedAt) },
    expires_at: { N: String(item.expiresAt) },
  };
  if (item.createdAt) record.created_at = { S: item.createdAt };
  try {
    await client.send(new PutItemCommand({
      TableName: WEBHOOK_TABLE,
      Item: record,
      ConditionExpression: "attribute_not_exists(event_id)",
    }));
    return "queued";
  } catch (error) {
    if (error?.name === "ConditionalCheckFailedException") return "duplicate";
    throw error;
  }
}

export const webhookHandler = createWebhookHandler({
  getSecrets: getWebhookSecrets,
  enqueue: enqueueWebhookEvent,
});
