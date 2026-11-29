# social-scheduler

A tiny, dependency-free scheduler that lets me batch-schedule a month of Instagram, LinkedIn and YouTube posts across **four Buffer accounts** on the free plan — without hitting Buffer's 10-scheduled-per-channel ceiling.

## Why

Buffer's free plan caps each channel at 10 scheduled posts and each account at 3 channels. I run ~5 brands across 9 channels and batch-write carousels for a month in one sitting, which means ~30 posts per channel waiting to go out. The paid plan fixes this for roughly $70/month across my accounts — but a GitHub Action running every 2 hours does the same job for free.

## How it works

1. I draft a post locally and run `queue-add.py` from my project folder. It uploads media to Cloudinary (because Buffer's API won't accept file uploads, only URLs) and appends an entry to `queue.json` with the exact send time I want and the target channels.
2. GitHub Actions runs `scheduler.py` every 2 hours.
3. For each pending item whose send time falls within the next 72 hours, the scheduler pushes it to Buffer via GraphQL. It respects a per-channel cap (4 scheduled at a time), leaving slots free for ad-hoc videos I post manually.
4. Channels are grouped under named accounts in `channels.json`. The scheduler looks up each channel's account and picks the matching token from env (`BUFFER_TOKEN`, `BUFFER_TOKEN_PETHOOMIE`, etc.).
5. Buffer handles the actual publish at the exact time.

## Cross-account posting

A single queue item can target channels from any mix of accounts — the scheduler fetches the right token per channel automatically. One carousel can go to three brands' Instagrams in one call, each posting from its own Buffer account.

## Stack

- Python 3.11, standard library only (no `requirements.txt`)
- GitHub Actions cron (`.github/workflows/scheduler.yml`)
- Buffer GraphQL API (`https://api.buffer.com`)
- Cloudinary free tier for media hosting
- `queue.json` committed to the repo as the single source of truth

## Secrets (GitHub repo settings)

One secret per Buffer account. The env var name is declared in `channels.json` under each account's `token_env`.

- `BUFFER_TOKEN` — main account
- `BUFFER_TOKEN_PETHOOMIE` — pethoomie account
- `BUFFER_TOKEN_LAA` — little-above-average account
- `BUFFER_TOKEN_RZHOST` — rz-host account

Cloudinary credentials live only on the local machine where posts are drafted; the scheduler never touches raw media.

## Queue item shape

```json
{
  "name": "tsa-agent-c2",
  "at": "2026-11-28T21:00:00Z",
  "to": ["rukiyezara-linkedin", "thesafiyaakhtar-instagram"],
  "caption": "…",
  "media_urls": ["https://res.cloudinary.com/.../slide-01.png", "…"],
  "brand": "tsa-agent-c2",
  "pushed": {
    "rukiyezara-linkedin": { "buffer_post_id": "…", "status": "scheduled", "pushed_at": "…" }
  }
}
```

## Channel keys

Full channel names, so `--to` is always unambiguous across accounts:

- `thesafiyaakhtar-instagram`
- `rukiyezara-linkedin`
- `thesafiyaakhtar-youtube`
- `pethoomie-instagram`
- `safiyaakhtar-linkedin`
- `rukiyezara-guest-instagram`
- `rukiyezara-guest-youtube`
- `rukiyezara-host-youtube`
- `littleaboveaverage-instagram`
- `littleaboveaverage-youtube`
- `safiyaakhtar-tech-youtube`
