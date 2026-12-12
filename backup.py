#!/usr/bin/env python3
"""Snapshot-manifest backup to an object store (Cloudflare R2 or a local dir).

Mechanism:
  * Every run produces a manifest that is a *complete* snapshot: each file's
    path + size + SHA-256 + the data pack that holds its content.
  * Only new/changed files are packed (tar.gz, split at a configurable
    target size) and uploaded; unchanged files keep pointing at earlier
    packs. No incremental chains, no periodic full re-upload.
  * Upload order: packs -> manifest -> latest.json. Every new pack is
    verified by re-downloading it and comparing SHA-256 *before* the
    manifest that references it is written.

Layers, include paths and exclude patterns come from a JSON config file
(see config.example.json). Credentials come only from environment
variables (see storage.py).

Usage:
  backup.py --config config.json --backend local --storage-dir ./store --layer docs
  backup.py --config config.json --backend local --storage-dir ./store --layer docs --dry-run
  backup.py --config config.json --backend local --storage-dir ./store --layer docs --restore latest ./out
  backup.py --config config.json --backend local --storage-dir ./store --maintain [--prune] [--gc]
  backup.py --config config.json --backend r2 --layer docs        # env vars set

Encryption: not implemented. Manifests record "encrypted": false.
"""
import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from storage import make_backend

DEFAULT_PACK_TARGET = 200 * 1024 * 1024


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes):
    return hashlib.sha256(data).hexdigest()


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}", flush=True)


class Layer:
    def __init__(self, cfg, root):
        self.name = cfg["name"]
        self.include = cfg.get("include", [])
        self.exclude = cfg.get("exclude", [])
        self.root = root

    def is_excluded(self, rel, name):
        return any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(name, p)
                   or fnmatch.fnmatch(rel, p.rstrip("/") + "/*")
                   for p in self.exclude)

    def scan(self):
        """Return dict rel_posix_path -> abs_path for this layer's scope."""
        found = {}
        for inc in self.include:
            base = os.path.join(self.root, inc)
            if os.path.isfile(base):
                rel = os.path.relpath(base, self.root).replace(os.sep, "/")
                if not self.is_excluded(rel, os.path.basename(base)):
                    found[rel] = base
            elif os.path.isdir(base):
                for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                    rel_dir = os.path.relpath(dirpath, self.root).replace(os.sep, "/")
                    dirnames[:] = [d for d in dirnames
                                   if not self.is_excluded(f"{rel_dir}/{d}", d)]
                    for fn in filenames:
                        ap = os.path.join(dirpath, fn)
                        if os.path.islink(ap) and not os.path.exists(ap):
                            continue
                        if not os.path.isfile(ap):
                            continue
                        rel = os.path.relpath(ap, self.root).replace(os.sep, "/")
                        if not self.is_excluded(rel, fn):
                            found[rel] = ap
        return found


