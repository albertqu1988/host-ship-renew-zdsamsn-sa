#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Host-Ship 自动续期 / 开机脚本
- 优先 Patchright（过 CF 更稳），失败回退 Playwright
- 参考 katabump-renew：Turnstile token 检测 + 点击/等待
- GitHub Actions 需配合 xvfb-run（headless=False）
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import requests

# ---------- 浏览器引擎 ----------
try:
    from patchright.async_api import async_playwright, Page, BrowserContext
    ENGINE = "patchright"
except ModuleNotFoundError:
    from playwright.async_api import async_playwright, Page, BrowserContext
    ENGINE = "playwright"

# ---------- 配置（环境变量） ----------
EMAIL = os.environ.get("EMAIL", "").strip()
PASSWORD = os.environ.get("PASSWORD", "").strip()
SERVER_ID = os.environ.get("SERVER_ID", "749b2d00").strip()
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()

BASE_URL = "https://panel.host-ship.com"
SERVER_URL = f"{BASE_URL}/server/{SERVER_ID}"
PROFILE_DIR = Path(os.environ.get("PROFILE_DIR", "./browser_profile")).resolve()
SCREENSHOT_DIR = Path(".")

IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
PROXY_SERVER = os.environ.get("PROXY_SERVER", "http://127.0.0.1:1081").strip()


# ---------- Telegram ----------
def send_tg(icon: str, title: str, detail: str = "") -> None:
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("ℹ️ 未配置 TG，跳过推送")
        return
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600))
    if "@" in EMAIL:
        name, domain = EMAIL.split("@", 1)
        masked = f"{name[:2]}****{name[-2:]}@{domain}" if len(name) > 4 else EMAIL
    else:
        masked = (EMAIL[:2] + "****") if EMAIL else "N/A"
    text = (
        f"🚀 Host-Ship 通知\n\n"
        f"{icon} {title}\n"
        f"👤 账户: {masked}\n"
        f"🖥️ 服务器: {SERVER_ID}\n"
        f"⏱️ 时间: {ts}\n"
        f"{detail}"
    )
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": text},
            timeout=15,
        )
        print("📩 TG 推送成功" if r.status_code == 200 else f"⚠️ TG 失败: {r.text[:200]}")
    except Exception as e:
        print(f"⚠️ TG 异常: {e}")


def send_tg_photo(path: str | Path, caption: str = "") -> None:
    path = Path(path)
    if not TG_BOT_TOKEN or not TG_CHAT_ID or not path.exists():
        return
    try:
        with path.open("rb") as f:
            requests.post(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto",
                data={"chat_id": TG_CHAT_ID, "caption": caption[:1000]},
                files={"photo": f},
                timeout=30,
            )
        print(f"📸 截图已推送: {path.name}")
    except Exception as e:
        print(f"⚠️ 截图推送失败: {e}")


async def shot(page: Page, name: str) -> Path:
    p = SCREENSHOT_DIR / name
    await page.screenshot(path=str(p), full_page=True)
    print(f"📷 截图: {p}")
    return p


# ---------- Turnstile ----------
async def turnstile_solved(page: Page) -> bool:
    try:
        return await page.evaluate(
            """() => {
                const i = document.querySelector('input[name="cf-turnstile-response"]');
                return !!(i && i.value && i.value.length > 20);
            }"""
        )
    except Exception:
        return False


async def expand_turnstile(page: Page) -> None:
    try:
        await page.evaluate(
            """() => {
                const ts = document.querySelector('input[name="cf-turnstile-response"]');
                if (!ts) return;
                let el = ts;
                for (let i = 0; i < 20 && el; i++) {
                    el = el.parentElement;
                    if (!el) break;
                    const s = getComputedStyle(el);
                    if (s.overflow === 'hidden' || s.overflowX === 'hidden' || s.overflowY === 'hidden')
                        el.style.overflow = 'visible';
                    el.style.minWidth = 'max-content';
                }
                document.querySelectorAll('iframe').forEach(f => {
                    if (f.src && f.src.includes('challenges.cloudflare.com')) {
                        f.style.width = '300px';
                        f.style.height = '65px';
                        f.style.minWidth = '300px';
                        f.style.visibility = 'visible';
                        f.style.opacity = '1';
                    }
                });
            }"""
        )
    except Exception:
        pass


