#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Host-Ship 自动续期 / 开机
过盾方式对齐 zdsa01/katabump-renew：SeleniumBase UC + uc_gui_click_captcha
"""

from __future__ import annotations

import os
import time
import subprocess

import requests
from seleniumbase import SB

# ---------- 配置 ----------
EMAIL = os.environ.get("EMAIL", "").strip()
PASSWORD = os.environ.get("PASSWORD", "").strip()
SERVER_ID = os.environ.get("SERVER_ID", "749b2d00").strip()
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()

BASE_URL = "https://panel.host-ship.com"
SERVER_URL = f"{BASE_URL}/server/{SERVER_ID}"

IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
PROXY_SERVER = os.environ.get("PROXY_SERVER", "http://127.0.0.1:1081").strip()

# ---------- JS（与 katabump 一致） ----------
_EXPAND_JS = """
(function() {
    var ts = document.querySelector('input[name="cf-turnstile-response"]');
    if (!ts) return 'no-turnstile';
    var el = ts;
    for (var i = 0; i < 20; i++) {
        el = el.parentElement;
        if (!el) break;
        var s = window.getComputedStyle(el);
        if (s.overflow === 'hidden' || s.overflowX === 'hidden' || s.overflowY === 'hidden')
            el.style.overflow = 'visible';
        el.style.minWidth = 'max-content';
    }
    document.querySelectorAll('iframe').forEach(function(f){
        if (f.src && f.src.includes('challenges.cloudflare.com')) {
            f.style.width = '300px'; f.style.height = '65px';
            f.style.minWidth = '300px';
            f.style.visibility = 'visible'; f.style.opacity = '1';
        }
    });
    return 'done';
})()
"""

_EXISTS_JS = """
(function(){
    return document.querySelector('input[name="cf-turnstile-response"]') !== null;
})()
"""

_SOLVED_JS = """
(function(){
    var i = document.querySelector('input[name="cf-turnstile-response"]');
    return !!(i && i.value && i.value.length > 20);
})()
"""


# ---------- TG ----------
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
        print("📩 TG 成功" if r.status_code == 200 else f"⚠️ TG 失败: {r.text[:200]}")
    except Exception as e:
        print(f"⚠️ TG 异常: {e}")


def js_fill(sb, selector: str, text: str) -> None:
    safe = text.replace("\\", "\\\\").replace('"', '\\"')
    sb.execute_script(
        f"""
    (function(){{
        var el = document.querySelector('{selector}');
        if (!el) return;
        var setter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, 'value'
        ).set;
        if (setter) setter.call(el, "{safe}");
        else el.value = "{safe}";
        el.dispatchEvent(new Event('input', {{ bubbles: true }}));
        el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }})()
    """
    )


def handle_turnstile(sb) -> bool:
    """完全对齐 katabump-renew：展开 + uc_gui_click_captcha"""
    print("🔍 处理 Cloudflare Turnstile...")
    time.sleep(2)

    if sb.execute_script(_SOLVED_JS):
        print("✅ 已静默通过")
        return True

    for _ in range(3):
        try:
            sb.execute_script(_EXPAND_JS)
        except Exception:
            pass
        time.sleep(0.5)

    for attempt in range(8):
        if sb.execute_script(_SOLVED_JS):
            print(f"✅ Turnstile 通过（第 {attempt} 次后）")
            return True

        print(f"🖱️ 第 {attempt + 1} 次 uc_gui_click_captcha...")
        try:
            sb.uc_gui_click_captcha()
        except Exception as e:
            print(f"⚠️ uc_gui_click_captcha 异常: {e}")
            # 兜底：用 xdotool 点 iframe 左侧复选框
            try:
                rect = sb.execute_script(
                    """
                (function(){
                    var f = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
                    if (!f) {
                        var w = document.querySelector('.cf-turnstile, [data-sitekey]');
                        if (!w) return null;
                        var r = w.getBoundingClientRect();
                        return {x: r.x + 28, y: r.y + r.height/2, w: r.width, h: r.height};
                    }
                    var r = f.getBoundingClientRect();
                    return {x: r.x + 28, y: r.y + r.height/2, w: r.width, h: r.height};
                })()
                """
                )
                if rect:
                    # 屏幕坐标 = 视口 + 窗口偏移粗略估计（xvfb 下 window 通常在 0,0）
                    x, y = int(rect["x"]) + 28, int(rect["y"]) + int(rect["h"] / 2)
                    print(f"  兜底 xdotool 点击约 ({x},{y})")
                    subprocess.run(
                        ["xdotool", "mousemove", "--sync", str(x), str(y)],
                        timeout=3,
                        stderr=subprocess.DEVNULL,
                    )
                    time.sleep(0.2)
                    subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
            except Exception as e2:
                print(f"  兜底点击失败: {e2}")

        for _ in range(16):
            time.sleep(0.5)
            if sb.execute_script(_SOLVED_JS):
                print(f"✅ Turnstile 通过（第 {attempt + 1} 次）")
                return True

        print(f"⚠️ 第 {attempt + 1} 次未通过")

    print("❌ Turnstile 多次失败")
    return False


def login(sb) -> bool:
    print(f"🌐 打开登录页: {BASE_URL}")
    # UC 模式打开，带重连
    sb.uc_open_with_reconnect(BASE_URL, reconnect_time=6)
    time.sleep(5)

    # 等表单（你的截图：Welcome Back + Email/Password）
    print("⏳ 等待登录表单...")
    form_ok = False
    for i in range(25):
        src = (sb.get_page_source() or "").lower()
        if "password" in src and ("email" in src or "username" in src or "welcome"):
            form_ok = True
            print(f"✅ 表单出现（{i + 1}s）")
            break
        time.sleep(1)
    if not form_ok:
        print("⚠️ 表单可能未完全加载，继续尝试...")

    # 邮箱
    email_selectors = [
        'input[placeholder*="Email" i]',
        'input[type="email"]',
        'input[name="email"]',
        'input[type="text"]',
    ]
    filled = False
    for sel in email_selectors:
        try:
            if sb.is_element_visible(sel, timeout=2):
                js_fill(sb, sel, EMAIL)
                print(f"✅ 已填邮箱: {sel}")
                filled = True
                break
        except Exception:
            continue
    if not filled:
        print("❌ 找不到邮箱框")
        sb.save_screenshot("login_no_email.png")
        return False

    time.sleep(0.8)

    # 密码
    try:
        js_fill(sb, 'input[type="password"]', PASSWORD)
        print("✅ 已填密码")
    except Exception:
        print("❌ 找不到密码框")
        sb.save_screenshot("login_no_pwd.png")
        return False

    time.sleep(2)

    # 等 Turnstile
    print("⏳ 等待 Turnstile...")
    ts_found = False
    for i in range(12):
        try:
            if sb.execute_script(_EXISTS_JS):
                ts_found = True
                print(f"✅ 检测到 Turnstile（{i + 1}s）")
                break
        except Exception:
            pass
        # 页面上有 "Verify you are human" 也算
        try:
            if "verify you are human" in (sb.get_page_source() or "").lower():
                ts_found = True
                print(f"✅ 页面出现 Verify you are human（{i + 1}s）")
                break
        except Exception:
            pass
        time.sleep(1)

    if ts_found:
        if not handle_turnstile(sb):
            sb.save_screenshot("login_turnstile_fail.png")
            return False
    else:
        print("ℹ️ 未检测到 Turnstile 节点")

    time.sleep(1)

    # 提交：优先点 "Complete the security check"
    print("🖱️ 提交登录...")
    clicked = False
    for text in [
        "Complete the security check",
        "Sign in",
        "Log in",
        "Login",
    ]:
        try:
            if sb.is_element_visible(f'button:contains("{text}")', timeout=2):
                sb.click(f'button:contains("{text}")')
                print(f"✅ 点击按钮: {text}")
                clicked = True
                break
        except Exception:
            continue
    if not clicked:
        try:
            sb.press_keys('input[type="password"]', "\n")
            print("⌨️ 回车提交")
        except Exception:
            pass

    print("⏳ 等待登录成功...")
    for _ in range(20):
        time.sleep(1)
        url = (sb.get_current_url() or "").lower()
        src = (sb.get_page_source() or "").lower()
        if any(k in src for k in ("logout", "sign out", "dashboard", "servers")):
            if "login" not in url or SERVER_ID in src:
                print(f"✅ 登录成功: {sb.get_current_url()}")
                return True
        if "/server" in url and "login" not in url:
            print(f"✅ 登录成功: {sb.get_current_url()}")
            return True

    print(f"❌ 登录失败: {sb.get_current_url()}")
    sb.save_screenshot("login_failed.png")
    return False


def check_and_power_on(sb) -> None:
    print(f"\n🖥️ 进入服务器: {SERVER_URL}")
    sb.open(SERVER_URL)
    time.sleep(5)
    sb.save_screenshot("server_page.png")

    src = (sb.get_page_source() or "").lower()
    offline = any(k in src for k in ("offline", "stopped", "powered off", "关机", "离线"))
    online = any(k in src for k in ("online", "running", "active", "运行中"))
    print(f"启发式 offline={offline} online={online}")

    if online and not offline:
        print("✅ 看起来在线，跳过开机")
        return
    if not offline:
        print("ℹ️ 状态不明确，尝试找开机按钮...")

    for name in ["Start", "Power On", "开机", "Start Server"]:
        try:
            if sb.is_element_visible(f'button:contains("{name}")', timeout=2):
                sb.click(f'button:contains("{name}")')
                print(f"✅ 已点击开机: {name}")
                time.sleep(8)
                sb.save_screenshot("after_power_on.png")
                send_tg("⚡", "已尝试开机", name)
                return
        except Exception:
            continue

    print("⚠️ 未找到开机按钮（需按真实 DOM 改选择器）")
    sb.save_screenshot("no_power_btn.png")


def do_renew(sb) -> None:
    print("\n🔄 尝试续期...")
    if SERVER_ID not in (sb.get_current_url() or ""):
        sb.open(SERVER_URL)
        time.sleep(4)
    sb.save_screenshot("before_renew.png")

    clicked = False
    for name in ["Renew", "续期", "Extend", "Renew now"]:
        try:
            if sb.is_element_visible(f'button:contains("{name}")', timeout=2) or sb.is_element_visible(
                f'a:contains("{name}")', timeout=1
            ):
                try:
                    sb.click(f'button:contains("{name}")')
                except Exception:
                    sb.click(f'a:contains("{name}")')
                print(f"✅ 点击续期: {name}")
                clicked = True
                break
        except Exception:
            continue

    if not clicked:
        print("⚠️ 未找到续期按钮（可能未到期）")
        sb.save_screenshot("no_renew_btn.png")
        send_tg("ℹ️", "未找到续期按钮", "可能未到续期时间")
        return

    time.sleep(2)
    # 弹窗可能再出 Turnstile
    try:
        if sb.execute_script(_EXISTS_JS) and not sb.execute_script(_SOLVED_JS):
            print("🔐 弹窗内再次处理 Turnstile...")
            handle_turnstile(sb)
    except Exception:
        pass

    for name in ["Confirm", "OK", "Yes", "Renew", "确认", "确定"]:
        try:
            if sb.is_element_visible(f'button:contains("{name}")', timeout=2):
                sb.click(f'button:contains("{name}")')
                print(f"✅ 确认: {name}")
                break
        except Exception:
            continue

    time.sleep(6)
    sb.save_screenshot("after_renew.png")
    send_tg("✅", "续期操作已执行", f"服务器 {SERVER_ID}")


def main() -> None:
    print("#" * 36)
    print("  Host-Ship Auto Renew (SeleniumBase UC)")
    print("#" * 36)

    if not EMAIL or not PASSWORD:
        print("❌ 请设置 EMAIL / PASSWORD")
        raise SystemExit(1)

    proxy = PROXY_SERVER if IS_PROXY and PROXY_SERVER else None
    if proxy:
        print(f"🔗 代理: {proxy}")
    else:
        print("🌐 直连（过盾失败时强烈建议住宅代理）")

    # UC 模式：有头 + 反检测；GitHub 上必须 xvfb-run
    with SB(
        uc=True,
        test=True,
        headed=True,
        headless=False,
        proxy=proxy,
        locale_code="en",
    ) as sb:
        try:
            try:
                sb.open("https://api.ip.sb/ip")
                time.sleep(2)
                print(f"📍 出口 IP: {(sb.get_page_source() or '')[:80].strip()}")
            except Exception:
                pass

            if not login(sb):
                print("\n❌ 登录失败")
                send_tg("❌", "登录失败", "")
                raise SystemExit(1)

            check_and_power_on(sb)
            do_renew(sb)
            print("\n✅ 流程结束")
        except SystemExit:
            raise
        except Exception as e:
            print(f"\n❌ 异常: {e}")
            try:
                sb.save_screenshot("error.png")
            except Exception:
                pass
            send_tg("❌", "脚本异常", str(e)[:200])
            raise SystemExit(1)


if __name__ == "__main__":
    main()