class Backup:
    def __init__(self, config, backend):
        self.config = config
        self.backend = backend
        self.root = os.path.abspath(config.get("root", "."))
        self.work_base = os.path.abspath(
            config.get("work_dir", os.path.join(self.root, ".backup-work")))
        self.pack_target = int(config.get("pack_target_bytes", DEFAULT_PACK_TARGET))
        self.layers = {c["name"]: Layer(c, self.root) for c in config["layers"]}

    # -- helpers ---------------------------------------------------------
    def load_latest_manifest(self, layer_name):
        try:
            latest = json.loads(self.backend.get(f"{layer_name}/latest.json").decode())
            key = latest["manifest_key"]
            return json.loads(self.backend.get(key).decode()), key
        except Exception:
            return None, None

    def clean_stale_work(self):
        if not os.path.isdir(self.work_base):
            return
        cutoff = time.time() - 3600
        for name in os.listdir(self.work_base):
            p = os.path.join(self.work_base, name)
            if os.path.isdir(p) and os.path.getmtime(p) < cutoff:
                shutil.rmtree(p, ignore_errors=True)

    # -- backup ----------------------------------------------------------
    def do_backup(self, layer_name, dry_run=False):
        self.clean_stale_work()
        layer = self.layers[layer_name]
        t0 = time.time()
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        # Two runs inside the same second would reuse the same manifest and
        # pack keys and silently overwrite the previous snapshot. Disambiguate
        # with a -2/-3 suffix; the YYYYMMDD-HHMMSS prefix stays parseable.
        existing = {o["key"] for o in self.backend.list(f"{layer_name}/manifests/")}
        base_ts, n = ts, 1
        while f"{layer_name}/manifests/{ts}.json" in existing:
            n += 1
            ts = f"{base_ts}-{n}"
        log(f"=== backup start layer={layer_name} ts={ts} dry_run={dry_run} ===")
        scope = layer.scan()
        log(f"scanned {len(scope)} files")

        prev_manifest, _ = self.load_latest_manifest(layer_name)
        prev_files = (prev_manifest or {}).get("files", {})

        current, changed, total_bytes = {}, [], 0
        for rel in sorted(scope):
            ap = scope[rel]
            try:
                size, digest = os.path.getsize(ap), sha256_file(ap)
            except OSError as e:
                log(f"WARN skip unreadable {rel}: {e}")
                continue
            total_bytes += size
            prev = prev_files.get(rel)
            # Symlinks are always re-packed: tar stores their target content
            # (dereference=True) and a target can move without the link
            # path changing.
            if prev and prev.get("sha256") == digest and not os.path.islink(ap):
                current[rel] = {"size": size, "sha256": digest, "pack": prev["pack"]}
            else:
                current[rel] = {"size": size, "sha256": digest, "pack": None}
                changed.append((rel, ap))
        deleted = [r for r in prev_files if r not in scope]
        log(f"changed/new: {len(changed)}, deleted since prev: {len(deleted)}, "
            f"snapshot: {len(current)} files / {total_bytes} bytes")
        if dry_run:
            log("dry-run: no packing, no upload")
            return {"layer": layer_name, "timestamp": ts, "files": len(current),
                    "changed": len(changed), "total_bytes": total_bytes, "dry_run": True}

        packs = {}
        os.makedirs(self.work_base, exist_ok=True)
        # Stage packs on the configured work dir, not the OS temp dir:
        # on hosts where /tmp is a small tmpfs, a large pack will not fit.
        tmpdir = tempfile.mkdtemp(prefix="backup-", dir=self.work_base)
        try:
            pack_idx, cur_files, cur_bytes = 0, [], 0
            cur_tar = cur_path = None

            def close_pack():
                nonlocal cur_tar, cur_files, cur_bytes
                if cur_tar is None:
                    return
                cur_tar.close()
                cur_tar = None
                key = f"{layer_name}/packs/{ts}-{pack_idx:03d}.tar.gz"
                with open(cur_path, "rb") as f:
                    data = f.read()
                packs[key] = {"size": len(data), "sha256": sha256_bytes(data),
                              "files": list(cur_files), "local": cur_path}
                for rel in cur_files:
                    current[rel]["pack"] = key
                log(f"pack ready {key}: {len(cur_files)} files, {len(data)} bytes")
                cur_files, cur_bytes = [], 0

            for rel, ap in changed:
                size = current[rel]["size"]
                if cur_tar is not None and cur_files and cur_bytes + size > self.pack_target:
                    close_pack()
                if cur_tar is None:
                    pack_idx += 1
                    cur_path = os.path.join(tmpdir, f"pack-{pack_idx:03d}.tar.gz")
                    cur_tar = tarfile.open(cur_path, "w:gz", compresslevel=6,
                                           dereference=True)
                cur_tar.add(ap, arcname=rel, recursive=False)
                cur_files.append(rel)
                cur_bytes += size
            close_pack()

            for key, info in packs.items():
                with open(info["local"], "rb") as f:
                    data = f.read()
                self.backend.put(key, data)
                back = self.backend.get(key)
                if len(back) != info["size"] or sha256_bytes(back) != info["sha256"]:
                    raise RuntimeError(f"verification FAILED for {key}")
                log(f"uploaded+verified {key} ({info['size']} bytes)")

            manifest = {
                "layer": layer_name, "timestamp": ts,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "encrypted": False, "file_count": len(current),
                "total_bytes": total_bytes, "changed_files": len(changed),
                "deleted_files": len(deleted),
                "packs": {k: {"size": v["size"], "sha256": v["sha256"]}
                          for k, v in packs.items()},
                "files": current,
            }
            manifest_key = f"{layer_name}/manifests/{ts}.json"
            self.backend.put(manifest_key, json.dumps(manifest, ensure_ascii=False).encode())
            latest = {"layer": layer_name, "timestamp": ts, "manifest_key": manifest_key,
                      "file_count": len(current), "total_bytes": total_bytes}
            self.backend.put(f"{layer_name}/latest.json",
                             json.dumps(latest, ensure_ascii=False).encode())
            back_manifest = json.loads(self.backend.get(manifest_key).decode())
            if back_manifest.get("file_count") != len(current):
                raise RuntimeError("manifest round-trip verification FAILED")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        dur = time.time() - t0
        log(f"=== backup done layer={layer_name} packs={len(packs)} duration={dur:.1f}s ===")
        return {"layer": layer_name, "timestamp": ts, "files": len(current),
                "changed": len(changed), "packs": len(packs),
                "pack_bytes": sum(v["size"] for v in packs.values()),
                "total_bytes": total_bytes, "duration_s": round(dur, 1)}

    # -- restore -----------------------------------------------------------
    def do_restore(self, layer_name, ts, target):
        t0 = time.time()
        if ts == "latest":
            manifest, key = self.load_latest_manifest(layer_name)
            if manifest is None:
                raise SystemExit(f"no latest manifest for {layer_name}")
        else:
            key = f"{layer_name}/manifests/{ts}.json"
            manifest = json.loads(self.backend.get(key).decode())
        files = manifest["files"]
        by_pack = {}
        for rel, info in files.items():
            by_pack.setdefault(info["pack"], []).append(rel)
        log(f"restore layer={layer_name} manifest={key}: {len(files)} files "
            f"from {len(by_pack)} packs -> {target}")
        os.makedirs(self.work_base, exist_ok=True)
        tmpdir = tempfile.mkdtemp(prefix="restore-", dir=self.work_base)
        ok = bad = 0
        bad_list = []
        try:
            for pack_key, rels in sorted(by_pack.items()):
                local_pack = os.path.join(tmpdir, os.path.basename(pack_key))
                with open(local_pack, "wb") as f:
                    f.write(self.backend.get(pack_key))
                wanted = set(rels)
                with tarfile.open(local_pack, "r:gz") as tf:
                    for member in tf.getmembers():
                        if member.name not in wanted or not member.isfile():
                            continue
                        src = tf.extractfile(member)
                        dest = os.path.join(target, member.name)
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        with open(dest, "wb") as out:
                            shutil.copyfileobj(src, out, 1024 * 1024)
                os.remove(local_pack)
                for rel in rels:
                    dest = os.path.join(target, rel)
                    if os.path.isfile(dest) and sha256_file(dest) == files[rel]["sha256"]:
                        ok += 1
                    else:
                        bad += 1
                        bad_list.append(rel)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        dur = time.time() - t0
        log(f"restore done: ok={ok} bad={bad} duration={dur:.1f}s")
        return {"layer": layer_name, "manifest": key, "files_ok": ok,
                "files_bad": bad, "bad_files": bad_list, "duration_s": round(dur, 1)}

    # -- maintain ----------------------------------------------------------
    @staticmethod
    def prune_select(manifests):
        """manifests: [(ts_str, key, datetime)]. Retention: keep all <=14d;
        then newest per ISO week <=8w; then newest per month <=6 months."""
        now = datetime.now(timezone.utc)
        keep, by_week, by_month = set(), {}, {}
        for ts_str, key, dt in manifests:
            age = now - dt
            if age <= timedelta(days=14):
                keep.add(key)
            elif age <= timedelta(weeks=8):
                by_week.setdefault(dt.strftime("%G-W%V"), []).append((dt, key))
            elif age <= timedelta(days=186):
                by_month.setdefault(dt.strftime("%Y-%m"), []).append((dt, key))
        for group in list(by_week.values()) + list(by_month.values()):
            group.sort()
            keep.add(group[-1][1])
        return [key for _, key, _ in manifests if key not in keep]

    def do_maintain(self, prune=False, gc=False):
        all_objects = self.backend.list()
        size_by_key = {o["key"]: o.get("size") for o in all_objects}
        total = sum(o.get("size") or 0 for o in all_objects)
        referenced, pack_expect, manifests_by_layer, problems = set(), {}, {}, []
        for name in self.layers:
            parsed = []
            for o in all_objects:
                if o["key"].startswith(f"{name}/manifests/") and o["key"].endswith(".json"):
                    m = json.loads(self.backend.get(o["key"]).decode())
                    for info in m["files"].values():
                        referenced.add(info["pack"])
                    for pk, pinfo in (m.get("packs") or {}).items():
                        pack_expect[pk] = pinfo
                    dt = datetime.strptime(m["timestamp"][:15], "%Y%m%d-%H%M%S").replace(
                        tzinfo=timezone.utc)
                    parsed.append((m["timestamp"], o["key"], dt))
            manifests_by_layer[name] = parsed
        checked = 0
        for pk, pinfo in sorted(pack_expect.items()):
            if pk not in size_by_key:
                problems.append(f"missing pack {pk}")
            elif size_by_key[pk] != pinfo["size"]:
                problems.append(f"size mismatch {pk}")
            elif sha256_bytes(self.backend.get(pk)) != pinfo["sha256"]:
                problems.append(f"hash mismatch {pk}")
            else:
                checked += 1
        orphans = sorted(k for k in size_by_key if "/packs/" in k and k not in referenced)
        log(f"maintain: objects={len(all_objects)} bytes={total} packs_checked={checked} "
            f"problems={len(problems)} orphans={len(orphans)}")
        for p in problems:
            log("PROBLEM: " + p)
        pruned = []
        if prune:
            for name in self.layers:
                for mk in self.prune_select(manifests_by_layer[name]):
                    self.backend.delete(mk)
                    pruned.append(mk)
                    log(f"pruned manifest {mk}")
            if pruned:
                referenced = set()
                for o in self.backend.list():
                    if "/manifests/" in o["key"] and o["key"].endswith(".json"):
                        m = json.loads(self.backend.get(o["key"]).decode())
                        for info in m["files"].values():
                            referenced.add(info["pack"])
                orphans = sorted(o["key"] for o in self.backend.list()
                                 if "/packs/" in o["key"] and o["key"] not in referenced)
        deleted = []
        if gc:
            for k in orphans:
                self.backend.delete(k)
                deleted.append(k)
                log(f"gc deleted orphan pack {k}")
        return {"objects": len(all_objects), "bytes": total, "packs_checked": checked,
                "problems": problems, "orphans": orphans,
                "deleted_orphans": deleted, "pruned_manifests": pruned}


