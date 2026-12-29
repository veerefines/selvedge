"""Resume engine: parse the LaTeX bases, check proposed edits, build PDFs, score. No AI in here."""
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from calendar import month_name
from collections import Counter
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

import pypdf

ROOT = Path(__file__).parent
BASE_DIR = ROOT / "BASE Resumes"
LOCAL_TEX = next(ROOT.glob(".texlive/bin/*/pdflatex" + ".exe" * (os.name == "nt")), None)  # from setup.sh or setup.ps1

BULLET_SECTIONS = ("Experience", "Projects")  # evidence is tied to the role or project here
MIN_SIMILARITY = 0.65  # Hem may change roughly a third of a line's words
ALLOWED_COMMANDS = {"tech", "metric", "textbf", "%", "&", "$", "#", "_"}
TITLES = re.compile(
    r"\b(intern|consultant|analyst|engineer|developer|scientist|architect|manager|director|chairperson"
    r"|senior|principal|staff|founder|bachelor|master|phd|mba)s?\b", re.I)
MONTHS = re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|Present)\b")
NUMBER = re.compile(r"[A-Za-z]*\d+(?:[.,]\d+)*[A-Za-z]*")


def patient(do):
    """Runs do(). On Windows a file can't be moved, replaced or opened while something else is busy with it, so there it's tried again for a moment."""
    for wait in (0.01, 0.03, 0.1, 0.3, 1, 0):
        try:
            return do()
        except PermissionError:
            if os.name != "nt" or not wait:
                raise
            time.sleep(wait)


class ResumeError(Exception):
    """A problem worth showing to the user as it is."""


@dataclass(frozen=True)
class Line:
    id: str       # "L104": line number in the base file
    section: str  # "Summary", "Education", "Experience", ...
    group: str    # the bullet list it sits in: role title, project name or section name
    scope: str    # what its evidence must be about: role, project or achievement label
    raw: str      # LaTeX, without "\item "


# ---------- text helpers ----------

SPELLED = [(r"\textbackslash{}", "\\"), (r"\textasciitilde{}", "~"), (r"\textasciicircum{}", "^"), (r"\textless{}", "<"),
           (r"\textgreater{}", ">"), (r"\textsterling{}", "£"), (r"\{", "{"), (r"\}", "}")]


def plain(tex):
    """LaTeX to the text a reader sees."""
    t = re.sub(r"\\href\{[^{}]*\}", "", tex).replace("$|$", "|")
    t = re.sub(r"\\([%&$#_])", r"\1", t)
    # Characters LaTeX has to spell out wait as private ones, so the clean-up below doesn't take them for markup.
    for i, (code, _) in enumerate(SPELLED):
        t = t.replace(code, chr(0xE000 + i))
    t = re.sub(r"\\[A-Za-z]+\*?", "", t)
    t = re.sub(r"[{}]", "", t)
    for i, (_, char) in enumerate(SPELLED):
        t = t.replace(chr(0xE000 + i), char)
    t = t.replace("---", "—").replace("--", "–").replace("``", '"').replace("''", '"')
    return re.sub(r"\s+", " ", t).strip()


def norm(text):
    """One spelling for dashes, quotes, hyphens and line breaks, so matching is fair."""
    text = text.translate(str.maketrans({"–": "-", "—": "-", "’": "'", "‘": "'", "“": '"', "”": '"'}))
    return re.sub(r"[\s-]+", " ", text).strip()


