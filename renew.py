#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Host-Ship 自动登录与保活脚本 (GitHub Actions / Xvfb 有头模式)
修复内容：
1. 兼容 Username or Email / Password 输入框，支持回退到第一个可见文本输入框
2. Turnstile 点击后校验 cf-turnstile-response 令牌，失败自动刷新重试
3. 支持 Deflare 本地绕过 + Peak API 外部解算兜底
4. 支持 HOSTSHIP_PROXY / NODE_LINK 标准代理 (http/https/socks5)
"""

import os
import sys
import re
import json
import asyncio
import traceback
from datetime import datetime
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
TARGET_URL = os.environ.get(
    "HOSTSHIP_SERVER_URL",
    "https://panel.host-ship.com/server/749b2d00"
).strip()
SCREENSHOT_DIR = "./screenshots"

EMAIL = (os.environ.get("HOSTSHIP_EMAIL") or "").strip()
PASSWORD = (os.environ.get("HOSTSHIP_PASSWORD") or "").strip()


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


# ==================== Turnstile ====================

async def get_turnstile_token(page):
    try:
        val = await page.evaluate("""() => {
            const el = document.querySelector('[name="cf-turnstile-response"]');
            return el ? el.value : null;
        }""")
        return (val or "").strip()
    except Exception:
        return ""


async def page_has_turnstile_failed(page):
    try:
        body = await page.inner_text("body")
        b = body.lower()
        return ("verification failed" in b) or ("troubleshoot" in b)
    except Exception:
        return False


async def bypass_with_deflare(page):
    if not HAS_DEFLARE:
        return False
    try:
        present = await Solver.is_challenge_present(page, backend="patchright")
        if not present:
            return True
        print("[*] 检测到 Turnstile 挑战，调用 Deflare 本地绕过...")
        success = await Solver.expectAndBypass(
            page,
            backend="patchright",
            wait_seconds=5,
            max_attempts=8,
        )
        if success:
            print("[✓] Deflare 点击完成")
            return True
    except Exception as e:
        print(f"[!] Deflare 异常: {e}")
    return False


async def bypass_with_peak(page):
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
        print("[!] 未找到 sitekey，无法调用 Peak")
        return False

    try:
        print(f"[*] 调用 Peak 外部解算，sitekey={sitekey} ...")
        token = await asyncio.to_thread(
            solve_turnstile_sync,
            page,
            api_key=peak_key,
            sitekey=sitekey,
            proxy=os.environ.get("HOSTSHIP_PROXY") or os.environ.get("NODE_LINK"),
            timeout=120.0,
        )
        if token:
            print("[✓] Peak Token 注入成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] Peak 解算异常: {e}")
    return False


async def ensure_turnstile_passed(page, max_retries=3):
    """
    组合处理 Turnstile：
    1. 先尝试 Deflare 点击
    2. 校验 cf-turnstile-response 令牌是否有效
    3. 若页面显示 Verification failed 或令牌为空，刷新页面重试
    4. 若配置了 PEAK_API_KEY，调用外部解算
    """
    for attempt in range(1, max_retries + 1):
        print(f"[*] Turnstile 处理第 {attempt}/{max_retries} 次...")

        # 已有有效令牌直接通过
        token = await get_turnstile_token(page)
        if len(token) > 20:
            print(f"[✓] 检测到有效 Turnstile 令牌（长度 {len(token)}）")
            return True

        await bypass_with_deflare(page)
        await page.wait_for_timeout(4000)

        token = await get_turnstile_token(page)
        failed = await page_has_turnstile_failed(page)

        if len(token) > 20 and not failed:
            print(f"[✓] Turnstile 令牌有效（长度 {len(token)}）")
            return True

        if failed:
            print("[!] 页面显示 Verification failed，尝试刷新重试...")
        elif not token:
            print("[!] Turnstile 令牌为空，尝试 Peak 或刷新重试...")

        # Peak 外部兜底
        if await bypass_with_peak(page):
            await page.wait_for_timeout(3000)
            token = await get_turnstile_token(page)
            if len(token) > 20:
                print("[✓] Peak 注入后令牌有效")
                return True

        if attempt < max_retries:
            print("[*] 刷新登录页并重试 Turnstile...")
            try:
                await page.reload(wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass
            await page.wait_for_timeout(5000)

    print("[!] Turnstile 多次重试后仍未获得有效令牌")
    return False


# ==================== 查找输入框 ====================

async def find_login_inputs(page):
    """兼容 Username or Email / Password，并在必要时回退到第一个可见文本输入框"""
    try:
        await page.wait_for_selector("input", timeout=15000)
    except Exception:
        pass

    password_loc = page.locator(
        "input[placeholder*='Password' i], input[name='password' i], input[type='password']"
    ).first

    email_loc = page.locator(
        "input[placeholder*='Username' i], "
        "input[placeholder*='Email' i], "
        "input[name='username' i], input[name='user' i], input[name='email' i], "
        "input[id*='email' i], input[id*='user' i], input[type='email']"
    ).first

    # 回退：找第一个可见的非密码文本输入框
    if await email_loc.count() == 0:
        all_inputs = page.locator("input:visible")
        cnt = await all_inputs.count()
        for i in range(cnt):
            inp = all_inputs.nth(i)
            typ = ((await inp.get_attribute("type")) or "text").lower()
            if typ in ("text", "email", ""):
                email_loc = inp
                break

    return email_loc, password_loc


# ==================== 登录逻辑 ====================

async def login(page):
    print(f"[*] 打开登录页: {LOGIN_URL}")
    await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(5000)

    # 先等待输入框可见
    email_input, pwd_input = await find_login_inputs(page)
    if await email_input.count() == 0:
        print("[✗] 仍未找到用户名/邮箱输入框")
        await page.screenshot(path=f"{SCREENSHOT_DIR}/no_email_input.png", full_page=True)
        return False
    if await pwd_input.count() == 0:
        print("[✗] 仍未找到密码输入框")
        await page.screenshot(path=f"{SCREENSHOT_DIR}/no_password_input.png", full_page=True)
        return False

    print("[*] 填写用户名/邮箱与密码...")
    await email_input.fill(EMAIL)
    await page.wait_for_timeout(400)
    await pwd_input.fill(PASSWORD)
    await page.wait_for_timeout(400)

    # 填写后再处理 Turnstile，避免页面刷新清空输入
    ts_ok = await ensure_turnstile_passed(page, max_retries=3)
    if not ts_ok:
        await page.screenshot(path=f"{SCREENSHOT_DIR}/turnstile_failed.png", full_page=True)
        print("[!] Turnstile 未通过，仍尝试提交一次...")

    # 若刷新过，输入框可能被清空，重新填写一次
    email_input, pwd_input = await find_login_inputs(page)
    if await email_input.count() > 0:
        try:
            cur_email = await email_input.input_value()
            if not cur_email:
                await email_input.fill(EMAIL)
        except Exception:
            await email_input.fill(EMAIL)
    if await pwd_input.count() > 0:
        try:
            cur_pwd = await pwd_input.input_value()
            if not cur_pwd:
                await pwd_input.fill(PASSWORD)
        except Exception:
            await pwd_input.fill(PASSWORD)

    await page.wait_for_timeout(1000)

    # 提交登录
    submit = page.locator(
        "button[type='submit'], "
        "button:has-text('Sign in' i), button:has-text('Login' i), "
        "input[type='submit']"
    ).first

    if await submit.count() > 0 and await submit.is_visible():
        print("[*] 点击登录按钮...")
        await submit.click(force=True)
    else:
        print("[*] 未找到登录按钮，尝试按 Enter 提交...")
        await pwd_input.press("Enter")

    # 等待登录跳转
    for _ in range(15):
        await page.wait_for_timeout(1500)
        url = (page.url or "").lower()
        if "/auth/login" not in url and "/login" not in url:
            print(f"[✓] 已离开登录页，当前 URL: {page.url}")
            return True

    # 仍在登录页，检查是否出现错误或 Turnstile 失败
    await page.wait_for_timeout(2000)
    failed = await page_has_turnstile_failed(page)
    body = ""
    try:
        body = (await page.inner_text("body")).lower()
    except Exception:
        pass

    if failed:
        print("[✗] 登录失败：Cloudflare Turnstile 验证未通过")
    elif any(k in body for k in ["invalid", "incorrect", "wrong password", "错误", "失败"]):
        print("[✗] 登录失败：邮箱或密码错误")
    else:
        print(f"[✗] 登录后仍停留在登录页: {page.url}")

    await page.screenshot(path=f"{SCREENSHOT_DIR}/login_failed.png", full_page=True)
    return False


# ==================== 保活逻辑 ====================

async def click_keep_alive(page):
    action_pat = re.compile(
        r"keep\s*online|renew|extend|prolong|check[\s-]*in|claim|"
        r"保活|保持在线|续期|延长|延長|续订|签到|恢复",
        re.I,
    )
    exclude_pat = re.compile(
        r"delete|remove|stop|shutdown|terminate|kill|restart|reboot|logout|sign\s*out|"
        r"删除|停止|关机|重启|退出",
        re.I,
    )

    candidates = page.locator("button, a, [role='button'], input[type='submit']")
    count = await candidates.count()
    print(f"[*] 页面共发现 {count} 个可点击元素")

    clicked = []
    for i in range(count):
        btn = candidates.nth(i)
        try:
            if not await btn.is_visible():
                continue
            txt = ((await btn.inner_text()) or "").strip()
            if not txt:
                continue
            if action_pat.search(txt) and not exclude_pat.search(txt):
                print(f"    👆 发现可操作按钮: [{txt}]，点击...")
                await btn.scroll_into_view_if_needed()
                await page.wait_for_timeout(500)
                await btn.click(force=True)
                await page.wait_for_timeout(4000)
                clicked.append(txt)

                # 点击后可能再次触发 Turnstile
                await ensure_turnstile_passed(page, max_retries=2)

                # 二次确认弹窗
                confirm = page.locator(
                    "[role='dialog'] button:has-text('Confirm' i), "
                    "[role='dialog'] button:has-text('Continue' i), "
                    "[role='dialog'] button:has-text('Yes' i), "
                    "[role='dialog'] button:has-text('OK' i), "
                    "[role='dialog'] button:has-text('确认'), "
                    "[role='dialog'] button:has-text('确定')"
                )
                if await confirm.count() > 0 and await confirm.first.is_visible():
                    print("    [*] 检测到确认弹窗，点击确认...")
                    await confirm.first.click(force=True)
                    await page.wait_for_timeout(3000)
                    await ensure_turnstile_passed(page, max_retries=2)

                await page.wait_for_timeout(2000)
        except Exception as e:
            print(f"    [!] 元素 {i} 处理异常: {e}")

    # 若没有找到保活/续期按钮，但服务器处于停止状态，尝试启动
    if not clicked:
        try:
            start_btn = page.locator(
                "button:has-text('Start' i), button:has-text('启动' i)"
            ).first
            if await start_btn.count() > 0 and await start_btn.is_visible():
                print("    👆 未发现续期按钮，但服务器可启动，点击 Start...")
                await start_btn.click(force=True)
                await page.wait_for_timeout(4000)
                clicked.append("Start")
        except Exception:
            pass

    return clicked


# ==================== 主流程 ====================

async def main_async():
    if not EMAIL or not PASSWORD:
        print("[✗] 未设置 HOSTSHIP_EMAIL 或 HOSTSHIP_PASSWORD")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    print(f"[*] 引擎: {DRIVER_NAME}")
    print(f"[*] 目标 URL: {TARGET_URL}")

    proxy_server = (os.environ.get("HOSTSHIP_PROXY") or os.environ.get("NODE_LINK") or "").strip()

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
            if proxy_server.startswith(("http://", "https://", "socks5://")):
                print(f"[i] 使用代理: {proxy_server}")
                launch_args["proxy"] = {"server": proxy_server}
            elif proxy_server:
                print(f"[!] 代理格式不被 Playwright 直接支持（仅支持 http/https/socks5）: {proxy_server[:30]}...")

            browser = await p.chromium.launch(**launch_args)
            context = await browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="en-US",
                timezone_id="Asia/Shanghai",
            )
            page = await context.new_page()

            # 1. 登录
            login_ok = await login(page)
            if not login_ok:
                msg = (
                    f"❌ <b>Host-Ship 登录失败</b> ({now_str()})\n\n"
                    "请查看 Artifact 中的 login_failed.png / turnstile_failed.png。\n"
                    "若为 Turnstile 失败，建议配置 HOSTSHIP_PROXY 住宅代理或 PEAK_API_KEY。"
                )
                print(msg)
                send_tg_message(msg)
                sys.exit(1)

            await page.screenshot(path=f"{SCREENSHOT_DIR}/login_success.png", full_page=True)

            # 2. 进入服务器页
            print(f"[*] 进入服务器页面: {TARGET_URL}")
            try:
                await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                print(f"[!] 导航异常: {e}")

            await page.wait_for_timeout(6000)
            await ensure_turnstile_passed(page, max_retries=2)
            await page.screenshot(path=f"{SCREENSHOT_DIR}/before.png", full_page=True)

            # 3. 保活点击
            clicked = await click_keep_alive(page)

            await page.wait_for_timeout(5000)
            after_pic = f"{SCREENSHOT_DIR}/after.png"
            await page.screenshot(path=after_pic, full_page=True)

            if clicked:
                status = f"✅ 保活/续期已执行: {', '.join(clicked)}"
            else:
                status = "⚠️ 未找到保活/续期按钮，请查看 after.png 确认页面状态"

            title = f"Host-Ship 保活报告 ({now_str()})"
            content = f"<b>{title}</b>\n\n{status}"
            print("\n" + title)
            print(status)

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


if __name__ == "__main__":
    try:
        asyncio.run(main_async())
    except Exception as e:
        print(f"[✗] 启动失败: {e}")
        traceback.print_exc()
        sys.exit(1)