async def click_turnstile_widget(page: Page) -> None:
    """尽量点到 Turnstile 复选框区域"""
    await expand_turnstile(page)
    # 1) 点 cf-turnstile 容器
    try:
        box = page.locator(".cf-turnstile, [data-sitekey]").first
        if await box.count() > 0:
            b = await box.bounding_box()
            if b:
                await page.mouse.click(b["x"] + min(28, b["width"] * 0.15), b["y"] + b["height"] / 2)
                return
    except Exception:
        pass
    # 2) 点 challenges iframe
    try:
        for frame in page.frames:
            if "challenges.cloudflare.com" in (frame.url or ""):
                el = frame.locator("body")
                fb = await el.bounding_box()
                if fb:
                    await page.mouse.click(fb["x"] + 30, fb["y"] + fb["height"] / 2)
                    return
    except Exception:
        pass
    # 3) 通用 iframe
    try:
        iframe = page.locator('iframe[src*="challenges.cloudflare.com"]').first
        if await iframe.count() > 0:
            b = await iframe.bounding_box()
            if b:
                await page.mouse.click(b["x"] + 30, b["y"] + b["height"] / 2)
    except Exception:
        pass


async def handle_turnstile(page: Page, max_attempts: int = 8) -> bool:
    print("🔍 处理 Cloudflare Turnstile...")
    await page.wait_for_timeout(1500)

    if await turnstile_solved(page):
        print("✅ Turnstile 已静默通过")
        return True

    for attempt in range(1, max_attempts + 1):
        if await turnstile_solved(page):
            print(f"✅ Turnstile 通过（第 {attempt - 1} 次后）")
            return True

        print(f"🖱️ 第 {attempt} 次尝试点击 Turnstile...")
        await click_turnstile_widget(page)

        for _ in range(20):
            await page.wait_for_timeout(500)
            if await turnstile_solved(page):
                print(f"✅ Turnstile 通过（第 {attempt} 次）")
                return True

        print(f"⚠️ 第 {attempt} 次未通过")

    print("❌ Turnstile 多次失败")
    return False


