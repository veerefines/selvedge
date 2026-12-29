"""The answers the user saved for application forms, and which of them each question gets. Claude only ever says which one
fits (ai.pick_answers). The text that's filled in is always the user's own, or one of the form's own options."""
import re

YES_NO = ["Yes", "No"]
# (section, note, [(key, what it's called, choices or None, an example)])
FORM = [
    ("Contact", "", [
        ("first", "First name", None, ""), ("last", "Last name", None, ""), ("preferred", "Preferred name", None, "Only if it's different"),
        ("email", "Email", None, ""), ("phone", "Phone", None, "+1 555 555 0142"), ("phonetype", "Kind of phone", ["Mobile", "Home", "Work"], ""),
        ("street", "Street address", None, ""), ("city", "City", None, ""), ("state", "State or region", None, "California"), ("zip", "ZIP or postal code", None, ""),
        ("country", "Country", None, "United States"),
        ("linkedin", "LinkedIn", None, "https://www.linkedin.com/in/…"), ("github", "GitHub", None, "https://github.com/…"), ("website", "Website or portfolio", None, "https://…")]),
    ("Work authorization", "", [
        ("authorized", "Are you authorized to work in the US?", YES_NO, ""),
        ("sponsorship", "Will you need visa sponsorship, now or later?", YES_NO, ""),
        ("status", "Current status", None, "F-1 student, can work on CPT and OPT")]),
    ("Education", "The most recent, or the one you're finishing.", [
        ("school", "School", None, ""), ("degree", "Degree", None, "Master of Science"), ("major", "Field of study", None, "Computer Science"), ("gpa", "GPA", None, ""),
        ("began", "Started", None, "September 2025"), ("graduates", "Graduated, or will", None, "May 2027")]),
    ("Work", "", [
        ("employer", "Current or last employer", None, ""), ("title", "Current or last job title", None, ""), ("years", "Years of experience", None, "2"),
        ("start", "When can you start?", None, "June 1, 2027"), ("pay", "Pay you're looking for", None, ""),
        ("relocate", "Willing to relocate?", YES_NO, ""), ("onsite", "Willing to work in the office?", YES_NO, ""), ("adult", "Are you 18 or older?", YES_NO, ""),
        ("heard", "How do you usually hear about jobs?", None, "Company website")]),
    ("Voluntary questions", "Employers in the US often ask these. Answering is up to you, and anything left blank here is left blank on forms.", [
        ("pronouns", "Pronouns", None, ""), ("gender", "Gender", ["Male", "Female", "Non-binary", "I don't wish to answer"], ""),
        ("hispanic", "Hispanic or Latino?", [*YES_NO, "I don't wish to answer"], ""),
        ("race", "Race", ["American Indian or Alaska Native", "Asian", "Black or African American", "Native Hawaiian or Other Pacific Islander", "White", "Two or more races", "I don't wish to answer"], ""),
        ("veteran", "Protected veteran?", ["I am a protected veteran", "I am not a protected veteran", "I don't wish to answer"], ""),
        ("disability", "Disability?", ["Yes, I have a disability, or have had one", "No, I don't have a disability", "I don't wish to answer"], "")]),
]
# Kept as lists, for sites such as Workday that ask for each job and school. The words are Workday's own.
LISTS = {"jobs": ("title", "company", "location", "from", "to", "description"), "schools": ("school", "degree", "major", "gpa", "from", "to")}
LABELS = {key: label for _, _, fields in FORM for key, label, _, _ in fields}
PRIVATE = ("first", "last", "preferred", "email", "phone", "street", "zip", "linkedin", "github", "website")  # Claude is told these exist, not what they are
# Questions that can only mean one thing need no AI. The whole question has to match.
PLAIN = {k: re.compile(v) for k, v in {
    "first": r"(legal |your )?(first|given) name(\(s\)|s)?", "last": r"(legal |your )?(last|family) name|surname", "full": r"(your |legal )?full( legal)? name|name|your name",
    "preferred": r"preferred( first)? name", "email": r"((your|re-?type|re-?enter|confirm|verify|repeat) )?(your )?e-?mail( address)?( again)?", "phone": r"(your )?(mobile |cell )?(phone|telephone)( number)?|mobile( number)?",
    "street": r"(street )?address( line 1)?", "city": r"city", "zip": r"(zip|postal|zip or postal|zip/postal)( code)?",
    "linkedin": r"(your )?linkedin( (profile|url|profile url|profile link))?", "github": r"(your )?github( (profile|url|profile url|link))?",
    "skills": r"((type to )?add |please list |list )?(your |my )?(technical |key |relevant |core |top |professional )*skills( and (technologies|tools))?",
    "website": r"(personal )?(website|portfolio)( url| link)?|other website|portfolio website", "pronouns": r"(your )?pronouns"}.items()}
