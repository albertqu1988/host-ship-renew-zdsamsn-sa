#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Host-Ship 自动保活脚本 (GitHub Actions 云端登录版)
- 使用 Patchright + Xvfb 有头模式模拟真实浏览器
- 使用 Deflare 自动绕过 Turnstile/reCAPTCHA 挑战
- 邮箱密码自动登录，查找并点击 Keep online / Renew / Start 按钮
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

BASE_URL = "https://panel.host-ship.com"
LOGIN_URL = f"{BASE_URL}/auth/login"
TARGET_URL = os.environ.get(
    "HOSTSHIP_SERVER_URL",
    "https://panel.host-ship.com/server/749b2d00"
).strip()
SCREENSHOT_DIR = "./screenshots"

EMAIL = os.environ.get("HOSTSHIP_EMAIL", "").strip()
PASSWORD = os.environ.get("HOSTSHIP_PASSWORD", "").strip()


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


# ==================== Turnstile / reCAPTCHA 绕过 ====================

async def bypass_challenge(page):
    """使用 Deflare 检测并绕过验证挑战"""
    if not HAS_DEFLARE:
        print("[!] Deflare 未安装，无法自动绕过验证")
        return False

    try:
        present = await Solver.is_challenge_present(page, backend="patchright")
        if not present:
            return True  # 没有挑战，直接通过

        print("[*] 检测到验证挑战，调用 Deflare 本地绕过...")
        success = await Solver.expectAndBypass(
            page,
            backend="patchright",
            wait_seconds=5,
            max_attempts=10,
        )
        if success:
            print("[✓] Deflare 本地绕过成功")
            await page.wait_for_timeout(3000)
            return True
        print("[!] Deflare 绕过失败")
    except Exception as e:
        print(f"[!] Deflare 异常: {e}")
    return False


# ==================== 登录逻辑 ====================

async def login(page):
    """使用邮箱密码登录 Host-Ship"""
    print(f"[*] 打开登录页: {LOGIN_URL}")
    await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(5000)

    # 尝试绕过登录页可能出现的挑战
    await bypass_challenge(page)

    # --- 填写邮箱/用户名 ---
    # Pterodactyl 登录表单通常包含 user 和 password 字段
    email_selector = (
        "input[name='user'], input[name='email'], "
        "input[type='email'], input[id*='email'], input[placeholder*='email']"
    )
    email_input = page.locator(email_selector).first
    if await email_input.count() == 0:
        print("[✗] 未找到邮箱/用户名输入框")
        return False
    await email_input.fill(EMAIL)
    await page.wait_for_timeout(500)

    # --- 填写密码 ---
    pwd_input = page.locator("input[name='password'], input[type='password']").first
    if await pwd_input.count() == 0:
        print("[✗] 未找到密码输入框")
        return False
    await pwd_input.fill(PASSWORD)
    await page.wait_for_timeout(500)

    # --- 提交登录 ---
    submit_btn = page.locator(
        "button[type='submit'], input[type='submit'], "
        "button:has-text('Login'), button:has-text('Sign in'), button:has-text('登录')"
    ).first
    if await submit_btn.count() > 0:
        await submit_btn.click(force=True)
    else:
        # 回退：直接按回车
        await pwd_input.press("Enter")

    await page.wait_for_timeout(8000)

    # 登录后可能再次出现挑战
    await bypass_challenge(page)

    # --- 检查是否登录成功 ---
    current_url = page.url.lower()
    if any(k in current_url for k in ["/auth/login", "/login"]):
        # 仍在登录页，可能密码错误或验证未通过
        print(f"[!] 登录后仍在登录页: {page.url}")
        # 检查页面是否有错误提示
        try:
            body = await page.inner_text("body")
            if any(k in body.lower() for k in ["invalid", "incorrect", "错误", "失败"]):
                print("[✗] 页面提示凭据错误")
                return False
        except Exception:
            pass
        return False

    print(f"[✓] 登录成功，当前页: {page.url}")
    return True


