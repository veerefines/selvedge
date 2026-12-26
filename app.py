"""Selvedge: tailor a resume to one job. Runs on this Mac only: python app.py"""
import json
import re
import secrets
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

import ai
import backup
import engine
import importer
import match
import postings
import tracker
from engine import ROOT, Evidence, Line, ResumeError, plain

PORT = 5050
DATA = ROOT / "data"
EXPORT = ROOT / "Claude Export"
RECUT_BELOW = 70  # offer Recut when the tailored score is under this
NEGATIVE = re.compile(r"\b(no|not|never|none|nope|cannot|n/a|\w+n't)\b", re.I)
CHAT_CHUNK = 400_000  # characters of one chat sent per request
# What a saved version needs so its edits can be picked up again. Research stays with the job.
SNAPSHOT = ("mode", "base", "base_tex", "base_reason", "fit", "draft", "accepted", "answers", "verdicts", "competencies",
            "rechecks", "score_before", "score_after", "score_error", "build", "ats")
LOCK = threading.Lock()
EXTENSION = "chrome-extension://aofpchklnbkoooecegijolokhcbfekjp"  # fixed by "key" in extension/manifest.json

app = Flask(__name__)
app.json.sort_keys = False  # the page shows score groups in this order


# ---------- safety ----------

@app.before_request
def only_this_page():
    """Other websites can reach localhost, so refuse anything that didn't come from this app's own page."""
    here = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
    if request.host not in here:
        abort(403)
    if request.method != "GET":
        origin = request.headers.get("Origin")
        # Like JSON, these types make a browser ask first when another site sends it, and that's never allowed.
        a_file = (request.path, request.mimetype) in (("/api/restore", "application/zip"), ("/api/resumes/read", "application/octet-stream"),
                                                     ("/api/documents", "application/octet-stream"))
        if not (request.is_json or a_file) or (origin and origin.removeprefix("http://") not in here):
            abort(403)


@app.after_request
def only_our_frames(response):
    """Only this page and the browser extension may show Selvedge inside theirs, so no website can trick a click out of it."""
    response.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {EXTENSION}"
    return response


@app.errorhandler(ai.AIError)
@app.errorhandler(ResumeError)
def show_problem(e):
    return jsonify(error=str(e)), 422


# ---------- storage ----------

def read(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1))
    tmp.replace(path)


def folder(job_id):
    path = DATA / "jobs" / job_id
    if not re.fullmatch(r"[0-9a-f]{12}", job_id) or not path.is_dir():
        abort(404)
    return path


def load(job_id):
    return read(folder(job_id) / "job.json")


def save(job):
    if (DATA / "deleted" / job["id"]).exists():  # deleted during a call that takes minutes: don't bring half of it back
        raise ResumeError("This job was deleted, so nothing more was saved.")
    write(DATA / "jobs" / job["id"] / "job.json", job)


def profile():
    return read(DATA / "profile.json", [])


def facts():
    return [{"text": f["text"], "about": f["about"]} for f in profile() if f["approved"]]


# ---------- saved versions ----------
# Each lives in its own folder, and so does the "final" mark. job.json is rewritten after calls that take minutes,
# which would undo a mark made meanwhile.

def version_path(job_id, n):
    path = folder(job_id) / "versions" / str(n)
    if not (path / "version.json").exists():
        abort(404)
    return path


def versions(job_id):
    """Newest first."""
    found = [read(p) for p in (DATA / "jobs" / job_id / "versions").glob("*/version.json")]
    return sorted(found, key=lambda v: v["n"], reverse=True)


def final(job_id):
    """The number of the version marked final, or None."""
    return (read(DATA / "jobs" / job_id / "final.json") or {}).get("n")


def applied(job_id):
    """The day the user marked the job as applied, or None. In its own file for the same reason as the final mark."""
    return (read(DATA / "jobs" / job_id / "applied.json") or {}).get("on")


def build_version(job, tex):
    """Build `tex` in its own folder and return (its number, what was built). The same resume keeps the same number."""
    top = folder(job["id"]) / "versions"
    with LOCK:
        top.mkdir(exist_ok=True)
        taken = {int(p.name): p for p in top.iterdir() if p.name.isdigit()}
        same = [n for n, p in taken.items() if (p / "resume.tex").exists() and (p / "resume.tex").read_text() == tex]
        n = same[0] if same else max(taken, default=0) + 1
        (top / str(n)).mkdir(exist_ok=True)
    try:
        built = engine.build(tex, top / str(n))
    except Exception:
        if not same:
            (top / str(n)).rmdir()  # nothing is copied in unless the build worked
        raise
    use_files(job["id"], n)
    return n, built


def use_files(job_id, n):
    for name in ("resume.tex", "resume.pdf"):
        shutil.copy(folder(job_id) / "versions" / str(n) / name, folder(job_id) / name)


def save_version(job, n, when=None):
    path = folder(job["id"]) / "versions" / str(n) / "version.json"
    write(path, {"n": n, "created": (read(path) or {}).get("created") or when or datetime.now().isoformat(timespec="seconds"),
                 "quotes": {k["term"]: k.get("quote", "") for k in job["keywords"]},
                 "shown": {q["id"]: q["shown_by"] for q in job["requirements"]},
                 "state": {k: job[k] for k in SNAPSHOT if k in job}})


def version_list(job_id):
    """What the page shows about each version."""
    out = []
    for v in versions(job_id):
        s = v["state"]
        out.append({"n": v["n"], "created": v["created"], "base": s["base"], "mode": s["mode"], "pages": s["build"]["pages"],
                    "score": (s["score_after"] or {}).get("total"),
                    "changes": [{k: c[k] for k in ("kind", "group", "old_text", "new_text")} for c in s["draft"]["changes"]
                                if c["id"] in s["accepted"]]})
    return {"versions": out, "final": final(job_id)}


# ---------- application kit ----------
# In its own file: job.json is rewritten after calls that take minutes, which would undo what the user typed meanwhile.
# {"greeting", "letter", "why", "answers": [{"id", "question", "text", "missing"}], "sources": {sentence: [quotes]},
#  "confirmed": [sentences the user says are true], "built": what letter.pdf was made from}

def kit(job_id):
    return read(DATA / "jobs" / job_id / "kit.json")


def save_kit(job_id, value):
    write(folder(job_id) / "kit.json", value)  # folder() stops if the job was deleted meanwhile


def sent_version(job_id, job):
    """The resume this application goes out with: the final version, or else the one that's open."""
    return final(job_id) or job.get("version")


def tracer(job):
    """engine.trace() for this job: (sentence, its quotes) -> (origins, problems)."""
    own = engine.material(evidence_for(job), current_bases(job))
    if n := sent_version(job["id"], job):  # its wording was checked and approved, so it counts too
        own["items"] = own["items"] + [(l.scope, plain(l.raw)) for l in engine.parse((version_path(job["id"], n) / "resume.tex").read_text())]
    about = {**{f: job[f] for f in ("company", "role", "jd")}, "terms": [t["term"] for t in job["keywords"]]}
    claims = (job.get("research") or {}).get("claims", [])
    return lambda text, sources: engine.trace(text, sources, own, about, claims)


def candidate(job_id, job, n):
    """What Claude is told about the user: the resume that's going out, and everything else they may draw on."""
    tex = (version_path(job_id, n) / "resume.tex").read_text()
    resume = [{"section": l.section, "about": l.scope, "text": plain(l.raw)} for l in engine.parse(tex)]
    others = {name: [{"about": l.scope, "text": plain(l.raw)} for l in engine.parse(t)] + [{"headings": engine.headings(t)}]
              for name, t in current_bases(job).items()}
    return resume, others, facts() + job.get("answers", [])


