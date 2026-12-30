"""How well a job fits you, judged the way someone screening applications would: skills, kind of work, experience and education, and whatever rules you out.
No AI: this runs every few minutes, and each number can be traced to a line in the posting and a line about you.
wants() reads a posting once. person() reads you. rate() compares the two."""
import re
from datetime import date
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
|A/B testing|statistics|data structures|algorithms|compilers|observability|Prometheus|Grafana|Playwright|Selenium|object-oriented programming|vector databases
|prompt engineering|LangChain|OpenCV|JSON|Postman|ASP.NET|VB.NET|Looker|SAS|VBA|ServiceNow|Salesforce|SAP|CAD|SolidWorks|AutoCAD|GIS|Simulink|LabVIEW|PLC|Power Apps|Power Automate""".replace("\n", "").split("|")
WORDS = {"C", "R", "Go", "Swift", "Spark", "Unity", "Ruby", "Rust", "Excel", "Flask", "Keras", "Git", "Rails", "REST", "Spring Boot"}  # also plain English
SOFTWARE = re.compile(r"\b(software|swe|sde|engineer\w*|developer|ml|mle|ai|aiml|infrastructure|systems|data|security|research)\b", re.I)
VERSION = 3  # of what wants() keeps. Raise it when that changes, and older roles are read again
WEIGHTS = {"Skills": 50, "Kind of work": 20, "Experience": 15, "Education": 15}  # each part's share of the 100 points
STRONG, PART = 70, 55  # out of 100, set by reading 44 real postings and rating them by hand first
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
NO_STUDENTS = re.compile(rf"(?:\b(?:not|cannot|unable|no)|n't)\b(?:(?!\bwe\b)[^.;]){{0,50}}\b(?:accept|consider|hire|employ|support|eligible|offer)\w*\b(?:(?!\bwe\b)[^.;]){{0,50}}(?:{STUDENT}|\bF-?1\b|\bH-?1B\b)|"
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


# Someone who has shown one of these has shown the skill, whatever word the posting uses.
SHOWS = {"SQL": ["PostgreSQL", "MySQL", "PL/SQL"], "NoSQL": ["MongoDB", "DynamoDB", "Cassandra", "Redis"], "JavaScript": ["TypeScript", "React", "Node.js"], "CI/CD": ["Jenkins", "GitHub Actions"], "Git": ["GitHub", "GitLab"],
         "Unix": ["Linux"], "Linux": ["RHEL", "Ubuntu"], "Bash": ["Shell"], "JSON": ["REST"], "object-oriented programming": ["Java", "C++", "C#", "Python", "Kotlin"], "vector databases": ["pgvector", "Pinecone", "Milvus", "vector search"],
         "LLMs": ["LangChain", "LangGraph", "RAG"], "machine learning": ["scikit-learn", "XGBoost", "PyTorch", "TensorFlow"], "deep learning": ["PyTorch", "TensorFlow", "Keras"], "microservices": ["gRPC", "Kafka"]}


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


def reading(text, title, given=None):
    """All that's kept about a posting, read the same way wherever it's opened, so a job's percentage doesn't depend on where you look. title: the role, without the company.
    shortcut: a page Claude had to tidy up first can still differ by a few points, since the lists go by the page itself. Read the tidied text there too if that ever shows."""
    told = {f["name"]: f["value"][:60] for f in details.facts(text, title, given) if f["name"] in SHOWN}
    return {**wants(text, title, told.get("Type", "")), **({"visa": visa(text), "facts": told} if text else {})}


def role_of(title):
    """A list writes "Company: Role"."""
    return title.partition(": ")[2] or title


def look(role):
    """Read a new role's posting. Returns what to keep about it, or None to try again later. The posting itself goes into the store, for when it's opened."""
    kept = role.get("look") and store.get(role["url"])  # read before, so there's no need to ask the site again
    page = kept and kept["page"] or postings.page(role["url"], browser=True)
    if page.get("why") in ("busy", "down") and not page.get("exact"):
        return None
    if not (kept and kept["page"]):
        store.put(role["url"], page)
    exact = page.get("exact")
    body = exact["description"] if exact else page["text"]
    if len(body) < 300 and role.get("look"):  # closed, or behind a login by now: what was read before is better
        return {**role["look"], "v": VERSION}
    place = re.match(r"Location: ([^\n]+)", body)
    return {**reading(body, role_of(role.get("title", "")), exact and exact.get("given")), "place": place[1][:120] if exact and place else ""}


# ---- what a posting wants ----

EITHER = re.compile(r"\b(?:or|such as|like|similar|either|(?:one|any|some) (?:or more )?of|at least one)\b|\be\.?g\b", re.I)  # one from the list will do
EXTRA = re.compile(r"\b(?:plus|preferred|preferably|nice to have|bonus|ideally|desired|desirable|beneficial|advantage\w*|asset)\b", re.I)
SOCIAL = re.compile(r"professional|events?\b|mentor|social|peers|leaders", re.I)  # "networking" that isn't about computers
INTERN = re.compile(r"\b(?:intern(?:ship)?s?|co-?op|apprentic\w*)\b", re.I)
ENTRY = re.compile(r"\b(?:new grad\w*|graduate|entry[- ]level|early[- ]career|junior|associate|university)\b", re.I)
LEVELS = ((8, re.compile(r"\b(?:staff|principal|director|head of|vp|architect|manager)\b", re.I)), (5, re.compile(r"\b(?:senior|sr\.?|lead)\b|\b(?:III|IV|V)\b", re.I)), (2, re.compile(r"\bII\b|\b(?:engineer|developer) 2\b", re.I)))
DEGREES = ((4, re.compile(r"\b(?:ph\.? ?d|doctora\w+|doctoral)\b", re.I)), (3, re.compile(r"\b(?:master'?s?(?: degree)?|m\.?s\.?c?|m\.?eng|m\.?tech|mba|graduate (?:degree|student|program)|advanced degree)\b(?! (?:office|excel|teams|word|365))", re.I)),
           (2, re.compile(r"\b(?:bachelor'?s?|b\.?s\.?c?|b\.e|(?-i:BE)|b\.?eng|b\.?tech|undergrad\w*|four[- ]year degree|college (?:degree|student)|university degree)\b", re.I)), (1, re.compile(r"\bassociate'?s?(?:'s)? degree\b", re.I)))
COMPUTING = re.compile(r"comput(?:er|ing)|software|informati(?:on|cs)|data (?:science|analytics|engineering)|artificial intelligence|(?:machine|deep) learning|\bIT\b|\bSTEM\b|\bCS\b|(?:similar|related|relevant) (?:technical|coding|scientific|quantitative) |technical (?:field|discipline|degree)|"
                       r"(?<!mechanical )(?<!electrical )(?<!civil )(?<!chemical )(?<!industrial )(?<!optical )(?<!aerospace )(?<!photonics )(?<!related )\bengineering(?! (?:physics|team|manager|workflows))", re.I)
FIELDS = re.compile(rf"\b(?:major\w*|degree|program|bachelor'?s?|master'?s?|b\.?s\.?|m\.?s\.?|ph\.?d\.?)\b(?:(?!experience|combination)[^.,;]){{0,30}}?\b(?:in|of)\b (?!good|the\b|an?\b|related|relevant|working|education|study|internship|students|your\b|their\b|progress|which|spring|summer|fall|{details.MONTH}|20\d\d)", re.I)
YEARS = re.compile(r"\b(\d{1,2})\s?\+?(?:\s?(?:-|–|to)\s?\d{1,2}\s?\+?)?\s?(?:years?|yrs)\b|\b(one|two|three|four|five|six|seven|eight|ten)(?: or more| \(\d+\))? years\b", re.I)
NUMBERS = {w: n for n, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
TIME = re.compile(rf"\b(?:(?P<m>{details.MONTH})|(?P<s>spring|summer|fall|autumn|winter))?,? ?(?:of )?(?P<y>20[2-4]\d)\b", re.I)
GRADUATES = re.compile(r"\bgraduat(?:ing|ion)\b|\b(?:will|to|must|should|you) graduate\b|\bgraduate (?:in|by|between|before|after)\b", re.I)  # not "graduate program", or "undergraduate"
SEASONS = {"winter": (1, 3), "spring": (1, 6), "summer": (5, 8), "fall": (8, 12), "autumn": (8, 12)}

# The kinds of work a title can mean. Every one that fits counts, so "ML Infrastructure" is both.
KINDS = {
    "security": r"\bsecurity\b|cyber\w*|cryptograph\w*|penetration", "machine learning": r"\b(?:ai|ml|llms?|genai|nlp|mlops|aiml)\b|ai/ml|machine learning|artificial intelligence|deep learning|computer vision|reinforcement|agentic|applied scientist",
    "data engineering": r"\bdata (?:engineer\w*|platform|pipeline\w*|infrastructure|warehous\w*)|\betl\b|\bdatabase|analytics engineer", "data science": r"data scien\w+|\bquant\w*|statistic\w*|scientific computing|computational",
    "analytics": r"\banaly(?:st|tics)\b|business intelligence|\bBI\b|\breporting\b", "mobile": r"\b(?:mobile|ios|android)\b", "front end": r"front[- ]?end|\bui\b|\bweb\b", "back end": r"back[- ]?end|\bapis?\b|server[- ]side", "full stack": r"full[- ]?stack",
    "infrastructure": r"\b(?:devops|sre|site reliability|infrastructure|platform|cloud|systems? (?:engineer|admin\w*)|network(?:ing)?|reliability|linux|kubernetes|distributed systems)\b", "embedded and hardware": r"embedded|firmware|robot\w*|hardware|electronics?|fpga|\brtl\b|asic|electrical|controls|radar|silicon|\brf\b|microwave|photonic\w*",
    "testing": r"\b(?:qa|sdet|test(?:ing)?|quality (?:assurance|engineer\w*))\b", "business systems": r"\b(?:servicenow|sap|salesforce|erp|crm|help ?desk|it support|technical support|desktop)\b",
    "software": r"\b(?:software|swe|sde|sdlc|developer|programmer|programming|development engineer|application(?:s)? (?:engineer|develop\w*)|forward deployed)\b"}
KINDS = {k: re.compile(p, re.I) for k, p in KINDS.items()}
ELSEWHERE = re.compile(r"\b(?:sales|marketing|account (?:manager|executive)|recruit\w*|human resources|finance|financial|legal|accounting|mechanical|civil|chemical|propulsion|manufacturing|industrial|supply chain|biolog\w*|clinical|nurs\w*|"
                       r"geospatial|gis|environmental|water|utilit\w+|sustainability|agronom\w*|structural|material\w*|optical|econom\w*|policy|communications?|customer (?:service|success)|merchandis\w*|procurement|logistics|maintenance|aerospace|physics|chemist\w*|pharma\w*|quality systems)\b", re.I)
# How much one kind of work prepares you for another. What isn't here is .35, or 0 for work outside software.
NEAR = {frozenset(k.split("|")): n for n, ks in {
    .9: ("back end|full stack", "front end|full stack", "software|back end", "software|full stack"),
    .8: ("software|front end", "software|infrastructure", "back end|infrastructure", "data engineering|back end", "software|data engineering", "software|testing", "machine learning|data science", "data science|analytics", "software|machine learning"),
    .65: ("data engineering|infrastructure", "data engineering|machine learning", "data engineering|analytics", "data engineering|data science", "software|mobile", "front end|mobile", "infrastructure|security", "back end|machine learning", "back end|testing", "full stack|testing", "full stack|mobile", "software|business systems", "software|security"),
    .5: ("software|embedded and hardware", "software|data science", "software|analytics", "machine learning|analytics", "infrastructure|testing", "back end|security", "data engineering|business systems")}.items() for k in ks}
SIGNS = {"machine learning": ["LLMs", "RAG", "PyTorch", "TensorFlow", "scikit-learn", "XGBoost", "LangGraph", "LangChain", "machine learning", "NLP"], "front end": ["React", "Next.js", "TypeScript", "Vue", "Angular", "CSS"],
         "back end": ["FastAPI", "Node.js", "Spring Boot", "Django", "Flask", "REST", "PostgreSQL", "gRPC", "Redis"], "infrastructure": ["Kubernetes", "Docker", "Terraform", "AWS", "Linux", "CI/CD", "Ansible"],
         "data engineering": ["Spark", "Airflow", "Kafka", "ETL", "dbt", "Snowflake", "SQL"], "mobile": ["Swift", "Kotlin", "Android", "iOS", "React Native"], "embedded and hardware": ["C++", "RTOS", "firmware", "FPGA", "Verilog", "ROS"]}


def kinds(title):
    """The kinds of work a job title means, "other" for one outside software, [] if it doesn't say."""
    found = [k for k, p in KINDS.items() if p.search(title)]
    if ELSEWHERE.search(title) and not set(found) & {"software", "machine learning", "data engineering", "data science", "full stack", "back end", "front end"}:
        return ["other"]
    if re.search(r"\b(?:sales|marketing|recruit\w*|account)\b", title, re.I):
        return ["other"]
    return [k for k in found if k != "software"] or found