# ==================== 保活操作 ====================

async def click_keep_alive(page):
    """查找并点击保活按钮"""
    # 保活按钮的可能文案：Keep online, Renew, Extend, Start, 保活, 续期
    patterns = [
        re.compile(r"keep\s*online", re.I),
        re.compile(r"renew", re.I),
        re.compile(r"extend", re.I),
        re.compile(r"保活|续期|延长|延長|续订", re.I),
    ]
    exclude = re.compile(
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
            if any(p.search(txt) for p in patterns) and not exclude.search(txt):
                print(f"    👆 发现保活按钮: [{txt}]，点击...")
                await btn.scroll_into_view_if_needed()
                await page.wait_for_timeout(500)
                await btn.click(force=True)
                await page.wait_for_timeout(4000)
                clicked.append(txt)

                # 处理点击后可能出现的挑战或确认弹窗
                await bypass_challenge(page)

                confirm = page.locator(
                    "[role='dialog'] button:has-text('Confirm'), "
                    "[role='dialog'] button:has-text('Continue'), "
                    "[role='dialog'] button:has-text('Yes'), "
                    "[role='dialog'] button:has-text('OK'), "
                    "[role='dialog'] button:has-text('确认'), "
                    "[role='dialog'] button:has-text('确定')"
                )
                if await confirm.count() > 0 and await confirm.first.is_visible():
                    print("    [*] 检测到确认弹窗，点击确认...")
                    await confirm.first.click(force=True)
                    await page.wait_for_timeout(3000)
                    await bypass_challenge(page)

                await page.wait_for_timeout(2000)
        except Exception as e:
            print(f"    [!] 元素 {i} 处理异常: {e}")

    return clicked


# ==================== 主流程 ====================

async def main_async():
    if not EMAIL or not PASSWORD:
        print("[✗] 未设置 HOSTSHIP_EMAIL 或 HOSTSHIP_PASSWORD 环境变量")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    print(f"[*] 引擎: {DRIVER_NAME}")
    print(f"[*] 目标 URL: {TARGET_URL}")

    async with async_playwright() as p:
        browser = None
        try:
            # 在 Xvfb 环境下使用有头模式（headless=False），这是绕过 Turnstile 的关键
            use_headless = False
            print(f"[*] 启动浏览器 (headless={use_headless})...")

            browser = await p.chromium.launch(
                headless=use_headless,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            context = await browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="en-US",
            )
            page = await context.new_page()

            # 1. 登录
            login_ok = await login(page)
            if not login_ok:
                await page.screenshot(path=f"{SCREENSHOT_DIR}/login_failed.png", full_page=True)
                msg = (
                    f"❌ <b>Host-Ship 登录失败</b> ({now_str()})\n\n"
                    "请检查邮箱/密码是否正确，或查看 login_failed.png 截图。"
                )
                print(msg)
                send_tg_message(msg)
                sys.exit(1)

            await page.screenshot(path=f"{SCREENSHOT_DIR}/login_success.png", full_page=True)

            # 2. 导航到目标服务器页面
            print(f"[*] 导航到服务器页面: {TARGET_URL}")
            try:
                await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                print(f"[!] 导航异常: {e}")

            await page.wait_for_timeout(6000)
            await bypass_challenge(page)
            await page.screenshot(path=f"{SCREENSHOT_DIR}/before.png", full_page=True)

            # 3. 执行保活点击
            clicked = await click_keep_alive(page)

            await page.wait_for_timeout(5000)
            after_pic = f"{SCREENSHOT_DIR}/after.png"
            await page.screenshot(path=after_pic, full_page=True)

            if clicked:
                status = f"✅ 保活操作已执行: {', '.join(clicked)}"
            else:
                status = "⚠️ 未找到保活按钮，请查看 after.png 确认页面状态"

            title = f"Host-Ship 保活报告 ({now_str()})"
            content = f"<b>{title}</b>\n\n{status}"
            print(f"\n{title}\n{status}")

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
