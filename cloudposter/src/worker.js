// ClipForge cloud poster - a Cloudflare Worker that publishes Instagram Reels at their slot time.
//   cron (every 5 min)  -> tick(): posts the oldest due Reel, one at a time, at least MIN_GAP_MIN apart
//   PUT  /admin/file/<id>/<clip.mp4|thumbnail.jpg>   upload a video / cover into R2          (Bearer ADMIN_TOKEN)
//   HEAD /admin/file/<id>/<name>                      does it exist, how big
//   PUT  /admin/queue                                 replace the pending queue [{id, at, caption, has_cover}]
//   GET  /admin/queue | /admin/status                 what is queued / posted / failed, and the recent log
//   POST /admin/tick                                  run one tick now
//   GET  /m/<id>/<clip.mp4|thumbnail.jpg>             PUBLIC: Instagram downloads the video from here (range requests supported)
// Items: pending -> processing (container created) -> posted | failed | missed.  DRY_RUN=true keeps a separate state file and never
// calls Instagram, so the whole chain can be tested without posting anything.

const NAMES = { "clip.mp4": "video/mp4", "thumbnail.jpg": "image/jpeg" };
const ID_RE = /^[\w.\-]{3,120}$/;
const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { "content-type": "application/json" } });

const stateKey = (env) => (env.DRY_RUN === "true" ? "state.dryrun.json" : "state.json");
export async function loadState(env) {
  const o = await env.BUCKET.get(stateKey(env));
  return o ? await o.json() : { items: [], last_posted_at: null, log: [], public_base: null };
}
async function saveState(env, st) {
  st.log = st.log.slice(-80);
  await env.BUCKET.put(stateKey(env), JSON.stringify(st), { httpMetadata: { contentType: "application/json" } });
}
const note = (st, now, msg) => st.log.push(new Date(now).toISOString().slice(0, 19) + "Z " + msg);

// ---------------------------------------------------------------- Instagram Graph API (same calls as clipforge/instagram.py)
async function ig(env, fetchFn, method, path, params = {}) {
  const base = `https://${env.IG_API_HOST || "graph.facebook.com"}/${env.IG_API_VERSION || "v27.0"}`;
  const p = new URLSearchParams({ ...params, access_token: env.IG_ACCESS_TOKEN });
  const r = method === "GET"
    ? await fetchFn(`${base}/${path}?${p}`)
    : await fetchFn(`${base}/${path}`, { method: "POST", body: p, headers: { "content-type": "application/x-www-form-urlencoded" } });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error("Instagram: " + ((j.error && j.error.message) || r.status));
  return j;
}

function fail(st, it, now, why) {
  it.attempts = (it.attempts || 0) + 1;
  it.error = String(why).slice(0, 300);
  it.container = null;
  it.state = it.attempts >= 3 ? "failed" : "pending";
  it.next_try = new Date(now + it.attempts * 10 * 60e3).toISOString();      // retry in 10, 20 minutes
  note(st, now, `${it.id}: ${it.state === "failed" ? "FAILED" : "will retry"} - ${it.error}`);
}

async function publish(env, st, it, now, fetchFn) {
  const dry = env.DRY_RUN === "true";
  const media = dry ? { id: "dry-run-" + it.id } : await ig(env, fetchFn, "POST", `${env.IG_USER_ID}/media_publish`, { creation_id: it.container });
  let link = null;
  if (!dry) { try { link = (await ig(env, fetchFn, "GET", media.id, { fields: "permalink" })).permalink; } catch (e) { /* the link is optional */ } }
  Object.assign(it, { state: "posted", media_id: media.id, permalink: link, posted_at: new Date(now).toISOString(), error: null });
  st.last_posted_at = it.posted_at;
  note(st, now, `${it.id}: POSTED${dry ? " (dry run, nothing sent)" : ""} ${link || ""}`);
}

async function advance(env, st, it, now, fetchFn, sleep) {
  if (env.DRY_RUN === "true") return publish(env, st, it, now, fetchFn);
  for (let k = 0; k < 4; k++) {
    const s = await ig(env, fetchFn, "GET", it.container, { fields: "status_code,status" });
    if (s.status_code === "FINISHED") return publish(env, st, it, now, fetchFn);
    if (s.status_code === "ERROR" || s.status_code === "EXPIRED") return fail(st, it, now, "Instagram could not process the video: " + (s.status || s.status_code));
    if (now - Date.parse(it.started_at) > 20 * 60e3) return fail(st, it, now, "Instagram took more than 20 minutes to process the video");
    if (k < 3) await sleep(8000);
  }
}

