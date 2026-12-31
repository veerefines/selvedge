"""Selvedge: tailor a resume to one job. Runs on this computer only: python app.py"""
import copy
import hashlib
import io
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache, wraps
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import windows

if __name__ == "__main__" and os.name == "nt":
    windows.stay(5050 if os.environ.get("SELVEDGE_OPEN") else None)

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

import agent
import ai
import answers
import backup
import details
import engine
import importer
import logins
import logos
import match
import postings
import store
import tracker
from engine import ROOT, Evidence, Line, ResumeError, patient, plain

PORT = 5050
STARTED = time.time()
DATA = ROOT / "data"
EXPORT = ROOT / "Claude Export"
RECUT_GAP = 10  # offer Recut when the score is this far under what the evidence supports
NEGATIVE = re.compile(r"\b(no|not|never|none|nope|cannot|n/a|\w+n't)\b", re.I)
# "No data lost" and "no-show" are results, not a lack of experience.
GOOD_NO = re.compile(r"\bno(?:-\w+|(?: \w+){0,2} (?:lost|loss|downtime|outages?|errors?|defects?|incidents?|complaints?|delays?|interruptions?|regressions?))\b", re.I)
CHAT_CHUNK = 400_000  # characters of one chat sent per request
# What a saved version needs so its edits can be picked up again. Research stays with the job.
OLD = ("verdicts", "competencies", "rechecks")  # how scores were kept before engine.RUBRIC 2
SNAPSHOT = (*OLD, "mode", "base", "base_tex", "base_reason", "fit", "draft", "accepted", "answers",
            "score_before", "score_after", "score_error", "build", "ats")
LOCK = threading.Lock()
RUNNING = set()  # requests that change something and haven't finished
STEPS = {}  # {job id: what's being done to it right now}
ALERTS = DATA / "alerts-on" if os.name == "nt" else Path.home() / "Library/LaunchAgents/local.selvedge.watch.plist"  # there while watch.py is checking in the background
CHECKING = None  # the check for new roles started from the page
EXTENSION = "chrome-extension://aofpchklnbkoooecegijolokhcbfekjp"  # fixed by "key" in extension/manifest.json

PANEL = secrets.token_urlsafe(24)  # only the extension is told this, and with it Selvedge may be shown in the panel on an employer's page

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
        the_panel = request.path == "/api/panel" and origin == EXTENSION
        if not (request.is_json or a_file) or (origin and origin.removeprefix("http://") not in here and not the_panel):
            abort(403)
        if request.is_json and not isinstance(request.json, dict):
            abort(400)
        request.environ["selvedge.ticket"] = ticket = object()
        RUNNING.add(ticket)


@app.teardown_request
def finished(_):
    RUNNING.discard(request.environ.get("selvedge.ticket"))


@app.after_request
def only_our_frames(response):
    """Only this page and the browser extension may show Selvedge inside theirs, so no website can trick a click out of it.
    The extension's panel sits in the page you're on, and a browser checks every page around a frame. So with its key, that's allowed too."""
    panel = secrets.compare_digest(request.args.get("panel", "").encode(), PANEL.encode())
    if "Content-Security-Policy" not in response.headers:
        response.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {EXTENSION}{' https:' if panel else ''}"
    return response


class Gone(ResumeError):
    """Something that was asked for by its address and isn't here."""


@app.errorhandler(Gone)
def show_gone(e):
    return jsonify(error=str(e)), 404


@app.errorhandler(ai.AIError)
@app.errorhandler(ResumeError)
def show_problem(e):
    return jsonify(error=str(e)), 422


@app.errorhandler(HTTPException)
def show_refusal(e):
    """In words the page can show. It works out a 404 itself: usually its own copy is older or newer than this one."""
    if not request.path.startswith("/api/"):
        return e
    said = {400: "Selvedge couldn't make sense of that. Reload the page and try again.", 403: "Only Selvedge's own page may do that.", 500: "Something broke in the app. The window it runs in shows the details."}
    return jsonify(error=said.get(e.code, "")), e.code


def busy(what):
    """For requests that change a resume: one at a time, since the last to finish would undo the others. `what` is shown until step() says more."""
    def wrap(route):
        @wraps(route)
        def run(job_id, **rest):
            with LOCK:
                if job_id in STEPS:
                    raise ResumeError("Selvedge is still working on this resume. Wait for it to finish, then try again.")
                STEPS[job_id] = what
            try:
                return route(job_id, **rest)
            finally:
                STEPS.pop(job_id, None)
        return run
    return wrap


def step(job, what):
    if job.get("id") in STEPS:
        STEPS[job["id"]] = what


@app.get("/api/jobs/<job_id>/step")
def current_step(job_id):
    return jsonify(step=STEPS.get(job_id, ""))


# ---------- storage ----------

def read(path, default=None):
    return json.loads(patient(path.read_text)) if path.exists() else default


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1))
    patient(lambda: tmp.replace(path))


def folder(job_id):
    path = DATA / "jobs" / job_id
    if not re.fullmatch(r"[0-9a-f]{12}", job_id) or not path.is_dir():
        raise Gone("This job isn't in Selvedge. It may have been deleted, or the link may be incomplete.")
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
    """The day the user marked the job as applied, or None."""
    return (application(job_id) or {}).get("on")


# ---------- applications marked in Selvedge ----------
# {"on", "stage"} and the dates in tracker.STAGES. A job's is in its folder, in its own file for the same reason as the final mark.
# The others are in applied_roles.json by their key, with "url", "company" and "role". One from before stages is only its day.

def application(job_id):
    return read(DATA / "jobs" / job_id / "applied.json")


def sent_roles():
    kept = read(DATA / "applied_roles.json", {})
    return {k: {"url": k, "company": "", "role": "", **(v if isinstance(v, dict) else {"on": v})} for k, v in kept.items()}


def own_applications(jobs):
    """Rows like the sheet's, for what was marked here. `own` says which one it is, to change it."""
    out = [{**application(j["id"]), **{k: j[k] for k in ("url", "company", "role", "resume", "tailored")}, "own": j["id"], "job": j["id"]} for j in jobs if applied(j["id"])]
    others = sent_roles()
    listed = {r["url"]: r["title"] for r in read(DATA / "openings.json", {"roles": []})["roles"]} if any(not a["company"] for a in others.values()) else {}
    for key, a in others.items():
        if not a["company"]:  # marked before names were kept
            company, _, role = listed.get(a["url"], "").rpartition(": ")
            a = {**a, "company": company or urlsplit(a["url"]).hostname or "Unknown company", "role": a["role"] or role}
        out.append({**a, "own": key, "job": ""})
    blank = dict.fromkeys((*tracker.NEEDED, *tracker.USEFUL, *tracker.EXTRA, "rejected"), "")
    return [{**blank, **a, "date": a["on"], "stage": a.get("stage", "Application Sent")} for a in out]


def job_cards():
    """Each job, with the resume that was marked as sent."""
    out = []
    for j in summaries():
        n = final(j["id"])
        sent = read(version_path(j["id"], n) / "version.json")["state"] if n else {}
        out.append({**{k: j[k] for k in ("id", "url", "company", "role")},
                    "resume": sent.get("base", ""), "tailored": {"hem": "Small edits", "recut": "Recut"}.get(sent.get("mode"), "")})
    return out


def used_links():
    """Links you've done something with: saved or hidden, tailored for, or applied to."""
    return [*read(DATA / "role_marks.json", {}), *(j["url"] for j in summaries()), *(a["url"] for a in every_application((read(DATA / "applications.json") or {}).get("rows", [])))]


def every_application(rows):
    """rows: the sheet's, or none."""
    jobs = job_cards()
    return tracker.together(tracker.match(rows, jobs) if rows else [], own_applications(jobs))


def keep_role(key, entry):
    """Save one of the applications without a job, or remove it with None. Returns what was there."""
    with LOCK:
        kept = read(DATA / "applied_roles.json", {})
        was = kept.pop(key, None)
        if entry:
            kept[key] = entry
        write(DATA / "applied_roles.json", kept)
    return was


def adopt():
    """An application is kept in one place: with its job when there is one. Otherwise it would count twice."""
    jobs = summaries()
    here, by_link = {j["id"] for j in jobs}, {tracker.clean(j["url"]): j["id"] for j in reversed(jobs) if j["url"]}
    with LOCK:
        kept = read(DATA / "applied_roles.json", {})
        for key, a in sent_roles().items():
            job_id = key.removeprefix("job:")
            job_id = job_id if job_id in here else by_link.get(tracker.clean(a["url"])) if a["url"] else None
            if job_id:
                if not application(job_id):
                    write(folder(job_id) / "applied.json", {k: v for k, v in a.items() if k not in ("url", "company", "role")})
                del kept[key]
                write(DATA / "applied_roles.json", kept)


def iso_day(value, blank=True):
    """A date from the page, checked."""
    try:
        return date.fromisoformat(str(value)).isoformat() if value or not blank else ""
    except ValueError:
        raise ResumeError("That isn't a date Selvedge can read.")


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
    write(path, {"n": n, "created": (read(path) or {}).get("created") or when or datetime.now().isoformat(timespec="seconds"), **snapshot(job)})


def snapshot(job):
    """A job's edits, to pick up again later. The research stays with the job."""
    return {"quotes": {k["term"]: k.get("quote", "") for k in job["keywords"]}, "shown": {q["id"]: q["shown_by"] for q in job["requirements"]},
            "state": {k: job[k] for k in SNAPSHOT if k in job}}


def pick_up(job, saved, n):
    """Go back to a snapshot. n: the saved version its PDF is in, or None if it was never built."""
    for k in (*SNAPSHOT, "picked", "unplaced"):
        job.pop(k, None)
    job.update(copy.deepcopy(saved["state"]), version=n)
    for k in job["keywords"]:
        k["quote"] = saved["quotes"].get(k["term"], "")
    for q in job["requirements"]:
        q["shown_by"] = saved["shown"].get(q["id"], "")
    if n:
        use_files(job["id"], n)
    else:
        engine.build(job["base_tex"], folder(job["id"]))
    job["report"] = report(job, job["ats"]["text"])


def set_aside(job, mode, picked=None):
    """Keep the edits there are now, built or not, before they make way for the other kind. picked: the ones turned on in the page."""
    if job.get("draft") and job["mode"] != mode:
        job.setdefault("kept", {})[job["mode"]] = {**copy.deepcopy(snapshot(job)), "version": job.get("version"), "unplaced": job.get("unplaced", []),
                                                   "picked": chosen(job) if picked is None else picked}


def chosen(job):
    """The changes that count as turned on, if the page hasn't said."""
    if "picked" in job:
        return job["picked"]
    if job["build"]["tailored"]:
        return job["accepted"]
    return [c["id"] for c in job["draft"]["changes"] if c.get("mine") or not c["problems"] and (not c["inferred"] or c.get("small")) and (job["mode"] == "recut" or c["extra_lines"] <= 0)]


def set_by(job, mode):
    """The small edits ("hem") or Recut that were set aside, or the newest saved version of that kind. None if there never was one."""
    return job.get("kept", {}).get(mode) or next(({**v, "version": v["n"]} for v in versions(job["id"]) if v["state"]["mode"] == mode), None)


@lru_cache(maxsize=2000)
def _summary(path, modified):
    j = read(path)
    return {**{k: j[k] for k in ("id", "created", "company", "role", "url")}, "general": bool(j.get("general")), "version": j.get("version"), **shown_score(j)}


def summaries():
    """What lists need to know about each job, newest first. A job is 100 KB or more, so it's only read again after it changes."""
    out = []
    for p in (DATA / "jobs").glob("*/job.json"):
        try:
            out.append(_summary(p, p.stat().st_mtime_ns))
        except FileNotFoundError:  # deleted a moment ago
            pass
    return sorted(out, key=lambda j: j["created"], reverse=True)


def shown_score(state):
    s = state.get("score_after") or {}
    return {"score": s.get("total"), "old_scale": bool(s) and s.get("rubric") != engine.RUBRIC}


