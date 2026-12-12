# ASSIGN workspace development

Molecule labels are display identifiers, not sufficient scientific identity bindings. Bind prediction results to the registered study, stereochemical structure, construct, run, seed, pose layer and input hashes. Preserve historical originals. See `docs/M2_USER_GUIDE_CN.md` and `docs/CPU_BROWSER_QA.md` for the M2 workspace.

Avoid unnecessary auxiliary labels and explanations.
Let the layout explain itself.

避免不必要的辅助标签与说明。
让布局本身发挥解释作用。

All frontend changes follow [the unified workspace guidelines](docs/UNIFIED_WORKSPACE.md). Builders and independent reviewers verify studies, source provenance and scientific eligibility through normal user actions. Record a before/after journey and the scope of the evidence in the change receipt. Use isolated services and synthetic fixtures for development. Keep private research, model credentials and research exports outside Git.

Validate the product through real Chrome user interactions, not merely through direct API calls, scripts, or database inspection.

通过真实Chrome用户交互验收产品，而不是仅通过API、科研脚本或数据库检查。

A successful backend execution does not constitute a successful user-facing workflow.

后台执行成功不等于用户端科研工作流成功。

Release evidence and rollback criteria are maintained in [CPU browser QA](docs/CPU_BROWSER_QA.md) and [release issues](docs/RELEASE_ISSUES.md). Keep validation grants separate from ordinary user task budgets.

Structural workflow changes must run M18-STRUCTURAL-CONTACT-RECOMPARE-REGRESSION through the visible Compare residues button in Chrome. The test case, acceptable evidence and release gates are in [CPU browser QA](docs/CPU_BROWSER_QA.md). This applies to M2 and M3.
