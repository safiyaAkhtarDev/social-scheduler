"""Open a GitHub issue (GitHub emails the owner) for any queue item that is missed or stuck.

missed = scheduler marked it missed.
stuck  = due within the push window but still not handed to Buffer after a scheduler run
         (usually because the channel already has its max posts in Buffer).
One issue per item+channel+reason; never re-opened once it exists (even if closed).
"""
import json, os, urllib.request
from datetime import datetime, timezone, timedelta

repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
api = f"https://api.github.com/repos/{repo}/issues"
hdr = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

def call(url, data=None):
    req = urllib.request.Request(url, headers=hdr, data=json.dumps(data).encode() if data else None)
    return json.load(urllib.request.urlopen(req))

known = {i["title"] for i in call(api + "?state=all&per_page=100")}
now = datetime.now(timezone.utc)
for q in json.load(open("queue.json", encoding="utf-8")):
    at = datetime.fromisoformat(q["at"].replace("Z", "+00:00"))
    ist = (at + timedelta(hours=5, minutes=30)).strftime("%d %b %H:%M IST")
    for ch in q.get("to", []):
        st = (q.get("pushed") or {}).get(ch, {}).get("status")
        if st == "missed":
            why = "MISSED"
        elif st is None and now < at <= now + timedelta(hours=72):
            why = "NOT IN BUFFER"
        else:
            continue
        title = f"Queue alert: {q['name']} -> {ch} ({why})"
        if title in known:
            continue
        body = (f"**{q['name']}** for **{ch}** is due {ist}.\n\nStatus: **{why}**.\n"
                + ("It was never sent to Buffer before its time passed." if why == "MISSED" else
                   "It is due within 72h but Buffer has no slot for it yet (cap reached) or the scheduler has not run. "
                   "Free a slot or move it, otherwise it may be missed."))
        call(api, {"title": title, "body": body})
        print("opened:", title)
