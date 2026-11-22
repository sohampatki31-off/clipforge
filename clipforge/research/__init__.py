"""Research subsystem: finds comparable GTA Shorts via the YouTube Data API, scores them and writes a metadata playbook.
Phase 1 = quota ledger, response cache, query packs, discovery. Nothing here posts, edits or deletes anything."""
from .. import config

DIR = config.DATA / "research"

DEFAULTS = {
    "enabled": True,
    "region_code": "US",
    "relevance_language": "en",
    "max_search_calls_per_run": 30,
    "max_video_detail_calls_per_run": 25,
    "max_channel_detail_calls_per_run": 10,
    "max_results_per_query": 50,
    "recent_days": 30,
    "daily_recent_days": 3,
    "daily_queries": 10,
    "min_short_seconds": 10,
    "max_short_seconds": 180,
    "mature_after_hours": 48,
    "research_timezone": "Asia/Kolkata",
    "playbook_path": "data/research/gta6_metadata_playbook.json",
    "report_path": "data/research/latest_report.md",
    # quota guards (uploads share the same project quota, so research stays well below the 10,000 units/day)
    "search_unit_cost": 100,         # conservative: assume search.list costs 100 units. Set 1 if the Cloud Console shows 1.
    "daily_search_cap": 35,          # searches/day we allow ourselves (YouTube's own cap is 100)
    "daily_units_cap": 5000,         # research units/day we allow ourselves
    "absolute_search_ceiling": 80,   # never exceeded, whatever the config says
    "search_cache_hours": 24,
    "stats_cache_hours": 6,
    # per-clip metadata writer
    "metadata_writer": True,         # one guarded model call per clip (title, description, hashtags, tags, verdict)
    "block_on_failure": True,        # model down / rejected: hold the clip and retry later instead of posting template junk
    "metadata_max_attempts": 2,      # a second call only to fix guardrail rejections
    "text_model": None,              # None = ai.gemini_text_model
    "own_cache_minutes": 10,         # own-clip stats are cached this long (keeps horizon snapshots honest, saves quota)
    "feedback_horizon": "72h",       # a clip counts as "measured" once this horizon is recorded
    "feedback_min_clips": 20,        # playbook update gate: this many measured clips overall...
    "feedback_min_pattern": 5,       # ...or this many examples of one pattern
    "browser_sample_size": 10,       # manual browser review sample (hard max 20); the tool itself never fetches pages
    # background scheduler (off by default; the dashboard buttons and the CLI always work)
    "scheduled": False, "own_refresh_minutes": 60, "daily_hour": 3, "weekly_weekday": 6, "weekly_hour": 4,
    "scheduled_gemini": False,       # also run the model analysis in scheduled runs
    "auto_playbook": False,          # rebuild the playbook after a scheduled run (otherwise only on request)
    "cta": "",                       # optional single call to action appended to descriptions (must be truthful)
}


def cfg():
    out = dict(DEFAULTS)
    out.update(config.load().get("research") or {})
    return out
