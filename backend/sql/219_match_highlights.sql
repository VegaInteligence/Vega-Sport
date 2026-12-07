-- Official broadcaster and competition match highlights for finished matches (YouTube + multi-platform
-- ready for VK Video / Bilibili / external regional rights holders).
-- Additive: two core tables (resolved channel registry + matched highlight videos), one index,
-- and one api read view. Display only: nothing of the models, rankings, forecasts, or match
-- statistics reads these tables. ON DELETE CASCADE removes highlights when a match is deleted.
SET LOCAL lock_timeout = '3s';

CREATE TABLE core.highlight_channels (
  channel_key text PRIMARY KEY,
  broadcaster_name text NOT NULL,
  platform text NOT NULL DEFAULT 'youtube' CHECK (platform IN ('youtube', 'vkvideo', 'bilibili', 'external')),
  youtube_channel_id text CHECK (youtube_channel_id IS NULL OR youtube_channel_id ~ '^UC[A-Za-z0-9_-]{22}$'),
  youtube_handle text CHECK (youtube_handle IS NULL OR youtube_handle ~ '^@[A-Za-z0-9._-]{2,64}$'),
  platform_channel_id text CHECK (platform_channel_id IS NULL OR platform_channel_id ~ '^[A-Za-z0-9_.:/-]{2,128}$'),
  territories text[] NOT NULL CHECK (cardinality(territories) > 0),
  language text NOT NULL CHECK (language ~ '^[a-z]{2}$'),
  priority smallint NOT NULL DEFAULT 50 CHECK (priority >= 0),
  last_checked_at timestamptz,
  last_error_code text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (
    (platform = 'youtube' AND (youtube_channel_id IS NOT NULL OR youtube_handle IS NOT NULL))
    OR (platform <> 'youtube' AND platform_channel_id IS NOT NULL)
  )
);

CREATE TABLE core.match_highlights (
  match_id integer NOT NULL REFERENCES core.matches(id) ON DELETE CASCADE,
  channel_key text NOT NULL REFERENCES core.highlight_channels(channel_key) ON DELETE CASCADE,
  platform text NOT NULL DEFAULT 'youtube' CHECK (platform IN ('youtube', 'vkvideo', 'bilibili', 'external')),
  video_id text NOT NULL CHECK (
    (platform = 'youtube' AND video_id ~ '^[A-Za-z0-9_-]{11}$')
    OR (platform <> 'youtube' AND video_id ~ '^[A-Za-z0-9_.:-]{3,128}$')
  ),
  embed_url text CHECK (embed_url IS NULL OR embed_url ~ '^https://'),
  watch_url text CHECK (watch_url IS NULL OR watch_url ~ '^https://'),
  broadcaster_name text NOT NULL,
  territories text[] NOT NULL CHECK (cardinality(territories) > 0),
  language text NOT NULL CHECK (language ~ '^[a-z]{2}$'),
  title text NOT NULL,
  published_at timestamptz NOT NULL,
  duration_seconds integer CHECK (duration_seconds IS NULL OR duration_seconds > 0),
  embeddable boolean NOT NULL DEFAULT true,
  thumbnail_url text NOT NULL CHECK (thumbnail_url ~ '^https://'),
  region_allowed text[],
  region_blocked text[],
  priority smallint NOT NULL DEFAULT 50 CHECK (priority >= 0),
  match_score real NOT NULL CHECK (match_score >= 0),
  source text NOT NULL CHECK (source IN ('youtube_api', 'youtube_rss', 'vk_api', 'china_api')),
  fetched_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (match_id, channel_key),
  UNIQUE (match_id, platform, video_id)
);

CREATE INDEX match_highlights_match_priority_idx
  ON core.match_highlights (match_id, priority, published_at DESC);

GRANT SELECT, INSERT, UPDATE, DELETE ON core.highlight_channels, core.match_highlights TO vega_collect;
GRANT SELECT ON core.highlight_channels, core.match_highlights TO vega_calc;

CREATE VIEW api.match_highlights AS
SELECT
  h.match_id AS match_key,
  api.public_id('match', h.match_id) AS match_id,
  h.channel_key,
  h.platform,
  h.video_id,
  h.embed_url,
  h.watch_url,
  h.broadcaster_name,
  h.territories,
  h.language,
  h.title,
  h.published_at,
  h.duration_seconds,
  h.embeddable,
  h.thumbnail_url,
  h.region_allowed,
  h.region_blocked,
  (h.source <> 'youtube_rss') AS region_verified,
  h.priority,
  h.fetched_at
FROM core.match_highlights h;

GRANT SELECT ON api.match_highlights TO vega_read;
