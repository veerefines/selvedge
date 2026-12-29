"""Job postings, and what Claude read from them, in one SQLite file, so a posting is downloaded once and Claude is asked about it once.
It only saves work: anything lost from it is fetched again, so a file that can't be used is never a reason to stop."""
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import tracker

FILE = Path(__file__).resolve().parent / "data" / "postings.db"  # None: nothing is kept, as in most tests
KEEP = timedelta(days=90)
TABLES = """
create table if not exists listings (url text primary key, page text, post text, added text not null, checked text not null,
    seen text not null default '', changed text not null default '', closed text not null default '');
create table if not exists answers (key text primary key, value text not null, used text not null);
"""


def _now():
    return datetime.now().isoformat(timespec="microseconds")


def _do(sql, *args, again=True):
    """The rows, or [] if the file can't be used just now."""
    if not FILE:
        return []
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(FILE, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.executescript(TABLES)
            return db.execute(sql, args).fetchall()
    except (sqlite3.OperationalError, OSError) as e:  # busy, or a full disk
        print(f"Postings weren't saved or read: {e}", file=sys.stderr)
    except sqlite3.DatabaseError as e:  # damaged, so it starts over
        print(f"The saved postings were damaged and are being fetched again: {e}", file=sys.stderr)
        if again:
            try:
                FILE.unlink(missing_ok=True)
            except OSError:
                return []
            return _do(sql, *args, again=False)
    return []


def get(url):
    """{"page", "post", "checked", "seen", "changed", "closed"} or None. page: as postings.page() gave it. post: the posting alone, once it's known."""
    row = next(iter(_do("select * from listings where url = ?", tracker.clean(url))), None)
    return row and {**row, "page": json.loads(row["page"] or "null"), "post": json.loads(row["post"] or "null")}


def put(url, page, post=None, changed=False):
    """Keep a page that was just read. One that couldn't be is noted too, so it isn't tried over and over, but never replaces one that could."""
    readable = bool(page.get("exact")) or len(page.get("text", "")) >= 300
    post = post or page.get("exact")
    _do("""insert into listings (url, page, post, added, checked, changed) values (?1, ?2, ?3, ?4, ?4, ?5)
           on conflict (url) do update set checked = ?4, closed = iif(?2 is null, closed, ''), page = coalesce(?2, page),
               post = iif(?5 = '', coalesce(?3, post), ?3), changed = iif(?5 = '', changed, ?5)""",
        tracker.clean(url), json.dumps(page) if readable else None, json.dumps(post) if post and readable else None, _now(), _now() if changed else "")


def mark(url, what):
    """what: seen, checked or closed, as of now."""
    assert what in ("seen", "checked", "closed")
    _do(f"update listings set {what} = ?2, checked = iif('{what}' = 'seen', checked, ?2) where url = ?1", tracker.clean(url), _now())


def had():
    """Every link that's been read or tried."""
    return {r["url"] for r in _do("select url from listings")}


def answer(asked):
    """What Claude said the last time it was asked exactly this, or None. A reworded question is a new one."""
    key = hashlib.sha256(asked.encode()).hexdigest()
    row = next(iter(_do("update answers set used = ?2 where key = ?1 returning value", key, _now())), None)
    return row and json.loads(row["value"])


def remember(asked, value):
    _do("insert or replace into answers values (?, ?, ?)", hashlib.sha256(asked.encode()).hexdigest(), json.dumps(value), _now())


def prune(keep=()):
    """Forget what hasn't been used in a long while. keep: links that are saved, tailored for or applied to."""
    old, keep = (datetime.now() - KEEP).isoformat(timespec="seconds"), {tracker.clean(u) for u in keep if u}
    for r in _do("select url from listings where max(added, seen) < ?", old):
        if r["url"] not in keep:
            _do("delete from listings where url = ?", r["url"])
    _do("delete from answers where used < ?", old)
