"""Push due items from queue.json to Buffer across one or more accounts.

Runs on GitHub Actions on a schedule. For each item in queue.json:
 - if `at` is within the push window → push to Buffer (unless already pushed)
 - respects actual Buffer slot usage per channel (queried live) so free-plan's
   10-scheduled-per-channel cap is never breached
 - marks item.pushed[channel_key] = {buffer_post_id, status, pushed_at} on success
 - marks item.pushed[channel_key] = {status: "missed", reason, missed_at}
   when `at` has passed without a successful push

Each channel is mapped to an account in channels.json, which names the env var
holding that account's token (e.g. BUFFER_TOKEN, BUFFER_TOKEN_PETHOOMIE).
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib import request as urlreq
from urllib.error import HTTPError

HERE = Path(__file__).parent
QUEUE_FILE = HERE / "queue.json"
CHANNELS_FILE = HERE / "channels.json"
GRAPHQL_URL = "https://api.buffer.com/"

BUFFER_FREE_SLOT_CAP = 10
SAFETY_MARGIN = 1  # always leave this many slots free for ad-hoc posts


def gql(token: str, query: str, variables: dict) -> dict:
    body = json.dumps({"query": query, "variables": variables}).encode()
    req = urlreq.Request(
        GRAPHQL_URL,
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urlreq.urlopen(req) as resp:
            data = json.loads(resp.read())
    except HTTPError as e:
        data = json.loads(e.read())
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"], indent=2))
    return data["data"]


def asset_for(url: str) -> dict:
    lower = url.lower().split("?", 1)[0]
    if lower.endswith((".mp4", ".mov", ".m4v", ".webm")):
        return {"video": {"url": url}}
    return {"image": {"url": url}}


def _infer_post_type(assets: list[dict], service: str) -> str:
    a = assets[0]
    if service == "instagram":
        return "reel" if "video" in a else "post"
    if "video" in a:
        return "reel"
    return "carousel" if len(assets) > 1 else "post"


def build_input(service: str, channel_id: str, text: str, media_urls: list[str], due_at: str,
                reel_scheduling_type: str | None = None) -> dict:
    assets = [asset_for(u) for u in media_urls]
    inp = {
        "channelId": channel_id,
        "text": text,
        "assets": assets,
        "mode": "customScheduled",
        "schedulingType": "automatic",
        "dueAt": due_at,
    }
    # Reels on channels with reel_scheduling_type="notification" go in as Notify Me,
    # so the user adds trending audio in the Instagram app (API posts can't).
    if service == "instagram" and "video" in assets[0] and reel_scheduling_type:
        inp["schedulingType"] = reel_scheduling_type
    if service == "instagram":
        inp["metadata"] = {
            "instagram": {
                "type": _infer_post_type(assets, service),
                "shouldShareToFeed": True,
            }
        }
    return inp


CREATE_POST = """
mutation ($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess { post { id status } }
    ... on InvalidInputError { message }
    ... on UnauthorizedError { message }
    ... on NotFoundError { message }
    ... on UnexpectedError { message }
    ... on RestProxyError { message }
    ... on LimitReachedError { message }
  }
}
""".strip()


COUNT_SCHEDULED = """
query ($input: PostsInput!) {
  posts(input: $input, first: 50) {
    edges { node { id } }
  }
}
""".strip()


def build_channel_index(cfg: dict) -> dict:
    """channel_key -> {account_name, token_env, service, id, organization_id}"""
    idx = {}
    for account_name, account in cfg["accounts"].items():
        for ch_key, ch in account["channels"].items():
            idx[ch_key] = {
                "account": account_name,
                "token_env": account["token_env"],
                "organization_id": account["organization_id"],
                "service": ch["service"],
                "id": ch["id"],
                "reel_scheduling_type": ch.get("reel_scheduling_type"),
            }
    return idx


def count_scheduled_in_buffer(token: str, organization_id: str, channel_id: str) -> int:
    data = gql(token, COUNT_SCHEDULED, {"input": {
        "organizationId": organization_id,
        "filter": {"channelIds": [channel_id], "status": ["scheduled"]},
    }})
    return len(data.get("posts", {}).get("edges", []))


def main() -> int:
    cfg = json.loads(CHANNELS_FILE.read_text())
    channel_index = build_channel_index(cfg)
    max_per = cfg.get("max_scheduled_per_channel", 4)
    window_h = cfg.get("push_window_hours", 72)

    # Gather tokens
    needed_envs = {info["token_env"] for info in channel_index.values()}
    tokens: dict[str, str] = {}
    for env in needed_envs:
        val = os.environ.get(env)
        if val:
            tokens[env] = val
        else:
            print(f"warning: {env} not set; its channels will be skipped", file=sys.stderr)

    queue = json.loads(QUEUE_FILE.read_text())
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=window_h)
    changed = False

    # ---- Phase 1: mark overdue items as missed --------------------------------
    for item in queue:
        at_dt = datetime.fromisoformat(item["at"].replace("Z", "+00:00"))
        if at_dt > now:
            continue
        if not item.get("pushed"):
            item["pushed"] = {}
        for ch_key in item["to"]:
            existing = item["pushed"].get(ch_key, {})
            if existing.get("status") in ("scheduled", "missed"):
                continue
            # Overdue and never pushed → missed
            item["pushed"][ch_key] = {
                "status": "missed",
                "reason": existing.get("error") or "at time passed before push succeeded",
                "missed_at": now.isoformat(),
            }
            print(f"[miss] {item['name']} -> {ch_key}: {item['pushed'][ch_key]['reason']}")
            changed = True

    # ---- Phase 2: find pending work in the push window ------------------------
    # Build a list of (channel, item) pairs that need pushing
    pending_by_channel: dict[str, list[dict]] = {}
    for item in queue:
        at_dt = datetime.fromisoformat(item["at"].replace("Z", "+00:00"))
        if at_dt <= now or at_dt > horizon:
            continue
        for ch_key in item["to"]:
            if ch_key not in channel_index:
                print(f"[skip] {item['name']}: unknown channel {ch_key}")
                continue
            if item.get("pushed", {}).get(ch_key, {}).get("status") == "scheduled":
                continue
            pending_by_channel.setdefault(ch_key, []).append(item)

    if not pending_by_channel:
        print("no pending items in push window")

    # ---- Phase 3: for each channel with work, check Buffer's live slot count --
    for ch_key, items in pending_by_channel.items():
        info = channel_index[ch_key]
        token = tokens.get(info["token_env"])
        if not token:
            print(f"[skip] {ch_key}: {info['token_env']} missing")
            continue

        try:
            used = count_scheduled_in_buffer(token, info["organization_id"], info["id"])
        except Exception as e:
            print(f"[err] {ch_key}: slot-count query failed: {e}")
            continue

        free = BUFFER_FREE_SLOT_CAP - used - SAFETY_MARGIN
        to_push = max(0, min(max_per, free, len(items)))
        print(f"[slots] {ch_key}: {used}/{BUFFER_FREE_SLOT_CAP} used, {free} free (margin {SAFETY_MARGIN}), pushing {to_push}/{len(items)} pending")

        if to_push <= 0:
            # Record a 'blocked' note on each pending item so queue.json shows the hold
            for item in items:
                item.setdefault("pushed", {})[ch_key] = {
                    "status": "blocked",
                    "reason": f"Buffer at {used}/{BUFFER_FREE_SLOT_CAP}, no room",
                    "attempted_at": now.isoformat(),
                }
            changed = True
            continue

        # ---- Phase 4: actually push --------------------------------------------
        # Push earliest-due first
        items.sort(key=lambda i: i["at"])
        for item in items[:to_push]:
            inp = build_input(info["service"], info["id"], item.get("caption", ""), item["media_urls"], item["at"],
                              info.get("reel_scheduling_type"))
            try:
                data = gql(token, CREATE_POST, {"input": inp})
                res = data["createPost"]
                item.setdefault("pushed", {})
                if res["__typename"] == "PostActionSuccess":
                    item["pushed"][ch_key] = {
                        "buffer_post_id": res["post"]["id"],
                        "status": "scheduled",
                        "pushed_at": now.isoformat(),
                    }
                    print(f"[ok] {item['name']} -> {ch_key}: {res['post']['id']}")
                else:
                    item["pushed"][ch_key] = {
                        "status": "error",
                        "error": res.get("message"),
                        "attempted_at": now.isoformat(),
                    }
                    print(f"[fail] {item['name']} -> {ch_key}: {res.get('message')}")
                changed = True
            except Exception as e:
                print(f"[err] {item['name']} -> {ch_key}: {e}")
                item.setdefault("pushed", {})[ch_key] = {
                    "status": "error",
                    "error": str(e),
                    "attempted_at": now.isoformat(),
                }
                changed = True

    if changed:
        QUEUE_FILE.write_text(json.dumps(queue, indent=2))
        print("queue.json updated")
    else:
        print("no changes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
