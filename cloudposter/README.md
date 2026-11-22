# ClipForge cloud poster (Instagram without the laptop)

A Cloudflare Worker that posts your Reels at their slot times. ClipForge uploads the clips and the queue to it; after that it keeps
posting on its own, even when the laptop is off. Free: Workers + R2 free tier (10 GB storage; posted clips are deleted after 3 days).

## One-time setup (PowerShell, in this folder)

1. `npx wrangler login` - a browser opens, approve with your Cloudflare account.
2. Tell Claude "logged in": it creates the R2 bucket, deploys the Worker and sets the admin token for you.
3. Paste your two Instagram values into the Worker yourself (they come from `secrets/keys.env`):
   - `npx wrangler secret put IG_USER_ID`
   - `npx wrangler secret put IG_ACCESS_TOKEN`
4. The Worker starts in **DRY RUN** (`DRY_RUN = "true"` in `wrangler.toml`): the whole chain runs, nothing reaches Instagram.
   Check `/api/cloud/status` in ClipForge and the Worker log, then set `DRY_RUN = "false"`, run `npx wrangler deploy`, and
   turn ClipForge's cloud mode on (`instagram.cloud: true` in `config.yaml`).

## Rules the Worker follows

- Oldest slot first, one Reel at a time, at least 25 minutes apart.
- A Reel more than 36 hours past its slot is skipped (marked `missed`), never posted stale.
- Instagram processing errors retry after 10 and 20 minutes, then the Reel is marked `failed`.
- A Reel that is `posted` is never posted again, even if ClipForge syncs the queue again.
- In dry run the state is kept in a separate file, so going live starts clean.

## Tests

`npm test` (Node's built-in runner, no extra packages).
