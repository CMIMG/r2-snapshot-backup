# Changelog

## v0.1.0 — 2026-12-12

First tagged release. The tool has run unattended in production since
2026-12-05 (critical layer every 6 hours, archive layer daily, monthly
maintenance); see "Production evidence" in the README for measured numbers.

### Fixed

- **Same-second snapshot collision.** Two backup runs started within the
  same second reused the same manifest and pack keys, so the second run
  silently overwrote the first snapshot and left unchanged files pointing at
  a pack that no longer contained them. Caught by the new CI smoke test
  (immediate re-run after a 1-file change). Runs now disambiguate with a
  `-2`/`-3` suffix when the timestamp is taken; existing manifests keep
  parsing unchanged.

### Added

- CI smoke workflow (Python 3.11–3.13): first backup → 1-file incremental →
  maintain → restore → tree comparison, against the `local` backend.
- CONTRIBUTING guide and issue templates.

## Initial public version — 2026-12-08

- Snapshot-manifest backups to Cloudflare R2 or a local directory: every
  manifest is a complete snapshot, only changed files are uploaded.
- Upload verification by re-download + SHA-256; restore re-hashes every file.
- Retention policy with orphan-pack garbage collection (`--maintain`).
- Bilingual README (English / 简体中文) and a recorded smoke test.
