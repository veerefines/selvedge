"""The agent's queue: jobs you've added, one at a time. The page adds and starts, the extension's panel does the work in the job's own tab and says how it went.
A job is waiting, doing, ready (filled in, waiting for your Submit), needs (something only you can do), sending, check (Submit was pressed, but the page didn't say it went through) or sent."""
import secrets
import time

import tracker

EMPTY = {"mode": "supervised", "base": "", "tailor": False, "running": False, "jobs": [], "checked": []}
OPENING, QUIET = 90, 150  # seconds without a word from a tab before it's given up on: one that never answered, and one that stopped
# What a tab may say, by where its job stands. Once Submit has been pressed there's no way back to filling in, so nothing is sent twice.
NEXT = {"waiting": {"sent"}, "doing": {"doing", "ready", "needs", "sending", "sent", "check", "waiting"}, "ready": {"doing", "ready", "needs", "sent", "check"}, "needs": {"doing", "needs", "ready", "sent", "check"},
        "sending": {"sending", "sent", "check", "needs"}, "check": {"check", "sent"}, "sent": {"sent"}}


def same(a, b):
    """Whether two jobs are one, by any of their links."""
    links = lambda j: {tracker.clean(u) for u in (j.get("url"), j.get("page")) if u}
    return bool(links(a) & links(b))


def put(job, state, why="", now=None):
    now = now or time.time()
    if state != job["state"]:
        job.update(state=state, at=now)
    job.update(why=why, heard=now)


def tidy(q, sent, now=None):
    """Bring the queue up to date: applied to elsewhere, or a tab that's gone quiet. sent: links applied to."""
    now, sent = now or time.time(), {tracker.clean(u) for u in sent}
    for j in q["jobs"]:
        if j["state"] != "sent" and any(tracker.clean(u) in sent for u in (j["url"], j.get("page")) if u):
            put(j, "sent", now=now)
        elif j["state"] in ("doing", "sending") and now - j["heard"] > (QUIET if j.get("spoke") else OPENING):
            put(j, *(("check", "Its tab stopped answering right after Submit was pressed. Look whether it went through before you try again.") if j["state"] == "sending"
                     else ("needs", "Its tab was closed or stopped answering.") if j.get("spoke") else ("needs", "Selvedge's panel didn't open there. The job may have closed, or the page doesn't allow it.")), now=now)
    if q["running"] and not any(j["state"] in ("waiting", "doing", "sending") or held(q, j) for j in q["jobs"]):
        q["running"] = False
    return q


def held(q, job):
    """Whether the next one waits for this one. Supervised, you're working through them together."""
    return q["mode"] == "supervised" and job["state"] in ("ready", "needs", "check") and not job.get("aside")


def turn(q):
    """The waiting jobs, in order, if it's time for the next."""
    if not q["running"] or any(j["state"] in ("doing", "sending") or held(q, j) for j in q["jobs"]):
        return []
    return [j for j in q["jobs"] if j["state"] == "waiting"]


def claim(job, now=None):
    """Hand a job to one tab. Its ticket is new each time, so a tab from an earlier try can't speak for it."""
    job.update(ticket=secrets.token_hex(8), spoke=False, aside=False)
    put(job, "doing", now=now)
    return job


def hear(q, ticket, state, why="", now=None):
    """What a tab says about its job. Returns the job, changed only if that's allowed from where it stands. None if the ticket is old."""
    job = next((j for j in q["jobs"] if j.get("ticket") == ticket), None)
    if not job or state not in NEXT.get(job["state"], ()):
        return job
    if state == "sending" and not (q["running"] and q["mode"] == "automated" and job["state"] == "doing"):
        return job  # paused, or you've taken over
    if state == "doing" and job["state"] != "doing" and (q["mode"] != "supervised" or any(j["state"] in ("doing", "sending") for j in q["jobs"])):
        return job
    job["spoke"] = state != "waiting"
    if state == "sending":
        job["tried"] = True  # from here on it may have gone out, whatever the page says next
    put(job, state, why[:400], now)
    return job
