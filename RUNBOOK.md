# RUNBOOK

Last updated: 2026-04-13

## Purpose
Operator guide for running this repository safely and interpreting current runtime behavior.

## Safety First (Always)
- Final submit is never auto-clicked.
- Hard no-submit guard must remain active.
- Safe pre-submit stop behavior must remain intact.

## One-Line Memory Rule
- If Chrome opens for login: `login -> Enter -> close Chrome only when prompted -> Enter`.
- If Chrome does not open: do nothing manually; session reuse is already active.

## Standard Run
1. From project root, run:
```bash
python3 main.py
```
2. Pipeline executes search -> title check -> reading -> judgement -> letters -> optional apply discovery (test mode).
3. Review outputs after run:
- `data/run_results.json`
- `data/apply_diagnostics.json` (when apply discovery runs)
- `python scripts/history.py status`

## Most Common Real Scenarios
### Scenario A: no browser opens
Usually means existing session/state is already valid (most commonly validated `storage_state` reuse).
- Operator action: usually none.
- The agent continues automatically.
- This is normal behavior when manual auth intervention is not required.

### Scenario B: real Chrome opens for manual login
This means bootstrap/manual auth path was triggered.
Use this exact operator sequence:
1. Log in manually in real Chrome.
2. Keep Chrome open.
3. Press Enter in terminal for live validation against that same session.
4. Close Chrome only when explicitly prompted.
5. After Chrome is fully closed, press Enter again.

Do not close Chrome before the first Enter in this flow.

## How to Read Current Logs
- `Storage state validation: passed`
  Global storage_state validation succeeded.
- `auth strategy selected: storage_state`
  Runtime is using storage_state auth strategy.
- `global_auth_already_valid: yes`
  Global auth trust is currently valid for this run.
- `Bootstrap triggered because: ...`
  Agent entered real-Chrome bootstrap/auth recovery path.
- `validation source: live_cdp_session`
  Bootstrap validation inspected the same live Chrome session (not relaunched browser).
- `Chrome already closed by user: yes/no`
  Bootstrap cleanup/exit stage confirmation before returning to automation.

## Interpreting Common Runtime Situations
### `storage_state` already valid
Typical logs:
- `Storage state file found: yes`
- `Storage state validation: passed`
- `auth strategy selected: storage_state`
- `global_auth_already_valid: yes`

Meaning:
- Global auth setup is working.
- Failures are more likely vacancy-flow/transition variants than base login setup.

### Local auth-like vacancy variant
Examples:
- `per_vacancy_auth_variant`
- `post_click_auth_local_variant`
- `vacancy_open_auth_local_variant`

Meaning:
- Usually local flow noise/variant.
- Should be skipped/classified without forcing immediate global bootstrap in weak-evidence cases.

### `unknown_flow`
Meaning:
- Flow could not be confidently classified as supported.
- Usually indicates selector/variant gap, not guaranteed auth loss.

### `transition_failed`
Meaning:
- Click did not produce a stable apply transition.
- Often navigation timing/flow variance.

### `confirmation_success_page`
Meaning:
- Flow landed on confirmation-like state unexpectedly.
- Treat as variant classification issue unless corroborating auth-loss evidence exists.

### `stepstone_apply_express` currently limited
Meaning:
- ApplyExpress handling is still limited.
- Expected behavior is often classify/skip with diagnostics, not full automation completion.

## Normal Behavior vs Current Bug/Limitation
### Normal behavior (current)
- No browser window during a valid storage_state run.
- Some vacancies are skipped/classified as `unknown_flow`, `transition_failed`, `confirmation_success_page`, or local auth-like variants.
- Local problematic variants do not automatically imply global auth loss.

### Current active issues
- Repeated bootstrap loops can still happen in some runs.
- False global auth distrust can still appear after earlier valid storage_state.
- Click/transition behavior is still unstable on some vacancy/apply variants.
- `live_cdp_connect_failed` can still occur in some recovery attempts.

## Post-Run Triage Checklist
1. Open `data/apply_diagnostics.json` and group by `skip_reason`.
2. Check whether issues are local variants vs strong global auth-loss evidence.
3. Confirm whether bootstrap was blocked or triggered with explicit evidence fields.
4. Correlate with `data/run_results.json` for pipeline-level outcomes.

## History and Attempts
The history lives in `~/.local/share/job-agent/job_agent.sqlite3` (change it with `JOB_AGENT_DB`). A copy is written to `data/history_backup.json` after every run, and the copy before it is kept as `.previous`.

```bash
python scripts/history.py status
python scripts/history.py resolve <number> sent|not-sent
python scripts/history.py backup
python scripts/history.py restore data/history_backup.json
```

Every attempt is recorded before the first click:
- `not_sent`: settled, the vacancy may be opened again.
- `opened`: the run died in the middle. The vacancy stays blocked.
- `possibly_sent`: a confirmation was seen, or the form was open for manual review. The vacancy stays blocked; a confirmation also stops the run.

Check `opened` and `possibly_sent` by hand in the StepStone account, then use `resolve`. A missing or damaged database stops the run on purpose: an empty history would cause repeated applications. `restore` never overwrites an existing database.
