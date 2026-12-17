# Independent Chrome CPU journey

For M2, enter from Chrome Home in each environment. Register historical assets in their own research, upload native and D2 results separately, download each guided input, then check a fresh stage, a cached stage, shared frames, source files, standalone figures, reports and reopen. Record visible controls, redacted requests, snapshots, actual scientific start counts and environment SHA. Repeat M18-STRUCTURAL-CONTACT-RECOMPARE-REGRESSION. Track permission to run a future external job separately from offline input validation.

Run this on a *disposable* local unified instance with a fresh database and local artifact store. Configure it using [the CPU Quickstart](CPU_QUICKSTART.md). Start Web/API on dedicated loopback ports and install Google Chrome stable. The test creates two synthetic studies via the browser and retains them for inspection.

Install Playwright in a separate QA Python environment. The tested package version is 1.59.0. The test launches the installed Chrome channel in a visible window. It needs no production profile, passwords, GPU, model key, SSH or external scientific service.

```console
python -m pip install playwright==1.59.0
python scripts/test_cpu_journey.py --test-port 20770
```

To also require two actual PLIP analyses, configure the optional local PLIP environment from the quickstart and add `--with-plip`. The default journey tests the core and records PLIP as `NOT_TESTED`. The existing ADMET result is synthetic and labelled as such. Add `--with-admet` when the isolated ADMET-AI CPU environment and pinned weights are available. This verifies an actual 41-endpoint prediction, its raw artifact hash and its output in the downloaded reports. Both scientific flags can be combined.

The printed unique audit folder holds UI screenshots, downloaded reports, their hashes and a JSON receipt. Pass `--output-parent` with an existing local directory to retain these files somewhere other than your temporary folder. A failure exits nonzero and preserves the partial receipt. A successful run on an existing Windows host establishes the tested browser workflow; a separate fresh Windows installation needs its own recorded run.

Use the passing journey receipt for the same instance to exercise the unified navigation and local handoff in headed Chrome:

```powershell
python scripts/test_unified_navigation.py --test-port 20770 --output-parent $auditDirectory --journey-receipt $journeyReceipt
```

Set `$auditDirectory` to a writable QA output directory and `$journeyReceipt` to the first run's `receipt.json`. Run the first journey with both science flags to include the pose viewer and CPU model evidence. The navigation test verifies original query and return downloads, study-scoped report provenance and a mobile viewport. A simulated file return exercises local handling without sending the query to a website.

## Research discovery release acceptance

Follow AGENTS.md and the Unified Workspace guidelines. From the normal Chrome homepage, record each study selection, upload, discovery, comparison, structure import, report download and reopened result. Keep candidate and production receipts, browser profiles and request ledgers separate. Use source failures and incomplete science as explicit gate outcomes.

Record each environment, target, research, visible action, task, strategy fingerprint, actual requests, snapshot, download hashes and reopen result. Verify cold discovery with a new research scope. Qualify an exact structure match against an independent authority and a real negative control. Record research-specific missing structures separately.

### M18-STRUCTURAL-CONTACT-RECOMPARE-REGRESSION

Start from the normal home page in an independent Chrome session. In the P2Y14R study, select candidate 84128150 and open Contact comparison. Select heavy-atom distance at 4.0 Å. Compare 9J0I, repeat the click, switch to 9J0B and compare, then switch back and compare again. Capture the actual POST status and result identity after every click. Switch all four thresholds, reverse the sides, focus a mapped residue, download the comparison and reopen the page. Verify the oriented excluded reasons and frozen file hash. Store private receipts outside Git.

Exercise a genuinely missing comparison key through the UI on an independently restored, qualified scope. Keep both original caches. Compare the saved scientific evidence with an independent set audit. In isolation, test failure while a result is visible, change of combination after failure, out-of-order responses and double submission. Record fault injection separately from successful real calculations.

E-Critical also covers target/ligand instance, CCD and download identity, pre-computation method eligibility, matrix cell/figure identity, objective-specific pharmacology, immutable snapshots and the recoverability of user data. Record the environment, build and source hashes and the budget used. Run this regression on future M2/M3 structure changes.


## M2.1 binding workspace

Compare actual Chrome first screens at 1920×1080 and 1366×768 with native 100% and 125% zoom. Measure the real canvas and its tab content. Reopen a saved framework after full-screen exit and two cycles of all six tabs. Check inactive WebGL cleanup, report and coordinate file hashes, gallery requests and scoped selections. Exercise the permanent P2Y14R recompare path with verified cached pairs. Confirm that browsing creates zero new scientific computations, scientific records and scientific artifacts.