def kit_view(job):
    """The kit, with where each sentence comes from and what nothing backs up."""
    k = kit(job["id"])
    if not k:
        return None
    trace = tracer(job)

    def checked(text):
        out = []
        for s in engine.sentences(text):
            origins, problems = trace(s, k["sources"].get(s))
            out.append({"text": s, "yours": s not in k["sources"], "origins": origins, "problems": problems,
                        "confirmed": s in k["confirmed"]})
        return out

    return {"greeting": k["greeting"], "letter": {"text": k["letter"], "lines": checked(k["letter"])},
            "why": {"text": k["why"], "lines": checked(k["why"])},
            "answers": [{**a, "lines": checked(a["text"])} for a in k["answers"]],
            "ready": bool(k["built"]) and k["built"] == [k["greeting"], k["letter"]]}


# ---------- interview prep ----------
# prep.json: {"pages": {url: {"title", "text", "added", "firsthand", "posted"}}, "unread": [{"url", "title"}], "findings": [...],
#  "error": why the search failed, "plan": {...} or None, "stale": True if the findings are newer than the plan}

def prep(job_id):
    return read(DATA / "jobs" / job_id / "prep.json")


def is_old(posted):
    """Interviews change, so reports from before last year are marked."""
    years = [int(y) for y in re.findall(r"\b20\d\d\b", posted)]
    ago = re.search(r"\b(\d+)\s*(?:y|yr|yrs|years?)\b", posted)
    return bool(years and max(years) < date.today().year - 1 or ago and int(ago[1]) >= 2)


def prep_view(job):
    p = prep(job["id"])
    if not p:
        return None
    pages, trace = p["pages"], tracer(job)

    def why(quote):
        """Where a question or topic comes from, looked up rather than taken from Claude."""
        if engine.quoted_in(quote, job["jd"]):
            return {"from": "job", "quote": quote}
        found = next((f for f in p["findings"] if engine.quoted_in(quote, f["text"])), None)
        return {"from": "reports", "quote": found["text"]} if found else None

    def point(said):
        origins, problems = trace(said["text"], said["sources"])
        return {"text": said["text"], "origins": origins, "problems": problems}

    plan = p["plan"] and {
        "questions": [{**q, "because": why(q["because"]), "points": [point(s) for s in q["points"]]} for q in p["plan"]["questions"]],
        "study": [{**s, "because": why(s["because"])} for s in p["plan"]["study"]],
        "ask": [{"question": a["question"], "origin": o[0]} for a in p["plan"]["ask"]
                if (o := [x for x in trace("", [a["source"]])[0] if x["from"] != "you"])]}
    reports = [{**f, "reports": [{**r, **{k: pages[r["url"]].get(k) for k in ("title", "posted", "firsthand", "added")},
                                  "old": is_old(pages[r["url"]].get("posted", ""))} for r in f["reports"] if r["url"] in pages]} for f in p["findings"]]
    reports = [f for f in reports if f["reports"]]
    return {"findings": reports, "read": len(pages), "unread": [u for u in p["unread"] if u["url"] not in pages], "error": p["error"],
            "plan": plan, "stale": p["stale"]}


# ---------- fit check ----------
# job["fit_check"]: {"requirements": {id: {"status", "quote", "why"}}, "conditions": the same by position in job["filters"],
#  "said": {position: whether the user says they meet it}}, or {"error"} if it couldn't be done

def about_me():
    """The user's own note on visas, dates and places. Only the fit check reads it, so it can't end up in a resume or letter."""
    return read(DATA / "about.json", {}).get("text", "")


def fit_view(job):
    """The verdict is worked out here, from the items, so it can't disagree with them."""
    saved = job.get("fit_check")
    if not saved or "error" in saved:
        return saved
    # Citizenship or a degree can be listed as both. It's a condition then, and counts once.
    also = lambda q: any(f["found"] and (engine.quoted_in(q["quote"], f["quote"], 2) or engine.quoted_in(f["quote"], q["quote"], 2)) for f in job["filters"])
    asked = [{"text": q["text"], "need": q["need"], **saved["requirements"][q["id"]]} for q in job["requirements"] if not also(q)]
    conditions = []
    for n, f in enumerate(job["filters"]):
        c = {**f, "asks": f["quote"], **saved["conditions"][str(n)], "said": saved["said"].get(str(n))}
        if c["said"] is not None:
            c["status"] = "meets" if c["said"] else "conflicts"
        conditions.append(c)
    musts = [q["status"] for q in asked if q["need"] == "must"] or [q["status"] for q in asked]
    missing = musts.count("missing")
    if any(c["status"] == "conflicts" for c in conditions) or missing * 2 > len(musts):
        verdict = "skip"
    elif not asked:
        verdict = ""
    else:
        verdict = "stretch" if missing or musts.count("partly") * 2 > len(musts) else "apply"
    return {"verdict": verdict, "requirements": asked, "conditions": conditions,
            "missing": missing, "asked": len(musts), "unknown": sum(c["status"] == "unknown" for c in conditions)}


# ---------- shared pieces ----------

@lru_cache(maxsize=16)
def measured(tex):
    lines = engine.parse(tex)
    return list(zip(lines, engine.measure(tex, [(l.section, l.raw) for l in lines])))


def current_bases(job=None):
    """The bases on disk, except that a job in progress keeps the copy its draft was written against."""
    return {**engine.bases(), **({job["base"]: job["base_tex"]} if job and job.get("base_tex") else {})}


def resumes_for_claude(job=None):
    out = {}
    for name, tex in current_bases(job).items():
        out[name] = [{"id": l.id, "section": l.section, "about": l.scope, "latex": l.raw, "printed_lines": m["lines"],
                      "room": m["room"]} for l, m in measured(tex)]
        out[name].append({"locked_project_technologies": engine.project_tags(tex)})
    return out


def groups():
    """Role and project names. They are the same in every base."""
    return list(dict.fromkeys(l.group for tex in engine.bases().values() for l in engine.parse(tex)
                              if l.section in engine.BULLET_SECTIONS))


def brief(job):
    """What Claude is told about the job."""
    read = job.get("postings", [])
    return {**{k: job[k] for k in ("company", "role", "level", "jd")},
            "requirements": [{k: q[k] for k in ("id", "text", "need")} for q in job["requirements"]],
            "keywords": [{"term": k["term"], "need": k["need"], "from": k["from"],
                          "similar_postings_naming_it": f"{len(k['seen'])} of {len(read)}"} for k in job["keywords"]],
            "company_research": [f"{c['kind']}: {c['text']}" for c in (job.get("research") or {}).get("claims", [])]}


def report(job, final_text):
    return engine.keyword_report(job["keywords"], engine.build_base(job["base_tex"])["text"], final_text, evidence_for(job))


def evidence_for(job):
    """Answers like "I've never used Rust" go to Claude but must not count as evidence of Rust."""
    answers = [a for a in job.get("answers", []) if not NEGATIVE.search(engine.norm(a["text"]))]
    own = [{"text": c["new_text"], "about": c["group"]} for c in (job.get("draft") or {}).get("changes", []) if c.get("mine") and c["new"]]
    return Evidence(current_bases(job), facts() + answers + own)


