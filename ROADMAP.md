# Roadmap

The project is a working prototype. Planned work, in order:

1. Done: search and detail parsing verified against the current site.
2. Done: hardened apply step (exact cover letters, button allowlist, network guard, required-field checks, attempt ledger).
3. Done: pinned dependencies, SQLite history with backups, apply code split into modules. The run loop itself is still one long function; it will be rewritten once the live form has been checked.
4. Done: search profiles per job direction, result pages and scoring with an explanation.
5. In progress, letters and CVs are made and checked: cover letters drafted by a local language model, limited to facts from the candidate's own CV.
6. A local review page where a person approves every application before it is sent.

## Known limitations

- The submission guard is verified on local pages only. On the live site it may also block a harmless request needed to open the form; that fails safe.
- In wizard mode a submission request is recognized by its name. A differently named one is caught only by the button allowlist and the confirmation check.
- The site offers no working remote filter; remote vacancies are found through the place "home-office" and checked in the advert.
- The check for invented statements is done by the same local model that wrote the letter and misses some; the code checks are the reliable part.
- Scoring rules are patterns and have not been measured against enough labeled vacancies yet.
