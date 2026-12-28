"""Sign-ins for employers' own application sites, such as Workday, where each employer needs an account. The passwords are made here,
one per employer, and kept in the Mac's Keychain. Only the site and email are kept in Selvedge's folder. Nothing here goes to Claude."""
import re
import secrets
import string
import subprocess

from engine import ResumeError

SITES = (".myworkdayjobs.com", ".myworkdaysite.com")
SIGNS = "!#%+-_"  # none that mean something to the security program's own command line
KEYCHAIN = []  # tests use one of their own


def site(host):
    """The host if it's an employer's Workday site. The browser says which page it is, so this decides where a password may go."""
    host = str(host).lower()
    if not re.fullmatch(r"[a-z0-9.-]+", host) or not host.endswith(SITES):
        raise ResumeError("Selvedge only makes accounts on Workday sites.")
    return host


def make():
    """20 characters with one of each kind Workday asks for."""
    kinds = (string.ascii_lowercase, string.ascii_uppercase, string.digits, SIGNS)
    chars = [secrets.choice(k) for k in kinds] + [secrets.choice("".join(kinds)) for _ in range(16)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _security(*args, **options):
    try:
        return subprocess.run(["/usr/bin/security", *args, *([] if "input" in options else KEYCHAIN)], capture_output=True, text=True, timeout=60, **options)
    except (OSError, subprocess.TimeoutExpired):
        raise ResumeError("The Mac's Keychain couldn't be reached. Make up a password on the page instead.")


def password(host, email):
    """The saved password, or None."""
    got = _security("find-generic-password", "-s", f"Selvedge: {site(host)}", "-a", email, "-w")
    return got.stdout.rstrip("\n") if got.returncode == 0 else None


def keep(host, email, secret):
    if not re.fullmatch(r"[^\s\"'\\]+@[^\s\"'\\]+", email):
        raise ResumeError("Check the email in your answers first.")
    # Sent as input, because other programs can see a command's arguments.
    _security("-i", input=f'add-generic-password -U -s "Selvedge: {site(host)}" -a "{email}" -w "{secret}" {" ".join(KEYCHAIN)}\n')
    if password(host, email) != secret:
        raise ResumeError("The password couldn't be saved in the Mac's Keychain, so it wasn't used.")


def forget(host, email):
    _security("delete-generic-password", "-s", f"Selvedge: {site(host)}", "-a", email)