def _spans(text):
    """(first month, last month) of each date in the text, as year * 12 + month."""
    for m in TIME.finditer(text):
        year = int(m["y"]) * 12
        a, b = SEASONS[m["s"].lower()] if m["s"] else (MONTHS.index(m["m"][:3].lower()) + 1,) * 2 if m["m"] else (1, 12)
        yield year + a, year + b


def _window(sentence):
    """(earliest, latest) graduation a posting takes, None where it's open. None if that isn't plain."""
    if not GRADUATES.search(sentence) or EXTRA.search(sentence):
        return None
    sentence = re.sub(rf"\b({details.MONTH}|spring|summer|fall|autumn|winter)( ?(?:and|to|through|or|-|–|/) ?)(?={details.MONTH}|spring|summer|fall|autumn|winter)(\w+\.?,? (20\d\d))", r"\1 \4\2\3", sentence, flags=re.I)  # "January and December 2027"
    spans = list(_spans(sentence[GRADUATES.search(sentence).start():])) or list(_spans(sentence))
    if len(spans) == 2 and re.search(r"between|from|\bto\b|-|–|\band\b|\bor\b", sentence, re.I) and spans[0][0] <= spans[1][1]:
        return spans[0][0], spans[1][1]
    if len(spans) != 1:
        return None
    if re.search(r"or (?:later|after|beyond)|\bafter\b|no (?:earlier|sooner)|\bbeyond\b", sentence, re.I):
        return spans[0][0], None
    if re.search(r"\bby\b|\bbefore\b|no later|or (?:earlier|sooner|before)", sentence, re.I):
        return None, spans[0][1]
    return spans[0]


