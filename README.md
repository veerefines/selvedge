<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/selvedge-logo-on-dark.svg">
    <img src="brand/selvedge-logo-on-light.svg" alt="Selvedge" width="380">
  </picture>
</p>

<p align="center"><b>Tailors your resume to a job, honestly.</b><br>Runs on your own computer, with your own Claude plan.</p>

![A resume being tailored: suggested edits on the left, the finished PDF on the right](docs/tailor.jpg)

Paste a job link or description. Selvedge picks the closest of your LaTeX resumes, suggests edits you approve one by one, and builds the PDF.

1. **Reads the job:** requirements, conditions that can rule you out, and keywords. Anything the description doesn't literally say is dropped.
2. **Researches the company** and similar recent postings. Company claims need a quote found on the page they link to. Keyword counts are made by code on the postings' own text.
3. **Suggests edits:**
   - **Hem** makes small ones. Employers, titles, dates and numbers are locked, and every added keyword needs evidence from the same role or project.
   - **Recut** asks what your resume leaves out, then rebuilds it.
4. **Builds the PDF**, scores it, and checks what a parser reads back out of it.

Every PDF you build is kept under the job's **Versions** tab. Mark the one you apply with as final: it gets a green bar and counts as the resume used for that job.

**Mark as applied** labels a job with the date, here only: your Google Sheet isn't changed. **Delete job** asks first, then moves it to `data/deleted`, with an Undo right after. To erase it for good, empty that folder.

**Applications** charts your tracker, a Google Sheet, read again each time you open Selvedge: every application by outcome, when answers come, comparisons, and what needs your attention. Click any part of a chart to see the applications behind it.

![Every application as a coloured patch, grouped by month, with totals above](docs/applications.jpg)

**Background** holds facts you've approved, typed in or found in your Claude chats.

The people, companies and applications in these pictures are invented.

## Set up

You need:

- **Python 3.13**
- **[Claude Code](https://code.claude.com/docs)**, signed in with your own paid Claude plan: run `claude`, then type `/login`
- **LaTeX**, for the PDFs
  - macOS: `brew install --cask basictex`, open a new Terminal window, then `sudo tlmgr update --self` and `sudo tlmgr install titlesec enumitem charter`
  - Debian or Ubuntu: `sudo apt install texlive-latex-extra texlive-fonts-recommended`

Selvedge is developed on a Mac. Linux is untested, Windows isn't expected to work yet, and the new role alerts are Mac only.

```sh
git clone https://github.com/veerefines/selvedge.git && cd selvedge
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp -R "Sample Resumes" "BASE Resumes"    # then swap in your own
.venv/bin/python app.py                  # and open http://127.0.0.1:5050
```

`BASE Resumes` stays out of git. Your resumes need the same layout as the samples, an invented person's, because Selvedge finds its way around by those macros. The part of each file name after the last `_` is what Selvedge calls that resume.

Selvedge shares your Claude plan's limits. It ignores API keys and stops if a request would use paid credits. To rule those out completely, keep usage credits off under Settings, Usage on claude.ai. Don't let other people use it through your login, and don't put it on a public address: it has no accounts or passwords.

To use your Claude chats, export them (Settings, Privacy, Export data) and unzip into a folder named `Claude Export` here.

To see your application tracker, share the Google Sheet as "Anyone with the link, Viewer", open its applications tab, and save that address in `data/sheet.json` as `{"url": "https://docs.google.com/spreadsheets/d/.../edit?gid=..."}`. The tab needs the columns Date Applied, Company, Job Title and Current Stage. Selvedge never writes to it, and doesn't keep recruiter details or notes. It does look in Next Action and Notes for the date of a rejection, and keeps only that date. Anyone who gets the link can read every tab.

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
- `Sample Resumes/`, `brand/`, `docs/`: the invented resumes, the logo, and the pictures above.
- `data/`: your jobs, their saved versions, approved facts, and the link to your tracker with its last good copy. Not backed up anywhere.

Resume text, job descriptions, approved facts and the chats you tick are sent to Claude under your Claude account's privacy settings.

The 0-100 score is Selvedge's own: Impact 40, Presentation 30, Competencies 30. It is modelled on VMock's categories, won't match VMock's number, and doesn't predict how an employer's system ranks you. The ATS check only tests whether the PDF can be read.

## Contributing

Bug reports and ideas are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md), and [SECURITY.md](SECURITY.md) for anything that could put people's data at risk.

## Licence

Copyright (C) 2026 Varun Shivaji Ghorpade.

Selvedge is free software under the [GNU Affero General Public License, version 3](LICENSE) only. You can use, change and share it. If you share a changed version, or let people use one over a network, you have to offer them its source code under the same licence. It comes with no warranty.
