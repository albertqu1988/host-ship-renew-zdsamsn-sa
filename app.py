#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Host-Ship 自动续期 / 开机
- 登录 + Turnstile：SeleniumBase UC + uc_gui_click_captcha
- 续期：服务器页右侧栏（顶满显示 Maximum 14 days reached）
- 通知：Telegram 文字 + 截图
"""

from __future__ import annotations

import os
import re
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

# ---------- Turnstile / 填表 JS ----------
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

_FIND_INPUTS_JS = """
(function() {
    const all = Array.from(document.querySelectorAll('input'));
    const visible = all.filter(el => {
        const t = (el.type || 'text').toLowerCase();
        if (['hidden','submit','button','checkbox','radio','file'].includes(t)) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    });
    return visible.map(el => ({
        type: (el.type || '').toLowerCase(),
        name: el.name || '',
        placeholder: el.placeholder || '',
        autocomplete: el.autocomplete || '',
        id: el.id || ''
    }));
})()
"""

_FILL_JS = """
return (function(email, password) {
    const all = Array.from(document.querySelectorAll('input'));
    const visible = all.filter(el => {
        const t = (el.type || 'text').toLowerCase();
        if (['hidden','submit','button','checkbox','radio','file'].includes(t)) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    });

    function setVal(el, val) {
        const setter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, 'value'
        ).set;
        el.focus();
        if (setter) setter.call(el, val);
        else el.value = val;
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        el.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
        el.dispatchEvent(new Event('blur', { bubbles: true }));
    }

    let emailEl = null;
    let pwdEl = null;

    for (const el of visible) {
        const t = (el.type || '').toLowerCase();
        const ph = (el.placeholder || '').toLowerCase();
        const n = (el.name || '').toLowerCase();
        const ac = (el.autocomplete || '').toLowerCase();
        if (t === 'password') { pwdEl = el; continue; }
        if (
            t === 'email' || ph.includes('email') || ph.includes('user') ||
            n.includes('email') || n.includes('user') ||
            ac.includes('email') || ac.includes('username')
        ) emailEl = el;
    }
    if (!emailEl) {
        for (const el of visible) {
            const t = (el.type || 'text').toLowerCase();
            if (t === 'text' || t === 'email' || t === '') { emailEl = el; break; }
        }
    }
    if (!emailEl || !pwdEl) {
        return {
            ok: false, email: !!emailEl, password: !!pwdEl,
            inputs: visible.map(el => ({
                type: el.type, placeholder: el.placeholder, name: el.name
            }))
        };
    }
    setVal(emailEl, email);
    setVal(pwdEl, password);
    return {
        ok: true, email: true, password: true,
        filledEmail: String(emailEl.value || ''),
        filledPwdLen: (password || '').length
    };
})(arguments[0], arguments[1]);
"""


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
        print("📩 TG 成功" if r.status_code == 200 else f"⚠️ TG 失败: {r.text[:200]}")
    except Exception as e:
        print(f"⚠️ TG 异常: {e}")


def send_tg_photo(path: str, caption: str = "") -> None:
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("ℹ️ 未配置 TG，跳过截图推送")
        return
    if not path or not os.path.isfile(path):
        print(f"⚠️ 截图不存在: {path}")
        return
    try:
        with open(path, "rb") as f:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto",
                data={
                    "chat_id": TG_CHAT_ID,
                    "caption": (caption or path)[:1000],
                },
                files={"photo": f},
                timeout=60,
            )
        if r.status_code == 200:
            print(f"📸 截图已推送: {path}")
        else:
            print(f"⚠️ 截图推送失败: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"⚠️ 截图推送异常: {e}")


def shot(sb, name: str, caption: str = "", push: bool = True) -> str:
    try:
        sb.save_screenshot(name)
        print(f"📷 截图: {name}")
        if push:
            send_tg_photo(name, caption or name)
        return name
    except Exception as e:
        print(f"⚠️ 截图失败 {name}: {e}")
        return ""


# ---------- 填表 ----------
def fill_login_form(sb, email: str, password: str) -> bool:
    if not email or not password:
        print(f"❌ 环境变量为空 EMAIL={bool(email)} PASSWORD={bool(password)}")
        return False

    try:
        info = sb.execute_script(_FIND_INPUTS_JS)
        print("📋 页面可见 input:")
        for i, item in enumerate(info or []):
            print(
                f"  [{i}] type={item.get('type')!r} "
                f"placeholder={item.get('placeholder')!r} "
                f"name={item.get('name')!r}"
            )
    except Exception as e:
        print(f"⚠️ 列举 input 失败: {e}")

    try:
        result = sb.execute_script(_FILL_JS, email, password)
        print(f"📝 JS 填写结果: {result}")
        if result and result.get("ok"):
            filled = str(result.get("filledEmail") or "")
            if filled and filled not in ("undefined", "null") and "@" in filled:
                return True
            print(f"⚠️ JS filledEmail 异常: {filled!r}，改用 SB type")
    except Exception as e:
        print(f"⚠️ JS 填写异常: {e}")

    selectors_email = [
        'input[placeholder="Username or Email"]',
        'input[placeholder*="Username"]',
        'input[placeholder*="Email"]',
        'input[name="username"]',
        'input[name="email"]',
        'input[type="email"]',
        'input[type="text"]',
    ]
    filled_email = False
    for sel in selectors_email:
        try:
            if sb.is_element_present(sel):
                sb.click(sel)
                time.sleep(0.2)
                try:
                    sb.clear(sel)
                except Exception:
                    pass
                sb.type(sel, email)
                print(f"✅ SB type 邮箱: {sel}")
                filled_email = True
                break
        except Exception as e:
            print(f"  skip {sel}: {e}")

    filled_pwd = False
    try:
        if sb.is_element_present("input[type='password']"):
            sb.click("input[type='password']")
            time.sleep(0.2)
            try:
                sb.clear("input[type='password']")
            except Exception:
                pass
            sb.type("input[type='password']", password)
            print("✅ SB type 密码")
            filled_pwd = True
    except Exception as e:
        print(f"⚠️ SB 填密码失败: {e}")

    return filled_email and filled_pwd


# ---------- Turnstile ----------
def handle_turnstile(sb) -> bool:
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
        time.sleep(0.4)

    for attempt in range(8):
        if sb.execute_script(_SOLVED_JS):
            print(f"✅ Turnstile 通过（第 {attempt} 次后）")
            return True

        print(f"🖱️ 第 {attempt + 1} 次 uc_gui_click_captcha...")
        try:
            sb.uc_gui_click_captcha()
        except Exception as e:
            print(f"⚠️ uc_gui_click_captcha: {e}")
            try:
                rect = sb.execute_script(
                    """
                (function(){
                    var f = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
                    var el = f || document.querySelector('.cf-turnstile, [data-sitekey]');
                    if (!el) return null;
                    var r = el.getBoundingClientRect();
                    return {x: Math.round(r.x + 28), y: Math.round(r.y + r.height/2)};
                })()
                """
                )
                if rect:
                    x, y = int(rect["x"]), int(rect["y"])
                    print(f"  兜底 xdotool ({x},{y})")
                    subprocess.run(
                        ["xdotool", "mousemove", "--sync", str(x), str(y)],
                        timeout=3,
                        stderr=subprocess.DEVNULL,
                    )
                    time.sleep(0.15)
                    subprocess.run(
                        ["xdotool", "click", "1"],
                        timeout=2,
                        stderr=subprocess.DEVNULL,
                    )
            except Exception as e2:
                print(f"  兜底失败: {e2}")

        for _ in range(16):
            time.sleep(0.5)
            if sb.execute_script(_SOLVED_JS):
                print(f"✅ Turnstile 通过（第 {attempt + 1} 次）")
                return True
        print(f"⚠️ 第 {attempt + 1} 次未通过")

    print("❌ Turnstile 多次失败")
    return False


# ---------- 登录 ----------
def login(sb) -> bool:
    print(f"🌐 打开登录页: {BASE_URL}")
    print(f"👤 EMAIL 长度={len(EMAIL)} 含@={'@' in EMAIL}")
    sb.uc_open_with_reconnect(BASE_URL, reconnect_time=6)
    time.sleep(4)

    print("⏳ 等待登录表单...")
    form_ok = False
    for i in range(25):
        try:
            if sb.is_element_present("input[type='password']"):
                form_ok = True
                print(f"✅ 密码框出现（{i + 1}s）")
                break
        except Exception:
            pass
        src = (sb.get_page_source() or "").lower()
        if "welcome back" in src or "username or email" in src:
            time.sleep(1)
            if sb.is_element_present("input[type='password']"):
                form_ok = True
                print(f"✅ 表单就绪（{i + 1}s）")
                break
        time.sleep(1)

    if not form_ok:
        print("⚠️ 未等到 password，仍尝试填写...")
        shot(sb, "login_wait_timeout.png", "⚠️ 登录表单等待超时")

    if not fill_login_form(sb, EMAIL, PASSWORD):
        print("❌ 无法填写邮箱/密码")
        shot(sb, "login_no_email.png", "❌ 找不到邮箱/密码框")
        return False

    print("✅ 邮箱/密码已填")
    time.sleep(2)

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
        src = (sb.get_page_source() or "").lower()
        if "verify you are human" in src:
            ts_found = True
            print(f"✅ 出现 Verify you are human（{i + 1}s）")
            break
        time.sleep(1)

    if ts_found:
        if not handle_turnstile(sb):
            shot(sb, "login_turnstile_fail.png", "❌ Turnstile 失败")
            return False
    else:
        print("ℹ️ 未检测到 Turnstile")

    if not sb.execute_script(_SOLVED_JS):
        print("⚠️ 提交前 Turnstile 无 token，再处理一次...")
        if not handle_turnstile(sb):
            shot(sb, "login_turnstile_fail.png", "❌ Turnstile 提交前仍失败")
            return False

    time.sleep(0.8)
    print("🖱️ 提交登录...")
    clicked = False
    for text in ["Complete the security check", "Sign in", "Log in", "Login"]:
        try:
            btn = f'button:contains("{text}")'
            if sb.is_element_present(btn):
                sb.click(btn)
                print(f"✅ 点击: {text}")
                clicked = True
                break
        except Exception as e:
            print(f"  点按钮失败 {text}: {e}")
    if not clicked:
        try:
            sb.press_keys("input[type='password']", "\n")
            print("⌨️ 回车提交（后备）")
        except Exception:
            pass

    print("⏳ 等待登录成功...")
    for _ in range(22):
        time.sleep(1)
        url = (sb.get_current_url() or "").lower()
        src = (sb.get_page_source() or "").lower()
        if "invalid credentials" in src:
            print("❌ 账号或密码错误（Invalid credentials）")
            shot(sb, "login_bad_credentials.png", "❌ Invalid credentials")
            return False
        if "welcome back" in src and "password" in src:
            continue
        if any(k in src for k in ("logout", "sign out", "dashboard", "servers", "控制台")):
            print(f"✅ 登录成功: {sb.get_current_url()}")
            return True
        if "/server" in url and "login" not in url and "auth/login" not in url:
            print(f"✅ 登录成功: {sb.get_current_url()}")
            return True

    print(f"❌ 登录失败: {sb.get_current_url()}")
    shot(sb, "login_failed.png", "❌ 登录失败")
    return False


# ---------- 开机 ----------
def check_and_power_on(sb) -> None:
    print(f"\n🖥️ 进入服务器: {SERVER_URL}")
    sb.open(SERVER_URL)
    time.sleep(5)
    shot(sb, "server_page.png", "🖥️ 服务器页面", push=True)

    src = (sb.get_page_source() or "").lower()
    offline = any(k in src for k in ("offline", "stopped", "powered off", "关机", "离线"))
    online = any(
        k in src for k in ("online", "running", "active", "运行中", "app is running", "uptime")
    )
    print(f"启发式 offline={offline} online={online}")

    if online and not offline:
        print("✅ 看起来在线，跳过开机")
        return

    for name in ["Start", "Power On", "开机", "Start Server"]:
        try:
            btn = f'button:contains("{name}")'
            if sb.is_element_visible(btn, timeout=2):
                sb.click(btn)
                print(f"✅ 已点击开机: {name}")
                time.sleep(8)
                shot(sb, "after_power_on.png", f"⚡ 已尝试开机: {name}")
                send_tg("⚡", "已尝试开机", name)
                return
        except Exception:
            continue

    print("⚠️ 未找到开机按钮")
    shot(sb, "no_power_btn.png", "⚠️ 离线但未找到开机按钮")


# ---------- 续期 ----------
def _parse_days_left(src: str) -> int | None:
    m = re.search(r"(\d+)\s*[Dd]ays?", src)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*天", src)
    if m:
        return int(m.group(1))
    return None


def do_renew(sb) -> None:
    print("\n🔄 尝试续期（服务器页右侧栏）...")
    if SERVER_ID not in (sb.get_current_url() or ""):
        sb.open(SERVER_URL)
        time.sleep(5)
    else:
        time.sleep(2)

    shot(sb, "before_renew.png", "🔄 续期前", push=True)
    src = sb.get_page_source() or ""
    src_l = src.lower()
    days = _parse_days_left(src)
    if days is not None:
        print(f"📅 解析到剩余天数约: {days}")

    if "maximum 14 days reached" in src_l or "maximum 14 days" in src_l:
        print("ℹ️ 已达 Maximum 14 days reached，当前无法续期")
        detail = (
            f"Maximum 14 days reached\n"
            f"剩余约 {days if days is not None else '?'} 天\n"
            f"低于 14 天后再跑即可"
        )
        send_tg("ℹ️", "已达续期上限", detail)
        shot(sb, "renew_maxed.png", "ℹ️ Maximum 14 days reached")
        return

    renew_texts = [
        "Renew",
        "续期",
        "Extend",
        "Renew now",
        "Extend time",
        "Add days",
        "Claim",
        "Keep alive",
    ]

    try:
        items = sb.execute_script(
            """
            return Array.from(document.querySelectorAll('button, a, [role="button"]'))
              .filter(el => {
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              })
              .map(el => (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' '))
              .filter(t => t && t.length < 100)
              .slice(0, 50);
            """
        )
        print("🧭 页面可点击文案:")
        for t in items or []:
            print(f"   - {t!r}")
    except Exception as e:
        print(f"⚠️ dump 失败: {e}")

    clicked = None
    for name in renew_texts:
        for tag in ("button", "a"):
            sel = f'{tag}:contains("{name}")'
            try:
                if sb.is_element_present(sel):
                    txt = ""
                    try:
                        txt = (sb.get_text(sel) or "").lower()
                    except Exception:
                        pass
                    if "maximum" in txt and "14" in txt:
                        continue
                    sb.click(sel)
                    print(f"✅ 点击续期: {name}")
                    clicked = name
                    break
            except Exception:
                continue
        if clicked:
            break

    if not clicked:
        try:
            hit = sb.execute_script(
                """
                const nodes = Array.from(document.querySelectorAll('button, a, div[role="button"], span'));
                for (const el of nodes) {
                    const t = (el.innerText || el.textContent || '').trim();
                    const low = t.toLowerCase();
                    if (!t || t.length > 60) continue;
                    if (low.includes('maximum') && low.includes('14')) continue;
                    if (
                        low.includes('renew') || low.includes('extend') ||
                        t.includes('续期') ||
                        (low.includes('day') && (low.includes('add') || low.includes('claim')))
                    ) {
                        const r = el.getBoundingClientRect();
                        if (r.width > 0 && r.height > 0) {
                            el.click();
                            return t;
                        }
                    }
                }
                return null;
                """
            )
            if hit:
                print(f"✅ JS 点击续期相关: {hit!r}")
                clicked = hit
        except Exception as e:
            print(f"⚠️ JS 点击失败: {e}")

    if not clicked:
        print("⚠️ 未找到可点的续期按钮（可能未到续期窗口）")
        send_tg(
            "ℹ️",
            "未找到可点续期按钮",
            f"剩余约 {days if days is not None else '?'} 天\n若显示 Maximum 14 days reached 属正常",
        )
        shot(sb, "no_renew_btn.png", "ℹ️ 未找到续期按钮")
        return

    time.sleep(2)
    try:
        if sb.execute_script(_EXISTS_JS) and not sb.execute_script(_SOLVED_JS):
            print("🔐 弹窗内处理 Turnstile...")
            handle_turnstile(sb)
    except Exception:
        pass

    for name in ["Confirm", "OK", "Yes", "Renew", "确认", "确定", "Continue"]:
        try:
            sel = f'button:contains("{name}")'
            if sb.is_element_visible(sel, timeout=2):
                sb.click(sel)
                print(f"✅ 确认: {name}")
                break
        except Exception:
            continue

    time.sleep(5)
    shot(sb, "after_renew.png", "✅ 续期后页面")
    src2 = sb.get_page_source() or ""
    days2 = _parse_days_left(src2)
    detail = f"点击: {clicked}"
    if days is not None or days2 is not None:
        detail += f"\n续期前约 {days} 天 → 后约 {days2} 天"
    if "maximum 14 days reached" in src2.lower():
        detail += "\n当前已显示 Maximum 14 days reached"
    send_tg("✅", "续期操作已执行", detail)
    print("✅ 续期流程结束")


# ---------- 主流程 ----------
def main() -> None:
    print("#" * 36)
    print("  Host-Ship Auto Renew (SeleniumBase UC)")
    print("#" * 36)

    if not EMAIL or not PASSWORD:
        print("❌ 请设置 Secrets: EMAIL / PASSWORD")
        raise SystemExit(1)

    proxy = PROXY_SERVER if IS_PROXY and PROXY_SERVER else None
    print(f"🔗 代理: {proxy}" if proxy else "🌐 直连")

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
                body = sb.get_text("body") or sb.get_page_source() or ""
                for line in body.splitlines():
                    line = line.strip()
                    if line and all(c.isdigit() or c == "." for c in line):
                        print(f"📍 出口 IP: {line}")
                        break
            except Exception:
                pass

            if not login(sb):
                print("\n❌ 登录失败")
                send_tg("❌", "登录失败", "")
                raise SystemExit(1)

            send_tg("✅", "登录成功", "")
            check_and_power_on(sb)
            do_renew(sb)
            print("\n✅ 流程结束")
        except SystemExit:
            raise
        except Exception as e:
            print(f"\n❌ 异常: {e}")
            try:
                shot(sb, "error.png", f"❌ 脚本异常: {str(e)[:200]}")
            except Exception:
                pass
            send_tg("❌", "脚本异常", str(e)[:200])
            raise SystemExit(1)


if __name__ == "__main__":
    main()
