#!/bin/sh
# Sets Selvedge up inside this folder. Nothing outside it changes, and it never needs your password.
# Safe to run again: it only adds what's missing.
set -eu
cd "$(dirname "$0")"
say() { printf '\n%s\n' "$1"; }

python=""
for p in python3.14 python3.13 python3.12 python3; do
  if command -v "$p" >/dev/null && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then python=$p; break; fi
done
[ -n "$python" ] || { say "Selvedge needs Python 3.12 or newer: https://www.python.org/downloads/"; exit 1; }

say "Installing the Python packages"
[ -x .venv/bin/python ] || "$python" -m venv .venv || { say "On Debian or Ubuntu, run: sudo apt install python3-venv"; exit 1; }
.venv/bin/python -m pip --version >/dev/null 2>&1 || .venv/bin/python -m ensurepip >/dev/null  # some tools make a .venv without it
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt

if ! ls "BASE Resumes"/*.tex >/dev/null 2>&1; then
  mkdir -p "BASE Resumes" && cp "Sample Resumes"/*.tex "BASE Resumes/"
fi

builds() {
  .venv/bin/python -c 'import engine; engine.build(next(iter(sorted((engine.ROOT / "Sample Resumes").glob("*.tex")))).read_text())' 2>/dev/null
}
if ! builds; then
  case "$PWD" in *" "*) say "LaTeX can't be installed in a path with spaces. Move this folder, then run setup.sh again."; exit 1;; esac
  say "Downloading LaTeX, which makes the PDFs. It's about 100 MB and can take several minutes."
  ls .texlive/bin/*/pdflatex >/dev/null 2>&1 || rm -rf .texlive  # left over from a download that stopped halfway
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
  if [ ! -d .texlive ]; then
    for try in 1 2 3 4 5; do  # each try is sent on to a mirror, and now and then one is broken
      curl -fsSL --proto =https -o "$tmp/tl.tar.gz" https://mirror.ctan.org/systems/texlive/tlnet/install-tl-unx.tar.gz && tar -xzf "$tmp/tl.tar.gz" -C "$tmp" --strip-components 1 && break
      [ "$try" -lt 5 ] || { say "The download failed. Check your connection, then run setup.sh again."; exit 1; }
      sleep 3
    done
    cat > "$tmp/profile" <<END
selected_scheme scheme-basic
TEXDIR $PWD/.texlive
TEXMFLOCAL $PWD/.texlive/texmf-local
TEXMFSYSCONFIG $PWD/.texlive/texmf-config
TEXMFSYSVAR $PWD/.texlive/texmf-var
TEXMFCONFIG $PWD/.texlive/texmf-config
TEXMFVAR $PWD/.texlive/texmf-var
TEXMFHOME $PWD/.texlive/texmf-local
instopt_adjustpath 0
instopt_portable 1
tlpdbopt_install_docfiles 0
tlpdbopt_install_srcfiles 0
END
    perl "$tmp/install-tl" -profile "$tmp/profile" -no-interaction >"$tmp/log" 2>&1 || { tail -20 "$tmp/log"; say "LaTeX couldn't be installed. Run setup.sh again to retry."; exit 1; }
  fi
  tlmgr=$(ls "$PWD"/.texlive/bin/*/tlmgr | head -1)
  "$tlmgr" install titlesec enumitem charter microtype >"$tmp/log" 2>&1 || { tail -20 "$tmp/log"; exit 1; }
  builds || { say "LaTeX is installed, but the sample resume didn't build:"; .venv/bin/python -c 'import engine; engine.build(next((engine.ROOT / "Sample Resumes").glob("*.tex")).read_text())' 2>&1 | tail -5; exit 1; }
fi

command -v claude >/dev/null || say "Still to do: install Claude Code (https://code.claude.com/docs), run claude, and type /login."
say "Ready. Start it with: .venv/bin/python app.py"
echo "Then open http://127.0.0.1:5050"
