"""Push due items from queue.json to Buffer across one or more accounts.

Runs on GitHub Actions on a schedule. For each item in queue.json:
 - if not already pushed and its `at` is within the push window → push to Buffer
 - respects per-channel slot cap (so Buffer free plan's 10-limit never fills)
 - marks item.pushed[channel_key] = {buffer_post_id, status, pushed_at}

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


def build_input(service: str, channel_id: str, text: str, media_urls: list[str], due_at: str) -> dict:
    assets = [asset_for(u) for u in media_urls]
    inp = {
        "channelId": channel_id,
        "text": text,
        "assets": assets,
        "mode": "customScheduled",
        "schedulingType": "automatic",
        "dueAt": due_at,
    }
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


def build_channel_index(cfg: dict) -> dict:
    """channel_key -> {account_name, token_env, service, id}"""
    idx = {}
    for account_name, account in cfg["accounts"].items():
        token_env = account["token_env"]
        for ch_key, ch in account["channels"].items():
            idx[ch_key] = {
                "account": account_name,
                "token_env": token_env,
                "service": ch["service"],
                "id": ch["id"],
            }
    return idx


def main() -> int:
    cfg = json.loads(CHANNELS_FILE.read_text())
    channel_index = build_channel_index(cfg)
    max_per = cfg.get("max_scheduled_per_channel", 4)
    window_h = cfg.get("push_window_hours", 72)

    # Collect tokens from env, fail early if any needed one is missing
    needed_envs = {info["token_env"] for info in channel_index.values()}
    tokens: dict[str, str] = {}
    for env in needed_envs:
        val = os.environ.get(env)
        if not val:
            print(f"warning: {env} not set; its channels will be skipped", file=sys.stderr)
            continue
        tokens[env] = val

    queue = json.loads(QUEUE_FILE.read_text())
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=window_h)

    pushed_this_run_by_channel: dict[str, int] = {}
    for item in queue:
        for ch_key, info in item.get("pushed", {}).items():
            if info.get("status") == "scheduled":
                pushed_this_run_by_channel[ch_key] = pushed_this_run_by_channel.get(ch_key, 0) + 1

    changed = False
    for item in queue:
        if not item.get("pushed"):
            item["pushed"] = {}
        at_str = item["at"]
        at_dt = datetime.fromisoformat(at_str.replace("Z", "+00:00"))
        if at_dt <= now or at_dt > horizon:
            continue

        for ch_key in item["to"]:
            if ch_key not in channel_index:
                print(f"[skip] {item['name']}: unknown channel {ch_key}")
                continue
            if ch_key in item["pushed"] and item["pushed"][ch_key].get("status") == "scheduled":
                continue
            if pushed_this_run_by_channel.get(ch_key, 0) >= max_per:
                print(f"[skip] {ch_key} slot cap ({max_per}) reached")
                continue

            info = channel_index[ch_key]
            token = tokens.get(info["token_env"])
            if not token:
                print(f"[skip] {ch_key}: {info['token_env']} missing")
                continue

            inp = build_input(info["service"], info["id"], item.get("caption", ""), item["media_urls"], at_str)
            try:
                data = gql(token, CREATE_POST, {"input": inp})
                res = data["createPost"]
                if res["__typename"] == "PostActionSuccess":
                    item["pushed"][ch_key] = {
                        "buffer_post_id": res["post"]["id"],
                        "status": "scheduled",
                        "pushed_at": now.isoformat(),
                    }
                    pushed_this_run_by_channel[ch_key] = pushed_this_run_by_channel.get(ch_key, 0) + 1
                    print(f"[ok] {item['name']} -> {ch_key}: {res['post']['id']}")
                    changed = True
                else:
                    msg = res.get("message")
                    item["pushed"][ch_key] = {"error": msg, "attempted_at": now.isoformat()}
                    print(f"[fail] {item['name']} -> {ch_key}: {msg}")
                    changed = True
            except Exception as e:
                print(f"[err] {item['name']} -> {ch_key}: {e}")

    if changed:
        QUEUE_FILE.write_text(json.dumps(queue, indent=2))
        print("queue.json updated")
    else:
        print("no changes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
