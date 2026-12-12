# r2-snapshot-backup

[![smoke](https://github.com/CMIMG/r2-snapshot-backup/actions/workflows/smoke.yml/badge.svg)](https://github.com/CMIMG/r2-snapshot-backup/actions/workflows/smoke.yml)

English | [简体中文](README.zh-CN.md)

**Snapshot-manifest backups to Cloudflare R2 (or a local directory): every manifest is a complete snapshot, but only changed files are ever uploaded — no incremental chains, no periodic full re-uploads.**

**Born for AI agent workspaces** — agent memory, skills, prompts and generated artifacts that change every few hours and are painful to lose — and useful for any small deployment with the same shape.

Pure Python 3 standard library. No dependencies, no daemon, no database.

## The problem

Small servers, home labs and personal deployments usually end up with one of two bad options:

- **Mirror sync** (rclone-style): fast, but a deletion or corruption syncs too — yesterday's good copy is gone.
- **Classic incremental backup**: restore means replaying a full backup plus a chain of incrementals; chains rot, and most tools want a periodic full re-upload "to be safe", which is exactly the traffic you were trying to avoid on a metered or slow link.

This tool takes a third shape: a **content-addressed-by-hash manifest** is the snapshot. Restoring any point in time is a single manifest lookup, and a backup run only moves the bytes that actually changed.

## Who it's for

- **AI agent / AI coding workspaces (primary use case):** an agent's memory, configuration, skills, prompts and generated documents are small, change constantly, and are exactly what you cannot regenerate after a disk or VM loss. This tool was built for that job and runs it in production (see below).
- **Indie developers and home labs:** project folders, notes and configs on one small machine, backed up to R2's free tier without a heavyweight backup stack.
- **Anyone who wants auditable backups:** snapshots are plain JSON you can read with `cat` — no proprietary repository format between you and your data.

## How it works

```mermaid
flowchart LR
    A[Scan layer files] --> B[SHA-256 every file]
    B --> C{Diff vs previous<br/>manifest}
    C -->|unchanged| D[Keep pointer to<br/>existing pack]
    C -->|new / changed| E[Pack into tar.gz<br/>~200 MB chunks]
    E --> F[Upload pack]
    F --> G[Re-download pack<br/>verify SHA-256]
    G -->|match| H[Write manifest<br/>then latest.json]
    G -->|mismatch| X[Abort: manifest<br/>is never written]
```

Each run:

1. Scans the layer's configured paths and hashes every file (SHA-256).
2. Diffs against the previous manifest. Unchanged files keep pointing at the pack that already holds them.
3. Packs only new/changed files into `tar.gz` packs (split at a configurable target, default 200 MB of source data).
4. Uploads each pack, then **downloads it back and compares SHA-256**. If verification fails, the run aborts and no manifest is written — the previous snapshot stays authoritative.
5. Writes the new manifest (a complete file → pack map), then updates `latest.json`.

Object layout in the bucket:

```
<layer>/packs/<timestamp>-NNN.tar.gz
<layer>/manifests/<timestamp>.json
<layer>/latest.json
```

Restore reads one manifest, downloads only the packs it references, extracts, and **re-hashes every restored file** against the manifest. A restore is not considered successful unless every file matches.

Maintenance (`--maintain`) re-downloads and hash-checks every referenced pack, reports orphan packs (left behind by pruned snapshots), and with `--prune --gc` applies the retention policy and reclaims orphans.

### Details worth knowing

- **Symlinks** are stored dereferenced (target content, restored as regular files) and are always re-packed — a link target can move without the link path changing, so a hash of the link itself proves nothing.
- **Secrets are excluded by pattern** in the example config (`.env*`, `*secret*`, `*credential*`, `.git`, `node_modules`, …). Credentials for R2 itself come only from environment variables and are never written to disk by this code.
- **Staging directory is configurable** (`work_dir`). On hosts where `/tmp` is a small tmpfs, a 200 MB pack simply does not fit there — stage packs on a real filesystem. Stale staging dirs from crashed runs are cleaned up on the next run.

## How it differs from restic / rclone

| | rclone sync | restic | r2-snapshot-backup |
|---|---|---|---|
| Point-in-time snapshots | ❌ (mirror) | ✅ | ✅ |
| Restore model | copy back | repository + index | **one JSON manifest** |
| Periodic full re-upload | n/a | no (dedup chunks) | **no** |
| Chunk-level dedup within a snapshot | ❌ | ✅ | ❌ (file-level only) |
| Encryption | optional (crypt) | built-in | **not yet** (see limitations) |
| Dependencies | Go binary | Go binary | **Python 3 stdlib only** |
| State you can inspect by eye | files | repository format | **plain JSON manifests** |

This is deliberately *not* a restic competitor for large, dedup-heavy workloads. It is for the case where you want snapshots you can audit with `cat`, a restore path with no chain to replay, and a tool small enough to read in one sitting (~600 lines).

## Quick start

### 1. Local demo (no cloud account)

```bash
git clone <this repo> && cd r2-snapshot-backup
mkdir -p demo-data/notes
echo "important" > demo-data/notes/todo.txt
cp config.example.json config.json   # adjust root/include paths to demo-data
python3 backup.py --config config.json --backend local --storage-dir ./store --layer critical

# change one file, run again — only that file is uploaded
echo "more" >> demo-data/notes/todo.txt
python3 backup.py --config config.json --backend local --storage-dir ./store --layer critical

# restore the latest snapshot somewhere else and verify
python3 backup.py --config config.json --backend local --storage-dir ./store \
    --layer critical --restore latest ./restore-out
```

A full recorded run of exactly this flow (first backup → 1-file incremental → restore → hash comparison) is in [SMOKE_TEST.md](SMOKE_TEST.md).

### 2. Cloudflare R2

Create a bucket, issue an API token with R2 read/write on it, then:

```bash
export CLOUDFLARE_ACCOUNT_ID="..."
export R2_BUCKET="my-backups"
export CLOUDFLARE_API_TOKEN="..."
python3 backup.py --config config.json --backend r2 --layer critical
python3 backup.py --config config.json --backend r2 --layer critical --dry-run   # scan + diff only
python3 backup.py --config config.json --backend r2 --maintain                    # audit only, deletes nothing
python3 backup.py --config config.json --backend r2 --maintain --prune --gc       # retention + orphan reclaim
```

### Config

```json
{
  "root": ".",
  "work_dir": ".backup-work",
  "pack_target_bytes": 209715200,
  "layers": [
    {"name": "critical", "include": ["notes", "settings.json"],
     "exclude": ["*.tmp", ".env*", "*secret*", "*credential*", ".git", "node_modules"]}
  ]
}
```

Paths are relative to `root` (itself relative to the config file). Layers are independent snapshot series — e.g. a small critical set every few hours and a large archive set daily, which is how the production deployment below runs it.

## Production evidence

This tool has run unattended in production since **2026-12-05**, backing up a personal AI assistant deployment on a schedule (critical layer every 6 hours, archive layer daily, maintenance monthly). Measured results from that deployment:

| Run | Scope | Result |
|---|---|---|
| Critical layer restore test | 74 files / 1.56 MB | restored in **2.8 s**, **74/74 SHA-256 OK** |
| Archive layer first run | 9,003 files / 1.18 GB | **6 packs / 1.09 GB** uploaded |
| Archive layer full restore test | 9,003-file snapshot | **9,010/9,010 files hash-OK in 560.7 s** |
| Archive layer incremental round | 21 changed files | completed in **83 s**, only changed files packed |
| Archive layer daily round, 2026-12-11 | 19,916 files scanned, 53 changed | **1 pack / 81 MB** uploaded and hash-verified in **178 s** |

The archive layer has since grown from 9,003 to ~19,900 files; daily rounds still finish in a few minutes because only changed files move.

## Retention policy

Applied by `--maintain --prune`:

- keep **all** snapshots for 14 days
- then the newest snapshot per ISO week, up to 8 weeks
- then the newest snapshot per month, up to 6 months

Packs referenced only by pruned manifests become orphans and are reclaimed by `--gc`.

## Limitations

- **Not encrypted.** Manifests record `"encrypted": false`. The bucket must be private and the token protected. Client-side encryption is on the roadmap, not in the code — do not mistake the plan for the feature.
- **Single machine, file-level granularity.** No chunk-level dedup, no multi-host coordination, no live/database-aware snapshots.
- **Restore is all-or-nothing per layer** (no single-file CLI yet; a manifest + `tar` can do it manually).

## Roadmap

- Optional client-side encryption (age or AES-GCM) with the manifest staying readable for file metadata only
- Single-file restore
- Content-defined chunking for large, slowly-changing files
- S3-compatible backend (the storage interface is already isolated in `storage.py`)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The short version: Python 3 standard library only, manifests stay plain readable JSON, and verification checks are never weakened.

## License

MIT — see [LICENSE](LICENSE).
