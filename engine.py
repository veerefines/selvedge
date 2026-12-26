"""Resume engine: parse the LaTeX bases, check proposed edits, build PDFs, score. No AI in here."""
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from calendar import month_name
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

import pypdf

ROOT = Path(__file__).parent
BASE_DIR = ROOT / "BASE Resumes"
LOCAL_TEX = next(ROOT.glob(".texlive/bin/*/pdflatex"), None)  # from setup.sh

BULLET_SECTIONS = ("Experience", "Projects")  # evidence is tied to the role or project here
MIN_SIMILARITY = 0.65  # Hem may change roughly a third of a line's words
ALLOWED_COMMANDS = {"tech", "metric", "textbf", "%", "&", "$", "#", "_"}
TITLES = re.compile(
    r"\b(intern|consultant|analyst|engineer|developer|scientist|architect|manager|director|chairperson"
    r"|senior|principal|staff|founder|bachelor|master|phd|mba)s?\b", re.I)
MONTHS = re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|Present)\b")
NUMBER = re.compile(r"[A-Za-z]*\d+(?:[.,]\d+)*[A-Za-z]*")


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


class Evidence:
    """Everything a resume may claim: all four bases, approved facts, and answers to Recut's questions.

    facts and answers are [{"text": ..., "about": role or project name, or ""}].
    """

    def __init__(self, base_texts, facts=()):
        self.items = [(f["about"], f["text"]) for f in facts]
        for tex in base_texts.values():
            self.items += [(l.scope, plain(l.raw)) for l in parse(tex)]
            self.items += list(project_tags(tex).items())
        self.items = list(dict.fromkeys(self.items))
        self.all = "\n".join(t for _, t in self.items)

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

@lru_cache
def _tex_folders(exe):
    """LaTeX's own folders, and the settings files it reads from elsewhere."""
    ask = lambda *args: subprocess.run([str(Path(exe).with_name("kpsewhich")), *args], capture_output=True, text=True, timeout=60).stdout.strip()
    found = ask("-expand-path", "$TEXMF").split(os.pathsep) + ask("-all", "texmf.cnf").split("\n")
    found = [Path(p).resolve() for p in found if Path(p).is_absolute()]
    return [p for p in found if not Path.home().is_relative_to(p)]


def _latex(tex, folder):
    exe = str(LOCAL_TEX or "") or shutil.which("pdflatex")
    if not exe:
        raise ResumeError("LaTeX isn't installed, so PDFs can't be built. Run setup.sh.")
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
    opened = re.findall(r"^(?:INPUT|OUTPUT) (.+)$", record.read_text(errors="replace") if record.exists() else "", re.M)
    fine = [folder.resolve(), *_tex_folders(exe)]
    if any(not any((folder / name).resolve().is_relative_to(d) for d in fine) for name in opened):
        raise ResumeError("This resume tries to read or change other files on your computer, so it wasn't built.")
    if run.returncode or not opened:
        found = re.search(r"^!.*?(?=\n\n|\Z)", run.stdout, re.M | re.S)
        raise ResumeError("LaTeX couldn't build this version:\n" + (found[0] if found else run.stdout[-600:]))
    (folder / "resume.pdf").chmod(0o644)
    return run.stdout