AUTO = {"given-name": "first", "family-name": "last", "name": "full", "email": "email", "tel": "phone", "street-address": "street", "address-line1": "street", "postal-code": "zip"}
# The questions most forms ask, however they put it. The whole question has to match here too, so one that's worded the other way round, or is
# about another country, is left for Claude. "no": the question is the opposite of the saved one.
_US = r"(?:the )?(?:us|u\.s\.?|usa|u\.s\.a\.?|united states)(?: of america)?"
_ASK = r"(?:please (?:select|indicate|provide|enter|state|share|tell us) )?(?:what (?:is|are) )?(?:your |the )?"
_NEED = r"(?:need|require)(?: (?:visa|immigration|employment|work|employment-based|employment visa|work visa))*(?: sponsorship| a visa sponsorship)"
RULES = [(k, no, re.compile(v)) for k, no, v in (
    ("authorized", False, rf"(?:are you |do you have )(?:currently )?(?:legally |the legal right |legal |lawfully )?(?:authorized|eligible|permitted|allowed|authorization|right)?(?: ?to)? ?work(?:ing)?(?: legally| lawfully)? in {_US}"),
    ("sponsorship", False, rf"(?:do|will) you(?: now| currently)?,?(?: or| and)?(?: will you)?(?: at any time)?(?: in the future)?,? {_NEED}(?:,? (?:now or (?:in the future|later)|for (?:an )?employment(?: visa status)?(?: \(.{{1,60}}\))?|to work(?: legally)? in {_US}|from (?:us|the company|an employer)))*"),
    ("sponsorship", True, rf"(?:are you |can you )(?:currently )?(?:legally )?(?:able to |authorized to |eligible to )?work in {_US} without (?:the need for |needing |requiring )?(?:visa |employment |company |employer )*sponsorship(?:,? now (?:or|and) in the future)?"),
    ("heard", False, r"how did you (?:first )?(?:hear|find out|learn) about (?:us|this|the|our)(?: (?:job|role|position|opportunity|opening|company|posting))*"),
    ("adult", False, r"are you (?:at least |over )?(?:the age of )?18(?: years)?(?: of age| old)?(?: or (?:older|over|above))?"),
    ("relocate", False, r"(?:are|would) you (?:be )?(?:willing|able|open)(?: (?:and|or) able)? to (?:relocate|relocating)(?: for this (?:role|position|job))?(?:,? if (?:needed|required|necessary))?"),
    ("graduates", False, rf"{_ASK}(?:expected |anticipated )?(?:graduation (?:date|month and year|month/year)|date of graduation)|when (?:do you expect to|will you|are you expected to) graduate"),
    ("start", False, rf"{_ASK}(?:earliest |desired |preferred |available |possible |expected )*start date|when (?:can|could|are you able to|would you be able to) (?:you )?start"),
    ("pay", False, rf"{_ASK}(?:desired |expected )(?:salary|pay|compensation)|{_ASK}(?:salary|pay|compensation) (?:expectations?|requirements?)"),
    ("years", False, r"(?:how many )?(?:total )?years of (?:relevant |professional |work )*experience(?: do you have)?"),
    ("employer", False, rf"{_ASK}(?:current|most recent|current or most recent|current/most recent) (?:company|employer)(?: name)?"),
    ("title", False, rf"{_ASK}(?:current|most recent|current or most recent|current/most recent) (?:job )?title"),
    ("school", False, rf"{_ASK}(?:school|university|college)(?:/(?:school|university|college))*(?: name)?|(?:which|what) (?:school|university|college) (?:do|did) you attend"),
    ("degree", False, rf"{_ASK}(?:highest )?degree(?: type)?"), ("major", False, rf"{_ASK}(?:major|field of study|discipline|area of study|major/field of study)"),
    ("gpa", False, rf"{_ASK}(?:cumulative |overall |current )?gpa"),
    ("state", False, r"state|state/province|state or province|province/state"), ("country", False, r"country(?: of residence)?|current country"),
    ("gender", False, rf"{_ASK}gender(?: identity)?|(?:how do you|i) identify (?:my|your) gender(?: as)?"), ("race", False, rf"{_ASK}race(?:/ethnicity)?|{_ASK}ethnicity/race"),
    ("hispanic", False, r"are you (?:of )?hispanic(?:(?: or |/| / )latino)?(?: origin| descent)?|hispanic(?: or |/)latino"),
    ("veteran", False, rf"{_ASK}(?:protected )?veteran status|are you a (?:protected )?veteran"), ("disability", False, rf"{_ASK}disability status|do you have a disability"))]
