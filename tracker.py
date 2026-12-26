"""Reads the user's application tracker, a Google Sheet shared by link, and adds it up. Never writes to it. No AI."""
import csv
import http.client
import io
import re
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from engine import ResumeError

# What we keep: our name -> the sheet's column. Recruiter names, emails and notes are never kept.
NEEDED = {"date": "Date Applied", "company": "Company", "role": "Job Title", "stage": "Current Stage"}
USEFUL = {"resume": "Resume Version", "url": "Job URL", "apply_url": "Application URL", "oa_received": "OA Received Date",
          "oa_due": "OA Due Date", "oa_done": "OA Completed Date", "interview_received": "Interview Received Date",
          "interview": "Interview Date"}
DATES = ("date", "oa_received", "oa_due", "oa_done", "interview_received", "interview")
FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%b %d, %Y", "%d %b %Y")
ORDER = ("application sent", "awaiting referral", "waiting for referral", "oa received", "oa completed", "interview received",
         "interview scheduled", "interview completed", "offer", "rejected")
UNKNOWN = "Not recorded"


def fetch(link):
    """The tab a sheet link points to, as CSV text."""
    sheet, tab = re.match(r"https://docs\.google\.com/spreadsheets/d/([\w-]+)", link), re.search(r"[?&#]gid=(\d+)", link)
    if not sheet or not tab:
        raise ResumeError("The link in data/sheet.json has to be a Google Sheets link to one tab, ending in gid= and a number.")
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
    at = {k: head.index(tidy(c)) for k, c in (NEEDED | USEFUL).items() if tidy(c) in head}
    rows = []
    for cells in table[top + 1:]:
        row = {k: " ".join(cells[at[k]].split()) if k in at and at[k] < len(cells) else "" for k in NEEDED | USEFUL}
        if row["company"] or row["role"]:
            rows.append({**row, **{k: day(row[k]) for k in DATES}})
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


def match(rows, jobs):
    """Link rows to Selvedge jobs by posting link, then company and role. Anything ambiguous stays unlinked.
    jobs: [{"id", "url", "company", "role", "resume"}], where resume is the base of the version marked final, or ""."""
    link = lambda u: u.strip().rstrip("/")
    name = lambda x: (x["company"].casefold(), " ".join(x["role"].split()).casefold())
    rows, by_id, found = [{**r, "job": ""} for r in rows], {j["id"]: j for j in jobs}, {}
    for of_job, of_row in ((lambda j: {link(j["url"])}, lambda r: {link(r["url"]), link(r["apply_url"])}),
                           (lambda j: {name(j)}, lambda r: {name(r)})):
        theirs = _once((k, j["id"]) for j in jobs for k in of_job(j))
        ours = _once((k, n) for n, r in enumerate(rows) for k in of_row(r))
        for key in theirs.keys() & ours.keys():
            if theirs[key] not in found.values() and ours[key] not in found:
                found[ours[key]] = theirs[key]
    for n, job_id in found.items():
        rows[n]["job"] = job_id
        rows[n]["resume"] = rows[n]["resume"] or by_id[job_id]["resume"]
    return rows


def summary(rows, today):
    stage = lambda r: r["stage"].casefold()
    offer = lambda r: "offer" in stage(r)
    # The stage only says where things are now, so a rejection after an interview is counted from its dates.
    interview = lambda r: "interview" in stage(r) or bool(r["interview_received"] or r["interview"])
    test = lambda r: stage(r).startswith("oa ") or bool(r["oa_received"] or r["oa_done"])
    total = lambda check, among=rows: sum(map(check, among))

    monday = today - timedelta(today.weekday())
    # A mistyped year would stretch the chart over decades, so dates far off count as undated.
    dated = [d for r in rows if r["date"] and today - timedelta(730) <= (d := date.fromisoformat(r["date"])) <= today + timedelta(1)]
    weeks, first = Counter(d - timedelta(d.weekday()) for d in dated), min(dated, default=today)
    first, last = first - timedelta(first.weekday()), max([monday, *weeks])

    names = {}  # the first spelling wins, so "swe" and "SWE" are one resume
    tally = lambda key, blank: Counter(names.setdefault((r[key] or blank).casefold(), r[key] or blank) for r in rows)
    stages, used = tally("stage", "No stage"), tally("resume", UNKNOWN)
    place = lambda s: ORDER.index(s.casefold()) if s.casefold() in ORDER else len(ORDER)
    own = {u: [r for r in rows if (r["resume"] or UNKNOWN).casefold() == u.casefold()] for u in used}
    return {
        "total": len(rows), "companies": len({r["company"].casefold() for r in rows if r["company"]}),
        "week": weeks[monday], "waiting": total(lambda r: stage(r) == "application sent"),
        "assessments": total(test), "interviews": total(interview), "offers": total(offer),
        "rejected": total(lambda r: stage(r) == "rejected"), "undated": len(rows) - len(dated),
        "weeks": [{"start": (first + timedelta(7 * n)).isoformat(), "n": weeks[first + timedelta(7 * n)]}
                  for n in range((last - first).days // 7 + 1)],
        "stages": [{"name": s, "n": n} for s, n in sorted(stages.items(), key=lambda x: place(x[0]))],
        "resumes": [{"name": u, "n": n, "forward": total(lambda r: test(r) or interview(r) or offer(r), own[u]),
                     "rejected": total(lambda r: stage(r) == "rejected", own[u])}
                    for u, n in sorted(used.items(), key=lambda x: (x[0] == UNKNOWN, -x[1]))],
        "todo": sorted(({**{k: r[k] for k in ("company", "role", "url")}, "due": r["oa_due"], "done": r["oa_done"]}
                        for r in rows if stage(r) == "oa received"), key=lambda r: r["due"] or "9")}
