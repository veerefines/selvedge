# Selvedge

Give it a job link or description and it tailors one of the resumes in `BASE Resumes` to that job, as a PDF. It runs only on this Mac.

For each job it:

1. Reads the description: requirements, conditions that can rule you out, and keywords. Anything the description doesn't literally say is dropped.
2. Researches the company and similar recent postings. Company claims need a quote found on the page they link to. Keyword counts are made by code on the postings' own text.
3. Suggests edits:
   - **Hem** makes small ones. Employers, titles, dates and numbers are locked, and every added keyword needs evidence from the same role or project.
   - **Recut** asks what your resume leaves out, then rebuilds it.
4. Builds the PDF, scores it, and checks what a parser reads back out of it.

Every PDF you build is kept under the job's **Versions** tab. Mark the one you apply with as final: it gets a green bar and counts as the resume used for that job.

**Applications** sums up your tracker sheet, read again each time you open Selvedge.

**Background** holds facts you've approved, typed in or found in your Claude chats.

## Set up

```sh
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements.txt
claude           # then type /login and choose your Claude plan
```

Selvedge runs [Claude Code](https://code.claude.com/docs) with your own Claude plan, so it shares your plan's limits. It ignores API keys and stops if a request would use paid credits. To rule those out completely, keep usage credits off under Settings, Usage on claude.ai. Don't let other people use it through your login.

Put your LaTeX resumes in a folder named `BASE Resumes`, which stays out of git. They need the same layout as the ones in `Sample Resumes`, an invented person's, because Selvedge finds its way around by those macros. To try it out, copy that folder. The part of each file name after the last `_` is what Selvedge calls that resume.

PDFs need `pdflatex` with the `titlesec`, `enumitem` and `charter` packages. A private copy of BasicTeX is in `.texlive`. If you delete it, install BasicTeX, then run `sudo tlmgr install titlesec enumitem charter`.

To use your Claude chats, export them (Settings, Privacy, Export data) and unzip into a folder named `Claude Export` here.

To see your application tracker, share the Google Sheet as "Anyone with the link, Viewer", open its applications tab, and save that address in `data/sheet.json` as `{"url": "https://docs.google.com/spreadsheets/d/.../edit?gid=..."}`. The tab needs the columns Date Applied, Company, Job Title and Current Stage. Selvedge never writes to it, and doesn't keep recruiter details or notes. Anyone who gets the link can read every tab.

## Run

```sh
.venv/bin/python app.py    # then open http://127.0.0.1:5050
.venv/bin/python -m unittest
```

## New role alerts

```sh
.venv/bin/python watch.py install      # check directconsideration.com every 10 minutes, also after a restart
.venv/bin/python watch.py uninstall    # stop
```

Alerts come as Mac notifications while this Mac is awake; anything missed is picked up when it wakes. The roles are listed under New roles.

## Where things are

- `engine.py`: reads the LaTeX, checks edits, builds PDFs, scores. No AI.
- `postings.py`: names the hiring system behind a link, and reads Greenhouse, Lever, Ashby, Workday, Oracle, Amazon, Microsoft and Apple postings from their public feeds. Downloads other pages, public addresses only.
- `tracker.py`: reads the tracker sheet and adds it up. No AI.
- `watch.py`: finds new roles and sends the alerts. No AI.
- `ai.py`: the Claude calls. Those that search the web never get resume, profile or chat text.
- `app.py`, `index.html`: the server and its page.
- `data/`: your jobs, their saved versions, approved facts, and the link to your tracker with its last good copy. Not backed up anywhere.

Resume text, job descriptions, approved facts and the chats you tick are sent to Claude under your Claude account's privacy settings.

The 0-100 score is Selvedge's own: Impact 40, Presentation 30, Competencies 30. It is modelled on VMock's categories, won't match VMock's number, and doesn't predict how an employer's system ranks you. The ATS check only tests whether the PDF can be read.

## Licence

Copyright (C) 2026 Varun Shivaji Ghorpade.

Selvedge is free software under the [GNU Affero General Public License, version 3](LICENSE) only. You can use, change and share it. If you share a changed version, or let people use one over a network, you have to offer them its source code under the same licence. It comes with no warranty.
