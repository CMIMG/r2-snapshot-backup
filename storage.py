#!/usr/bin/env python3
"""Storage backends for r2-snapshot-backup.

Two backends implement the same tiny object-store interface
(put / get / delete / list):

* ``LocalBackend`` — a plain directory on disk. No account, no network.
  Ideal for a first run, CI, and the demo in the README.
* ``R2Backend`` — Cloudflare R2 via its REST API. Credentials come only
  from environment variables; nothing is read from disk or logged:

      CLOUDFLARE_ACCOUNT_ID   your Cloudflare account id
      R2_BUCKET               bucket name
      CLOUDFLARE_API_TOKEN    API token with R2 read/write on that bucket
"""
import json
import os
import urllib.error
import urllib.request
from urllib.parse import quote


class LocalBackend:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)

    def _path(self, key):
        path = os.path.normpath(os.path.join(self.root, key))
        if not (path == self.root or path.startswith(self.root + os.sep)):
            raise ValueError(f"key escapes storage root: {key}")
        return path

    def put(self, key, data: bytes):
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def get(self, key) -> bytes:
        with open(self._path(key), "rb") as f:
            return f.read()

    def delete(self, key):
        try:
            os.remove(self._path(key))
        except FileNotFoundError:
            pass

    def list(self, prefix=""):
        out = []
        for dirpath, _dirnames, filenames in os.walk(self.root):
            for name in filenames:
                full = os.path.join(dirpath, name)
                key = os.path.relpath(full, self.root).replace(os.sep, "/")
                if key.startswith(prefix):
                    out.append({"key": key, "size": os.path.getsize(full)})
        return sorted(out, key=lambda o: o["key"])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused")


class R2Backend:
    BASE = "https://api.cloudflare.com/client/v4"

    def __init__(self, account_id=None, bucket=None, token=None):
        self.account_id = account_id or os.environ.get("CLOUDFLARE_ACCOUNT_ID")
        self.bucket = bucket or os.environ.get("R2_BUCKET")
        self.token = token or os.environ.get("CLOUDFLARE_API_TOKEN")
        missing = [n for n, v in (("CLOUDFLARE_ACCOUNT_ID", self.account_id),
                                  ("R2_BUCKET", self.bucket),
                                  ("CLOUDFLARE_API_TOKEN", self.token)) if not v]
        if missing:
            raise SystemExit("missing environment variables: " + ", ".join(missing))

    def _req(self, method, path, data=None, ctype=None):
        headers = {"Authorization": f"Bearer {self.token}"}
        if ctype:
            headers["Content-Type"] = ctype
        r = urllib.request.Request(self.BASE + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.build_opener(_NoRedirect()).open(r, timeout=600) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode())
                msg = json.dumps(body.get("errors"), ensure_ascii=False)
            except Exception:
                msg = f"HTTP {e.code}"
            raise RuntimeError(f"{method} {path} failed: {msg}") from None

    def _obj_path(self, key):
        return (f"/accounts/{self.account_id}/r2/buckets/{self.bucket}"
                f"/objects/{quote(key, safe='/')}")

    def put(self, key, data: bytes):
        self._req("PUT", self._obj_path(key), data=data, ctype="application/octet-stream")

    def get(self, key) -> bytes:
        _s, body = self._req("GET", self._obj_path(key))
        return body

    def delete(self, key):
        self._req("DELETE", self._obj_path(key))

    def list(self, prefix=""):
        out, cursor = [], None
        while True:
            path = (f"/accounts/{self.account_id}/r2/buckets/{self.bucket}"
                    f"/objects?per_page=1000")
            if prefix:
                path += f"&prefix={quote(prefix)}"
            if cursor:
                path += f"&cursor={quote(cursor)}"
            _s, body = self._req("GET", path)
            payload = json.loads(body.decode())
            out.extend(payload.get("result") or [])
            cursor = (payload.get("result_info") or {}).get("cursor")
            if not cursor:
                break
        return out


def make_backend(kind, storage_dir=None):
    if kind == "local":
        if not storage_dir:
            raise SystemExit("--storage-dir is required for the local backend")
        return LocalBackend(storage_dir)
    if kind == "r2":
        return R2Backend()
    raise SystemExit(f"unknown backend: {kind}")