def build(tex, folder=None):
    """Build a PDF. Files are only copied to `folder` on success, so the last good PDF survives a failure."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        _latex(tex, tmp)
        reader = pypdf.PdfReader(tmp / "resume.pdf")
        pages, images = [p.extract_text() for p in reader.pages], sum(len(p.images) for p in reader.pages)
        size = (tmp / "resume.pdf").stat().st_size
        if folder:
            for name in ("resume.tex", "resume.pdf"):
                shutil.copy(tmp / name, folder / name)
    return {"pages": len(pages), "text": "\n".join(pages), "images": images, "size": size}


@lru_cache(maxsize=16)
def build_base(tex):
    return build(tex)


def measure(tex, items):
    """[(section, LaTeX)] -> [{"lines": printed lines, "room": characters left before it wraps again}]."""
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
        if has(k["term"], final_text):
            status = "matched" if has(k["term"], base_text) else "added"
        else:
            status = "unused" if backing(k["term"], k.get("quote", ""), evidence.all) else "gap"
        out.append({**k, "status": status})
    return out


def ats_checks(tex, built):
    """What a parser can read back out of the finished PDF: [{"name", "ok", "note"}]. `tex` is the source it was built from."""
    text, rows = norm(built["text"]).lower(), [norm(r).lower() for r in built["text"].split("\n")]
    lines = [plain(l.raw) for l in parse(tex)]
    places = [text.find(norm(t).lower()) for t in lines]
    lost = [t for t, at in zip(lines, places) if at < 0]
    found = [at for at in places if at >= 0]
    # The contact block is everything above the first section heading.
    top = re.split(r"\n\s*(?:EDUCATION|EXPERIENCE)\s*\n", built["text"])[0]
    contact = {"email": r"[\w.+-]+@[\w-]+\.\w+", "phone": r"\+?\d[\d ()-]{8,}\d", "LinkedIn": r"linkedin\.com/in/\w+"}
    absent = [name for name, pattern in contact.items() if not re.search(pattern, top)]
    sections = [s for s in ("Education", "Experience", "Technical Skills") if s.lower() not in rows]
    dated = [(norm(h.get("title", t)).lower(), norm(h["dates"]).lower()) for t, h in headings(tex).items() if h.get("dates")]
    apart = [t for t, d in dated if not any(t in r and d in r for r in rows)]
    odd = sorted(set(re.findall(r"[\ufffd\ue000-\uf8ff]|\(cid:\d+\)", built["text"])))
    return [
        {"name": "Every line reads back", "ok": not lost,
         "note": f"{len(found)} of {len(lines)} lines come out word for word." + (f" Lost: {lost[0]}" if lost else "")},
        {"name": "Reading order", "ok": found == sorted(found), "note": "Lines come out in the order they're printed, top to bottom."
         if found == sorted(found) else "Some lines come out in a different order from the page."},
        {"name": "Contact details", "ok": not absent, "note": "Email, phone and LinkedIn are plain text at the top."
         if not absent else "Couldn't read: " + ", ".join(absent) + "."},
        {"name": "Standard section names", "ok": not sections, "note": "Education, Experience and Technical Skills are found as headings."
         if not sections else "Couldn't find: " + ", ".join(sections) + "."},
        {"name": "Dates beside job titles", "ok": not apart, "note": f"{len(dated)} of {len(dated)} titles share a line with their dates."
         if not apart else "Separated from its dates: " + ", ".join(apart) + "."},
        {"name": "Readable characters", "ok": not odd, "note": "No broken symbols." if not odd else "Broken symbols: " + " ".join(odd)},
        {"name": "No images", "ok": not built["images"], "note": "All content is text, not pictures."
         if not built["images"] else f"{built['images']} images, which parsers skip."},
        {"name": "File size", "ok": built["size"] <= 2_500_000, "note": f"{built['size'] / 1e6:.2f} MB. Greenhouse can't parse files over 2.5 MB."},
    ]


CHECKS = ("action", "active", "specifics", "so_what", "filler", "grammar")  # judged by Claude, per bullet


def score(lines, verdicts, competencies, pages, max_pages):
    """0-100: Impact 40, Presentation 30, Competencies 30.

    lines: [(id, section, text)]. verdicts: {id: {check: bool}}. competencies: [{"name", "lines": [ids]}].
    """
    bullets = [(i, t) for i, s, t in lines if s in BULLET_SECTIONS]
    openers = Counter(t.split()[0].lower() for _, t in bullets)
    results = {}
    for i, t in bullets:
        v = verdicts.get(i, {})
        results[i] = {c: bool(v.get(c)) for c in CHECKS}
        results[i]["overused"] = openers[t.split()[0].lower()] <= 2
        results[i]["length"] = 50 <= len(t) <= 280

    def share(check):
        return sum(r[check] for r in results.values()) / max(len(results), 1)

    ids, sections = {i for i, _, _ in lines}, {s for _, s, _ in lines}
    shown = [c["name"] for c in competencies if ids & set(c["lines"])]
    parts = {
        "Impact": {"Starts with an action": 10 * share("action"), "Active voice": 10 * share("active"),
                   "Specifics": 10 * share("specifics"), "Answers \"so what?\"": 10 * share("so_what")},
        "Presentation": {"Page length": 5 * (pages <= max_pages),
                         "Standard sections": 5 * ({"Education", "Experience", "Technical Skills"} <= sections),
                         "Bullet length": 5 * share("length"), "No filler words": 5 * share("filler"),
                         "No overused openers": 5 * share("overused"),
                         "Grammar and spelling": 5 * share("grammar")},
        "Competencies": {c["name"]: 30 / len(competencies) * (c["name"] in shown) for c in competencies},
    }
    groups = {g: round(sum(p.values())) for g, p in parts.items()}
    return {"total": sum(groups.values()), "groups": groups, "max": {"Impact": 40, "Presentation": 30, "Competencies": 30},
            "parts": {g: {k: round(v, 1) for k, v in p.items()} for g, p in parts.items()}, "bullets": results}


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
