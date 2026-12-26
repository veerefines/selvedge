"""Job links: which hiring system they use, and the text of postings and other pages. No AI."""
import html
import http.client
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
import zlib
from urllib.parse import parse_qs, urlsplit

SYSTEMS = {
    "greenhouse.io": "Greenhouse", "lever.co": "Lever", "ashbyhq.com": "Ashby", "myworkdayjobs.com": "Workday",
    "myworkdaysite.com": "Workday", "icims.com": "iCIMS", "taleo.net": "Taleo", "smartrecruiters.com": "SmartRecruiters",
    "workable.com": "Workable", "jobvite.com": "Jobvite", "successfactors.com": "SuccessFactors",
    "successfactors.eu": "SuccessFactors", "oraclecloud.com": "Oracle Recruiting", "bamboohr.com": "BambooHR",
}

# Only what the makers document themselves. Read on 2026-12-25.
_GH = "https://support.greenhouse.io/hc/en-us/articles/200989175-Unsuccessful-resume-parse"
_WD = ("https://doc.workday.com/admin-guide/en-us/human-capital-management/recruiting/candidates/"
       "set-up-prospects-and-candidates/hdc1552497830785.html")
ADVICE = {
    "Greenhouse": [
        {"text": "Greenhouse fills in fields from your resume. It lists tables, columns, images, and contact details in a "
                 "header or text box as common reasons that fails.", "url": _GH},
        {"text": "It can't parse resumes over 2.5 MB.", "url": _GH}],
    "Workday": [
        {"text": "Workday never fills in Skills or Languages from a resume. Add them by hand; the list below is ready to copy.",
         "url": _WD},
        {"text": "It says results vary with a resume's format and word order, so check every field it fills in.", "url": _WD}],
}


def system(url):
    """The hiring system behind a link, or "" if the link doesn't show it."""
    parts = urlsplit(url)
    host, query = parts.hostname or "", parse_qs(parts.query)
    for domain, name in SYSTEMS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return "Greenhouse" if "gh_jid" in query else "Ashby" if "ashby_jid" in query else ""


def text(markup):
    # Each pattern takes one pass. Looser ones took hours on a page made of nothing but spaces or "<".
    t = re.sub(r"(?:(?<!\s)\s+)?<li[^<>]*>\s*", "\n- ", markup)
    t = re.sub(r"<(br|/p|/div|/h\d|/ul|/ol)[^<>]*>", "\n", t)
    t = html.unescape(re.sub(r"<[^<>]+>", "", t)).replace("\xa0", " ")
    return re.sub(r"\s+", lambda m: "\n\n" if m[0].count("\n") > 1 else m[0], t).strip()


def _blocks(markup, opening):
    """(start, start of contents, end of contents, end) of each comment or element. `opening` captures the element's name.
    One pattern for the whole block would rescan the page for every tag that's never closed."""
    at, unclosed = 0, set()
    for m in re.finditer(opening, markup, re.I):
        close = f"</{m[1].lower()}>" if m[1] else "-->"
        if m.start() < at or close in unclosed:
            continue
        if end := re.compile(re.escape(close), re.I).search(markup, m.end()):
            at = end.end()
            yield m.start(), m.end(), end.start(), at
        else:
            unclosed.add(close)


def _without(markup, opening):
    kept, at = [], 0
    for start, _, _, end in _blocks(markup, opening):
        kept.append(markup[at:start])
        at = end
    return "".join(kept) + markup[at:]


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.loads(res.read(30_000_000))


def _greenhouse(board, job_id):
    j = _get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}")
    return j.get("company_name") or board, j["title"], (j.get("location") or {}).get("name"), text(html.unescape(j["content"]))


def _lever(site, job_id, region=""):
    j = _get(f"https://api.{region}lever.co/v0/postings/{site}/{job_id}")
    lists = [f"{part['text']}\n{text(part['content'])}" for part in j.get("lists", [])]
    body = [j.get("descriptionPlain", ""), *lists, j.get("additionalPlain", "")]
    return site, j["text"], j.get("categories", {}).get("location"), "\n\n".join(b.strip() for b in body if b.strip())


def _ashby(board, job_id):
    j = next(j for j in _get(f"https://api.ashbyhq.com/posting-api/job-board/{board}")["jobs"] if j["id"] == job_id)
    return board, j["title"], j.get("location"), j["descriptionPlain"]


def _workday(host, site, path):
    j = _get(f"https://{host}/wday/cxs/{host.split('.')[0]}/{site}/{path}")["jobPostingInfo"]
    return host.split(".")[0], j["title"], j.get("location"), text(j["jobDescription"])


def _amazon(job_id):
    # Amazon's own page data leaves out the qualifications.
    j = next(j for j in _get(f"https://www.amazon.jobs/en/search.json?job_id_icims[]={job_id}")["jobs"] if j["id_icims"] == job_id)
    places = [json.loads(p) for p in j.get("locations") or []]
    places = dict.fromkeys(", ".join(filter(None, (p.get("city"), p.get("normalizedStateName")))) for p in places)
    parts = [("", j["description"]), ("Basic qualifications", j["basic_qualifications"]),
             ("Preferred qualifications", j["preferred_qualifications"])]
    body = "\n\n".join(f"{name}\n{text(part)}".strip() for name, part in parts if part)
    return "Amazon", j["title"], "; ".join(places) or j.get("location"), body


