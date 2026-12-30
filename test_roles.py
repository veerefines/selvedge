"""Finding roles: the visa rule in a posting, and checking by hand. Run with: python -m unittest test_roles"""
import json
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import app
import match
import store
import watch

store.FILE = None  # a test that needs one gives it a place

NO = """We are unable to sponsor visas for this role.
We’re not able to provide visa sponsorship at this time.
We do not offer visa sponsorship.
We don't sponsor H-1B visas.
Visa sponsorship is not available for this position.
Sponsorship will not be provided.
Visa sponsorship: No
No visa sponsorship is available.
Not eligible for sponsorship.
This role is not eligible for immigration sponsorship.
Applicants must be authorized to work in the U.S. without sponsorship now or in the future.
Must be legally authorized to work in the United States without the need for employer sponsorship.
Candidates must not require sponsorship now or in the future.
We will not sponsor applicants who may need a work visa.
Applicants who require sponsorship will not be considered.
Candidates requiring visa sponsorship should not apply.
Acme is currently unable to consider applicants who would require current or future sponsorship for employment authorization.
You must be authorized to work in the U.S. We are unable to sponsor visas.
We do not accept candidates on OPT or CPT.
CPT and OPT are not accepted.
Must be a U.S. citizen to support our government customer.
Must be a U.S. citizen.
Must be a US Citizen or permanent resident.
U.S. citizenship is required.
This job requires United States citizenship.
Only U.S. citizens are eligible for this role.
Must be a U.S. Person due to ITAR.
Must be a U.S. Person due to export-controlled work; U.S. clearance eligibility may be required on some programs.
Ability to obtain and maintain a DoD security clearance.
Must have an active TS/SCI clearance.
Active Secret clearance required.""".split("\n")
YES = """We sponsor visas.
We're not a consulting firm. We sponsor H-1B visas.
We do sponsor visas!
We will sponsor H-1B visas for this role.
H-1B sponsorship available.
Visa sponsorship is available for this position.
We offer visa sponsorship and relocation support.
We are able to provide H-1B and green card sponsorship.
Visa sponsorship: Yes
This role is eligible for visa sponsorship.
CPT/OPT accepted.
Students on CPT or OPT are welcome to apply.
We accept OPT and CPT candidates.
Visa sponsorship: We do sponsor visas! However, we aren't able to successfully sponsor visas for every role and every candidate.""".split("\n")
UNCLEAR = """Must be authorized to work in the U.S.
Applicants must be legally authorized to work in the United States.
Will you now or in the future require visa sponsorship?
Are you authorized to work in the U.S. without sponsorship?
No prior experience is needed and we offer visa sponsorship.
Candidates who do not need sponsorship are welcome to apply.
We consider candidates with or without sponsorship needs.
Visa sponsorship may be available for some candidates.
We may not be able to sponsor visas.
Sponsorship is decided on a case-by-case basis.
We aren't able to sponsor visas for every role.
If you do not have work authorization, we will sponsor you for a visa.
Candidates who do not need sponsorship are preferred.
Needing sponsorship will not affect your application.
We accept OPT and CPT, but we cannot sponsor H-1B visas.
We sponsor UK Skilled Worker visas.
We consider all applicants without regard to race, citizenship status or national origin.
We do not discriminate based on citizenship or immigration status.
U.S. citizenship is not required.
No security clearance required.
Security clearance required: None
Active security clearance is a plus.
A security clearance may be required.
Must be a U.S. citizen or otherwise authorized to work in the U.S.
Must be a U.S. person or able to obtain authorization from the U.S. Department of State.
To conform to U.S. Government export regulations, applicant must be a (i) U.S. citizen or national, (ii) U.S. lawful, permanent resident, (iii) Refugee under 8 U.S.C. § 1157, or be eligible to obtain the required authorizations from the U.S. Department of State.
Must be a U.S. person. If you are not, you may be subject to obtaining an export license.
We take part in E-Verify and check that you're authorized to work.
U.S. citizen
Company sponsored events and lunches.
We don't require a cover letter, and you can opt out of emails.
You will build software that U.S. citizens use every day.
You'll build a platform that only US citizens can use to file taxes.
We build tools for teams that need active security clearances.
Some roles require an active security clearance.
Applicants must be US citizens, green card holders, or F-1 students.
Federal law requires us to verify that you are a US citizen or allowed to work.
There is no limit on visa sponsorship.
No visa sponsorship is needed for this role.
Interns do not receive visa sponsorship; full-time employees do.
No-cost company-sponsored life insurance.
Company-sponsored benefits are not available to interns.
Work without supervision and report to executive sponsors.
Must be authorized to work in the US without sponsorship (OPT/CPT accepted).
We accept CPT/OPT and do not sponsor H-1B visas.
We do not sponsor visas, though we accept CPT/OPT.
We do not offer visa sponsorship. Candidates on CPT or OPT are eligible.
Active Secret clearance
Experience supporting CPT and ICD-10 coding.""".split("\n")


