"""Sign-ins for employers' own application sites, such as Workday and SuccessFactors, where each employer needs an account. The passwords are made here,
one per employer unless you set your own, and kept in the Mac's Keychain or Windows' Credential Manager. Only the site and email are kept in Selvedge's folder. Nothing here goes to Claude."""
import os
import re
import secrets
import string
import subprocess
from urllib.parse import parse_qs, urlsplit

import windows
from engine import ResumeError

SIGNS = "!#%+-_"  # none that mean something to the security program's own command line
KEYCHAIN = []  # tests use one of their own
WINDOWS = os.name == "nt"


USUAL = "usual.selvedge.local"  # where your own password for new accounts is kept, beside the employers' ones
USUAL_EMAIL = "usual@selvedge.local"  # it isn't tied to one of your emails


def fits(secret):
    """Your own password, if most employers' sites would take it. Plain keys only, because it's sent on as part of a command."""
    if not re.fullmatch(r"[!#-\[\]-~]{8,64}", str(secret)) or not all(re.search(k, secret) for k in ("[a-z]", "[A-Z]", "[0-9]", "[^A-Za-z0-9]")):
        raise ResumeError("Employers' sites want at least 8 characters, with a capital, a small letter, a number and a sign such as ! or #. Leave out spaces, quotes and backslashes.")
    return secret


def site(host):
    """The name a sign-in is kept under: the site's address, then the employer where several share one."""
    if not re.fullmatch(r"([a-z0-9-]+\.)+[a-z]{2,}(/[\w-]{1,60})?", str(host)):
        raise ResumeError("Selvedge can't make an account on this site. Make it on the page instead.")
    return host


def place(url):
    """site() for a page. Each one gets a password of its own, so a site can only ever be given its own."""
    u = urlsplit(str(url))
    host, query = (u.hostname or "").lower(), parse_qs(u.query)
    shared = ((query.get("company") or query.get("career_company") or [""])[0] if re.search(r"\.(successfactors|sapsf)\.(com|eu)$", host)
              else (re.search(r"/recruiting/([^/]+)", u.path) or ["", ""])[1] if host.endswith(".myworkdaysite.com") else "")
    return site((host if u.scheme == "https" else "") + (f"/{shared}" if shared else ""))  # an employer it can't write down is refused, not taken for another


def make():
    """16 characters with one of each kind. SuccessFactors takes no more than 18."""
    kinds = (string.ascii_lowercase, string.ascii_uppercase, string.digits, SIGNS)
    chars = [secrets.choice(k) for k in kinds] + [secrets.choice("".join(kinds)) for _ in range(12)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _security(*args, **options):
    try:
        return subprocess.run(["/usr/bin/security", *args, *([] if "input" in options else KEYCHAIN)], capture_output=True, text=True, timeout=60, **options)
    except (OSError, subprocess.TimeoutExpired):
        raise ResumeError("The Mac's Keychain couldn't be reached. Make up a password on the page instead.")


def password(host, email):
    """The saved password, or None."""
    if WINDOWS:
        return windows.password(f"Selvedge: {site(host)}", email)
    got = _security("find-generic-password", "-s", f"Selvedge: {site(host)}", "-a", email, "-w")
    return got.stdout.rstrip("\n") if got.returncode == 0 else None


def keep(host, email, secret):
    if not re.fullmatch(r"[^\s\"'\\]+@[^\s\"'\\]+", email):
        raise ResumeError("Check the email in your answers first.")
    if WINDOWS:
        windows.keep(f"Selvedge: {site(host)}", email, secret)
    else:  # sent as input, because other programs can see a command's arguments
        _security("-i", input=f'add-generic-password -U -s "Selvedge: {site(host)}" -a "{email}" -w "{secret}" {" ".join(KEYCHAIN)}\n')
    if password(host, email) != secret:
        raise ResumeError("The password couldn't be saved on this computer, so it wasn't used.")


def forget(host, email):
    if WINDOWS:
        return windows.forget(f"Selvedge: {site(host)}", email)
    _security("delete-generic-password", "-s", f"Selvedge: {site(host)}", "-a", email)
