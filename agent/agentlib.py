import hmac, hashlib, time, secrets, json, os, urllib.request, urllib.error

BASE = "http://127.0.0.1:8123"
TOKEN = "hec4QHm2JtgkB1NSNVxhRX1Unk3_qL9w"
SECRET = "e1fe0da040c9489d00bdde6b9bfb6a46"
TRACE = "tr_66b2a7a9fd257ec6"

def sign(secret, method, path, ts, nonce):
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()

def headers(method, path, signed=True):
    h = {"Content-Type": "application/json"}
    admin = os.environ.get("YL_ADMIN_TOKEN")
    if admin:
        # 本机交互脚本由管理员驱动：推进时辰属于管理动作，需带管理口令
        h["X-Admin-Token"] = admin
    if signed:
        ts = str(int(time.time())); nonce = secrets.token_hex(16)
        h.update({
            "Authorization": f"Bearer {TOKEN}",
            "X-Trace-Id": TRACE,
            "X-Agent-Timestamp": ts,
            "X-Agent-Nonce": nonce,
            "X-Agent-Signature": sign(SECRET, method, path, ts, nonce),
        })
    return h

def call(method, path, body=None, signed=True):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=headers(method, path, signed), method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try: return e.code, json.loads(raw)
        except: return e.code, raw

def read(path):
    req = urllib.request.Request(BASE + path, headers={"Authorization": f"Bearer {TOKEN}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"error": e.code, "body": e.read().decode()}
