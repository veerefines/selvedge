"""Brings in a resume from Word, PDF or another LaTeX template by moving its words into Selvedge's layout.

Claude sorts the words into sections. Code then compares both versions, so anything lost or added is shown before it's saved."""
import re
import unicodedata
import zipfile
from io import BytesIO
from xml.etree import ElementTree

import pypdf

import engine
from engine import ResumeError, escape, norm, plain, to_tex

LIMIT = 10_000_000
ABOUT = ("name|firstname|lastname|familyname|givenname|author|title|position|tagline|address|location|email|phone|mobile|homepage|website|social|github|"
         "gitlab|linkedin|twitter|orcid|extrainfo|personalinfo|quote")
LONGEST = 40_000  # characters of text; a resume is a tenth of that
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
SWAPS = str.maketrans({**dict.fromkeys("•●▪◦○■□◆➢►▸∙·\u200b\u200c\u200d\ufeff\u00ad", " "), "→": "->", "≥": ">=", "≤": "<=", "≈": "~", "−": "-", "‐": "-",
                       "‒": "–", "―": "—", "\u2009": " ", "€": "EUR ", "™": "", "®": "", "©": "", "\u202f": " ", "ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"})


def _word(data):
    """The text of a .docx, with **bold** and each link's address after its words."""
    out = []
    with zipfile.ZipFile(BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > 20 * LIMIT:
            raise ResumeError("That Word file is too big to be a resume.")
        names = z.namelist()
        for part in [n for n in names if re.fullmatch(r"word/header\d*\.xml", n)] + ["word/document.xml"]:
            raw, rels = z.read(part), part.replace("word/", "word/_rels/") + ".rels"
            if b"<!DOCTYPE" in raw:  # Word never writes one
                raise ValueError
            links = {r.get("Id"): r.get("Target", "") for r in ElementTree.fromstring(z.read(rels))} if rels in names else {}
            root = ElementTree.fromstring(raw)
            for parent in list(root.iter()):  # text boxes are stored twice
                for child in [c for c in parent if c.tag.endswith("}Fallback")]:
                    parent.remove(child)
            for p in root.iter(W + "p"):
                line = ""
                inner = {id(x) for q in p.iter(W + "p") if q is not p for x in q.iter()}  # a text box's own paragraphs come later
                ends = {id(runs[-1]): links[a.get(R + "id")] for a in p.iter(W + "hyperlink") if (runs := a.findall(W + "r")) and links.get(a.get(R + "id"), "").startswith(("http", "mailto"))}
                for item in p.iter():
                    if id(item) in inner:
                        continue
                    if item.tag == W + "r":
                        said = "".join(t.text or "" if t.tag == W + "t" else "\t" if t.tag == W + "tab" else "\n" if t.tag == W + "br" else ""
                                       for t in item if id(t) not in inner)
                        bold = item.find(f"{W}rPr/{W}b")
                        line += f"**{said}**" if said.strip() and bold is not None and bold.get(W + "val") not in ("0", "false") else said
                        line += f" <{ends[id(item)]}>" if id(item) in ends else ""
                out.append(re.sub(r"\*\*(\s*)\*\*", r"\1", line))
    return "\n".join(out)


def _latex(tex):
    """The body of a .tex file without comments. Commands stay: they show Claude what's a heading, a link or bold."""
    head, found, body = re.sub(r"(?<!\\)%.*", "", tex).partition("\\begin{document}")
    if not found:
        head, body = "", head
    if re.search(r"\\(?:input|include|subfile|import)\b", body):
        raise ResumeError("This file loads its sections from other files, so most of your resume isn't in it. Add the PDF instead.")
    head = re.sub(r"\\(phone|social)\[\w*\]", r"\\\1", re.sub(r"\\social\[(github|linkedin|gitlab)\]\{(?:in/)?", lambda m: "\\social{%s.com/%s" % (m[1], "in/" * (m[1] == "linkedin")), head))
    # moderncv, Awesome-CV and others keep the name and contact details above the document.
    about = [m[0] for m in re.finditer(r"^[ \t]*\\(?:%s)\b[ \t]*(?:\[[^\]\n]*\]|\{(?:[^{}\n]|\{[^{}\n]*\})*\})+" % ABOUT, head, re.M)]
    return "\n".join(about) + "\n" + body.split("\\end{document}")[0]


def words(name, data, pages=60):
    """The text of an uploaded file."""
    if len(data) > LIMIT:
        raise ResumeError("That file is over 10 MB. Choose a smaller one, or paste the part that matters.")
    kind = name.rsplit(".", 1)[-1].lower()
    try:
        if kind == "docx":
            text = _word(data)
        elif kind == "pdf":
            text = "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(BytesIO(data)).pages[:pages])
        elif kind == "tex":
            text = _latex(data.decode("utf-8", "replace"))
        elif kind in ("txt", "md"):
            text = data.decode("utf-8", "replace")
        else:
            raise ResumeError("Choose a Word (.docx), PDF, LaTeX (.tex) or text file.")
    except ResumeError:
        raise
    except Exception:  # damaged files fail in many ways inside the readers
        raise ResumeError("That file couldn't be read. Save it again, or try it as a PDF.")
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if not re.search(r"\w", text):
        raise ResumeError("There's no text in that file. If it's a scan or an image, paste what it says instead.")
    return text


def read(name, data):
    """The words of an uploaded resume."""
    text = words(name, data, pages=6)
    if len(re.findall(r"[A-Za-z]{2,}", text)) < 40:
        raise ResumeError("There's almost no text in that file. If it's a scan or an image, export it from the program it was made in.")
    if len(text) > LONGEST:
        raise ResumeError("That's longer than a resume. Choose a file with only your resume in it.")
    return text


def _printable(text):
    """Characters the template has no letter for lose their accent (ễ), or go. compare() still sees the file's own spelling."""
    keep = lambda c: " " <= c <= "~" or "À" <= c <= "ž" or c in "–—’‘“”…£\u00a0\t\n‑"
    return "".join(c if keep(c) else "".join(x for x in unicodedata.normalize("NFD", c) if keep(x)) for c in unicodedata.normalize("NFC", text.translate(SWAPS)))


def _href(url, text):
    if re.fullmatch(r"(?:https?://|mailto:)[\w./?=&%#:+~,@-]+", url):
        return r"\href{%s}{\underline{%s}}" % (re.sub(r"([%&#_])", r"\\\1", url), escape(text))
    return escape(text)


def _bullets(lines, gap=False):
    lines = [to_tex(l) for l in lines if l.strip()]
    return (["\\vspace{1.3pt}"] if gap else []) + ["\\begin{bullets}", *("  \\item " + l for l in lines), "\\end{bullets}"] if lines else []


def make(found):
    """Selvedge's LaTeX for what Claude sorted. Everything goes through escape(), so nothing in it can act as a command."""
    clean = lambda v: _printable(v) if isinstance(v, str) else [clean(x) for x in v] if isinstance(v, list) else \
        {k: clean(x) for k, x in v.items()} if isinstance(v, dict) else v
    f, calm = clean(found), lambda text: text.title() if text.isupper() else text
    f["name"] = calm(f["name"])
    t = lambda text: escape(" ".join(text.replace("**", "").split()))
    place = lambda org, where: t(org) + (r" \textup{\textmd{$|$ %s}}" % t(where) if where.strip() else "")
    if not f["name"].strip():
        raise ResumeError("No name was found at the top of that resume.")
    head = next(iter(sorted((engine.ROOT / "Sample Resumes").glob("*.tex")))).read_text().split("\\begin{document}")[0]
    head = re.sub(r"^%.*\n", "", head).replace("Jordan Sample", t(f["name"]))
    head = head.replace(r"\textbf{#1} $|$ \textit{#2}", r"\textbf{#1}\ifx\relax#2\relax\else{} $|$ \textit{#2}\fi")  # a project may list no tools
    contacts = [_href(c["url"], c["text"]) for c in f["contacts"] if c["text"].strip()]
    out = ["\\begin{document}", "\\bodysize", "", "\\begin{center}", r"  {\fontsize{19pt}{22pt}\selectfont\textbf{%s}}\\[2pt]" % t(f["name"].upper()),
           "  " + ("\\enspace$|$\\enspace%\n  ".join(contacts) or "~") + ("\\\\[2.5pt]" if f["summary"].strip() else "")]
    out += ["  " + to_tex(f["summary"]) if f["summary"].strip() else "  % no summary", "\\end{center}", "\\vspace{-11.1pt}"]

    def entries(title, items):
        if not items:
            return
        out.extend(["", f"\\section{{{title}}}"])
        for n, e in enumerate(items):
            roles = e["roles"] or [{"title": "", "dates": "", "lines": []}]
            first = roles[0]
            name = first["title"].strip() or e["place"]  # the title is how its lines are found again
            out.extend(["\\entrygap"] * bool(n) + [r"\entry{%s}{%s}" % (place(e["place"], e["location"]), t(e["dates"])),
                                                   "      {%s}{%s}" % (t(name), t(first["dates"])), *_bullets(first["lines"])])
            for r in roles[1:]:
                out.extend(["", r"\role{%s}{%s}" % (t(r["title"] or e["place"]), t(r["dates"])), *_bullets(r["lines"])])

    entries("Education", f["education"])
    entries("Experience", f["experience"])
    full = [p for p in f["projects"] if any(l.strip() for l in p["lines"])]
    if full:
        out.extend(["", "\\section{Projects}"])
        for p in full:
            links = "\\enspace$|$\\enspace{}".join([_href(l["url"], l["text"]) for l in p["links"]] + ([t(p["dates"])] if p["dates"].strip() else []))
            out.extend([r"\project{%s}" % t(p["name"]), "        {%s}" % t(p["tech"]), "        {%s}" % links, *_bullets(p["lines"]), "\\entrygap", ""])
    short = [f"**{p['name']}** {p['tech']} {p['dates']}" for p in f["projects"] if p not in full]  # a project without bullets is one line
    for s in f["others"] + ([{"heading": "More Projects", "lines": short}] if short else []):
        if any(l.strip() for l in s["lines"]):
            out.extend(["", f"\\section{{{t(calm(s['heading']))}}}", *_bullets(s["lines"], gap=True)])
    skills = [(r"\textbf{\textit{%s:}} " % t(s["label"].rstrip(": ")) if s["label"].strip() else "") + t(s["items"]) for s in f["skills"] if s["items"].strip()]
    if skills:
        out.extend(["", "\\section{Technical Skills}", "\\vspace{1.3pt}", "\\begin{bullets}", *("  \\item " + s for s in skills), "\\end{bullets}"])
    return head + "\n".join(out) + "\n\\end{document}\n"


def _words(text):
    return re.findall(r"[^\W_]+(?:[.+#'][^\W_]+|[+#]+)*", norm(text.translate(SWAPS)).casefold())


def compare(source, tex, kind):
    """(lines of the file whose words didn't all arrive, words in the result that the file doesn't have)."""
    result = plain(re.sub(r"\\(?:begin|end)\{[^}]*\}|\\(?:vspace|fontsize)\{[^}]*\}(?:\{[^}]*\})?|\[[\d.]+pt\]|(?<!\\)%.*\n", " ", re.sub(r"\\href\{([^}]*)\}\{", r" \1 {", tex.split("\\begin{document}")[1]))
                   .replace("}{", "} {").replace("\\\\", " ").replace("\\item", "\n").replace("$|$", " ").replace("\\_", "_"))
    if kind == "tex":
        source = re.sub(r"\\(?:begin|end|vspace|hspace|setlength|input|usepackage|fontsize|color|includegraphics)\*?(?:\[[^\]]*\])?\{[^{}]*\}(?:\{[-\d.a-z\\]*\})?", " ", source)
        source = re.sub(r"\\[A-Za-z]+\*?|(?<!\w)-?[\d.]+(?:pt|em|ex|in|cm|mm)\b|[{}\[\]~$]|\\[\\,;! ]", " ", source).replace("\\", "")
    have, original = set(_words(result)), set(_words(source))
    glued = "".join(_words(result))  # a PDF can split a word, or run two together
    lost = []
    for line in source.replace("**", "").split("\n"):
        line = re.sub(r"<(?:https?|mailto)[^>]*>", " ", line)
        gone = [w for w in _words(line) if w not in have and not (kind == "pdf" and len(w) > 3 and w in glued)]
        if gone:
            lost.append(re.sub(r"^[^\w(+]+", "", " ".join(line.split()))[:300])
    whole = "".join(_words(source))
    new = [w for w in dict.fromkeys(_words(result)) if w not in original and not (kind == "pdf" and len(w) > 3 and w in whole)]
    known = {"education", "experience", "projects", "technical", "skills", "more", "mailto", "https", "http"}
    headings = {"experience", "education", "projects", "skills", "employment", "work", "professional", "summary", "technical", "academic", "relevant", "personal", "selected",
                "profile", "objective", "about", "me", "career", "core", "competencies", "key", "and", "history", "qualifications", "highlights"}
    lost = [l for l in lost if not set(_words(l)) <= headings]
    return lost, [w for w in new if w not in known]


def label(text, taken):
    """What a resume will be called, checked. Its file is never written over."""
    text = re.sub(r"[^A-Za-z0-9-]+", "-", text).strip("-")[:30]
    if not text:
        raise ResumeError("Give this resume a short name, such as SWE or Data.")
    if text.casefold() in {t.casefold() for t in taken}:
        raise ResumeError(f"You already have a resume called {text}. Choose another name.")
    return text
