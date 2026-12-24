# Phase 4 implementation plan

Goal: nothing new for the examiner to do. What Phases 1 to 3 built is looked at again as
a whole - by someone who did not write it, at the size of a real case, in a real browser
on Windows, and by the people who will have to vouch for it in their own laboratory.

The rules of `AGENTS.md` hold unchanged. Three follow from them for this phase:

1. **A check that was not run is not a result.** Every package ends with what was run,
   where, and what was not. Nothing is called validated here: this phase writes the
   procedures and the known-answer data with which a laboratory validates the workbench
   on its own machines, and says what such a run does and does not show.
2. **A measurement comes before a change.** No index, cache or rewrite is added for
   speed without a figure that shows the need, measured on Windows as well as on Linux,
   and a figure after it. What a measurement shows to be slow and is left so is written
   down with the figure.
3. **A finding of a review is reproduced before it is fixed, and fixed with a test that
   fails without the fix.** As in Phase 3; the changelog lists each.

## Work packages

| # | Package | Main places | Done when |
|---|---------|-------------|-----------|
| 1 | Security review of the whole | `THREAT_MODEL.md`, every router, `rag/`, `ingest/`, `cases.py` | an independent reviewer has gone through T1 to T10 across all features (not one feature at a time, as the reviews so far did): every control named in the threat model is traced to a test that fails when the control is taken out, or gets one; every finding is reproduced, fixed and listed; every sentence of the threat model that the code does not bear out is corrected |
| 2 | Performance at case scale | `scripts/measure_case.py`, `search/`, `timeline.py`, `integrity.py` | a generated case of 1,000,000 records is imported, searched in every mode, shown as a timeline, verified, exported and imported, with the time and memory of each step measured on Linux and on the hosted Windows machine; whatever grows faster than the case is found and either fixed or documented with its figure; the decisions on a trigram index and an approximate vector index are taken from the figures and recorded in `DECISIONS.md` |
| 3 | Broader tests | `backend/tests/`, `frontend/e2e/`, `.github/workflows/` | (a) every importer is given generated inputs from a fixed seed (standard library, no new dependency) and holds its properties on each: nothing but `ImportError_` comes out, the same input gives the same records, no limit is passed; (b) the application is used end to end in a real browser, against the real server and the scripted model, in the checks that run on Windows and Linux on every push - the first time a browser on Windows sees it |
| 4 | Offline packaging | `scripts/build_offline_bundle.py`, `scripts/verify_bundle.py`, `docs/OFFLINE_INSTALL.md` | the installation is a procedure with numbered steps, an expected result for each and a record to fill in and sign; the bundle can be checked on the target machine before anything is installed; the hosted Windows check follows the same steps as the document |
| 5 | Documentation | `docs/` | the user guide and the guide for whoever runs the workbench cover every page and every setting, and were read against the code sentence by sentence by someone who did not write them; what is not true is corrected |
| 6 | Validation procedures | `docs/VALIDATION.md`, `samples/validation/`, `scripts/validate.py` | a laboratory can run one command on its own installation that imports generated known-answer data, compares every result that has one right answer (records, values, timestamps, hashes, search hits, counts) with the expected one, repeats the run and compares the two, and writes a record of what agreed, what did not and what was not looked at; the document says what such a run shows, what it does not (no model's answer has a right answer; no file of a forensic tool is in it), and how a laboratory adds files of its own tools |

Order: 1 first (its fixes can touch anything), then 3b (it gives every later package a
browser on Windows), 2, 3a, 6, 4, 5.

## Not in this phase

* Profiles for named forensic tools (Q-08: no sample exports) and OCR (Q-17).
* A second machine, a GPU, a model of casework size, Windows 10 or 11: none is at hand.
  Package 6 gives whoever has them the procedure; the results are theirs to record.

## Acceptance checks

1. All checks pass on Linux and on the hosted Windows machine, the browser tests of
   package 3b among them.
2. Each package's "done when" is met and said in `CHANGELOG.md` with what was run.
3. `KNOWN_LIMITATIONS.md` and the end of `AGENTS.md` say what was never run, as it then
   stands.