def _found(sentence):
    """The skills a sentence names, each once: "REST APIs" and "REST" are one."""
    if re.search(r"\bcookies?\b", sentence, re.I):
        return []
    school = any(p.search(sentence) for _, p in DEGREES) or re.search(r"(?:fields|majors) include", sentence, re.I)  # there, "statistics" is a field of study
    all_ = [t for t in asked(sentence) if not (t == "networking" and SOCIAL.search(sentence) or t == "statistics" and school)]
    return [t for t in all_ if not any(o != t and len(o) < len(t) and has(o, t) for o in all_)]


def wants(text, title="", kind=""):
    """title: the role, without the company, whose name can sound like work ("Quantum Space"). kind: the job type, if it's known. What a posting asks for, in a form that's quick to compare. Nothing here depends on who reads it, except that skills on your resumes are looked for too."""
    parts = details.sections(text)
    named = {s["title"]: s["lines"] for s in parts}
    core = [(3, named.get("Required", [])), (1, named.get("Preferred", [])), (2, named.get("What you'll do", []))]
    if not named.get("Required") or sum(len(_found(l)) for _, ls in core for l in ls) < 3:
        core = core * bool(parts) + [(2, named.get("Rest of the posting", []) if parts else text.split("\n"))]
    must, needs, single = [], [], {}
    for weight, lines in core:
        for s in (s for line in lines for s in _sentences(line)):
            w = 1 if EXTRA.search(s) else weight
            must += [s] * (w > 1)
            for clause in re.split(r";| as well as | along with | in addition to ", s):
                if not (terms := _found(clause)):
                    continue
                if len(terms) > 1 and EITHER.search(clause):
                    needs.append([w, terms])
                else:
                    for t in terms:
                        single[t] = max(w, single.get(t, 0))
    # A skill asked for by itself isn't also one of several.
    groups = {}
    for w, terms in needs:
        if not any(t in single for t in terms):
            groups[tuple(sorted(terms))] = max(w, groups.get(tuple(sorted(terms)), 0))
    needs = [[w, [t]] for t, w in single.items()] + [[w, list(ts)] for ts, w in groups.items()]
    whole = must if named.get("Required") else [s for line in text.split("\n") for s in _sentences(line) if not EXTRA.search(s)]
    intern = bool(INTERN.search(f"{title} {kind}"))
    years = [int(m[1]) if m[1] else NUMBERS[m[2].lower()] for s in whole if not details.NOT_OURS.search(s) and "in lieu" not in s for m in [YEARS.search(s)] if m and re.search(r"experience|writing code|coding|programming|professional", s, re.I) and not re.search(r"less than|up to|fewer|internship program|\bage\b", s, re.I)]
    years = [n for n in years if n <= 15]  # more than that is the company's own history
    asks = min(years) if years else next((n for n, p in LEVELS if p.search(title)), None) if not intern else None
    school = [s for s in whole if len(s) < 700 and any(p.search(s) for _, p in DEGREES) and not re.search(r"not (?:be )?required|in lieu|tuition|benefit|colleagues|our team", s, re.I)]
    levels = [min(n for n, p in DEGREES if p.search(s)) for s in school]
    said = [s for s in school if FIELDS.search(s)]
    windows = [w for s in whole + school for w in [_window(s)] if w]
    return {"v": VERSION, "asked": list(dict.fromkeys(t for _, ts in needs for t in ts)), "needs": needs, "kinds": kinds(title), "intern": intern, "part_time": bool(re.search(r"part[- ]time", f"{title} {kind}", re.I)), "entry": bool(ENTRY.search(title)), "years": asks,
            "degree": min(levels) if levels else None, "or_work": any(re.search(r"equivalent|or \d", s, re.I) for s in school), "undergrad": any(re.search(r"\bundergraduates?\b", s, re.I) and not re.search(r"\bgraduate|master|completed|\bif\b", s, re.I) for s in school),
            "field": bool(any(COMPUTING.search(s) for s in said)) if said else None, "window": windows[0] if len(set(windows)) == 1 else None, "cohort": next((int(m[1]) for m in [re.search(r"\b(?:new )?grad\w*\b\D{0,12}(20\d\d)|\b(20\d\d) (?:new )?grad", title, re.I)] if m and m[1]), None),
            "citizen": _citizen(text)}