class Visa(unittest.TestCase):
    def test_each_sentence(self):
        for want, said in (("no", NO), ("yes", YES), ("", UNCLEAR)):
            for text in said:
                with self.subTest(text):
                    self.assertEqual(match.visa(text), want)

    def test_whole_postings(self):
        self.assertEqual(match.visa("Build things.\n- Know Go\n- Must be a U.S. citizen.\nEqual opportunity employer."), "no")
        self.assertEqual(match.visa("We sponsor visas.\nWe do not offer visa sponsorship."), "")  # it says both
        self.assertEqual(match.visa("Required qualifications\n- Python\n\nPreferred qualifications\n- Active Secret clearance\n- Must have TS/SCI clearance"), "")
        self.assertEqual(match.visa("Security Clearance Required:\nNone"), "")  # a label, with its answer on the next line
        self.assertEqual(match.visa("Visa sponsorship available:\nNo"), "")
        self.assertEqual(match.visa(""), "")

    def test_look_keeps_it(self):
        page = {"title": "", "text": "We do not offer visa sponsorship.", "why": "unread"}
        with mock.patch.object(match.postings, "page", return_value=page):
            got = match.look({"url": "u"})
            self.assertEqual([got[k] for k in ("asked", "place", "visa", "facts", "v")], [[], "", "no", {}, match.VERSION])
        # Roles saved before this was read still rate.
        self.assertEqual(match.rate({"title": "Acme: Software Engineer Intern", "look": {"asked": ["Python", "Go", "Kafka"], "place": ""}})["fit"], "strong")


