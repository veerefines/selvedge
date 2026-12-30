"""Adds up the user's applications: the ones marked in Selvedge, and a Google Sheet shared by link if they keep one. Never writes to the sheet. No AI."""
import csv
import http.client
import io
import re
from math import comb
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from statistics import median, quantiles
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from engine import ResumeError

# What we keep: our name -> the sheet's column. Recruiter names, emails and note text are never kept.
NEEDED = {"date": "Date Applied", "company": "Company", "role": "Job Title", "stage": "Current Stage"}
USEFUL = {"resume": "Resume Version", "url": "Job URL", "apply_url": "Application URL", "oa_received": "OA Received Date",
          "oa_due": "OA Due Date", "oa_done": "OA Completed Date", "interview_received": "Interview Received Date",
          "interview": "Interview Date"}
DATES = ("date", "oa_received", "oa_due", "oa_done", "interview_received", "interview")
FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%b %d, %Y", "%d %b %Y")
# The stages Selvedge offers, in order, in the words the rest of this file looks for, and the dates that say one was reached.
STAGES = {"Application Sent": (), "OA Received": ("oa_received",), "OA Completed": ("oa_done",), "Interview Received": ("interview_received",),
          "Interview Scheduled": ("interview",), "Interview Completed": (), "Offer": (), "Rejected": ("rejected",), "Withdrawn": ()}
STAMPED = {"OA Received": "oa_received", "OA Completed": "oa_done", "Interview Received": "interview_received", "Interview Scheduled": "interview_received",
           "Interview Completed": "interview", "Rejected": "rejected"}  # the date that's today when a stage is reached
# Read when the sheet has them, without a word when it doesn't.
EXTRA = {"source": "Source"}
# A rejection's date is often only written in these. The date is kept, the rest of the text never is.
SAID = ("next action", "notes")
REJECTED = re.compile(r"\breject\w*[^.;]{0,25}?(\d{1,2}/\d{1,2}/\d{4})", re.I)
KINDS = (  # by job title, first match wins
    ("AI and machine learning", r"\b(ai|ml|genai|llms?|nlp)\b|machine learning|deep learning|artificial|robotic|perception|computer vision"),
    ("Product and design", r"\bproduct (manage|design|owner)|\bu[ix]\b"),
    ("Data", r"\bdata|analytics"),
    ("Security", r"secur|cyber"),
    ("Cloud and systems", r"cloud|infrastructure|platform|devops|\bsre\b|reliability|\bsystems?\b|network|embedded|firmware|kernel"),
    ("Web and mobile", r"full.?stack|front.?end|\bweb\b|mobile|\bios\b|android"),
    ("Software engineering", r"software|developer|\bsde\b|\bswe\b|back.?end|application development"),
    ("Solutions and consulting", r"solution|forward deploy|consult|advisory|business|strateg|sales"),
    ("IT and support", r"\bit\b|information technology|support|operations"),
)


