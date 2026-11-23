# CPU reviewer entry points

**Current freeze: source inspection only.** The dependency locks include known security advisories and some runtime imports require withheld files. Installation or a working web-to-report path on this exact revision has not been signed off.

For source review, inspect the repository at the frozen Git commit and run the standard-library manifest verifier described at the root. The synthetic CSV is in `examples/screening_demo.csv`. The source of the CPU chemistry example is `examples/cpu_identity.py`; `examples/reviewer_demo.py` illustrates the simulated report renderer and does not prove that GPU prediction ran.

For the separately tested historical Windows preview, create a dedicated PostgreSQL database and separate platform and chemistry Python environments, install the pinned Python and npm dependencies, and use `scripts/preview.ps1` with `-DatabaseUrl`, `-RdkitPython` and actions `Migrate`, `Build`, `Api`, `Web`. The preview defaults to web 19770 and API 19771 on loopback. Do not point these tools at an existing study database. The future CPU release will publish runnable instructions after security updates, dependency closure and normal-browser verification.