def make_change(cid, kind, line, new, item, job, evidence, light):
    c = {"id": cid, "kind": kind, "line": "" if kind == "add" else line.id, "section": line.section,
         "group": line.group, "new": "", "old_text": plain(line.raw), "new_text": "", "problems": [],
         "keywords": item.get("keywords", []), "reason": item.get("reason", ""), "source": item.get("source", ""),
         "inferred": []}
    if kind != "remove":
        c["new"], c["problems"] = engine.check(line, new, c["keywords"], [k["term"] for k in job["keywords"]],
                                               evidence, light, c["source"])
        c["new_text"], scope = plain(c["new"]), evidence.scope(line.section, line.scope)
        c["inferred"] = [k["term"] for k in c["keywords"] if engine.has(k["term"], c["new_text"])
                         and engine.backing(k["term"], k["quote"], scope) == "inferred"]
    c["keywords"], c["source"] = [{**k, "quote": plain(k["quote"])} for k in c["keywords"]], plain(c["source"])  # for reading
    return c


def own_change(job, cid, kind, line, section, group, text, instead=None):
    """A line the user wrote, changed or removed. Their words aren't checked for evidence: they are the evidence."""
    new = engine.to_tex(text) if kind != "remove" else ""
    return {"id": cid, "kind": kind, "line": line.id if line else "", "section": section, "group": group, "new": new,
            "old_text": plain(line.raw) if line else "", "new_text": plain(new), "problems": [], "keywords": [], "reason": "",
            "source": "", "inferred": [], "mine": True, "typed": text, "was": line.raw if line else "", "instead": instead}


def in_one_place(tex, group):
    """False if two roles share a title. Reordering goes by title, so their lines would end up mixed."""
    at = [int(l.id[1:]) - 1 for l in engine.parse(tex) if l.group == group]
    return bool(at) and not any("\\begin{bullets}" in row for row in tex.split("\n")[at[0]:at[-1]])


def place(draft, tex, group, new="", old=""):
    """Put an added line at the end of its role or project, or where `old` was. Removing a line needs an order too."""
    ids = [l.id for l in engine.parse(tex) if l.group == group]
    order = draft.setdefault("order", {}).setdefault(group, ids)
    order += [i for i in ids if i not in order]
    if old in order and old not in ids:
        order[order.index(old):order.index(old) + 1] = [new] if new else []
    elif new:
        order.append(new)


def keep_own(job, draft):
    """Carry the user's own lines into a new set of suggestions. What no longer fits is listed for them, not lost."""
    lines, lost = engine.parse(job["base_tex"]), []
    for c in [c for c in (job.get("draft") or {}).get("changes", []) if c.get("mine")]:
        line = next((l for l in lines if l.raw == c["was"]), None)
        ok = in_one_place(job["base_tex"], line.group if line else c["group"])
        if c["kind"] == "edit" and line or c["kind"] == "remove" and line and ok:
            theirs = next((x for x in draft["changes"] if x["line"] == line.id), None)
            draft["changes"] = [x for x in draft["changes"] if x is not theirs]
            draft["changes"].append({**c, "line": line.id, "instead": theirs})
            if c["kind"] == "remove":
                place(draft, job["base_tex"], line.group)
        elif c["kind"] == "add" and ok:
            draft["changes"].append({**c, "instead": None})  # what it replaced belonged to the old suggestions
            place(draft, job["base_tex"], c["group"], c["id"])
        elif c["kind"] != "remove":
            lost.append({"group": c["group"], "text": c["typed"]})
    return lost


def add_line_counts(tex, changes):
    """How many printed lines each change adds or removes."""
    before = {l.id: m["lines"] for l, m in measured(tex)}
    ok = [c for c in changes if c["new"] and not c["problems"]]
    try:
        after = [m["lines"] for m in engine.measure(tex, [(c["section"], c["new"]) for c in ok])]
    except ResumeError:  # one bad line fails them all, so find it
        after = []
        for c in ok:
            try:
                after.append(engine.measure(tex, [(c["section"], c["new"])])[0]["lines"])
            except ResumeError:
                c["problems"].append("doesn't build in LaTeX")
                after.append(0)
    for c in changes:
        c["extra_lines"] = -before.get(c["line"], 0) if c["kind"] == "remove" else 0
    for c, n in zip(ok, after):
        c["extra_lines"] = n - before.get(c["line"], 0)


def start_draft(job, mode, draft):
    """Store a new set of suggestions and reset the job's files to the untouched base."""
    tex = job["base_tex"]
    job["unplaced"] = keep_own(job, draft)
    built = engine.build(tex, DATA / "jobs" / job["id"])
    job.update(mode=mode, draft=draft, version=None, accepted=[], score_after=None, score_error="",
               build={"pages": built["pages"], "max_pages": built["pages"], "tailored": False})
    lines = engine.final_lines(tex, {"changes": []}, [])
    job["score_before"] = engine.score([(i, s, t) for i, s, _, t in lines], job["verdicts"], job["competencies"],
                                       built["pages"], built["pages"])
    job["report"] = report(job, built["text"])
    job["ats"] = {"checks": engine.ats_checks(tex, built), "text": built["text"]}
    save(job)


def view(job):
    """The job plus the reasons, if any, to go further than small edits."""
    why = []
    if job.get("mode") == "hem":
        gaps = [k["term"] for k in job["report"] if k["status"] == "gap" and k["need"] == "must"]
        if gaps:
            why.append("The job requires things your resumes don't show: " + ", ".join(gaps) + ".")
        if not job["fit"]["level_matches"]:
            why.append("The level looks different from yours.")
        if not job["fit"]["function_matches"]:
            why.append("The job is a different function from this resume.")
        if not job["fit"]["light_edits_enough"]:
            why.append(job["fit"]["note"] or "This job needs bigger changes than small edits.")
        if any("changes too much of the line" in c["problems"] for c in job["draft"]["changes"]):
            why.append("Some useful edits were too big for Hem.")
        if job["score_after"] and job["score_after"]["total"] < RECUT_BELOW:
            why.append(f"The tailored score is {job['score_after']['total']}, under {RECUT_BELOW}.")
    hidden = {"rechecks", "verdicts", "base_tex", "fit_check"}
    return jsonify({**{k: v for k, v in job.items() if k not in hidden}, "check": fit_view(job), **version_list(job["id"]), "applied": applied(job["id"]), "kit": kit_view(job), "prep": prep_view(job), "recut_reasons": why,
                    "system": postings.system(job["url"]), "advice": postings.ADVICE.get(postings.system(job["url"]), []),
                    "doc": engine.layout(job["base_tex"], job["draft"]) if job.get("draft") else [],
                    "typed_lines": {l.id: engine.to_text(l.raw) for l in engine.parse(job["base_tex"])} if job.get("draft") else {},
                    "typed_changes": {c["id"]: c.get("typed") or engine.to_text(c["new"]) for c in job["draft"]["changes"]} if job.get("draft") else {},
                    "notes": {i: v["note"] for i, v in job.get("verdicts", {}).items()},
                    "lines": [{"id": i, "section": s, "group": g, "text": t} for i, s, g, t in
                              engine.final_lines(job["base_tex"], job["draft"], job["accepted"])] if job.get("draft") else []})


# ---------- pages ----------

@app.get("/")
def page():
    return send_file(ROOT / "index.html")


@app.get("/brand/<name>")
@app.get("/favicon.ico")
def brand(name="favicon.ico"):
    return send_from_directory(ROOT / "brand", name)


@app.get("/api/state")
def state():
    jobs = [read(p) for p in (DATA / "jobs").glob("*/job.json")]
    jobs.sort(key=lambda j: j["created"], reverse=True)
    return jsonify(bases=list(engine.bases()), groups=groups(), facts=len(facts()),
                   jobs=[{"id": j["id"], "company": j["company"], "role": j["role"], "url": j["url"],
                          "final": final(j["id"]) is not None, "applied": applied(j["id"]), "score": (j.get("score_after") or {}).get("total")} for j in jobs])