# ---------- 填写表单 ----------
async def fill_input(page: Page, selectors: list[str], value: str, label: str) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if await loc.count() == 0:
                continue
            if not await loc.is_visible(timeout=2000):
                continue
            await loc.click(timeout=3000)
            await loc.fill("")
            await loc.type(value, delay=30)
            # React 受控组件兜底
            await page.evaluate(
                """([selector, val]) => {
                    const el = document.querySelector(selector);
                    if (!el) return;
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value'
                    )?.set;
                    if (setter) setter.call(el, val);
                    else el.value = val;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                [sel, value],
            )
            print(f"✅ 已填 {label}: {sel}")
            return True
        except Exception:
            continue
    print(f"❌ 找不到 {label} 输入框")
    return False


# ---------- 登录 ----------
async def login(page: Page) -> bool:
    print(f"🌐 打开登录页: {BASE_URL}  (引擎: {ENGINE})")
    await page.goto(BASE_URL, wait_until="domcontentloaded", timeout=90000)
    await page.wait_for_timeout(4000)

    # 等表单
    for i in range(20):
        html = (await page.content()).lower()
        if "password" in html and ("email" in html or "username" in html):
            print(f"✅ 登录表单出现（{i + 1}s）")
            break
        await page.wait_for_timeout(1000)
    else:
        print("⚠️ 表单可能未完全加载，继续尝试...")

    ok_email = await fill_input(
        page,
        [
            'input[placeholder*="Email" i]',
            'input[placeholder*="Username" i]',
            'input[type="email"]',
            'input[name="email"]',
            'input[name="username"]',
            'input[type="text"]',
        ],
        EMAIL,
        "邮箱/用户名",
    )
    if not ok_email:
        await shot(page, "login_no_email.png")
        return False

    await page.wait_for_timeout(600)
    ok_pwd = await fill_input(
        page,
        ['input[type="password"]', 'input[name="password"]'],
        PASSWORD,
        "密码",
    )
    if not ok_pwd:
        await shot(page, "login_no_pwd.png")
        return False

    await page.wait_for_timeout(1500)

    # Turnstile
    has_ts = False
    for i in range(12):
        try:
            has_ts = await page.evaluate(
                "() => !!document.querySelector('input[name=\"cf-turnstile-response\"]')"
            )
        except Exception:
            has_ts = False
        if has_ts:
            print(f"✅ 检测到 Turnstile（{i + 1}s）")
            break
        await page.wait_for_timeout(1000)

    if has_ts:
        if not await handle_turnstile(page):
            p = await shot(page, "login_turnstile_fail.png")
            send_tg_photo(p, "Turnstile 失败")
            return False
    else:
        print("ℹ️ 未检测到 Turnstile 节点（可能静默通过）")

    await page.wait_for_timeout(800)

    # 点登录
    print("🖱️ 提交登录...")
    clicked = False
    for text in [
        "Complete the security check",
        "Sign in",
        "Log in",
        "Login",
        "登录",
    ]:
        try:
            btn = page.get_by_role("button", name=text)
            if await btn.count() > 0:
                await btn.first.click(timeout=5000)
                print(f"✅ 点击: {text}")
                clicked = True
                break
        except Exception:
            continue
    if not clicked:
        try:
            await page.locator('button[type="submit"]').first.click(timeout=5000)
            clicked = True
            print("✅ 点击 submit")
        except Exception:
            try:
                await page.locator('input[type="password"]').press("Enter")
                print("⌨️ 回车提交")
            except Exception:
                pass

    # 等待登录成功
    print("⏳ 等待登录跳转...")
    for _ in range(25):
        await page.wait_for_timeout(1000)
        url = page.url.lower()
        content = (await page.content()).lower()
        if any(k in content for k in ("logout", "sign out", "dashboard", "servers")):
            if "login" not in url or SERVER_ID in content:
                print(f"✅ 登录成功: {page.url}")
                return True
        if "/server" in url and "login" not in url:
            print(f"✅ 登录成功: {page.url}")
            return True

    print(f"❌ 登录失败 URL={page.url}")
    p = await shot(page, "login_failed.png")
    send_tg_photo(p, "登录失败")
    return False


# ---------- 开机 / 续期 ----------
async def check_and_power_on(page: Page) -> None:
    print(f"\n🖥️ 进入服务器页: {SERVER_URL}")
    await page.goto(SERVER_URL, wait_until="domcontentloaded", timeout=90000)
    await page.wait_for_timeout(5000)
    await shot(page, "server_page.png")

    content = (await page.content()).lower()
    offline_kw = ("offline", "stopped", "powered off", "关机", "离线")
    online_kw = ("online", "running", "active", "运行中")

    status_text = ""
    for sel in [
        '[class*="status"]',
        'span:has-text("Offline")',
        'span:has-text("Online")',
        'span:has-text("Stopped")',
        'span:has-text("Running")',
    ]:
        try:
            loc = page.locator(sel).first
            if await loc.count() and await loc.is_visible(timeout=1500):
                status_text = (await loc.inner_text()).strip()
                if status_text:
                    break
        except Exception:
            continue

    is_offline = False
    if status_text:
        low = status_text.lower()
        is_offline = any(k in low for k in offline_kw)
        print(f"状态文本: {status_text}")
    else:
        is_offline = any(k in content for k in offline_kw) and not any(k in content for k in online_kw)
        print(f"启发式 offline={is_offline}")

    if not is_offline:
        print("✅ 服务器看起来在线或状态未知，跳过开机")
        return

    print("⚡ 检测到离线，尝试开机...")
    for name in ["Start", "Power On", "开机", "Start Server", "Power on"]:
        try:
            btn = page.get_by_role("button", name=name)
            if await btn.count() == 0:
                btn = page.locator(f'button:has-text("{name}")')
            if await btn.count() > 0:
                await btn.first.click(timeout=5000)
                print(f"✅ 已点击开机: {name}")
                await page.wait_for_timeout(8000)
                await shot(page, "after_power_on.png")
                send_tg("⚡", "已尝试开机", name)
                return
        except Exception:
            continue

    print("⚠️ 未找到开机按钮，请用 F12 确认选择器后改脚本")
    p = await shot(page, "no_power_btn.png")
    send_tg("⚠️", "离线但未找到开机按钮", "")
    send_tg_photo(p, "未找到开机按钮")


async def do_renew(page: Page) -> None:
    print("\n🔄 尝试续期...")
    if SERVER_ID not in page.url:
        await page.goto(SERVER_URL, wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(4000)

    await shot(page, "before_renew.png")

    renew_clicked = False
    for name in ["Renew", "续期", "Extend", "Renew now", "续费"]:
        try:
            btn = page.get_by_role("button", name=name)
            if await btn.count() == 0:
                btn = page.locator(f'button:has-text("{name}"), a:has-text("{name}")')
            if await btn.count() > 0:
                await btn.first.scroll_into_view_if_needed()
                await page.wait_for_timeout(400)
                await btn.first.click(timeout=5000)
                print(f"✅ 点击续期: {name}")
                renew_clicked = True
                break
        except Exception:
            continue

    if not renew_clicked:
        print("⚠️ 未找到续期按钮（可能未到期或 DOM 变化）")
        p = await shot(page, "no_renew_btn.png")
        send_tg("ℹ️", "未找到续期按钮", "可能未到续期时间")
        send_tg_photo(p, "未找到续期按钮")
        return

    await page.wait_for_timeout(2500)

    # 弹窗内可能再出一次 Turnstile
    try:
        if await page.evaluate(
            "() => !!document.querySelector('input[name=\"cf-turnstile-response\"]')"
        ):
            if not await turnstile_solved(page):
                print("🔐 弹窗内再次处理 Turnstile...")
                await handle_turnstile(page)
    except Exception:
        pass

    for name in ["Confirm", "OK", "Yes", "Renew", "确认", "确定"]:
        try:
            btn = page.get_by_role("button", name=name)
            if await btn.count() == 0:
                btn = page.locator(f'.modal button:has-text("{name}"), button:has-text("{name}")')
            if await btn.count() > 0 and await btn.first.is_visible(timeout=1500):
                await btn.first.click(timeout=5000)
                print(f"✅ 点击确认: {name}")
                break
        except Exception:
            continue

    await page.wait_for_timeout(6000)
    p = await shot(page, "after_renew.png")
    send_tg("✅", "续期操作已执行", f"服务器 {SERVER_ID}")
    send_tg_photo(p, "续期后截图")


# ---------- 主流程 ----------
async def main() -> None:
    print("#" * 32)
    print("  Host-Ship Auto Renew")
    print(f"  engine={ENGINE}")
    print("#" * 32)

    if not EMAIL or not PASSWORD:
        print("❌ 请设置环境变量 EMAIL / PASSWORD")
        send_tg("❌", "缺少账号配置", "")
        raise SystemExit(1)

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    proxy = None
    if IS_PROXY and PROXY_SERVER:
        proxy = {"server": PROXY_SERVER}
        print(f"🔗 代理: {PROXY_SERVER}")
    else:
        print("🌐 直连（过 CF 失败时建议配住宅代理）")

    async with async_playwright() as p:
        # 持久化上下文 + 有头模式（过 Turnstile 关键）
        context: BrowserContext = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            no_viewport=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
            proxy=proxy,
            locale="en-US",
            ignore_https_errors=True,
        )
        page = context.pages[0] if context.pages else await context.new_page()

        try:
            try:
                await page.goto("https://api.ip.sb/ip", timeout=20000)
                ip = (await page.inner_text("body")).strip()
                print(f"📍 出口 IP: {ip}")
            except Exception:
                pass

            if not await login(page):
                print("\n❌ 登录失败，终止")
                send_tg("❌", "登录失败", "")
                raise SystemExit(1)

            await check_and_power_on(page)
            await do_renew(page)
            print("\n✅ 流程结束")
        finally:
            await context.close()


if __name__ == "__main__":
    asyncio.run(main())