def _citizen(text):
    """Why someone on a visa can't take it at all: "citizen" or "students", else ""."""
    export, extras = any(map(EXPORT.search, _sentences(text))), {l for s in details.sections(text) if s["title"] == "Preferred" for l in s["lines"]}
    for line in text.split("\n"):
        for s in _sentences(line):
            if line not in extras and len(s) < 700 and not details.NOT_VISA.search(s):
                if NO_STUDENTS.search(s):
                    return "students"
                if not OTHERS_TOO.search(s) and any(not OTHER.search(p) and not NOT.search(p) and (CLEARED.search(p) or not export and CITIZENS.search(p)) for p in s.split(";")):
                    return "citizen"
    return ""


# ---- you ----

def years(saved):
    """Years of experience: what you wrote under Answers, or the time in the jobs there, with overlaps counted once. None if neither says."""
    if said := re.search(r"\d+(?:\.\d+)?", saved.get("values", {}).get("years", "")):
        return float(said[0])
    when = lambda text: (int(m[2]) * 12 + int(m[1])) if (m := re.search(r"\b(\d{1,2})/(\d{4})\b", text or "")) else None
    today, total, end = date.today().year * 12 + date.today().month, 0, 0
    for a, b in sorted((a, when(j.get("to")) or today) for j in saved.get("jobs", []) if (a := when(j.get("from")))):
        total, end = total + max(0, b - max(a, end)), max(b, end)
    return round(total / 12, 1) if total else None


