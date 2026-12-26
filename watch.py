"""Checks the Direct Consideration newsletter for new roles and sends a Mac notification.

python watch.py            check once (launchd runs this every 10 minutes)
python watch.py install    start checking in the background, also after a restart
python watch.py uninstall  stop
"""
import os
import plistlib
import re
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

from app import DATA, read, write
from postings import _without, text

SITE = "https://directconsideration.com"
STORE = DATA / "openings.json"
LABEL = "local.selvedge.watch"
AGENT = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
SOFTWARE = re.compile(r"\b(software|swe|sde|engineer\w*|developer|ml|mle|ai|aiml|infrastructure|systems|data|security|research)\b", re.I)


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
        software = [r["title"] for r in new if SOFTWARE.search(r["title"])]
        if new:
            names = software or [r["title"] for r in new]
            notify(f"{len(names)} new {'software ' if software else ''}role{'s' * (len(names) != 1)}", "; ".join(names))
        else:
            notify("New Direct Consideration issue", "No apply links could be read from it. Open it yourself: " + url)
    write(STORE, {**known, "checked": datetime.now().isoformat(timespec="seconds")})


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
    {"": check, "install": install, "uninstall": uninstall}["".join(sys.argv[1:])]()
