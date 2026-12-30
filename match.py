"""How well a new role fits your resumes, by the skills its posting names. No AI: this runs every few minutes."""
import re
from functools import lru_cache

import details
import engine
import postings
import store
import tracker
from engine import ALIKE, has, plain

# Skills to look for besides the ones on your resumes, so what you're missing counts too.
COMMON = """Python|Java|JavaScript|TypeScript|C++|C#|C|Go|Rust|Scala|Kotlin|Swift|Ruby|PHP|Perl|R|MATLAB|Objective-C|SQL|NoSQL|Bash|HTML|CSS
|React|Angular|Vue|Next.js|Node.js|Django|Flask|FastAPI|Spring Boot|Rails|.NET|GraphQL|REST|gRPC|AWS|Azure|GCP|Docker|Kubernetes|Terraform|Ansible
|Jenkins|GitHub Actions|CI/CD|Git|Linux|Unix|Kafka|Spark|Hadoop|Airflow|Flink|dbt|Snowflake|Databricks|BigQuery|Redshift|PostgreSQL|MySQL|MongoDB
|Redis|Cassandra|DynamoDB|Elasticsearch|PyTorch|TensorFlow|JAX|Keras|scikit-learn|pandas|NumPy|CUDA|LLMs|RAG|computer vision|NLP
|reinforcement learning|deep learning|machine learning|MLOps|distributed systems|microservices|operating systems|networking|cryptography|threat modeling
|penetration testing|embedded systems|firmware|RTOS|Verilog|FPGA|robotics|ROS|Android|iOS|Unity|Unreal|OpenGL|Tableau|Power BI|Excel|Figma
|A/B testing|statistics|data structures|algorithms|compilers|observability|Prometheus|Grafana|Playwright|Selenium""".replace("\n", "").split("|")
WORDS = {"C", "R", "Go", "Swift", "Spark", "Unity", "Ruby", "Rust", "Excel", "Flask", "Keras", "Git", "Rails", "REST", "Spring Boot"}  # also plain English
SOFTWARE = re.compile(r"\b(software|swe|sde|engineer\w*|developer|ml|mle|ai|aiml|infrastructure|systems|data|security|research)\b", re.I)
STRONG, PART = 57, 38  # out of 100, see score()
SHOWN = ("Type", "Where you work", "Pay", "Starts", "Experience", "Apply by")  # on a role's card

# What a sentence says about visas. "US" stands for every way of writing it, and a sentence that fits none of these says nothing.
VISAS = r"(?:visas?|H-?1B|immigration|green cards?|work (?:authori[sz]ation|permits?))"
CITIZEN = r"\bUS[ -](?:citizen(?:s|ship)?|persons?|nationals?)\b(?! status or)"
CLEARANCE = r"(?:\b(?:security|secret|TS|SCI|DoD|DOE|government|federal|polygraph) clearances?\b|\bTS/SCI\b)"
# Not about this job's visas, or not a firm answer.
OTHER = re.compile(r"[?:]\s*$|\b(?:if|whether|unless)\b|with(?: or |/)without|case[- ]by[- ]case|guarantee|depend(?:s|ing|ent)\b|exception|not (?:only|all|every)\b|(?:for|in) (?:every|some|certain|select)\b|"
                   r"\b(?:may|might|could)\b(?! (?:now|need|require))|hesitate|affect|impact|prefer|desir|\bideal|\bplus\b|nice to have|bonus|encouraged|sponsor\w* are welcome|citizenship status|equal opportunity|protected|"
                   r"\bno (?:limit|cap)\b|\bno (?:\w+ )?sponsorship (?:is )?(?:needed|required|necessary)|\bintern.*\bfull-time (?:employees|staff|hires|roles|positions)|\b(?:some|other|certain) (?:roles|positions|jobs|teams|programs|projects|candidates)\b|"
                   r"\bICD\b|\bevents?\b|sports|\bbrands?\b|marketing|sponsor\w* (?:\w+ )?clearance|\b(?:UK|EU|Canada|Canadian|Europe\w*|Germany|Ireland|India|Singapore|Australia)\b", re.I)
REFUSED = re.compile(r"(?:\b(?:not|cannot|unable|never|no|without|neither|nor)|n't)\b(?:(?!\bwe\b|\band (?:sponsor|offer|provide))[^.;]){0,70}(?<!executive )(?<!project )(?<!business )(?<!study )\bsponsor(?:ing|ship)?\b|"
                     r"\bsponsor(?:ing|ship)?\b[^.;]{0,90}(?:\b(?:not|cannot)|n't) (?:\w+ ){0,3}?(?:available|offered|provided?|considered|eligible|supported|possible|accepted|granted|extended|an option|apply)\b|"
                     r"\bsponsorship\b[^.;:]{0,40}(?:\bunavailable\b|: ?(?:no|none|not \w+)\b)", re.I)