@app.get("/api/openings")
def openings():
    """Roles found by watch.py, rated against the resumes as they are now."""
    kept = read(DATA / "openings.json", {"roles": [], "checked": ""})
    return jsonify(checked=kept.get("checked", ""), prefs={"only": "", "never": "", "all": False, **read(DATA / "role_alerts.json", {})},
                   roles=[{**{k: r[k] for k in ("title", "note", "url", "date")}, "place": (r.get("look") or {}).get("place", ""), **match.rate(r)}
                          for r in kept["roles"]])


@app.post("/api/openings")
def role_alerts():
    """Which new roles are worth a notification."""
    prefs = {"only": str(request.json.get("only", ""))[:500], "never": str(request.json.get("never", ""))[:500], "all": bool(request.json.get("all"))}
    with LOCK:
        write(DATA / "role_alerts.json", prefs)
    return jsonify(prefs)


@app.get("/api/applications")
def applications():
    """The tracker sheet, read again each time. If that fails, the last good copy with the reason."""
    link, store = (read(DATA / "sheet.json") or {}).get("url"), DATA / "applications.json"
    if not link:
        raise ResumeError("No tracker sheet is set up yet. README.md shows how to add yours.")
    try:
        rows, missing = tracker.parse(tracker.fetch(link))
        kept, error = {"updated": datetime.now().isoformat(timespec="seconds"), "missing": missing, "rows": rows}, ""
        with LOCK:
            write(store, kept)
    except ResumeError as e:
        kept, error = read(store), str(e)
        if not kept:
            raise
    jobs = []
    for p in (DATA / "jobs").glob("*/job.json"):
        j = read(p)
        n = final(j["id"])
        sent = read(version_path(j["id"], n) / "version.json")["state"] if n else {}
        jobs.append({**{k: j[k] for k in ("id", "url", "company", "role")},
                     "resume": sent.get("base", ""), "tailored": {"hem": "Small edits", "recut": "Recut"}.get(sent.get("mode"), "")})
    today = date.today()
    rows = tracker.enrich(tracker.match(kept["rows"], jobs), today)
    name = next((engine.person(tex) for tex in engine.bases().values()), "")
    done = read(DATA / "followups.json", {})
    return jsonify(follow=[{**f, "done": done.get(f["key"])} for f in tracker.follow_ups(rows, today, name)], updated=kept["updated"], missing=kept["missing"], error=error, summary=tracker.summary(rows, today), best=tracker.best_resume(rows),
                   rows=[{k: r[k] for k in ("date", "on", "company", "role", "stage", "resume", "url", "apply_url", "job", "source",
                                         "kind", "outcome", "forward", "days", "yes_days")} for r in rows])


@app.post("/api/followups")
def mark_follow_up():
    """Remember that the user sent a message or doesn't want to. Nothing is ever sent from here."""
    key, how = str(request.json.get("key", ""))[:300], request.json.get("how")
    if not key or how not in ("sent", "skipped", None):
        abort(400)
    with LOCK:
        done = read(DATA / "followups.json", {})
        done.pop(key, None)
        if how:
            done[key] = {"how": how, "on": date.today().isoformat()}
        write(DATA / "followups.json", done)
    return jsonify(done=done.get(key))


@app.get("/jobs/<job_id>/letter.<kind>")
def letter_file(job_id, kind):
    job, path = load(job_id), folder(job_id) / f"letter.{kind}"
    if kind not in ("pdf", "tex") or not path.exists():
        abort(404)
    return named_file(path, job, "Cover_Letter")


@app.get("/jobs/<job_id>/resume.<kind>")
@app.get("/jobs/<job_id>/versions/<int:n>/resume.<kind>")
def resume_file(job_id, kind, n=None):
    if kind not in ("pdf", "tex"):
        abort(404)
    job, path = load(job_id), (version_path(job_id, n) if n else folder(job_id)) / f"resume.{kind}"
    if not path.exists():
        abort(404)
    return named_file(path, job)


def named_file(path, job, what=""):
    person = next(engine.BASE_DIR.glob("*.tex")).stem.rsplit("_", 1)[0]
    if what:
        person = f"{person.removesuffix('_Resume')}_{what}"
    company = re.sub(r"[^A-Za-z0-9]+", "_", job["company"]).strip("_") or "Tailored"
    res = send_file(path, download_name=f"{person}_{company}{path.suffix}", as_attachment="download" in request.args)
    res.headers["Cache-Control"] = "no-store"
    return res


# ---------- job and Hem ----------

@app.post("/api/posting")
def posting():
    url = str(request.json.get("url", "")).strip()
    if not re.match(r"https?://\S+$", url):
        raise ResumeError("Enter a full link that starts with https://")
    return jsonify(ai.fetch_posting(url, str(request.json.get("text", ""))[:200_000]))


@app.post("/api/jobs")
def new_job():
    jd = str(request.json.get("jd", "")).strip()
    if len(jd) < 200:
        raise ResumeError("Paste the full job description. This is too short to work from.")
    found = ai.read_job(jd)
    job = {"id": secrets.token_hex(6), "created": datetime.now().isoformat(timespec="seconds"),
           "url": str(request.json.get("url", "")), "company": found["company"] or "Unnamed company",
           "role": found["role"] or "Unnamed role", "level": found["level"], "jd": jd,
           "summary": found["summary"], "duties": found["duties"], "filters": found["filters"],
           "dropped": found["dropped"],
           "requirements": [{**q, "id": f"r{n}"} for n, q in enumerate(found["requirements"], 1)],
           "keywords": [{**k, "from": "job", "seen": []} for k in found["keywords"]]}
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/fit")
def check_fit(job_id):
    """Is this job worth tailoring for? One request, before the longer ones. No web search."""
    job, about = load(job_id), about_me()
    own = engine.material(evidence_for(job), current_bases(job))
    texts = [text for _, text in own["items"] + own["heads"]]
    asks = {**{k: job[k] for k in ("company", "role", "level")},
            "requirements": [{k: q[k] for k in ("id", "text", "need", "quote")} for q in job["requirements"]],
            "conditions": [{"id": f"c{n}", "text": f["text"], "quote": f["quote"]} for n, f in enumerate(job["filters"])]}
    try:
        out = ai.fit_check(asks, [{"about": about, "text": text} for about, text in own["items"] + own["heads"]], about,
                           f"{datetime.now():%B %-d, %Y}")
    except ai.AIError as e:
        got = {"error": str(e)}
    else:
        # A match, or a condition that rules them out, needs words the user really wrote.
        def checked(found, blank, places, words):
            if not found or found["status"] == blank:
                return {"status": blank, "quote": "", "why": found["why"] if found else ""}
            if any(engine.quoted_in(plain(found["quote"]), t, words) for t in places):
                return {"status": found["status"], "quote": plain(found["quote"]), "why": found["why"]}
            return {"status": blank, "quote": "", "why": "Selvedge couldn't find anything you've written that settles this."}
        met, ruled = {q["id"]: q for q in out["requirements"]}, {c["id"]: c for c in out["conditions"]}
        got = {"requirements": {q["id"]: checked(met.get(q["id"]), "missing", texts, 2) for q in job["requirements"]},
               "conditions": {str(n): checked(ruled.get(f"c{n}") if f["found"] else None, "unknown", [*texts, about], 1)
                              for n, f in enumerate(job["filters"])}, "said": {}}
    job = load(job_id)
    old = job.get("fit_check") or {}
    if "error" in got and "said" in old:
        raise ai.AIError(got["error"])  # keep the check they have
    if "said" in got:
        got["said"] = old.get("said", {})
    job["fit_check"] = got
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/fit/answer")
def answer_condition(job_id):
    """The user says whether they meet a condition, or takes it back with null."""
    job, n, meets = load(job_id), request.json.get("n"), request.json.get("meets")
    if n not in range(len(job["filters"])) or "said" not in job.get("fit_check", {}) or meets not in (True, False, None):
        abort(400)
    job["fit_check"]["said"][str(n)] = meets
    save(job)
    return view(job)


