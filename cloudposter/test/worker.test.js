import test from "node:test";
import assert from "node:assert/strict";
import { handle, tick, mergeQueue, loadState } from "../src/worker.js";

// ---- a tiny fake R2 bucket
function fakeBucket() {
  const m = new Map();
  const asObj = (k, v, range) => ({
    size: v.length, httpEtag: '"x"', range,
    body: range ? v.slice(range.offset, range.offset + range.length) : v,
    json: async () => JSON.parse(v), writeHttpMetadata() {},
  });
  return {
    m,
    async get(k, opts = {}) {
      if (!m.has(k)) return null;
      const v = m.get(k);
      let range;
      if (opts.range) { const mm = /bytes=(\d+)-(\d*)/.exec(opts.range.get("range")); const off = +mm[1], end = mm[2] ? +mm[2] : v.length - 1; range = { offset: off, length: end - off + 1 }; }
      return asObj(k, v, range);
    },
    async head(k) { return m.has(k) ? { size: m.get(k).length } : null; },
    async put(k, body) { m.set(k, typeof body === "string" ? body : await new Response(body).text()); },
    async delete(ks) { for (const k of [].concat(ks)) m.delete(k); },
  };
}
const NOW = Date.parse("2026-11-23T10:00:00Z");
const iso = (ms) => new Date(ms).toISOString();
const env = (over = {}) => ({ BUCKET: fakeBucket(), ADMIN_TOKEN: "tok", DRY_RUN: "true", IG_USER_ID: "17841", IG_ACCESS_TOKEN: "secret", MIN_GAP_MIN: "25", MAX_LATE_H: "36", ...over });
const req = (path, method = "GET", body, headers = {}) => new Request("https://poster.example" + path, { method, body, headers: { authorization: "Bearer tok", ...headers } });
async function setup(e, items, files = true) {
  for (const i of items) if (files) { await handle(req(`/admin/file/${i.id}/clip.mp4`, "PUT", "VIDEO-" + i.id), e); }
  const r = await handle(req("/admin/queue", "PUT", JSON.stringify(items)), e);
  assert.equal(r.status, 200);
}
const item = (id, minsFromNow, extra = {}) => ({ id, at: iso(NOW + minsFromNow * 60e3), caption: "cap " + id, has_cover: false, ...extra });

test("admin routes need the token; the media route is public", async () => {
  const e = env();
  assert.equal((await handle(new Request("https://poster.example/admin/queue"), e)).status, 401);
  await handle(req("/admin/file/abc/clip.mp4", "PUT", "0123456789"), e);
  const r = await handle(new Request("https://poster.example/m/abc/clip.mp4"), e);
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("content-type"), "video/mp4");
  const part = await handle(new Request("https://poster.example/m/abc/clip.mp4", { headers: { range: "bytes=2-5" } }), e);
  assert.equal(part.status, 206);
  assert.equal(part.headers.get("content-range"), "bytes 2-5/10");
  assert.equal((await handle(new Request("https://poster.example/m/abc/other.mp4"), e)).status, 404);
});

test("a bad queue is rejected", async () => {
  const e = env();
  assert.equal((await handle(req("/admin/queue", "PUT", JSON.stringify([{ id: "x", at: "nope", caption: "" }])), e)).status, 400);
});

test("dry run: oldest slot first, one at a time, 25 minutes apart, nothing is posted twice", async () => {
  const e = env();
  await setup(e, [item("clip-b", -30), item("clip-a", -90), item("clip-c", -10), item("clip-future", 120)]);
  let st = await tick(e, NOW);
  assert.deepEqual(st.items.filter((i) => i.state === "posted").map((i) => i.id), ["clip-a"]);       // oldest slot first
  st = await tick(e, NOW + 60e3);
  assert.equal(st.items.filter((i) => i.state === "posted").length, 1);                              // too soon: waits
  st = await tick(e, NOW + 26 * 60e3);
  assert.deepEqual(st.items.filter((i) => i.state === "posted").map((i) => i.id).sort(), ["clip-a", "clip-b"]);
  st = await tick(e, NOW + 52 * 60e3);
  assert.equal(st.items.find((i) => i.id === "clip-c").state, "posted");
  assert.equal(st.items.find((i) => i.id === "clip-future").state, "pending");                       // not due yet
  // ClipForge syncs again: posted Reels must stay posted
  const again = await handle(req("/admin/queue", "PUT", JSON.stringify([item("clip-a", -90), item("clip-future", 120)])), e);
  assert.equal(again.status, 200);
  st = await loadState(e);
  assert.equal(st.items.find((i) => i.id === "clip-a").state, "posted");
});

test("a Reel more than 36 hours late is skipped, not posted", async () => {
  const e = env();
  await setup(e, [item("old-one", -37 * 60)]);
  const st = await tick(e, NOW);
  assert.equal(st.items[0].state, "missed");
});

