"""Company logos, from the job pages you already have links to. No logo service is asked, since it would learn which companies you look at."""
import html
import os
import re
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

import postings

DIR = Path(__file__).resolve().parent / "data" / "logos"
AGAIN = 14 * 86400  # one that wasn't found is looked for again after this long
KINDS = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif", b"\x00\x00\x01\x00": "image/x-icon"}
LATER = 3600  # and one whose site didn't answer, after this long
WAITING, FAILED, LOCK, POOL = set(), {}, threading.Lock(), ThreadPoolExecutor(6, "logo")


class Later(Exception):
    """The site didn't answer, which says nothing about whether it has a logo."""


# Where the picture a page gives for sharing is the employer's logo. Elsewhere it's often a photo, or the hiring system's own.
SHARED = re.compile(r"(?:^|\.)(?:greenhouse\.io|ashbyhq\.com|smartrecruiters\.com|paylocity\.com|oraclecloud\.com|eightfold\.ai|lever\.co)$")
# Sites that post for many employers, so their own icon says nothing about this one.
BOARDS = re.compile(r"(?:^|\.)(?:" + "|".join(map(re.escape, (*postings.SYSTEMS, "swejoblists.com", "cloud.sap", "jobright.ai", "linkedin.com", "indeed.com", "simplify.jobs", "ripplematch.com", "joinhandshake.com", "brassring.com",
    "clearcompany.com", "paycor.com", "recruitingbypaycor.com", "paylocity.com", "paycomonline.net", "dover.io", "dover.com", "applytojob.com", "ycombinator.com", "workatastartup.com", "wellfound.com", "builtin.com", "glassdoor.com",
    "ziprecruiter.com", "dayforcehcm.com", "csod.com", "avature.net", "phenompeople.com", "breezy.hr", "recruitee.com", "teamtailor.com", "zohorecruit.com", "isolvedhire.com", "applicantpro.com", "ukg.com", "ukg.net", "hirebridge.com", "jazz.co", "jazzhr.com",
    "jibeapply.com", "silkroad.com", "pinpointhq.com", "notion.site", "docs.google.com", "forms.gle", "github.com", "saashr.com", "trinethire.com", "myworkdaysite.com", "governmentjobs.com", "peopleadmin.com", "bit.ly", "lnkd.in",
    "comeet.com", "gusto.com", "careerpuck.com", "dice.com", "happydance.dev", "kula.ai", "njoyn.com", "rippling-ats.com", "sapsf.com"))) + r")$")
OURS = ("swejoblists.com", "workable.com", "cloud.sap", "applytojob.com")  # but these show the employer's logo in a place of their own


def key(company):
    """One name for a company however it's written: "NVIDIA" and "Nvidia, Inc." are the same."""
    name = re.sub(r"[^\w+]+", " ", company.casefold()).strip()
    return re.sub(r"(?: (?:inc|incorporated|llc|ltd|limited|corp|corporation|co|company|plc|gmbh|lp|llp))+$", "", name).replace(" ", "-")[:80]


