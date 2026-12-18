# Host-Ship Auto Renew

基于 **GitHub Actions** 的 Host-Ship 面板自动登录、过 Cloudflare Turnstile、检测开关机并尝试续期的脚本。

面板地址示例：`https://panel.host-ship.com/server/<SERVER_ID>`

---

## 功能

| 功能 | 说明 |
|------|------|
| 邮箱 + 密码登录 | 自动填写 `Username or Email` / `Password` |
| 过 Turnstile | SeleniumBase UC + `uc_gui_click_captcha`（对齐常见过盾写法） |
| 开关机检测 | 进入服务器页，离线时尝试点击 **Start** |
| 自动续期 | 在服务器页**右侧栏**查找续期按钮；若显示 **Maximum 14 days reached** 则跳过 |
| Telegram 通知 | 文字状态 + 关键步骤截图 |
| 定时运行 | Actions 定时 / 手动触发 |
| 防仓库休眠 | 更新并推送 `time.txt`（冲突时先 rebase） |

---

## 目录结构

```text
.
├── app.py                      # 主脚本
├── requirements.txt            # Python 依赖
├── time.txt                    # 运行时间戳（可选）
└── .github/workflows/renew.yml # GitHub Actions 工作流

快速开始
1. Fork / 新建仓库
把本仓库代码放到你的 GitHub 仓库中。

2. 配置 Secrets
路径：Settings → Secrets and variables → Actions → New repository secret

Secret 名称	必填	说明
EMAIL	✅	登录邮箱（完整，不要加引号）
PASSWORD	✅	登录密码
SERVER_ID	建议	服务器 ID，默认 749b2d00（URL 里 /server/ 后面那段）
TG_BOT_TOKEN	建议	Telegram Bot Token（[BotFather](https://t.me/BotFather)）
TG_CHAT_ID	建议	接收通知的 Chat ID（先给 Bot 发一条 /start）
NODE_LINK	强烈建议	代理节点链接（住宅代理更易过 CF）
3. 开启 Actions 写权限
Settings → Actions → General → Workflow permissions

选择 Read and write permissions
保存
否则更新 time.txt 的 git push 可能失败。

4. 运行
打开 Actions 标签页
选择 Host-Ship Auto Renew
Run workflow 手动跑一次
默认每天 UTC 10:00 定时执行（可在 renew.yml 里改 cron）。

依赖
requirements.txt：

文本
seleniumbase
requests
Actions 中还会安装：xvfb、xdotool 等（有头浏览器 + 真实点击过盾需要）。

工作原理简述
启动浏览器
SeleniumBase UC 模式 + headed=True，在 Actions 里用 xvfb-run 提供虚拟显示器。

登录

打开 https://panel.host-ship.com
填写邮箱、密码（JS 原生 setter + SB type 双保险）
检测并点击 Cloudflare Turnstile
点击 Complete the security check 或回车提交
服务器页

打开 /server/<SERVER_ID>
根据页面文案判断是否在线；离线则点 Start
续期（右侧栏）

若出现 Maximum 14 days reached：说明已顶满约 14 天，不点击，发通知后结束
否则尝试点击：Renew / 续期 / Extend 等
弹窗若再出 Turnstile 会再处理一次
通知与产物

Telegram 推送文字 + 截图
Actions Artifact 上传 *.png
更新并推送 time.txt
续期说明（重要）
Host-Ship 免费机常见规则（以面板实际文案为准）：

右侧显示剩余天数，例如 14 Days
顶满时按钮为：Maximum 14 days reached
提示类似：低于某天数（如 14 days）后才能再续
因此：

每天跑一次是合理的：顶满时脚本会安全跳过
不要指望每天都能成功加点天数；只有低于上限后才会真正点到续期按钮
若你那边可续时按钮文案不是 Renew / 续期 / Extend，把真实文字发出来，可在 app.py 的 renew_texts 列表里追加。

环境变量（本地调试）
Bash
export EMAIL="你的邮箱"
export PASSWORD="你的密码"
export SERVER_ID="749b2d00"
export TG_BOT_TOKEN="可选"
export TG_CHAT_ID="可选"

# 可选代理（与 Actions 里 NODE_LINK 打到本地代理后一致）
export IS_PROXY=true
export PROXY_SERVER="http://127.0.0.1:1081"

pip install -r requirements.txt
# 本机有显示器可直接：
python3 app.py
# 无显示器：
xvfb-run -a python3 app.py
常见问题
1. Turnstile 多次失败
GitHub 机房 IP 容易被拦 → 配置 住宅代理 NODE_LINK
确认 workflow 使用 xvfb-run 且 headless=False（脚本内已写死有头模式）
2. 登录失败 Invalid credentials
检查 Secrets 里 EMAIL / PASSWORD 是否正确、无多余空格
日志里应看到 filledEmail 为真实邮箱，而不是 undefined
3. 未找到续期按钮
先看截图右侧是否为 Maximum 14 days reached（属正常，需等天数下降）
或按钮文案有变 → 对照 Artifact 截图 / 日志中的「可点击文案」列表修改 renew_texts
4. time.txt 推送 rejected (fetch first)
已用 git pull --rebase 再 push，且该步骤 continue-on-error: true
仍失败时检查 Workflow permissions 是否为 Read and write
确认默认分支名是 main 还是 master（workflow 里两种都尝试了）
5. Telegram 收不到图
Bot 是否已在对话里点过 /start
TG_CHAT_ID 是否正确（群组一般为负数）
Actions 日志里是否有 📸 截图已推送
安全建议
不要把账号密码写进代码或提交到公开仓库
仅使用 Actions Secrets
公开仓库请注意：截图 Artifact 可能含面板信息，按需关闭上传或使用私有仓库
自动脚本可能违反服务商条款，有封号风险，请自行评估
自定义
修改定时
编辑 .github/workflows/renew.yml：

YAML
on:
  schedule:
    - cron: '0 10 * * *'   # 每天 UTC 10:00，按需修改
[crontab 对照](https://crontab.guru/)

修改服务器 ID
Secrets 里设 SERVER_ID，或改 app.py 默认值：

Python
SERVER_ID = os.environ.get("SERVER_ID", "749b2d00").strip()
追加续期按钮文案
在 do_renew() 的 renew_texts 中增加真实按钮文字即可。

许可证
仅供个人学习与运维自动化参考。使用本脚本产生的任何账号、服务后果由使用者自行承担。