def person(saved):
    """What Answers says that a posting can ask about. Anything it doesn't say is None, and then it's never held against you."""
    values, schools = saved.get("values", {}), [s for s in saved.get("schools", []) if s.get("degree")]
    if not schools and values.get("degree"):
        schools = [{"degree": values["degree"], "major": values.get("major", ""), "to": values.get("graduates", "")}]
    level = lambda t: next((n for n, p in DEGREES if p.search(t)), None)
    end = lambda s: int(m[2]) * 12 + int(m[1]) if (m := re.search(r"\b(\d{1,2})/(\d{4})\b", s.get("to", ""))) else max((b for _, b in _spans(s.get("to", ""))), default=None)
    known = [(level(s["degree"]) or 0, end(s), s.get("major", "")) for s in schools]
    said = lambda k: {"yes": True, "no": False}.get(str(values.get(k, "")).strip().lower())
    return {"years": years(saved), "degree": max((n for n, *_ in known), default=0) or None, "graduates": max((e for _, e, _ in known if e), default=None), "computing": any(COMPUTING.search(m) for *_, m in known) if any(m for *_, m in known) else None,
            "sponsor": said("sponsorship"), "working": any(j.get("from") and not j.get("to") for j in saved.get("jobs", []))}


@lru_cache(maxsize=8)
def _titles(texts):
    """The kinds of work on your resumes: 1 for one in a job's title, .85 for one that your work and projects show at least three skills of."""
    out, lines = {}, [l for _, t in texts for l in engine.parse(t)]
    for l in lines:
        if l.section == "Experience":
            hits = [k for k, p in KINDS.items() if p.search(l.group)]
            out.update({k: 1 for k in hits})
    for kind, skills in SIGNS.items():
        if kind not in out and sum(_shown(t, texts)[0] == 1 for t in skills) >= 3:
            out[kind] = .85
    return out


