"""python -m clipforge.research <command>   (discover, enrich, score, status). Every quota command accepts --dry-run."""
import argparse, json, sys
from . import browser_notes, collector, feedback, patterns, playbook, quota, report, scoring, youtube_client
import clipforge.research as research


def main(argv=None):
    ap = argparse.ArgumentParser(prog="clipforge.research")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover", help="run a query pack (search.list, one page per query)")
    d.add_argument("--pack", choices=["weekly", "daily", "gaming"], default="weekly")
    d.add_argument("--max-search-calls", type=int, default=None)
    d.add_argument("--dry-run", action="store_true", help="plan only: zero API calls, nothing written")
    e = sub.add_parser("enrich", help="videos.list / channels.list for discovered videos")
    e.add_argument("--limit", type=int, default=800)
    e.add_argument("--dry-run", action="store_true", help="plan only: zero API calls, nothing written")
    sub.add_parser("score", help="breakout-score everything on disk (no API calls)")
    z = sub.add_parser("analyze", help="winner-vs-loser pattern extraction (no API calls); --gemini adds one text-model call")
    z.add_argument("--gemini", action="store_true")
    z.add_argument("--dry-run", action="store_true", help="with --gemini: show prompt size, make no call")
    sub.add_parser("report", help="write the markdown report from the last analysis")
    b = sub.add_parser("build-playbook", help="build, validate and atomically install the metadata playbook from the last analysis")
    b.add_argument("--dry-run", action="store_true", help="build and validate only; write nothing")
    b.add_argument("--force", action="store_true", help="allow building even when there are no matched winners/losers")
    v = sub.add_parser("validate-playbook", help="check the installed playbook (exit 1 if invalid)")
    v.add_argument("--path", default=None)
    o = sub.add_parser("refresh-own-clips", help="snapshot our own live clips (videos.list, 1 unit per 50) at 1h/6h/24h/72h/7d/30d")
    o.add_argument("--dry-run", action="store_true", help="plan only: zero API calls, nothing written")
    f = sub.add_parser("feedback", help="what our own measured clips say about the playbook; --apply writes a new playbook version")
    f.add_argument("--apply", action="store_true")
    f.add_argument("--dry-run", action="store_true", help="with --apply: show what would change, write nothing")
    bs = sub.add_parser("browser-sample", help="pick a small sample of scored videos and write a sheet to review by hand (no network)")
    bs.add_argument("--n", type=int, default=None, help="sample size (default 10, max 20)")
    sub.add_parser("browser-ingest", help="aggregate your completed browser_notes.json (no network)")
    sub.add_parser("gaming-report", help="write data/research/gaming_report.md from stored gaming-pack videos (no network)")
    sub.add_parser("status", help="today's quota use and the stored video count")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        led = quota.Ledger()
        print(json.dumps({"pacific_day": quota.pacific_day(), "today": led.today(), "limits": led.limits(),
                          "remaining": led.remaining(), "search_unit_cost": research.cfg()["search_unit_cost"]}, indent=1))
        return 0
    if a.cmd == "gaming-report":
        from . import gaming
        print(gaming.write())
        return 0
    if a.cmd == "score":
        res = scoring.load_and_score()
        print(json.dumps(scoring.summarize(res), indent=1))
        return 0
    if a.cmd == "analyze":
        if a.gemini and a.dry_run:
            print(json.dumps(patterns.run_llm(dry_run=True), indent=1))
            return 0
        an = patterns.run()
        print(json.dumps({"sample": an["sample"], "confidence": an["confidence"]}, indent=1))
        if a.gemini:
            print(json.dumps(patterns.run_llm(), indent=1))
        return 0
    if a.cmd == "build-playbook":
        out = playbook.build_from_disk(dry_run=a.dry_run, force=a.force)
        print(json.dumps(out, indent=1))
        return 1 if out.get("error") or out.get("problems") else 0
    if a.cmd == "validate-playbook":
        import pathlib
        if a.path:
            try:
                errs = playbook.validate(json.loads(pathlib.Path(a.path).read_text(encoding="utf-8")))
            except Exception as e:
                errs = [f"unreadable: {e}"]
            print("OK" if not errs else "\n".join(errs))
            return 1 if errs else 0
        pb, src = playbook.load()
        print(f"source: {src}, version: {playbook.version(pb)}")
        return 0 if src == "file" else 1
    if a.cmd == "feedback":
        out = feedback.run(do_apply=a.apply, dry_run=a.dry_run)
        print(json.dumps(out, indent=1))
        return 0
    if a.cmd == "browser-sample":
        print(json.dumps(browser_notes.make_sample(a.n), indent=1))
        return 0
    if a.cmd == "browser-ingest":
        print(json.dumps(browser_notes.ingest(), indent=1))
        return 0
    if a.cmd == "report":
        p = report.write()
        print(p or "nothing to report: run `analyze` first")
        return 0 if p else 1
    if not research.cfg()["enabled"]:
        print("research.enabled is false")
        return 1
    client = youtube_client.Client(dry_run=a.dry_run)
    if not a.dry_run:
        from .. import youtube
        if not youtube.authed():
            print("YouTube is not connected (run the app's Connect YouTube first)")
            return 1
    if a.cmd == "refresh-own-clips":
        print(json.dumps(feedback.refresh(client), indent=1))
    elif a.cmd == "enrich":
        print(json.dumps(collector.enrich(client, a.limit), indent=1))
    else:
        print(json.dumps(collector.discover(client, a.pack, a.max_search_calls), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