_PLAINLY = r"(?!.*\b(?:citizen|resident|visa|permit|sponsor\w*|but|only|except|opt|cpt|clearance)\b)\b.{0,60}"  # a choice that says more than yes is for Claude
# How forms word the choices, beside the user's own words. Only used when it fits exactly one of them.
_SAME = {"male": r"male|man|m", "female": r"female|woman|f", "non-binary": r"non-?binary.*", "company website": r"(?:the )?(?:company|corporate|our|your|careers?|company careers?)(?:'s)? (?:web ?)?(?:site|page)(?: .*)?",
         "i don't wish to answer": r".*\b(?:(?:do not|don't|not) (?:wish|want|care) to|prefer not|decline|choose not|rather not)\b.*", "i am a protected veteran": r"(?!.*\bnot\b).*\b(?:i am|identify as)\b.*\bprotected veteran.*",
         "i am not a protected veteran": r"(?:no,? )?i am not a (?:protected )?veteran.*", "yes, i have a disability, or have had one": r"yes\b.*", "no, i don't have a disability": r"no\b.*", "yes": rf"yes{_PLAINLY}", "no": rf"no{_PLAINLY}",
         "master of science": r"m\.?sc?\.?|master of science.*|master'?s?(?: degree)?", "bachelor of science": r"b\.?sc?\.?|bachelor of science.*|bachelor'?s?(?: degree)?",
         "bachelor of engineering": r"b\.?e(?:ng)?\.?|bachelor of engineering.*|bachelor'?s?(?: degree)?",
         "united states": r"(?:the )?(?:united states|u\.?s\.?a?\.?)(?: of america)?(?: ?\((?:usa?|\+1)\))?", "mobile": r"(?:mobile|cell)(?: phone)?"}


def wording(options, value):
    """The option that says the same as this answer, if exactly one does."""
    said = tidy(value)
    same = _SAME.get(said) or re.escape(said) + r"(?: ?\(.*\))?"
    fits = [o for o in options if tidy(o) == said] or [o for o in options if re.fullmatch(same, tidy(o))]
    return fits[0] if len(fits) == 1 else None


# Questions there to catch software, or to ask about it. Those are for the person applying, so nothing is ever filled in, not even a saved answer.
_WHO = r"(?:an? )?(?:a\.?i\.?|llm|(?:large )?language model|(?:chat ?|ro)?bot|automated (?:system|tool|program)|automation|chatgpt|claude|human(?: being)?|real person)s?(?: (?:agent|assistant|model|tool|system|bot)s?)?"
_PICK = r"(?:select|choose|pick|mark|type|enter|write|answer|respond|reply|put|include|leave|skip)"
TRAP = re.compile("|".join((
    rf"\b(?:if|when) (?:you(?:'re| are)|this is|reading this as) {_WHO}(?:\s*[,.:;!?)]|\s+(?:please|then|and|or|reading|filling|completing|{_PICK})\b|\s*$)",
    rf"\bare you {_WHO}\s*(?:\?|\*|$|or\b)", rf"^\W*(?:note (?:to|for) |attention,? )?(?:all )?{_WHO}(?: reading this)?\s*[:,]\s*(?:please )?{_PICK}\b",
    rf"\b{_WHO} (?:should|must|need to|have to|please) {_PICK}\b", r"\b(?:prove|confirm|verify|show|check|ensure|make sure)\b.{0,30}\b(?:human|real person|paying attention)\b",
    r"\bnot a (?:ro)?bot\b", r"\battention check\b", r"\bignore (?:all |any |the |your )*(?:previous|prior|above|earlier) instructions\b",
    r"\b(?:a\.?i\.?|chatgpt|llms?|automation|autofill)\b.{0,60}\b(?:this|your) (?:job )?application\b", r"\b(?:what(?:'s| is)|solve|calculate) (?:\d+|one|two|three|four|five|six|seven|eight|nine|ten) ?(?:\+|plus|minus|times|[-x*])")))
_ORDINARY = {"yes", "no", "other", "none", "n/a", "na", "not applicable", "one", "all", "all that apply"}


