"""Sends Mac notifications: new roles in the Direct Consideration newsletter, and assessments and interviews coming up in your sheet.

python watch.py            check once (launchd runs this every 10 minutes)
python watch.py install    start checking in the background, also after a restart
python watch.py uninstall  stop
"""
import os
import plistlib
import re
import subprocess
import sys
import traceback
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import match
import tracker
from app import DATA, read, write
from engine import ResumeError
from postings import _without, text

SITE = "https://directconsideration.com"
STORE = DATA / "openings.json"
ALERTS = DATA / "alerts.json"  # {"sent": {alert: its date}, "tried", "read": when the sheet last was, "warned"}
AHEAD = {"assessment": 2, "interview": 1}  # days before the date for the first alert. The second is on the day.
LABEL = "local.selvedge.watch"
AGENT = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
PREFS = DATA / "role_alerts.json"  # {"only", "never": words separated by commas, "all": ping about every role}


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read(5_000_000).decode("utf-8", "replace")


def roles(page):
    """Each "Apply" link, with the heading above it and the text in between."""
    page = _without(page, r"<(script|style)\b")
    out, title, start = [], "", 0
    for m in re.finditer(r"<h[1-4]\b[^>]*>(.*?)</h[1-4]>|<a\b[^>]*?href=\"(https?://[^\"]+)\"[^>]*>(.*?)</a>", page, re.S):
        if m[1] is not None:
            title, start = " ".join(text(m[1]).split()), m.end()
        elif text(m[3]).lower().startswith("apply"):
            out.append({"title": title, "note": " ".join(text(page[start:m.start()]).split()), "url": text(m[2])})
            start = m.end()
    return out


def notify(title, body):
    script = 'on run argv\ndisplay notification (item 1 of argv) with title (item 2 of argv) sound name "Glass"\nend run'
    # The "-" ends osascript's options, so a heading that starts with "-e" is shown, not run.
    subprocess.run(["osascript", "-", body, title], input=script, text=True, check=True)


def look(role):
    """Read a role's posting to see how well it fits. A posting that can't be read now is tried twice more later."""
    try:
        role["look"] = match.look(role)
    except Exception:  # one odd page mustn't cost anyone the alert
        traceback.print_exc()
        role["look"] = None
    if role["look"] is None:
        role["tries"] = role.get("tries", 0) + 1
        if role["tries"] >= 3:
            role["look"] = {"asked": [], "place": ""}


def check():
    known = read(STORE, {"issues": [], "roles": []})
    found = re.findall(r"<loc>([^<]+/p/[\w-]+)</loc>\s*<lastmod>([\d-]+)", get(f"{SITE}/sitemap.xml"))
    if not found:
        raise SystemExit("The newsletter's list of issues is empty or has changed.")
    first = not known["issues"]
    fresh = [(url, day) for url, day in found if url not in known["issues"] and url.startswith(SITE + "/p/")]
    if first:  # start with the last week, quietly
        known["issues"], fresh = [url for url, _ in fresh[5:]], fresh[:5]
    for url, day in reversed(fresh):
        new = [{**r, "issue": url, "date": day} for r in roles(get(url))]
        known["roles"], known["issues"] = new + known["roles"], known["issues"] + [url]
        write(STORE, known)  # before the ping, so a failed ping can't repeat forever
        if first:
            continue
        for r in new:
            look(r)
        write(STORE, known)
        prefs, rated = read(PREFS, {}), [(r, match.rate(r)) for r in new]
        good = sorted((x for x in rated if match.wanted(*x, prefs)), key=lambda x: ["strong", "", "part", "weak"].index(x[1]["fit"]))
        if good:
            notify(f"{len(good)} new role{'s' * (len(good) != 1)} for you", "; ".join(
                r["title"] + (f" ({len(m['have'])} of {len(m['have']) + len(m['missing'])} skills)" if m["fit"] else "") for r, m in good))
        elif not new:
            notify("New Direct Consideration issue", "No apply links could be read from it. Open it yourself: " + url)
    for r in [r for r in known["roles"] if not r.get("look")][:10]:  # older ones, and any that couldn't be read
        look(r)
    write(STORE, {**known, "checked": datetime.now().isoformat(timespec="seconds")})


def deadlines(now=None):
    """Each assessment and interview pings twice: ahead of time and on the day. The sheet holds dates, not times."""
    now, link = now or datetime.now(), (read(DATA / "sheet.json") or {}).get("url")
    known = {"sent": {}, "tried": "", "read": "", "warned": False, **read(ALERTS, {})}
    if not link or not 8 <= now.hour < 22 or known["tried"] and timedelta(0) <= now - datetime.fromisoformat(known["tried"]) < timedelta(minutes=55):
        return
    pings, today = [], now.date()
    known["tried"] = now.isoformat(timespec="seconds")
    try:
        rows = tracker.parse(tracker.fetch(link))[0]
        known.update(read=known["tried"], warned=False)
    except ResumeError as e:
        rows = (read(DATA / "applications.json") or {}).get("rows", [])
        known["read"] = known["read"] or known["tried"]
        if not known["warned"] and now - datetime.fromisoformat(known["read"]) > timedelta(days=1):
            known["warned"] = True
            pings.append(("Selvedge can't read your sheet", f"Deadline alerts may be out of date. {e}"))
    coming = defaultdict(list)
    for t in tracker.summary(tracker.enrich(rows, today), today)["todo"]:
        if t["due"] and not t["done"] and 0 <= (date.fromisoformat(t["due"]) - today).days <= AHEAD[t["what"]]:
            coming[t["what"], t["company"], t["due"]].append(t["role"])
    known["sent"] = {k: d for k, d in known["sent"].items() if d >= today.isoformat()}
    for (what, company, due), roles in coming.items():
        left = (date.fromisoformat(due) - today).days
        key = f"{what}:{company.casefold()}:{due}:{'day' if left == 0 else 'ahead'}"
        if key not in known["sent"]:
            known["sent"][key] = due
            when = ("today", "tomorrow")[left] if left < 2 else f"in {left} days"
            pings.append((f"{company} {what} {'due ' if what == 'assessment' else ''}{when}", "; ".join(filter(None, dict.fromkeys(roles))) or "See your sheet"))
    write(ALERTS, known)  # before the pings, so a failed ping can't repeat forever
    for title, body in pings:
        notify(title, body)


def run():
    for job in (deadlines, check):  # one failing doesn't stop the other
        try:
            job()
        except Exception:
            traceback.print_exc()


def install():
    AGENT.parent.mkdir(exist_ok=True)
    log = str(DATA / "watch.log")
    DATA.mkdir(exist_ok=True)
    AGENT.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": [sys.executable, str(Path(__file__).resolve())], "StartInterval": 600,
        "RunAtLoad": True, "StandardOutPath": log, "StandardErrorPath": log}))
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)  # in case it's already on
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(AGENT)], check=True)


def uninstall():
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"])
    AGENT.unlink(missing_ok=True)


if __name__ == "__main__":
    {"": run, "install": install, "uninstall": uninstall}["".join(sys.argv[1:])]()
