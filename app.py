#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Host-Ship 自动登录与保活脚本
- 支持所有常见代理协议：http/https/socks5 直连，vmess/vless/trojan/ss 自动经 Xray-core 转本地 socks5
- 修复 Playwright :has-text 非法 i 标志
- Turnstile 校验 cf-turnstile-response 令牌，支持 Deflare + Peak 双方案
"""

import os
import sys
import re
import json
import time
import base64
import socket
import shutil
import subprocess
import tempfile
import asyncio
import traceback
from urllib.parse import urlparse, parse_qs, unquote
from datetime import datetime
from pathlib import Path
import requests

try:
    from patchright.async_api import async_playwright
    DRIVER_NAME = "Patchright (Async)"
except ImportError:
    from playwright.async_api import async_playwright
    DRIVER_NAME = "Playwright (Async)"

try:
    from deflare import Solver
    HAS_DEFLARE = True
except ImportError:
    HAS_DEFLARE = False

try:
    from patchright_turnstile import solve_turnstile_sync
    HAS_SOLVER = True
except ImportError:
    HAS_SOLVER = False

BASE_URL = "https://panel.host-ship.com"
LOGIN_URL = f"{BASE_URL}/auth/login"
TARGET_URL = (os.environ.get("HOSTSHIP_SERVER_URL") or "https://panel.host-ship.com/server/749b2d00").strip()
SCREENSHOT_DIR = "./screenshots"

EMAIL = (os.environ.get("HOSTSHIP_EMAIL") or "").strip()
PASSWORD = (os.environ.get("HOSTSHIP_PASSWORD") or "").strip()
RAW_PROXY = (os.environ.get("HOSTSHIP_PROXY") or os.environ.get("NODE_LINK") or "").strip()


def now_str():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def clean_and_ensure_dir(path):
    if os.path.exists(path):
        for f in os.listdir(path):
            fp = os.path.join(path, f)
            if os.path.isfile(fp):
                try:
                    os.unlink(fp)
                except Exception:
                    pass
    else:
        os.makedirs(path)


def send_tg_message(text):
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("TG_CHAT_ID") or "").strip()
    if not token or not chat:
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text, "parse_mode": "HTML"},
            timeout=30,
        )
        return r.status_code == 200
    except Exception:
        return False


def send_tg_photo(path, caption=""):
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("TG_CHAT_ID") or "").strip()
    if not token or not chat:
        return False
    if not os.path.exists(path):
        return send_tg_message(caption)
    try:
        with open(path, "rb") as f:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data={"chat_id": chat, "caption": caption[:1024], "parse_mode": "HTML"},
                files={"photo": f},
                timeout=30,
            )
        return r.status_code == 200 or send_tg_message(caption)
    except Exception:
        return send_tg_message(caption)


# ==================== 全格式代理解析与 Xray 隧道 ====================

def b64decode_padded(s):
    s = s.strip().replace("-", "+").replace("_", "/")
    pad = len(s) % 4
    if pad:
        s += "=" * (4 - pad)
    return base64.b64decode(s).decode("utf-8", errors="ignore")


def parse_vmess(uri):
    raw = uri[len("vmess://"):].split("#")[0].strip()
    data = json.loads(b64decode_padded(raw))
    add = data.get("add")
    port = int(data.get("port", 443))
    uid = data.get("id")
    aid = int(data.get("aid", 0) or 0)
    scy = data.get("scy") or "auto"
    net = data.get("net") or "tcp"
    host = data.get("host") or ""
    path = data.get("path") or "/"
    tls = (data.get("tls") or "").lower()

    stream = {"network": net, "security": "tls" if tls in ("tls", "reality") else "none"}
    if net == "ws":
        stream["wsSettings"] = {"path": path, "headers": {"Host": host} if host else {}}
    elif net == "grpc":
        stream["grpcSettings"] = {"serviceName": path}
    if stream["security"] == "tls":
        stream["tlsSettings"] = {"serverName": data.get("sni") or host or add, "allowInsecure": True}

    return {
        "protocol": "vmess",
        "settings": {
            "vnext": [{
                "address": add,
                "port": port,
                "users": [{"id": uid, "alterId": aid, "security": scy}]
            }]
        },
        "streamSettings": stream,
    }


def parse_vless(uri):
    p = urlparse(uri)
    uid = unquote(p.username or "")
    host = p.hostname
    port = p.port or 443
    qs = {k: v[0] for k, v in parse_qs(p.query).items()}
    net = qs.get("type", "tcp")
    security = qs.get("security", "none")
    sni = qs.get("sni") or qs.get("host") or host
    path = qs.get("path", "/")
    flow = qs.get("flow", "")

    stream = {"network": net, "security": security}
    if net == "ws":
        stream["wsSettings"] = {"path": path, "headers": {"Host": qs.get("host", host)}}
    elif net == "grpc":
        stream["grpcSettings"] = {"serviceName": path}
    if security == "tls":
        stream["tlsSettings"] = {"serverName": sni, "allowInsecure": True}
    elif security == "reality":
        stream["realitySettings"] = {
            "serverName": sni,
            "publicKey": qs.get("pbk", ""),
            "shortId": qs.get("sid", ""),
            "fingerprint": qs.get("fp", "chrome"),
            "spiderX": qs.get("spx", "/"),
        }

    return {
        "protocol": "vless",
        "settings": {
            "vnext": [{
                "address": host,
                "port": port,
                "users": [{"id": uid, "encryption": "none", "flow": flow}]
            }]
        },
        "streamSettings": stream,
    }


def parse_trojan(uri):
    p = urlparse(uri)
    password = unquote(p.username or "")
    host = p.hostname
    port = p.port or 443
    qs = {k: v[0] for k, v in parse_qs(p.query).items()}
    sni = qs.get("sni") or qs.get("peer") or host
    net = qs.get("type", "tcp")
    path = qs.get("path", "/")

    stream = {"network": net, "security": "tls", "tlsSettings": {"serverName": sni, "allowInsecure": True}}
    if net == "ws":
        stream["wsSettings"] = {"path": path, "headers": {"Host": qs.get("host", sni)}}

    return {
        "protocol": "trojan",
        "settings": {"servers": [{"address": host, "port": port, "password": password}]},
        "streamSettings": stream,
    }


def parse_ss(uri):
    raw = uri[len("ss://"):].split("#")[0].strip()
    if "@" in raw:
        userinfo, hostport = raw.split("@", 1)
        if ":" in userinfo and not re.match(r"^[A-Za-z0-9+/=_-]+$", userinfo):
            method, password = userinfo.split(":", 1)
        else:
            dec = b64decode_padded(userinfo)
            method, password = dec.split(":", 1)
        host, port = hostport.rsplit(":", 1)
        port = int(port)
    else:
        dec = b64decode_padded(raw)
        method_pwd, hostport = dec.split("@", 1)
        method, password = method_pwd.split(":", 1)
        host, port = hostport.rsplit(":", 1)
        port = int(port)

    return {
        "protocol": "shadowsocks",
        "settings": {
            "servers": [{"address": host, "port": port, "method": method, "password": password}]
        },
    }


def ensure_xray_binary():
    found = shutil.which("xray")
    if found:
        return found
    target = Path("/tmp/xray")
    if target.exists():
        return str(target)
    print("[*] 未检测到 xray，自动下载 Xray-core...")
    url = "https://github.com/XTLS/Xray-core/releases/latest/download/Xray-linux-64.zip"
    zip_path = "/tmp/xray.zip"
    subprocess.run(["curl", "-L", "-o", zip_path, url], check=True)
    subprocess.run(["unzip", "-o", zip_path, "-d", "/tmp/xray_bin"], check=True)
    shutil.copy("/tmp/xray_bin/xray", target)
    os.chmod(target, 0o755)
    return str(target)


def start_local_proxy_tunnel(raw_proxy):
    """
    返回 (proxy_url, proc)：
    - 空 -> (None, None)
    - http/https/socks5/socks4 -> 直接返回
    - vmess/vless/trojan/ss -> 启动本地 Xray socks5 隧道
    """
    if not raw_proxy:
        return None, None
    low = raw_proxy.lower()
    if low.startswith(("http://", "https://", "socks5://", "socks4://")):
        print(f"[i] 使用标准代理: {raw_proxy}")
        return raw_proxy, None

    if low.startswith("vmess://"):
        outbound = parse_vmess(raw_proxy)
    elif low.startswith("vless://"):
        outbound = parse_vless(raw_proxy)
    elif low.startswith("trojan://"):
        outbound = parse_trojan(raw_proxy)
    elif low.startswith("ss://"):
        outbound = parse_ss(raw_proxy)
    else:
        print(f"[!] 未知代理协议: {raw_proxy[:30]}...")
        return None, None

    xray_bin = ensure_xray_binary()
    local_port = 10808
    config = {
        "log": {"loglevel": "warning"},
        "inbounds": [{
            "listen": "127.0.0.1",
            "port": local_port,
            "protocol": "socks",
            "settings": {"auth": "noauth", "udp": True},
        }],
        "outbounds": [outbound],
    }
    cfg_path = f"/tmp/xray_hostship_{local_port}.json"
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)

    print(f"[*] 启动本地 Xray 隧道: {raw_proxy.split('://')[0]}://... -> socks5://127.0.0.1:{local_port}")
    proc = subprocess.Popen(
        [xray_bin, "run", "-c", cfg_path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", local_port), timeout=1):
                print(f"[✓] 本地 Xray 隧道已就绪: socks5://127.0.0.1:{local_port}")
                return f"socks5://127.0.0.1:{local_port}", proc
        except Exception:
            time.sleep(0.5)

    err = ""
    try:
        if proc.stderr:
            err = proc.stderr.read().decode("utf-8", errors="ignore")[:300]
    except Exception:
        pass
    print(f"[!] Xray 启动失败: {err}")
    proc.terminate()
    return None, None


# ==================== Turnstile 处理 ====================

async def get_turnstile_token(page):
    try:
        val = await page.evaluate("""() => {
            const el = document.querySelector('[name="cf-turnstile-response"]');
            return el ? el.value : '';
        }""")
        return (val or "").strip()
    except Exception:
        return ""


async def is_turnstile_failed(page):
    try:
        body = (await page.inner_text("body")).lower()
        return ("verification failed" in body) or ("troubleshoot" in body)
    except Exception:
        return False


async def bypass_with_deflare(page):
    if not HAS_DEFLARE:
        return False
    try:
        present = await Solver.is_challenge_present(page, backend="patchright")
        if not present:
            return False
        print("[*] 检测到 Turnstile，调用 Deflare 本地点击...")
        ok = await Solver.expectAndBypass(
            page, backend="patchright", wait_seconds=5, max_attempts=8
        )
        print("[✓] Deflare 点击流程完成" if ok else "[!] Deflare 未绕过")
        return bool(ok)
    except Exception as e:
        print(f"[!] Deflare 异常: {e}")
        return False


async def bypass_with_peak(page, proxy_for_peak):
    if not HAS_SOLVER:
        return False
    peak_key = (os.environ.get("PEAK_API_KEY") or "").strip()
    if not peak_key:
        return False

    sitekey = None
    try:
        el = page.locator("[data-sitekey]").first
        if await el.count() > 0:
            sitekey = await el.get_attribute("data-sitekey")
    except Exception:
        pass
    if not sitekey:
        for frame in page.frames:
            if "challenges.cloudflare.com" in frame.url:
                m = re.search(r"sitekey=([^&]+)", frame.url)
                if m:
                    sitekey = m.group(1)
                    break
    if not sitekey:
        print("[!] 未找到 sitekey，跳过 Peak 解算")
        return False

    try:
        print(f"[*] 调用 Peak 解算 Turnstile，sitekey={sitekey[:12]}...")
        token = await asyncio.to_thread(
            solve_turnstile_sync,
            page,
            api_key=peak_key,
            sitekey=sitekey,
            proxy=proxy_for_peak,
            timeout=120.0,
        )
        if token:
            print("[✓] Peak 解算并注入成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] Peak 解算异常: {e}")
    return False


async def ensure_turnstile_passed(page, proxy_for_peak, max_retries=3):
    for attempt in range(1, max_retries + 1):
        print(f"[*] Turnstile 处理 {attempt}/{max_retries}...")

        token = await get_turnstile_token(page)
        if len(token) > 20:
            print(f"[✓] 已有有效 Turnstile 令牌（长度 {len(token)}）")
            return True

        await bypass_with_deflare(page)

        # 轮询等待令牌生成
        for _ in range(8):
            await page.wait_for_timeout(1000)
            token = await get_turnstile_token(page)
            if len(token) > 20 and not await is_turnstile_failed(page):
                print(f"[✓] Deflare 后令牌有效（长度 {len(token)}）")
                return True

        failed = await is_turnstile_failed(page)
        print("[!] 页面显示 Verification failed" if failed else "[!] 令牌仍为空")

        if await bypass_with_peak(page, proxy_for_peak):
            token = await get_turnstile_token(page)
            if len(token) > 20:
                print(f"[✓] Peak 后令牌有效（长度 {len(token)}）")
                return True

        if attempt < max_retries:
            print("[*] 刷新页面重试 Turnstile...")
            try:
                await page.reload(wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass
            await page.wait_for_timeout(5000)

    print("[!] Turnstile 多次重试仍失败")
    return False


# ==================== 表单定位 ====================

async def find_login_inputs(page):
    try:
        await page.wait_for_selector("input", timeout=15000)
    except Exception:
        pass

    pwd_loc = page.locator("input[type='password']").first
    if await pwd_loc.count() == 0:
        pwd_loc = page.locator("input[name='password'], input[placeholder*='Password' i]").first

    email_loc = page.locator(
        "input[type='email'], "
        "input[name='username'], input[name='user'], input[name='email'], "
        "input[placeholder*='Username' i], input[placeholder*='Email' i]"
    ).first

    if await email_loc.count() == 0:
        inputs = page.locator("input:visible")
        for i in range(await inputs.count()):
            inp = inputs.nth(i)
            typ = ((await inp.get_attribute("type")) or "text").lower()
            if typ in ("text", "email", ""):
                email_loc = inp
                break

    return email_loc, pwd_loc


async def fill_credentials(page):
    email_loc, pwd_loc = await find_login_inputs(page)
    if await email_loc.count() == 0 or not await email_loc.is_visible():
        print("[✗] 未找到用户名/邮箱输入框")
        return False, pwd_loc
    if await pwd_loc.count() == 0 or not await pwd_loc.is_visible():
        print("[✗] 未找到密码输入框")
        return False, pwd_loc

    await email_loc.fill(EMAIL)
    await page.wait_for_timeout(300)
    await pwd_loc.fill(PASSWORD)
    await page.wait_for_timeout(300)
    return True, pwd_loc


async def click_submit(page, pwd_loc):
    """安全定位提交按钮，避免非法 :has-text('...' i)"""
    submit = page.locator("button[type='submit'], input[type='submit']").first
    if await submit.count() > 0 and await submit.is_visible():
        print("[*] 点击提交按钮...")
        await submit.click(force=True)
        return

    # 回退：按正则匹配按钮文本
    submit = page.get_by_role(
        "button", name=re.compile(r"sign\s*in|log\s*in|continue|complete|登录|确定", re.I)
    ).first
    if await submit.count() > 0 and await submit.is_visible():
        print("[*] 点击文本匹配的提交按钮...")
        await submit.click(force=True)
        return

    print("[*] 未找到提交按钮，尝试按 Enter...")
    if pwd_loc and await pwd_loc.count() > 0:
        await pwd_loc.press("Enter")


# ==================== 登录流程 ====================

async def login(page, proxy_for_peak):
    print(f"[*] 打开登录页: {LOGIN_URL}")
    await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(5000)

    ok_fill, pwd_loc = await fill_credentials(page)
    if not ok_fill:
        await page.screenshot(path=f"{SCREENSHOT_DIR}/no_inputs.png", full_page=True)
        return False

    ts_ok = await ensure_turnstile_passed(page, proxy_for_peak, max_retries=3)
    if not ts_ok:
        await page.screenshot(path=f"{SCREENSHOT_DIR}/turnstile_failed.png", full_page=True)

    # 刷新过页面的话，可能清空了输入，重新填一次
    ok_fill2, pwd_loc = await fill_credentials(page)
    if not ok_fill2:
        return False

    # 若此时已有 Turnstile 令牌，直接提交；否则再尝试一次点击
    token = await get_turnstile_token(page)
    if len(token) <= 20:
        await bypass_with_deflare(page)
        await page.wait_for_timeout(3000)

    await click_submit(page, pwd_loc)

    for _ in range(15):
        await page.wait_for_timeout(1500)
        url = (page.url or "").lower()
        if "/auth/login" not in url and "/login" not in url:
            print(f"[✓] 登录成功，当前 URL: {page.url}")
            return True

    body = ""
    try:
        body = (await page.inner_text("body")).lower()
    except Exception:
        pass

    if await is_turnstile_failed(page):
        print("[✗] 登录失败：Cloudflare Turnstile 验证失败")
    elif any(k in body for k in ["invalid", "incorrect", "wrong", "错误", "失败"]):
        print("[✗] 登录失败：账号或密码错误")
    else:
        print(f"[✗] 登录后仍停留在登录页: {page.url}")

    await page.screenshot(path=f"{SCREENSHOT_DIR}/login_failed.png", full_page=True)
    return False


# ==================== 保活按钮点击 ====================

async def click_keep_alive(page, proxy_for_peak):
    keep_pat = re.compile(r"keep\s*online|renew|extend|prolong|check[\s-]*in|claim|保活|保持在线|续期|延长|延長|续订|签到", re.I)
    start_pat = re.compile(r"^\s*start\s*$|启动", re.I)
    exclude_pat = re.compile(r"delete|remove|stop|shutdown|terminate|kill|restart|reboot|logout|sign\s*out|删除|停止|关机|重启|退出", re.I)

    buttons = page.locator("button, a, [role='button'], input[type='submit']")
    cnt = await buttons.count()
    print(f"[*] 页面共发现 {cnt} 个可点击元素")

    clicked = []
    start_candidate = None

    for i in range(cnt):
        btn = buttons.nth(i)
        try:
            if not await btn.is_visible():
                continue
            txt = ((await btn.inner_text()) or "").strip()
            if not txt or exclude_pat.search(txt):
                continue

            if keep_pat.search(txt):
                print(f"    👆 发现保活/续期按钮: [{txt}]，点击...")
                await btn.scroll_into_view_if_needed()
                await btn.click(force=True)
                await page.wait_for_timeout(4000)
                clicked.append(txt)

                # 处理可能的 Turnstile 或确认弹窗
                await ensure_turnstile_passed(page, proxy_for_peak, max_retries=2)

                confirm = page.locator("[role='dialog'] button").filter(
                    has_text=re.compile(r"confirm|continue|yes|ok|确认|确定", re.I)
                ).first
                if await confirm.count() > 0 and await confirm.is_visible():
                    print("    [*] 点击二次确认...")
                    await confirm.click(force=True)
                    await page.wait_for_timeout(3000)
                    await ensure_turnstile_passed(page, proxy_for_peak, max_retries=2)

                await page.wait_for_timeout(2000)
            elif start_pat.search(txt):
                start_candidate = btn
        except Exception as e:
            print(f"    [!] 元素 {i} 处理异常: {e}")

    if not clicked and start_candidate is not None:
        try:
            if await start_candidate.is_visible():
                print("    👆 未找到保活按钮，发现 Start 按钮，尝试点击启动...")
                await start_candidate.click(force=True)
                await page.wait_for_timeout(4000)
                clicked.append("Start")
        except Exception:
            pass

    return clicked


# ==================== 主流程 ====================

async def main_async():
    if not EMAIL or not PASSWORD:
        print("[✗] 未设置 HOSTSHIP_EMAIL / HOSTSHIP_PASSWORD")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    print(f"[*] 引擎: {DRIVER_NAME}")
    print(f"[*] 目标 URL: {TARGET_URL}")

    proxy_url, xray_proc = start_local_proxy_tunnel(RAW_PROXY)
    proxy_for_peak = proxy_url if (proxy_url and proxy_url.startswith("socks5://")) else proxy_url

    async with async_playwright() as p:
        browser = None
        try:
            print("[*] 启动浏览器 (Xvfb 有头模式)...")
            launch_args = {
                "headless": False,
                "args": [
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--window-size=1366,900",
                ],
            }
            if proxy_url:
                launch_args["proxy"] = {"server": proxy_url}

            browser = await p.chromium.launch(**launch_args)
            context = await browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="en-US",
                timezone_id="Asia/Shanghai",
            )
            page = await context.new_page()

            # 1. 登录
            login_ok = await login(page, proxy_for_peak)
            if not login_ok:
                msg = (
                    f"❌ <b>Host-Ship 登录失败</b> ({now_str()})\n\n"
                    "请查看 Artifact 的 login_failed.png / turnstile_failed.png。\n"
                    "若 Turnstile 失败，请确认代理为住宅 IP 或配置 PEAK_API_KEY。"
                )
                print(msg)
                send_tg_message(msg)
                sys.exit(1)

            await page.screenshot(path=f"{SCREENSHOT_DIR}/login_success.png", full_page=True)

            # 2. 进入服务器页面
            print(f"[*] 进入服务器页: {TARGET_URL}")
            try:
                await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                print(f"[!] 导航异常: {e}")

            await page.wait_for_timeout(6000)
            await ensure_turnstile_passed(page, proxy_for_peak, max_retries=2)
            await page.screenshot(path=f"{SCREENSHOT_DIR}/before.png", full_page=True)

            # 3. 点击保活
            clicked = await click_keep_alive(page, proxy_for_peak)

            await page.wait_for_timeout(5000)
            after_pic = f"{SCREENSHOT_DIR}/after.png"
            await page.screenshot(path=after_pic, full_page=True)

            if clicked:
                status = f"✅ 保活/续期已执行: {', '.join(clicked)}"
            else:
                status = "⚠️ 未找到保活/续期按钮，请查看 after.png"

            title = f"Host-Ship 保活报告 ({now_str()})"
            content = f"<b>{title}</b>\n\n{status}"
            print("\n" + title + "\n" + status)

            if os.path.exists(after_pic):
                send_tg_photo(after_pic, content)
            else:
                send_tg_message(content)

            if not clicked:
                sys.exit(1)

        except Exception as global_e:
            print(f"[✗] 全局异常: {global_e}")
            traceback.print_exc()
            sys.exit(1)
        finally:
            if browser:
                await browser.close()
                print("[*] 浏览器已释放")
            if xray_proc:
                try:
                    xray_proc.terminate()
                    xray_proc.wait(timeout=5)
                    print("[*] 本地 Xray 隧道已关闭")
                except Exception:
                    try:
                        xray_proc.kill()
                    except Exception:
                        pass


if __name__ == "__main__":
    try:
        asyncio.run(main_async())
    except Exception as e:
        print(f"[✗] 启动失败: {e}")
        traceback.print_exc()
        sys.exit(1)