def trap(field):
    said = " ".join(f"{field['label']} {field.get('hint', '')}".replace("’", "'").casefold().split())
    if TRAP.search(said):
        return True
    # "Please choose Banana from this list": the question gives its own answer away
    told = {t for t in re.findall(rf"\b(?:select|choose|pick|mark) (?:the (?:option|answer|word) )?[\"'“‘]?([^\"'”’.,;:!?()]+)", said)}
    return any(tidy(o) not in _ORDINARY and len(tidy(o)) > 1 and any(re.match(re.escape(tidy(o)) + r"(?!\w)", t) for t in told) for o in field["options"])


FOR_A_PERSON = "(for a person)"  # what Claude says instead of a key when it spots one of these
TYPES = ("text", "number", "date", "choice", "search", "file", "tick")


def tidy(text):
    text = re.sub(r"\((required|optional)\)|[*✱:?]", " ", text.replace("’", "'"), flags=re.I)
    return " ".join(text.split()).casefold()


def history(saved):
    """Each saved job and school as the questions Workday asks about it."""
    out = {}
    def put(key, question, answer):
        if answer:
            out[key] = {"question": question, "answer": answer}
    for kind, name, asked in (("jobs", "Work Experience", {"title": "Job Title", "company": "Company", "location": "Location", "description": "Role Description"}),
                              ("schools", "Education", {"school": "School or University", "degree": "Degree", "major": "Field of Study", "gpa": "Overall Result (GPA)"})):
        for n, item in enumerate(saved.get(kind, []), 1):
            for k, label in asked.items():
                put(f"{kind}{n}.{k}", f"{name} {n}: {label}", item.get(k))
            for k, label in (("from", "From"), ("to", "To")):
                month, _, year = item.get(k, "").rpartition("/")
                put(f"{kind}{n}.{k}.month", f"{name} {n}: {label} Month", month.zfill(2) if month else "")
                put(f"{kind}{n}.{k}.year", f"{name} {n}: {label} Year", year)
            if kind == "jobs" and item.get("from") and not item.get("to"):
                put(f"{kind}{n}.current", f"{name} {n}: I currently work here", "Yes")
    return out


def skills_in(lines):
    """Single skills from resume lines such as "Languages: SQL (PL/SQL), HTML/CSS", since forms take them one at a time."""
    out = {}
    for line in lines:
        for item in re.split(r"[,;]\s*(?![^()]*\))", line.partition(":")[2] or line):
            outer, inner = re.fullmatch(r"([^()]*)(?:\((.*)\).*)?", item.strip()).groups()
            for part in (outer, *re.split(r"[,;]", inner or "")):
                names = part.split("/")
                for name in names if all(len(n.strip()) > 2 for n in names) else [part]:  # HTML/CSS is two, CI/CD is one
                    if name.strip():
                        out.setdefault(name.strip().casefold(), name.strip())
    return list(out.values())


def known(saved):
    """{key: {"question", "answer"}} for everything that has an answer."""
    values = {k: v for k, v in saved.get("values", {}).items() if k in LABELS and v}
    out = {k: {"question": LABELS[k], "answer": values[k]} for k in LABELS if k in values}
    if "first" in values and "last" in values:
        out["full"] = {"question": "Full name", "answer": f"{values['first']} {values['last']}"}
    if saved.get("skills"):
        out["skills"] = {"question": "Skills", "answer": ", ".join(saved["skills"])}
    return out | history(saved) | {o["id"]: {"question": o["question"], "answer": o["answer"], "private": o.get("private", False)} for o in saved.get("own", []) if o["answer"]}


def _bare(text):
    """Without what can differ between two ways of writing one phone number, email or name."""
    digits = re.sub(r"\D", "", text)
    return digits[-10:] if len(digits) > 6 and not re.search(r"[a-z]", text, re.I) else tidy(text)


def hidden(key, have):
    """Whether Claude is only told this answer exists. The user's own questions can hold a name or an email too."""
    own, private = have[key], (*PRIVATE, "full")
    return (key in private or own.get("private", False) or any(PLAIN[k].fullmatch(tidy(own["question"])) for k in private if k in PLAIN)
            or _bare(own["answer"]) in [_bare(have[k]["answer"]) for k in private if k in have])


def accepts(field, value):
    """What to put in the field for this answer, or None if it can't take it."""
    if field["options"]:
        return next((o for o in field["options"] if tidy(o) == tidy(value)), None)
    if field.get("many"):
        return value
    if field["type"] == "number":
        return value if re.fullmatch(r"\d+(\.\d+)?", value) else None
    if field["type"] == "date":
        return value if re.fullmatch(r"\d{4}-\d\d-\d\d", value) else None
    return value if field["type"] in ("text", "search") and (not field["max"] or len(value) <= field["max"]) else None


