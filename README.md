# social-scheduler

A tiny, dependency-free scheduler that lets me batch-schedule a month of Instagram, LinkedIn and YouTube posts on a free Buffer plan without hitting its 10-scheduled-per-channel ceiling.

## Why

Buffer's free plan caps each channel at 10 scheduled posts. I batch-write carousels for a month in one sitting, which means ~30 posts per channel waiting to go out. The paid plan fixes this for ~$18/mo per 3 channels — but a nightly GitHub Action can do the same job for free.

## How it works

1. I draft a post locally and run `queue-add.py` — it uploads media to Cloudinary (because Buffer's API won't accept file uploads, only URLs) and appends an entry to `queue.json` with the exact send time I want.
2. GitHub Actions runs `scheduler.py` every 2 hours.
3. For each pending item whose send time falls within the next 72 hours, the scheduler pushes it to Buffer via GraphQL. It respects a per-channel cap (4 at a time), leaving slots free for ad-hoc posts.
4. Buffer handles the actual publish at the exact time.

## Stack

- Python 3.11, standard library only (no requirements.txt)
- GitHub Actions cron (`.github/workflows/scheduler.yml`)
- Buffer GraphQL API (`https://api.buffer.com`)
- Cloudinary free tier for media hosting
- `queue.json` committed to the repo as the single source of truth

## Secrets (GitHub repo settings)

- `BUFFER_TOKEN` — Buffer personal access token

Cloudinary credentials live only on the local machine where posts are drafted; the scheduler never touches raw media.

## Queue item shape

```json
{
  "name": "tsa-agent-c2",
  "at": "2026-11-28T21:00:00Z",
  "to": ["linkedin", "instagram"],
  "caption": "…",
  "media_urls": ["https://res.cloudinary.com/.../slide-01.png", "…"],
  "pushed": {
    "linkedin": { "buffer_post_id": "…", "status": "scheduled", "pushed_at": "…" }
  }
}
```