@lru_cache(maxsize=4000)
def _shown(term, texts):
    """(1 if work or a project shows the skill, .5 if it's only listed, 0 if it's nowhere, [the resumes that have it]). The resume score counts the same way."""
    best, where = 0, []
    for name, tex in texts:
        told, listed = _halves(tex)
        for t in [term, *SHOWS.get(term, [])]:
            if names(t, told) or has(t, told):
                best = 1
            elif names(t, listed) or has(t, listed):
                best = max(best, .5)
            else:
                continue
            where.append(name)
            break
    return best, where


@lru_cache(maxsize=16)
def _halves(tex):
    told, listed = [], []
    for l in engine.parse(tex):
        (listed if l.section in ("Technical Skills", "Education", "Summary") else told).append(plain(l.raw))
    return "\n".join(told), "\n".join(listed)


# ---- the two compared ----

def _month(n):
    return f"{date(2000, (n - 1) % 12 + 1, 1):%B} {(n - 1) // 12}"


def _skills(needs, own):
    """(0 to 1, have, missing, only listed). Three required skills say more than one, so a short list is pulled towards the middle."""
    got = total = 0
    have, missing, thin = [], [], []
    for w, terms in needs:
        level = {t: _shown(t, own)[0] for t in terms}
        best = max(level.values())
        got, total = got + w * best, total + w
        have += [t for t in terms if level[t]]
        thin += [t for t in terms if level[t] == .5 == best]
        if not best:
            missing.append((w, " or ".join(terms[:3])))
    once_ = lambda ts: list(dict.fromkeys(ts))
    return (got + 2) / (total + 4), once_(have), once_(t for _, t in sorted(missing, key=lambda m: -m[0])), once_(thin)


