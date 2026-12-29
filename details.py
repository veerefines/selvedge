"""The facts and sections of a job posting, read out of its own words. No AI, so opening a listing is quick and free.
When a line could mean something else it's left out: a wrong salary or visa rule is worse than a missing one."""
import re

SECTIONS = {
    "What you'll do": r"(?:key |primary |main |core |job |your |essential |principal |major )*(?:responsibilities|duties)(?: include)?|(?:essential |job )?(?:duties|responsibilities|functions) (?:and|&) (?:responsibilities|duties)|"
                      r"what you(?:'ll| will)(?: be)? (?:do|doing|work on|working on|own)|(?:in this role,? )?you will|your (?:impact|contribution)|the impact you(?:'ll| will) (?:have|make)|a day in the life|essential functions",
    "Required": r"(?:minimum |basic |required |key |job |position |general )*(?:qualifications|requirements)(?: (?:and|&) (?:skills|experience|requirements))?|"
                r"(?:required|minimum) (?:skills|experience|education)(?: (?:and|&) (?:skills|experience|qualifications))?|what you(?:'ll| will)? (?:need|bring)(?: to succeed)?|"
                r"what we(?:'re| are) looking for|who you are|who we(?:'re| are) looking for|about you|you have|skills (?:and|&) (?:qualifications|experience)|must[- ]haves?",
    "Preferred": r"(?:preferred|desired|additional|bonus)(?: (?:skills|qualifications|experience|requirements|education))*(?: (?:and|&) (?:skills|qualifications|experience))?|nice[- ]to[- ]haves?|good to have|bonus points(?: if you have)?|pluses",
    "Benefits": r"(?:our |the |employee )?(?:benefits|perks)(?: (?:and|&) (?:benefits|perks))?|what we offer|(?:pay|compensation|salary)(?: (?:and|&) benefits)?|what you(?:'ll| will) (?:get|gain)|why you(?:'ll| will) love (?:it|working) here",
}
BULLET = re.compile(r"^\s*(?!\*\*)[-•*·▪●]\s*")
MONTH = r"(?:Jan|Feb|Mar|Apr|May|June?|July?|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.?"
DATE = re.compile(rf"\b(?:\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTH},?\s+20\d\d|{MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+20\d\d|\d{{1,2}}/\d{{1,2}}/(?:20)?\d\d|20\d\d-\d\d-\d\d)\b", re.I)
AMOUNT = r"(?:(?:USD|US)\s*)?\$\s?\d[\d,]*(?:\.\d+)?\s?[kK]?\b"
BARE = r"\d{2,3},\d{3}(?:\.\d\d)?"
UNIT = r"(?:\s*(?:USD))?\s*(?:/\s?(?:hr|hour|yr|year|annum)\b\.?|(?:per|an?|each)\s+(?:hour|year|annum)\b|hourly\b|annually\b|annual\b|yearly\b)"
PAY = re.compile(rf"(?P<a>{AMOUNT}|{BARE}(?=[^\n]{{0,30}}\bUSD\b))(?P<u1>{UNIT})?(?:\s*(?:-|–|—|to|and)\s*(?P<b>\$?\s?\d[\d,]*(?:\.\d+)?\s?[kK]?\b))?(?P<u2>{UNIT})?", re.I)
PAY_WORDS = re.compile(r"salary|\bpay\b|\bwages?\b|hourly|compensation (?:range|for)|base (?:range|compensation)|pay rate", re.I)
NOT_PAY = re.compile(r"stipend|insurance|\bHSA\b|\bFSA\b|reimburs|funding|raised|valuation|revenue|bonus|401|incentives?\b|allowance|tuition|per day|/\s?day|\bassets\b|million|billion|credit|equity grant|relocation|housing", re.I)
NOT_VISA = re.compile(r"regardless of|without regard|gender|e-?verify|sponsored (?:event|activit)|Immigration Services|veteran status|discriminat|sponsors? (?:of|the)\b", re.I)
VISA = re.compile(r"\bsponsor(?:ship|ed|ing)?\b.{0,80}\b(?:visas?|work|employment|immigration|authori[sz]ation|H-?1B|now or in the future)\b|\b(?:visas?|work|employment|immigration|authori[sz]\w+|H-?1B)\b.{0,120}\bsponsor|"
                  r"\b(?:U\.?S\.?|United States) (?:citizen\w*|persons?)\b|security clearance|\bauthori[sz](?:ed|ation) to (?:legally )?work|legally (?:authori[sz]ed|work)|\b(?:CPT|H-?1B)\b", re.I)
