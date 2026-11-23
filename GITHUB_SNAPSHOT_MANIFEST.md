# Source snapshot integrity

MANIFEST.json contains the path, byte count and SHA-256 of every distributed payload, excluding the manifest itself to avoid self-reference. The Git commit and tree identify the full snapshot including that index. In a fresh clone run `python -B scripts/verify_release.py --tracked` at the repository root. Use a checkout preserving the LF policy in .gitattributes. An independent clone is compared file-by-file against the source-freeze manifest and local Git tree. Read CURRENT_STATUS under docs before treating any source as deployable.

The complete version inventory, private exclusions, retained source bytes and provenance of redactions reside in the protected local archive. They do not travel with this repository.
