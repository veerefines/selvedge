"""Sends notifications on a Mac or Windows: new roles in the Direct Consideration newsletter and on public SWE job lists, and assessments and interviews coming up.

python watch.py            check once (launchd, or Windows' Task Scheduler, runs this every 10 minutes)
python watch.py now        check once without notifications, and read the postings found. Works without install, and on Linux
python watch.py install    start checking in the background, also after a restart
python watch.py uninstall  stop
"""
import gzip
import http.client
import io
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import match
import postings
import store
import tracker
import windows
from app import DATA, every_application, read, used_links, write
from engine import ResumeError
from postings import _without, text

if os.name == "nt":
    import msvcrt
    only_me = lambda file: msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl
    only_me = lambda file: fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)

SITE = "https://directconsideration.com"
STORE = DATA / "openings.json"
ALERTS = DATA / "alerts.json"  # {"sent": {alert: its date}, "tried", "read": when the sheet last was, "warned"}
AHEAD = {"assessment": 2, "interview": 1}  # days before the date for the first alert. The second is on the day.
ICON = "favicon-512x512.png"  # the one on a solid square: the plain dark S can't be seen on a dark notification
LABEL = "local.selvedge.watch"
AGENT = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
ALERTS_ON = DATA / "alerts-on"  # there while they're on, on Windows
APP = DATA / "Selvedge.app"  # shows the notifications, so they carry the logo
PREFS = DATA / "role_alerts.json"  # {"only", "never": words separated by commas, "all": ping about every role}


RAW = "https://raw.githubusercontent.com"
LISTS = {  # public lists on GitHub that are kept up daily. {address: (whose, what kind of role)}
    f"{RAW}/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json": ("SimplifyJobs", "Internship"),
    f"{RAW}/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json": ("SimplifyJobs", "New grad"),
    f"{RAW}/speedyapply/2027-SWE-College-Jobs/main/README.md": ("SpeedyApply", "Internship"),
    f"{RAW}/speedyapply/2027-SWE-College-Jobs/main/NEW_GRAD_USA.md": ("SpeedyApply", "New grad"),
    f"{RAW}/TheoXiong7/Summer-2027-SWE-Internships/main/ALL_ROLES.md": ("SWE Job Lists", "Internship"),
    f"{RAW}/TheoXiong7/2027-New-Grad-SWE-Jobs/main/ALL_ROLES.md": ("SWE Job Lists", "New grad"),
}
RECENT, EVERY = 14, timedelta(hours=2)  # days a listed role is shown, and how often the lists are read
FIELDS = re.compile(r"Software|AI|Data|Quant")
BOARD = "https://swejoblists.com/"  # its lists link to a page of its own for each role, which has the employer's link
USA = re.compile(r", [A-Z]{2}$|\bUSA?\b|United States|^(?:NYC|SF|LA|DC|Remote)$")  # shortcut: US roles only, add places here for others


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
    for wait in (3, 10, 0):
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                data = res.read(30_000_000)
                if data[:2] == b"\x1f\x8b":
                    with gzip.open(io.BytesIO(data)) as f:
                        data = f.read(60_000_000)
                return data.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429 or not wait:
                raise
            time.sleep(wait)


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