def fetch(link):
    """The tab a sheet link points to, as CSV text."""
    sheet, tab = re.match(r"https://docs\.google\.com/spreadsheets/d/([\w-]+)", link), re.search(r"[?&#]gid=(\d+)", link)
    if not sheet or not tab:
        raise ResumeError("That has to be a Google Sheets link to one tab, ending in gid= and a number. Open the tab and copy the address from your browser's address bar.")
    url = f"https://docs.google.com/spreadsheets/d/{sheet[1]}/export?format=csv&gid={tab[1]}"
    private = "Google didn't let Selvedge read the sheet. Check that it's still shared with anyone who has the link, and that the tab still exists."
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as res:
            if res.headers.get_content_type() != "text/csv":  # a sign-in page
                raise ResumeError(private)
            return res.read(20_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise ResumeError(private if e.code in (400, 401, 403, 404, 410) else f"Google Sheets had a problem (error {e.code}).")
    except (OSError, http.client.HTTPException):
        raise ResumeError("Couldn't reach Google Sheets.")


def day(value):
    """An ISO date, or "" when it can't be read."""
    for f in FORMATS:
        try:
            return datetime.strptime(value.strip(), f).date().isoformat()
        except ValueError:
            pass
    return ""


def parse(text):
    """(applications, names of useful columns the sheet doesn't have)"""
    table = list(csv.reader(io.StringIO(text, newline="")))
    tidy = lambda c: " ".join(c.split()).casefold()
    wanted = {tidy(c) for c in (NEEDED | USEFUL).values()}
    top = max(range(min(len(table), 10)), key=lambda i: len(wanted & {tidy(c) for c in table[i]}), default=None)
    head = [tidy(c) for c in table[top]] if top is not None else []
    lost = [c for c in NEEDED.values() if tidy(c) not in head]
    if lost:
        raise ResumeError(f"The sheet has no column called {' or '.join(lost)}. Was it renamed?")
    at = {k: head.index(tidy(c)) for k, c in (NEEDED | USEFUL | EXTRA).items() if tidy(c) in head}
    said = [head.index(c) for c in SAID if c in head]
    rows = []
    for cells in table[top + 1:]:
        row = {k: " ".join(cells[at[k]].split()) if k in at and at[k] < len(cells) else "" for k in NEEDED | USEFUL | EXTRA}
        if row["company"] or row["role"]:
            found = next((m[1] for i in said if i < len(cells) and (m := REJECTED.search(cells[i]))), "")
            rows.append({**row, **{k: day(row[k]) for k in DATES}, "rejected": day(found)})
    if not rows:
        raise ResumeError("The sheet has no applications in it.")
    return rows, [c for k, c in USEFUL.items() if k not in at]


def _once(pairs):
    """{key: value} for the keys that appear exactly once."""
    seen = defaultdict(list)
    for key, value in pairs:
        if key:
            seen[key].append(value)
    return {k: v[0] for k, v in seen.items() if len(v) == 1}


@lru_cache(8192)  # asked for the same few thousand links over and over
def clean(url):
    """One posting's address without the tracking added to it. index.html does the same."""
    try:
        u = urlsplit(url.strip())
        query = urlencode([(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not re.fullmatch(r"utm_.*|gh_src|lever-source.*|source|src|ref", k, re.I)])
    except ValueError:
        return url.strip()
    return urlunsplit((u.scheme, u.netloc.lower(), re.sub(r"(?:/(?:apply|application)(?:/(?:applyManually|autofillWithResume|useMyLastApplication))?)?/?$", "", u.path), query, u.fragment if "/" in u.fragment else ""))


def _name(x):
    # Punctuation differs between a sheet and a posting: "Intern, Fall (Remote)" and "Intern - Fall - Remote". C, C++ and C# don't.
    return x["company"].casefold(), " ".join(re.findall(r"[\w+#]+", x["role"].casefold()))


def match(rows, jobs):
    """Link rows to Selvedge jobs by posting link, then company and role. Anything ambiguous stays unlinked.
    jobs: [{"id", "url", "company", "role", "resume"}], where resume is the base of the version marked final, or ""."""
    rows, by_id, found = [{**r, "job": ""} for r in rows], {j["id"]: j for j in jobs}, {}
    for of_job, of_row in ((lambda j: {clean(j["url"])}, lambda r: {clean(r["url"]), clean(r["apply_url"])}),
                           (lambda j: {_name(j)}, lambda r: {_name(r)})):
        theirs = _once((k, j["id"]) for j in jobs for k in of_job(j))
        ours = _once((k, n) for n, r in enumerate(rows) for k in of_row(r))
        for key in theirs.keys() & ours.keys():
            if theirs[key] not in found.values() and ours[key] not in found:
                found[ours[key]] = theirs[key]
    for n, job_id in found.items():
        rows[n]["job"] = job_id
        rows[n]["resume"] = rows[n]["resume"] or by_id[job_id]["resume"]
        rows[n]["tailored"] = by_id[job_id].get("tailored", "")
    return rows


def moved(entry, stage, today, stamp=True):
    """An application at a new stage, with the day it got there. Going back a stage takes back the dates of the later ones, so a slip isn't counted.
    stamp: False for one that happened earlier, on a day nobody has said."""
    names, ended = list(STAGES), ("Rejected", "Withdrawn")
    later = [d for s in (ended if stage in ended else names[names.index(stage) + 1:]) for d in STAGES[s]]
    entry = {k: v for k, v in entry.items() if k not in later}
    day = STAMPED.get(stage)
    return {**entry, "stage": stage, **({day: entry.get(day) or today} if day and stamp else {})}


def together(rows, own):
    """The sheet's rows and the ones marked in Selvedge, each application once. The sheet's version of it wins."""
    def by_link(o, r):
        return o["url"] and clean(o["url"]) in (clean(r["url"]), clean(r["apply_url"]))

    def by_name(o, r):  # one company often has several openings with one title, so different links need the same week too
        near = not (o["date"] and r["date"]) or abs(date.fromisoformat(o["date"]) - date.fromisoformat(r["date"])).days <= 7
        return _name(o) == _name(r) and (near or not o["url"] or not (r["url"] or r["apply_url"]))
    left, own = list(rows), list(own)
    for same in (by_link, by_name):  # every link first, so a name can't take the row that's another one's
        for o in list(own):
            if twin := next((r for r in left if same(o, r)), None):
                left.remove(twin)
                own.remove(o)
    return rows + own


ENOUGH = 20  # answered or long-quiet applications a resume needs before it's compared


def by_chance(a, n, b, m):
    """How often chance alone would put a of n and b of m at least this far apart (Fisher's exact test, both sides)."""
    ways = lambda k: comb(n, k) * comb(m, a + b - k)
    return sum(w for k in range(max(0, a + b - m), min(n, a + b) + 1) if (w := ways(k)) <= ways(a)) / comb(n + m, a + b)


def best_resume(rows):
    """[{"title", "rows": [{"name", "sent", "settled", "forward"}], "says"}] by resume and by how much it was tailored.
    An application counts once it's been answered or has been quiet for 30 days, so new ones don't drag a resume down."""
    out = []
    for title, key in (("By resume", "resume"), ("By how it was tailored", "tailored")):
        groups = {}
        for r in rows:
            if r.get(key):
                groups.setdefault(r[key], []).append(r)
        table = []
        for name, own in groups.items():
            done = [r for r in own if r["outcome"] != "waiting" or (r["days"] or 0) >= 30]
            table.append({"name": name, "sent": len(own), "settled": len(done), "forward": sum(r["forward"] for r in done)})
        table.sort(key=lambda t: (-(t["settled"] >= ENOUGH), -t["forward"] / max(t["settled"], 1), -t["sent"]))
        fair = [t for t in table if t["settled"] >= ENOUGH]
        if len(fair) < 2:
            says = f"Too few to tell. This needs at least two with {ENOUGH} applications each that were answered or have been quiet for a month."
        else:
            best, last = fair[0], fair[-1]
            chance = by_chance(best["forward"], best["settled"], last["forward"], last["settled"]) * (len(fair) * (len(fair) - 1) / 2)  # every pair is a chance to be fooled
            says = (f"{best['name']} got further more often than {last['name']}, by more than chance usually explains. The jobs you used each for may still be part of it."
                    if chance < 0.05 else "No clear winner. Differences this size often come from chance.")
        out.append({"title": title, "rows": table, "says": says})
    return out


def outcome(stage):
    """Each application counts once, by where it stands now."""
    s = stage.casefold()
    if s == "rejected":
        return "no"
    if "offer" in s or "interview" in s:
        return "talk"
    return "test" if s.startswith("oa ") else "waiting" if s == "application sent" else "other"


def enrich(rows, today):
    """Rows with what the charts need: outcome, kind of role, and days between dates.
    `on` is a date that can be trusted: a mistyped year would stretch the charts over decades."""
    out = []
    for r in rows:
        r = {**dict.fromkeys((*NEEDED, *USEFUL, *EXTRA, "rejected"), ""), **r}  # a saved copy can be from before a column was read
        on = date.fromisoformat(r["date"]) if r["date"] else None
        if on and not today - timedelta(730) <= on <= today + timedelta(1):
            on = None
        since = lambda iso: gap if on and iso and (gap := (date.fromisoformat(iso) - on).days) >= 0 else None
        now, title = outcome(r["stage"]), r["role"].casefold()
        # The stage only says where things are now, so a rejection after an interview is known from its dates.
        test = now == "test" or bool(r["oa_received"] or r["oa_done"])
        talk = now == "talk" or bool(r["interview_received"] or r["interview"])
        out.append({**r, "on": on.isoformat() if on else "", "outcome": now, "test": test, "talk": talk, "forward": test or talk,
                    "kind": next((k for k, p in KINDS if re.search(p, title)), "Other"),
                    "days": since(r["rejected"]) if now == "no" else since(today.isoformat()) if now == "waiting" else None,
                    "yes_days": since(min(filter(None, (r["oa_received"], r["interview_received"])), default=""))})
    return out


def slow(rows):
    """(days within which three quarters of rejections came, how many had a date), or None if too few did."""
    no = [r["days"] for r in rows if r["outcome"] == "no" and r["days"] is not None]
    return (round(quantiles(no, n=4, method="inclusive")[2]), len(no)) if len(no) >= 20 else None


def follow_ups(rows, today, name=""):
    """Companies worth a message, one entry each, warmest first: [{"key", "company", "what", "days", "roles", "more", "subject", "text"}].
    An interview or assessment counts after a week. A plain application has to be quieter than usual, but not dead."""
    usual = max(14, (slow(rows) or (21,))[0])
    found, out, spoken = defaultdict(list), [], lambda iso: f"{date.fromisoformat(iso):%B} {date.fromisoformat(iso).day}"
    for r in rows:
        stage = r["stage"].casefold()
        if stage == "interview completed":
            what, since, wait = "interview", r["interview"], 7
        elif r["outcome"] == "test" and (r["oa_done"] or stage == "oa completed"):
            what, since, wait = "assessment", r["oa_done"], 7
        elif r["outcome"] == "waiting" and r["on"]:
            what, since, wait = "application", r["on"], usual + 1
        else:
            continue
        days = (today - date.fromisoformat(since)).days if since else None
        if r["company"] and (days is None or wait <= days and (what != "application" or days <= 60)):
            found[r["company"].casefold(), what].append((days, since, r))
    order = ("interview", "assessment", "application")
    for (company, what), group in sorted(found.items(), key=lambda x: (order.index(x[0][1]), min(d if d is not None else 999 for d, _, _ in x[1]))):
        if any((company, warmer) in found for warmer in order[:order.index(what)]):
            continue  # one message to a company is enough
        group.sort(key=lambda x: x[0] if x[0] is not None else 999)
        days, since, first = group[0]
        titles = list(dict.fromkeys(" ".join(r["role"].split()) for _, _, r in group if r["role"].strip()))
        named = " and ".join(titles[:2])
        role = (f"several roles at {first['company']}, including {named}," if len(titles) > 2 else
                f"the {named} role{'s' if len(titles) > 1 else ''} at {first['company']}" if titles else f"a role at {first['company']}")
        on = f" on {spoken(since)}" if since and len({s for _, s, _ in group}) == 1 else ""
        opening = {"interview": f"Thank you again for speaking with me{on} about {role.rstrip(",")}. I'm still interested and wanted to ask whether there's an update on next steps.",
                   "assessment": f"I completed the assessment for {(role + on).rstrip(",")}. I'm still interested and wanted to ask whether there's an update on next steps.",
                   "application": f"I applied for {role}{on} and I'm still interested. Could you tell me whether {'they are' if len(titles) > 1 else 'it is'} still open?"}[what]
        out.append({"key": f"{what}:{company}", "company": first["company"], "what": what, "days": days,
                    "roles": [{"role": r["role"], "url": r["url"] or r["apply_url"]} for _, _, r in group[:3]], "more": max(0, len(group) - 3),
                    "subject": f"Following up on my {what}: {titles[0] if titles else first['company']}",
                    "text": f"Hello,\n\n{opening} I'm happy to send anything else that would help.\n\nThank you,\n{name}".strip()})
    return out


def insights(rows, today):
    """What the numbers support, as [{"title", "text", "show"}]. Each needs enough applications behind it, or it's left out.
    Nothing here ranks sources, weekdays or kinds of role: too few applications move forward for that to mean anything."""
    out, short = [], lambda iso: f"{date.fromisoformat(iso).day} {date.fromisoformat(iso):%b}"
    add = lambda title, text, **show: out.append({"title": title, "text": text, "show": show})
    forward = [r for r in rows if r["forward"]]

    yes = [r for r in forward if r["yes_days"] is not None]
    quick = [r for r in yes if r["yes_days"] <= 1]
    if len(yes) >= 8 and 2 * len(quick) >= len(yes):
        add("Good news comes fast", f"{len(quick)} of the {len(yes)} invitations with usable dates came within a day of applying, "
            f"from {len({r['company'].casefold() for r in quick})} companies. Check your email the day after you apply.", within=1)

    if late := slow(rows):
        most, dated = late
        half = round(median(r["days"] for r in rows if r["outcome"] == "no" and r["days"] is not None))
        waiting = [r for r in rows if r["outcome"] == "waiting"]
        old = [r for r in waiting if r["days"] is not None and r["days"] > most]
        add(f"Half of rejections take {half} {'day' if half == 1 else 'days'} or less", f"Three quarters come within {most} days, going by the {dated} with a date. "
            f"{len(old)} of your {len(waiting)} waiting applications are older than that. They can still answer, but don't hold back for them.", outcome="waiting", over=most)

    if len(forward) >= 5:
        by = Counter(r["company"].casefold() for r in forward)
        top, n = by.most_common(1)[0]
        theirs = [r for r in forward if r["company"].casefold() == top]
        invited = {r["oa_received"] for r in theirs}
        same = f", all invited on {short(invited.pop())}, so that may be a single test" if len(invited) == 1 and "" not in invited else ""
        add(f"{len(by)} companies are behind all your progress", f"{len(forward)} applications reached an assessment or interview."
            + (f" {theirs[0]['company']} accounts for {n}{same}." if n > 1 else ""), forward=True)

    done = [r for r in rows if r["stage"].casefold() == "oa completed"]
    if done:
        dates = [r["oa_done"] for r in done if r["oa_done"]]
        add(f"{len(done)} finished {'assessment is' if len(done) == 1 else 'assessments are'} waiting for a result",
            (f"The earliest was finished on {short(min(dates))}. " if dates else "") + "These are your warmest leads, so follow up here first.", stage=done[0]["stage"])

    many = Counter(r["company"].casefold() for r in rows if r["company"])
    if many and (top := many.most_common(1)[0])[1] >= 5:
        repeat = [n for n in many.values() if n > 1]
        name = next(r["company"] for r in rows if r["company"].casefold() == top[0])
        add(f"{name} has {top[1]} of your applications", f"{len(repeat)} companies got more than one, {sum(repeat)} of {len(rows)} applications in all.", company=name)

    monday = today - timedelta(today.weekday())
    week = Counter((d := date.fromisoformat(r["on"])) - timedelta(d.weekday()) for r in rows if r["on"])
    past = [week[monday - timedelta(7 * n)] for n in range(1, 9)]
    if min(week, default=monday) <= monday - timedelta(56):
        usual = round(median(past))
        add(f"{week[monday]} sent this week", f"A typical week in the last eight had {usual}, and the busiest had {max(past)}.", since=monday.isoformat())

    named = sum(bool(r["resume"]) for r in rows)
    if len(rows) >= 20 and 2 * named < len(rows):
        add("Your resumes can't be compared yet", f"The resume used is known for {named} of {len(rows)} applications. "
            "Fill in Resume Version as you apply, or mark jobs as applied in Selvedge, and this page can show which one gets answers.")
    return out


def summary(rows, today):
    """Totals, insights and what needs attention, from enriched rows."""
    total = lambda check: sum(map(check, rows))
    monday = (today - timedelta(today.weekday())).isoformat()
    todo = [{**{k: r[k] for k in ("company", "role", "url", "stage", "oa_due", "interview")}, "own": r.get("own", ""), "what": "interview" if r["outcome"] == "talk" else "assessment",
             "due": r["interview"] if r["outcome"] == "talk" else r["oa_due"], "done": "" if r["outcome"] == "talk" else r["oa_done"]}
            for r in rows if r["stage"].casefold() in ("oa received", "interview received", "interview scheduled")]
    return {
        "total": len(rows), "companies": len({r["company"].casefold() for r in rows if r["company"]}),
        "week": total(lambda r: r["on"] >= monday), "waiting": total(lambda r: r["outcome"] == "waiting"),
        "assessments": total(lambda r: r["test"]), "interviews": total(lambda r: r["talk"]),
        "offers": total(lambda r: "offer" in r["stage"].casefold()), "rejected": total(lambda r: r["outcome"] == "no"),
        "undated": total(lambda r: not r["on"]), "todo": sorted(todo, key=lambda r: r["due"] or "9"), "insights": insights(rows, today)}
