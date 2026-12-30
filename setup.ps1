# Sets Selvedge up inside this folder, like setup.sh does on a Mac or Linux. Nothing outside it changes, and it never needs an administrator.
# Safe to run again: it only adds what's missing.
$ProgressPreference = "SilentlyContinue"
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = "1"
function Say($text) { Write-Host "`n$text" }
function Stop-Here($text) { Say $text; exit 1 }

$venv = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (!(Test-Path -LiteralPath $venv)) {
  $python = $null
  foreach ($try in @("py", "-3.14"), @("py", "-3.13"), @("py", "-3.12"), @("python"), @("python3")) {
    $more = @($try | Select-Object -Skip 1)
    if (!(Get-Command $try[0] -ErrorAction SilentlyContinue)) { continue }
    & $try[0] @more -c "import sys; sys.exit(sys.version_info < (3, 12))" *> $null
    if ($LASTEXITCODE -eq 0) { $python = $try; break }
  }
  if (!$python) { Stop-Here "Selvedge needs Python 3.12 or newer: https://www.python.org/downloads/" }
  $more = @($python | Select-Object -Skip 1)
  & $python[0] @more -m venv .venv
  if ($LASTEXITCODE -ne 0) { Stop-Here "Python couldn't set up its folder here." }
}
Say "Installing the Python packages"
& $venv -m pip install --quiet --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) { Stop-Here "The Python packages couldn't be installed. Run setup.cmd again to retry." }

if (!(Test-Path "BASE Resumes\*.tex")) {
  New-Item -ItemType Directory -Force "BASE Resumes" | Out-Null
  Copy-Item "Sample Resumes\*.tex" "BASE Resumes"
}

$try = "import engine; engine.build(next(iter(sorted((engine.ROOT / 'Sample Resumes').glob('*.tex')))).read_text())"
function Builds { & $venv -c $try *> $null; $LASTEXITCODE -eq 0 }
if (!(Builds)) {
  # LaTeX can't be installed in a path with spaces, but Windows usually has a short name for the folder that has none.
  $here = (New-Object -ComObject Scripting.FileSystemObject).GetFolder($PSScriptRoot).ShortPath
  if ($here -match "[^\x21-\x7e]") { Stop-Here "LaTeX can't be installed in a folder with spaces or accents in its path. Move this folder, for example to C:\selvedge, then run setup.cmd again." }
  Say "Downloading LaTeX, which makes the PDFs. It's about 100 MB and can take ten minutes or more."
  $bin = Join-Path $here ".texlive\bin\windows"
  if (!(Test-Path "$bin\pdflatex.exe")) {
    if (Test-Path ".texlive") { Remove-Item -Recurse -Force ".texlive" }  # left over from a download that stopped halfway
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("selvedge-" + [Guid]::NewGuid())
    New-Item -ItemType Directory $tmp | Out-Null
    try {
      foreach ($try in 1..5) {  # each try is sent on to a mirror, and now and then one is broken
        curl.exe -fsSL --proto "=https" -o "$tmp\install-tl.zip" "https://mirror.ctan.org/systems/texlive/tlnet/install-tl.zip"  # the mirror has to be a safe address too
        if ($LASTEXITCODE -eq 0) { break }
        Start-Sleep 3
      }
      if ($LASTEXITCODE -ne 0) { throw "The download failed. Check your connection." }
      Expand-Archive -LiteralPath "$tmp\install-tl.zip" -DestinationPath $tmp -ErrorAction Stop
      $to = ($here -replace "\\", "/") + "/.texlive"
      Set-Location -LiteralPath (Get-ChildItem -Directory $tmp | Select-Object -First 1).FullName
      Set-Content -Encoding ASCII selvedge.profile @"
selected_scheme scheme-basic
TEXDIR $to
TEXMFLOCAL $to/texmf-local
TEXMFSYSCONFIG $to/texmf-config
TEXMFSYSVAR $to/texmf-var
TEXMFCONFIG $to/texmf-config
TEXMFVAR $to/texmf-var
TEXMFHOME $to/texmf-local
instopt_adjustpath 0
instopt_portable 1
tlpdbopt_install_docfiles 0
tlpdbopt_install_srcfiles 0
"@
      cmd /c "install-tl-windows.bat -no-gui -profile selvedge.profile -no-interaction < nul > install.log 2>&1"
      if (!(Test-Path "$bin\pdflatex.exe")) { Get-Content install.log -Tail 20; throw "LaTeX's installer stopped." }
    } catch { Say "$_"; Stop-Here "LaTeX couldn't be installed. Run setup.cmd again to retry." }
    finally { Set-Location -LiteralPath $PSScriptRoot; Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
  }
  Set-Location $bin
  $said = cmd /c "tlmgr.bat install titlesec enumitem charter microtype < nul 2>&1"
  $failed = $LASTEXITCODE
  Set-Location -LiteralPath $PSScriptRoot
  if ($failed) { $said | Select-Object -Last 20; Stop-Here "LaTeX's packages couldn't be installed. Run setup.cmd again to retry." }
  if (!(Builds)) { Say "LaTeX is installed, but the sample resume didn't build:"; & $venv -c $try; exit 1 }
}

if (!(Get-Command claude -ErrorAction SilentlyContinue) -and !(Test-Path "$HOME\.local\bin\claude.exe")) {
  Say "Still to do: install Claude Code (https://code.claude.com/docs), run claude, and type /login."
}
Say "Ready. Start it with selvedge.cmd. It opens http://127.0.0.1:5050"
exit 0
