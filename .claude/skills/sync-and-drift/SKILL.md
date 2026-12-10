---
name: sync-and-drift
description: >
  Run acorn-contracts' full sync/drift/Figma-check chain (token sync, component source
  drift, Figma existence checks for both tokens and components), regenerate the derived
  files, and close with one consolidated summary. Use whenever the user asks to sync
  tokens, check drift, check Figma, or just says "let's sync" / "check drift" / "catch up
  with upstream" in this repo. Do NOT use for a one-off doc-staleness or writing-quality
  audit (those are separate, broader passes, not part of this routine chain).
---

# Sync and drift

This repo has no single command that runs the whole chain. It's a chain of
independently-readable scripts, run in order, then derived files regenerated, then one human-facing summary.
Building one combined script was considered and rejected: it would couple several
independently-debuggable things into one thing that's harder to debug when one leg
breaks. Run them separately, every time.

## The chain, in order

```sh
python3 token-api/sync.py              # 1. fetch + convert real upstream tokens (network)
python3 token-api/resolve.py           # 2. re-resolve: sync.py just rewrote its inputs
python3 token-api/realm-check.py       # 3. check resolved/ against upstream's own resolver (network)
python3 token-api/figma-check.py       # 4. token-level Figma existence check; reads resolved/
python3 token-api/figma-diff.py        # 5. Figma vs code values; reads resolved/ and the map
python3 component-api/check-drift.py   # 6. component source-file drift (no --advance)
python3 component-api/figma-check.py   # 7. component-level Figma existence check (no --advance)
python3 build-manifest.py              # 8. token basenames may have changed
python3 build-search-index.py          # 9. any of the above, or any doc edit, feeds this
python3 check-index-data.py            # 10. validate index.html DATA vs component-api/
python3 validate-schemas.py            # 11. validate every entry against its schema
python3 token-api/sync-report.py --open  # 12. browser view of token changes, for the human to review
```

**Step 12 is the review, not a check.** Hand the user `token-api/sync-report.html` before
committing a token sync; it diffs the working tree against HEAD, so it only means
something while the sync is uncommitted.

**Step 7 needs a fresh pull first to mean anything.** `component-api/figma-check.py`
only diffs whatever's sitting in `component-api/figma-components-dump.json`. It does not
fetch. Re-pull that dump via the Runlayer Figma MCP connector
(`figma_list_file_components_for_code_connect`) before step 7 if you want it to report
real additions/removals since last time, not just "no changes" because nothing refreshed.

**Step 1's printed `[figma ...]` notes are always one run behind.** `sync.py` reads
`token-api/figma-token-map.json` as the previous step 4 left it, before step 4 regenerates
it. Take Figma status from step 12's report, whose In Figma column reads the fresh map.

**Step 3 fails on a mismatch, and its exceptions are permanent states.** A `MISMATCHES`
line is a real finding: `resolve.py` or upstream changed how a value resolves, so read it
before committing. Its "known exceptions" are listed in `realm-check.py` with a reason (the
`tab.text.color.*` rows, `urlbar.icon.fill.opacity`); name each row once, not each of its
exception lines. A "no longer fires" line means one was fixed and its entry should go.

**Step 5 fails on a stale exception or a Figma id.** A stale line names an entry in
`token-api/figma-diff-exceptions.json` whose values changed or whose difference is gone;
remove it. Report its five summary counts (disagree, missing in Figma, missing in code,
can't compare, match) and the causes; the other lists repeat every run, so name only what changed.

**Never pass `--advance`** to `check-drift.py` or `component-api/figma-check.py` without
the user explicitly triaging the diff first. Advancing before looking spends the signal
for free. The baseline then reports nothing on the next run even though nobody actually
checked anything. See `AGENTS.md`'s "Syncing with upstream" section for the full rule.

**When you do advance, pin it to the commit you triaged:** `check-drift.py --advance --ref
<sha>`, using the commit the triaged run printed. Without `--ref` it fetches upstream's
current tip, which has usually moved since the triage, and records everything that landed in
between as checked when nobody looked at it.

## Before summarizing

- **Re-read the actual current output, every time.** Don't paraphrase from memory of an
  earlier run, even one from the same session. A tool's bucket/count is cheap to re-check
  and expensive to misreport.
- **Give ONE consolidated summary across every step**, not a separate dump per script.
  `sync.py`'s own token-change report already groups by owning component (via
  `token-api/id-map.json`). Lead with that grouping, not a flat list, but take each
  token's Figma status from step 12's report: `sync.py`'s notes are one run behind.
- **Separate genuinely new findings from permanent, expected states.** Some things will
  show up on every single run and are not regressions: a component id whose words are a
  strict subset of a compound Figma name (e.g. `textarea` vs "Input Textarea") will always
  score as "near miss," never "exact." That's the matcher working correctly, not a flag
  to re-investigate each time. A base-stem token with no entry in `id-map.json` is only
  worth naming once, not re-flagging every run once it's been noted.
- **Check `~/Documents/acorn-next.md`'s "Evaluated and rejected" section before proposing
  any new tooling** in response to something this chain surfaces. Several plans have
  already been built and discarded; don't re-propose them.
- **Don't fabricate counts or dates.** No hardcoded numbers in any doc fix this surfaces,
  no `verifiedAt` without actually reading the cited source.

## Separate, not part of this routine

A full doc-staleness sweep (stale counts, broken links, leftover references to something
just renamed) and a writing/headings-quality audit are both heavier, broader passes. Only
run those when the user actually asks for them, not automatically after every sync.