def version_list(job_id):
    """What the page shows about each version."""
    out = []
    for v in versions(job_id):
        s = v["state"]
        out.append({"n": v["n"], "created": v["created"], "base": s["base"], "mode": s["mode"], "pages": s["build"]["pages"],
                    **shown_score(s),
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
    asked = [{"text": q["text"], "need": q["need"], **saved["requirements"][q["id"]]} for q in job["requirements"] if not engine.also_condition(q, job)]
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
        out[name].append({"locked_project_technologies": engine.project_tags(tex), "locked_headings": engine.headings(tex)})
    return out


def groups():
    """Role and project names. They are the same in every base."""
    return list(dict.fromkeys(l.group for tex in engine.bases().values() for l in engine.parse(tex)
                              if l.section in engine.BULLET_SECTIONS))


def schools():
    """Where they studied, to find people from there."""
    out = []
    for tex in engine.bases().values():
        about = engine.headings(tex)
        out += [org.split(" | ")[0] for l in engine.parse(tex) if l.section == "Education" and (org := about.get(l.group, {}).get("org"))]
    return list(dict.fromkeys(out))[:3]


def brief(job):
    """What Claude is told about the job."""
    read = job.get("postings", [])
    return {**{k: job[k] for k in ("company", "role", "level", "jd")},
            "requirements": [{k: q[k] for k in ("id", "text", "need")} for q in job["requirements"]],
            "keywords": [{"term": k["term"], "need": k["need"], "from": k["from"],
                          "similar_postings_naming_it": f"{len(k['seen'])} of {len(read)}"} for k in job["keywords"]],
            "company_research": [f"{c['kind']}: {c['text']}" for c in (job.get("research") or {}).get("claims", [])]}


def report(job, final_text):
    return engine.keyword_report(job["keywords"], engine.build(job["base_tex"])["text"], final_text, evidence_for(job))


def claimed(answer):
    """The sentences of an answer that say what the user did. All of it goes if a "no" could be about the rest."""
    says = [s for s in re.split(r"(?<=[.!;])\s+|\n+", answer.strip()) if s.strip()]
    no = [s for s in says if NEGATIVE.search(GOOD_NO.sub("", s.replace("’", "'")))]
    if any(len(s.split()) < 4 or re.search(r"\b(?:it|that|this|them|those|these|either|any)\b", s, re.I) for s in no):
        return ""
    return " ".join(s for s in says if s not in no and (not no or len(s.split()) > 3))


def evidence_for(job):
    """Answers like "I've never used Rust" go to Claude but must not count as evidence of Rust."""
    answers = [{**a, "text": said} for a in job.get("answers", []) if (said := claimed(a["text"]))]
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


def marks(job, tex, more=None):
    """({bullet: verdict}, {text: ids of the requirements it shows}). Claude is only asked about text it hasn't read before.

    Verdicts don't depend on the job, so they're shared: the same line always gets the same marks.
    more: {text: whether it's a bullet}, lines that aren't on the page but could be.
    """
    path, texts = DATA / "judged.json", {}
    for section, kind, text in engine.proof(tex):
        texts[text] = texts.get(text, False) or kind == "line" and section in engine.BULLET_SECTIONS
    texts = {**(more or {}), **texts}
    on_page = list(texts)
    for _, text in evidence_for(job).told:  # what they've told Selvedge can meet a requirement the resume doesn't show yet
        texts.setdefault(text, False)
    shows, asks = job.setdefault("shows", {}), [{"id": q["id"], "text": q["text"]} for q in job.get("requirements", [])]

    def known():
        kept = read(path) or {}
        return kept["lines"] if kept.get("rubric") == engine.RUBRIC else {}
    for _ in range(2):  # once more if Claude skips a bullet
        have = known()
        todo = [t for t, bullet in texts.items() if bullet and "action" not in have.get(t, {})]
        blank = [t for t in on_page if "typo" not in have.get(t, {})]
        unread = [t for t in texts if asks and t not in shows]
        if not todo and not unread and not blank:
            break
        ids = {f"n{n}": t for n, t in enumerate(dict.fromkeys(todo + blank + unread))}
        got = ai.judge(ids, [i for i, t in ids.items() if t in todo], asks)
        new = {}
        for v in got["verdicts"] + got["readings"]:
            t = ids.get(v["line"], "")
            if t in (todo if "action" in v else blank):
                if v.get("typo") and v["typo"] not in t:  # a mistake that isn't in the line
                    v = {**v, "typo": ""}
                new[t] = {**new.get(t, {}), **v}
        with LOCK:  # the first verdict stays, whoever else was asking
            old = known()
            write(path, {"rubric": engine.RUBRIC, "lines": {**old, **{t: {**v, **old.get(t, {})} for t, v in new.items()}}})
        real = {q["id"] for q in asks}
        shows.update({t: [] for t in unread})
        for s in got["shows"]:
            if ids.get(s["line"]) in unread:
                shows[ids[s["line"]]] = [i for i in s["requirements"] if i in real]
    have = known()
    if any(bullet and "action" not in have.get(t, {}) for t, bullet in texts.items()) or any("typo" not in have.get(t, {}) for t in on_page):
        raise ai.AIError("Claude skipped some of your lines. Try again.")
    return have, shows


def rate(job, tex, built):
    """built: what engine.build() returned for this resume."""
    return engine.score(tex, *marks(job, tex), built, job, evidence_for(job))


def current(s):
    """Whether a score was made with today's criteria."""
    return bool(s) and s.get("rubric") == engine.RUBRIC


def ready(job):
    """The PDF reads back, and nothing Selvedge could fix is left. What only the user can add doesn't count against it."""
    s = job.get("score_after")
    return bool(job.get("build", {}).get("tailored") and not job["build"].get("stale") and current(s)
                and all(c["ok"] for c in job["ats"]["checks"]) and not any(t["who"] == "fix" for t in s["todo"]))


def most(tex):
    """How many pages a version may take: as many as the base, or what suits the experience once Selvedge has laid it out."""
    return engine.fits(tex) if engine.tidy(tex) == tex else engine.build(tex)["pages"]


def start_draft(job, mode, draft):
    """Store a new set of suggestions and reset the job's files to the untouched base."""
    tex = job["base_tex"]
    job["unplaced"] = keep_own(job, draft)
    built = engine.build(tex, DATA / "jobs" / job["id"])
    job.update(mode=mode, draft=draft, version=None, accepted=[], score_after=None, score_error="",
               build={"pages": built["pages"], "max_pages": most(tex), "tailored": False})
    for k in (*OLD, "picked"):
        job.pop(k, None)
    try:
        job["score_before"] = rate(job, tex, built)
    except ai.AIError as e:  # the suggestions took minutes to make, so keep them
        job.update(score_before=None, score_error=f"Your resume couldn't be scored. {e}")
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
        s = job["score_after"]
        if current(s) and s["best"] - s["total"] >= RECUT_GAP:
            why.append(f"The score is {s['total']}, and what you've told Selvedge could support about {s['best']}.")
    hidden = {*OLD, "shows", "base_tex", "fit_check", "kept"}
    other = "hem" if job.get("mode") == "recut" else "recut"
    return jsonify({**{k: v for k, v in job.items() if k not in hidden}, "check": fit_view(job), "tailoring": next((r["step"] for r in TAILOR.values() if r["job"] == job["id"] and not r["done"]), ""), **version_list(job["id"]), "applied": applied(job["id"]), "application": application(job["id"]), "kit": kit_view(job), "prep": prep_view(job), "recut_reasons": why, "other": other if job.get("draft") and set_by(job, other) else "", "ready": ready(job),
                    "old_scale": any(s and not current(s) for s in (job.get("score_before"), job.get("score_after"))),
                    "system": postings.system(job["url"]), "advice": postings.ADVICE.get(postings.system(job["url"]), []),
                    "doc": engine.layout(job["base_tex"], job["draft"]) if job.get("draft") else [],
                    "typed_lines": {l.id: engine.to_text(l.raw) for l in engine.parse(job["base_tex"])} if job.get("draft") else {},
                    "typed_changes": {c["id"]: c.get("typed") or engine.to_text(c["new"]) for c in job["draft"]["changes"]} if job.get("draft") else {},
                    "notes": {i: v["note"] for i, v in job.get("verdicts", {}).items()},
                    "lines": [{"id": i, "section": s, "group": g, "text": t} for i, s, g, t in
                              engine.final_lines(job["base_tex"], job["draft"], job["accepted"])] if job.get("draft") else []})


# ---------- pages ----------

@app.post("/api/panel")
def panel_key():
    if request.headers.get("Origin") != EXTENSION:
        abort(403)
    return jsonify(key=PANEL)


@app.get("/")
def page():
    return send_file(ROOT / "index.html")


@app.get("/brand/<name>")
@app.get("/favicon.ico")
def brand(name="favicon.ico"):
    return send_from_directory(ROOT / "brand", name)


def stale():
    """Whether Selvedge's own code has changed since this copy started. The page is read fresh each time, but the code isn't."""
    return any(p.stat().st_mtime > STARTED for p in ROOT.glob("*.py") if not p.name.startswith("test_"))


@app.get("/api/state")
def state():
    return jsonify(bases=list(engine.bases()), samples=all(r["sample"] for r in resume_list()), groups=groups(), facts=len(facts()), sent={a["url"]: a["on"] for a in sent_roles().values() if a["url"]}, marks=read(DATA / "role_marks.json", {}), sheet=(DATA / "sheet.json").exists(), person=next(map(engine.person, engine.bases().values())), schools=schools(), stages=list(tracker.STAGES), stale=stale(), started=STARTED,
                   jobs=[{**j, "final": final(j["id"]) is not None, "applied": applied(j["id"]), "stage": (application(j["id"]) or {}).get("stage", "")} for j in summaries()])


def company_links():
    """{company: links to its jobs}, for every role, job and application here."""
    out = {}
    for r in read(DATA / "openings.json", {"roles": []})["roles"]:
        if ": " in r["title"]:
            out.setdefault(r["title"].split(": ")[0], []).extend(filter(None, (r.get("page"), r["url"])))
    for a in [*summaries(), *every_application((read(DATA / "applications.json") or {}).get("rows", []))]:
        out.setdefault(a["company"], []).extend(filter(None, (a.get("url"), a.get("apply_url"))))
    out.pop("", None)
    return out


def named(title, known):
    """(company, role) from a list's title. Most say "Company: Role". The newsletter writes "Reddit Software Engineering Internship", so there a company that's known from elsewhere is looked for. known: {logos.key: name}."""
    company, colon, role = title.partition(": ")
    if colon and 1 < len(company) <= 60:
        return known.get(logos.key(company), company), role
    words = title.split()
    return next(((known[k], " ".join(words[n:])) for n in range(min(5, len(words) - 1), 0, -1) if (k := logos.key(" ".join(words[:n]))) in known), ("", title))


def listed(url):
    """The role on the job lists that a page is for, or {}. Its form often has another address, with the same numbers in it."""
    key, roles = tracker.clean(url), read(DATA / "openings.json", {"roles": []})["roles"]
    return next((r for r in roles if tracker.clean(r["url"]) == key), None) or next((r for r in roles if _same_link(url, r["url"])), {})


def _same_link(at, job):
    """sameLink() in index.html: every part of the job's link is in the page's, each one whole. Only a file name may differ."""
    a, b = urlsplit(at), urlsplit(job)
    path = lambda u: [p for p in u.path.split("/") if p and not re.search(r"\.[a-z]{2,6}$", p, re.I)]
    asked = parse_qsl(b.query)
    return a.netloc == b.netloc and any(re.search(r"\d{4}|[0-9a-f]{8}", p, re.I) for p in [*path(b), *(v for _, v in asked)]) and set(path(b)) <= set(path(a)) and set(asked) <= set(parse_qsl(a.query))


def fit(url, text, title, given=None, form=False):
    """How well a posting fits you, worked out as in the lists, with what a list says about it. form: the page only asks questions, so its words aren't the job's."""
    known = listed(url)
    if form and (known.get("look") or {}).get("asked"):
        return match.rate(known, me=match.person(read(DATA / "answers.json", {})))
    if form and not match.asked(text):
        text = title = ""
    return match.rate({"title": title, "note": known.get("note", ""), "look": match.reading(text, title, given)}, me=match.person(read(DATA / "answers.json", {})))


@app.post("/api/logos")
def find_logos():
    """{"companies": [...]} to {company: its logo's address, "" if there isn't one, null while it's looked for}. Only for companies with a job here, from that job's own page."""
    links = {}
    for company, urls in company_links().items():
        links.setdefault(logos.key(company), []).extend(urls)
    asked = [c for c in request.json.get("companies", []) if isinstance(c, str)][:300]
    return jsonify(logos=logos.have({c: links.get(logos.key(c), []) for c in asked}))


@app.get("/api/logo/<name>")
def show_logo(name):
    path = logos.DIR / name
    if name != logos.key(name) or not path.is_file() or not path.stat().st_size:
        abort(404)
    data = path.read_bytes()
    res = app.response_class(data, mimetype=logos.kind(data) or "application/octet-stream")
    # It came from a website, and an SVG can hold a script. Opened by itself, it may do nothing. And no other site may load it, or it could tell which companies are here.
    res.headers.update({"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox", "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "same-origin", "Cache-Control": "private, max-age=604800"})
    return res


@app.get("/api/openings")
def openings():
    """Roles found by watch.py, rated against the resumes as they are now."""
    kept, own, me = read(DATA / "openings.json", {"roles": [], "checked": ""}), tuple(engine.bases().items()), match.person(read(DATA / "answers.json", {}))
    done, known = CHECKING and CHECKING.poll(), {logos.key(c): c for c in reversed(company_links())}  # as the lists write it, if they do
    return jsonify(checked=kept.get("checked", ""), checking=bool(CHECKING) and done is None, failed=bool(done), prefs={"only": "", "never": "", "all": False, **read(DATA / "role_alerts.json", {})},
                   roles=[{**{k: r[k] for k in ("title", "note", "url", "date")}, **dict(zip(("company", "role"), named(r["title"], known))), "place": (r.get("look") or {}).get("place", ""), "visa": (r.get("look") or {}).get("visa"), "facts": (r.get("look") or {}).get("facts", {}), "sponsor": r.get("sponsor", ""), "page": r.get("page", ""), "list": r.get("list") or "Direct Consideration", **match.rate(r, own, me)}
                          for r in match.once(kept["roles"])])


@app.post("/api/openings")
def role_alerts():
    """Which new roles are worth a notification."""
    prefs = {"only": str(request.json.get("only", ""))[:500], "never": str(request.json.get("never", ""))[:500], "all": bool(request.json.get("all"))}
    with LOCK:
        write(DATA / "role_alerts.json", prefs)
    return jsonify(prefs)


@app.post("/api/openings/check")
def check_openings():
    """Look for new roles now. It goes on in the background, and the page asks how it's going."""
    global CHECKING
    with LOCK:
        if not CHECKING or CHECKING.poll() is not None:
            CHECKING = watcher("now")
    return jsonify(checking=True)


def watcher(what):
    DATA.mkdir(exist_ok=True)
    with open(DATA / "watch.log", "ab") as log:
        return subprocess.Popen([sys.executable, str(ROOT / "watch.py"), what], cwd=ROOT, stdout=log, stderr=log)


@app.get("/api/setup")
def setup():
    """What still has to be set up. Asked only by the pages that show it, because it starts Claude Code."""
    return jsonify(claude=ai.signed_in(), latex=bool(engine.has_latex()), samples=all(r["sample"] for r in resume_list()), sheet=(read(DATA / "sheet.json") or {}).get("url", ""),
                   alerts=ALERTS.exists(), can_alert=sys.platform in ("darwin", "win32"))


@app.post("/api/alerts")
def alerts():
    """Turn the background check and its notifications on or off."""
    if sys.platform not in ("darwin", "win32"):
        raise ResumeError("Notifications only work on a Mac or Windows.")
    if watcher("install" if request.json.get("on") else "uninstall").wait(120):
        raise ResumeError("That didn't work. data/watch.log shows why.")
    return jsonify(alerts=ALERTS.exists())


@app.post("/api/roles/applied")
def mark_role_applied():
    """Remember that the user applied to a listing they haven't made a resume for, by its link."""
    url = str(request.json.get("url", ""))[:2000]
    if not re.match(r"https?://\S+$", url):
        abort(400)
    with LOCK:
        kept = read(DATA / "applied_roles.json", {})
        same = [k for k, a in sent_roles().items() if tracker.clean(a["url"]) == tracker.clean(url)]
        if request.json.get("applied"):
            if not same:
                kept[url] = {"on": date.today().isoformat(), "stage": "Application Sent", "url": url, **{k: str(request.json.get(k, ""))[:300] for k in ("company", "role")}}
        else:
            for k in same:
                kept.pop(k)
            for j in summaries():  # a page that's been open a while may not know there's a job for it now
                if j["url"] and tracker.clean(j["url"]) == tracker.clean(url):
                    (folder(j["id"]) / "applied.json").unlink(missing_ok=True)
        write(DATA / "applied_roles.json", kept)
    adopt()
    return jsonify(applied=date.today().isoformat() if request.json.get("applied") and not same else next((a["on"] for a in sent_roles().values() if tracker.clean(a["url"]) == tracker.clean(url)), None))


@app.post("/api/roles/mark")
def mark_role():
    """Save a listing for later, or hide it. null takes the mark back."""
    url, mark = str(request.json.get("url", ""))[:2000], request.json.get("mark")
    if not re.match(r"https?://\S+$", url) or mark not in ("saved", "hidden", None):
        abort(400)
    with LOCK:
        kept = read(DATA / "role_marks.json", {})
        kept.pop(url, None)
        if mark:
            kept[url] = mark
        write(DATA / "role_marks.json", kept)
    return jsonify(marks=kept)


# ---------- the agent: one application after another ----------

def with_agent(change=None, yours=False):
    """The agent's queue, up to date, after change(queue). Written only if something changed. yours: you stopped it, so there's no notification that it has."""
    links = [a["url"] for a in sent_roles().values()] + [j["url"] for j in summaries() if applied(j["id"])]
    with LOCK:
        kept = read(DATA / "agent.json", {})
        q = agent.tidy({**copy.deepcopy(agent.EMPTY), **copy.deepcopy(kept)}, [u for u in links if u])
        got = change(q) if change else None
        if q != {**agent.EMPTY, **kept}:
            write(DATA / "agent.json", q)
    if kept.get("running") and not q["running"] and not yours:
        done = {s: sum(j["state"] == s for j in q["jobs"]) for s in ("sent", "needs", "check")}
        left = done["needs"] + done["check"]
        try:
            notify("The agent is done", f"{done['sent']} sent." + (f" {left} {'needs' if left == 1 else 'need'} you." if left else ""), page="agent")
        except Exception as e:  # no notifications on this computer. The page shows it too
            app.logger.warning("No notification: %s", e)
    return q, got


def agent_view(q):
    return jsonify(**{k: q[k] for k in ("mode", "base", "tailor", "running")}, jobs=[{k: j.get(k) for k in ("id", "url", "company", "role", "place", "score", "fit", "state", "why", "at", "ticket", "aside", "tried")} | {"held": agent.held(q, j)} for j in q["jobs"]])


@app.get("/api/agent")
def agent_queue():
    return agent_view(with_agent()[0])


@app.post("/api/agent/add")
def agent_add():
    """Roles from the lists here, by their link. Ones that are in the queue or applied to already are left out."""
    urls = [str(u) for u in request.json.get("urls", [])][:200]
    roles = {r["url"]: r for r in openings().get_json()["roles"]}

    def change(q):
        for r in (roles[u] for u in urls if u in roles):
            job = {"id": secrets.token_hex(6), "state": "waiting", "why": "", "at": time.time(), "heard": 0, **{k: r[k] for k in ("url", "page", "role", "place", "score", "fit")}, "company": r["company"] or urlsplit(r["url"]).hostname, "closest": r["base"]}
            if r["url"].startswith("https://") and not any(agent.same(job, j) for j in q["jobs"]):
                q["jobs"].append(job)
    with_agent(change)
    return agent_queue()


@app.post("/api/agent/set")
def agent_set():
    """{"mode", "base", "tailor", "running"}, any of them."""
    sent = request.json
    if sent.get("mode", "supervised") not in ("supervised", "automated") or sent.get("base", "") not in ("", *engine.bases()):
        abort(400)
    if sent.get("running"):
        if not answers.known(read(DATA / "answers.json", {})):
            raise ResumeError("The agent fills forms in from your answers, and you haven't saved any yet. Fill them in under Answers first.")
        if all(r["sample"] for r in resume_list()):
            raise ResumeError("Your resumes are still the two samples from an invented person. Add your own under Background first.")

    def change(q):
        q.update({k: sent[k] for k in ("mode", "base") if k in sent}, **{k: bool(sent[k]) for k in ("tailor", "running") if k in sent})
    with_agent(change, yours=True)
    return agent_queue()


@app.post("/api/agent/job")
def agent_job():
    """{"id", "do"}: what you decide about one in the queue. remove, again, aside (go on without it, it stays in the list), clear (every one that's sent)."""
    ident, do = request.json.get("id"), request.json.get("do")
    if do not in ("remove", "again", "aside", "clear"):
        abort(400)

    def change(q):
        for j in [j for j in q["jobs"] if do == "clear" and j["state"] == "sent" or j["id"] == ident]:
            if do in ("remove", "clear") and j["state"] != "sending":
                q["jobs"].remove(j)
            elif do == "again" and j["state"] in ("ready", "needs", "check"):
                j.update(plain=j.get("plain") or bool(j.get("poor")), ticket="", aside=False)
                agent.put(j, "waiting")
            elif do == "aside" and j["state"] in ("ready", "needs", "check"):
                j["aside"] = True
    with_agent(change)
    return agent_queue()


@app.post("/api/agent/next")
def agent_next():
    """The next job for a tab, or null. Whoever asks first gets it, so two open pages can't start one twice."""
    ready = {}
    q, _ = with_agent()
    if q["tailor"]:
        for j in agent.turn(q)[:2]:  # one being made while the one before it is filled in
            ready[j["id"]] = tailored_for(j)

    def change(q):
        for j in agent.turn(q):
            how = ready.get(j["id"], "" if q["tailor"] else "go")
            if j.get("plain") or how == "go":
                return dict(agent.claim(j))
            if how:  # it can't be tailored, so the rest go on
                j["poor"] = True
                agent.put(j, "needs", f"{how} To send it with your own resume as it is, choose Try again.")
                return None
            return None
    q, job = with_agent(change)
    return jsonify(job=job and {k: job[k] for k in ("id", "ticket", "url")}, tailoring=bool(ready) and not job)


def tailored_for(j):
    """"go" once there's a resume made for this job, "" while it's being made, or why it can't be. Starts it if nobody has."""
    links = {tracker.clean(u) for u in (j["url"], j.get("page")) if u}
    if j.get("plain") or any(s["url"] and tracker.clean(s["url"]) in links and (m := load(s["id"])).get("draft") and m.get("version") for s in summaries()):
        return "go"
    run = next((r for r in TAILOR.values() if tracker.clean(r["url"]) in links), None)
    if run and run["done"] in ("skip", "failed"):
        return run["error"]
    if not run:
        with app.test_request_context(json={"url": j["url"], "company": j["company"], "role": j["role"]}):
            tailor()
    return ""


@app.post("/api/agent/checked")
def agent_checked():
    """Best guesses that were on a form when you pressed its button yourself, so you've seen them: "question\\nanswer"."""
    seen = [str(s)[:600] for s in request.json.get("answers", [])][:80]
    with_agent(lambda q: q.update(checked=[s for s in q["checked"] if s not in seen][-1000:] + seen))
    return jsonify(ok=True)


@app.post("/api/agent/say")
def agent_say():
    """What the panel in a job's tab says about it: {"ticket", "state", "why"}. The answer is how the queue has it now, and what the panel needs to do it."""
    sent = request.json
    ticket, state = str(sent.get("ticket", "")), str(sent.get("state", ""))
    q, job = with_agent(lambda q: ticket and agent.hear(q, ticket, state, str(sent.get("why", ""))))
    return jsonify(running=q["running"], mode=q["mode"], checked=q["checked"], left=sum(j["state"] == "waiting" for j in q["jobs"]), of=len(q["jobs"]), nth=q["jobs"].index(job) + 1 if job else 0,
                   job=job and {**{k: job[k] for k in ("id", "url", "company", "role", "state", "why")}, "base": q["base"] if q["base"] in engine.bases() else job.get("closest") or next(iter(engine.bases()), "")})


# ---------- application forms ----------

@app.get("/api/answers")
def saved_answers():
    """What the user filled in for application forms, and the form itself."""
    saved = read(DATA / "answers.json", {})
    return jsonify(form=[{"section": s, "note": note, "fields": [dict(zip(("key", "label", "options", "example"), f)) for f in fields]} for s, note, fields in answers.FORM],
                   **{"values": {}, "own": [], "jobs": [], "schools": [], **saved, "skills": my_skills(saved)}, own_skills="skills" in saved, **known_logins())


@app.post("/api/answers")
def save_answer():
    """One at a time, since a tab and the extension's panel can both be open: {"key", "answer"}, or {"id", "question", "answer"} for one of their own. Empty removes it."""
    sent = {k: str(request.json.get(k) or "").strip()[:5000] for k in ("key", "id", "question", "answer", "like")}
    with LOCK:
        kept = {"values": {}, "own": [], **read(DATA / "answers.json", {})}
        if sent["key"]:
            if sent["key"] not in answers.LABELS:
                abort(400)
            kept["values"][sent["key"]] = sent["answer"]
        else:
            mine = next((o for o in kept["own"] if o["id"] == sent["id"] or answers.tidy(o["question"]) == answers.tidy(sent["question"])), None)
            if not mine:
                kept["own"].append(mine := {"id": f"own-{secrets.token_hex(4)}"})
            mine.update(question=sent["question"], answer=sent["answer"])
            have = answers.known(kept)
            if sent["like"] == "full" or sent["like"] in answers.PRIVATE or sent["like"] in have and answers.hidden(sent["like"], have):  # a correction of an answer Claude isn't shown, so it isn't shown this either
                mine["private"] = True
            kept["own"] = [o for o in kept["own"] if o["question"]]
        write(DATA / "answers.json", kept)
    return jsonify(values=kept["values"], own=kept["own"])


def my_skills(saved):
    """Yours if you changed them, or else every skill your resumes list, the first resume's order first."""
    if "skills" in saved:
        return saved["skills"]
    real = [tex for r, tex in zip(resume_list(), engine.bases().values()) if not r["sample"]]
    return answers.skills_in([engine.plain(l.raw) for tex in real for l in engine.parse(tex) if l.section == "Technical Skills"])


@app.post("/api/answers/skills")
def save_skills():
    """{"skills": "Python, Go"}, or {"resume": true} to follow the resumes again."""
    with LOCK:
        kept = read(DATA / "answers.json", {})
        if request.json.get("resume"):
            kept.pop("skills", None)
        else:
            kept["skills"] = list({s.casefold(): s for s in reversed([s.strip()[:100] for s in re.split(r"[,\n]", str(request.json.get("skills") or "")) if s.strip()])}.values())[::-1][:200]
        write(DATA / "answers.json", kept)
    return jsonify(skills=my_skills(kept), own_skills="skills" in kept)


@app.post("/api/answers/<kind>")
def save_history(kind):
    """The whole list of jobs or schools. {"resume": true} takes it from the first base resume instead, for the user to check."""
    if kind not in answers.LISTS:
        abort(404)
    items = resume_history()[kind] if request.json.get("resume") else request.json.get("items")
    items = [{k: str(i.get(k) or "").strip()[:4000] for k in answers.LISTS[kind]} for i in items[:20]]
    for i in items:
        for k in ("from", "to"):
            if i[k] and not re.fullmatch(r"((0?[1-9]|1[0-2])/)?(19|20)\d\d", i[k]):
                raise ResumeError(f"Write dates as month and year, such as 09/2025. “{i[k]}” can't be used.")
    with LOCK:
        kept = {**read(DATA / "answers.json", {}), kind: [i for i in items if any(i.values())]}
        write(DATA / "answers.json", kept)
    return jsonify(items=kept[kind])


def resume_history():
    out, org = {"jobs": [], "schools": []}, {}
    name, tex = next(iter(engine.bases().items()))
    lines = engine.parse(tex)
    where = {l.group: l.section for l in lines}
    def month(text):
        if m := re.search(r"([A-Z][a-z]{2})[a-z]*\.? (\d{4})", text):
            return f"{datetime.strptime(m[1], '%b').month:02}/{m[2]}"
        return (re.search(r"\d{4}", text) or [""])[0]
    for group, h in engine.headings(tex).items():
        if "tags" in h:
            continue
        org = h if h.get("org") else org
        place = (org.get("org", "") + " | ").split(" | ")
        begin, _, end = (h.get("dates") or h.get("org_dates") or "").replace("--", "–").partition("–")
        if where.get(group) == "Education" or not where.get(group) and h.get("org") and not h.get("dates"):
            gpa = re.search(r"GPA:? ([\d.]+)", group)
            degree, _, major = re.sub(r"\s*\(.*?\)", "", group).partition(" in ")
            out["schools"].append({"school": place[0], "degree": degree, "major": major, "gpa": gpa[1] if gpa else "", "from": month(begin) if end else "", "to": month(end or begin)})
        elif where.get(group) == "Experience":
            out["jobs"].append({"title": h.get("title") or group, "company": place[0], "location": place[1], "from": month(begin), "to": month(end),
                                "description": "\n".join("• " + engine.plain(l.raw) for l in lines if l.group == group)})
    return out


def known_logins():
    """The accounts, and whether you've set a password of your own for new ones."""
    kept = read(DATA / "logins.json", {})
    return {"usual": logins.USUAL in kept, "logins": {k: v for k, v in kept.items() if k != logins.USUAL}}


@app.post("/api/logins/usual")
def usual_login():
    """Your own password for new accounts: {"password"}, or {"use": true} to see it. An empty one goes back to a new password for each employer."""
    with LOCK:
        if request.json.get("use"):
            return jsonify(password=logins.password(logins.USUAL, logins.USUAL_EMAIL) or "")
        kept, secret = read(DATA / "logins.json", {}), request.json.get("password")
        if secret:
            logins.keep(logins.USUAL, logins.USUAL_EMAIL, logins.fits(secret))
            kept[logins.USUAL] = {"email": logins.USUAL_EMAIL, "made": ""}
        elif logins.USUAL in kept:
            old = logins.password(logins.USUAL, logins.USUAL_EMAIL)
            for host in [h for h, v in kept.items() if not v.get("made") and logins.password(h, v["email"]) == old and h != logins.USUAL]:  # put on a form, but no account came of it
                logins.forget(host, kept.pop(host)["email"])
            kept.pop(logins.USUAL)
            logins.forget(logins.USUAL, logins.USUAL_EMAIL)
        write(DATA / "logins.json", kept)
    return jsonify(known_logins())


@app.post("/api/logins")
def login():
    """What's needed to make or use an account on an employer's site, sent as the page's "url" or the "host" it's kept under: {"email", "saved", "made", "usual"}.
    {"use": true} also returns the password, and with "make" there's always one: yours for new accounts if you set it, or else a new one. {"made": true} is for once the account exists.
    usual: the password here is your own one."""
    sent = request.json
    host = logins.place(sent["url"]) if sent.get("url") else logins.site(sent.get("host"))
    with LOCK:
        kept = read(DATA / "logins.json", {})
        same = [k for k in kept if k.partition("/")[0] == host]
        if host not in kept and len(same) == 1 and not sent.get("make"):  # a sign-in page that doesn't say which employer it's for
            host = same[0]
        email = kept.get(host, {}).get("email") or (read(DATA / "answers.json", {}).get("values", {}).get("email") or "")
        if not email:
            raise ResumeError("Add your email to your answers first.")
        if sent.get("forget"):
            logins.forget(host, email)
            kept.pop(host, None)
            write(DATA / "logins.json", kept)
            return jsonify(known_logins())
        secret = logins.password(host, email) if host in kept else None
        usual = logins.password(logins.USUAL, logins.USUAL_EMAIL) if logins.USUAL in kept else None
        if secret and sent.get("made"):
            kept[host]["made"] = date.today().isoformat()
            write(DATA / "logins.json", kept)
        if sent.get("use") and not secret and not sent.get("make"):
            raise ResumeError("Selvedge has no password for this site. Sign in on the page, or make a new account.")
        if sent.get("use") and (not secret or sent.get("make") and usual and secret != usual and not kept[host].get("made")):  # you set yours after one was made up here
            logins.keep(host, email, secret := usual or logins.make())
            write(DATA / "logins.json", {**kept, host: {"email": email, "made": ""}})
    return jsonify(email=email, saved=bool(secret), made=bool(secret and kept.get(host, {}).get("made")), usual=bool(usual and secret in (usual, None)), **({"password": secret} if sent.get("use") else {}))


@app.post("/api/autofill")
def autofill():
    """The saved answers that fit a form's questions. The extension puts them in, and the page lists what went where.
    {"quick": true} never waits for Claude, and says how many questions are left for it as "more"."""
    saved = read(DATA / "answers.json", {})
    if not answers.known(saved):
        raise ResumeError("You haven't saved any answers yet. Fill in your answers once, then try this form again.")
    saved["skills"], quick, more = my_skills(saved), request.json.get("quick") is True, []
    missed = []  # why Claude couldn't help, if it couldn't. Everything else is still filled in
    return jsonify(found=answers.match(answers.checked(request.json.get("fields")), saved, lambda q, a: matched_before(q, a, missed, more if quick else None)), missed="".join(missed), more=len(more))


DRAFTED = {}  # {(cleaned link, question, longest): Claude's answer, or ""}, so reading a form again doesn't ask again. shortcut: only kept until Selvedge stops, save it if that costs too much of the plan
NOT_ASKED = re.compile(r"cover letter|additional|anything else|\b(?:comments?|notes?|address)\b|\b(?:agree|certify|consent|acknowledge|signature)\b|sponsor|\bvisa\b|work authori[sz]|salary|compensation|\bpay\b|disab|veteran|\bgender\b|\brace\b|ethnic|criminal|convict|felony", re.I)  # facts and promises only the user can give, and boxes that ask nothing


@app.post("/api/autofill/draft")
def draft_answers():
    """Claude's answers to what no saved answer fits, such as "Why us?", from the resumes and approved facts: {"url", "company", "role", "fields"}.
    A sentence that isn't backed up there or by the posting is left out. If that's most of an answer, the question stays open for the user."""
    sent = request.json
    url, asked = str(sent.get("url", "")).strip(), [f for f in answers.checked(sent.get("fields")) if f["type"] == "text" and not f["options"] and not answers.trap(f) and not NOT_ASKED.search(f["label"])]
    if not re.match(r"https?://\S+$", url):
        abort(400)
    mine = {r["name"]: tex for r, tex in zip(resume_list(), engine.bases().values()) if not r["sample"]}  # not someone else's experience
    if not mine:
        return jsonify(found=[], missed="")
    link = tracker.clean(url)
    name = lambda f: (link, f["label"], f["max"])
    todo, missed = [f for f in asked if name(f) not in DRAFTED][:12], ""
    if todo:
        job = next((m for s in summaries() if s["url"] and tracker.clean(s["url"]) == link and (m := load(s["id"])).get("draft") and sent_version(s["id"], m)), None)
        if job:
            told, (resume, others, known), trace = brief(job), candidate(job["id"], job, sent_version(job["id"], job)), tracer(job)
        else:  # not tailored for, so it's the posting and the resumes as they are
            post = _feed(link) or _feed(url) or GLANCED.get(link) or {}
            told = {**{k: str(sent.get(k, ""))[:300] for k in ("company", "role")}, "jd": "" if post.get("form") else post.get("description", "")}
            own = engine.material(Evidence(mine, facts()), mine)
            resume, others, known = [], {n: [{"about": l.scope, "text": plain(l.raw)} for l in engine.parse(t)] + [{"headings": engine.headings(t)}] for n, t in mine.items()}, facts()
            trace = lambda text, sources: engine.trace(text, sources, own, {**told, "terms": match.asked(told["jd"])}, [])
        try:
            out = ai.kit(told, resume, others, known, [{"id": f"q{n}", "question": f["label"] + (f" ({f['hint']})" if f["hint"] else "") + (f" (at most {f['max']} characters)" if f["max"] else "")} for n, f in enumerate(todo)], letter=False)
        except ai.AIError as e:
            out, todo, missed = {"answers": []}, [], str(e)
        got = {a["id"]: a["paragraphs"] for a in out["answers"]}
        for n, f in enumerate(todo):
            paragraphs, whole = [], 0
            for p in got.get(f"q{n}", []):
                kept, cut = [], False
                for s in p["sentences"]:
                    text, whole = " ".join(s["text"].split()), whole + 1
                    cut = any(trace(part, s["sources"])[1] for part in engine.sentences(text)) or cut and bool(re.match(r"(?:it|its|this|that|these|those|they|their|both|also|there)\b", text, re.I))  # one that leans on a sentence that's gone goes too
                    kept += [] if cut else [text]
                paragraphs.append(kept)
            text = "\n\n".join(" ".join(p) for p in paragraphs if p)
            DRAFTED[name(f)] = "" if sum(map(len, paragraphs)) * 2 < whole or f["max"] and len(text) > f["max"] else text
    return jsonify(found=[{"id": f["id"], "value": DRAFTED[name(f)]} for f in asked if DRAFTED.get(name(f))], missed=missed)


def matched_before(questions, shown, missed, more=None):
    """ai.pick_answers, but only for questions that haven't been matched yet. Employers ask the same ones in the same words.
    more: a list the new ones are put on instead of asking about them.
    A match is good for as long as that answer stays the same. That nothing fits is good until any answer changes."""
    path, answer = DATA / "matched.json", {a["key"]: [a["question"], a["answer"]] for a in shown}
    everything = hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()
    name = lambda q: json.dumps({k: v for k, v in q.items() if k != "field"}, sort_keys=True)
    good = lambda e: e["key"] == answers.FOR_A_PERSON or (e["fits"] == answer.get(e["key"]) if e["key"] else e["fits"] == everything)
    old = {q: e for q, e in read(path, {}).items() if good(e)}
    todo = [q for q in questions if name(q) not in old]
    if more is not None:
        more += todo
        todo = []
    try:
        got = ai.pick_answers(todo, shown) if todo else []
    except ai.AIError as e:
        missed.append(str(e))
        todo = []
    if todo:
        picks = {p["field"]: p for p in sorted(got, key=lambda p: p["key"] == answers.FOR_A_PERSON)}  # last, so that verdict wins
        for q in todo:
            p = picks.get(q["field"], {"key": "", "option": ""})
            if p["key"] and p["key"] != answers.FOR_A_PERSON and p["key"] not in answer:
                continue  # a key that doesn't exist, so worth asking again
            old[name(q)] = {"key": p["key"], "option": p["option"], "fits": answer.get(p["key"]) if p["key"] else everything}
        with LOCK:
            write(path, dict(list({**read(path, {}), **old}.items())[-3000:]))
    return [{"field": q["field"], "key": e["key"], "option": e["option"]} for q in questions if (e := old.get(name(q))) and e["key"]]


@app.get("/api/applications")
def applications():
    """What was marked here, and the tracker sheet if there is one, read again each time. If that fails, its last good copy with the reason."""
    link, store = (read(DATA / "sheet.json") or {}).get("url"), DATA / "applications.json"
    kept, error = {"updated": "", "missing": [], "rows": []}, ""
    if link:
        try:
            rows, missing = tracker.parse(tracker.fetch(link))
            kept = {"updated": datetime.now().isoformat(timespec="seconds"), "missing": missing, "rows": rows}
            with LOCK:
                write(store, kept)
        except ResumeError as e:
            kept, error = read(store, kept), str(e)
    today = date.today()
    rows = tracker.enrich(every_application(kept["rows"]), today)
    name = next((engine.person(tex) for tex in engine.bases().values()), "")
    done = read(DATA / "followups.json", {})
    return jsonify(follow=[{**f, "done": done.get(f["key"])} for f in tracker.follow_ups(rows, today, name)], sheet=bool(link), updated=kept["updated"], missing=kept["missing"], error=error, summary=tracker.summary(rows, today), best=tracker.best_resume(rows),
                   rows=[{"own": r.get("own", ""), **{k: r[k] for k in ("oa_due", "oa_done", "interview", "rejected")}, **{k: r[k] for k in ("date", "on", "company", "role", "stage", "resume", "url", "apply_url", "job", "source",
                                         "kind", "outcome", "forward", "days", "yes_days")}} for r in rows])


@app.post("/api/applications")
def save_application():
    """Add an application made anywhere, or change one that's kept here. Anything not sent stays as it is. The sheet is never changed."""
    sent, today = request.json, date.today().isoformat()
    own = str(sent.get("own") or "")
    job = bool(re.fullmatch(r"[0-9a-f]{12}", own))
    if job:
        folder(own)
    others = sent_roles()
    old = application(own) if job else others.get(own)
    if own and not old:
        raise Gone("That application isn't in Selvedge any more.")
    entry = {"on": today, "stage": "Application Sent", **(old or {})}
    if not job:
        for k in ("company", "role", "url"):
            entry[k] = " ".join(str(sent.get(k, entry.get(k, ""))).split())[:2000 if k == "url" else 300]
        if not entry["company"] and (not old or "company" in sent):
            raise ResumeError("Which company was it?")
        if entry["url"] and not re.match(r"https?://\S+$", entry["url"]):
            raise ResumeError("The link has to start with https://, or be left empty.")
        if entry["url"] and tracker.clean(entry["url"]) in {tracker.clean(u) for u in [a["url"] for k, a in others.items() if k != own] + [j["url"] for j in summaries() if applied(j["id"])] if u}:
            raise ResumeError("That posting is already in your applications.")
    if "on" in sent:
        entry["on"] = iso_day(sent["on"], blank=False)
    if "stage" in sent and sent["stage"] != old_stage(old):
        if sent["stage"] not in tracker.STAGES:
            abort(400)
        entry = tracker.moved(entry, sent["stage"], today, stamp=bool(old) or entry["on"] == today)
    for k in ("oa_due", "oa_done", "interview", "rejected"):
        if k in sent:
            entry[k] = iso_day(sent[k])
    if job:
        write(folder(own) / "applied.json", entry)
    else:
        keep_role(own or f"own:{secrets.token_hex(6)}", entry)
        adopt()
    return jsonify(application=entry)


def old_stage(entry):
    return (entry or {}).get("stage", "Application Sent")


@app.post("/api/applications/remove")
def remove_application():
    """Take one off the list. A job stays in Selvedge, just not marked as applied."""
    own = str(request.json.get("own", ""))
    if re.fullmatch(r"[0-9a-f]{12}", own):
        (folder(own) / "applied.json").unlink(missing_ok=True)
    elif not keep_role(own, None):
        raise Gone("That application isn't in Selvedge any more.")
    return jsonify(own=own)


@app.post("/api/sheet")
def connect_sheet():
    """Use a Google Sheet too, once it has been read without a problem. An empty link stops using it."""
    url = str(request.json.get("url", "")).strip()
    if url:
        tracker.parse(tracker.fetch(url))
        write(DATA / "sheet.json", {"url": url})
    else:
        (DATA / "sheet.json").unlink(missing_ok=True)
    (DATA / "applications.json").unlink(missing_ok=True)  # a copy of the other sheet
    return jsonify(url=url)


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

CHECKING_AGAIN = set()


def again(url):
    try:
        ai.recheck(url)
    finally:
        CHECKING_AGAIN.discard(url)


@app.post("/api/posting")
def posting():
    url = str(request.json.get("url", "")).strip()
    if not re.match(r"https?://\S+$", url):
        raise ResumeError("Enter a full link that starts with https://")
    post = ai.fetch_posting(url, str(request.json.get("text", ""))[:200_000])
    if post.pop("old", False) and url not in CHECKING_AGAIN:  # shown as it was, and looked at again meanwhile
        CHECKING_AGAIN.add(url)
        threading.Thread(target=again, args=(url,), daemon=True).start()
    title = str(request.json.get("title", ""))[:300]  # what the job list calls it, which can say more
    return jsonify({**post, "facts": details.facts(post["description"], f"{post['role']} {title}", post.get("given")), "sections": details.sections(post["description"]),
                    "skills": fit(url, post["description"], match.role_of(title) or post["role"], post.get("given")), "about": read(DATA / "companies.json", {}).get(url)})


@app.post("/api/posting/company")
def posting_company():
    """Look up the employer before deciding. Kept by link, so tailoring for the same job doesn't look it up again."""
    url, name, role, jd = (str(request.json.get(k, "")).strip() for k in ("url", "company", "role", "text"))
    if not name or not jd:
        abort(400)
    found = ai.company(name[:200], role[:300], jd[:60_000])
    if found["claims"]:
        with LOCK:
            write(DATA / "companies.json", {**read(DATA / "companies.json", {}), url: found})
    return jsonify(about=found)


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
    adopt()  # they may have applied from the listing already
    return view(job)


# ---------- from the browser extension: what a job is, and tailoring for it in the background ----------

@lru_cache(maxsize=300)
def _feed(url):
    return postings.feed(url)[0]


def spelled(company, sent):
    """Some job boards only know a company by its address there, such as "cologix". The page usually has it with its capitals."""
    if not company or company != company.lower():
        return company
    given = sent.get("given") if isinstance(sent.get("given"), dict) else {}
    seen = re.findall(rf"(?<!\w){re.escape(company)}(?!\w)", f"{given.get('company', '')} {str(sent.get('title', ''))[:300]} {str(sent.get('text', ''))[:60_000]}", re.I)
    return next((s for s in seen if s != company), company[0].upper() + company[1:])


GLANCED = {}  # {cleaned link: what its posting said}, so the form a few pages later still knows


@app.post("/api/glance")
def glance():
    """Company, role and how many of the skills you have, for the page you're looking at. Never asks Claude, since it runs on every job page."""
    sent, url = request.json, str(request.json.get("url", "")).strip()
    if not re.match(r"https?://\S+$", url):
        abort(400)
    key = tracker.clean(url)
    given = sent.get("given") if isinstance(sent.get("given"), dict) else {}
    told = {k: " ".join(str(given.get(k, "")).split())[:200] for k in ("company", "role", "type")}
    told["company"] = re.sub(r"\s*[-–|:]?\s*\b(?:candidate experience(?: site)?|(?:external )?career(?:s)?(?: (?:site|page|portal|center|centre))?|job (?:board|site|openings))$", "", told["company"], flags=re.I) or told["company"]  # "Acme Candidate Experience site"
    told["role"] = re.sub(r"^(?=[\w-]*\d{4})[A-Z]{0,4}[\d-]{4,}\s*[:–-]\s*(?=\w)", "", told["role"])  # a requisition's number in front
    post = _feed(key) or _feed(url)
    if not post:
        post, was = {**told, "url": url, "description": str(sent.get("text", ""))[:60_000], "form": sent.get("kind") != "posting"}, GLANCED.get(key)
        if post["form"] and not was:  # its posting may have been looked at just before, a step up from here
            was = next((p for p in GLANCED.values() if not p["form"] and _same_link(url, p["url"])), None)
        if was and (post["form"] or not was["form"] and len(post["description"]) < len(was["description"])):  # a form or a thank-you page says little about its job
            post = was
        if len(GLANCED) > 300:
            GLANCED.clear()
        GLANCED[key] = post
    kind = post.get("type") or told["type"] or ("Internship" if match.INTERN.search(listed(url).get("note", "").partition(".")[0]) else "")
    found = details.facts(post["description"], post["role"], {"type": kind, **{k: v for k, v in (post.get("given") or {}).items() if v}})
    place = re.match(r"Location: ([^\n]+)", post["description"])
    facts = {**({"Location": place[1]} if place else {}), **{f["name"]: f["value"] for f in found}}
    return jsonify(url=url, company=spelled(post["company"], sent) or told["company"], role=post["role"] or told["role"], facts=[[k, facts[k]] for k in ("Type", "Location", "Where you work", "Pay", "Starts", "Apply by") if k in facts and len(facts[k]) < 70], visa=match.visa(post["description"]),
                   skills=fit(url, post["description"], post["role"] or told["role"], {"type": kind, **(post.get("given") or {})}, form=post.get("form", False)))


TAILOR = {}  # {id: run}, oldest first. shortcut: only kept until Selvedge stops, save them if that ever loses one that mattered
TODO = queue.Queue()


def shown(run):
    return {k: run[k] for k in ("id", "url", "company", "role", "job", "step", "done", "error", "score")}


@app.get("/api/tailor")
def tailor_runs():
    return jsonify(runs=[shown(r) for r in TAILOR.values()])


@app.post("/api/tailor")
def tailor():
    """Line up a job to tailor for, and answer right away. text: the page as the user sees it. job: one that's in Selvedge, to go on with even if it's a poor fit."""
    sent = request.json
    if sent.get("dismiss"):
        with LOCK:
            if TAILOR.get(sent["dismiss"], {}).get("done"):
                del TAILOR[sent["dismiss"]]
        return tailor_runs()
    job = load(str(sent["job"])) if sent.get("job") else None
    url = job["url"] if job else str(sent.get("url", "")).strip()
    if not job and not re.match(r"https?://\S+$", url):
        raise ResumeError("Enter a full link that starts with https://")
    job = job or next((load(j["id"]) for j in summaries() if j["url"] and tracker.clean(j["url"]) == tracker.clean(url)), None)
    if job and job.get("draft") and job.get("version"):
        raise ResumeError("You already have a resume for this job.")
    said = lambda k, most: " ".join(str(sent.get(k, "")).split())[:most]
    with LOCK:
        same = [r for r in TAILOR.values() if job and r["job"] == job["id"] or url and tracker.clean(r["url"]) == tracker.clean(url)]
        if any(not r["done"] for r in same):  # pressed twice
            return tailor_runs()
        for r in same:
            del TAILOR[r["id"]]
        run = {"id": secrets.token_hex(6), "url": url, "company": job["company"] if job else said("company", 200), "role": job["role"] if job else said("role", 300), "job": job["id"] if job else "",
               "step": "Waiting for the one before it." if any(not r["done"] for r in TAILOR.values()) else "Starting.", "done": "", "error": "", "score": None, "text": str(sent.get("text", ""))[:200_000], "sure": bool(sent.get("job"))}
        line_up(run)
    return tailor_runs()


WORKER = None


def line_up(run):
    global WORKER
    TAILOR[run["id"]] = run
    RUNNING.add(run["id"])  # so Restart waits for it
    TODO.put(run)
    if not WORKER or not WORKER.is_alive():
        WORKER = threading.Thread(target=work, daemon=True)
        WORKER.start()


def waiting(run, on=True):
    """Jobs held up by the plan's limit. That can take hours, so they're kept in case Selvedge stops before then."""
    with LOCK:
        kept = [r for r in read(DATA / "waiting.json", []) if r["id"] != run["id"]] + [run] * on
        if on or (DATA / "waiting.json").exists():
            write(DATA / "waiting.json", kept)


def notify(*args, **more):
    import watch  # it imports this file
    watch.notify(*args, **more)


def work():
    """One at a time: each already asks Claude several things at once, and they all count towards the same plan."""
    while True:
        run = TODO.get()
        try:
            tailor_one(run)
        except ai.Limit as e:  # it keeps its place, and goes on from the last finished step
            wait = max(e.until - time.time(), 0) + 60 if e.until else 1800
            run["step"] = f"{e} Selvedge goes on with this by itself then." if e.until else f"{e} Selvedge tries again every half hour."
            waiting(run)
            again = threading.Timer(wait, line_up, [run])
            again.daemon = True
            again.start()
            RUNNING.discard(run["id"])
            continue
        except (ResumeError, ai.AIError) as e:
            run.update(done="failed", error=str(e))
        except Exception:
            app.logger.exception("Tailoring in the background failed")
            run.update(done="failed", error="Something broke in the app. Its log shows the details.")
        run.pop("text", None)
        waiting(run, False)
        RUNNING.discard(run["id"])
        who = run["company"] or urlsplit(run["url"]).hostname or "that job"
        title, body = {"ready": (f"{who}: your resume is ready", f"{run['role']}." + (f" It scores {run['score']}." if run["score"] is not None else "") + " Read it over before you send it."),
                       "skip": (f"{who} may not be a fit", f"{run['error']} Tailor it anyway from Selvedge if you like."), "failed": (f"{who}: no resume yet", run["error"])}[run["done"]]
        try:
            notify(title, body, page=f"job/{run['job']}" if run["job"] else "new")
        except Exception as e:  # no notifications on this computer. The page shows it too
            app.logger.warning("No notification: %s", e)


def tailor_one(run):
    """The same steps as the page takes, without a page waiting. It holds the job from start to end, so nothing else changes it in between."""
    def do(route, *args, **body):
        with app.test_request_context(json=body):
            return getattr(route, "__wrapped__", route)(*args).get_json()
    if not run["job"]:
        run["step"] = "Reading the job."
        with app.app_context():
            post = ai.fetch_posting(run["url"], run["text"])
        company = post["company"] or run["company"]  # the page's title often says it when the posting's text doesn't
        made = do(new_job, jd=f"{post['role']}{' at ' + company if company else ''}\n\n{post['description']}", url=run["url"])
        run.update(job=made["id"], company=made["company"], role=made["role"])
    job_id = run["job"]
    with LOCK:
        if job_id in STEPS:
            raise ResumeError("Selvedge was already working on this resume. Try again once that's done.")
        STEPS[job_id] = "Starting."
    def stage(what):
        run["step"] = STEPS[job_id] = what
    try:
        job = load(job_id)
        if not job.get("draft"):
            if not job.get("fit_check"):
                stage("Checking the fit.")
                do(check_fit, job_id)
            check = fit_view(load(job_id)) or {}
            if check.get("verdict") == "skip" and not run["sure"]:
                no = next((c["text"] for c in check["conditions"] if c["status"] == "conflicts"), "")
                run.update(done="skip", error=f"It asks for something that rules you out: {no}." if no else f"Your resumes don't show {check['missing']} of the {check['asked']} things it requires.")
                return
            if "market_error" not in job:
                stage("Researching the company and similar jobs. This takes a few minutes.")
                do(research, job_id)
            stage("Tailoring your resume. This takes a few minutes.")
            do(hem, job_id)
        stage("Building and scoring the PDF.")
        job = load(job_id)
        make_version(job, chosen(job))  # the changes the page would have turned on
        run.update(done="ready", score=(job.get("score_after") or {}).get("total"))
    finally:
        STEPS.pop(job_id, None)


@app.post("/api/jobs/<job_id>/fit")
@busy("Checking the fit.")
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
                           f"{datetime.now():%B} {date.today().day}, {date.today().year}")
    except ai.Limit:
        raise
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
@busy("Saving your answer.")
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


def kind_of_role(job):
    """"Software Engineer Intern, Summer 2027 (Remote)" and "Intern - Software Engineer" are the same kind of role."""
    words = re.sub(r"\([^)]*\)", " ", f"{job['role']} {job['level']}".lower())
    return " ".join(sorted(set(re.findall(r"[a-z+#]{2,}", words)) - {"the", "and", "of", "for", "in", "at", "summer", "fall", "spring", "winter", "autumn", "remote", "hybrid", "onsite", "program", "position", "role", "not", "stated"}))


def known_company(job):
    """What was found out about the company for another job there. The advice in it was for that role, so it only comes along for the same kind."""
    since = (date.today() - timedelta(days=30)).isoformat()
    for path in (DATA / "jobs").glob("*/job.json"):
        other = read(path) or {}
        found = other.get("research") or {}
        if found.get("claims") and other["id"] != job["id"] and other["company"].casefold().strip() == job["company"].casefold().strip() != "" and (found.get("on") or other["created"][:10]) >= since:
            return {"on": other["created"][:10], **found, "angles": found.get("angles", []) if kind_of_role(other) == kind_of_role(job) else []}


@app.post("/api/jobs/<job_id>/research")
@busy("Researching the company.")
def research(job_id):
    """The company and the market, side by side. Either can fail without losing the other. No resume text is sent."""
    job = load(job_id)
    own = [k["term"] for k in job["keywords"] if k["from"] == "job"]

    def attempt(call, *args):
        try:
            return call(*args), ""
        except ai.Limit:
            raise  # the rest couldn't go on either, so this is done again later
        except ai.AIError as e:
            return None, str(e)

    kinds, same = DATA / "markets.json", kind_of_role(job)
    # Asking again looks again. Otherwise what was found for another job is used: the company's for a month, a kind of role's for two weeks.
    past = None if "postings" in job else (read(kinds, {}).get(same) or {})
    past = past.get("read") if past and past["on"] >= (date.today() - timedelta(days=14)).isoformat() else None
    with ThreadPoolExecutor() as pool:
        known = None if job.get("research") else read(DATA / "companies.json", {}).get(job["url"]) or known_company(job)  # the first is from the listing
        about = pool.submit(lambda: (known, "")) if known else pool.submit(attempt, ai.company, job["company"], job["role"], job["jd"])
        trends = pool.submit(attempt, ai.market, job["company"], job["role"], job["level"], own, past)
    (company, company_error), (market, market_error) = about.result(), trends.result()

    job = load(job_id)  # these calls take minutes, so start from what's saved now
    job.update(company_error=company_error, market_error=market_error)
    if company:
        job["research"] = {"on": date.today().isoformat(), **company}
    if market:
        if market["postings"] and not past:
            with LOCK:
                recent = {k: m for k, m in read(kinds, {}).items() if m["on"] >= (date.today() - timedelta(days=14)).isoformat()}
                write(kinds, {**recent, same: {"on": date.today().isoformat(), "read": market["read"]}})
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
@busy("Matching your resumes to the job.")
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
    said = "\n".join([evidence.all, evidence.done])  # a job title or degree can meet a requirement too
    shown = {q["id"]: engine.plain(q["quote"]) for q in out["requirements"] if engine.quoted_in(engine.plain(q["quote"]), said)}
    for q in job["requirements"]:
        q["shown_by"] = shown.get(q["id"], "")

    changes = []
    for e in out["edits"]:
        line = lines.pop(e["line"], None)  # one edit per line
        if line and " ".join(e["new"].split()) != line.raw:
            changes.append(make_change(f"c{len(changes) + 1}", "edit", line, e["new"], e, job, evidence, light=True))
    add_line_counts(tex, changes)
    job.update(base_reason="You chose this one." if base else out["base_reason"], fit=out["fit"])
    start_draft(job, "hem", {"changes": changes})
    return view(job)


@app.post("/api/jobs/<job_id>/build")
@busy("Building the PDF.")
def build(job_id):
    job = load(job_id)
    if not job.get("draft"):
        raise ResumeError("Tailor this job first.")
    draft, asked = job["draft"], set(request.json.get("accepted", []))
    make_version(job, [c["id"] for c in draft["changes"] if (c["id"] in asked or c.get("mine")) and not c["problems"]])
    return view(job)


def make_version(job, accepted):
    """Build the PDF with these changes, then check and score it. A version is kept even if it can't be scored."""
    tex, draft = job["base_tex"], job["draft"]
    done_tex = engine.render(tex, draft, accepted)
    n, built = build_version(job, done_tex)
    job.pop("picked", None)
    job.update(accepted=accepted, version=n, build={"pages": built["pages"], "max_pages": most(tex), "tailored": True},
               report=report(job, built["text"]), ats={"checks": engine.ats_checks(done_tex, built), "text": built["text"]})
    if not (folder(job["id"]) / "versions" / str(n) / "version.json").exists():
        save_version({**job, "score_after": None, "score_error": "This version wasn't scored."}, n)
    try:
        if not current(job.get("score_before")):  # scored on the old scale, or not at all
            job["score_before"] = rate(job, tex, engine.build(tex))
        job.update(score_after=rate(job, done_tex, built), score_error="")
        save_version(job, n)
    except ai.AIError as e:
        job.update(score_after=None, score_error=f"The PDF is ready, but it couldn't be scored. {e}")
    save(job)


@app.post("/api/jobs/<job_id>/lines")
@busy("Checking that the line fits.")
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
@busy("Reading the lines you wrote.")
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
@busy("Opening the version.")
def load_version(job_id, n):
    """Go back to a version's edits. The research stays as it is now."""
    job, saved = load(job_id), read(version_path(job_id, n) / "version.json")
    set_aside(job, saved["state"]["mode"], request.json.get("picked"))
    pick_up(job, saved, n)
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/switch")
@busy("Bringing those edits back.")
def switch(job_id):
    """From a Recut back to the small edits as they were, or the other way round. Nothing is lost either way."""
    job, mode = load(job_id), request.json.get("mode")
    if mode not in ("hem", "recut") or not job.get("draft") or mode == job["mode"]:
        abort(400)
    saved, answers = set_by(job, mode), job.get("answers", [])
    if not saved:
        raise ResumeError("There are no edits like that to go back to.")
    set_aside(job, mode, request.json.get("picked"))
    pick_up(job, saved, saved["version"])
    job["answers"] = answers  # what they've said since still counts
    if "picked" in saved:
        job.update(picked=saved["picked"], unplaced=saved["unplaced"])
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
        write(path, application(job_id) or {"on": date.today().isoformat(), "stage": "Application Sent"})
        job = load(job_id)
        if job.get("version") and not final(job_id):  # so Applications knows which resume went out
            write(folder(job_id) / "final.json", {"n": job["version"]})
    else:
        path.unlink(missing_ok=True)
    return jsonify(applied=applied(job_id), application=application(job_id), **version_list(job_id))


@app.post("/api/jobs/<job_id>/delete")
def delete_job(job_id):
    """Moved, not erased, so it can be undone. If they applied, that stays in Applications: it still happened."""
    sent, j = application(job_id), load(job_id)
    (DATA / "deleted").mkdir(exist_ok=True)
    if sent:
        keep_role(f"job:{job_id}", {**sent, **{k: j[k] for k in ("url", "company", "role")}})
        (folder(job_id) / "applied.json").unlink()
    patient(lambda: folder(job_id).rename(DATA / "deleted" / job_id))
    return jsonify(id=job_id)


@app.post("/api/jobs/<job_id>/restore")
def restore_job(job_id):
    path = DATA / "deleted" / job_id
    if not re.fullmatch(r"[0-9a-f]{12}", job_id) or not path.is_dir():
        raise ResumeError("That job isn't in the deleted folder any more.")
    patient(lambda: path.rename(DATA / "jobs" / job_id))
    adopt()
    return jsonify(id=job_id)


@app.post("/api/jobs/<job_id>/kit")
def draft_kit(job_id):
    """Draft the letter, answers to pasted questions, or both. Answers are added; only {"letter": true} replaces the letter."""
    job, letter = load(job_id), bool(request.json.get("letter"))
    asked = request.json.get("questions", [])
    if not isinstance(asked, list):
        abort(400)
    asked = [str(q).strip() for q in asked if str(q).strip()]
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
    write(folder(job["id"]) / "prep.json", p)
    if not p["pages"]:
        return
    try:
        out, error = ai.reports(job["company"], job["role"], p["pages"]), ""
    except ai.AIError as e:
        out, error = None, str(e)
    with LOCK:
        now = prep(job["id"]) or p  # as it is now, not minutes ago
        if now["pages"].keys() == p["pages"].keys():  # if pages were added meanwhile, whoever added them is reading them all
            if out:
                for url, about in out["threads"].items():
                    now["pages"][url].update(about)
                now.update(findings=out["findings"], stale=True)
            else:
                now["error"] = error
            write(folder(job["id"]) / "prep.json", now)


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
@busy("Working out what to ask you.")
def questions(job_id):
    job = load(job_id)
    if not job.get("draft"):
        raise ResumeError("Tailor this job first.")
    s = job.get("score_after") or job.get("score_before")
    if not current(s):
        gaps = [(k["term"], 0) for k in job["report"] if k["status"] == "gap"] + [(q["text"], 0) for q in job["requirements"] if not q["shown_by"] and not engine.about_place(q, job)]
    else:  # what the score found missing, so nothing already on the resume is asked for
        yours = [t for t in s["todo"] if t["who"] == "you"]
        gaps = [(t["text"], t["points"]) for t in yours if t["kind"] == "ask"]
        gaps += [(f"{t['why']} The strength: {t['text']}. Ask for a real time they did it, at work or in a project.", t["points"]) for t in yours if t["kind"] == "strength"]
        gaps += [(f"{t['why']} The bullet: {t['text']}", t["points"]) for t in yours if t["kind"] == "line"][:8]
        gaps = sorted(gaps, key=lambda g: -g[1])
        gaps += [(k["term"], 0) for k in job["report"] if k["status"] == "gap" and k["from"] == "market"]
    known = groups()
    asked = ai.questions(brief(job), [{"number": n, "gap": text, "points": points} for n, (text, points) in enumerate(gaps)], resumes_for_claude(job), facts(), known)
    job["questions"] = [{**q, "about": q["about"] if q["about"] in known else "", "points": gaps[q["gap"]][1] if 0 <= q.get("gap", -1) < len(gaps) else 0} for q in asked]
    save(job)
    return view(job)


@app.post("/api/jobs/<job_id>/recut")
@busy("Reading the job and everything you've written.")
def recut(job_id):
    job, picked = load(job_id), request.json.get("picked")
    small = small_edits(job, picked)
    set_aside(job, "recut", picked)
    rebuild(job, request.json.get("answers", []), small)
    return view(job)


def small_edits(job, picked=None):
    """{line: change} for the small edits that are turned on. A Recut starts from these, and falls back to them."""
    if not job.get("draft"):
        return {}
    if job["mode"] == "hem":
        draft, on = job["draft"], chosen(job) if picked is None else picked
    else:  # from an earlier Recut, the small edits are the ones set aside before it
        saved = set_by(job, "hem")
        if not saved or [l.raw for l in engine.parse(saved["state"]["base_tex"])] != [l.raw for l in engine.parse(job["base_tex"])]:
            return {}
        draft, on = saved["state"]["draft"], saved.get("picked", saved["state"]["accepted"])
    return {c["line"]: {**c, "id": f"s{c['id']}", "small": True} for c in draft["changes"]
            if c["id"] in on and c["kind"] == "edit" and not c["problems"] and not c.get("mine")}


def pool(job, small):
    """Every line this person has written that could go on the resume: {text: whether it's a bullet}."""
    lines = [l for tex in current_bases(job).values() for l in engine.parse(tex) if l.section != "Education"]
    return {**{plain(l.raw): l.section in engine.BULLET_SECTIONS for l in lines}, **{c["new_text"]: c["section"] in engine.BULLET_SECTIONS for c in small.values()}}


def worklist(job, s, small):
    """What a Recut has to get done, from the score and from everything the person has written."""
    evidence, texts = evidence_for(job), pool(job, small)
    about = {plain(l.raw): l.group for tex in current_bases(job).values() for l in engine.parse(tex)} | {c["new_text"]: c["group"] for c in small.values()}
    try:
        have, shows = marks(job, job["base_tex"], texts)
    except ai.AIError:  # it's a help, not a must
        have, shows = {}, job.get("shows", {})
    line = lambda t: {"about": about[t], "text": t}
    where = lambda quote: list(dict.fromkeys(a for a, t in evidence.items if a and quote and engine.quoted_in(quote, t, 1)))[:3]
    said = {**{q["text"]: q.get("shown_by", "") for q in job["requirements"]}, **{k["term"]: k.get("quote", "") for k in job["keywords"]}}
    todo = s["todo"] if current(s) else []
    needs = [{"asks": q["text"], "need": q["need"], "lines": [line(t) for t in texts if q["id"] in shows.get(t, [])][:4]} for q in job["requirements"]]
    return {"requirements": sorted((n for n in needs if n["lines"]), key=lambda n: n["need"] != "must"),
            "not_shown_yet": [{"what": t["text"], "said": said.get(t["text"], ""), "where": where(said.get(t["text"], "")), "worth": t["points"], "note": t["why"]}
                              for t in todo if t["kind"] == "ask" and t["who"] in ("fix", "maybe")],
            "strengths": [{"strength": t["text"], "lines": [line(x) for x in texts if t["text"] in have.get(x, {}).get("strengths", [])][:3]} for t in todo if t["kind"] == "strength"],
            "weak": [{"text": t["text"], "why": t["why"]} for t in todo if t["kind"] == "line"],
            "final": [{"about": c["group"], "text": c["new_text"]} for c in job["draft"]["changes"] if c.get("mine") and c["new"]]}


def own_words(job):
    """Words nobody could call a tool's: the person's own, and the job's terms."""
    return "\n".join([evidence_for(job).all, *(k["term"] for k in job["keywords"])])


def repair(job, changes):
    """One more try at rewrites the rules block or that sound machine-written. A new wording is taken only if it has fewer faults."""
    own, lines = own_words(job), {l.id: l for l in engine.parse(job["base_tex"])}
    faults = lambda c: c["problems"] + engine.stilted(c["new_text"], c["old_text"], own)
    bad = {c["id"]: c for c in changes if c["kind"] != "remove" and not c.get("small") and faults(c)}
    if not bad:
        return
    step(job, f"Rewording {len(bad)} {'line' if len(bad) == 1 else 'lines'} that broke a rule or sounded stiff.")
    room = {l.id: m["room"] for l, m in measured(job["base_tex"])}
    try:
        told = ai.polish(brief(job), [{"id": i, "section": c["section"], "about": c["group"], "latex": c["new"], "room": room.get(c["line"], 0), "fix": faults(c)} for i, c in bad.items()],
                         [], resumes_for_claude(job), facts() + job.get("answers", []))
    except ai.AIError:  # the rest of the draft is still good
        return
    evidence = evidence_for(job)
    for b in told:
        c = bad.pop(b["line"], None)
        if c and b["new"].strip():
            line = lines.get(c["line"]) or Line("", c["section"], c["group"], c["group"], "")
            again = make_change(c["id"], c["kind"], line, b["new"], b, job, evidence, light=False)
            if (len(again["problems"]), len(faults(again))) < (len(c["problems"]), len(faults(c))):
                changes[changes.index(c)] = again


def rebuild(job, given, small):
    """Recut: a new draft of the whole resume around the user's answers. small: from small_edits(), what it starts from."""
    asked = job.get("questions")
    if asked is None:
        raise ResumeError("Start Recut first.")
    if not isinstance(given, list) or not all(isinstance(a, dict) for a in given):
        abort(400)
    known = groups()
    job["answers"] = [{"text": str(a["text"]).strip(), "about": a["about"] if a["about"] in known else "",
                       "question": q["question"]} for q, a in zip(asked, given) if str(a["text"]).strip()]
    tex = job["base_tex"]
    add_line_counts(tex, list(small.values()))  # the layout may have changed since they were made
    lines, evidence = {l.id: l for l in engine.parse(tex)}, evidence_for(job)
    size = [(l, m) for l, m in measured(tex) if l.section != "Education"]
    over = sum(engine.build(tex)["rows"][most(tex):])  # what has to go for the resume to fit
    wide = sum(len(engine.plain(l.raw)) + m["room"] for l, m in size) // max(sum(m["lines"] for _, m in size), 1)
    s = job.get("score_after") or job.get("score_before")
    resumes = resumes_for_claude(job)
    for row in resumes[job["base"]]:
        if row.get("id") in small:
            row["latex"] = small[row["id"]]["new"]
    plan = worklist(job, s, small)
    step(job, "Rewriting your resume around this job. This is the longest part.")
    out = ai.recut(brief(job), job["base"], resumes, facts(), job["answers"], sum(m["lines"] for _, m in size) - over, wide, plan)
    step(job, "Checking every line against what you've written.")
    changes, order = [], {}

    def change(kind, line, item):
        cid = f"c{len(changes) + 1}"
        changes.append(make_change(cid, kind, line, item.get("new", ""), item, job, evidence, light=False))
        return cid

    top = next((l for l in lines.values() if l.section == "Summary"), None)
    now = lambda line: small[line.id]["new"] if line.id in small else line.raw  # what Claude saw, and what stays if it leaves the line alone
    if top and out["summary"]["new"].strip() not in ("", now(top)):
        change("edit", top, out["summary"])
    for g in out["groups"]:
        own = {l.id: l for l in lines.values() if l.group == g["group"] and l.section not in ("Summary", "Education")}
        if not own or g["group"] in order:
            continue
        section, refs = next(iter(own.values())).section, []
        for b in g["bullets"]:
            if b["line"] in own and b["line"] not in refs:
                refs.append(b["line"])
                if b["new"].strip() not in ("", now(own[b["line"]])):
                    change("edit", own[b["line"]], b)
            elif not b["line"] and b["new"].strip() and section in engine.BULLET_SECTIONS and in_one_place(tex, g["group"]):
                refs.append(change("add", Line("", section, g["group"], g["group"], ""), b))
        if not in_one_place(tex, g["group"]):  # two roles share this title, so only rewording is safe
            continue
        for lid, line in own.items():
            if lid not in refs:
                change("remove", line, {"reason": "Left out to make room for what this job cares about."})
        order[g["group"]] = refs
    repair(job, changes)
    # Where a rewrite wasn't made or can't be used, the small edit stands.
    changes = [c for c in changes if not (c["kind"] == "edit" and c["problems"] and c["line"] in small)]
    done = {c["line"] for c in changes}
    changes += [c for line, c in small.items() if line not in done]
    add_line_counts(tex, changes)
    start_draft(job, "recut", {"changes": changes, "order": order, "projects": out["projects"]})


# ---------- finishing ----------

def defended(job, changes):
    """Changes whose wording is all backed up, or that the user could defend: their own words about that work answer for it.
    Those words are kept on the change, to show. Whatever can't be settled is left out."""
    evidence = evidence_for(job)
    loose = [c for c in changes if c["inferred"] and not c["problems"] and not c.get("mine") and not c.get("small")]
    words = {c["id"]: evidence.done if c["section"] in engine.LISTED else evidence.scope(c["section"], c["group"]) for c in loose}
    try:
        told = ai.defend([{"id": c["id"], "line": c["new_text"], "terms": c["inferred"], "their_words": words[c["id"]]} for c in loose]) if loose else []
    except ai.AIError:
        told = []
    for c in loose:
        d = next((d for d in told if d["id"] == c["id"]), None)
        if d and d["holds"] and engine.quoted_in(plain(d["quote"]), words[c["id"]], 4):
            c["defence"] = {"question": d["question"], "quote": plain(d["quote"])}
    return [c for c in changes if not c["problems"] and (not c["inferred"] or c.get("mine") or c.get("small") or c.get("defence"))]


def fitted(job, accepted):
    """These changes, without the ones that push the resume onto another page."""
    longer = sorted((c for c in job["draft"]["changes"] if c["id"] in accepted and c.get("extra_lines", 0) > 0 and not c.get("mine")), key=lambda c: -c["extra_lines"])
    limit = most(job["base_tex"])
    while longer and engine.build(engine.render(job["base_tex"], job["draft"], accepted))["pages"] > limit:
        out = longer.pop()  # the smallest first
        fewer = [i for i in accepted if i != out["id"]]
        try:
            engine.render(job["base_tex"], job["draft"], fewer)
        except ResumeError:  # it's the only line left under its role
            continue
        accepted = fewer
    return accepted


def trimmed(job, accepted):
    """If it's still too long, drop the last bullet of whichever role or project has the most, until it fits. Bullets are in order of importance."""
    tex, draft = job["base_tex"], job["draft"]
    lines = {l.id: l for l in engine.parse(tex)}
    while engine.build(engine.render(tex, draft, accepted))["pages"] > most(tex):
        gone = {c["line"] for c in draft["changes"] if c["kind"] == "remove" and c["id"] in accepted}
        on = {c["line"] or c["id"]: c for c in draft["changes"] if c["id"] in accepted and c["kind"] != "remove"}
        left = {}
        for b in engine.layout(tex, draft):
            if b["section"] in engine.BULLET_SECTIONS:
                left[b["group"]] = [r["id"] for r in b["lines"] if r["id"] in on or r["id"] in lines and r["id"] not in gone]
        project = {l.group for l in lines.values() if l.section == "Projects"}
        cuts = [(len(refs), g in project, n, g) for n, (g, refs) in enumerate(left.items()) if len(refs) > 1 and not on.get(refs[-1], {}).get("mine")]
        if not cuts:
            break
        group = max(cuts)[-1]  # projects before jobs, older before newer
        ref = left[group][-1]
        draft["order"] = {**(draft.get("order") or {}), group: left[group]}  # lines are only taken out where there's an order
        accepted = [i for i in accepted if i != on.get(ref, {}).get("id")]
        if ref in lines:
            cut = make_change(f"t{ref}", "remove", lines[ref], "", {"reason": "Left out so the resume fits the page."}, job, evidence_for(job), light=False)
            draft["changes"] = [c for c in draft["changes"] if c["line"] != ref] + [cut]
            accepted.append(cut["id"])
    add_line_counts(tex, [c for c in draft["changes"] if "extra_lines" not in c])
    return accepted


def worth(job):
    """For comparing two states of a resume: it has to read back and fit first, then the score decides."""
    s = job.get("score_after") or job.get("score_before")
    if not current(s):
        return False, False, -1, 0, 0
    left = sum(t["points"] for t in s["todo"] if t["who"] == "fix")  # small fixes can disappear in a rounded score
    return all(c["ok"] for c in job["ats"]["checks"]), job["build"]["pages"] <= job["build"]["max_pages"], s["total"], s.get("raw", s["total"]), -left


def spills(job, accepted):
    """{line text: what to do} for lines that only just run onto another printed line. Tightening them frees a whole line each."""
    tex = engine.render(job["base_tex"], job["draft"], accepted)
    size = [(engine.plain(l.raw), m) for l, m in measured(tex) if l.section != "Education"]
    wide = sum(len(t) + m["room"] for t, m in size) // max(sum(m["lines"] for _, m in size), 1)
    return {t: [f"It runs {wide - m['room']} characters onto another line. Cut at least {wide - m['room'] + 5}, keeping its best facts, so it prints on {m['lines'] - 1}."]
            for t, m in size if m["lines"] > 1 and wide - m["room"] <= wide / 3}


def improve(job, wrong=None):
    """One round on the lines that still cost points, or on `wrong`: {line text: [what to fix]}. 
    Returns {id of a new wording: the change it replaced, or None for the original line}, empty if nothing usable came back."""
    todo, draft, tex = [] if wrong else job["score_after"]["todo"], job["draft"], job["base_tex"]
    changes, lines = {c["id"]: c for c in draft["changes"]}, {l.id: l for l in engine.parse(tex)}
    on = {c["line"] or c["id"]: c for c in draft["changes"] if c["id"] in job["accepted"]}
    wrong = dict(wrong or {})
    for t in todo:
        if t["kind"] == "line":
            wrong.setdefault(t["text"], []).append(t["why"])
    rows = [(i, s, g, on[i]["new"] if i in on else lines[i].raw, t) for i, s, g, t in engine.final_lines(tex, draft, job["accepted"])
            if s != "Education" and not on.get(i, {}).get("mine")]  # the user's own wording is theirs
    missing = [t["text"] for t in todo if t["kind"] == "ask" and t["who"] == "fix"]
    if not missing and not any(t in wrong for *_, t in rows):
        return {}
    own = own_words(job)
    for i, s, g, raw, t in rows:
        if i in on and (odd := engine.stilted(t, on[i]["old_text"], own)):
            wrong[t] = wrong.get(t, []) + odd
    size = engine.measure(tex, [(s, raw) for _, s, _, raw, _ in rows])
    told = ai.polish(brief(job), [{"id": i, "section": s, "about": g, "latex": raw, "room": m["room"], "fix": wrong.get(t, [])}
                                  for (i, s, g, raw, t), m in zip(rows, size)], missing, resumes_for_claude(job), facts() + job.get("answers", []))
    evidence, new = evidence_for(job), {}
    for b in told:
        i, old = b["line"], next((r for r in rows if r[0] == b["line"]), None)
        if not old or i in new or not b["new"].strip():
            continue
        line = lines.get(i) or Line("", old[1], old[2], old[2], "")
        given = {k["term"].lower() for k in b["keywords"]}  # evidence for words the line already had still holds
        b = {**b, "keywords": b["keywords"] + [k for k in on.get(i, {}).get("keywords", []) if k["term"].lower() not in given]}
        new[i] = make_change(f"p{secrets.token_hex(3)}", "edit" if i in lines else "add", line, b["new"], b, job, evidence, light=False)
    add_line_counts(tex, list(new.values()))
    good = {c["id"] for c in defended(job, list(new.values()))}
    new = {i: c for i, c in new.items() if c["id"] in good and c["extra_lines"] <= max(0, on.get(i, {}).get("extra_lines", 0))}
    if not new:
        return {}
    # Each takes the place of whatever was suggested for that line before.
    draft["changes"] = [c for c in draft["changes"] if (c["line"] or c["id"]) not in new] + list(new.values())
    for i, c in new.items():
        if c["kind"] == "add":
            place(draft, tex, c["group"], c["id"], i)
    gone = set(changes) - {c["id"] for c in draft["changes"]}
    make_version(job, [i for i in job["accepted"] if i not in gone] + [c["id"] for c in new.values()])
    return {c["id"]: on.get(i) for i, c in new.items()}


def settle(job, was):
    """Line by line, a rewrite has to earn its place. If the score is no better for it, the wording it replaced goes back, so the resume
    stays as close to the person's own words as it can. was: {id of a rewrite: the change it replaced, or None for the original line}.
    Every wording here has been judged already, so this asks Claude nothing. Returns whether anything went back."""
    tex, own, built = job["base_tex"], own_words(job), engine.build(engine.render(job["base_tex"], job["draft"], job["accepted"]))

    def value(draft, accepted):
        done = engine.render(tex, draft, accepted)
        have, shows = read(DATA / "judged.json")["lines"], job["shows"]
        odd = sum(len(engine.stilted(c["new_text"], c["old_text"], own)) for c in draft["changes"] if c["id"] in accepted and c["new"] and not c.get("mine"))
        return engine.score(done, have, shows, built, job, evidence)["raw"] - odd / 2
    evidence, draft, accepted, back, limit = evidence_for(job), job["draft"], job["accepted"], [], max(built["pages"], most(tex))
    try:
        best = value(draft, accepted)
    except KeyError:  # it couldn't be scored
        return False
    for c in [c for c in draft["changes"] if c["id"] in was and c["id"] in accepted]:
        old = was[c["id"]]
        if c["kind"] == "add" and not old:  # there's nothing to go back to
            continue
        order = {g: [old["id"] if old and r == c["id"] else r for r in refs] for g, refs in (draft.get("order") or {}).items()}
        trial = {**draft, "changes": [x for x in draft["changes"] if x is not c] + ([old] if old else []), **({"order": order} if order else {})}
        on = [i for i in accepted if i != c["id"]] + ([old["id"]] if old else [])
        try:
            got = value(trial, on)
        except (KeyError, ResumeError):  # a wording nobody has judged
            continue
        longer = (old or {}).get("extra_lines", 0) > c["extra_lines"]
        if got >= best - .02 and not (longer and engine.build(engine.render(tex, trial, on))["pages"] > limit):
            best, draft, accepted = got, trial, on
            back.append(c["id"])
    if not back or engine.build(engine.render(tex, draft, accepted))["pages"] > limit:
        return False
    job.update(draft=draft, accepted=accepted)
    return True


def drop_try(job, before):
    """Forget a version that turned out worse, unless it was there already or has been marked final meanwhile."""
    if job.get("version") and job["version"] not in before and job["version"] != final(job["id"]):
        shutil.rmtree(folder(job["id"]) / "versions" / str(job["version"]))


@app.post("/api/jobs/<job_id>/finish")
@busy("Reading the job and everything you've written.")
def finish(job_id):
    """Rebuild around the answers, then fix what's still weak: three rounds at most, each kept only if it makes the resume better."""
    job = load(job_id)
    if not job.get("draft"):
        raise ResumeError("Tailor this job first.")
    taken, picked = lambda: {v["n"] for v in versions(job_id)}, request.json.get("picked")
    small = small_edits(job, picked)
    set_aside(job, "recut", picked)
    if not current(job.get("score_after") or job.get("score_before")):  # scored on an older scale, so it couldn't be compared
        step(job, "Scoring the resume as it is now.")
        tailored = job["build"]["tailored"]
        tex = engine.render(job["base_tex"], job["draft"], job["accepted"]) if tailored else job["base_tex"]
        try:
            job["score_after" if tailored else "score_before"] = rate(job, tex, engine.build(tex))
        except ai.AIError:
            pass
    start, had = copy.deepcopy(job), taken()
    job["base_tex"] = engine.tidy(job["base_tex"])
    rebuild(job, request.json.get("answers", []), small)
    if current(start.get("score_before")):  # compare with the resume as it was, not as it's laid out now
        job["score_before"] = start["score_before"]
    step(job, "Fitting it to the page.")
    accepted = fitted(job, [c["id"] for c in defended(job, job["draft"]["changes"])])
    was = {c["id"]: small.get(c["line"]) for c in job["draft"]["changes"] if c["kind"] == "edit" and not c.get("mine") and not c.get("small")}
    if engine.build(engine.render(job["base_tex"], job["draft"], accepted))["pages"] > most(job["base_tex"]):
        job["accepted"], long = accepted, spills(job, accepted)
        try:
            if long and (shorter := improve(job, long)):
                was = {**was, **{i: was.get((old or {}).get("id"), old) for i, old in shorter.items()}}
                accepted = job["accepted"]
        except (ai.AIError, ResumeError):  # cutting whole lines still works
            pass
        drop_try(job, had)
        accepted = trimmed(job, accepted)

    def keep_best(job, was):
        step(job, "Putting your own wording back wherever a rewrite didn't help.")
        if job["score_after"] and settle(job, was):
            drop_try(job, had)
            make_version(job, job["accepted"])
    step(job, "Scoring the new version.")
    make_version(job, accepted)
    keep_best(job, was)
    # Without a score there's nothing to compare, so the new version stays and says why it has none. A tie goes to the one with the new answers.
    if job["score_after"] and not start["build"].get("stale") and worth(job) < worth(start):
        drop_try(job, had)
        job = {**start, "mode": "recut", "answers": job["answers"], "shows": job["shows"]}
    if not job["build"]["tailored"]:  # the unchanged resume was the best so far, and still needs a version of its own
        make_version(job, [])
    rounds = 1
    # Missing results are tried too: an answer or another resume may have what a line lacks.
    while rounds < 3 and job["score_after"] and any(t["who"] == "fix" or t["kind"] == "line" for t in job["score_after"]["todo"]):
        step(job, f"Fixing the lines that still cost points, round {rounds} of 2.")
        trial, had = copy.deepcopy(job), taken()
        try:
            was = improve(trial)
            if not was:
                break
        except (ai.AIError, ResumeError) as e:  # what's finished so far is still good
            job["score_error"] = f"Selvedge stopped early, so this may not be its best. {e}"
            break
        rounds += 1
        keep_best(trial, was)
        if not trial["score_after"] or worth(trial) <= worth(job):
            drop_try(trial, had)
            job["shows"] = trial["shows"]
            break
        job = trial
    use_files(job_id, job["version"])
    save(job)
    return view(job)


@app.post("/api/resumes/<name>/review")
def review_resume(name):
    """Score a base resume by itself, without a job."""
    tex = engine.bases().get(name) or abort(404)
    built = engine.build(tex)
    return jsonify(score=rate({}, tex, built), checks=engine.ats_checks(tex, built))


@app.post("/api/resumes/<name>/finish")
def general_resume(name):
    """A place to finish a base resume that isn't for one job. From here on it works like any other."""
    tex = engine.bases().get(name) or abort(404)
    job = {"id": secrets.token_hex(6), "created": datetime.now().isoformat(timespec="seconds"), "url": "", "company": name, "role": "General resume",
           "level": "", "jd": "No particular job. Make this the strongest general resume for the roles this background points to.", "general": True,
           "summary": "", "duties": [], "filters": [], "dropped": 0, "requirements": [], "keywords": [], "base": name, "base_tex": tex, "base_reason": "",
           "fit": {"level_matches": True, "function_matches": True, "light_edits_enough": True, "note": ""}}
    (DATA / "jobs" / job["id"]).mkdir(parents=True)
    start_draft(job, "hem", {"changes": []})
    return jsonify(id=job["id"])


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
    known = groups()
    found = [f for f in found if engine.quoted_in(f["quote"], source)]
    with LOCK:
        kept = profile()
        have = {f["text"].lower() for f in kept}
        new = [{"id": secrets.token_hex(6), "text": f["text"], "about": f["about"] if f["about"] in known else "",
                "quote": f["quote"], "chat": title, "chat_id": chat_id, "approved": False}
               for f in found if f["text"].lower() not in have]
        write(DATA / "profile.json", kept + new)
    return len(new)


@app.post("/api/profile")
def save_profile():
    """Save edits, approvals, deletions and facts the user typed in. Facts the page didn't mention are kept."""
    known, given, out = groups(), request.json.get("facts"), []
    if not isinstance(given, list) or not all(isinstance(f, dict) for f in given):
        abort(400)
    sent = {f.get("id") for f in given} | set(request.json.get("deleted", []))
    with LOCK:
        before = {f["id"]: f for f in profile()}
        for f in given:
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
    return jsonify(resumes=resume_list())


def resume_list():
    samples = {p.read_bytes() for p in (ROOT / "Sample Resumes").glob("*.tex")}
    return [{"name": p.stem.rsplit("_", 1)[-1], "person": engine.person(p.read_text()), "sample": p.read_bytes() in samples}
            for p in sorted(engine.BASE_DIR.glob("*.tex"))]


@app.post("/api/resumes/read")
def read_resume():
    """Move an uploaded resume into Selvedge's layout and show what changed. Nothing is saved among the resumes yet."""
    name = str(request.args.get("name", ""))
    source = importer.read(name, request.stream.read(importer.LIMIT + 1))
    tex = importer.make(ai.sort_resume(source))
    lost, new = importer.compare(source, tex, name.rsplit(".", 1)[-1].lower())
    if not any(l.section in engine.BULLET_SECTIONS for l in engine.parse(tex)):
        raise ResumeError("No bullet points were found under a job or project, so there would be nothing to tailor.")
    return preview(tex, lost, new)


def preview(tex, lost=(), new=()):
    """Build a resume the user hasn't said yes to yet. keep_resume() is what saves it."""
    (DATA / "import").mkdir(parents=True, exist_ok=True)
    built = engine.build(tex, DATA / "import")
    return jsonify(lost=lost, new=new, pages=built["pages"], person=engine.person(tex), id=str((DATA / "import/resume.pdf").stat().st_mtime_ns))


def stamp(tex):
    """Changes when the resume does, so edits can't land on a different text."""
    return hashlib.sha256(tex.encode()).hexdigest()


@app.get("/api/resumes/<name>/lines")
def resume_lines(name):
    """A base resume's lines, to edit by hand. Titles, employers and dates only change with a new file."""
    tex = engine.bases().get(name) or abort(404)
    typed = {l.id: engine.to_text(l.raw) for l in engine.parse(tex)}
    return jsonify(stamp=stamp(tex), groups=[{"group": b["group"], "section": b["section"], "more": b["section"] != "Summary" and in_one_place(tex, b["group"]),
                                              "lines": [{"id": l["id"], "text": typed[l["id"]]} for l in b["lines"]]} for b in engine.layout(tex, {"changes": []})])


@app.post("/api/resumes/<name>/lines")
def edit_resume(name):
    """{"stamp", "lines": {id: text, empty to remove it}, "add": {group: one new line per row}}. Shows the result; nothing is saved yet."""
    tex, sent = engine.bases().get(name) or abort(404), request.json
    if sent.get("stamp") != stamp(tex):
        raise ResumeError("This resume has changed since you opened it. Close it and open it again.")
    draft, lines = {"changes": []}, engine.parse(tex)

    def change(kind, line, text=""):
        cid = f"m{len(draft['changes'])}"
        draft["changes"].append({"id": cid, "kind": kind, "line": line.id, "group": line.group, "new": engine.to_tex(text) if text else ""})
        return cid
    for line in lines:
        text = " ".join(str(sent.get("lines", {}).get(line.id, engine.to_text(line.raw))).split())
        if text == " ".join(engine.to_text(line.raw).split()):
            continue
        if not text and (line.section == "Summary" or not in_one_place(tex, line.group)):
            raise ResumeError(f"The line under \"{line.group}\" can't be removed, but you can rewrite it.")
        change("edit" if text else "remove", line, text)
        if not text:
            place(draft, tex, line.group)
    for group, text in sent.get("add", {}).items():
        line = next((l for l in lines if l.group == group and l.section != "Summary"), None)
        for row in filter(str.strip, str(text).split("\n")):
            if not line or not in_one_place(tex, group):
                abort(400)
            place(draft, tex, group, change("add", line, row))
    if not draft["changes"]:
        raise ResumeError("Nothing has changed yet.")
    return preview(engine.render(tex, draft, [c["id"] for c in draft["changes"]]))


@app.get("/api/resumes/<name>/resume.pdf")
def base_pdf(name):
    """A base resume as it is, to attach to a form without tailoring."""
    tex = engine.bases().get(name) or abort(404)
    who = "_".join(re.findall(r"\w+", engine.person(tex)))
    return send_file(io.BytesIO(engine._built(tex)[1]), mimetype="application/pdf", download_name=f"{who}_Resume.pdf", as_attachment=True)


@app.get("/api/resumes/read.pdf")
def read_resume_pdf():
    path = DATA / "import/resume.pdf"
    return send_file(path, max_age=0) if path.exists() else abort(404)


@app.post("/api/resumes")
def keep_resume():
    """Add the resume that was just read to the base resumes under a new name, or put it in place of the one called `replace`."""
    made, replace = DATA / "import", request.json.get("replace")
    with LOCK:
        if not (made / "resume.pdf").exists() or str((made / "resume.pdf").stat().st_mtime_ns) != request.json.get("id"):
            raise ResumeError("Another resume was read since. Choose the file again.")
        tex = (made / "resume.tex").read_text()
        engine.BASE_DIR.mkdir(exist_ok=True)
        samples = {p.read_bytes() for p in (ROOT / "Sample Resumes").glob("*.tex")}
        taken = [p.stem.rsplit("_", 1)[-1] for p in engine.BASE_DIR.glob("*.tex") if p.read_bytes() not in samples]
        old = next((p for p in sorted(engine.BASE_DIR.glob("*.tex")) if p.stem.rsplit("_", 1)[-1] == replace), None) if replace else None
        if replace and not old:
            raise ResumeError(f"There's no resume called {replace} any more.")
        name = replace or importer.label(str(request.json.get("name", "")), taken)
        person = re.sub(r"[^A-Za-z0-9]+", "_", engine.person(tex).title()).strip("_") or "My"
        new_person = not old or engine.person(tex) != engine.person(old.read_text())
        path = engine.BASE_DIR / f"{person}_Resume_{name}.tex" if new_person else old  # downloads are named after the file
        if path.exists() and path != old:
            raise ResumeError(f"{path.name} already exists. Choose another name.")
        if old:  # the old one is moved aside, never lost
            (DATA / "replaced").mkdir(exist_ok=True)
            old.rename(DATA / "replaced" / f"{old.stem} {datetime.now():%Y-%m-%d %H.%M.%S.%f}.tex")
        path.write_text(tex)
        if new_person:
            backup.clear_samples(engine.BASE_DIR, ROOT / "Sample Resumes", {path.name})
        shutil.rmtree(made)
    return resumes()


def start_again():
    if os.name == "nt":
        os._exit(windows.AGAIN)
    os.set_inheritable(int(os.environ["WERKZEUG_SERVER_FD"]), False)  # the web server's socket, which would keep the address in use
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


@app.post("/api/restart")
def restart():
    """Start again with the code as it is now, in the same process, so a terminal window running it keeps working."""
    if RUNNING - {request.environ["selvedge.ticket"]}:
        raise ResumeError("Selvedge is still working on something. Wait for it to finish, then restart.")
    try:  # code that can't start would leave nothing running
        subprocess.run([sys.executable, "-B", "-c", "import app"], cwd=ROOT, check=True, capture_output=True, timeout=60)
    except subprocess.SubprocessError as e:
        print((getattr(e, "stderr", None) or b"").decode(errors="replace"))
        raise ResumeError("The updated code doesn't start, so this copy was left running. The window it runs in, or its log, shows why.")
    threading.Timer(0.5, start_again).start()  # after this answer is sent
    return jsonify(started=STARTED)


@app.post("/api/restore")
def restore_backup():
    with tempfile.TemporaryFile() as sent, LOCK:
        shutil.copyfileobj(request.stream, sent)
        done = backup.restore(sent, DATA, engine.BASE_DIR, ROOT / "Sample Resumes")
    adopt()
    return jsonify(done)


if __name__ == "__main__":
    if os.name == "nt" and windows.answers(PORT):
        sys.exit(f"Selvedge is running already: http://127.0.0.1:{PORT}")
    adopt()  # versions before this one could keep an application in both places
    for run in read(DATA / "waiting.json", []):
        line_up(run)
    if (DATA / "agent.json").exists():  # nothing goes on by itself after a restart
        with_agent(lambda q: q.update(running=False), yours=True)
    app.run(host="127.0.0.1", port=PORT, threaded=True)