def _microsoft(job_id):
    j = _get(f"https://apply.careers.microsoft.com/api/pcsx/position_details?position_id={job_id}&domain=microsoft.com&hl=en")["data"]
    return "Microsoft", j["name"], "; ".join(j.get("locations") or []), text(j["jobDescription"])


def _apple(job_id):
    # The visible page has only menus and legal text. The posting is in a script.
    data = re.search(r'__staticRouterHydrationData = JSON\.parse\((".*?")\);?\s*</script>', _html(f"https://jobs.apple.com/en-us/details/{job_id}"), re.S)
    j = json.loads(json.loads(data[1]))["loaderData"]["jobDetails"]["jobsData"]
    places = ("; ".join(", ".join(filter(None, (p.get("city") or p.get("name"), p.get("stateProvince")))) for p in j.get("locations") or []))
    parts = [("", "jobSummary"), ("Description", "description"), ("Responsibilities", "responsibilities"),
             ("Minimum qualifications", "minimumQualifications"), ("Preferred qualifications", "preferredQualifications")]
    return "Apple", j["postingTitle"], places, "\n\n".join(f"{name}\n{text(j[key])}".strip() for name, key in parts if j.get(key))


def _oracle(host, site, job_id):
    found = _get(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
                 f"&finder=ById;Id=%22{job_id}%22,siteNumber={site}")["items"]
    j = next(iter(found))
    parts = [("", "ExternalDescriptionStr"), ("Responsibilities", "ExternalResponsibilitiesStr"),
             ("Qualifications", "ExternalQualificationsStr"), ("About the company", "CorporateDescriptionStr")]
    body = "\n\n".join(f"{name}\n{text(j[key])}".strip() for name, key in parts if j.get(key))
    return "", j["Title"], j.get("PrimaryLocation"), body  # Oracle doesn't name the employer


def _own_site(parts):
    """Many employers show Greenhouse postings on their own site. Its job numbers are unique, so a match is the right job."""
    number = parse_qs(parts.query).get("gh_jid", [""])[0] or next(iter(re.findall(r"(?<!\d)\d{7,10}(?!\d)", parts.path)), "")
    labels = (parts.hostname or "").split(".")
    board = re.sub(r"(careers|jobs)$", "", labels[-2]) if len(labels) > 1 else ""
    return (board, number) if number.isdigit() and re.fullmatch(r"[\w-]+", board) else None


NAME, UUID = r"([\w%-][\w.%-]*)", r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
BOARDS = {
    "boards.greenhouse.io": (rf"/{NAME}/jobs/(\d+)", _greenhouse),
    "job-boards.greenhouse.io": (rf"/{NAME}/jobs/(\d+)", _greenhouse),
    "jobs.lever.co": (rf"/{NAME}/{UUID}", _lever),
    "jobs.eu.lever.co": (rf"/{NAME}/{UUID}", lambda site, job_id: _lever(site, job_id, "eu.")),
    "jobs.ashbyhq.com": (rf"/{NAME}/{UUID}", _ashby),
    "atoz.amazon": (r"/[\w-]+/jobs/job/(\d+)", _amazon),
    "atoz.amazon.work": (r"/[\w-]+/jobs/job/(\d+)", _amazon),
    "www.amazon.jobs": (r"(?:/[\w-]+)?/jobs/(\d+)", _amazon),
    "jobs.apple.com": (r"/[\w-]+/details/([\d-]+)", _apple),
    "amazon.jobs": (r"(?:/[\w-]+)?/jobs/(\d+)", _amazon),
    "careers.oracle.com": (r"(?:/[\w-]+)?/sites/([\w-]+)/job/(\d+)", lambda *a: _oracle("eeho.fa.us2.oraclecloud.com", *a)),
    "apply.careers.microsoft.com": (r"/careers/job/(\d+)", _microsoft),
}


def from_board(url):
    """The employer's exact text from the board's public feed, or None."""
    return _feed(url)[0]