class Now(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.newsletter, self.lists, self.looked = ["1"], ["a"], []
        self.patch(watch, "DATA", self.data)
        self.patch(watch, "STORE", self.data / "openings.json")
        self.patch(watch, "PREFS", self.data / "role_alerts.json")
        self.patch(watch, "get", self.get)
        self.patch(watch.traceback, "print_exc", mock.Mock())
        self.patch(watch, "print", mock.Mock(), create=True)
        self.patch(watch.time, "sleep", mock.Mock())
        self.patch(match, "look", self.look)
        self.ping = self.patch(watch, "notify", mock.Mock())

    def patch(self, *args, **kw):
        p = mock.patch.object(*args, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def get(self, url):
        source = self.newsletter if url.startswith(watch.SITE) else self.lists
        if source is None:
            raise OSError("offline")
        if url.endswith("sitemap.xml"):
            return "".join(f"<loc>{watch.SITE}/p/{n}</loc>\n<lastmod>2026-12-01</lastmod>" for n in source)
        if source is self.newsletter:
            return f'<h2>Letter {url[-1]} Engineer</h2><a href="https://letter.example/{url[-1]}">Apply</a>'
        return json.dumps([{"date_posted": time.time(), "active": True, "category": "Software", "locations": ["Boston, MA"], "company_name": n,
                            "title": "Software Engineer", "url": f"https://list.example/{n}"} for n in source])

    def look(self, role):
        self.looked.append(role["url"])
        return {"asked": ["Python", "Go", "Kafka"], "place": "", "visa": ""}

    def saved(self):
        return app.read(watch.STORE)

    def test_first_run_reads_postings_without_a_ping(self):
        self.assertEqual(watch.alone(watch.now), 0)
        self.assertEqual({r["url"] for r in self.saved()["roles"]}, {"https://letter.example/1", "https://list.example/a"})
        self.assertTrue(all(r["look"] and "new" not in r for r in self.saved()["roles"]))
        self.assertTrue(self.saved()["checked"])
        # Again at once, despite the two hours. What it finds isn't news to a later scheduled run.
        self.newsletter, self.lists = ["2", "1"], ["b", "a"]
        self.assertEqual(watch.now(), 0)
        self.assertEqual(len(self.saved()["roles"]), 4)
        self.assertEqual(len(self.looked), 4)
        for job in (watch.check, watch.check_lists, watch.announce):
            job()
        self.ping.assert_not_called()

    def test_scheduled_runs_still_ping(self):
        watch.now()
        self.lists = ["b", "a"]
        watch.check_lists(datetime.now() + timedelta(hours=3))
        watch.announce()
        self.ping.assert_called_once()

    def test_one_source_down(self):
        self.newsletter = None
        self.assertEqual(watch.now(), 0)
        self.assertEqual(self.looked, ["https://list.example/a"])
        self.assertTrue(self.saved()["checked"])
        self.newsletter, self.lists = ["1"], None
        self.assertEqual(watch.now(), 0)
        self.assertEqual(len(self.saved()["roles"]), 2)

    def test_both_down(self):
        self.newsletter = self.lists = None
        self.assertEqual(watch.now(), 1)
        self.assertFalse(watch.STORE.exists())
        role = {"title": "t", "note": "", "url": "https://x.example/1", "date": "2026-12-01"}
        app.write(watch.STORE, {"issues": ["x"], "roles": [role]})
        self.assertEqual(watch.now(), 1)
        self.assertEqual(self.saved()["roles"], [role])  # none of its three tries used up

    def test_one_copy_at_a_time(self):
        job = mock.Mock()
        with open(self.data / "watch.lock", "w") as other:
            watch.only_me(other)
            self.assertEqual(watch.alone(job), 0)
            job.assert_not_called()
        self.assertIs(watch.alone(job), job.return_value)

    def test_newest_150_saved_along_the_way(self):
        day = lambda n: (date(2026, 1, 1) + timedelta(days=n)).isoformat()
        app.write(watch.STORE, {"issues": [], "roles": [{"title": "t", "note": "", "url": f"https://x.example/{n}", "date": day(n)} for n in range(160)]})
        with mock.patch.object(watch, "write", side_effect=app.write) as write:
            watch.read_postings()
        self.assertEqual(self.looked, [f"https://x.example/{n}" for n in range(159, 9, -1)])
        self.assertEqual(write.call_count, 16)
        self.assertEqual(sum("look" in r for r in self.saved()["roles"]), 150)

    def test_a_site_is_asked_for_one_posting_at_a_time(self):
        busy, clash, together, both = set(), [], [], threading.Barrier(2, timeout=5)

        def look(role):
            site = "workday" if "workday" in role["url"] else "other"
            clash.extend([site] if site in busy else [])
            busy.add(site)
            both.wait()  # passes only if the two sites are read side by side
            together.append(site)
            busy.discard(site)
            return {"asked": [], "place": ""}
        urls = [f"https://{t}.wd5.myworkdayjobs.com/x/job/{t}" for t in "abc"] + [f"https://x.example/{n}" for n in range(3)]
        app.write(watch.STORE, {"issues": [], "roles": [{"title": "t", "note": "", "url": u, "date": "2026-12-01"} for u in urls]})
        with mock.patch.object(match, "look", look):
            watch.read_postings()
        self.assertEqual((clash, len(together)), ([], 6))


if __name__ == "__main__":
    unittest.main()