def _closeness(role, mine):
    if role == ["other"]:
        return 0
    return sum(max((n * (1 if k == m else NEAR.get(frozenset((k, m)), .35)) for m, n in mine.items()), default=0) for k in role) / len(role)


def rate(role, own=None, me=None):
    """{"score", "fit": strong|part|weak|"" when the posting says too little, "have", "missing", "thin", "base", "closest", "parts", "blockers", "warnings"}.
    Each part is worth its share of 100. One the posting or your answers don't mention counts half, so a posting that says nothing can't come out on top.
    Something that rules you out isn't averaged in: it holds the whole score down to a weak match, and says why.
    own: the resumes, when rating many roles, so they're read from disk once. me: person()."""
    look_, own, me = role.get("look") or {}, own or tuple(engine.bases().items()), me or {}
    if "needs" not in look_:  # read before there was more to go on than the skills it names
        title = role_of(role.get("title", ""))
        look_ = {"needs": [[2, [t]] for t in look_.get("asked", [])], "kinds": kinds(title), "intern": bool(INTERN.search(title)), "years": None if INTERN.search(title) else next((n for n, p in LEVELS if p.search(title)), None), **look_}
    needs, blockers, warnings, now = look_["needs"], [], [], date.today().year * 12 + date.today().month
    skill, have, missing, thin = _skills(needs, own)
    parts = []

    def part(name, value, note):
        parts.append({"name": name, "score": None if value is None else round(100 * value), "points": round(WEIGHTS[name] * (.5 if value is None else value)), "weight": WEIGHTS[name], "note": note})
    part("Skills", skill if needs else None, f"{len(have)} of {len(have) + len(missing)} shown" + (f", {len(thin)} only in a list" if thin else "") if needs else "It names none")

    mine, theirs = _titles(own), look_["kinds"]
    close = _closeness(theirs, mine) if theirs else None
    part("Kind of work", close, "The title doesn't say" if close is None else "Outside software" if theirs == ["other"] else f"{' and '.join(theirs)}: " .capitalize() + ("you've done this" if close >= .95 else "close to your work" if close >= .7 else "some overlap" if close >= .5 else "new to you"))

    asks, has_, done = look_.get("years"), me.get("years"), me.get("graduates")
    intern = look_["intern"] or bool(INTERN.search(f"{role.get('note', '').partition('.')[0]} {(look_.get('facts') or {}).get('Type', '')}"))  # the lists say so too, and a title may not
    student = done and done > now
    value, note = None, "It doesn't say"
    if asks is not None and has_ is not None:
        value, note = max(0, 1 - .3 * max(0, asks - has_)), f"{asks} year{'s' * (asks != 1)} asked, you have {has_:g}" if asks else "Open to beginners"
        if asks - has_ >= 3:
            blockers.append(f"It asks for {asks} years of experience, and you have about {has_:g}")
    elif asks == 0 or look_.get("entry"):
        value, note = 1, "Open to beginners"
    elif asks:
        note = f"Asks for {asks} year{'s' * (asks != 1)}"
    if intern and done:
        if student:
            value, note = min(1, 1 if value is None else value), note if asks else "Open to students"
        else:
            value, note = .2, "For students, and you've graduated"
    elif student and done - now > 12 and not look_.get("part_time") and not me.get("working") and not look_.get("window") and not look_.get("cohort"):  # new graduates are hired up to a year ahead, not more
        blockers.append(f"It isn't an internship, and you study until {_month(done)}")
    part("Experience", value, note)

    need, level = look_.get("degree"), me.get("degree")
    called = {1: "an associate's degree", 2: "a bachelor's", 3: "a master's", 4: "a PhD"}
    value, note = None, "It doesn't ask for a degree" if "degree" in look_ else "Its posting hasn't been read in full"
    if need:
        note = f"Asks for {called[need]}"
        if level:
            value = 1 if level >= need else .7 if look_.get("or_work") else .3 if level == need - 1 else 0
            note += ", which you have or are finishing" if level >= need else f", you have {called[level]}"
            if need == 4 > level and not look_.get("or_work"):
                blockers.append("It asks for a PhD")
            if look_.get("undergrad") and level > 2 and student:
                value, note = min(value, .4), "For undergraduates"
                warnings.append("It says undergraduates, and you're past that")
            if look_.get("field") is False and me.get("computing"):
                value, note = min(value, .3), "Asks for a degree in another field"
    window = look_.get("window")
    if window and done:
        if window[0] and done < window[0] - 1 or window[1] and done > window[1] + 1:
            value = 0
            blockers.append(f"It's for people graduating {'between ' + _month(window[0]) + ' and ' + _month(window[1]) if all(window) else 'from ' + _month(window[0]) if window[0] else 'by ' + _month(window[1])}. You graduate in {_month(done)}")
        else:
            value, note = max(value or 0, .9), "You graduate when it wants"
    elif look_.get("cohort") and done and (done - 1) // 12 > look_["cohort"]:
        blockers.append(f"It's for {look_['cohort']} graduates. You graduate in {_month(done)}")
    part("Education", value, note)

    if look_.get("citizen") and me.get("sponsor"):
        blockers.append("It doesn't take students on a visa" if look_["citizen"] == "students" else "It needs a US citizen or a security clearance")
    elif look_.get("visa") == "no" and me.get("sponsor") and not look_.get("citizen"):
        (warnings if intern else blockers).append("It doesn't sponsor visas" + (". Student work permission may be enough for an internship, so ask" if intern else ""))
    elif look_.get("citizen") == "citizen" and me.get("sponsor") is None:
        warnings.append("It needs a US citizen or a security clearance")

    points = sum(p["points"] for p in parts)
    terms = len({t for _, ts in needs for t in ts})
    by_base = {b: sum(w * max((_shown(t, ((b, tex),))[0] for t in ts), default=0) for w, ts in needs) for b, tex in own}
    most, total = max(by_base.values(), default=0), sum(w for w, _ in needs)
    closest = [b for b, n in by_base.items() if n == most]
    out = {"have": have, "missing": missing, "thin": thin, "base": closest[0] if len(closest) == 1 else "", "closest": round(100 * most / total) if total else None, "parts": parts, "points": points, "blockers": blockers, "warnings": warnings}
    if blockers:
        return {**out, "fit": "weak", "score": round(points / 2)}
    if terms < 3 and sum(p["score"] is not None for p in parts) < 3:
        return {**out, "fit": "", "score": None}
    if theirs == ["other"]:
        points = min(points, PART - 1)
    if warnings or terms < 3:  # someone would have to say yes to that first, or there's too little to be sure
        points = min(points, STRONG - 1)
    return {**out, "fit": "strong" if points >= STRONG and close is not None and close >= .5 and needs else "part" if points >= PART else "weak", "score": points}


def wanted(role, rating, prefs):
    """Whether a new role is worth a notification. A partial match, or one that couldn't be read, is judged by its title."""
    text = " ".join([role["title"], role["note"], (role.get("look") or {}).get("place", "")])
    listed = lambda key: [w.strip() for w in str(prefs.get(key, "")).split(",") if w.strip()]
    if any(has(w, text) for w in listed("never")) or listed("only") and not any(has(w, text) for w in listed("only")):
        return False
    return bool(prefs.get("all")) or rating["fit"] == "strong" or rating["fit"] != "weak" and bool(SOFTWARE.search(role["title"]))
