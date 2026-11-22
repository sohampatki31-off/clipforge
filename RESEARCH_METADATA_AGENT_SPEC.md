# ClipForge Research and Metadata Agent

## Objective

Build a research-and-metadata agent that gives ClipForge an editorial brain. ClipForge already downloads gaming videos, finds moments, renders 9:16 clips, adds captions, and uploads Shorts. The current problem is weak metadata: generic titles, transcript-dump descriptions, and random spoken words used as tags.

The agent must research comparable GTA 6 Shorts, identify evidence-backed patterns, write a versioned playbook, and use that playbook automatically for new clips. It must abstract patterns rather than copy competitor wording.

## Current project

Repository: https://github.com/jatinvaira/clipforge

Existing capabilities include FastAPI, yt-dlp, live chunks, loudness/jump/heatmap/keyword signals, faster-Whisper, FFmpeg 9:16 rendering, word-level ASS captions, facecam layout detection, optional Gemini analysis/SEO/thumbnails, YouTube OAuth upload, autopost guardrails, budget tracking, and a local web UI.

Add this as a separate research subsystem. Do not rewrite the clipping pipeline.

## API quota

The current official documentation says:

- search.list has a dedicated default bucket of 100 calls/day;
- each search.list call costs 1 unit in that bucket;
- videos.list and channels.list cost 1 unit per call in the general bucket;
- every additional search-results page costs another call;
- quotas reset at midnight Pacific Time.

Treat the search bucket as scarce. Cache everything and leave retry capacity.

References:

- https://developers.google.com/youtube/data/determine_quota_cost
- https://developers.google.com/youtube/data/reference/rest/v3/search/list
- https://developers.google.com/youtube/data/reference/rest/v3/videos
- https://developers.google.com/youtube/data/reference/rest/v3/channels/list

## Research workflow

### Configuration

Add a research section to config.yaml:

~~~yaml
research:
  enabled: true
  region_code: US
  relevance_language: en
  max_search_calls_per_run: 30
  max_video_detail_calls_per_run: 25
  max_channel_detail_calls_per_run: 10
  max_results_per_query: 50
  recent_days: 30
  min_short_seconds: 10
  max_short_seconds: 180
  mature_after_hours: 48
  research_timezone: Asia/Kolkata
  playbook_path: data/research/gta6_metadata_playbook.json
  report_path: data/research/latest_report.md
~~~

Reuse ClipForge's existing OAuth client. Do not create duplicate credentials.

### Search parameters

Use search.list with part=snippet, type=video, maxResults=50, publishedAfter, publishedBefore, videoDuration=short, regionCode=US, relevanceLanguage=en, and safeSearch=none.

Use order=date for fresh research and order=relevance for evergreen discovery. Do not use raw order=viewCount as the main method because it over-selects established channels.

The API's videoDuration=short means under four minutes. Use videos.list and parse the ISO-8601 duration to keep only 10–180 seconds.

### Thirty GTA 6 query examples

1. GTA 6 shorts
2. GTA 6 clips
3. GTA 6 gameplay shorts
4. GTA 6 funny moments
5. GTA 6 funniest moments
6. GTA 6 insane moment
7. GTA 6 best moments
8. GTA 6 gameplay highlights
9. GTA 6 livestream clips
10. GTA 6 stream highlights
11. GTA 6 reaction
12. GTA 6 streamer reaction
13. GTA 6 police chase
14. GTA 6 heist
15. GTA 6 mission
16. GTA 6 fails
17. GTA 6 glitches
18. GTA 6 chaos
19. GTA 6 unexpected moment
20. GTA 6 hidden detail
21. GTA 6 secrets
22. GTA 6 NPC reaction
23. GTA 6 NPCs
24. GTA 6 Lucia Jason
25. GTA 6 Vice City gameplay
26. GTA 6 online gameplay
27. GTA 6 first mission
28. GTA 6 trailer reaction shorts
29. GTA 6 funny clip vertical
30. GTA 6 viral gaming clip

Store the query used with every result.

### Refresh schedule

Weekly full research: run all 30 queries, one page per query, up to 50 results per query, deduplicate by video ID, and enrich 500–800 unique candidates from a 30-day window plus an evergreen sample.

Daily refresh: run 8–12 rotating queries over 48–72 hours, refresh known breakout candidates without search when possible, and never exceed 80 search calls/day.

Own-channel analytics must use YouTube Analytics/Data APIs, not discovery search.

## Data collection

### Video fields

Store video ID, channel ID/title, title, description, published time, observed time, duration, short-like flag, category, language, localized title/description, public tags, topic categories, thumbnail URLs, live status, made-for-kids/synthetic-media fields when available, view/like/comment counts, public-stats-viewable flag, embeddable flag, query sources, research pack, and raw API response path.

Store a statistics snapshot every time the item is refreshed: video ID, observed time, views, likes, comments, and subscriber count at observation time.

### Channel fields