def listed(body, whose, kind, today):
    """The recent US software roles on one list: [{"title", "note", "url", "date", "list"}]."""
    out, since = [], (today - timedelta(days=RECENT)).isoformat()
    if body.lstrip().startswith("["):
        for x in json.loads(body):
            day = date.fromtimestamp(x["date_posted"]).isoformat()
            if x["active"] and x.get("is_visible", True) and day >= since and FIELDS.match(x.get("category") or "") and any(map(USA.search, x["locations"])):
                terms = ", ".join(t for t in x.get("terms") or [] if t != "N/A")
                out.append((x["company_name"], x["title"], "; ".join(x["locations"][:3]) + (f" +{len(x['locations']) - 3}" if len(x["locations"]) > 3 else ""), x["url"], day, terms))
    elif BOARD in body:  # a table: company, role, place, how likely a visa is, and "3d" or "Dec 4"
        for row in body.split("\n"):
            m = re.fullmatch(r"\| \[(.+?)\]\(https://swejoblists\.com/company/\S*?\) \| \[(.+)\]\((https://swejoblists\.com/jobs/[\w-]+)\S*?\) \| (.*) \| \W*(\w*) \| (?:(\d+)d|(\w{3})\s(\d+)) \|", row.strip())
            if not m or not match.SOFTWARE.search(m[2]):
                continue
            sponsor = m[5].lower() if m[5] in ("Yes", "Likely", "Unlikely", "No") else ""
            day = today - timedelta(days=int(m[6])) if m[6] else datetime.strptime(f"{m[7]} {m[8]} {today.year}", "%b %d %Y").date()
            day = day.replace(year=day.year - 1) if day > today else day
            if (today - day).days <= RECENT and (sponsor in ("yes", "likely") or USA.search(m[4])):  # a US visa means a US role, for places that don't name a state
                out.append((text(m[1]), text(m[2]), text(m[4]), m[3], day.isoformat(), "", {"sponsor": sponsor}))
    else:  # a table: company, role, place, sometimes pay, link, age
        for row in body.split("\n"):
            cells = [c.strip() for c in row.strip().strip("|").split(" | ")]
            links = re.findall(r'href="(https?://[^"]+)"', row)
            if len(cells) >= 5 and len(links) > 1 and (age := re.fullmatch(r"(\d+)d", cells[-1])) and int(age[1]) <= RECENT:
                out.append((text(cells[0]), text(cells[1]), text(cells[2]), text(links[-1]), (today - timedelta(days=int(age[1]))).isoformat(), ""))
    return [{"title": f"{who.strip()}: {role.strip()}", "note": f"{kind}{', ' + terms if terms else ''}. {place}", "url": url, "date": day, "list": whose, **(more[0] if more else {})}
            for who, role, place, url, day, terms, *more in out if url.startswith("https://")]


def same(url):
    """One job's address, without the tracking added to it."""
    parts = urlsplit(url)
    ids = [f"{k}={v[0]}" for k, v in sorted(parse_qs(parts.query).items()) if re.search(r"jid|pid|(?:job|req|opportunity|posting)_?id|^(?:id|job|gni|jk)$", k, re.I)]
    return re.sub(r"^www\.", "", parts.netloc.lower()) + re.sub(r"/(?:apply|application)?/?$", "", parts.path) + "?" + "&".join(ids)


def check_lists(now=None, quiet=False):
    """Bring the listed roles up to date. New ones are marked until announce() has told you about them.
    quiet: read the lists now, and leave nothing to announce. Returns whether any could be read."""
    now, known = now or datetime.now(), read(STORE, {"issues": [], "roles": []})
    if not quiet and known.get("listed") and now - datetime.fromisoformat(known["listed"]) < EVERY:
        return
    had = {same(r.get("page") or r["url"]): r for r in known["roles"]}
    old = [r for r in known["roles"] if r.get("list")]
    lists = {r["list"] for r in old}
    names, found, failed = set(), {}, set()
    for url, (whose, kind) in LISTS.items():
        try:
            rows = listed(get(url), whose, kind, now.date())
            if not rows:
                raise ValueError("no roles")
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as e:  # one list being down or changed doesn't lose what it had
            print(f"{now:%Y-%m-%d %H:%M} couldn't read {url}: {e!r}")
            failed.add((whose, kind))
            continue
        for r in rows:
            key, name = same(r["url"]), r["title"].casefold()
            if key in found or (name, r["note"].partition(". ")[2][:12]) in names or key in had and not had[key].get("list"):
                continue
            names.add((name, r["note"].partition(". ")[2][:12]))
            found[key] = {**r, **{k: had[key][k] for k in ("look", "tries", "new", "url", "page") if key in had and k in had[key]}}
    since = (now.date() - timedelta(days=RECENT)).isoformat()
    for r in old:
        if (r["list"], r["note"].partition(",")[0].partition(".")[0]) in failed and r["date"] >= since:
            found.setdefault(same(r.get("page") or r["url"]), r)
    if len(failed) == len(LISTS):
        return False
    fresh = [r for key, r in found.items() if key not in had]
    known["roles"] = sorted([r for r in known["roles"] if not r.get("list")] + list(found.values()), key=lambda r: r["date"], reverse=True)
    first, known["listed"] = not known.get("listed"), now.isoformat(timespec="seconds")
    if not first and not quiet:
        for r in fresh:
            if r["list"] in lists:  # a list that was only just added would be hundreds at once
                r["new"] = True
    write(STORE, known)
    store.prune(used_links())
    if first or quiet:
        return True
    for r in [r for r in known["roles"] if r.get("new") and not r.get("look")][:40]:  # check() looks at the rest, some each time it runs
        look(r)
    write(STORE, known)
    return True


