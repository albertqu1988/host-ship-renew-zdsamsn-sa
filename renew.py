#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os, sys, json, requests
from datetime import datetime

RENEW_URL = os.environ.get("RENEW_URL", "").strip()
SERVER_ID = os.environ.get("SERVER_ID", "749b2d00").strip()
COOKIE = os.environ.get("SESSION_COOKIE", "").strip()
AUTH_HEADER = os.environ.get("AUTH_HEADER", "").strip()
METHOD = (os.environ.get("RENEW_METHOD") or "POST").upper()
BODY_RAW = os.environ.get("RENEW_BODY", "").strip()

if not RENEW_URL or not COOKIE:
    print("[✗] 缺少 RENEW_URL 或 SESSION_COOKIE")
    sys.exit(1)

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Cookie": COOKIE,
    "Referer": f"https://panel.host-ship.com/server/{SERVER_ID}",
}
if AUTH_HEADER:
    headers["Authorization"] = AUTH_HEADER

body = None
if BODY_RAW:
    try:
        body = json.loads(BODY_RAW)
    except Exception:
        body = BODY_RAW

try:
    if METHOD == "GET":
        r = requests.get(RENEW_URL, headers=headers, timeout=30)
    else:
        if isinstance(body, dict):
            r = requests.post(RENEW_URL, headers=headers, json=body, timeout=30)
        else:
            r = requests.post(RENEW_URL, headers=headers, data=body, timeout=30)

    print(f"[{datetime.now()}] HTTP {r.status_code}")
    print(r.text[:800])

    if r.ok:
        print("[✓] 续期接口调用成功")
    else:
        print("[✗] 续期接口返回非 2xx")
        sys.exit(1)
except Exception as e:
    print(f"[✗] 请求异常: {e}")
    sys.exit(1)