test("a missing video file retries later instead of posting", async () => {
  const e = env();
  await setup(e, [item("nofile", -5)], false);
  const st = await tick(e, NOW);
  assert.equal(st.items[0].state, "pending");
  assert.match(st.items[0].error, /not in R2/);
});

test("a queue sync drops pending Reels ClipForge no longer wants", async () => {
  const e = env();
  await setup(e, [item("keep-me", 60), item("drop-me", 90)]);
  await handle(req("/admin/queue", "PUT", JSON.stringify([item("keep-me", 60)])), e);
  assert.deepEqual((await loadState(e)).items.map((i) => i.id), ["keep-me"]);
});

// ---- live mode against a pretend Instagram
function fakeInstagram({ statuses = ["FINISHED"], publishFails = false } = {}) {
  const calls = [];
  const q = [...statuses];
  const fn = async (url, init = {}) => {
    const u = new URL(url);
    const body = init.body ? Object.fromEntries(new URLSearchParams(init.body)) : Object.fromEntries(u.searchParams);
    calls.push({ path: u.pathname, method: init.method || "GET", body });
    const ok = (o) => new Response(JSON.stringify(o), { status: 200 });
    if (u.pathname.endsWith("/media")) return ok({ id: "container-1" });
    if (u.pathname.endsWith("/media_publish")) return publishFails ? new Response(JSON.stringify({ error: { message: "nope" } }), { status: 400 }) : ok({ id: "media-9" });
    if (u.pathname.endsWith("/container-1")) return ok({ status_code: q.length > 1 ? q.shift() : q[0] });
    if (u.pathname.endsWith("/media-9")) return ok({ permalink: "https://instagram.com/reel/abc" });
    return new Response("{}", { status: 404 });
  };
  return { fn, calls };
}
const noSleep = async () => {};

test("live: creates the container with the public video and cover URL, waits for FINISHED, publishes", async () => {
  const e = env({ DRY_RUN: "false" });
  await setup(e, [item("reel-1", -5, { has_cover: true })]);
  await handle(req("/admin/file/reel-1/thumbnail.jpg", "PUT", "IMG"), e);
  const { fn, calls } = fakeInstagram({ statuses: ["IN_PROGRESS", "FINISHED"] });
  const st = await tick(e, NOW, fn, noSleep);
  const it = st.items[0];
  assert.equal(it.state, "posted");
  assert.equal(it.permalink, "https://instagram.com/reel/abc");
  const create = calls.find((c) => c.path.endsWith("/17841/media"));
  assert.equal(create.body.media_type, "REELS");
  assert.equal(create.body.video_url, "https://poster.example/m/reel-1/clip.mp4");
  assert.equal(create.body.cover_url, "https://poster.example/m/reel-1/thumbnail.jpg");
  assert.equal(create.body.caption, "cap reel-1");
  assert.equal(create.body.access_token, "secret");
  assert.ok(calls.some((c) => c.path.endsWith("/media_publish") && c.body.creation_id === "container-1"));
});

test("live: an Instagram processing error retries twice, then marks the Reel failed", async () => {
  const e = env({ DRY_RUN: "false" });
  await setup(e, [item("bad-1", -5)]);
  const { fn } = fakeInstagram({ statuses: ["ERROR"] });
  let t = NOW, st;
  for (let k = 0; k < 3; k++) { st = await tick(e, t, fn, noSleep); t += 25 * 60e3; }
  assert.equal(st.items[0].state, "failed");
  assert.equal(st.items[0].attempts, 3);
});

test("dry run and live keep separate state files", async () => {
  const e = env();
  await setup(e, [item("one", -5)]);
  await tick(e, NOW);
  assert.ok(e.BUCKET.m.has("state.dryrun.json"));
  assert.ok(!e.BUCKET.m.has("state.json"));
});

test("mergeQueue never reposts a posted item", () => {
  const st = { items: [{ id: "x1y", state: "posted", at: iso(NOW) }] };
  mergeQueue(st, [{ id: "x1y", at: iso(NOW), caption: "c" }]);
  assert.equal(st.items.length, 1);
  assert.equal(st.items[0].state, "posted");
});

test("ig-check asks Instagram only for the account name and posts nothing", async () => {
  const e = env({ DRY_RUN: "false" });
  const calls = [];
  const fetchFn = async (url, init = {}) => { calls.push({ url: String(url), method: init.method || "GET" }); return new Response(JSON.stringify({ username: "example_account" }), { status: 200 }); };
  const r = await handle(req("/admin/ig-check"), e, fetchFn);
  assert.deepEqual(await r.json(), { ok: true, username: "example_account" });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, "GET");
  assert.ok(calls[0].url.includes("/17841?fields=username"));
  const bad = await handle(req("/admin/ig-check"), env({ IG_ACCESS_TOKEN: "" }), fetchFn);
  assert.equal((await bad.json()).ok, false);
});