@app.post("/api/about")
def save_about():
    write(DATA / "about.json", {"text": str(request.json.get("text", "")).strip()[:2000]})
    return jsonify(about=about_me())


@app.post("/api/jobs/<job_id>/research")
def research(job_id):
    """The company and the market, side by side. Either can fail without losing the other. No resume text is sent."""
    job = load(job_id)
    own = [k["term"] for k in job["keywords"] if k["from"] == "job"]

    def attempt(call, *args):
        try:
            return call(*args), ""
        except ai.AIError as e:
            return None, str(e)

    with ThreadPoolExecutor() as pool:
        about = pool.submit(attempt, ai.company, job["company"], job["role"], job["jd"])
        trends = pool.submit(attempt, ai.market, job["company"], job["role"], job["level"], own)
    (company, company_error), (market, market_error) = about.result(), trends.result()

    job = load(job_id)  # these calls take minutes, so start from what's saved now
    job.update(company_error=company_error, market_error=market_error)
    if company:
        job["research"] = company
    if market:
        job["postings"] = market["postings"]
        job["keywords"] = [{**k, "seen": market["seen"].get(k["term"], [])} for k in job["keywords"] if k["from"] == "job"]
        job["keywords"] += [{**k, "need": "nice", "from": "market"} for k in market["terms"]]
    if job.get("draft"):
        job["report"] = report(job, job["ats"]["text"])
    save(job)
    return view(job)


@app.get("/api/jobs/<job_id>")
def get_job(job_id):
    return view(load(job_id))


@app.post("/api/jobs/<job_id>/hem")
def hem(job_id):
    job, base, resumes = load(job_id), request.json.get("base"), resumes_for_claude()
    if base and base not in resumes:
        raise ResumeError("Pick one of your base resumes.")
    out = ai.hem(brief(job), resumes, facts(), base)
    job["base"] = base or out["base"]
    if job["base"] not in resumes:
        raise ai.AIError("Claude picked a resume that doesn't exist. Try again, or choose the base yourself.")
    tex = job["base_tex"] = engine.bases()[job["base"]]
    evidence = evidence_for(job)
    lines = {l.id: l for l in engine.parse(tex)}
    quotes = {k["term"].lower(): k["quote"] for k in out["backed_keywords"]}
    for k in job["keywords"]:
        k["quote"] = quotes.get(k["term"].lower(), "")
    said = "\n".join([evidence.all, *groups()])  # a job title can meet a requirement too
    shown = {q["id"]: engine.plain(q["quote"]) for q in out["requirements"] if engine.quoted_in(engine.plain(q["quote"]), said)}
    for q in job["requirements"]:
        q["shown_by"] = shown.get(q["id"], "")

    changes = []
    for e in out["edits"]:
        line = lines.pop(e["line"], None)  # one edit per line
        if line and " ".join(e["new"].split()) != line.raw:
            changes.append(make_change(f"c{len(changes) + 1}", "edit", line, e["new"], e, job, evidence, light=True))
    add_line_counts(tex, changes)
    job.update(base_reason="You chose this one." if base else out["base_reason"], fit=out["fit"], rechecks={},
               competencies=out["competencies"], verdicts={v["line"]: v for v in out["verdicts"]})
    start_draft(job, "hem", {"changes": changes})
    return view(job)


