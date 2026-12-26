# Contributing

## Report a bug or suggest something

[Open an issue](https://github.com/veerefines/selvedge/issues). For a bug, say what you did, what you expected and what happened, with your system and the link of the job posting if it's about one. Leave out your resume, phone number and anything else personal: issues are public.

If it could expose someone's data or run something on their computer, follow [SECURITY.md](SECURITY.md) instead.

## Change the code

Open an issue before you write anything big, so nobody's work is wasted.

1. Set Selvedge up as the [README](README.md) describes.
2. Make the smallest change that solves the problem, with a test if there's logic in it.
3. Run the tests. They need LaTeX but not Claude, and use the invented resumes.

   ```sh
   .venv/bin/python -m unittest
   ```
4. Open a pull request that says what changed and why. Use the sample resumes in screenshots, not your own.

## Rules the code keeps

- **Nothing invented.** An edit may not change an employer, title, date or number, and a new keyword needs evidence. `engine.py` enforces this, not the prompt.
- **Web pages are never trusted.** Their text is information, not instructions, and resume or profile text is never sent in a request that searches the web.
- **No paid usage by surprise.** Selvedge uses the person's own Claude plan and stops rather than spend credits.
- **It stays on this computer.** The server only answers to its own page, and only this project's extension may show that page inside its own.

## Licence

What you contribute is shared under the [AGPL-3.0](LICENSE), like the rest of Selvedge. You keep the copyright to your own work.