def announce():
    """Ping once about listed roles that have been looked at since. Only strong matches: these lists add dozens a day."""
    known, prefs = read(STORE, {"issues": [], "roles": []}), read(PREFS, {})
    ready = [r for r in known["roles"] if r.get("new") and r.get("look")]
    if not ready:
        return
    for r in ready:
        del r["new"]
    write(STORE, known)  # before the ping, so a failed ping can't repeat forever
    first = {id(r) for r in match.once(known["roles"])}
    me = match.person(read(DATA / "answers.json", {}))
    rated = [(r, match.rate(r, me=me)) for r in ready if id(r) in first]
    good = [(r, m) for r, m in rated if match.wanted(r, m, prefs) and (m["fit"] == "strong" or prefs.get("all"))]
    if good:
        more = f"; and {len(good) - 3} more" if len(good) > 3 else ""
        notify(f"{len(good)} new role{'s' * (len(good) != 1)} for you", "; ".join(f"{r['title']} ({m['score']}% match)" if m["fit"] else r["title"] for r, m in good[:3]) + more)


# Shows what notify() left for it. Opened with nothing to show, it was a click on a notification, so it opens the page that one was about.
SCRIPT = """on run
    set here to do shell script "dirname " & quoted form of POSIX path of (path to me)
    try
        set said to paragraphs of (read POSIX file (here & "/alert.txt") as «class utf8»)
        do shell script "rm " & quoted form of (here & "/alert.txt")
    on error
        try
            do shell script "curl -s -o /dev/null -m 3 http://127.0.0.1:5050/"
        on error
            display alert "Selvedge isn't running" message "Start it in Terminal, as its README describes, then open http://127.0.0.1:5050."
            return
        end try
        set pageName to "roles"
        try
            set pageName to read POSIX file (here & "/alert_page.txt") as «class utf8»
        end try
        open location "http://127.0.0.1:5050/#" & pageName
        return
    end try
    display notification (item 2 of said) with title (item 1 of said) sound name "Glass"
    delay 1
end run"""


def make_app():
    """Build the small app that shows notifications, with Apple's own tools."""
    quiet = lambda *args: subprocess.run([str(a) for a in args], check=True, capture_output=True)
    with tempfile.TemporaryDirectory() as tmp:
        app, icons = Path(tmp) / "Selvedge.app", Path(tmp) / "icon.iconset"
        quiet("osacompile", "-o", app, "-e", SCRIPT)
        icons.mkdir()
        for size in (16, 32, 128, 256, 512):
            for scale, name in ((1, f"icon_{size}x{size}.png"), (2, f"icon_{size}x{size}@2x.png")):
                quiet("sips", "-z", size * scale, size * scale, Path(__file__).parent / "brand" / ICON, "--out", icons / name)
        quiet("iconutil", "-c", "icns", icons, "-o", app / "Contents/Resources/applet.icns")
        (app / "Contents/Resources/Assets.car").unlink(missing_ok=True)  # Apple's own icon, which would win
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        info.pop("CFBundleIconName", None)
        info.update(CFBundleIdentifier="local.selvedge.alerts", CFBundleName="Selvedge", LSUIElement=True, SelvedgeIcon=ICON)
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        quiet("codesign", "--force", "--deep", "--sign", "-", app)
        shutil.rmtree(APP, ignore_errors=True)
        shutil.move(app, APP)


def up_to_date():
    try:
        return plistlib.loads((APP / "Contents/Info.plist").read_bytes()).get("SelvedgeIcon") == ICON
    except (OSError, ValueError):
        return False


def notify(title, body, page="roles"):
    """page: the one a click opens."""
    if os.name == "nt":
        return windows.notify(title, body, page)
    if not up_to_date():  # so it has the logo, also for someone who never turned the alerts on
        try:
            make_app()
        except (OSError, subprocess.SubprocessError):
            pass
    if APP.exists():
        (APP.parent / "alert_page.txt").write_text(page)
        (APP.parent / "alert.txt").write_text("\n".join(" ".join(t.split()) for t in (title, body)))
        try:
            subprocess.run(["open", "-W", "-g", str(APP)], check=True, timeout=30)
            return
        except (OSError, subprocess.SubprocessError):  # shown the plain way instead
            (APP.parent / "alert.txt").unlink(missing_ok=True)
    script = 'on run argv\ndisplay notification (item 1 of argv) with title (item 2 of argv) sound name "Glass"\nend run'
    # The "-" ends osascript's options, so a heading that starts with "-e" is shown, not run.
    subprocess.run(["osascript", "-", body, title], input=script, text=True, check=True)


