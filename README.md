# ASSIGN Scientific Workspace

**Source Snapshot / Research Preview — Under Development**

This private repository preserves reviewed portions of a CPU-first scientific research workspace. It is a source archive for inspection and future development. Instance-bound modules, unpublished study bindings and operator assets have been withheld. Some imports in this snapshot consequently have no implementation here. A runnable or security-supported distribution of this exact tree has not been verified.

Start with [current status](docs/CURRENT_STATUS.md), [security issues](docs/SECURITY_ISSUES.md) and [capabilities](docs/CAPABILITIES_MATRIX.md). [中文说明](README_CN.md).

The source covers research and task views, molecular input, identity QC, scientific preparation, worker and provider interfaces, evidence processing and report rendering. The upstream Windows CPU preview used FastAPI, PostgreSQL, Next.js and an independent RDKit interpreter. Previously exercised inputs include synthetic screening CSV, SMILES and SDF. Existing GPU and model adapters are optional at the architecture level. This snapshot is not configured to dispatch paid or physical work.

For installation prerequisites and the original preview entry points see [CPU quickstart](docs/CPU_QUICKSTART.md) and [environment setup](docs/ENVIRONMENT_SETUP.md). For a lab's own compute configuration see [compute backends](docs/COMPUTE_BACKENDS.md). No model weights, production data or scientific authorizations are distributed. The included report example is simulated. Predicted IC50-like values and binder probabilities are model outputs, not experimental measurements. See [reproducibility](docs/REPRODUCIBILITY.md).

To resume development, clone with an authorized GitHub account, record the commit and tree, verify the [snapshot manifest](GITHUB_SNAPSHOT_MANIFEST.md), and branch from the verified commit. The [roadmap](docs/DEVELOPMENT_ROADMAP.md) lists work reserved for a later release. Private hosting grants no public distribution rights. See [LICENSE](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md).
