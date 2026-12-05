// Lambda entry of GET /live/matches/{id} (backend/api/src/live.mjs): the live tables in
// DynamoDB, read with the AWS SDK the Node.js runtime provides (loaded on first read, so
// the offline packaging check needs none). Outside the private network: no database.
// Strongly consistent reads: the state's revision and its items are compared as written.
import { adapt } from "./transport.mjs";
import { createLiveHandler } from "../../backend/api/src/live.mjs";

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