async function start(env, st, it, now, fetchFn, sleep) {
  const base = st.public_base;
  if (!base) return fail(st, it, now, "no public base URL yet (sync once from ClipForge)");
  if (!(await env.BUCKET.head(`m/${it.id}/clip.mp4`))) return fail(st, it, now, "the video file is not in R2 yet");
  it.started_at = new Date(now).toISOString();
  if (env.DRY_RUN === "true") { it.state = "processing"; it.container = "dry-run"; return advance(env, st, it, now, fetchFn, sleep); }
  const params = { media_type: "REELS", video_url: `${base}/m/${it.id}/clip.mp4`, caption: it.caption || "", share_to_feed: "true" };
  if (it.has_cover && (await env.BUCKET.head(`m/${it.id}/thumbnail.jpg`))) params.cover_url = `${base}/m/${it.id}/thumbnail.jpg`;
  it.container = (await ig(env, fetchFn, "POST", `${env.IG_USER_ID}/media`, params)).id;
  it.state = "processing";
  note(st, now, `${it.id}: container ${it.container} created`);
  await advance(env, st, it, now, fetchFn, sleep);
}

export async function tick(env, now = Date.now(), fetchFn = fetch, sleep = (ms) => new Promise((r) => setTimeout(r, ms))) {
  const st = await loadState(env);
  const maxLate = (+env.MAX_LATE_H || 36) * 3600e3, gap = (+env.MIN_GAP_MIN || 25) * 60e3;
  for (const it of st.items) {                                              // too late: skip instead of posting a stale Reel
    if (it.state === "pending" && now - Date.parse(it.at) > maxLate) { it.state = "missed"; note(st, now, `${it.id}: missed (over ${env.MAX_LATE_H || 36} h late)`); }
  }
  try {
    const busy = st.items.find((i) => i.state === "processing");
    if (busy) {
      await advance(env, st, busy, now, fetchFn, sleep);
    } else if (!st.last_posted_at || now - Date.parse(st.last_posted_at) >= gap) {
      const due = st.items.filter((i) => i.state === "pending" && Date.parse(i.at) <= now && (!i.next_try || Date.parse(i.next_try) <= now))
        .sort((a, b) => Date.parse(a.at) - Date.parse(b.at))[0];
      if (due) await start(env, st, due, now, fetchFn, sleep);
    }
  } catch (e) {
    const cur = st.items.find((i) => i.state === "processing") || st.items.find((i) => i.state === "pending" && Date.parse(i.at) <= now);
    if (cur) fail(st, cur, now, e.message); else note(st, now, "error: " + e.message);
  }
  for (const it of st.items) {                                              // free R2 space: files of Reels posted 3+ days ago
    if (it.state === "posted" && !it.media_deleted && now - Date.parse(it.posted_at) > 3 * 86400e3) {
      await env.BUCKET.delete([`m/${it.id}/clip.mp4`, `m/${it.id}/thumbnail.jpg`]);
      it.media_deleted = true;
    }
  }
  st.items = st.items.filter((i) => !(["posted", "missed", "failed"].includes(i.state) && now - Date.parse(i.posted_at || i.at) > 10 * 86400e3));
  await saveState(env, st);
  return st;
}

// ---------------------------------------------------------------- queue merge (called by ClipForge)
export function mergeQueue(st, incoming) {
  const old = new Map(st.items.map((i) => [i.id, i]));
  const keep = st.items.filter((i) => i.state !== "pending");               // posted / processing / failed / missed stay as they are
  const kept = new Set(keep.map((i) => i.id));
  for (const n of incoming) {
    if (kept.has(n.id)) continue;                                           // already handled: never post a Reel twice
    const o = old.get(n.id);
    keep.push({ id: n.id, at: n.at, caption: n.caption, has_cover: !!n.has_cover, state: "pending", attempts: o ? o.attempts || 0 : 0,
                next_try: o ? o.next_try || null : null, error: null });
  }
  st.items = keep;
  return st;
}
function validQueue(q) {
  return Array.isArray(q) && q.length <= 400 && q.every((i) => i && ID_RE.test(String(i.id)) && !isNaN(Date.parse(i.at)) && typeof i.caption === "string");
}