def kind(data):
    """The type of a picture, from what's in it, or "" if it isn't one."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    head = data[:3000].lstrip()
    while head.startswith((b"<?", b"<!")):  # what can come before an SVG begins; one pattern for all of it can take for ever
        head = head.partition(b"-->" if head.startswith(b"<!--") else b">")[2].lstrip()
    return next((k for start, k in KINDS.items() if data.startswith(start)), "image/svg+xml" if re.match(rb"<svg\b", head) else "")


def _tags(markup, names):
    """[(name, attributes)]. A tag stops at the next "<", so a page of unclosed ones is still read quickly."""
    return [(m[1].lower(), _attributes(m[0])) for m in re.finditer(rf"<({names})\b[^<>]{{1,2000}}>", markup[:1_500_000], re.I)]


def _attributes(tag):
    return {k.lower(): html.unescape(a or b or c) for k, a, b, c in re.findall(r"""(?<![\w:-])([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", tag)}


def on_page(markup, url, company):
    """Links to what could be this employer's logo, likeliest first."""
    host, out = urlsplit(url).hostname or "", []
    tags = _tags(markup, "meta|img|link")
    if SHARED.search(host):
        out += [a.get("content", "") for t, a in tags if t == "meta" and "og:image" in (a.get("property"), a.get("name"))]
        if host.endswith("greenhouse.io"):
            out = [x for x in out if "/logos/" in x]  # some put a photo there
        if host.endswith("eightfold.ai"):
            out += [a.get("href", "") for t, a in tags if t == "link" and "icon" in a.get("rel", "").lower() and "/careers/" in a.get("href", "")]
    elif host.endswith("workable.com"):
        out += [a.get("href", "") for t, a in tags if t == "link" and "icon" in a.get("rel", "").lower() and "/accounts/" in a.get("href", "")]
    elif host.endswith("swejoblists.com"):
        out += [a.get("src", "") for t, a in tags if t == "img" and key(a.get("alt", "")) == key(company) and "/logo/" in a.get("src", "")]
    elif host.endswith("applytojob.com"):  # its own logo can be there too
        out += [a.get("src", "") for t, a in tags if t == "img" and re.search(r"/customer_[^/]+/logos/", a.get("src", ""))]
    else:
        own = not BOARDS.search(host)
        icon = lambda word: [a.get("href", "") for t, a in tags if t == "link" and word in a.get("rel", "").lower().split() and not BOARDS.search(urlsplit(urljoin(url, a.get("href", ""))).hostname or "")]
        out += icon("apple-touch-icon") if own else []
        out += [a.get("src", "") for t, a in tags if t == "img" and "logo" in " ".join((a.get("src", ""), a.get("class", ""), a.get("alt", ""), a.get("id", ""))).lower()][:1]
        out += [*icon("icon"), "/apple-touch-icon.png", "/favicon.ico"] if own else []
    return [l for l in (urljoin(url, x.strip()) for x in dict.fromkeys(out) if x.strip()) if l.startswith("https://")][:6]


def workday(url):
    """Where Workday keeps an employer's logo. It turns programs away, so if the company's own site has none, the page shows it from there, as any website would."""
    parts = urlsplit(url)
    site = next((p for p in parts.path.split("/") if p and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", p)), "")
    return f"https://{parts.hostname}/{quote(unquote(site))}/assets/logo" if site and (parts.hostname or "").endswith(".myworkdayjobs.com") else ""


def _home(company):
    """The company's own website, if its name is the address and the page says it's theirs: www.reddit.com for Reddit. Otherwise ("", "")."""
    name = key(company)
    if len(name) < 4 or not re.fullmatch(r"[a-z0-9-]+", name):
        return "", ""
    url = f"https://www.{name.replace('-', '')}.com/"
    markup = postings._html(url)
    title = re.search(r"<title\b[^<>]{0,300}>([^<]{1,300})", markup[:400_000], re.I)
    said = [html.unescape(title[1]) if title else "", *(a.get("content", "")[:100] for _, a in _tags(markup, "meta") if a.get("property") == "og:site_name")]
    return (url, markup) if any(f"-{name}-" in f"-{key(s)}-" for s in said) else ("", "")


def _main(host):
    """https://www.roblox.com/ for careers.roblox.com."""
    parts = host.split(".")
    return f"https://www.{'.'.join(parts[-3 if len(parts) > 2 and parts[-2] in ('co', 'com', 'ac', 'org', 'gov') else -2:])}/"


def _passing(error):
    """Whether a site might answer another time. A page that isn't there, or isn't allowed, won't."""
    return error.code == 429 or error.code >= 500 if isinstance(error, urllib.error.HTTPError) else isinstance(error, OSError)


def _anothers(company, data):
    """The same picture for two employers is their hiring system's own."""
    first = key(company).split("-")[0]
    return DIR.is_dir() and any(p.stat().st_size == len(data) and p.name.split("-")[0] != first and p.read_bytes() == data for p in DIR.iterdir() if p.suffix != ".part")


def find(company, urls):
    """The picture, b"" if there isn't one, or Later. The sites that give one reliably are asked first."""
    unsure = False
    host = lambda u: urlsplit(u).hostname or ""
    for url in sorted(dict.fromkeys(urls), key=lambda u: (not SHARED.search(host(u)), not host(u).endswith("swejoblists.com"), bool(BOARDS.search(host(u)))))[:4] + [""]:
        try:
            if workday(url):
                continue
            if not url:
                url, markup = _home(company)
                links = on_page(markup, url, company) if url else []
            elif BOARDS.search(host(url)) and not SHARED.search(host(url)) and not host(url).endswith(OURS):
                continue
            elif SHARED.search(host(url)) or BOARDS.search(host(url)):
                links = on_page(postings._html(url), url, company)
            else:  # an employer's own careers page can carry its hiring system's icon, so its main site goes first
                links = []
                for page in dict.fromkeys((_main(host(url)), url)):
                    try:
                        links += on_page(postings._html(page), page, company)
                    except (OSError, ValueError) as e:
                        unsure |= _passing(e)
        except Exception as e:  # whatever a website does, it's only a picture
            unsure |= _passing(e)
            continue
        for link in links:
            try:
                data = postings.picture(link)
            except Exception as e:
                unsure |= _passing(e)
                continue
            if kind(data) and len(data) > 100 and not _anothers(company, data):
                return data
    if unsure:
        raise Later
    return b""


def _keep(company, urls):
    try:
        data = find(company, urls)
        DIR.mkdir(parents=True, exist_ok=True)
        part = DIR / f"{key(company)}.{os.getpid()}.part"
        part.write_bytes(data)
        part.replace(DIR / key(company))
    except (Later, OSError):
        FAILED[key(company)] = time.time()
    finally:
        with LOCK:
            WAITING.discard(key(company))


def have(wanted):
    """{company: its logo's address, "" if there isn't one, None while it's being looked for}, for {company: its links}."""
    out = {}
    for company, urls in wanted.items():
        name = key(company)
        try:
            about = (DIR / name).stat() if name else None
        except OSError:
            about = None
        if about and about.st_size:
            out[company] = f"/api/logo/{name}?v={int(about.st_mtime)}"
        elif not name or not urls or about and time.time() - about.st_mtime < AGAIN or time.time() - FAILED.get(name, 0) < LATER:
            out[company] = next(filter(None, map(workday, urls)), "") if name else ""
        else:
            out[company] = None
            with LOCK:
                if name not in WAITING:
                    WAITING.add(name)
                    POOL.submit(_keep, company, urls)
    return out