def look(role):
    """Read a role's posting to see how well it fits. A posting that can't be read now is tried twice more later."""
    if role["url"].startswith(BOARD) and not role.get("page"):
        try:  # the employer's own link, so it can be applied to, and isn't listed twice
            link = re.search(r'<a href="(https?://[^"\s]+)"[^>]*\bdata-apply\b', get(role["url"]))
            role["page"], role["url"] = role["url"], tracker.clean(text(link[1])) if link else role["url"]
        except (OSError, http.client.HTTPException):
            pass  # its own page can be read too
    if "myworkdayjobs" in role["url"]:
        time.sleep(3)  # Workday turns away anyone who asks too fast
    before = role.get("look")
    try:
        role["look"] = match.look(role)
    except Exception:  # one odd page mustn't cost anyone the alert
        traceback.print_exc()
        role["look"] = None
    if role["look"] is None:
        role["look"], role["tries"] = before, role.get("tries", 0) + 1  # what an earlier version read is better than nothing
        if role["tries"] >= 3:
            role["look"] = {**(before or {"asked": [], "place": ""}), "v": match.VERSION}


def check(quiet=False):
    """Read the newsletter's new issues. quiet: only save their roles, without a notification or reading the postings."""
    known = read(STORE, {"issues": [], "roles": []})
    found = re.findall(r"<loc>([^<]+/p/[\w-]+)</loc>\s*<lastmod>([\d-]+)", get(f"{SITE}/sitemap.xml"))
    if not found:
        raise ValueError("The newsletter's list of issues is empty or has changed.")
    first = not known["issues"]
    fresh = [(url, day) for url, day in found if url not in known["issues"] and url.startswith(SITE + "/p/")]
    if first:  # start with the last week, quietly
        known["issues"], fresh = [url for url, _ in fresh[5:]], fresh[:5]
    for url, day in reversed(fresh):
        new = [{**r, "issue": url, "date": day} for r in roles(get(url))]
        known["roles"], known["issues"] = new + known["roles"], known["issues"] + [url]
        write(STORE, known)  # before the ping, so a failed ping can't repeat forever
        if first or quiet:
            continue
        for r in new:
            look(r)
        write(STORE, known)
        me = match.person(read(DATA / "answers.json", {}))
        prefs, rated = read(PREFS, {}), [(r, match.rate(r, me=me)) for r in new]
        good = sorted((x for x in rated if match.wanted(*x, prefs)), key=lambda x: ["strong", "", "part", "weak"].index(x[1]["fit"]))
        if good:
            notify(f"{len(good)} new role{'s' * (len(good) != 1)} for you", "; ".join(
                r["title"] + (f" ({m['score']}% match)" if m["fit"] else "") for r, m in good))
        elif not new:
            notify("New Direct Consideration issue", "No apply links could be read from it. Open it yourself: " + url)
    if quiet:
        return
    for r in [r for r in known["roles"] if (r.get("look") or {}).get("v") != match.VERSION][:60]:  # older ones, and any that couldn't be read
        look(r)
    write(STORE, {**known, "checked": datetime.now().isoformat(timespec="seconds")})


def deadlines(now=None):
    """Each assessment and interview pings twice: ahead of time and on the day. They come from what was marked in Selvedge, and the sheet if there is one."""
    now, link = now or datetime.now(), (read(DATA / "sheet.json") or {}).get("url")
    known = {"sent": {}, "tried": "", "read": "", "warned": False, **read(ALERTS, {})}
    if not 8 <= now.hour < 22 or known["tried"] and timedelta(0) <= now - datetime.fromisoformat(known["tried"]) < timedelta(minutes=55):
        return
    pings, today = [], now.date()
    known["tried"] = now.isoformat(timespec="seconds")
    try:
        rows = tracker.parse(tracker.fetch(link))[0] if link else []
        known.update(read=known["tried"], warned=False)
    except ResumeError as e:
        rows = (read(DATA / "applications.json") or {}).get("rows", [])
        known["read"] = known["read"] or known["tried"]
        if not known["warned"] and now - datetime.fromisoformat(known["read"]) > timedelta(days=1):
            known["warned"] = True
            pings.append(("Selvedge can't read your sheet", f"Deadline alerts may be out of date. {e}"))
    coming = defaultdict(list)
    for t in tracker.summary(tracker.enrich(every_application(rows), today), today)["todo"]:
        if t["due"] and not t["done"] and 0 <= (date.fromisoformat(t["due"]) - today).days <= AHEAD[t["what"]]:
            coming[t["what"], t["company"], t["due"]].append(t["role"])
    known["sent"] = {k: d for k, d in known["sent"].items() if d >= today.isoformat()}
    for (what, company, due), roles in coming.items():
        left = (date.fromisoformat(due) - today).days
        key = f"{what}:{company.casefold()}:{due}:{'day' if left == 0 else 'ahead'}"
        if key not in known["sent"]:
            known["sent"][key] = due
            when = ("today", "tomorrow")[left] if left < 2 else f"in {left} days"
            pings.append((f"{company} {what} {'due ' if what == 'assessment' else ''}{when}", "; ".join(filter(None, dict.fromkeys(roles))) or "See Applications"))
    write(ALERTS, known)  # before the pings, so a failed ping can't repeat forever
    for title, body in pings:
        notify(title, body, page="applications/overview")