STUDENT = r"\b(?:CPT|(?-i:OPT)(?! (?:in|out)\b))\b"  # work an F-1 student may do without a sponsor
NO_STUDENTS = re.compile(rf"(?:\b(?:not|cannot|unable|no)|n't)\b(?:(?!\bwe\b)[^.;]){{0,50}}\b(?:accept|consider|hire|support|eligible)\w*\b(?:(?!\bwe\b)[^.;]){{0,50}}(?:{STUDENT}|\bF-?1\b|\bH-?1B\b)|"
                         rf"{STUDENT}[^.;]{{0,50}}(?:\bnot|n't) (?:\w+ ){{0,2}}?(?:accepted|considered|supported|eligible)\b", re.I)
STUDENTS = re.compile(rf"{STUDENT}[^.;]{{0,50}}\b(?:accepted|welcome|considered|supported|eligible|okay|ok)\b|\b(?:accept|welcome|support|consider|open to)(?:s|ing)?\b[^.;]{{0,50}}{STUDENT}", re.I)
OFFERED = re.compile(rf"\b(?:we|company)(?:'ll| will| can| do| also| currently| gladly| happily| (?:are|is) (?:able|happy|willing|open) to)* sponsor\b[^.;]{{0,60}}\b{VISAS}|"
                     rf"\b(?:offer|provid|support)(?:s|es?|ing)?\b[^.;]{{0,60}}\b{VISAS}[^.;]{{0,30}}\bsponsorship\b|"
                     rf"\b{VISAS}[^.;]{{0,30}}\bsponsorship\b[^.;]{{0,30}}(?:\b(?:available|offered|provided|supported)\b|: ?yes\b)|"
                     rf"\b(?:role|position|job|internship) is eligible for [^.;]{{0,30}}\b{VISAS}[^.;]{{0,20}}\bsponsorship\b", re.I)
NOT = re.compile(r"\b(?:no|not|none|cannot|without|unable|never|neither|nor|n/a)\b|n't\b", re.I)
MUST = r"(?:\bmust\b|\brequir\w*|\bneeds? to be\b|\bonly\b|\bmandatory\b|\b(?:limited|restricted) to\b)"
CITIZENS = re.compile(rf"{MUST}[^.;]{{0,80}}{CITIZEN}|{CITIZEN}[^.;]{{0,60}}{MUST}", re.I)  # "US citizen" alone is often a choice on the form
CLEARED = re.compile(rf"(?:{MUST}|\b(?:ability|able|eligib\w+) (?:to|for)\b)[^.;]{{0,90}}{CLEARANCE}|{CLEARANCE}[^.;]{{0,60}}{MUST}", re.I)
OTHERS_TOO = re.compile(r"\b(?:or|and) (?:those|anyone|others|individuals)\b|\bor\b[^.;]{0,150}(?:authori[sz]|licen[sc]e|visa|work permit|(?:eligible|allowed|permitted) to work|\bF-?1\b)|\b(?:platform|tools|customers?|clients?|users?|teams) (?:that|who|need|requir|only)|\bverify\b", re.I)
EXPORT = re.compile(r"(?:\b(?:or|able|eligible|ability|may|if|subject to)\b[^.;]{0,120}\b(?:obtain\w*|appl(?:y|ying) for|receiv\w+|grant\w*)\b[^.;]{0,80}\b(?:licen[sc]\w*|authori[sz]\w*)|export (?:licen[sc]e|authori[sz]ation))", re.I)


def names(term, text):
    """Whether the text means this skill. A word that's also English counts only with its capital and inside a list."""
    if any(has(a, text) for a in ALIKE.get(term, [])):
        return True
    if term in WORDS:
        one = re.escape(term)
        return re.search(rf"(?:[,/(:]\s*|\b(?:and|or|in|with|using|like)\s+){one}(?=\s*[,/);.\n]|\s+(?:and|or)\b|$)|(?:^|\n)[-•\s]*{one}(?=\s*[,/])", text) is not None
    return has(term, text)


@lru_cache(maxsize=2)
def _mine(texts):
    """{resume: its text} and every skill on the resumes' skills lines."""
    skills = {}
    for tex in dict(texts).values():
        for line in engine.parse(tex):
            if line.section == "Technical Skills":
                for item in re.split(r"[,;()]", plain(line.raw).partition(":")[2]):
                    parts = [item] + [p for p in item.split("/") if "/" in item and len(p.strip()) > 3]
                    skills.update({p.strip().casefold(): p.strip() for p in parts if 1 < len(p.strip()) < 40})
    return {b: "\n".join(plain(l.raw) for l in engine.parse(t)) for b, t in texts}, list(skills.values())


def mine():
    return _mine(tuple(engine.bases().items()))


def asked(text):
    """The skills a posting names."""
    known = {c.casefold(): c for c in COMMON}
    return [t for t in {**{s.casefold(): s for s in mine()[1]}, **known}.values() if names(t, text)]


def _sentences(text):
    for line in text.replace("’", "'").split("\n"):
        for s in re.split(r"(?<![A-Z]\.)(?<=[.!?])\s+(?=[A-Z(])", details.BULLET.sub("", line.strip())):  # as details.facts does
            yield re.sub(r"\b(?:U\. ?S\.(?: ?A\.)?|USA\b|United States(?: of America)?)", "US", s)


