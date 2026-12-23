import json, os, urllib.request

key = None
for line in open(os.path.expanduser("~/.uzi-skill/mx.env"), encoding="utf-8"):
    line = line.strip()
    if line.startswith("MX_APIKEY="):
        key = line.split("=", 1)[1].strip().strip('"').strip("'")
assert key, "no MX_APIKEY in mx.env"

BASE = "https://mkapi2.dfcfs.com/finskillshub"
def call(path, body):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={"apikey": key, "Content-Type": "application/json",
                 "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {"raw": "unparseable"}

for path, body in [("/api/claw/mockTrading/balance", {}),
                   ("/api/claw/mockTrading/positions", {})]:
    status, resp = call(path, body)
    print(f"--- {path} -> HTTP {status}")
    print(json.dumps(resp, ensure_ascii=False)[:1200])