def main():
    ap = argparse.ArgumentParser(description="Snapshot-manifest backup")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--backend", choices=["local", "r2"], default="local")
    ap.add_argument("--storage-dir", help="local backend: object-store directory")
    ap.add_argument("--layer")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--restore", nargs=2, metavar=("TIMESTAMP", "TARGET_DIR"))
    ap.add_argument("--maintain", action="store_true")
    ap.add_argument("--prune", action="store_true")
    ap.add_argument("--gc", action="store_true")
    args = ap.parse_args()
    with open(args.config) as f:
        config = json.load(f)
    # Paths in the config are relative to the config file's directory.
    cfg_dir = os.path.dirname(os.path.abspath(args.config))
    if not os.path.isabs(config.get("root", ".")):
        config["root"] = os.path.join(cfg_dir, config.get("root", "."))
    if "work_dir" in config and not os.path.isabs(config["work_dir"]):
        config["work_dir"] = os.path.join(cfg_dir, config["work_dir"])
    app = Backup(config, make_backend(args.backend, args.storage_dir))
    if args.maintain:
        print(json.dumps(app.do_maintain(prune=args.prune, gc=args.gc),
                         ensure_ascii=False, indent=2))
        return 0
    if not args.layer:
        ap.error("--layer is required for backup/restore")
    if args.layer not in app.layers:
        ap.error(f"layer {args.layer} not in config (have: {', '.join(app.layers)})")
    if args.restore:
        print(json.dumps(app.do_restore(args.layer, args.restore[0], args.restore[1]),
                         ensure_ascii=False, indent=2))
        return 0
    print(json.dumps(app.do_backup(args.layer, dry_run=args.dry_run),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