@app.post("/api/jobs/<job_id>/build")
def build(job_id):
    job = load(job_id)
    if not job.get("draft"):
        raise ResumeError("Tailor this job first.")
    tex, draft, asked = job["base_tex"], job["draft"], set(request.json.get("accepted", []))
    accepted = [c["id"] for c in draft["changes"] if (c["id"] in asked or c.get("mine")) and not c["problems"]]
    done_tex = engine.render(tex, draft, accepted)
    n, built = build_version(job, done_tex)
    base = engine.build_base(tex)
    job.update(accepted=accepted, version=n, build={"pages": built["pages"], "max_pages": base["pages"], "tailored": True},
               report=report(job, built["text"]), ats={"checks": engine.ats_checks(done_tex, built), "text": built["text"]})
    if not (folder(job_id) / "versions" / str(n) / "version.json").exists():
        save_version({**job, "score_after": None, "score_error": "This version wasn't scored."}, n)  # it exists even if scoring fails

    # Only changed lines are judged again, so the before and after scores differ because of the edits.
    lines = engine.final_lines(tex, draft, accepted)
    changed = {c["line"] or c["id"] for c in draft["changes"] if c["id"] in accepted}
    fresh, done = [l for l in lines if l[0] in changed], job["rechecks"]
    try:
        todo = {f"n{n}": t for n, (_, _, _, t) in enumerate(fresh) if t not in done}
        if todo:
            got = ai.recheck(job, todo, [c["name"] for c in job["competencies"]])
            verdicts = {v["line"]: v for v in got["verdicts"]}
            for key, text in todo.items():
                if key in verdicts:
                    done[text] = {"verdict": verdicts[key],
                                  "shows": [c["name"] for c in got["competencies"] if key in c["lines"]]}
        verdicts = {**job["verdicts"], **{l[0]: done.get(l[3], {}).get("verdict", {}) for l in fresh}}
        competencies = [{"name": c["name"], "lines": [i for i in c["lines"] if i not in changed]
                         + [l[0] for l in fresh if c["name"] in done.get(l[3], {}).get("shows", [])]}
                        for c in job["competencies"]]
        job["score_after"] = engine.score([(i, s, t) for i, s, _, t in lines], verdicts, competencies,
                                          built["pages"], base["pages"])
        job["score_error"] = ""
        save_version(job, n)
    except ai.AIError as e:
        job.update(score_after=None, score_error=f"The PDF is ready, but it couldn't be scored. {e}")
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/lines")
def write_line(job_id):
    """The user edits, adds, removes or restores a line. `ref` is a line of the base or a change; `group` is where to add."""
    job, body = load(job_id), request.json
    if not job.get("draft"):
        raise ResumeError("Tailor this job first.")
    draft, tex, ref, what = job["draft"], job["base_tex"], str(body.get("ref", "")), body.get("do")
    text, lines = str(body.get("text", "")).strip()[:1500], {l.id: l for l in engine.parse(tex)}
    old = next((c for c in draft["changes"] if ref and ref in (c["id"], c["line"])), None)
    line = lines.get(old["line"] if old else ref)
    group = line.group if line else old["group"] if old else body.get("group")
    if (what == "remove" or not ref) and not in_one_place(tex, group):
        raise ResumeError(f"Two roles here are called \"{group}\", so lines can only be reworded, not added or removed.")
    if what not in ("write", "remove", "restore") or ref and not (old or line) or what != "write" and not ref:
        abort(400)
    cid = f"m{secrets.token_hex(3)}"  # a new id each time, so the page knows the PDF is out of date
    rest = [c for c in draft["changes"] if c is not old]
    instead = old.get("instead") if old and old.get("mine") else old
    if what == "restore":
        if not old or not old.get("mine"):
            abort(400)
        if old["kind"] == "add":
            place(draft, tex, old["group"], (instead or {}).get("id", ""), old["id"])
        draft["changes"], made = rest + ([instead] if instead else []), None
    elif line:
        if what == "remove" and line.section == "Summary":
            raise ResumeError("The summary can't be removed, but you can rewrite it.")
        made = own_change(job, cid, "edit" if what == "write" else "remove", line, line.section, line.group, text, instead)
        if what == "remove":
            place(draft, tex, line.group)
    elif what == "remove":  # a line that was added
        place(draft, tex, old["group"], "", old["id"])
        draft["changes"], made = rest, None
    else:
        near = next((l for l in lines.values() if l.group == group and l.section != "Summary"), None) or abort(400)
        made = own_change(job, cid, "add", None, near.section, group, text, instead)
        place(draft, tex, group, cid, old["id"] if old else "")
    if made:
        add_line_counts(tex, [made])
        if made["problems"]:
            raise ResumeError("That line doesn't build in LaTeX. Try simpler formatting.")
        draft["changes"] = rest + [made]
    engine.render(tex, draft, [c["id"] for c in draft["changes"] if c.get("mine")])  # says so if a role would be left empty
    job["build"]["stale"] = True
    job["accepted"] = [i for i in job["accepted"] if i in {c["id"] for c in draft["changes"]}]
    job["unplaced"] = [u for u in job.get("unplaced", []) if u["text"] != text]
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/lines/review")
def review_lines(job_id):
    """Claude's view of the user's own lines. A suggested wording may only use what the user wrote."""
    job = load(job_id)
    mine = [c for c in (job.get("draft") or {}).get("changes", []) if c.get("mine") and c["new"]]
    if not mine:
        raise ResumeError("Change or add a line first.")
    taken = {c["line"] for c in mine}
    rest = [{"about": l.group, "text": plain(l.raw)} for l in engine.parse(job["base_tex"]) if l.id not in taken]
    told = ai.review(brief(job), [{"id": c["id"], "about": c["group"], "text": c["typed"], "before": c["old_text"]} for c in mine], rest)
    elsewhere = Evidence(current_bases(job), facts())
    job = load(job_id)
    terms, by_id = [k["term"] for k in job["keywords"]], {r["id"]: r for r in told}
    for c in job["draft"]["changes"]:
        r = by_id.get(c["id"])
        if not r or not c.get("mine"):
            continue
        said, better = Evidence({}, [{"about": c["group"], "text": c["new_text"]}]), ""
        if r["better"] and not r["good"]:
            try:
                tex = engine.to_tex(r["better"])
                if tex != c["new"] and not engine.check(Line(c["id"], c["section"], c["group"], c["group"], c["new"]), tex, [], terms, said, False, c["new_text"])[1]:
                    better = r["better"]
            except ResumeError:
                pass
        whole = elsewhere.all + "\n" + c["old_text"]
        alone = engine.unsupported(c["old_text"], c["new_text"], [], terms, whole) + sorted(set(engine.numbers(c["new_text"])) - set(engine.numbers(whole)))
        c["review"] = {"good": r["good"], "note": r["note"], "better": better, "alone": list(dict.fromkeys(alone))}
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/versions/<int:n>/load")
def load_version(job_id, n):
    """Go back to a version's edits. The research stays as it is now."""
    job, saved = load(job_id), read(version_path(job_id, n) / "version.json")
    for k in SNAPSHOT:
        job.pop(k, None)
    job.update(saved["state"], version=n)
    for k in job["keywords"]:
        k["quote"] = saved["quotes"].get(k["term"], "")
    for q in job["requirements"]:
        q["shown_by"] = saved["shown"].get(q["id"], "")
    use_files(job_id, n)
    job["report"] = report(job, job["ats"]["text"])
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/versions/<int:n>/final")
def mark_final(job_id, n):
    version_path(job_id, n)
    if request.json.get("final"):
        write(folder(job_id) / "final.json", {"n": n})
    elif final(job_id) == n:
        (folder(job_id) / "final.json").unlink()
    return jsonify(version_list(job_id))


@app.post("/api/jobs/<job_id>/applied")
def mark_applied(job_id):
    path = folder(job_id) / "applied.json"
    if request.json.get("applied"):
        write(path, {"on": date.today().isoformat()})
    else:
        path.unlink(missing_ok=True)
    return jsonify(applied=applied(job_id))


@app.post("/api/jobs/<job_id>/delete")
def delete_job(job_id):
    """Moved, not erased, so it can be undone."""
    (DATA / "deleted").mkdir(exist_ok=True)
    folder(job_id).rename(DATA / "deleted" / job_id)
    return jsonify(id=job_id)


@app.post("/api/jobs/<job_id>/restore")
def restore_job(job_id):
    path = DATA / "deleted" / job_id
    if not re.fullmatch(r"[0-9a-f]{12}", job_id) or not path.is_dir():
        raise ResumeError("That job isn't in the deleted folder any more.")
    path.rename(DATA / "jobs" / job_id)
    return jsonify(id=job_id)


@app.post("/api/jobs/<job_id>/kit")
def draft_kit(job_id):
    """Draft the letter, answers to pasted questions, or both. Answers are added; only {"letter": true} replaces the letter."""
    job, letter = load(job_id), bool(request.json.get("letter"))
    asked = [str(q).strip() for q in request.json.get("questions", []) if str(q).strip()]
    n = sent_version(job_id, job)
    if not n:
        raise ResumeError("Build your PDF first, so the letter matches the resume you're sending.")
    if len(asked) > 12:
        raise ResumeError("Paste up to 12 questions at a time.")
    if not letter and not asked:
        raise ResumeError("Paste a question first.")
    if not letter and not kit(job_id):
        raise ResumeError("Draft the kit first.")
    asked = [{"id": f"q{i}", "question": q} for i, q in enumerate(asked, 1)]
    out = ai.kit(brief(job), *candidate(job_id, job, n), asked, letter)

    def text(paragraphs):
        """The paragraphs as text, noting the sources of each sentence as it will be split later."""
        rows = []
        for p in paragraphs:
            for s in p["sentences"]:
                for part in engine.sentences(s["text"]):
                    sources[part] = s["sources"]
            rows.append(" ".join(" ".join(s["text"].split()) for s in p["sentences"]))
        return "\n\n".join(r for r in rows if r)

    with LOCK:
        k = kit(job_id) or {"answers": [], "sources": {}, "confirmed": [], "built": None}  # as it is now, not minutes ago
        sources = k["sources"]
        if letter:
            k.update(greeting=f"Dear {job['company']} hiring team,", letter=text(out["letter"]), why=text(out["why"]))
        replies = {a["id"]: a for a in out["answers"]}
        for q in asked:
            a = replies.get(q["id"], {"paragraphs": [], "missing": "Claude left this one out. Write it yourself or ask again."})
            k["answers"].append({"id": secrets.token_hex(4), "question": q["question"], "text": text(a["paragraphs"]), "missing": a["missing"]})
        save_kit(job_id, k)
    return jsonify(kit=kit_view(job))