// ---------------------------------------------------------------- HTTP
const authed = (request, env) => !!env.ADMIN_TOKEN && request.headers.get("authorization") === `Bearer ${env.ADMIN_TOKEN}`;

async function serveMedia(request, env, key) {
  const range = request.headers.get("range");
  const head = request.method === "HEAD";
  const obj = head ? await env.BUCKET.head(key) : await env.BUCKET.get(key, range ? { range: request.headers } : {});
  if (!obj) return new Response("not found", { status: 404 });
  const h = new Headers();
  if (obj.writeHttpMetadata) obj.writeHttpMetadata(h);
  h.set("content-type", NAMES[key.split("/").pop()]);
  h.set("accept-ranges", "bytes");
  if (obj.httpEtag) h.set("etag", obj.httpEtag);
  if (!head && range && obj.range) {
    const off = obj.range.offset ?? 0, len = obj.range.length ?? obj.size - off;
    h.set("content-range", `bytes ${off}-${off + len - 1}/${obj.size}`);
    h.set("content-length", String(len));
    return new Response(obj.body, { status: 206, headers: h });
  }
  h.set("content-length", String(obj.size));
  return new Response(head ? null : obj.body, { status: 200, headers: h });
}

export async function handle(request, env, fetchFn = fetch) {
  const url = new URL(request.url);
  const path = url.pathname;
  let m = path.match(/^\/m\/([\w.\-]{3,120})\/(clip\.mp4|thumbnail\.jpg)$/);
  if (m && (request.method === "GET" || request.method === "HEAD")) return serveMedia(request, env, `m/${m[1]}/${m[2]}`);
  if (!path.startsWith("/admin/")) return path === "/" ? new Response("ClipForge poster", { status: 200 }) : new Response("not found", { status: 404 });
  if (!authed(request, env)) return new Response("unauthorized", { status: 401 });
  m = path.match(/^\/admin\/file\/([\w.\-]{3,120})\/(clip\.mp4|thumbnail\.jpg)$/);
  if (m) {
    const key = `m/${m[1]}/${m[2]}`;
    if (request.method === "HEAD") {
      const o = await env.BUCKET.head(key);
      return o ? new Response(null, { status: 200, headers: { "x-size": String(o.size) } }) : new Response(null, { status: 404 });
    }
    if (request.method === "PUT") {
      await env.BUCKET.put(key, request.body, { httpMetadata: { contentType: NAMES[m[2]] } });
      const o = await env.BUCKET.head(key);
      return json({ ok: true, size: o.size });
    }
  }
  if (path === "/admin/queue" && request.method === "PUT") {
    const q = await request.json().catch(() => null);
    if (!validQueue(q)) return json({ error: "bad queue" }, 400);
    const st = await loadState(env);
    st.public_base = url.origin;
    mergeQueue(st, q);
    await saveState(env, st);
    return json({ ok: true, items: st.items.length });
  }
  if (path === "/admin/queue" && request.method === "GET") return json((await loadState(env)).items);
  if (path === "/admin/status") {
    const st = await loadState(env);
    const count = {};
    for (const i of st.items) count[i.state] = (count[i.state] || 0) + 1;
    return json({ dry_run: env.DRY_RUN === "true", count, last_posted_at: st.last_posted_at, public_base: st.public_base, log: st.log.slice(-25) });
  }
  if (path === "/admin/ig-check") {                 // read-only: proves the Instagram id + token work, posts nothing
    if (!env.IG_USER_ID || !env.IG_ACCESS_TOKEN) return json({ ok: false, error: "IG_USER_ID / IG_ACCESS_TOKEN secret is not set" });
    try {
      const j = await ig(env, fetchFn, "GET", env.IG_USER_ID, { fields: "username" });
      return json({ ok: true, username: j.username || null });
    } catch (e) {
      return json({ ok: false, error: e.message });
    }
  }
  if (path === "/admin/tick" && request.method === "POST") {
    const st = await tick(env, Date.now(), fetchFn);
    return json({ ok: true, log: st.log.slice(-8) });
  }
  return new Response("not found", { status: 404 });
}

export default {
  fetch: (request, env) => handle(request, env),
  scheduled: (event, env, ctx) => ctx.waitUntil(tick(env)),
};