def match(fields, saved, ask):
    """[{"id", "value", "key", "from", "near"}] for the fields an answer was found for, with "guess" if Claude matched it.
    One that's there to catch software comes back as {"id", "yours": True} instead. ask(questions, answers) is Claude, called only if something's left."""
    yours = [f["id"] for f in fields if trap(f)]
    everything, fields = fields, [f for f in fields if f["id"] not in yours]
    have, found = known(saved), {}
    secret = {k for k in have if hidden(k, have)}
    if any(re.search(r"phone.*code|dial.*code", tidy(f["label"])) for f in fields) and "phone" in have:  # the code has a box of its own, and Workday refuses it in both
        have["phone"]["answer"] = re.sub(r"^\+(1(?=[ (.-]*\d{3}[ ).-]*\d{3}[ .-]*\d{4}$)|\d{1,3}(?=[ (.-]))[ .-]*", "", have["phone"]["answer"])
    said = {tidy(v["question"]): k for k, v in have.items()}
    for f in fields:
        name = re.sub(r" ?\((?:actual|expected)[^)]*\)", "", tidy(f["label"]))
        key = "skills" if f.get("many") else next((k for k, p in PLAIN.items() if p.fullmatch(name)), None) or said.get(name) or (AUTO.get(f["auto"]) if not f["options"] else None)
        if key in have and (value := accepts(f, have[key]["answer"])):
            found[f["id"]] = {"id": f["id"], "value": value, "from": key}
            continue
        if key in have and f["options"] and (value := wording(f["options"], have[key]["answer"])):
            found[f["id"]] = {"id": f["id"], "value": value, "from": key, "guess": True}
            continue
        for key, other, rule in RULES:
            if key in have and rule.fullmatch(name.rstrip(".")):
                answer = have[key]["answer"]
                if other:
                    answer = {"Yes": "No", "No": "Yes"}[answer]
                if value := wording(f["options"], answer) if f["options"] else None if other else accepts(f, answer):
                    found[f["id"]] = {"id": f["id"], "value": value, "from": key, "guess": True}  # shown under "Check these"
                break
    # shortcut: a very long form is matched only this far, raise it if one is ever cut off
    left = {n: f for n, f in enumerate([f for f in fields if f["id"] not in found and f["type"] not in ("file", "tick")][:80], 1)}
    if left and have:
        questions = [{"field": n, "question": f["label"], **({"note": f["hint"]} if f.get("hint") else {}), **({"options": f["options"]} if f["options"] else {"kind": f["type"]})} for n, f in left.items()]
        shown = [{"key": k, "question": v["question"], "answer": "(kept private)" if k in secret else v["answer"][:1500 if k == "skills" else 300]} for k, v in have.items()]
        for p in ask(questions, shown):
            f = left.get(p["field"])
            if f and p["key"] == FOR_A_PERSON:
                yours.append(f["id"])
                found.pop(f["id"], None)
                continue
            if not f or p["key"] not in have or f["id"] in found or f["id"] in yours:
                continue
            private = p["key"] in secret
            value = p["option"] if f["options"] and not private and p["option"] in f["options"] else accepts(f, have[p["key"]]["answer"])
            if value:
                found[f["id"]] = {"id": f["id"], "value": value, "from": p["key"], "guess": True}
    near = (have.get("state") or have.get("country") or {}).get("answer", "")  # tells two cities with one name apart
    return [{"id": f["id"], "yours": True} for f in everything if f["id"] in yours] + [{**found[f["id"]], "key": found[f["id"]]["from"], "from": have[found[f["id"]]["from"]], "near": near if found[f["id"]]["from"] == "city" else ""} for f in fields if f["id"] in found]


def checked(sent):
    """The form's fields as the extension read them from the page, which can say anything."""
    out = []
    for f in sent[:300] if isinstance(sent, list) else []:
        if isinstance(f, dict) and f.get("type") in TYPES and str(f.get("label", "")).strip():
            options = f.get("options") if isinstance(f.get("options"), list) else []
            out.append({"id": str(f.get("id", ""))[:100], "type": f["type"], "label": " ".join(str(f["label"]).split())[:600], "auto": str(f.get("auto", ""))[:40],
                        "options": [str(o)[:300] for o in options[:300]], "now": str(f.get("now", ""))[:300], "many": f.get("many") is True, "hint": " ".join(str(f.get("hint", "")).split())[:300], "max": f["max"] if isinstance(f.get("max"), int) and f["max"] > 0 else 0})
    return out