@app.post("/api/jobs/<job_id>/kit/save")
def edit_kit(job_id):
    """Save what the user typed, ticked or removed. Anything not sent stays as it is."""
    job, sent = load(job_id), request.json
    with LOCK:
        k = kit(job_id) or abort(404)
        for name in ("greeting", "letter", "why"):
            if name in sent:
                k[name] = str(sent[name])
        for a in k["answers"]:
            a["text"] = str(sent.get("answers", {}).get(a["id"], a["text"]))
        k["answers"] = [a for a in k["answers"] if a["id"] != sent.get("remove")]
        if "confirm" in sent:
            k["confirmed"] = [s for s in k["confirmed"] if s != sent["confirm"]] + ([str(sent["confirm"])] if sent.get("true") else [])
        save_kit(job_id, k)
    return jsonify(kit=kit_view(job))


@app.post("/api/jobs/<job_id>/kit/letter")
def make_letter(job_id):
    job, k = load(job_id), kit(job_id) or abort(404)
    if not k["letter"].strip():
        raise ResumeError("The letter is empty.")
    if any(l["problems"] and not l["confirmed"] for l in kit_view(job)["letter"]["lines"]):
        raise ResumeError("Some lines in the letter have nothing behind them. Fix each one, or tick that it's true.")
    day = f"{date.today():%B} {date.today().day}, {date.today().year}"
    engine.build_letter(engine.letter_tex(job["base_tex"], k["greeting"], k["letter"], day), k["letter"], folder(job_id))
    with LOCK:
        now = kit(job_id)
        now["built"] = [k["greeting"], k["letter"]]
        save_kit(job_id, now)
    return jsonify(kit=kit_view(job))


# ---------- interview prep ----------

@app.post("/api/jobs/<job_id>/prep")
def prepare(job_id):
    """{"search": true} looks for candidate reports first. Without it, only the questions are written again."""
    job = load(job_id)
    n = sent_version(job_id, job)
    if not n:
        raise ResumeError("Build your PDF first, so the prep matches the resume you're sending.")
    if request.json.get("search"):
        try:
            pages, unread = ai.threads(job["company"], job["role"])
            error = ""
        except ai.AIError as e:  # the questions can still be written without it
            pages, unread, error = {}, [], str(e)
        now = prep(job_id) or {"pages": {}, "unread": [], "findings": [], "plan": None}
        if not error:
            now["pages"] = {**pages, **{u: p for u, p in now["pages"].items() if p.get("added")}}
            now["unread"] = unread
        sum_up(job, {**now, "error": error, "stale": True})
    now = prep(job_id) or {"pages": {}, "unread": [], "findings": [], "error": "", "plan": None, "stale": False}
    used = now["findings"]
    plan = ai.prep(brief(job), *candidate(job_id, job, n), [{"kind": f["kind"], "report": f["text"], "pages": len(f["reports"])} for f in used], groups())
    for q in plan["questions"]:
        q["use"] = q["use"] if q["use"] in groups() else ""
    with LOCK:
        now = prep(job_id) or now
        write(folder(job_id) / "prep.json", {**now, "plan": plan, "stale": now["findings"] != used})
    return jsonify(prep=prep_view(job))


def sum_up(job, p):
    """Read every page again, so a pattern counts all the pages that mention it. Saved even if that fails."""
    path = folder(job["id"]) / "prep.json"
    write(path, p)
    if p["pages"]:
        try:
            out = ai.reports(job["company"], job["role"], p["pages"])
        except ai.AIError as e:
            write(folder(job["id"]) / "prep.json", {**p, "error": str(e)})
            return
        for url, about in out["threads"].items():
            p["pages"][url].update(about)
        p["findings"] = out["findings"]
    write(folder(job["id"]) / "prep.json", p)


@app.post("/api/jobs/<job_id>/prep/page")
def add_page(job_id):
    """A thread the user pasted, or sent from the browser extension."""
    job, url, text = load(job_id), str(request.json.get("url", "")).strip().split("#")[0].rstrip("/"), str(request.json.get("text", "")).strip()
    if len(text) < 200:
        raise ResumeError("Paste the whole thread. This is too short to learn from.")
    p = prep(job_id) or {"pages": {}, "unread": [], "findings": [], "error": "", "plan": None, "stale": False}
    if not re.match(r"https?://\S+$", url):
        url = f"Pasted thread {sum(not u.startswith('http') for u in p['pages']) + 1}"
    p["pages"][url] = {"title": str(request.json.get("title", ""))[:200] or url, "text": text[:30_000], "added": True}
    sum_up(job, {**p, "error": "", "stale": True})
    return jsonify(prep=prep_view(job))


# ---------- Recut ----------

@app.post("/api/jobs/<job_id>/questions")
def questions(job_id):
    job = load(job_id)
    if not job.get("draft"):
        raise ResumeError("Tailor this job first.")
    gaps = [k["term"] for k in job["report"] if k["status"] == "gap"]
    gaps += [q["text"] for q in job["requirements"] if not q["shown_by"]]
    known = groups()
    job["questions"] = [{**q, "about": q["about"] if q["about"] in known else ""} for q in
                        ai.questions(brief(job), gaps, resumes_for_claude(job), facts(), known)]
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/recut")
def recut(job_id):
    job, given = load(job_id), request.json.get("answers", [])
    asked = job.get("questions")
    if asked is None:
        raise ResumeError("Start Recut first.")
    known = groups()
    job["answers"] = [{"text": str(a["text"]).strip(), "about": a["about"] if a["about"] in known else "",
                       "question": q["question"]} for q, a in zip(asked, given) if str(a["text"]).strip()]
    tex = job["base_tex"]
    lines, evidence = {l.id: l for l in engine.parse(tex)}, evidence_for(job)
    budget = sum(m["lines"] for l, m in measured(tex) if l.section != "Education")
    out = ai.recut(brief(job), job["base"], resumes_for_claude(job), facts(), job["answers"],
                   budget)

    changes, order = [], {}

    def change(kind, line, item):
        cid = f"c{len(changes) + 1}"
        changes.append(make_change(cid, kind, line, item.get("new", ""), item, job, evidence, light=False))
        return cid

    top = next((l for l in lines.values() if l.section == "Summary"), None)
    if top and out["summary"]["new"].strip() not in ("", top.raw):
        change("edit", top, out["summary"])
    for g in out["groups"]:
        own = {l.id: l for l in lines.values() if l.group == g["group"] and l.section not in ("Summary", "Education")}
        if not own or g["group"] in order:
            continue
        section, refs = next(iter(own.values())).section, []
        for b in g["bullets"]:
            if b["line"] in own and b["line"] not in refs:
                refs.append(b["line"])
                if b["new"].strip() not in ("", own[b["line"]].raw):
                    change("edit", own[b["line"]], b)
            elif not b["line"] and b["new"].strip() and section in engine.BULLET_SECTIONS and in_one_place(tex, g["group"]):
                refs.append(change("add", Line("", section, g["group"], g["group"], ""), b))
        if not in_one_place(tex, g["group"]):  # two roles share this title, so only rewording is safe
            continue
        for lid, line in own.items():
            if lid not in refs:
                change("remove", line, {"reason": "Left out to make room for what this job cares about."})
        order[g["group"]] = refs
    add_line_counts(tex, changes)
    start_draft(job, "recut", {"changes": changes, "order": order, "projects": out["projects"]})
    return view(job)


# ---------- chats and profile ----------

@lru_cache(maxsize=2)
def _chats(path, modified):
    """{id: {"title", "date", "messages"}} with only the messages the user wrote."""
    try:
        out = {}
        for c in json.loads(Path(path).read_text()):
            texts = [m.get("text") or "\n".join(p.get("text", "") for p in m.get("content", []) if p.get("type") == "text")
                     for m in c["chat_messages"] if m["sender"] == "human"]
            texts = [t for t in texts if t.strip()]
            if texts:
                out[c["uuid"]] = {"title": c.get("name") or "Untitled chat", "date": c.get("created_at", "")[:10],
                                  "messages": texts}
        return out
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ResumeError(f"{Path(path).name} isn't in the format this app expects ({type(e).__name__}: {e}).")