NOT_OURS = re.compile(r"years? (?:later|of age|old)|team members?|colleagues|we(?:'ve| have)|our (?:team|company|founders)|history|founded|for (?:over|more than|nearly) \d+ years|in business", re.I)


def _norm(line):
    return re.sub(r"\s+", " ", BULLET.sub("", line).replace("’", "'").strip(" :*#").lower())


def _section(line):
    """The section a line is the heading of, or ""."""
    if BULLET.match(line) or len(line) > 70 or line.rstrip().endswith((".", ",", ";")):
        return ""
    return next((name for name, p in SECTIONS.items() if re.fullmatch(p, _norm(line).rstrip(" :.…"))), "")


def sections(text):
    """[{"title", "lines"}], every line of the posting once and in its own words. [] if it isn't laid out in sections."""
    kept, rest, now, bullets, gap = {}, [], "", False, True
    lines = text.split("\n")
    for n, line in enumerate(lines):
        if not line.strip():
            gap = True
            (kept[now] if now else rest).append("")
            continue
        bullet = bool(BULLET.match(line))
        if found := _section(line):
            now, bullets = found, False
            kept.setdefault(found, []).append(line)
        else:
            follows = next((x for x in lines[n + 1:n + 3] if x.strip()), "")
            heading = not bullet and len(line) < 60 and not line.rstrip().endswith((".", ",", ";")) and (line.rstrip().endswith(":") or gap and BULLET.match(follows))
            if now and not bullet and (heading or bullets and (gap or len(line) > 200)):  # another heading, or the small print after a list
                now = ""
            bullets = bullets or bullet
            (kept[now] if now else rest).append(line)
        gap = False
    if len(kept) < 2:
        return []
    return [{"title": t, "lines": kept[t]} for t in SECTIONS if t in kept] + ([{"title": "Rest of the posting", "lines": rest}] if any(rest) else [])


def _number(s):
    n = float(re.sub(r"[^\d.]", "", s).rstrip(".") or 0)
    return n * 1000 if s.strip().lower().endswith("k") else n


def _pay(lines):
    found = []
    for line in lines:
        for m in PAY.finditer(line):
            unit, before, around = m["u2"] or m["u1"] or "", line[max(0, m.start() - 110):m.start()], line[max(0, m.start() - 60):m.end() + 45]
            low, high = _number(m["a"]), _number(m["b"] or m["a"])
            low = low * 1000 if m["b"] and "k" in m["b"].lower() and low < 1000 else low
            hourly = re.search(r"h(?:ou)?r", unit, re.I)
            if not (unit or PAY_WORDS.search(before) or m["b"] and "$" in m["b"] and len(line) < 40) or NOT_PAY.search(around):
                continue
            if not (7 <= low <= high <= 400 and (hourly or not unit) or 15_000 <= low <= high <= 1_500_000 and not hourly):
                continue
            value = re.sub(r"\s+", " ", m[0]).strip(" .")
            if value not in [v for v, _ in found]:
                found.append((value, line))
    return (found[0][0] + (" (more in the posting)" if len(found) > 1 else ""), found[0][1]) if found else None


