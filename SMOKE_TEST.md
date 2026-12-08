# Smoke test — 2026-12-08

Environment: Linux, Python 3.12, `local` backend (no cloud account involved).
Demo tree created in a temp directory:

```
data/a.txt        "hello world"
data/sub/b.txt    "second file"
data/blob.bin     5,000 random bytes
data/scratch.tmp  excluded by the "*.tmp" pattern
```

Config: one layer `demo`, `include: ["data"]`, `exclude: ["*.tmp", ".env*", "*secret*", "*credential*"]`.

## Run 1 — first backup

```
scanned 3 files                       <- scratch.tmp correctly excluded
changed/new: 3, snapshot: 3 files / 5024 bytes
pack ready demo/packs/20261208-113016-001.tar.gz: 3 files, 5431 bytes
uploaded+verified demo/packs/20261208-113016-001.tar.gz (5431 bytes)
{"files": 3, "changed": 3, "packs": 1, "pack_bytes": 5431}
```

## Run 2 — incremental (only `a.txt` modified)

```
changed/new: 1, snapshot: 3 files / 5027 bytes
pack ready demo/packs/20261208-113018-001.tar.gz: 1 files, 213 bytes
uploaded+verified demo/packs/20261208-113018-001.tar.gz (213 bytes)
{"files": 3, "changed": 1, "packs": 1, "pack_bytes": 213}
```

✅ Only the 1 changed file was packed and uploaded (213 bytes vs 5,431 bytes for the full set); the other 2 files kept pointing at the run-1 pack.

## Maintain

```
maintain: objects=5 bytes=7427 packs_checked=2 problems=0 orphans=0
```

## Restore `latest` to a fresh directory

```
restore: 3 files from 2 packs
restore done: ok=3 bad=0
{"files_ok": 3, "files_bad": 0}
```

## Independent verification

`sha256sum` computed separately over the source tree and the restored tree:

```
SHA256 COMPARISON: ALL MATCH
a56bd9a8...  ./a.txt
e25c477b...  ./blob.bin
f957b195...  ./sub/b.txt
```

## Result

**PASS** — first backup, single-file incremental, integrity audit, restore, and per-file SHA-256 comparison all succeeded. Store layout after the test:

```
demo/latest.json
demo/manifests/20261208-113016.json
demo/manifests/20261208-113018.json
demo/packs/20261208-113016-001.tar.gz
demo/packs/20261208-113018-001.tar.gz
```
