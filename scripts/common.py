"""Shared helpers: config, storage, HTTP."""
import datetime as dt
import html as H
import json
import os
import re
import subprocess
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"


def load_env(path=None):
    """Read KEY=VALUE lines from .env into os.environ (does not override existing vars)."""
    path = path or os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config():
    load_env()
    path = os.environ.get("JOBS_CONFIG") or os.path.join(ROOT, "config.yaml")
    if not os.path.exists(path):
        path = os.path.join(ROOT, "config.example.yaml")
    import yaml
    cfg = yaml.safe_load(open(path, encoding="utf-8")) or {}
    data_dir = cfg.get("data_dir") or "data"
    if not os.path.isabs(data_dir):
        data_dir = os.path.join(ROOT, data_dir)
    os.makedirs(data_dir, exist_ok=True)
    cfg["data_dir"] = data_dir
    cfg["_path"] = path
    return cfg


def resolve(cfg, p):
    p = os.path.expanduser(os.path.expandvars(p or ""))
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def norm(t):
    return re.sub(r"[^a-zа-яіїєґ0-9]+", " ", (t or "").lower()).strip()


def text(s):
    """HTML -> plain text."""
    s = re.sub(r"<script.*?</script>|<style.*?</style>", "", s or "", flags=re.S)
    s = re.sub(r"<br\s*/?>|</p>|</li>|</div>|</h\d>", "\n", s)
    s = H.unescape(re.sub(r"<[^>]+>", " ", s))
    s = re.sub(r"[ \t\xa0]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def get_json(url, headers=None, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def curl(url, cfg=None, proxy=None, timeout=40, ua=UA, method="GET", body=None, headers=None):
    """GET/POST through system curl, optionally via an SSH host with a residential IP.

    proxy: {"mode": "direct"} or {"mode": "ssh", "ssh_host": "user@host"}.
    Returns (http_code, body_text).
    """
    args = ["curl", "-s", "-L", "-m", "30", "-A", ua, "-w", "\\n__HTTP%{http_code}"]
    for k, v in (headers or {}).items():
        args += ["-H", f"{k}: {v}"]
    if body is not None:
        args += ["-X", method, "-d", body]
    args.append(url)
    proxy = proxy or {"mode": "direct"}
    if proxy.get("mode") == "ssh" and proxy.get("ssh_host"):
        import shlex
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", proxy["ssh_host"],
               " ".join(shlex.quote(a) for a in args)]
    else:
        cmd = [a.replace("\\n", "\n") if a.startswith("\\n__HTTP") else a for a in args]
    out = subprocess.run(cmd, capture_output=True, timeout=timeout).stdout.decode("utf-8", "replace")
    m = re.search(r"\n__HTTP(\d+)$", out)
    if not m:
        raise RuntimeError("curl: no response (proxy unreachable?)")
    return int(m.group(1)), out[: m.start()]


class Store:
    """jobs.json: {"jobs": {key: record}, "meta": {...}}. Key = "<source>:<id>"."""

    def __init__(self, cfg):
        self.path = os.path.join(cfg["data_dir"], "jobs.json")

    def load(self):
        if os.path.exists(self.path):
            return json.load(open(self.path, encoding="utf-8"))
        return {"jobs": {}, "meta": {}}

    def save(self, s):
        tmp = self.path + ".tmp"
        json.dump(s, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
