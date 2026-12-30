"""Job links: which hiring system they use, and the text of postings and other pages. No AI."""
import contextlib
import html
import http.client
import ipaddress
import json
import os
import queue
import re
import select
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SYSTEMS = {
    "greenhouse.io": "Greenhouse", "lever.co": "Lever", "ashbyhq.com": "Ashby", "myworkdayjobs.com": "Workday",
    "myworkdaysite.com": "Workday", "icims.com": "iCIMS", "taleo.net": "Taleo", "smartrecruiters.com": "SmartRecruiters",
    "workable.com": "Workable", "jobvite.com": "Jobvite", "successfactors.com": "SuccessFactors",
    "successfactors.eu": "SuccessFactors", "oraclecloud.com": "Oracle Recruiting", "bamboohr.com": "BambooHR",
    "eightfold.ai": "Eightfold", "rippling.com": "Rippling", "gem.com": "Gem", "ultipro.com": "UKG", "adp.com": "ADP",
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
    t = html.unescape(re.sub(r"<[^<>]+>", "", t)).replace("\xa0", " ").replace("&#xa;", "\n")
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
    for wait in (2, 6, 0):  # hiring systems turn requests away for a moment when they're busy
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return json.loads(res.read(30_000_000))
        except urllib.error.HTTPError as e:
            if e.code not in (429, 502, 503) or not wait:
                raise
            time.sleep(wait)


# Each reads one hiring system: company, role, place, the text, and whatever it states outright (see details.facts).
def _greenhouse(board, job_id):
    j = _get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}")
    return j.get("company_name") or board, j["title"], (j.get("location") or {}).get("name"), text(html.unescape(j["content"])), {
        "posted": (j.get("first_published") or "")[:10], "closes": (j.get("application_deadline") or "")[:10]}


def _lever(site, job_id, region=""):
    j = _get(f"https://api.{region}lever.co/v0/postings/{site}/{job_id}")
    lists = [f"{part['text']}\n{text(part['content'])}" for part in j.get("lists", [])]
    body = [j.get("descriptionPlain", ""), *lists, j.get("additionalPlain", "")]
    pay, mode = j.get("salaryRange") or {}, {"onsite": "On-site", "hybrid": "Hybrid", "remote": "Remote"}
    per = {"per-year-salary": " a year", "per-hour-wage": " an hour"}.get(pay.get("interval"))
    given = {"type": j.get("categories", {}).get("commitment"), "mode": mode.get(j.get("workplaceType")),
             "pay": f"{pay['min']:,}{'' if pay['min'] == pay['max'] else f' to {pay["max"]:,}'} {pay.get('currency', '')}{per}" if per and pay.get("min") and pay.get("max") else "",
             "posted": date.fromtimestamp(j["createdAt"] / 1000).isoformat() if j.get("createdAt") else ""}
    return site, j["text"], j.get("categories", {}).get("location"), "\n\n".join(b.strip() for b in body if b.strip()), given