Store channel ID, title, description, published date, country, subscriber count, rounded-subscriber flag, total views, video count, uploads playlist ID, topic categories, branding fields, and observed time.

### Browser research

Use a browser only for a small sample of information the API cannot show: visible cover treatment, recurring series labels, public transcript/caption views, and qualitative first-visual notes. Do not bulk-scrape pages or evade API limits.

## Breakout scoring

Never rank by lifetime views alone. Calculate:

~~~text
age_hours = max(hours since published, 1/6)
views_per_hour = views / age_hours
log_velocity = log1p(views) / sqrt(age_hours)
views_per_subscriber = views / max(subscribers, 100)
like_rate = likes / max(views, 1)
comment_rate = comments / max(views, 1)
engagement_rate = (likes + comments) / max(views, 1)
subscriber_efficiency = log1p(views) - 0.60 * log1p(subscribers)
~~~

For channels with at least eight comparable videos, group by age (0–6h, 6–24h, 1–3d, 3–7d, 7–30d) and duration (10–20s, 21–40s, 41–90s, 91–180s). Calculate:

~~~text
channel_lift = log1p(video_views) - median_log_views(channel, age_bucket, duration_bucket)
~~~

If a bucket has fewer than five videos, fall back to the channel median, then subscriber-band median.

Use subscriber bands: under 10k, 10k–100k, 100k–1M, over 1M.

Convert components to percentiles inside comparable cohorts:

~~~text
breakout_score =
  0.30 * percentile(log_velocity)
  + 0.25 * percentile(channel_lift)
  + 0.20 * percentile(subscriber_efficiency)
  + 0.10 * percentile(engagement_rate)
  + 0.10 * percentile(comment_rate)
  + 0.05 * percentile(like_rate)
~~~

Videos under six hours are provisional. Winners require age >=48h and score >=80 or channel_lift >=1.5 standard deviations. Losers require age >=48h and score <=30. Require at least 20 views before interpreting engagement. Exclude duplicates, placeholders, removed/private videos, and metadata errors.

Once two snapshots exist, prefer snapshot_views_per_hour = (views_now - views_previous) / hours_between_snapshots.

## Pattern extraction

Compare winners with losers from the same cohort.

Titles: extract abstract formulas such as “[specific event] + [unexpected consequence]”, “He thought [belief]... then [reversal]”, “The [character/player] did NOT expect this”, “This [mechanic/location] changes everything”, “One mistake turned into [payoff]”, and “[reaction] when [specific GTA event] happened”. Store length, first meaningful word, entities, event verbs, curiosity-gap type, punctuation, accuracy, and repetition rate.

Hooks: competitor spoken transcripts are not reliably available through the Data API. Use title/opening context or a low-volume transcript sample. For our own clips, store first spoken sentence, time to first speech, time to payoff, words per second, and hook type: question, surprise, threat, challenge, reaction, reveal, or punchline.

Hashtags: calculate frequency among winners and losers, winner lift, relevance, specificity, and genericness. New clips receive exactly 3–5 hashtags.

Tags: output 5–10 precise terms: game, mode/mechanic, event, creator/source where appropriate, and spelling variants. Never use every spoken word as a tag.

Descriptions: write 1–2 accurate sentences, optional source/timestamp, one truthful CTA, then 3–5 hashtags. Never use raw transcripts as descriptions.

Timing and duration: compare after controlling for age and channel size. Report correlations as hypotheses, not guarantees.

## Playbook

Write atomically to:

- data/research/gta6_metadata_playbook.json
- data/research/latest_report.md

Keep the previous two playbook versions. Validate JSON before replacing the current file. If the playbook is missing or invalid, use safe built-in templates.

Minimum JSON fields:

~~~json
{
  "schema_version": 1,
  "playbook_version": "2026-11-21T00:00:00Z",
  "scope": "gta6_shorts",
  "sample": {"query_count": 30, "video_count": 0, "winner_count": 0, "loser_count": 0},
  "confidence": "low",
  "title_formulas": [],
  "hook_patterns": [],
  "hashtag_rules": [],
  "tag_rules": [],
  "description_template": "",
  "duration_guidance": [],
  "publish_time_hypotheses": [],
  "metadata_bans": [],
  "source_video_ids": [],
  "evidence": [],
  "model_version": ""
}
~~~

## Gemini research prompt

~~~text
You are the research analyst for a GTA 6 Shorts metadata system. You receive comparable public YouTube metadata, statistics snapshots, channel size, age, duration, language, and breakout metrics.

Find repeatable patterns, not copied wording. Compare winners only with losers from the same cohort. Raw views are insufficient. Prefer patterns found in at least 3 channels and 5 videos. Mark weak findings as hypotheses. Separate correlation from causation. Do not recommend unrelated keywords, hashtag stuffing, misleading curiosity gaps, or exact copied titles.

Return JSON containing winner-vs-loser differences, abstract title formulas, hook categories, 3–5 hashtag rules, 5–10 precise tag rules, description structure, duration/posting-time hypotheses, metadata patterns to avoid, and evidence video IDs with confidence.
~~~

