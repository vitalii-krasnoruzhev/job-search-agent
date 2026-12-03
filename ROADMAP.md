# Roadmap

The project is a working prototype. Planned work, in order:

1. Done: search and detail parsing verified against the current site.
2. Done: hardened apply step (exact cover letters, button allowlist, network guard, required-field checks, attempt ledger).
3. Done: pinned dependencies, SQLite history with backups, apply code split into modules. The run loop itself is still one long function; it will be rewritten once the live form has been checked.
4. Done: search profiles per job direction, result pages and scoring with an explanation.
5. Done: cover letters drafted by a local language model, limited to facts from the candidate's own CV, with a grammar pass; one CV per job direction, chosen per vacancy.
6. In progress: a local review page where a person approves, edits or skips every letter (done); edits are logged to measure the error rate. Next: check the live application form, then send approved applications one by one after a person's click.

## Known limitations

- The submission guard is verified on local pages only. On the live site it may also block a harmless request needed to open the form; that fails safe.
- In wizard mode a submission request is recognized by its name. A differently named one is caught only by the button allowlist and the confirmation check.
- The site offers no working remote filter; remote vacancies are found through the place "home-office" and checked in the advert.
- The check for invented statements and the grammar pass are done by the same local model that wrote the letter and miss some (about one grammar slip in seven letters); the code checks are the reliable part, and the review page is where a person catches the rest.
- Scoring rules are patterns and have not been measured against enough labeled vacancies yet.