def _feed(url):
    """(posting or None, whether the feed says it's gone). Only the addresses above are ever requested."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    pattern, fetch = BOARDS.get(host, ("", None))
    if re.fullmatch(r"[\w-]+\.wd\d+\.myworkdayjobs\.com", host):
        pattern, fetch = r"(?:/[a-z]{2}-[A-Z]{2})?/([\w-]+)/(job/(?:[\w%,-]+/)?[\w%,-]+)", lambda *a: _workday(host, *a)
    if re.fullmatch(r"[\w-]+\.fa\.(?:[\w-]+\.){0,2}oraclecloud\.com", host):
        pattern, fetch = r"/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)/(?:job|requisitions/preview)/(\d+)", lambda *a: _oracle(host, *a)
    found = fetch and re.match(pattern + r"(?:/|$)", parts.path)
    args, guess = found.groups() if found else None, False
    if not found:
        args, fetch, guess = _own_site(parts), _greenhouse, True
    if not args:
        return None, False
    try:
        company, role, place, body = fetch(*args)
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as e:  # try the page itself instead
        # Workday answers 403 with code S22 for a job that's been taken down.
        closed = getattr(e, "code", 0) in (404, 410) or getattr(e, "code", 0) == 403 and b'"S22"' in e.read(2000)
        return None, not guess and (closed or isinstance(e, StopIteration))
    return {"company": company, "role": role, "description": (f"Location: {place}\n\n" if place else "") + body}, False


def _check_public(url):
    """Links come from web searches and job posts, so none may reach this Mac or its network."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or parts.port not in (None, 80, 443):
        raise ValueError("not a public web link")
    for found in socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(found[4][0].split("%")[0]).is_global:
            raise ValueError("not a public web link")


def _public_only(kind):
    """The name is looked up again to connect, and a hostile site can answer differently, so check where we ended up."""
    class Connection(kind):
        def connect(self):
            super().connect()
            if not ipaddress.ip_address(self.sock.getpeername()[0].split("%")[0]).is_global:
                self.close()
                raise ValueError("not a public web link")
    return Connection


class _Http(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_public_only(http.client.HTTPConnection), req)


class _Https(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_public_only(http.client.HTTPSConnection), req)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _html(url):
    _check_public(url)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html", "Accept-Encoding": "identity"})
    with urllib.request.build_opener(_Redirects, _Http, _Https, urllib.request.ProxyHandler({})).open(req, timeout=20) as res:
        if res.headers.get_content_type() not in ("text/html", "application/xhtml+xml", "text/plain"):
            raise ValueError("not a web page")
        data = res.read(5_000_000)
        if data[:2] == b"\x1f\x8b":  # some sites compress even when asked not to
            data = zlib.decompressobj(31).decompress(data, 8_000_000)
        return data.decode(res.headers.get_content_charset() or "utf-8", "replace")


def _words_of(value):
    """Text from a schema.org value, which can be a string, an object or a list of either."""
    if isinstance(value, list):
        return "\n".join(filter(None, map(_words_of, value)))
    if isinstance(value, dict):
        return _words_of([v for k, v in value.items() if not k.startswith("@")])
    return text(html.unescape(value)) if isinstance(value, str) else ""


def _job_data(markup):
    """The posting many career sites embed for search engines, often the only copy that doesn't need JavaScript."""
    for _, start, end, _ in _blocks(markup, r"<(script)[^<>]{0,1000}application/ld\+json[^<>]{0,1000}>"):
        try:
            data = json.loads(markup[start:end], strict=False)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else data.get("@graph", [data]):
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                org = item.get("hiringOrganization")
                parts = [f"{_words_of(item.get('title'))}\n{_words_of(org.get('name') if isinstance(org, dict) else org)}"]
                # Some sites leave these out of the description.
                for name, key in (("Location", "jobLocation"), ("", "description"), ("Responsibilities", "responsibilities"),
                                  ("Qualifications", "qualifications"), ("Experience", "experienceRequirements"),
                                  ("Education", "educationRequirements"), ("Skills", "skills"), ("Closes", "validThrough")):
                    if (words := _words_of(item.get(key))) and words not in parts[-1]:
                        parts.append(f"{name}:\n{words}" if name else words)
                return "\n\n".join(parts)
    return ""


def page(url):
    """{"title", "text"} of a public page. If it can't be read, {"title": "", "text": "", "why": closed|blocked|busy|unread}."""
    post, gone = _feed(url)
    if post:
        return {"title": f"{post['role']} at {post['company']}", "text": post["description"], "exact": post}
    why = "closed" if gone else "unread"
    for attempt in (1, 2):
        try:
            markup = _html(url)
            break
        except urllib.error.HTTPError as e:
            return {"title": "", "text": "", "why": "closed" if e.code in (404, 410) else "busy" if e.code == 429 else "blocked" if e.code in (401, 403) else why}
        except (http.client.IncompleteRead, TimeoutError, ConnectionError):  # dropped partway, usually fine the second time
            if attempt == 2:
                return {"title": "", "text": "", "why": why}
        except (OSError, ValueError, LookupError, http.client.HTTPException):
            return {"title": "", "text": "", "why": why}
    title = next((markup[start:end] for _, start, end, _ in _blocks(markup, r"<(title)[^<>]*>")), "")
    body = _without(markup, r"<!--|<(script|style|svg|noscript|head|title|template)\b")
    body = text(re.sub(r"</(td|th|section|article|header|dt|dd)>", "\n", body))
    body = re.sub(r"(?m)^\s*[\[{][\"{].*$", "", body)  # settings some sites leave in the page as JSON
    return {"title": text(title) if title else url, "text": f"{_job_data(markup)}\n\n{body}".strip(), "why": why}