def _ashby(board, job_id):
    j = next(j for j in _get(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true")["jobs"] if j["id"] == job_id)
    given = {"type": re.sub(r"(?<=[a-z])(?=[A-Z])", "-", j.get("employmentType") or "").capitalize(),
             "mode": {"OnSite": "On-site"}.get(j.get("workplaceType"), j.get("workplaceType")),
             "pay": (j.get("compensation") or {}).get("scrapeableCompensationSalarySummary"), "posted": (j.get("publishedAt") or "")[:10]}
    return board, j["title"], j.get("location"), j["descriptionPlain"], given


def _workday(host, site, path):
    j = _get(f"https://{host}/wday/cxs/{host.split('.')[0]}/{site}/{path}")["jobPostingInfo"]
    return host.split(".")[0], j["title"], j.get("location"), text(j["jobDescription"]), {
        "type": j.get("timeType"), "mode": j.get("remoteType"), "posted": j.get("startDate"), "closes": j.get("endDate")}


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


def _smartrecruiters(company, job_id):
    j = _get(f"https://api.smartrecruiters.com/v1/companies/{company}/postings/{job_id}")
    parts = [(p.get("title", ""), p["text"]) for p in (j["jobAd"]["sections"].get(k) for k in
             ("jobDescription", "qualifications", "additionalInformation", "companyDescription")) if p and p.get("text")]
    where = j.get("location") or {}
    return j["company"]["name"], j["name"], ", ".join(filter(None, (where.get("city"), where.get("region")))), "\n\n".join(f"{name}\n{text(body)}".strip() for name, body in parts), {
        "type": (j.get("typeOfEmployment") or {}).get("label"), "mode": "Remote" if where.get("remote") else "Hybrid" if where.get("hybrid") else "",
        "posted": (j.get("releasedDate") or "")[:10]}


def _workable(account, code):
    j = _get(f"https://apply.workable.com/api/v2/accounts/{account}/jobs/{code}")
    parts = [("", "description"), ("Requirements", "requirements"), ("Benefits", "benefits")]
    where = j.get("location") or {}
    return account.replace("-", " ").title(), j["title"], ", ".join(filter(None, (where.get("city"), where.get("region")))), "\n\n".join(
        f"{name}\n{text(j[key])}".strip() for name, key in parts if j.get(key))


def _eightfold(host, job_id, domain):
    j = _get(f"https://{host}/api/apply/v2/jobs/{job_id}?domain={domain}")
    return host.split(".")[0].title(), j["name"], j.get("location"), text(j["job_description"])


def _named_board(url, markup):
    """An employer's own page often loads the job from a hiring system, naming the board in its code and the job in the link."""
    query = parse_qs(urlsplit(url).query)
    number, code = query.get("gh_jid", [""])[0], query.get("ashby_jid", [""])[0]
    if number.isdigit() and (board := re.search(r"greenhouse\.io/(?:embed/job_(?:board|app)(?:/js)?\?for=|(?:v1/)?boards/)?([\w-]+)", markup)):
        return f"https://boards.greenhouse.io/{board[1]}/jobs/{number}"
    if re.fullmatch(UUID, code) and (board := re.search(r"jobs\.ashbyhq\.com/([\w%-][\w.%-]*)", markup)):
        return f"https://jobs.ashbyhq.com/{board[1]}/{code}"
    return ""


def _from_board(url, markup):
    """page()'s answer when the page names its hiring board and the board knows the job, or knows it's gone."""
    post, gone = feed(board) if (board := _named_board(url, markup)) else (None, False)
    if post:
        return {"title": f"{post['role']} at {post['company']}", "text": post["description"], "exact": post}
    return {"title": "", "text": "", "why": "closed"} if gone else None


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
    "job-boards.eu.greenhouse.io": (rf"/{NAME}/jobs/(\d+)", _greenhouse),
    "jobs.lever.co": (rf"/{NAME}/{UUID}", _lever),
    "jobs.eu.lever.co": (rf"/{NAME}/{UUID}", lambda site, job_id: _lever(site, job_id, "eu.")),
    "jobs.ashbyhq.com": (rf"/{NAME}/{UUID}", _ashby),
    "jobs.smartrecruiters.com": (rf"/{NAME}/(\d+)(?:-[^/]*)?", _smartrecruiters),
    "careers.smartrecruiters.com": (rf"/{NAME}/(\d+)(?:-[^/]*)?", _smartrecruiters),
    "apply.workable.com": (rf"/{NAME}/j/([0-9A-F]{{8,12}})", _workable),
    "atoz.amazon": (r"/[\w-]+/jobs/job/(\d+)", _amazon),
    "atoz.amazon.work": (r"/[\w-]+/jobs/job/(\d+)", _amazon),
    "www.amazon.jobs": (r"(?:/[\w-]+)?/jobs/(\d+)", _amazon),
    "jobs.apple.com": (r"/[\w-]+/details/([\d-]+)", _apple),
    "amazon.jobs": (r"(?:/[\w-]+)?/jobs/(\d+)", _amazon),
    "careers.oracle.com": (r"(?:/[\w-]+)?/sites/([\w-]+)/job/(\d+)", lambda *a: _oracle("eeho.fa.us2.oraclecloud.com", *a)),
    "apply.careers.microsoft.com": (r"/careers/job/(\d+)", _microsoft),
}


def feed(url):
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
    if re.fullmatch(r"[\w-]+\.eightfold\.ai", host):
        query = parse_qs(parts.query)
        number = next(iter(query.get("pid", []) or re.findall(r"/job/(\d+)", parts.path)), "")
        domain = query.get("domain", [host.split(".")[0] + ".com"])[0]
        if number.isdigit() and re.fullmatch(r"[\w.-]+", domain):
            found, args, fetch, guess = True, (host, number, domain), _eightfold, True
    if not found:
        args, fetch, guess = _own_site(parts), _greenhouse, True
    if not args:
        return None, False
    try:
        company, role, place, body, *given = fetch(*args)
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as e:  # try the page itself instead
        # Workday answers 403 with code S22 for a job that's been taken down.
        closed = getattr(e, "code", 0) in (404, 410) or getattr(e, "code", 0) == 403 and b'"S22"' in e.read(2000)
        return None, not guess and (closed or isinstance(e, StopIteration))
    given = {k: v for k, v in (given[0] if given else {}).items() if v}
    return {"company": company, "role": role, "description": (f"Location: {place}\n\n" if place else "") + body, **({"given": given} if given else {})}, False


def _check_public(url):
    """Links come from web searches and job posts, so none may reach this computer or its network."""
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


def picture(url):
    """An image from a public page, as it is. A big one isn't a logo."""
    _check_public(url)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*", "Accept-Encoding": "identity"})
    with urllib.request.build_opener(_Redirects, _Http, _Https, urllib.request.ProxyHandler({})).open(req, timeout=10) as res:
        data = res.read(1_000_001)
        if len(data) > 1_000_000:
            raise ValueError("too big for a logo")
        return data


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
            data = json.loads(markup[start:end], strict=False, object_hook=lambda d: {k[:1].lower() + k[1:]: v for k, v in d.items()})  # Cornerstone writes "Description"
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


def _public_socket(host, port):
    """A connection to a public address. It goes to the very address that was checked, so a second lookup can't answer differently."""
    if port not in (80, 443):
        raise ValueError("not a public web link")
    found = [a[4][0].split("%")[0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    for a in map(ipaddress.ip_address, found):
        if not (getattr(a, "ipv4_mapped", None) or a).is_global:
            raise ValueError("not a public web link")
    for n, address in enumerate(found):
        try:
            return socket.create_connection((address, port), timeout=15)
        except OSError:
            if n == len(found) - 1:
                raise
    raise OSError("no address")


class _Filter(socketserver.StreamRequestHandler):
    """The only way out for the browser: a proxy that refuses this computer and its network, whatever name a page uses for them."""
    timeout = 30

    def handle(self):
        try:
            method, target, _ = self.rfile.readline(65536).decode("latin-1").split()
            headers = []
            while (line := self.rfile.readline(65536)) not in (b"\r\n", b"\n", b""):
                headers.append(line)
            tunnel = method == "CONNECT"
            parts = urlsplit("//" + target if tunnel else target)
            if not tunnel and parts.scheme != "http":
                raise ValueError("not a public web link")
            there = _public_socket(parts.hostname, parts.port or 80)
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        with there, contextlib.suppress(OSError):
            if tunnel:
                self.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n")
                return self._pass_on(there)
            # One request per connection, so the next one is checked too.
            kept = [h for h in headers if not re.match(rb"(?:proxy-[\w-]*|connection|expect):", h, re.I)]
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            there.sendall(f"{method} {path} HTTP/1.1\r\n".encode("latin-1") + b"".join(kept) + b"Connection: close\r\n\r\n")
            left = next((int(h.split(b":")[1]) for h in headers if re.match(rb"content-length: *\d+\s*$", h, re.I)), 0)
            while left > 0 and (data := self.rfile.read1(min(left, 65536))):
                there.sendall(data)
                left -= len(data)
            self._answer(there)

    def _pass_on(self, there):
        if early := self.rfile.peek() if select.select([self.connection], [], [], 0)[0] else b"":
            there.sendall(self.rfile.read1(len(early)))
        ways = {self.connection: there, there: self.connection}
        while ready := select.select(list(ways), [], [], 30)[0]:
            for one in ready:
                if not (data := one.recv(65536)):
                    return
                ways[one].sendall(data)

    def _answer(self, there):
        """One answer from a site without encryption. It may not ask for a sign-in as if it were this proxy: on Windows, a browser would answer with the user's own."""
        there.settimeout(30)
        with there.makefile("rb") as said:
            code = b"100"
            while code[:1] == b"1":  # "wait", before the real one
                first, head = re.match(rb"HTTP/1\.[01] (\d{3})\b", said.readline(65536)), []
                code = first[1] if first else b"407"
                while (line := said.readline(65536)) not in (b"\r\n", b"\n", b"") and len(head) < 500:
                    head.append(line)
            if code == b"407":
                return self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            self.wfile.write(b"HTTP/1.1 " + code + b" \r\n" + b"".join(h for h in head if not re.match(rb"(?:proxy-[\w-]*|connection|keep-alive)\s*:", h, re.I)) + b"Connection: close\r\n\r\n")
            while data := said.read1(65536):
                self.wfile.write(data)


class _Proxy(socketserver.ThreadingTCPServer):
    daemon_threads, block_on_close = True, False


def _browser():
    """An installed browser that can open a page without a window, or ""."""
    if os.name == "nt":
        places = [os.environ[k] for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if k in os.environ]
        names = ("Google/Chrome/Application/chrome.exe", "BraveSoftware/Brave-Browser/Application/brave.exe", "Microsoft/Edge/Application/msedge.exe")
        return next((str(Path(p) / n) for n in names for p in places if (Path(p) / n).exists()), "")
    apps = [f"/Applications/{a}.app/Contents/MacOS/{a}" for a in ("Google Chrome", "Brave Browser", "Microsoft Edge", "Chromium")]
    return next((a for a in apps if Path(a).exists()), "") or next(filter(None, map(shutil.which, ("google-chrome", "chromium", "chromium-browser"))), "")


def _start(command, theirs_in, theirs_out):
    """The browser, taking commands from one pipe and answering on the other."""
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        import msvcrt
        pipes = [msvcrt.get_osfhandle(fd) for fd in (theirs_in, theirs_out)]
        for pipe in pipes:
            os.set_handle_inheritable(pipe, True)
        only = subprocess.STARTUPINFO(lpAttributeList={"handle_list": pipes})
        return subprocess.Popen([command[0], f"--remote-debugging-io-pipes={pipes[0]},{pipes[1]}", *command[1:]], startupinfo=only, creationflags=subprocess.CREATE_NO_WINDOW, **quiet)
    import fcntl
    # Elsewhere they have to be files 3 and 4. Numbers from 10 up keep ours clear of those.
    pipes = [fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10) for fd in (theirs_in, theirs_out)]
    try:
        return subprocess.Popen([sys.executable, "-ISc", f"import os, sys; os.dup2({pipes[0]}, 3); os.dup2({pipes[1]}, 4); os.execv(sys.argv[1], sys.argv[1:])", *command],
                                pass_fds=pipes, start_new_session=True, **quiet)
    finally:
        for fd in pipes:
            os.close(fd)


def _stop(run):
    """The browser, and the helpers it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(run.pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(run.pid, signal.SIGKILL)
    run.wait()


def _rendered(url):
    """The page after its scripts have run, for career sites that are empty without them. It's opened with an empty profile, so nothing of
    the user's is sent, and says it's an automated browser. Only for pages that let us in: a site that refuses is left alone."""
    exe = _browser()
    if not exe:
        return ""
    _check_public(url)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile, _Proxy(("127.0.0.1", 0), _Filter) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        theirs_in, ours_out = os.pipe()
        ours_in, theirs_out = os.pipe()
        run = _start([exe, "--headless=new", "--disable-gpu", "--no-first-run", "--mute-audio",
                      "--disable-extensions", f"--user-data-dir={profile}", f"--proxy-server=http://127.0.0.1:{proxy.server_address[1]}", "--proxy-bypass-list=<-loopback>",
                      "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                      "--remote-debugging-pipe", "about:blank"], theirs_in, theirs_out)
        for fd in (theirs_in, theirs_out):  # so a browser that stops is noticed at once
            os.close(fd)
        answers = queue.Queue()

        def listen():
            while more := os.read(ours_in, 1 << 20):
                answers.put(more)
            answers.put(b"")
        listener = threading.Thread(target=listen, daemon=True)
        listener.start()
        end, waiting, asked = time.monotonic() + 30, b"", 0

        def ask(method, session=None, **params):
            nonlocal waiting, asked
            asked += 1
            os.write(ours_out, json.dumps({"id": asked, "method": method, "params": params, **({"sessionId": session} if session else {})}).encode() + b"\0")
            while True:
                while b"\0" in waiting:
                    said, _, waiting = waiting.partition(b"\0")
                    if (said := json.loads(said)).get("id") == asked:
                        if "error" in said and method != "Runtime.evaluate":  # a page can't be looked at while it's changing
                            raise ValueError(said["error"])
                        return said.get("result", {})
                try:
                    more = answers.get(timeout=max(0, end - time.monotonic()))
                except queue.Empty:
                    more = b""
                if not more:
                    raise TimeoutError
                waiting += more
        page, same = "", 0
        try:
            ask("Browser.setDownloadBehavior", behavior="deny")  # before any page opens: none may save a file here
            tab = ask("Target.createTarget", url=url)["targetId"]
            session = ask("Target.attachToTarget", targetId=tab, flatten=True)["sessionId"]
            while time.monotonic() < end and same < 6:  # done when the job is there and settled, or nothing has changed for a while
                time.sleep(1)
                now = ask("Runtime.evaluate", session, expression="document.documentElement.outerHTML", returnByValue=True).get("result", {}).get("value", "")[:20_000_000]
                same, page = same + 1 if len(now) == len(page) else 0, now or page
                if same and _full(_read(page, url)["text"]):
                    break
        except (OSError, KeyError, ValueError):  # keep what was read so far
            pass
        finally:
            _stop(run)
            listener.join(5)  # it ends with the browser
            proxy.shutdown()
            for fd in (ours_out, ours_in):
                os.close(fd)
    return page


ABOUT_WORK = re.compile(r"qualification|requirement|responsibilit|what you.ll|you will|who you are|we.re looking for|experience (?:with|in)|about the (?:role|job)", re.I)


def _full(words):
    """Whether this reads like a whole posting, not a menu or an empty shell."""
    return len(words) > 1200 and len(set(m.lower() for m in ABOUT_WORK.findall(words))) > 1


def _script_text(markup):
    """Job text that a page keeps in its data for scripts to show."""
    out = []

    def walk(value):
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str) and len(value) > 300 and ABOUT_WORK.search(value) and (words := text(html.unescape(value))) not in out:
            out.append(words)
    for _, start, end, _ in _blocks(markup, r"<(script)[^<>]{0,1000}application/json[^<>]{0,1000}>"):
        try:
            walk(json.loads(markup[start:end], strict=False))
        except (ValueError, RecursionError):
            continue
    return "\n\n".join(out)[:60_000]


def _read(markup, url):
    title = next((markup[start:end] for _, start, end, _ in _blocks(markup, r"<(title)[^<>]*>")), "")
    body = _without(markup, r"<!--|<(script|style|svg|noscript|head|title|template)\b")
    body = text(re.sub(r"</(td|th|section|article|header|dt|dd)>", "\n", body))
    body = re.sub(r"(?m)^\s*[\[{][\"{].*$", "", body)  # settings some sites leave in the page as JSON
    return {"title": text(title) if title else url, "text": f"{_job_data(markup)}\n\n{body}".strip()}


def rendered(url):
    """page(), read with a browser. {"title": "", "text": ""} if that isn't possible."""
    try:
        markup = _rendered(url)
    except (OSError, ValueError):
        markup = ""
    return _from_board(url, markup) or _read(markup, url) if markup else {"title": "", "text": ""}


def page(url, browser=False):
    """{"title", "text"} of a public page. If it can't be read, {"title": "", "text": "", "why": closed|blocked|busy|down|unread}.
    browser: open it in a browser too if it looks empty without one."""
    url = re.sub(r"(\.csod\.com/ux/ats/careersite/\d+)/requisition/(\d+)/application", r"\1/home/requisition/\2", url)
    if job := re.fullmatch(r"(https?://[^/?#]+/[^?#]*\d[^?#]*)/(?:apply|application)/?((?:[?#].*)?)", url):  # the form's link, one step past the job
        found = page(job[1] + job[2], browser)
        if found["text"] or found["why"] != "unread":
            return found
    post, gone = feed(url)
    if post:
        return {"title": f"{post['role']} at {post['company']}", "text": post["description"], "exact": post}
    why = "closed" if gone else "unread"
    for attempt in (1, 2):
        try:
            markup = _html(url)
            break
        except urllib.error.HTTPError as e:
            return {"title": "", "text": "", "why": "closed" if gone or e.code in (404, 410) else "busy" if e.code == 429 else "down" if e.code >= 500 else "blocked" if e.code in (401, 403) else why}
        except (http.client.IncompleteRead, TimeoutError, ConnectionError):  # dropped partway, usually fine the second time
            if attempt == 2:
                return {"title": "", "text": "", "why": "closed" if gone else "down"}
        except urllib.error.URLError:  # no such address, or nothing answers there
            return {"title": "", "text": "", "why": "closed" if gone else "down"}
        except socket.gaierror:
            return {"title": "", "text": "", "why": "closed" if gone else "down"}
        except (OSError, ValueError, LookupError, http.client.HTTPException):
            return {"title": "", "text": "", "why": why}
    if found := _from_board(url, markup):
        return found
    found = _read(markup, url)
    if not _full(found["text"]) and (inside := _script_text(markup)):
        found["text"] += "\n\n" + inside
    if browser and not gone and not _full(found["text"]):
        better = rendered(url)
        if "exact" in better or "why" in better:
            return better
        found["text"] = max(better["text"], found["text"], key=len)
    return {**found, "why": why}