## Gemini per-clip metadata prompt

~~~text
You write metadata for one original GTA 6 gaming Short.

Inputs: clip transcript, source title/channel, clip time range, event summary, gameplay/reaction signals, current playbook, recent titles, and brand voice.

Write only metadata supported by the actual clip. Do not invent events, characters, quotes, missions, outcomes, leaks, confirmations, or emotions.

Return JSON with title_candidates, selected_title, description, hashtags, tags, hook_type, metadata_confidence, and policy_checks.

Title rules: prefer 35–70 characters; put the concrete event early; provide three candidates and select one; reject generic titles such as “GTA 6: Insane Moment”; no ALL CAPS, repeated punctuation, or unsupported “leaked/confirmed/viral” claims; reject exact or highly similar duplicates from the last 100 titles; do not reuse one formula more than three uploads in a row.

Description rules: 1–2 natural sentences, no transcript dump, source/timestamp when configured, one truthful CTA maximum, no unrelated keywords.

Hashtag rules: exactly 3–5 relevant hashtags, include #GTA6 only when accurate, never use unrelated trending hashtags.

Tag rules: 5–10 precise tags maximum; use game, mode, event, character, or spelling variants; never random spoken words; never put tags in the description.
~~~

## Guardrails

Normalize the new title and last 100 titles. Reject exact duplicates, semantic/token similarity above a configurable default of 0.82, formulas used three times consecutively, descriptions mostly made of transcript text, unsupported claims, and unrelated hashtags. Record the playbook version used for every upload.

Avoid misleading titles/thumbnails/descriptions, fake leaks, unrelated trends, excessive tags, repetitive mass-produced uploads, fake engagement, and metadata promising content absent from the clip.

Official policy references:

- https://support.google.com/youtube/answer/2801973
- https://support.google.com/youtube/answer/1311392
- https://support.google.com/youtube/answer/146402
- https://support.google.com/youtube/answer/141805

Safe example:

~~~text
Title: Lucia Had One Chance to Escape… Then This Happened
Description: Lucia’s getaway takes a sudden turn when the police cut off the final route. Source moment from the full gameplay session.
Hashtags: #GTA6 #GTA6Gameplay #GamingShorts #PoliceChase
Tags: gta 6, gta vi, gta 6 gameplay, lucia gta 6, gta 6 police chase, gaming shorts
~~~

## Feedback loop

For every own published clip, store clip ID, playbook version, title formula, hook type, duration, source, publish time, hashtags, tags, clip score, and metric snapshots at 1h, 6h, 24h, 72h, 7d, and 30d.

Update the playbook only after at least 20 measured clips, or five examples for one pattern. Use 80% high-confidence playbook behavior and 20% controlled exploration. Never update from one viral outlier. Keep an experiment log.

## Required modules and commands

Add modules similar to:

~~~text
clipforge/research/youtube_client.py
clipforge/research/query_packs.py
clipforge/research/collector.py
clipforge/research/cache.py
clipforge/research/scoring.py
clipforge/research/patterns.py
clipforge/research/playbook.py
clipforge/research/prompts.py
clipforge/research/metadata_guard.py
clipforge/research/report.py
clipforge/research/feedback.py
~~~

Add commands:

~~~text
python -m clipforge.research discover --pack weekly --max-search-calls 30
python -m clipforge.research enrich --limit 800
python -m clipforge.research score
python -m clipforge.research analyze --gemini
python -m clipforge.research build-playbook
python -m clipforge.research report
python -m clipforge.research refresh-own-clips
python -m clipforge.research validate-playbook
~~~

Every quota/Gemini command needs --dry-run.

## Acceptance tests

Test ISO duration parsing, Shorts filtering, deduplication, API caching, quota budgeting, age/cohort calculation, channel-relative scoring, subscriber normalization, winner/loser selection, duplicate-title rejection, title similarity rejection, exactly 3–5 hashtags, 5–10 tags, transcript-dump rejection, misleading-claim rejection, atomic playbook writes, invalid-playbook fallback, snapshot aggregation, playbook-version recording, and zero API calls during dry run.

Create a synthetic dataset of at least 20 videos so scoring tests do not depend on live YouTube results.

## Implementation sequence

Start with Phase 0 only:

1. Inspect existing ClipForge metadata, AI, usage, store, server, and web modules.
2. Document the current metadata flow.
3. Do not begin browser automation.
4. Produce a report covering files, exact API calls, quota assumptions, schema, tests, and risks.

After review, implement:

1. collector, cache, query packs, and quota ledger;
2. video/channel enrichment and breakout scoring;
3. pattern extraction and reports;
4. versioned playbook generation;
5. per-clip metadata writer and guardrails;
6. own-channel feedback loop;
7. optional low-volume browser research;
8. dashboard integration and scheduled refresh.

Stop after every phase and report changed files, tests, quota use, limitations, and the next decision.