def _mode(lines):
    said = {}
    for line in lines:
        if re.search(r"\bnot (?:be )?(?:offered|available|eligible|a)\b[^.]{0,30}\b(?:remote|hybrid)|on-?prem|hybrid working opportunit|(?:office|on-?site|remote),? or (?:\w+ )?hybrid|hybrid,? or|fitness|amenit|gym\b|cloud", line, re.I):
            continue
        for name, p in (("Hybrid", r"#LI-Hybrid|\bhybrid[ ,-]+(?:\w+ )?(?:remote|role|position|schedule|work\w*|model|environment|internship)|^\W*(?:work\w* (?:type|model|arrangement)\W+)?hybrid\W*$|\b\d (?:days?|x) (?:\w+ )?(?:per|a|each) week\b.{0,60}\b(?:office|on-?site|remote)|\b(?:office|on-?site|remote\w*)\b.{0,40}\b(?:\w+) days? (?:per|a|each) week|up to \d days of remote"),
                        ("Remote", r"#LI-Remote|\b(?:fully|100%) remote\b|\bthis is a remote\b|\bremote (?:role|position|job|internship)\b|^\W*(?:location\W+)?remote\b[^.]{0,30}$"),
                        ("On-site", r"#LI-On-?site|\bfully on-?site\b|\b(?:this|the) (?:role|position|internship|job) is (?:fully )?(?:on-?site|in[- ](?:person|office))|\bon-?site (?:role|position|internship)\b|^\W*(?:work\w* (?:type|model|arrangement)\W+)?on-?site\W*$")):
            if re.search(p, line, re.I):
                said.setdefault(name, line)
                break
    return next(iter(said.items())) if len(said) == 1 else None  # two different answers settle nothing


KINDS = {"Internship": r"\binterns?\b|\binternships?\b", "Co-op": r"\bco-?ops?\b(?! (?:board|bank|store|market|member))", "Apprenticeship": r"\bapprentic", "Fellowship": r"\bfellow(?:ship)?s?\b", "Contract": r"\bcontract(?:or)?\b(?!s| manage| admin| special| negotiat)", "Temporary": r"\btemp(?:orary)?\b|\bfixed.term\b", "Seasonal": r"\bseasonal\b", "Freelance": r"\bfreelance"}
HOURS = {"Full-time": r"\bfull[ _-]?time\b", "Part-time": r"\bpart[ _-]?time\b"}


def _kind(title, given, parts):
    """("Internship, Full-time", the line that says so). What the hiring system says and the title come first, then a plain statement in the text."""
    names = lambda pats, said: [n for n, p in pats.items() if re.search(p, said, re.I)]
    given = "" if given.strip().lower() == "other" else given.replace("_", " ").strip()
    kinds, hours, line = names(KINDS, f"{title}; {given}"), names(HOURS, given) or names(HOURS, title), ""
    if given and not kinds and not hours:
        kinds = [given]  # its own word for it, such as "Regular"
    told = {}
    for p in parts:
        # a label, the words on their own, or "this is a full-time role". Not "enrolled full-time" or "may lead to a full-time offer"
        if len(p) < 80 and (m := re.match(r"(?:(?:employment|job|position|work|contract|time|worker) (?:type|status|category)|schedule|type)\s*[:\-–|]\s*(.+)$", p, re.I)) \
                or (m := re.match(r"((?:(?:regular|permanent|paid|full[ -]?time|part[ -]?time|intern(?:ship)?|co-?op|contract|temporary|seasonal)[\s,/|()·-]*)+)$", p, re.I)) \
                or not re.search(r"\b(?:lead|convert|conversion|offers?|opportunit\w+ (?:for|to)|return|future|after|upon|enrolled|students?|years?)\b", p, re.I) and (m := re.search(r"\b(?:this (?:is an? |(?:role|position|job|opportunity) is an? )?|(?:we are|we're) (?:looking for|hiring|seeking) an? )((?:[\w-]+,? ){0,4}(?:role|position|job|internship|co-?op|contract|apprenticeship|fellowship|opportunity|intern))\b", p, re.I)):
            for n in names({**KINDS, **HOURS}, m[1]):
                told.setdefault(n, p)
    found = [n for n in KINDS if n in told]
    if not kinds and len(found) == 1:
        kinds, line = found, told[found[0]]
    found = [n for n in HOURS if n in told]
    if not hours and len(found) == 1:  # two different answers settle nothing
        hours, line = found, line or told[found[0]]
    return ", ".join(kinds + hours), line


