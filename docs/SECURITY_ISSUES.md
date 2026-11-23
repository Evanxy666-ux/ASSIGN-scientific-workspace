# Known security and integrity issues

For the M1 review branch, local API and upload protections cover loopback host/origin, CSRF, bounded bodies, persistent request idempotence, research-scoped evidence, content-addressed downloads and spreadsheet text escaping. Historical GPU/provider routes are absent from the CPU factory. The active frontend uses its own lock; archived frontend dependency findings remain scoped to that source. Single-user loopback grants access to the local OS user and is unsuitable for untrusted shared users. Use the low-privilege role after migrations. Dependency and scientific checks cover the tested versions and operating conditions.

The following earlier status applies to the historical RC4 family. This archive stores source; none of these runtime issues is closed by archival. Do not expose a preview as a shared network service or trust an existing dependency lock for production deployment.

|ID|Area / confidence|Impact and follow-up|
|---|---|---|
|S01|Local session boundary, confirmed design limitation|Dedicated single-user loopback only; verify research isolation before shared deployment.|
|S02|Request buffering, confirmed|Apply streaming limits before buffering; test bounded resource consumption.|
|S03|General CSV output, likely|Protect spreadsheet text cells while retaining valid numeric results.|
|S04|Optional SSH and model response bounds, confirmed|Bound reads during transport and reconcile uncertain results.|
|S05|Scientific provenance, confirmed gap|Propagate per-stage origin to every result and report.|
|S06|CPU report save allowlist, confirmed|Permit only the scoped local operation and test the browser journey.|
|S07|Historical secret-like and study markers|Quarantine originals, audit source and refs; pattern matches are not proof of credentials.|
|S08|Optional GPU and accounting recovery, residual risk|Test concurrency, leases, expired grants, restart and unknown outcomes before deployment.|

Historical dependency assessment: 298 public package/version pairs, five packages with advisories. Next.js 16.2.9 on Windows self-hosting deserves priority. The chemistry lock contains Pillow 12.3.0; additional findings involve pip 26.0.1, PostCSS 8.4.31 and Sharp 0.34.5. The 102 advisory identifiers include aliases. Scope, upstream fixed versions and runtime reachability must be reassessed for a future release. Native runtimes and weights need independent review. No CI workflow or automatic deployment is authorized by this archive.