def _says(sentence, export=False, extra=False):
    """"no", "yes" or "" for one sentence. export: the posting lets others apply for a licence. extra: it's in a list of what's preferred."""
    if len(sentence) > 700 or details.NOT_VISA.search(sentence):
        return ""
    if not extra and not OTHERS_TOO.search(sentence):
        for part in sentence.split(";"):
            if not OTHER.search(part) and not NOT.search(part) and (CLEARED.search(part) or not export and CITIZENS.search(part)):
                return "no"
    if OTHER.search(sentence):
        return ""
    said = {"no" if REFUSED.search(part) or NO_STUDENTS.search(part) else "yes" if (OFFERED.search(part) or STUDENTS.search(part)) and not NOT.search(part) else "" for part in re.split(r";|\bbut\b|\bhowever\b", sentence)} - {""}
    return said.pop() if len(said) == 1 else ""


def visa(text):
    """"no" if the posting rules out sponsorship or needs a US citizen, "yes" if it offers it or takes CPT or OPT, "" if it's silent or unclear.
    A wrong "no" costs someone a job they could have had, so any doubt is ""."""
    extras = {l for s in details.sections(text) if s["title"] == "Preferred" for l in s["lines"]}
    export = any(map(EXPORT.search, _sentences(text)))
    said = {_says(s, export, line in extras) for line in text.split("\n") for s in _sentences(line)} - {""}
    if "no" in said and any(STUDENTS.search(s) and not NO_STUDENTS.search(s) for s in _sentences(text)):
        return ""  # an F-1 student can still apply
    return said.pop() if len(said) == 1 else ""


def once(roles):
    """Each job once. Two lists can lead to the same employer's page; the one that linked straight to it stays."""
    seen, out = set(), []
    for r in sorted(roles, key=lambda r: bool(r.get("page"))):
        key = tracker.clean(r["url"]).casefold()
        if key not in seen:
            seen.add(key)
            out.append(r)
    keep = set(map(id, out))
    return [r for r in roles if id(r) in keep]


def look(role):
    """Read a new role's posting. Returns what to keep about it, or None to try again later. The posting itself goes into the store, for when it's opened."""
    page = postings.page(role["url"], browser=True)
    if page.get("why") in ("busy", "down") and not page.get("exact"):
        return None
    store.put(role["url"], page)
    exact = page.get("exact")
    body = exact["description"] if exact else page["text"]
    place = re.match(r"Location: ([^\n]+)", body)
    found = asked(body) if len(body) >= 300 else []
    told = {f["name"]: f["value"][:60] for f in details.facts(body, role.get("title", ""), exact and exact.get("given")) if f["name"] in SHOWN}
    return {"asked": found, "place": place[1][:120] if exact and place else "", **({"visa": visa(body), "facts": told} if body else {})}


@lru_cache(maxsize=2000)
def _on(term, texts):
    """The resumes that show a skill. The same few hundred skills come up in every posting."""
    return [b for b, body in _mine(texts)[0].items() if names(term, body) or has(term, body)]


def score(have, asked):
    """Out of 100. Every posting starts from half, and each skill it names moves it: having 3 of 3 says less than having 12 of 12, so it's 80 and not 100."""
    return round(100 * (have + 1) / (asked + 2))


def rate(role, own=None):
    """{"score" and "fit": strong|part|weak|"" when there's too little to go on, "have", "missing", "base", "closest"} for a role that's been looked at.
    closest: how much of what it names is on the one resume that shows the most of it, out of 100.
    own: the resumes, when rating many roles, so they're read from disk once."""
    terms, own = (role.get("look") or {}).get("asked", []), own or tuple(engine.bases().items())
    by_base = {b: [t for t in terms if b in _on(t, own)] for b, _ in own}
    have = [t for t in terms if any(t in own for own in by_base.values())]
    if len(terms) < 3:
        return {"fit": "", "score": None, "have": [], "missing": [], "base": "", "closest": None}
    points, most = score(len(have), len(terms)), max(map(len, by_base.values()))
    closest = [b for b, own in by_base.items() if len(own) == most]
    return {"fit": "strong" if points >= STRONG else "part" if points >= PART else "weak", "score": points, "have": have,
            "missing": [t for t in terms if t not in have], "base": closest[0] if len(closest) == 1 else "", "closest": round(100 * most / len(terms))}


def wanted(role, rating, prefs):
    """Whether a new role is worth a notification. A partial match, or one that couldn't be read, is judged by its title."""
    text = " ".join([role["title"], role["note"], (role.get("look") or {}).get("place", "")])
    listed = lambda key: [w.strip() for w in str(prefs.get(key, "")).split(",") if w.strip()]
    if any(has(w, text) for w in listed("never")) or listed("only") and not any(has(w, text) for w in listed("only")):
        return False
    return bool(prefs.get("all")) or rating["fit"] == "strong" or rating["fit"] != "weak" and bool(SOFTWARE.search(role["title"]))