def has(term, text):
    """Whole-word match. Short terms (Go, R, AI) are case-sensitive."""
    term = norm(term)
    if not term:
        return False
    flags = 0 if len(term) <= 3 else re.I
    if len(term) > 3:
        term = re.sub(r"(?<=[^s])s$", "", term)  # LLMs and LLM are the same keyword
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(term)}(?:s|es)?(?![A-Za-z0-9+#])", norm(text), flags) is not None


# Other spellings of the same skill.
ALIKE = {"Go": ["Golang"], "GCP": ["Google Cloud"], "AWS": ["Amazon Web Services"], "CI/CD": ["continuous integration"], "LLMs": ["large language models"],
         "PostgreSQL": ["Postgres"], "NLP": ["natural language processing"], "Node.js": ["NodeJS"], "Kubernetes": ["K8s"], "React": ["React.js", "ReactJS"],
         "REST": ["RESTful"], "A/B testing": ["A/B tests", "experimentation"]}


def mentions(term, text):
    """has(), also in another spelling. For counting only: an edit still needs evidence for the word it uses."""
    alike = next((g for g in ([k, *v] for k, v in ALIKE.items()) if norm(term).lower() in [norm(w).lower() for w in g]), [])
    return any(has(t, text) for t in [term, *alike])


def bare(text):
    """Letters and digits only. PDFs store some accents apart, and spacing differs between readers."""
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKD", text)).lower()


def quoted_in(quote, text, words=3):
    """A quote counts only if it appears word for word and is long enough to mean something."""
    q = norm(quote).lower()
    return len(q.split()) >= words and re.search(rf"(?<![a-z0-9]){re.escape(q)}(?![a-z0-9])", norm(text).lower()) is not None


def backing(term, quote, evidence):
    """"stated" if the evidence says it, "inferred" if a quote may show it, "" if nothing does.

    Names (Rust, S3, REST) must be stated. Only lowercase ideas such as "distributed systems" can be inferred.
    """
    if has(term, evidence):
        return "stated"
    return "inferred" if not re.search(r"[A-Z0-9]", term) and quoted_in(plain(quote), evidence) else ""


def numbers(text):
    return Counter(NUMBER.findall(norm(text)) + MONTHS.findall(text))


def label(line):
    """The fixed "Languages:" or "Company Awards:" part of a line, if its section uses them."""
    if line.section in BULLET_SECTIONS or line.section == "Summary":
        return ""
    head, colon, _ = plain(line.raw).partition(":")
    return head + colon if colon else ""


# ---------- parsing ----------

def brace_args(text):
    out, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch in "{}" and text[i - 1:i] != "\\":
            if ch == "{":
                depth += 1
                if depth == 1:
                    start = i + 1
            else:
                depth -= 1
                if depth == 0:
                    out.append(text[start:i])
    return out


def bases():
    out = {p.stem.rsplit("_", 1)[-1]: p.read_text() for p in sorted(BASE_DIR.glob("*.tex"))}
    if not out:
        raise ResumeError(f"No .tex files found in {BASE_DIR}")
    return out


def titles(rows):
    """{row number: the name of the job or degree that starts there}. A title used twice gets its employer added, so each
    job keeps its own lines and its own evidence. Only the name used here changes, never the printed title."""
    out, org = {}, ""
    for i, row in enumerate(rows):
        s = row.strip()
        if s.startswith("\\entry{"):
            org, name = plain(brace_args(s)[0]).split(" | ")[0], plain(brace_args(rows[i + 1])[0])
        elif s.startswith("\\role{"):
            name = plain(brace_args(s)[0])
        else:
            continue
        taken, base, n = set(out.values()), name, 2
        if name in taken:
            name = base = f"{name} ({org})"
        while name in taken:
            name, n = f"{base} {n}", n + 1
        out[i] = name
    return out


def parse(tex):
    """Editable and locked lines, in file order. Headings are never returned, so nothing can edit them."""
    rows, out = tex.split("\n"), []
    named = titles(rows)
    section = group = ""
    for i, row in enumerate(rows, 1):
        s = row.strip()
        if s.startswith("\\section{"):
            section = group = plain(brace_args(s)[0])
        elif i - 1 in named:
            group = named[i - 1]
        elif s.startswith("\\project{"):
            group = plain(brace_args(s)[0])
        elif s.startswith("\\item "):
            line = Line(f"L{i}", section, group, group, s[6:])
            if section not in BULLET_SECTIONS:
                line = Line(line.id, section, group, label(line) or group, line.raw)
            out.append(line)
        elif s == "\\end{center}" and not section and not rows[i - 2].strip().startswith("%"):  # an imported resume may have no summary
            out.append(Line(f"L{i - 1}", "Summary", "Summary", "Summary", rows[i - 2].strip()))
    return out


def project_tags(tex):
    """{project name: its technology line}. Locked text, but it counts as evidence."""
    rows = tex.split("\n")
    return {plain(brace_args(r)[0]): plain(brace_args(rows[i + 1])[0])
            for i, r in enumerate(rows) if r.startswith("\\project{")}


def headings(tex):
    """{role, degree or project: the locked text printed around it}."""
    rows, out = tex.split("\n"), {}
    named = titles(rows)
    for i, row in enumerate(rows):
        if row.startswith("\\entry{"):
            (org, org_dates), (title, dates) = (list(map(plain, brace_args(r))) for r in rows[i:i + 2])
            out[named[i]] = {"org": org, "org_dates": org_dates, "dates": dates}
        elif row.startswith("\\role{"):
            title, dates = map(plain, brace_args(row))
            out[named[i]] = {"dates": dates}
        if i in named and named[i] != title:
            out[named[i]]["title"] = title
        if row.startswith("\\project{"):
            out[plain(brace_args(row)[0])] = {"tags": plain(brace_args(rows[i + 1])[0])}
    return out


def proof(tex):
    """[(section, "heading" or "line", text)], top to bottom: everything on a resume that can show something."""
    rows, heads, out, section, org = tex.split("\n"), headings(tex), [], "Summary", ""
    named, lines = titles(rows), {int(l.id[1:]) - 1: l for l in parse(tex)}
    for i, row in enumerate(rows):
        s = row.strip()
        if s.startswith("\\section{"):
            section = plain(brace_args(s)[0])
        name = named.get(i) or (plain(brace_args(s)[0]) if s.startswith("\\project{") else "")
        if name:
            h = heads.get(name, {})
            org = h.get("org", org)
            parts = [h.get("title", name), h["tags"]] if "tags" in h else [h.get("title", name), org, h.get("dates") or h.get("org_dates")]
            out.append((section, "heading", ", ".join(p for p in parts if p)))
        elif i in lines:
            out.append((lines[i].section, "line", plain(lines[i].raw)))
    return out


class Evidence:
    """Everything a resume may claim: all four bases, approved facts, and answers to Recut's questions.

    facts and answers are [{"text": ..., "about": role or project name, or ""}].
    """

    def __init__(self, base_texts, facts=()):
        self.told = [(f["about"], f["text"]) for f in facts]  # said outside the resumes
        self.items = list(self.told)
        for tex in base_texts.values():
            self.items += [(l.scope, plain(l.raw)) for l in parse(tex)]
            self.items += list(project_tags(tex).items())
        self.items = list(dict.fromkeys(self.items))
        self.all = "\n".join(t for _, t in self.items)
        # What was done somewhere, as opposed to only listed as a skill.
        places = {l.group for tex in base_texts.values() for l in parse(tex) if l.section in BULLET_SECTIONS}
        self.done = "\n".join([*(t for about, t in self.items if about in places),
                               *(t for tex in base_texts.values() for _, kind, t in proof(tex) if kind == "heading")])

    def scope(self, section, scope):
        """Bullets may only draw on their own role or project. Summary and skills may draw on everything."""
        if section in ("Summary", "Technical Skills"):
            return self.all
        return "\n".join(t for about, t in self.items if about == scope)


# ---------- checking edits ----------

def clean(new, old):
    """Return (safe LaTeX, problems). Only commands the line already uses, plus bold ones, are allowed."""
    t = " ".join(new.split())
    for a, b in {"–": "--", "—": "--", "’": "'", "‘": "`", "“": "``", "”": "''"}.items():
        t = t.replace(a, b)
    kept = re.findall(r"\\href\{[^{}]*\}|\$\|\$", t)  # leave link targets and $|$ alone while escaping
    t = re.sub(r"\\href\{[^{}]*\}|\$\|\$", "\0", t)
    t = re.sub(r"(?<!\\)([%&$#_])", r"\\\1", t)
    for k in kept:
        t = t.replace("\0", k, 1)

    problems = []
    if re.search(r"[^\x20-\x7e]|[~^]", t):
        problems.append("uses a character this template can't print")
    used = set(re.findall(r"\\([A-Za-z]+|.)", t))
    extra = used - ALLOWED_COMMANDS - set(re.findall(r"\\([A-Za-z]+|.)", old))
    if extra or t.endswith("\\"):
        problems.append("adds LaTeX commands: " + ", ".join(sorted(extra)))
    if re.findall(r"\\href\{[^{}]*\}", t) != re.findall(r"\\href\{[^{}]*\}", old):
        problems.append("changes a link")
    depth = 0
    for ch in t:
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            break
    if depth:
        problems.append("has unbalanced braces")
    if not plain(t):
        problems.append("is empty")
    return t, problems


def unsupported(old, new, keywords, job_terms, evidence):
    """New keywords and names in `new` that `evidence` doesn't back up."""
    backed = [k["term"] for k in keywords if backing(k["term"], k["quote"], evidence)]
    added = [t for t in job_terms if has(t, new) and not has(t, old)]
    # A word that opens a sentence is just capitalised, not a name, unless it has an inner capital or digit.
    names = []
    for m in re.finditer(r"(?<![A-Za-z0-9])[A-Za-z][\w+#./]*", norm(new)):
        word, opens = m[0].rstrip(".,;:/"), re.search(r"(^|[.!?] )$", norm(new)[:m.start()])
        if re.search(r"[A-Z0-9]", word[1:] if opens else word):
            names.append(word)
    added += [w for w in names if not has(w, old)]

    def known(name):
        return has(name, evidence) or any(has(name, b) for b in backed)

    # React/TypeScript is two names, unless the whole is one, as in PL/SQL.
    return sorted({t for t in added if not known(t) and not all(known(part) for part in t.split("/"))})


def check(line, new, keywords, job_terms, evidence, light=True, source=""):
    """Problems that block an edit. light=True is Hem's rule set, False is Recut's, which also needs a source quote."""
    t, problems = clean(new, line.raw)
    old_text, new_text = plain(line.raw), plain(t)
    scope = evidence.scope(line.section, line.scope)
    if line.section == "Education":
        problems.append("changes your education")
    if label(line) and not new_text.startswith(label(line)):
        problems.append(f"changes the label \"{label(line)}\"")

    before, after = numbers(old_text), numbers(new_text)
    titles = [Counter(m.lower() for m in TITLES.findall(x)) for x in (old_text, new_text, scope)]
    if light:
        # A name such as S3 may add a digit; the unsupported() check below covers it.
        added = [n for n in after - before if not n[0].isalpha() or MONTHS.fullmatch(n)]
        if before - after or added:
            problems.append("changes a number or date")
        if titles[0] != titles[1]:
            problems.append("changes a job title or degree")
        words = [re.findall(r"[^\s,;]+", x) for x in (old_text, new_text)]
        if line.section == "Technical Skills":  # reordering a list isn't rewriting it
            words = [sorted(w) for w in words]
        if SequenceMatcher(None, *words).ratio() < MIN_SIMILARITY:
            problems.append("changes too much of the line")
    else:
        known = set(before) | set(numbers(scope))
        made_up = sorted(n for n in after if n not in known)
        if made_up:
            problems.append("uses numbers you haven't given: " + ", ".join(made_up))
        if set(titles[1]) - set(titles[0]) - set(titles[2]):
            problems.append("adds a job title or degree")
        if line.section != "Technical Skills" and not quoted_in(plain(source), scope):
            problems.append("isn't tied to anything you've said about this role or project")
    missing = unsupported(old_text, new_text, keywords, job_terms, scope)
    if missing:
        problems.append("adds something nothing here backs up: " + ", ".join(missing))
    return t, problems


# ---------- applying changes ----------

def render(tex, draft, accepted):
    """Apply the accepted changes to a base.

    draft["changes"]: {"id", "kind": edit|add|remove, "line", "group", "new"}
    draft["order"] (Recut only): {group: [line ids and ids of added changes]}
    draft["projects"] (Recut only): project names in their new order
    """
    rows = tex.split("\n")
    lines = {l.id: l for l in parse(tex)}
    changes = [c for c in draft["changes"] if c["id"] in accepted]
    edits = {c["line"]: c["new"] for c in changes if c["kind"] == "edit"}
    removed = {c["line"] for c in changes if c["kind"] == "remove"}
    added = {c["id"]: c["new"] for c in changes if c["kind"] == "add"}

    for lid, new in edits.items():
        i = int(lid[1:]) - 1
        rows[i] = rows[i].replace(lines[lid].raw, new)

    for group, order in (draft.get("order") or {}).items():
        own = [l.id for l in lines.values() if l.group == group]
        refs = [r for r in order if r in own or r in added]
        refs += [r for r in own if r not in refs]
        items = ["  \\item " + added[r] if r in added else rows[int(r[1:]) - 1] for r in refs if r not in removed]
        if not items:
            raise ResumeError(f"\"{group}\" needs at least one bullet. Keep one of the lines you're removing.")
        for r in own:
            rows[int(r[1:]) - 1] = None
        rows[int(own[0][1:]) - 1] = "\n".join(items)

    if draft.get("projects"):
        starts = [i for i, r in enumerate(rows) if r and r.startswith("\\project{")]
        spans = [(i, next(j for j in range(i, len(rows)) if rows[j] == "\\end{bullets}") + 1) for i in starts]
        chunks = {plain(brace_args(rows[a])[0]): rows[a:b] for a, b in spans}
        names = [n for n in draft["projects"] if n in chunks]
        names += [n for n in chunks if n not in names]
        for (a, b), name in reversed(list(zip(spans, names))):
            rows[a:b] = chunks[name]
    return "\n".join(r for r in rows if r is not None)


# ---------- cover letters and answers ----------

COUNTS = {w: str(n) for n, w in enumerate("two three four five six seven eight nine ten eleven twelve".split(), 2)}
COUNTED = re.compile(rf"\b({'|'.join(COUNTS)})\b(?= (?:\w+ )?(?:years?|months?|weeks?|days?|people|engineers|teams|users|customers|times|hundred|thousand|million)\b)", re.I)
MINE = re.compile(r"\b(I|my|me|mine|myself)\b")
# "I built", "I've led", "I am a", "I know": a claim about the candidate, which needs something behind it.
HISTORY = re.compile(r"\bI(?:'ve| have| had| was| am an?|'m an?|(?: \w+ly)? (?:\w+ed|led|built|wrote|ran|made|taught|won|cut|kept|grew|did|know|use|understand|specialize))\b|\b[Mm]y (?:\w+ ){0,3}(?:experience|background|work|degree|years)\b")
WISH = re.compile(r"\bI(?:'d| would| want| hope| look)\b")


def sentences(text):
    return [" ".join(s.split()) for row in text.split("\n") for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\"“'])", row.strip()) if s.strip()]


def material(evidence, base_texts):
    """What a letter may draw on: "items" are [(role, project or label, text)], "heads" the locked titles, employers and dates."""
    heads = [(t, " ".join([t, *(v for k, v in h.items() if k != "tags")])) for tex in base_texts.values() for t, h in headings(tex).items()]
    return {"items": evidence.items, "heads": list(dict.fromkeys(heads))}


def trace(text, sources, own, job, claims):
    """Where one sentence comes from, and what about it nothing backs up.

    sources: quotes given for the sentence, or None if the user wrote it. own: from material(). job: {"company", "role",
    "jd", "terms"}. claims: the saved company research. Returns (origins, problems).
    """
    origins, scopes = [], []
    for quote in map(plain, sources or []):
        mine = [(about, t) for about, t in own["items"] + own["heads"] if quoted_in(quote, t)]
        claim = next((c for c in claims if quoted_in(quote, c["text"]) or quoted_in(quote, c["quote"])), None)
        if mine:
            scopes += [about for about, _ in mine]
            origins.append({"from": "you", "about": mine[0][0], "quote": quote})
        elif claim:
            origins.append({"from": "company", "url": claim["url"], "quote": quote})
        elif quoted_in(quote, job["jd"]):
            origins.append({"from": "job", "quote": quote})
    kinds, problems = {o["from"] for o in origins}, []
    said, about_me = norm(text), bool(MINE.search(norm(text)))
    if sources is not None:
        if HISTORY.search(said) and "you" not in kinds:
            problems.append("Nothing you've said was found behind this.")
        elif not origins and not about_me and (has(job["company"], said) or re.search(r"\byours?\b", said, re.I)):
            problems.append("No source was found for this about the company.")

    # A quoted line only vouches for its own role or project, so results can't move from one job to another.
    mine = "\n".join([t for about, t in own["items"] if not scopes or about in scopes] + [t for _, t in own["heads"]])
    named = f"{job['company']} {job['role']} I "
    theirs = "\n".join([job["jd"], *(f"{c['text']} {c['quote']}" for c in claims)])
    allowed = "\n".join([mine, named] + ([] if about_me else [theirs]))
    allowed += " " + " ".join(m for m in month_name[1:] if re.search(rf"\b{m[:3]}\b", allowed))  # Sep backs up September
    amounts = [COUNTS[w.lower()] for w in COUNTED.findall(said)]
    wish = theirs if WISH.search(said) and not HISTORY.search(said) else ""  # "I'd enjoy 12 weeks" claims nothing
    bare = lambda n: re.sub(r"(?<=\d)[A-Za-z]+$", "", n)  # 1.8s backs up "1.8 seconds", and 80M "80 million"
    known = {x for n in numbers(allowed + "\n" + wish) for x in (n, bare(n))} | {COUNTS[w] for w in COUNTS if has(w, allowed)}
    loose = unsupported("", text, [], job["terms"], allowed)
    loose += [n for n in [*numbers(said), *amounts] if n not in known and n not in loose]
    loose = [n for n in dict.fromkeys(loose) if norm(n) not in ("I", "I'm", "I've", "I'd", "I'll")]
    wanted, unknown = [n for n in loose if has(n, theirs)], [n for n in loose if not has(n, theirs)]
    if wanted:
        problems.append(f"{', '.join(wanted)}: the job says this, but what's behind this line doesn't.")
    if unknown:
        problems.append(f"{', '.join(unknown)}: not found in what's behind this line.")
    titles = {m.lower() for m in TITLES.findall(said)} - {m.lower() for m in TITLES.findall(allowed)}
    if about_me and titles:
        problems.append(f"{', '.join(sorted(titles))}: not a title you've given.")
    return origins, problems


def escape(text):
    """Plain text to LaTeX that prints exactly that text. Nothing in it can act as a command."""
    text = unicodedata.normalize("NFC", text)
    marks = {"–": "--", "—": "---", "’": "'", "‘": "`", "“": "``", "”": "''", "…": "...", "£": r"\textsterling{}", "\u00a0": " ", "\t": " ", "‑": "-",
             "\\": r"\textbackslash{}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
             "<": r"\textless{}", ">": r"\textgreater{}", "|": r"\textbar{}", **{c: "\\" + c for c in "%&$#_{}"}}
    text = re.sub(r'(^|[\s(])"', r"\1“", text).replace('"', "”")
    odd = sorted({c for c in text if c not in marks and not " " <= c <= "~" and not "À" <= c <= "ž"})
    if odd:
        raise ResumeError(f"This has characters the template can't print: {' '.join(odd)}. Replace them, then try again.")
    return "".join(marks.get(c, c) for c in text)


def to_text(tex):
    """A resume line as something to type in: **bold**, *italic* and [text](link)."""
    out, i = [], 0
    marks = {"tech": "**", "metric": "**", "textbf": "**", "textit": "*", "emph": "*"}

    def arg(at):  # the text in the braces that open at `at`, and where they end
        depth = 0
        for j in range(at, len(tex)):
            depth += (tex[j] == "{" and tex[j - 1] != "\\") - (tex[j] == "}" and tex[j - 1] != "\\")
            if not depth:
                return tex[at + 1:j], j + 1
        return tex[at + 1:], len(tex)
    while i < len(tex):
        m = re.compile(r"\\([A-Za-z]+)\*?\s*(?=\{(?!\}))").match(tex, i)
        if m and m[1] == "href":
            url, end = arg(m.end())
            inner, i = arg(end) if tex[end:end + 1] == "{" else ("", end)
            out.append(f"[{plain(inner)}]({re.sub(r'\\([%&#_])', r'\1', url)})")
        elif m:
            inner, i = arg(m.end())
            mark, inner = marks.get(m[1], ""), to_text(inner)
            out.append(mark + (inner.replace("**", "") if mark == "**" else inner) + mark if inner.strip() else inner)
        else:
            end = re.compile(r"\\[A-Za-z]+\*?\s*\{(?!\})").search(tex, i + 1)
            end = end.start() if end else len(tex)
            piece = tex[i:end]
            said = plain(piece)
            out.append(" " * piece[:1].isspace() + said + " " * (bool(said) and piece[-1:].isspace()))
            i = end
    return "".join(out).strip()


def to_tex(text):
    """The other way round. Everything else in the text prints as typed, so it can't act as a command."""
    text = " ".join(text.split())
    link = re.compile(r"\[([^\[\]]+)\]\((https?://[\w./?=&%#:+~,@-]+)\)")

    def plainly(t):
        return escape(t).replace(r"\textbar{}", "$|$").replace(r"\textquotedbl{}", "''")

    def styled(t):
        for mark, command in (("***", r"\textbf{\textit{"), ("**", r"\textbf{"), ("*", r"\textit{")):
            parts = re.split((r"(?<!\w)" if mark == "*" else "") + re.escape(mark) + r"(?=\S)(.+?)(?<=\S)" + re.escape(mark), t, maxsplit=1)
            if len(parts) == 3:
                return styled(parts[0]) + command + styled(parts[1]) + "}" * command.count("{") + styled(parts[2])
        return plainly(t)
    # Links are set aside first, so a mark inside an address isn't read as bold.
    links = [r"\href{%s}{\underline{%s}}" % (re.sub(r"([%&#_])", r"\\\1", m[2]), plainly(m[1])) for m in link.finditer(text)]
    for n, part in enumerate(links):
        text = link.sub(f"Ŀ{n}Ŀ", text, count=1)
    out = styled(text)
    for n, part in enumerate(links):
        out = out.replace(f"Ŀ{n}Ŀ", part)
    if not plain(out):
        raise ResumeError("Write something first, or remove the line.")
    return out


def person(tex):
    """The name on a resume."""
    author = re.search(r"pdfauthor=\{([^{}]+)\}", tex)
    return author[1] if author else plain(tex.split("\\begin{center}", 1)[1].split("\\textbf", 1)[-1].split("\\\\")[0]).title()


def letter_tex(tex, greeting, text, day):
    """A cover letter with the resume's own fonts and contact details."""
    preamble, body = tex.split("\\begin{document}", 1)
    head = body.split("\\begin{center}", 1)[1].split("\\end{center}")[0].strip().split("\n")[:-1]  # the last row is the summary
    contact = re.sub(r"\\\\\[[\d.]+pt\]$", "", "\n".join(head).strip())
    name = person(tex)
    parts = [escape(" ".join(p.split())) for p in re.split(r"\n\s*\n", text.strip())]
    return "\n".join([preamble + rf"\hypersetup{{pdftitle={{{name} - Cover Letter}}}}",
                      r"\begin{document}", r"\newgeometry{top=0.8in,bottom=0.8in,left=1in,right=1in}",
                      r"\noindent\makebox[\textwidth][c]{\begin{minipage}{8in}\centering\bodysize", contact, r"\end{minipage}}\par",  # as wide as a resume, so it stays on one line
                      r"\fontsize{10.8pt}{15pt}\selectfont\setlength{\parskip}{9pt}\vspace{8pt}",
                      escape(day) + r"\par", escape(greeting) + r"\par", *(p + r"\par" for p in parts),
                      r"Sincerely,\par", name, r"\end{document}", ""])


def build_letter(tex, text, folder):
    """Build letter.pdf from letter_tex(). It's only kept if it fits a page and every paragraph reads back."""
    with tempfile.TemporaryDirectory() as tmp:
        built = build(tex, Path(tmp))
        if built["pages"] > 1:
            raise ResumeError("The letter runs past one page. Shorten it, then make the PDF again.")
        def bare(t):
            return re.sub(r"[\s\u0300-\u036f-]", "", norm(unicodedata.normalize("NFKD", t)))  # PDFs store some accents apart
        lost = [p for p in re.split(r"\n\s*\n", text.strip()) if bare(p) not in bare(built["text"])]
        if lost:
            raise ResumeError(f"A paragraph doesn't read back correctly from the PDF: “{lost[0][:80]}”. Look for unusual characters.")
        for kind in ("tex", "pdf"):
            shutil.copy(Path(tmp) / f"resume.{kind}", folder / f"letter.{kind}")


# ---------- PDF ----------

def _heard(said):
    """What LaTeX's programs write. On Windows, folder names with accents can come in the system's own alphabet."""
    try:
        return said.decode()
    except UnicodeDecodeError:
        return said.decode("mbcs" if os.name == "nt" else "utf-8", "replace")


@lru_cache
def _tex_folders(exe):
    """LaTeX's own folders, and the settings files it reads from elsewhere."""
    ask = lambda *args: _heard(subprocess.run([str(Path(exe).with_name("kpsewhich" + Path(exe).suffix)), *args], capture_output=True, timeout=60).stdout).strip()
    found = ask("-expand-path", "$TEXMF").split(os.pathsep) + ask("-all", "texmf.cnf").splitlines()
    found = [Path(p).resolve() for p in found if Path(p).is_absolute()]
    return [p for p in found if not Path.home().is_relative_to(p)]


def has_latex():
    return str(LOCAL_TEX or "") or shutil.which("pdflatex") or ""


# What the words of a resume or letter are written with. None of these can open a file, define a command, or put one's name together from pieces.
KNOWN_WORDS = set("""MakeUppercase atsfill atsspace begin bfseries bodysize centering char dimexpr end enspace entry entrygap fontsize hbox hfill hline href hsize
    hskip hspace item itshape kern large linewidth makebox mdseries metric newline noindent par parbox parindent parskip prevgraf project quad raggedright
    relax role rule scshape section selectfont setbox setlength small smallskip svlines tabcolsep tech textasciicircum textasciitilde textbackslash textbar textbf textbullet textemdash
    textendash textgreater textit textless textmd textsc textsterling textup textwidth the typeout underline upshape vbox vskip vspace wd""".split()) | set("#$%&\\_{} \n,;!-/'\"`~")
KNOWN_PLACE = re.compile(r"\\(?:begin|end)\{(?:document|center|bullets|itemize|minipage|tabularx?|flushleft|flushright)\}")
KNOWN_TITLES = re.compile(r"^[ \t]*\\hypersetup\{(?:\s*pdf(?:title|author|subject|keywords)=\{(?:[^{}\\]|\\[&$#_])*\},?)*\s*\}[ \t]*$", re.M)
KNOWN_OLDER = {r"\newcommand{\tech}[1]{\textbf{#1}}": r"\newcommand{\tech}[1]{#1}",  # lines of earlier layouts, and what they are now
               r"\newcommand{\atsfill}{\leaders\hbox{\kern0.1pt{\fontsize{1pt}{1pt}\selectfont\ }\kern0.1pt}\hfill\kern0pt}": r"\newcommand{\atsfill}{{\atsspace\char32}}",
               r"\newcommand{\atsfill}{\leaders\hbox{\atsspace\char32}\hfill\kern0pt}": r"\newcommand{\atsfill}{{\atsspace\char32}}",
               r"\textbf{#1} $|$ \textit{#2}\atsfill & #3 \\": r"\textbf{#1} $|$ {\fontsize{8.8pt}{12pt}\selectfont\textit{#2}}\atsfill & #3 \\"}


def _layout(head):
    """The lines before the resume's words, without comments, titles and sizes, which may differ. LaTeX also ends a line, and so a comment, at a bare \r."""
    head = "\n".join(re.sub(r"(?<!\\)%.*", "", line) for line in re.split(r"[\r\n]", head))
    lines = (" ".join(line.split()) for line in KNOWN_TITLES.sub("", head).split("\n"))
    return [re.sub(r"-?[\d.]+(?=(?:pt|in|em)\b)", "0", KNOWN_OLDER.get(line, line)) for line in lines if line]


def only_known(tex):
    """Refuses a resume that could open other files, before LaTeX sees it. Windows needs this: opening one on another computer there also sends that
    computer a form of your password, so looking at the record afterwards is too late. The layout has to be Selvedge's own, and the rest plain formatting."""
    head, _, body = tex.partition("\\begin{document}")
    ours = {tuple(_layout(p.read_text(encoding="utf-8").partition("\\begin{document}")[0])) for p in (ROOT / "Sample Resumes").glob("*.tex")}
    theirs = _layout(head)
    odd = "" if tuple(theirs) in ours else next((line for line in theirs if not any(line in o for o in ours)), "its layout")
    # Two commands Selvedge adds itself, to measure lines and to set a letter's margins. Something stands in for each, so what's around them can't join up.
    body = re.sub(r"\\newgeometry\{top=[\d.]+in,bottom=[\d.]+in,left=[\d.]+in,right=[\d.]+in\}", r"\\relax ", body.replace(r"\xdef\svlines{\the\prevgraf}", r"\relax "))
    odd = odd or next(("\\" + c for c in re.findall(r"\\([A-Za-z@]+|.)", body, re.S) if c not in KNOWN_WORDS), "")
    if odd or "^^" in tex or len(re.findall(r"\\(?:begin|end)(?![A-Za-z])", body)) != len(KNOWN_PLACE.findall(body)):
        raise ResumeError("This resume uses LaTeX that could read or change other files on your computer, so it wasn't built"
                          + (f": {odd.strip()[:80]}" if odd else ".") + "\nOn Windows, only Selvedge's own layout is allowed. Add the resume again as a PDF under Background to move it there.")


def _latex(tex, folder):
    exe = has_latex()
    if not exe:
        raise ResumeError("LaTeX isn't installed, so PDFs can't be built. Run setup.sh, or setup.cmd on Windows.")
    if os.name == "nt":
        only_known(tex)
    (folder / "resume.tex").write_text(tex)
    try:
        run = subprocess.run([exe, "-recorder", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "resume.tex"],
                             cwd=folder, capture_output=True, text=True, errors="replace", timeout=60,
                             umask=0o222)  # what it writes can't be reopened, so the record below can't be forged
    except subprocess.TimeoutExpired:
        raise ResumeError("LaTeX took longer than a minute and was stopped.")
    # A resume can come from someone else, in a backup, and LaTeX can read any file. Its own setting against that,
    # openin_any, stopped working in 2026, so check the record of what was opened, before anything is shown.
    record = folder / "resume.fls"
    opened = re.findall(r"^(?:INPUT|OUTPUT) (.+)$", _heard(record.read_bytes()).replace("\r", "") if record.exists() else "", re.M)
    fine = [folder.resolve(), *_tex_folders(exe)]
    if any(re.match(r"[\\/]{2}", name) or not any((folder / name).resolve().is_relative_to(d) for d in fine) for name in opened):
        raise ResumeError("This resume tries to read or change other files on your computer, so it wasn't built.")
    if run.returncode or not opened:
        found = re.search(r"^!.*?(?=\n\n|\Z)", run.stdout, re.M | re.S)
        raise ResumeError("LaTeX couldn't build this version:\n" + (found[0] if found else run.stdout[-600:]))
    (folder / "resume.pdf").chmod(0o644)
    return run.stdout


def _look(pages):
    """What the page looks like: {"margin": inches, "type": the usual letter size in points, "full": how much of page one is used, "rows": per page}."""
    sizes, at, rows = Counter(), [], []
    for page in pages:
        spots = []

        def seen(text, cm, tm, font, size):
            if text.strip():
                sizes[round(size * abs(tm[3] * cm[3]), 1)] += len(text.strip())
                spots.append((tm[4] * cm[0] + cm[4], tm[5] * cm[3] + cm[5]))
        text = page.extract_text(visitor_text=seen)
        rows.append(sum(bool(r.strip()) for r in text.split("\n")))
        at.append(spots)
    wide, high = (float(n) for n in (pages[0].mediabox.width, pages[0].mediabox.height))
    spots = [s for page in at for s in page] or [(0, 0)]
    # shortcut: the right edge isn't measured, because a PDF doesn't say how wide its text is. Selvedge's layouts are even on both sides.
    margin = min(min(x for x, _ in spots), min(y for _, y in spots), high - max(y for _, y in spots)) / 72
    first = [y for _, y in at[0]] or [0]
    return {"margin": round(margin, 2), "type": sizes.most_common(1)[0][0] if sizes else 0, "full": round((max(first) - min(first)) / high, 2), "rows": rows}


@lru_cache(maxsize=32)
def _built(tex):
    """(what build() returns, the PDF itself). Finishing a resume asks for the same few versions again and again."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        _latex(tex, tmp)
        reader = pypdf.PdfReader(tmp / "resume.pdf")
        pages, images = [p.extract_text() for p in reader.pages], sum(len(p.images) for p in reader.pages)
        layout = "\n".join(p.extract_text(extraction_mode="layout") for p in reader.pages)  # by position on the page
        look = _look(reader.pages)
        pdf = (tmp / "resume.pdf").read_bytes()
    return {"pages": len(pages), "text": "\n".join(pages), "layout": layout, "images": images, "size": len(pdf), **look}, pdf


def build(tex, folder=None):
    """Build a PDF. Files are only written to `folder` on success, so the last good PDF survives a failure."""
    built, pdf = _built(tex)
    if folder:
        (folder / "resume.tex").write_text(tex)
        (folder / "resume.pdf").write_bytes(pdf)
    return dict(built)


def measure(tex, items):
    """[(section, LaTeX)] -> [{"lines": printed lines, "room": characters left before it wraps again}]."""
    if not items:
        return []
    body = []
    for i, (section, raw) in enumerate(items):
        width = r"\textwidth" if section == "Summary" else r"\dimexpr\textwidth-11pt\relax"
        body.append(rf"\setbox0\hbox{{{raw}}}\typeout{{SV {i} \the\wd0}}"
                    rf"\setbox1\vbox{{\hsize={width}\raggedright\noindent {raw}\par\xdef\svlines{{\the\prevgraf}}}}\typeout{{SV {i} \svlines}}"
                    rf"\typeout{{SV {i} \the\dimexpr{width}}}")
    doc = tex.split("\\begin{document}")[0] + "\\begin{document}\\bodysize\n" + "\n".join(body) + "\nx\\end{document}"
    with tempfile.TemporaryDirectory() as tmp:
        log = _latex(doc, Path(tmp))
    out = []
    for i, (_, raw) in enumerate(items):
        natural, count, width = [float(v) for v in re.findall(rf"^SV {i} ([\d.]+)", log, re.M)]
        per_char = natural / max(len(plain(raw)), 1)
        # Each wrapped line loses about half a word at its ragged end.
        room = (count * width - natural) / per_char - 4 * (count - 1)
        out.append({"lines": int(count), "room": max(0, int(room))})
    return out


# ---------- keywords and score ----------

def keyword_report(keywords, base_text, final_text, evidence):
    """matched: already there. added: these edits put it in. unused: backed up but not used. gap: no evidence."""
    out = []
    for k in keywords:
        if mentions(k["term"], final_text):
            status = "matched" if mentions(k["term"], base_text) else "added"
        else:
            status = "unused" if mentions(k["term"], evidence.all) or backing(k["term"], k.get("quote", ""), evidence.all) else "gap"
        out.append({**k, "status": status})
    return out


def ats_checks(tex, built):
    """What a parser can read back out of the finished PDF: [{"name", "ok", "note"}]. `tex` is the source it was built from."""
    text, rows = norm(built["text"]).lower(), [norm(r).lower() for r in built["text"].split("\n")]
    lines = [plain(l.raw) for l in parse(tex)]
    places = [text.find(norm(t).lower()) for t in lines]
    lost = [t for t, at in zip(lines, places) if at < 0]
    found = [at for at in places if at >= 0]
    # Every printed fact outside the lines, looked for in both ways of reading the page.
    top_tex = re.sub(r"\\fontsize\{[^{}]*\}\{[^{}]*\}|(?<!\\)%.*", "", tex.split("\\begin{center}", 1)[1].split("\\end{center}")[0])
    fields = [p.strip() for row in re.split(r"\\\\\[[\d.]+pt\]", top_tex) for p in plain(row).replace("~", "").split("|")]
    for title, h in headings(tex).items():
        fields += [h.get("title", title), *h.get("org", "").split("|"), h.get("org_dates", ""), h.get("dates", ""), h.get("tags", "")]
    readings = [bare(built["text"]), bare(built["layout"])]
    unread = [f.strip() for f in fields if any(bare(f) not in reading for reading in readings)]
    jumbled = [t for t in lines if bare(t) not in readings[1]]
    # The contact block is everything above the first section heading.
    own = [plain(brace_args(r)[0]) for r in tex.split("\n") if r.strip().startswith("\\section{")]
    top = re.split(rf"\n\s*(?:{'|'.join(re.escape(h.upper()) for h in own)})\s*\n", built["text"])[0] if own else built["text"]
    contact = {"email": r"[\w.+-]+@[\w-]+\.\w+", "phone": r"\+?\(?\d[\d ().-]{8,}\d", "LinkedIn": r"linkedin\.com/in/\w+"}
    printed = " | ".join(fields)  # not everyone gives a phone number or LinkedIn
    contact = {name: pattern for name, pattern in contact.items() if name == "email" or re.search(pattern, printed)}
    absent = [name for name, pattern in contact.items() if not re.search(pattern, top)]
    sections = [s for s in own if norm(s).lower() not in rows]
    dated = [(norm(h.get("title", t)).lower(), norm(h["dates"]).lower()) for t, h in headings(tex).items() if h.get("dates")]
    apart = [t for t, d in dated if not any(t in r and d in r for r in rows)]
    odd = sorted(set(re.findall(r"[\ufffd\ue000-\uf8ff]|\(cid:\d+\)", built["text"])))
    return [
        {"name": "Every line reads back", "ok": not lost,
         "note": f"{len(found)} of {len(lines)} lines come out word for word." + (f" Lost: {lost[0]}" if lost else "")},
        {"name": "Names, employers and schools", "ok": not unread, "note": f"{len([f for f in fields if bare(f)])} details, such as titles, employers, "
         "schools and dates, read back in both ways of reading the page." if not unread else "Couldn't read: " + ", ".join(unread[:5]) + "."},
        {"name": "Same text by position", "ok": not jumbled, "note": "Reading by position on the page gives the same lines."
         if not jumbled else f"Comes out jumbled when read by position: {jumbled[0]}"},
        {"name": "Reading order", "ok": found == sorted(found), "note": "Lines come out in the order they're printed, top to bottom."
         if found == sorted(found) else "Some lines come out in a different order from the page."},
        {"name": "Contact details", "ok": not absent, "note": "Read as plain text at the top: " + ", ".join(contact) + "."
         if not absent else "Couldn't read: " + ", ".join(absent) + "."},
        {"name": "Standard section names", "ok": not sections, "note": ", ".join(own) + " are found as headings."
         if not sections else "Couldn't find: " + ", ".join(sections) + "."},
        {"name": "Dates beside job titles", "ok": not apart, "note": f"{len(dated)} of {len(dated)} titles share a line with their dates."
         if not apart else "Separated from its dates: " + ", ".join(apart) + "."},
        {"name": "Readable characters", "ok": not odd, "note": "No broken symbols." if not odd else "Broken symbols: " + " ".join(odd)},
        {"name": "No images", "ok": not built["images"], "note": "All content is text, not pictures."
         if not built["images"] else f"{built['images']} images, which parsers skip."},
        {"name": "File size", "ok": built["size"] <= 2_500_000, "note": f"{built['size'] / 1e6:.2f} MB. Greenhouse can't parse files over 2.5 MB."},
    ]


CHECKS = ("action", "active", "specifics", "so_what", "filler")  # judged by Claude, per bullet
STRENGTHS = ("Analytical", "Communication", "Leadership", "Teamwork", "Initiative")  # judged by Claude, per line
RUBRIC = 3  # raise it when the criteria or the judging prompt change: scores with another number aren't comparable
LISTED = ("Summary", "Technical Skills")  # naming something here says less than showing it
FIXES = {"action": "start with an action", "active": "use the active voice", "filler": "cut filler words", "grammar": "fix the grammar or spelling",
         "overused": "open with a word no other bullet opens with", "repeated": "say it another way", "length": "bring it to between 50 and 280 characters"}
FACTS = {"specifics": "name the tools, scope or numbers", "so_what": "say what came of it"}
FILLER = re.compile(r"\b(?:successfully|effectively|efficiently|independently|proactively|diligently|seamlessly|various|numerous|my|me|myself|we|our)\b|(?:^|[,;.] )I\b")
# What people notice as machine-written: stock words, results tacked on with "-ing", and dashes for effect.
STOCK = re.compile(r"\b(?:spearhead\w*|leverag(?:ed|ing|es)|utiliz\w+|orchestrat(?:ed|ing)|seamless\w*|robust\w*|cutting-edge|state-of-the-art|innovative\w*|synerg\w+|passionate\w*|"
                   r"meticulous\w*|pivotal|delv\w+|harness(?:ed|ing)|streamlin\w+|empower\w*|foster(?:ed|ing)|holistic\w*|comprehensive\w*|champion(?:ed|ing)|pioneer(?:ed|ing)|"
                   r"revolutioni[sz]\w+|transformative|best-in-class|world-class|showcas\w+|underscor\w+|facilitat\w+|bolster\w*|elevat(?:ed|ing)|proven track record|results-driven)\b", re.I)
TACKED = re.compile(r", (?:thereby |thus |while )?(?:ensuring|enabling|driving|fostering|enhancing|demonstrating|showcasing|highlighting|facilitating|empowering|strengthening|resulting in|leading to|"
                    r"allowing for|contributing to)\b", re.I)
SMALL = set("a an the and or of to in on for with by from into that which who at as its it their his her per while using across through over under each every after "
            "before when where than then so but is are was were be been this these those both all not no up out".split())
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE = re.compile(rf"(?:Expected )?(?:{MONTH} |\d\d/)?(?:\d{{4}}|(?<=/)\d\d)(?: [–-] (?:(?:{MONTH} |\d\d/)?(?:\d{{4}}|(?<=/)\d\d)|Present|present))?"
                  rf"|{MONTH} [–-] {MONTH} \d{{4}}|(?:Spring|Summer|Fall|Winter) \d{{4}}")
PHONE = re.compile(r"\((\d{3})\) ?(\d{3}[-. ]\d{4})")


def tidy(tex):
    """The same words with room to read: half-inch margins, 10-point text, tools not in bold, and the contact line and dates in their
    usual form. Rows stay where they are, so line ids still hold."""
    tex = re.sub(r"\b(top|bottom|left|right)=(0?\.\d+)in", lambda m: m[0] if float(m[2]) >= .5 else f"{m[1]}=0.5in", tex)
    tex = re.sub(r"(\\newcommand\{\\bodysize\}\{\\fontsize)\{([\d.]+)pt\}\{[\d.]+pt\}", lambda m: m[0] if float(m[2]) >= 10 else m[1] + "{10pt}{12pt}", tex)
    tex = re.sub(r"\\newcommand\{\\atsfill\}\{.*\}", lambda m: r"\newcommand{\atsfill}{{\atsspace\char32}}", tex)  # one real space keeps the two sides apart; hundreds may trip a reader
    tex = tex.replace(r"\newcommand{\tech}[1]{\textbf{#1}}", r"\newcommand{\tech}[1]{#1}")
    small = lambda size, text: rf"{{\fontsize{{{size}pt}}{{12pt}}\selectfont{text}}}"  # these two have to stay on one line
    # A project's name, tools and links share a row. If it wraps, a reader going by position mixes them up.
    long = max((len(plain(row)) for row in re.findall(r"(?m)^\s*\\project\{.*(?:\n\s*\{.*)*", tex)), default=0)
    tex = tex.replace(r"$|$ \textit{#2}\atsfill", rf"$|$ {small(8.8 if long <= 122 else 8.2, r'\textit{#2}')}\atsfill")
    top, found, rest = tex.partition("\\end{center}")
    head, begun, contact = top.partition("\\begin{center}")
    contact = PHONE.sub(r"\1-\2", contact).replace(r"\enspace", r"\ ")
    rows = contact.split("\n")  # the name, then the contact line, then the summary
    if len(rows) > 3 and "\\fontsize{9.2pt}" not in contact and rows[1].endswith("\\\\[2pt]"):
        end = next((n for n, r in enumerate(rows) if n > 1 and re.search(r"\\\\\[[\d.]+pt\]$", r)), 0)
        if end:
            rows[2] = r"  \fontsize{9.2pt}{12pt}\selectfont " + rows[2].strip()
            rows[end] = re.sub(r"(\\\\\[[\d.]+pt\])$", r"\\bodysize\1", rows[end])
            contact = "\n".join(rows)
    return head + begun + contact + found + re.sub(rf"(?:{MONTH} )?\d{{4}} -- ((?:{MONTH} )?\d{{4}}) \(Expected\)", r"Expected \1", rest)


def fits(tex):
    """How many pages this much experience usually gets."""
    years = [int(y) for s, kind, t in proof(tex) if s == "Experience" and kind == "heading" for y in re.findall(r"\b(?:19|20)\d\d\b", t)]
    return 2 if years and date.today().year - min(years) >= 10 else 1


def repeats(texts, terms=""):
    """{text: the phrase it repeats}. A phrase is worn out in its third line, a longer run of words in its second. Names, numbers and `terms` don't count."""
    seen, out = {}, {}
    for text in texts:
        pairs, runs = {}, {}
        for part in re.split(r"[,;:.()/&]", text):
            run = []
            for n, w in enumerate(re.findall(r"[^\s-]+", part.replace("–", " "))):
                if w.lower() in SMALL:
                    continue
                if re.fullmatch(r"[a-z']+", w) or (n == 0 and re.fullmatch(r"[A-Z][a-z]+", w)):
                    run.append(re.sub(r"(?<=[^s])s$", "", w.lower()))
                else:  # a name or a number
                    run.append("")
            for i, w in enumerate(run):
                if w and all(run[i:i + 3]) and len(run) >= i + 3:
                    runs[" ".join(run[i:i + 3])] = 1
                for v in run[i + 1:i + 3]:
                    if w and v and not has(f"{w} {v}", terms):
                        pairs[f"{w} {v}"] = 1
        worn = next((p for p in runs if seen.get(p, 0) >= 1), "") or next((p for p in pairs if seen.get(p, 0) >= 2), "")
        if worn:
            out[text] = worn
        for p in {**pairs, **runs}:
            seen[p] = seen.get(p, 0) + 1
    return out


def also_condition(q, job):
    """Whether a requirement is also listed as a condition, such as citizenship, a degree or a place."""
    return any(f["found"] and (quoted_in(q["quote"], f["quote"], 2) or quoted_in(f["quote"], q["quote"], 2)) for f in job.get("filters", []))


PLACE = re.compile(r"\b(?:located|location|on-?\s?site|in[- ]office|in[- ]person|commut\w+|relocat\w+|resid(?:e|es|ing|ent)|transportation|within \d+ miles)\b", re.I)


def about_place(q, job):
    """Where someone lives and how they get to work is a condition no resume line can show, so it isn't scored."""
    return bool(PLACE.search(q["text"])) and also_condition(q, job)


def stilted(new, old, own):
    """What makes a rewritten line read as machine-written. Words the person or the job uses themselves are fine. old: the line it replaces."""
    out = [f"“{m[0]}” sounds written by a machine. Use a plain word" for m in STOCK.finditer(new) if not has(m[0], own)]
    out += [f"“{m[0][2:]}…” tacks a result on. State it as a fact, or leave it out" for m in TACKED.finditer(new) if m[0].lower() not in own.lower()]
    if new.count(";") > old.count(";"):
        out.append("It joins two thoughts with a semicolon. Keep the stronger one, or use “and”")
    if len(re.findall(r" [–—] | -- ", new)) > len(re.findall(r" [–—] | -- ", old)):
        out.append("It uses a dash for effect. Use a comma or “and”")
    return out


def score(tex, verdicts, shows, page, job, evidence):
    """0-100: Job match 40, Impact 22, Presentation 15, Writing 15, Strengths 8. Without a job, the others are scaled up to 100.

    verdicts: {text from proof(): {"strengths": [names], "typo": the words that are wrong, and for bullets each check: bool, "note"}}.
    shows: {text from proof() or evidence.told: [ids of requirements it shows]}. page: what build() returned.
    Also returns "best", what the same resume could reach on what the evidence supports, and "todo", what costs points:
    who is "fix" (wording Selvedge can improve), "maybe" (a nice-to-have, or a word only loosely backed) or "you" (needs a fact, or your decision).
    """
    items = proof(tex)
    bullets = list(dict.fromkeys(t for s, kind, t in items if s in BULLET_SECTIONS and kind == "line"))
    known = "\n".join([*(t for s, _, t in items if s == "Technical Skills"), *(k["term"] for k in job.get("keywords", []))])
    worn, opened = repeats(bullets, known), set()
    results = {}
    for t in bullets:
        v, first = verdicts[t], t.split()[0].lower()
        results[t] = {**{c: bool(v[c]) for c in CHECKS}, "filler": bool(v["filler"]) and not FILLER.search(t), "grammar": not v["typo"], "overused": first not in opened,
                      "repeated": t not in worn, "length": 50 <= len(t) <= 280, "note": v.get("note", "")}
        opened.add(first)
    share = lambda check: sum(r[check] for r in results.values()) / max(len(results), 1)
    todo, parts, best = [], {}, {}

    # Job match. Each thing counts once: 1 if it's shown at work, half if it's only listed. now and could are {index: that}.
    done, listed = ("\n".join(t for s, _, t in items if (s in LISTED) == flag) for flag in (False, True))
    weigh = lambda q: 3 if q["need"] == "must" else 1
    asks = [q for q in job.get("requirements", []) if not about_place(q, job)]
    terms = [k for k in job.get("keywords", []) if k["from"] == "job"]
    worth = {"Requirements shown": (25 if terms else 40, asks), "Keywords in use": (15 if asks else 40, terms)}
    credit, reach, loose = {}, {}, set()
    for q in asks:
        at = {s in LISTED for s, _, t in items if q["id"] in shows.get(t, [])}
        quote = q.get("shown_by", "")
        credit[q["id"]] = 1 if False in at else 0.5 if at else 0
        # A quote that's already on the resume and still doesn't show it can't be made to.
        reach[q["id"]] = max(credit[q["id"]], 0 if not quote or quoted_in(quote, done, 1) else 1 if quoted_in(quote, evidence.done, 1) else 0.5)
        told = [about for about, t in evidence.told if q["id"] in shows.get(t, [])]
        if told and reach[q["id"]] < 1:
            reach[q["id"]] = 1
            if not any(told):  # without a role or project there's no line it can go on
                loose.add(q["id"])
    for k in terms:
        credit[k["term"]] = 1 if mentions(k["term"], done) else 0.5 if mentions(k["term"], listed) else 0
        said = mentions(k["term"], evidence.done)
        if not said and backing(k["term"], k.get("quote", ""), evidence.done):
            loose.add(k["term"])
        reach[k["term"]] = max(credit[k["term"]], 1 if said or k["term"] in loose else 0.5 if mentions(k["term"], evidence.all) else 0)
    name = lambda q: q["id"] if "id" in q else q["term"]
    match = bool(asks or terms)
    scale = 1 if match else 100 / 57
    if match:
        parts["Job match"], best["Job match"] = {}, {}
        for part, (points, wanted) in worth.items():
            each = points / max(sum(map(weigh, wanted)), 1)
            if wanted:
                parts["Job match"][part] = sum(each * weigh(q) * credit[name(q)] for q in wanted)
                best["Job match"][part] = sum(each * weigh(q) * reach[name(q)] for q in wanted)
            for q in wanted:
                now, could, said = credit[name(q)], reach[name(q)], q.get("text") or q["term"]
                if could > now:
                    near = name(q) in loose
                    todo.append({"who": "fix" if q["need"] == "must" and not near else "maybe", "kind": "ask", "points": each * weigh(q) * (could - now), "text": said,
                                 "why": "You've told Selvedge this, but not where you did it." if near and "id" in q else "What you've said comes close to this. Use the word only if you could defend it." if near else
                                 "You have this, but the resume only lists it." if now else "You have this, but the resume doesn't show it."})
                if could < 1:
                    todo.append({"who": "you", "kind": "ask", "points": each * weigh(q) * (1 - could), "text": said,
                                 "why": "It's only listed. Nothing you've said shows you using it." if could else "Nothing you've said shows this."})

    impact = {"Starts with an action": ("action", 6), "Specifics": ("specifics", 8), "Answers \"so what?\"": ("so_what", 8)}
    parts["Impact"] = {n: p * scale * share(c) for n, (c, p) in impact.items()}
    best["Impact"] = {**parts["Impact"], "Starts with an action": 6 * scale}

    heads = [h for h in headings(tex).values() if "tags" not in h]
    dates = [d for h in heads for d in (h.get("dates"), h.get("org_dates")) if d]
    dated = sum(bool(h.get("dates") or h.get("org_dates")) for h in heads) / max(len(heads), 1)
    pages, most = page["pages"], fits(tex)
    contact = tex.partition("\\begin{center}")[2].partition("\\end{center}")[0]
    odd = [d for d in dates if not DATE.fullmatch(d)]
    months = {len(m) > 3 for d in dates for m in re.findall(MONTH, d) if m != "May"}
    neat = headings(tidy(tex)).values()
    look = [("Room to read", "The margins are under half an inch", page["margin"] >= .48, "fix"),
            ("Room to read", "The text is smaller than 10 points", page["type"] >= 9.9, "fix"),
            ("Room to read", "It fills less than two thirds of the page", page["full"] >= .66, "you"),
            ("Contact and dates in the usual form", "The phone number has brackets", not PHONE.search(contact), "fix"),
            ("Contact and dates in the usual form", f"A date is written in an unusual way: {', '.join(odd[:2])}", not odd,
             "fix" if all(DATE.fullmatch(d) for h in neat for d in (h.get("dates"), h.get("org_dates")) if d) else "you"),
            ("Contact and dates in the usual form", "Some months are shortened and others aren't", len(months) < 2, "you")]
    skim = {"Titles and dates": 3 * scale * dated, "Sensible length": 3 * scale * (pages <= most),
            **{part: scale * sum(ok for p, _, ok, _ in look if p == part) for part in ("Room to read", "Contact and dates in the usual form")}}
    skim_best = {**skim, **{part: scale * sum(ok or who == "fix" for p, _, ok, who in look if p == part) for part in ("Room to read", "Contact and dates in the usual form")}}
    if tidy(tex) == tex:  # Selvedge has done what it can here
        look, skim_best = [(p, text, ok, "you") for p, text, ok, _ in look], dict(skim)
    todo += [{"who": who, "kind": "page", "points": scale, "text": text, "why": "It's harder to read." if part == "Room to read" else "Some resume checkers mark this down."}
             for part, text, ok, who in look if not ok]
    if match:
        # Jobs run newest first, so some proof has to sit low. What counts is how much of it a reader meets in the first half.
        first = {q["id"]: next((n for n, (_, _, t) in enumerate(items) if q["id"] in shows.get(t, [])), None) for q in asks}
        first |= {k["term"]: next((n for n, (_, _, t) in enumerate(items) if mentions(k["term"], t)), None) for k in terms}
        main = [q for q in asks + terms if q["need"] == "must"] or asks + terms
        seen = [first[name(q)] for q in main if first[name(q)] is not None]
        early = sum(n < len(items) / 2 for n in seen) / max(len(seen), 1)
        skim["Best proof near the top"] = 3 * early
        # Proof that isn't on the page at work yet could still be placed early.
        able = [q for q in main if reach[name(q)] or first[name(q)] is not None]
        skim_best["Best proof near the top"] = 3 * sum(reach[name(q)] > credit[name(q)] or first[name(q)] < len(items) / 2 for q in able) / max(len(able), 1)
        if seen and early < 1:
            todo.append({"who": "you", "kind": "page", "points": 3 * (1 - early), "text": "Some of your best proof is in the lower half",
                         "why": "Jobs stay in date order, so this can be fine. Projects can be reordered."})
    parts["Presentation"], best["Presentation"] = skim, skim_best
    if dated < 1:
        todo.append({"who": "you", "kind": "page", "points": 3 * scale * (1 - dated), "text": "A job or degree has no dates", "why": "Readers look for them first."})
    if pages > most:
        todo.append({"who": "you", "kind": "page", "points": 3 * scale, "text": f"It runs to {pages} pages",
                     "why": f"{'Two pages are' if most == 2 else 'One page is'} usual for this much experience. Remove what matters least."})

    writing = {"Grammar and spelling": ("grammar", 4), "Active voice": ("active", 2), "No filler words": ("filler", 3), "Bullet length": ("length", 2),
               "No overused openers": ("overused", 2), "No repeated phrases": ("repeated", 2)}
    parts["Writing"] = {n: p * scale * share(c) for n, (c, p) in writing.items()}
    best["Writing"] = {n: p * scale * bool(results) for n, (_, p) in writing.items()}
    said = {t: (s, kind) for s, kind, t in items}
    wrong = {t: verdicts[t]["typo"] for t in said if verdicts[t]["typo"]}  # every line on the page, not only the bullets
    parts["Writing"]["Grammar and spelling"] = 4 * scale * (1 - len(wrong) / max(len(said), 1))
    locked = [t for t in wrong if said[t][1] == "heading" or said[t][0] == "Education"]
    best["Writing"]["Grammar and spelling"] = 4 * scale * (1 - len(locked) / max(len(said), 1))
    costs = {c: p for c, p in [*impact.values(), *writing.values()]}
    for t, r in results.items():
        for who, names in (("fix", FIXES), ("you", FACTS)):
            bad = [c for c in names if not r[c]]
            if bad:
                points = sum(costs[c] / (len(said) if c == "grammar" else len(results)) for c in bad)
                why = "; ".join(names[c] + {"grammar": f": “{wrong.get(t)}”", "repeated": f": “{worn.get(t)}” is used elsewhere"}.get(c, "") for c in bad)
                todo.append({"who": who, "kind": "line", "points": points * scale, "text": t, "why": why[0].upper() + why[1:] + "."})
    for t, words in wrong.items():
        if t not in results:
            todo.append({"who": "you" if t in locked else "fix", "kind": "line", "points": 4 * scale / len(said), "text": t, "why": f"Fix the grammar or spelling: “{words}”."})

    # One line hints at a strength, two show it.
    has_it = Counter(n for t in said for n in set(verdicts[t]["strengths"]))
    parts["Strengths"] = {n: 1.6 * scale * min(has_it[n], 2) / 2 for n in STRENGTHS}
    best["Strengths"] = dict(parts["Strengths"])
    for n in STRENGTHS:
        if has_it[n] < 2:
            todo.append({"who": "you", "kind": "strength", "points": 1.6 * scale * (1 - has_it[n] / 2), "text": n, "why": f"{'Only one line shows' if has_it[n] else 'No line shows'} this strength."})

    full = {"Job match": 40, "Impact": 22, "Presentation": 15 if match else 12, "Writing": 15, "Strengths": 8}
    groups = {g: round(sum(p.values())) for g, p in parts.items()}
    total = sum(groups.values())
    return {"rubric": RUBRIC, "raw": round(sum(sum(p.values()) for p in parts.values()), 3), "asks": {q["id"]: credit[q["id"]] for q in asks}, "total": total, "best": max(total, sum(round(sum(p.values())) for p in best.values())),
            "groups": groups, "max": {g: round(full[g] * scale) for g in parts},
            "parts": {g: {k: round(v, 1) for k, v in p.items()} for g, p in parts.items()}, "bullets": results,
            "todo": [{**t, "points": round(t["points"], 1)} for t in sorted(todo, key=lambda t: -t["points"])]}


def final_lines(tex, draft, accepted):
    """[(id, section, group, text)] of a version. Kept lines keep their base id, so their verdicts still apply."""
    changes = [c for c in draft["changes"] if c["id"] in accepted]
    edits = {c["line"]: plain(c["new"]) for c in changes if c["kind"] == "edit"}
    removed = {c["line"] for c in changes if c["kind"] == "remove"}
    out = [(l.id, l.section, l.group, edits.get(l.id, plain(l.raw))) for l in parse(tex) if l.id not in removed]
    return out + [(c["id"], c["section"], c["group"], plain(c["new"])) for c in changes if c["kind"] == "add"]


def layout(tex, draft):
    """The resume in its drafted order: [{"group", "section", heading text, "lines": [{"id", "text", "change"}]}]."""
    heads, blocks = headings(tex), {}
    proposed = {c["line"]: c["id"] for c in draft["changes"] if c["line"]}
    for l in parse(tex):
        block = blocks.setdefault(l.group, {"group": l.group, "section": l.section, **heads.get(l.group, {}), "lines": {}})
        block["lines"][l.id] = {"id": l.id, "text": plain(l.raw), "change": proposed.get(l.id, "")}
    added = {c["id"]: {"id": c["id"], "text": "", "change": c["id"]} for c in draft["changes"] if c["kind"] == "add"}
    for group, refs in (draft.get("order") or {}).items():
        pool = {**blocks[group]["lines"], **added}
        blocks[group]["lines"] = {r: pool[r] for r in [*refs, *blocks[group]["lines"]] if r in pool}
    projects = [g for g, b in blocks.items() if b["section"] == "Projects"]
    order = iter([p for p in dict.fromkeys(draft.get("projects") or []) if p in projects]
                 + [p for p in projects if p not in (draft.get("projects") or [])])
    return [{**b, "lines": list(b["lines"].values())}
            for b in (blocks[next(order)] if g in projects else blocks[g] for g in blocks)]
