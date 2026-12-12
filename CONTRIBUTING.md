# Contributing

Thanks for looking. This is a small tool on purpose; contributions that keep
it small are the most welcome.

## Ground rules

- **Python 3 standard library only.** No new dependencies, no daemon, no
  database. If a change needs a package, it probably belongs in a fork.
- **Manifests stay plain, readable JSON.** A snapshot must remain auditable
  with `cat`; do not introduce a proprietary repository format.
- **Verification is not optional.** Packs are re-downloaded and hash-checked
  before a manifest is written, and restores re-hash every file. Changes must
  not weaken either check.
- **Honest limitations.** If a feature is planned but not implemented (e.g.
  encryption), the README must keep saying so. Do not document aspirations as
  capabilities.
- **Secrets never touch disk or logs.** R2 credentials come from environment
  variables only.

## Before opening a PR

1. Run the end-to-end smoke flow from [SMOKE_TEST.md](SMOKE_TEST.md) against
   the `local` backend (first backup → 1-file incremental → maintain →
   restore → hash comparison). CI runs the same flow on Python 3.11–3.13.
2. If you change snapshot naming, manifest fields, or retention logic, say in
   the PR description how existing buckets (old manifests) keep working.
3. Keep the diff focused: one change per PR.

## Reporting bugs

Use the bug report template. The most useful reports include the backend
(`local` or `r2`), a redacted config (no tokens, no account IDs), and the
log lines around the failure. Never paste credentials into an issue.
