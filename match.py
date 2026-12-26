"""How well a new role fits your resumes, by the skills its posting names. No AI: this runs every few minutes."""
import re
from functools import lru_cache

import engine
import postings
from engine import has, plain

# Skills to look for besides the ones on your resumes, so what you're missing counts too.
COMMON = """Python|Java|JavaScript|TypeScript|C++|C#|C|Go|Rust|Scala|Kotlin|Swift|Ruby|PHP|Perl|R|MATLAB|Objective-C|SQL|NoSQL|Bash|HTML|CSS
|React|Angular|Vue|Next.js|Node.js|Django|Flask|FastAPI|Spring Boot|Rails|.NET|GraphQL|REST|gRPC|AWS|Azure|GCP|Docker|Kubernetes|Terraform|Ansible
|Jenkins|GitHub Actions|CI/CD|Git|Linux|Unix|Kafka|Spark|Hadoop|Airflow|Flink|dbt|Snowflake|Databricks|BigQuery|Redshift|PostgreSQL|MySQL|MongoDB
|Redis|Cassandra|DynamoDB|Elasticsearch|PyTorch|TensorFlow|JAX|Keras|scikit-learn|pandas|NumPy|CUDA|LLMs|RAG|computer vision|NLP
|reinforcement learning|deep learning|machine learning|MLOps|distributed systems|microservices|operating systems|networking|cryptography|threat modeling
|penetration testing|embedded systems|firmware|RTOS|Verilog|FPGA|robotics|ROS|Android|iOS|Unity|Unreal|OpenGL|Tableau|Power BI|Excel|Figma
|A/B testing|statistics|data structures|algorithms|compilers|observability|Prometheus|Grafana|Playwright|Selenium""".replace("\n", "").split("|")
ALIKE = {"Go": ["Golang"], "GCP": ["Google Cloud"], "AWS": ["Amazon Web Services"], "CI/CD": ["continuous integration"], "LLMs": ["large language models"],
         "PostgreSQL": ["Postgres"], "NLP": ["natural language processing"], "Node.js": ["NodeJS"], "Kubernetes": ["K8s"], "React": ["React.js", "ReactJS"],
         "REST": ["RESTful"], "A/B testing": ["A/B tests", "experimentation"]}
WORDS = {"C", "R", "Go", "Swift", "Spark", "Unity", "Ruby", "Rust", "Excel", "Flask", "Keras", "Git", "Rails", "REST", "Spring Boot"}  # also plain English
SOFTWARE = re.compile(r"\b(software|swe|sde|engineer\w*|developer|ml|mle|ai|aiml|infrastructure|systems|data|security|research)\b", re.I)
STRONG, PART = 0.6, 0.35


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


def look(role):
    """Read a new role's posting. Returns what to keep about it, or None to try again later."""
    page = postings.page(role["url"])
    if page.get("why") == "busy" and not page.get("exact"):
        return None
    exact = page.get("exact")
    body = exact["description"] if exact else page["text"]
    place = re.match(r"Location: ([^\n]+)", body)
    found = asked(body) if len(body) >= 300 else []
    return {"asked": found, "place": place[1][:120] if exact and place else ""}


def rate(role):
    """{"fit": strong|part|weak|"" when there's too little to go on, "have", "missing", "base"} for a role that's been looked at."""
    terms, texts = (role.get("look") or {}).get("asked", []), mine()[0]
    by_base = {b: [t for t in terms if names(t, body) or has(t, body)] for b, body in texts.items()}
    have = [t for t in terms if any(t in own for own in by_base.values())]
    if len(terms) < 3:
        return {"fit": "", "have": [], "missing": [], "base": ""}
    share, most = len(have) / len(terms), max(map(len, by_base.values()))
    closest = [b for b, own in by_base.items() if len(own) == most]
    return {"fit": "strong" if share >= STRONG else "part" if share >= PART else "weak", "have": have,
            "missing": [t for t in terms if t not in have], "base": closest[0] if len(closest) == 1 else ""}


def wanted(role, rating, prefs):
    """Whether a new role is worth a notification. A partial match, or one that couldn't be read, is judged by its title."""
    text = " ".join([role["title"], role["note"], (role.get("look") or {}).get("place", "")])
    listed = lambda key: [w.strip() for w in str(prefs.get(key, "")).split(",") if w.strip()]
    if any(has(w, text) for w in listed("never")) or listed("only") and not any(has(w, text) for w in listed("only")):
        return False
    return bool(prefs.get("all")) or rating["fit"] == "strong" or rating["fit"] != "weak" and bool(SOFTWARE.search(role["title"]))