def facts(text, title="", given=None):
    """[{"name", "value", "line"}]. given: what the hiring system says outright, which wins. line: where the posting says it."""
    given = {k: v for k, v in (given or {}).items() if v}
    lines = [x.strip() for x in text.split("\n") if x.strip()]
    parts = [s.strip() for x in lines for s in re.split(r"(?<![A-Z]\.)(?<=[.!?])\s+(?=[A-Z(])", BULLET.sub("", x))]
    out = []

    def add(name, value, line=""):
        if value:
            value, line = (re.sub(r"\*{2,}", "", t).strip() for t in (value, line))  # marks some systems leave in for bold
            out.append({"name": name, "value": value, "line": BULLET.sub("", line)[:400]})
    pay = _pay(lines)
    add("Pay", given.get("pay") or pay and pay[0], "" if given.get("pay") else pay[1] if pay else "")
    mode = _mode(parts)
    add("Where you work", given.get("mode") or mode and mode[0], "" if given.get("mode") else mode[1] if mode else "")
    add("Type", *_kind(title, str(given.get("type", "")), parts))
    term = re.search(r"\b(?:Spring|Summer|Fall|Autumn|Winter)(?:\s*/\s*\w+)? 20\d\d\b", title, re.I)
    starts = None
    for p in parts:
        if re.search(r"graduat|degree|enrolled|diploma|bachelor|deadline|appl(?:y|ications?) (?:by|close)", p, re.I):
            continue
        starts = (re.search(rf"\b(?:starts?|starting|begins?|beginning|start date|start work)\b[^.\n]{{0,25}}?\b((?:{MONTH}|Spring|Summer|Fall|Autumn|Winter)(?: \d{{1,2}})?,? 20\d\d)\b", p, re.I)
                  or re.search(r"\b((?:Spring|Summer|Fall|Autumn|Winter) 20\d\d)\b(?=[^.\n]{0,25}\b(?:intern|co-?op|cohort|program))", p, re.I))
        if starts:
            starts = (starts[1], p)
            break
    add("Starts", term[0] if term else starts and starts[0], "" if term else starts[1] if starts else "")
    for p in parts:
        m = re.search(r"\b\d{1,2}\s?\+?(?:\s?(?:-|–|to)\s?\d{1,2})?\s?\+?\s?(?:years?|yrs)\b", p, re.I)
        if m and re.search(r"experience|writing code|coding|programming", p[m.start():m.end() + 60], re.I) and not NOT_OURS.search(p) and not re.search(r"in lieu", p, re.I):
            add("Experience", m[0], p)
            break
    grad = next((p for p in parts if re.search(r"\bgraduat(?:ing|ion|ed)\b|(?:must|will|to) graduate\b|recent graduate", p, re.I) and re.search(r"\b20\d\d\b", p) and len(p) < 300), "")
    add("Graduation", grad)
    visa = list(dict.fromkeys(p for p in parts if VISA.search(p) and not NOT_VISA.search(p) and len(p) < 700))
    add("Work authorization", " ".join(visa[:3]))
    closes = ""
    for n, line in enumerate(lines):
        if m := re.search(r"application deadline|deadline (?:for|to) appl|applications? (?:will |window )?(?:be )?clos|apply (?:by|before)|(?:posting|role|position) closes", line, re.I):
            here = DATE.search(line, m.start())
            there = DATE.match(lines[n + 1]) if not here and len(line) < 60 and n + 1 < len(lines) else None
            if here or there:
                closes = ((here or there)[0], line)
                break
    add("Apply by", given.get("closes") or closes and closes[0], "" if given.get("closes") else closes[1] if closes else "")
    add("Posted", given.get("posted"))
    return out