def chats():
    out = {}
    for p in sorted(EXPORT.rglob("*conversations*.json")):
        out.update(_chats(str(p), p.stat().st_mtime))
    return out


@app.get("/api/profile")
def get_profile():
    done = set(read(DATA / "chats_read.json", []))
    listed = [{"id": i, "title": c["title"], "date": c["date"], "read": i in done} for i, c in chats().items()]
    return jsonify(facts=profile(), about=about_me(), chats=sorted(listed, key=lambda c: c["date"], reverse=True))


@app.post("/api/chats/<chat_id>")
def read_chat(chat_id):
    chat = chats().get(chat_id) or abort(404)
    parts = [[]]
    for m in chat["messages"]:
        if parts[-1] and sum(map(len, parts[-1])) + len(m) > CHAT_CHUNK:
            parts.append([])
        parts[-1].append(m)
    known = groups()
    suggest([f for part in parts for f in ai.chat_facts(part, known)], "\n".join(chat["messages"]), chat["title"], chat_id)
    write(DATA / "chats_read.json", sorted({*read(DATA / "chats_read.json", []), chat_id}))
    return get_profile()


@app.post("/api/documents")
def read_document():
    """Suggest facts from a file or note the user shares. The file itself isn't kept."""
    if request.is_json:
        name, text = "your note", str(request.json.get("text", "")).strip()
    else:
        name = str(request.args.get("name", ""))[:120]
        text = importer.words(name, request.stream.read(importer.LIMIT + 1)).replace("**", "")
        if name.lower().endswith(".tex"):
            text = re.sub(r"\\[A-Za-z]+\*?|[{}]", " ", text).replace("\\", "")
    if len(text.split()) < 3:
        raise ResumeError("Write a little more, at least a few words.")
    if len(text) > CHAT_CHUNK:
        raise ResumeError("That's too long to read in one go. Split it, or paste the part about you.")
    known = [f["text"] for f in profile()] + list(dict.fromkeys(engine.plain(l.raw) for t in engine.bases().values() for l in engine.parse(t)))
    return jsonify(found=suggest(ai.document_facts(text, groups(), known), text, name))


def suggest(found, source, title, chat_id=""):
    """Add facts for the user to approve, leaving out any whose quote isn't in the source. Returns how many were new."""
    known, kept = groups(), profile()
    found = [f for f in found if engine.quoted_in(f["quote"], source)]
    have = {f["text"].lower() for f in kept}
    new = [{"id": secrets.token_hex(6), "text": f["text"], "about": f["about"] if f["about"] in known else "",
            "quote": f["quote"], "chat": title, "chat_id": chat_id, "approved": False}
           for f in found if f["text"].lower() not in have]
    write(DATA / "profile.json", kept + new)
    return len(new)


@app.post("/api/profile")
def save_profile():
    """Save edits, approvals, deletions and facts the user typed in. Facts the page didn't mention are kept."""
    known, before, out = groups(), {f["id"]: f for f in profile()}, []
    sent = {f.get("id") for f in request.json["facts"]} | set(request.json.get("deleted", []))
    for f in request.json["facts"]:
        text = str(f.get("text", "")).strip()
        if text:
            old = before.get(f.get("id"), {"id": secrets.token_hex(6), "quote": "", "chat": "", "chat_id": ""})
            out.append({**old, "text": text, "about": f["about"] if f.get("about") in known else "",
                        "approved": bool(f.get("approved"))})
    write(DATA / "profile.json", out + [f for i, f in before.items() if i not in sent])
    return get_profile()


# ---------- backup ----------

@app.get("/api/backup")
def last_backup():
    return jsonify(made=read(DATA / "backup.json", {}).get("made", ""))


@app.get("/backup.zip")
def make_backup():
    out, now = tempfile.TemporaryFile(), datetime.now()
    backup.make(out, DATA, engine.BASE_DIR, now.isoformat(timespec="seconds"))
    out.seek(0)
    write(DATA / "backup.json", {"made": now.isoformat(timespec="seconds")})
    res = send_file(out, "application/zip", as_attachment=True, download_name=f"Selvedge backup {now:%Y-%m-%d %H.%M}.zip")
    res.headers["Cache-Control"] = "no-store"
    return res


@app.get("/api/resumes")
def resumes():
    samples = {p.read_bytes() for p in (ROOT / "Sample Resumes").glob("*.tex")}
    return jsonify(resumes=[{"name": p.stem.rsplit("_", 1)[-1], "person": engine.person(p.read_text()), "sample": p.read_bytes() in samples}
                            for p in sorted(engine.BASE_DIR.glob("*.tex"))])


@app.post("/api/resumes/read")
def read_resume():
    """Move an uploaded resume into Selvedge's layout and show what changed. Nothing is saved among the resumes yet."""
    name = str(request.args.get("name", ""))
    source = importer.read(name, request.stream.read(importer.LIMIT + 1))
    tex = importer.make(ai.sort_resume(source))
    lost, new = importer.compare(source, tex, name.rsplit(".", 1)[-1].lower())
    if not any(l.section in engine.BULLET_SECTIONS for l in engine.parse(tex)):
        raise ResumeError("No bullet points were found under a job or project, so there would be nothing to tailor.")
    (DATA / "import").mkdir(parents=True, exist_ok=True)
    built = engine.build(tex, DATA / "import")
    return jsonify(lost=lost, new=new, pages=built["pages"], person=engine.person(tex), id=str((DATA / "import/resume.pdf").stat().st_mtime_ns))


@app.get("/api/resumes/read.pdf")
def read_resume_pdf():
    path = DATA / "import/resume.pdf"
    return send_file(path, max_age=0) if path.exists() else abort(404)


@app.post("/api/resumes")
def keep_resume():
    """Add the resume that was just read to the base resumes, under a new name."""
    made = DATA / "import"
    with LOCK:
        if not (made / "resume.pdf").exists() or str((made / "resume.pdf").stat().st_mtime_ns) != request.json.get("id"):
            raise ResumeError("Another resume was read since. Choose the file again.")
        tex = (made / "resume.tex").read_text()
        engine.BASE_DIR.mkdir(exist_ok=True)
        samples = {p.read_bytes() for p in (ROOT / "Sample Resumes").glob("*.tex")}
        taken = [p.stem.rsplit("_", 1)[-1] for p in engine.BASE_DIR.glob("*.tex") if p.read_bytes() not in samples]
        name = importer.label(str(request.json.get("name", "")), taken)
        person = re.sub(r"[^A-Za-z0-9]+", "_", engine.person(tex).title()).strip("_") or "My"
        path = engine.BASE_DIR / f"{person}_Resume_{name}.tex"
        if path.exists():
            raise ResumeError(f"{path.name} already exists. Choose another name.")
        path.write_text(tex)
        backup.clear_samples(engine.BASE_DIR, ROOT / "Sample Resumes", {path.name})
        shutil.rmtree(made)
    return resumes()


@app.post("/api/restore")
def restore_backup():
    with tempfile.TemporaryFile() as sent, LOCK:
        shutil.copyfileobj(request.stream, sent)
        return jsonify(backup.restore(sent, DATA, engine.BASE_DIR, ROOT / "Sample Resumes"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=PORT, threaded=True)
