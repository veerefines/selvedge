"""Saves everything that exists only on this computer to one zip, and brings it back. No AI."""
import json
import re
import tempfile
import zipfile
from pathlib import Path

from engine import ResumeError, patient

NOTE = "selvedge-backup.json"  # marks a zip as ours: {"version", "made"}
JOB = re.compile(r"jobs/([0-9a-f]{12})/((?:job|final|applied|kit|prep)\.json|(?:resume|letter)\.(?:tex|pdf)|versions/\d{1,6}/(?:version\.json|resume\.(?:tex|pdf)))")
TOP = ("profile.json", "about.json", "chats_read.json", "sheet.json", "followups.json", "role_alerts.json", "applied_roles.json", "role_marks.json", "companies.json", "answers.json")
MERGED = ("applied_roles.json", "role_marks.json", "followups.json")  # by key, so what's missing here can be added
RESUME = re.compile(r"resumes/([^/\\\0:]+\.tex)")  # on Windows, a colon would lead to another place
LIMIT = 1_000_000_000  # bytes, unpacked


def make(out, data, base_dir, made):
    """Write the zip to the open file `out`. Deleted jobs, copies of the sheet and chat exports are left out."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(NOTE, json.dumps({"version": 1, "made": made}))
        for job in sorted((data / "jobs").glob("*")):
            files = {p.relative_to(data).as_posix(): p for p in sorted(job.rglob("*")) if p.is_file()}
            try:
                files = {n: p.read_bytes() for n, p in files.items() if JOB.fullmatch(n)}
            except FileNotFoundError:  # deleted a moment ago
                continue
            if f"jobs/{job.name}/job.json" in files:  # restore refuses a zip holding half a job
                for n, body in files.items():
                    z.writestr(n, body)
        for path, name in [(data / n, n) for n in TOP] + [(p, f"resumes/{p.name}") for p in sorted(base_dir.glob("*.tex"))]:
            if path.exists():
                z.writestr(name, path.read_bytes())


def restore(file, data, base_dir, samples):
    """Add what's missing here and change nothing else. Everything is read and checked before anything is written."""
    try:
        with zipfile.ZipFile(file) as z:
            if sum(i.file_size for i in z.infolist()) > LIMIT:
                raise ResumeError("That backup is too big to be one of Selvedge's.")
            if NOTE not in z.namelist():
                raise ResumeError("That isn't a Selvedge backup.")
            if json.loads(z.read(NOTE))["version"] != 1:
                raise ResumeError("That backup was made by a newer Selvedge. Update this one first.")
            files = {n: z.read(n) for n in z.namelist() if JOB.fullmatch(n) or n in TOP or RESUME.fullmatch(n)}
        parsed = {n: json.loads(b) for n, b in files.items() if n.endswith(".json")}
        ids = sorted({JOB.fullmatch(n)[1] for n in files if JOB.fullmatch(n)})
        if any(parsed[f"jobs/{i}/job.json"]["id"] != i for i in ids):
            raise ValueError
        facts = [f for f in parsed.get("profile.json", []) if {"id", "text", "about", "approved"} <= set(f)]
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, KeyError, TypeError, EOFError, NotImplementedError, RuntimeError):
        raise ResumeError("That backup is damaged, so nothing was restored.")

    data.mkdir(exist_ok=True)
    done = {"jobs": 0, "kept": 0, "facts": 0, "resumes": 0, "different": []}
    with tempfile.TemporaryDirectory(dir=data) as tmp:
        for n, body in files.items():
            (Path(tmp) / n).parent.mkdir(parents=True, exist_ok=True)
            (Path(tmp) / n).write_bytes(body)
        (data / "jobs").mkdir(exist_ok=True)
        for i in ids:
            here, deleted = data / "jobs" / i, data / "deleted" / i
            if here.exists():
                done["kept"] += 1
                continue
            patient(lambda: (deleted if deleted.exists() else Path(tmp) / "jobs" / i).rename(here))  # a job deleted here comes back as it was
            done["jobs"] += 1

    def put(name, value):
        part = data / (name + ".tmp")
        part.write_text(json.dumps(value, ensure_ascii=False, indent=1))
        patient(lambda: part.replace(data / name))

    mine = json.loads((data / "profile.json").read_text()) if (data / "profile.json").exists() else []
    new = [f for f in facts if f["id"] not in {m["id"] for m in mine} and f["text"] not in {m["text"] for m in mine}]
    if new:
        put("profile.json", mine + new)
        done["facts"] = len(new)
    for name in TOP[1:]:
        if name in parsed and not (data / name).exists():
            put(name, parsed[name])
        elif name in MERGED and isinstance(parsed.get(name), dict):
            put(name, {**parsed[name], **json.loads((data / name).read_text())})

    theirs = {RESUME.fullmatch(n)[1]: b for n, b in files.items() if RESUME.fullmatch(n)}
    base_dir.mkdir(exist_ok=True)
    for name, body in theirs.items():
        path, sample = base_dir / name, samples / name
        same = path.exists() and path.read_bytes() == body
        if not path.exists() or not same and sample.exists() and path.read_bytes() == sample.read_bytes():  # an untouched sample isn't yours
            path.write_bytes(body)
            done["resumes"] += 1
        elif not same:
            done["different"].append(name)
    if done["resumes"]:
        clear_samples(base_dir, samples, theirs)
    return done


def clear_samples(base_dir, samples, keep=()):
    """A fresh setup starts with copies of the samples, which would mix an invented person in with yours."""
    for sample in samples.glob("*.tex"):
        copy = base_dir / sample.name
        if sample.name not in keep and copy.exists() and copy.read_bytes() == sample.read_bytes():
            copy.unlink()