def run():
    for job in (deadlines, check, check_lists, announce):  # one failing doesn't stop the others
        try:
            job()
        except Exception:
            traceback.print_exc()


def read_postings():
    """Read the newest postings that haven't been, then ones from before their pay, visa rules and text were kept, saving as it goes so the page fills in."""
    known, lock, done, sites, had = read(STORE), threading.Lock(), 0, defaultdict(list), store.had()
    for r in sorted((r for r in known["roles"] if "facts" not in (r.get("look") or {}) or store.FILE and tracker.clean(r["url"]) not in had), key=lambda r: (not r.get("look"), r["date"]), reverse=True)[:150]:
        sites[postings.system(r["url"]) or urlsplit(r["url"]).netloc.lower().removeprefix("www.")].append(r)

    def one_site(roles):  # one posting at a time, so no site is asked for several at once
        nonlocal done
        for r in roles:
            seen = dict(r)  # a copy, because another thread may be saving r
            look(seen)
            if r.get("look") or seen["look"]:  # one that can't be read again keeps what was known
                seen["look"] = {"visa": "", "facts": {}, **(r.get("look") or {}), **(seen["look"] or {})}
            with lock:
                r.update(seen)
                done += 1
                if done % 10 == 0:
                    write(STORE, known)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one_site, sites.values()))
    write(STORE, known)


def now():
    """Check right away, without notifications. Returns the exit code: 1 if nothing could be read."""
    got = False
    for source in (check, check_lists):  # one failing doesn't stop the other
        try:
            got = source(quiet=True) is not False or got
        except Exception:
            traceback.print_exc()
    if not got:  # probably offline, so the postings aren't tried: each only gets three tries
        return 1
    read_postings()
    write(STORE, {**read(STORE), "checked": datetime.now().isoformat(timespec="seconds")})
    return 0


def alone(job):
    """Run it, unless another copy is running: both would save the roles, and one would lose the other's."""
    DATA.mkdir(exist_ok=True)
    with open(DATA / "watch.lock", "w") as f:
        try:
            only_me(f)
        except OSError:
            return 0
        return job()


def install():
    if os.name == "nt":
        windows.schedule()
        ALERTS_ON.touch()
        return notify("Selvedge alerts are on", "New roles and dates coming up will look like this. Click one to open it.")
    AGENT.parent.mkdir(exist_ok=True)
    log = str(DATA / "watch.log")
    DATA.mkdir(exist_ok=True)
    AGENT.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": [sys.executable, str(Path(__file__).resolve())], "StartInterval": 600,
        "RunAtLoad": True, "StandardOutPath": log, "StandardErrorPath": log}))
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)  # in case it's already on
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(AGENT)], check=True)
    try:
        if not up_to_date():  # a new copy may need permission again
            make_app()
    except (OSError, subprocess.SubprocessError) as e:
        print(f"Alerts are on, but they'll have a plain icon: {e}")
    notify("Selvedge alerts are on", "New roles and dates coming up will look like this. Click one to open it.")
    print("Alerts are on. If your Mac asks whether Selvedge may send notifications, choose Allow.")


def uninstall():
    if os.name == "nt":
        windows.unschedule()
        return ALERTS_ON.unlink(missing_ok=True)
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"])
    AGENT.unlink(missing_ok=True)
    shutil.rmtree(APP, ignore_errors=True)


if __name__ == "__main__":
    if sys.stdout is None:  # Windows runs it without a window, so there's nowhere to write to
        sys.stdout = sys.stderr = open(DATA / "watch.log", "a", encoding="utf-8", buffering=1)
    sys.exit({"": lambda: alone(run), "now": lambda: alone(now), "install": install, "uninstall": uninstall}["".join(sys.argv[1:])]())
