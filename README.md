<div align="center">

<sub><strong>L0NE-6 · DAILY SIGNAL</strong></sub>

# 🖋️ MoBook Daily

**墨宝（MoBook）每日签到 · 多账号自动领墨滴 · 回读确认 · 单文件自包含**

> 当前版本：**v1.0.0**（2026-12-17） · 最新更新：首个正式版 —— 查询签到活动 → 未领领取 → 回读 `checkinStatus=1` → 墨滴余额回读

🔐 JWT 身份解析 · 📅 签到活动查询 · 🎁 每日墨滴领取 · ✅ 回读确认 · 💰 墨滴余额 · 👥 多账号 · 🧾 JSON 输出 · ☁️ GitHub Actions

<img src="https://img.shields.io/github/v/release/L0NE-6/MoBook-Daily?style=for-the-badge&label=Release&color=2ea44f&logo=github" />
<img src="https://img.shields.io/badge/Python-3.9+-3776AB?style=for-the-badge&logo=python&logoColor=white" />
<img src="https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20%E9%9D%92%E9%BE%99-4EAA25?style=for-the-badge&logo=linux&logoColor=white" />
<img src="https://img.shields.io/badge/Deploy-%E9%9D%92%E9%BE%99%20%7C%20GitHub%20Actions-2088FF?style=for-the-badge&logo=githubactions&logoColor=white" />
<img src="https://img.shields.io/badge/License-MIT-F472B6?style=for-the-badge" />
<a href="https://github.com/L0NE-6/MoBook-Daily/releases"><img src="https://img.shields.io/badge/%E2%AC%87%20Download-Releases-2ea44f?style=for-the-badge&logo=github" /></a>

[✨ 速览](#-30-秒速览) · [🚀 青龙部署](#-部署方式一青龙面板三步) · [☁️ Actions](#-部署方式二github-actions零服务器--推荐) · [🔧 环境变量](#-环境变量) · [⌨️ CLI](#-命令行参数) · [✅ 成功判据](#-成功判据) · [🧪 实测](#-实测) · [✦ 星轨](#-星轨-star-trail)

</div>

---

## ✨ 30 秒速览

| 维度 | 说明 |
| :--- | :--- |
| **做什么** | 自动完成墨宝（MoBook）每日签到：查询本期签到活动 → 未领则领取墨滴 → 回读确认 `checkinStatus=1` → 读取墨滴余额 |
| **输入** | `MOBOOK_TOKENS`（每行一个：裸 token / 整段账号 JSON / `备注:token`），或 `--dir <总库目录>` 读取 `*.json` |
| **流程** | 解 JWT 取 `userId` / `appId` / `domainId` / `orgId` → `getUserCheckinActivity` → 未领 `dailyCheckin` → 回读确认 → `getUserPointAccount` |
| **输出** | 中文分账号报告：活动信息、签到结果、连签天数、累计墨滴、墨滴余额；`--json` 可输出机器可读结果 |
| **部署** | 青龙面板、GitHub Actions、Windows / Linux 本地运行 |
| **依赖** | Python 3.9+；只依赖 `requests` |
| **成功判据** | 领取后重新查询 `checkinStatus==1` 才算成功；HTTP 200 不算数；已领、无活动、失败都有明确文案 |

## 🆕 v1.1.0 · 任务中心深度补全

- 桌面端对话（ruleType 15）、审校专家 3 次（17）、审校批注（20）、个人知识库（22）、图片/录音笔记（23）全部自动化
- 其余说明见下方原有章节

## ✨ 这是什么

一个脚本搞定 **墨宝（MoBook）每日签到 + 墨滴奖励回读** 的全部自动化：**JWT 身份解析 → 签到活动查询 → 未领自动领取 → 回读确认 → 墨滴余额 → 中文报告**，全流程无人值守，重复运行幂等（已领不重复领取）。

> 🎯 一句话：**配一个 token，剩下交给它。**
>
> 📦 **单文件自包含**：青龙上传一个 `mobook_daily.py` 即可运行，无需任何配套模块。
>
> ☁️ **云端部署**：也支持 **GitHub Actions**，但**本仓库的定时签到 workflow 默认关闭**（`disabled_manually`，避免账号凭据放 GitHub）——推荐在自己的青龙里跑。
>
> ⬇️ **不想用 git？** 直接到 **[Releases](https://github.com/L0NE-6/MoBook-Daily/releases)** 下载：完整包 zip、单文件 `mobook_daily.py`——每个包都附 SHA256 校验值。

---

## 🔁 协议与回读流程

### 请求链

```http
POST https://api-gateway.shuwenda.com/activity/getUserCheckinActivity?{query}
POST https://api-gateway.shuwenda.com/activity/dailyCheckin?{query}
POST https://api-gateway.shuwenda.com/activity/getUserCheckinActivity?{query}   # 回读确认
POST https://api-gateway.shuwenda.com/point/getUserPointAccount?{query}
```

### 请求参数

| 步骤 | 路径 | body |
| :--- | :--- | :--- |
| 查询签到活动 | `/activity/getUserCheckinActivity?{query}` | `{"userId": 114426, "appId": 10, "_appId": 10}` |
| 领取今日签到 | `/activity/dailyCheckin?{query}` | `{"userId": 114426, "activityId": 41}` |
| 墨滴余额 | `/point/getUserPointAccount?{query}` | `{"accountType": "10", "userId": 114426}` |

`{query}` 串：`_orgId={orgId}&_domainId={domainId}&_appId={appId}&_userId={userId}`（`orgId` / `domainId` 缺省 `1000`）。

请求头：`authorization` 与 `session_id` 都是 token；`content-type: application/json`、`platform: web`、`source_system: dcg-agent-web`、`locale: zh-CN`、`referer: https://mobook.me/`。

### 关键字段

| 字段 | 说明 |
| :--- | :--- |
| `data.activity.activityId` | 本期签到活动 ID；无活动 / 已结束为 `null` |
| `data.activity.activityName` | 活动名称 |
| `data.activity.startTime` / `endTime` | 活动起止时间（北京时间墙钟） |
| `data.checkinStat.checkinStatus` | **0 = 今日未领，1 = 今日已领** |
| `data.checkinStat.checkinDays` | 连签天数 |
| `data.checkinStat.totalPoints` | 累计已得墨滴 |
| `data.activityRule.benefit.point` | 每日签到奖励墨滴 |
| `data.pointAmount`（余额接口） | 当前墨滴余额 |

---

## 🚀 部署方式一：青龙面板（三步）

1. **上传脚本**：把 `mobook_daily.py` 放到青龙脚本目录（或直接粘贴内容）
2. **设置变量**：环境变量 `MOBOOK_TOKENS` = 每个账号一行（见下）
3. **定时任务**：`13 0 * * *`（每天 08:13，北京时间）

```bash
# 依赖（仅一个）
pip install requests

# 本地跑
export MOBOOK_TOKENS='eyJhbGciOi...'
python3 mobook_daily.py
```

### 如何获取 `MOBOOK_TOKENS`

登录 `https://mobook.me/` → 浏览器 DevTools → Application → Local Storage / Cookies → 取 `eyJ` 开头的 JWT（约 177 字符）。

`MOBOOK_TOKENS` 支持三种写法（每行一个）：

```text
eyJhbGciOi...                                       # 裸 token
主号:eyJhbGciOi...                                  # 备注:token
{"token":"eyJhbGciOi...","userId":114426,...}       # 整段账号 JSON（单行或多行均可）
```

### 从总库目录读取（可选）

```bash
python3 mobook_daily.py --dir /path/to/总库/MoBook --only 1 --query
```

`--dir` 读取目录下 `*.json`（不递归），字段：`token`、`userId`、`appId`、`orgId`、`domainId`、`name`。`token` 缺失的 JSON 会被跳过。

---

## ☁️ 部署方式二：GitHub Actions（可选 · 默认关闭）

> [!NOTE]
> 本仓库的定时签到 workflow（`mobook.yml`）已手动停用（`disabled_manually`）：账号凭据放 GitHub Secrets 有泄露风险，作者推荐用青龙执行。要用 GitHub Actions 就自行到 Actions 页 Enable，并自行评估凭据存放风险。

### 第 1 步：添加 Secret

仓库 → Settings → Secrets and variables → Actions → New repository secret：

| Secret 名称 | 值 |
| :--- | :--- |
| `MOBOOK_TOKENS` | 每个账号一行 token（裸 token / 账号 JSON / `备注:token`） |

### 第 2 步：开启 Actions

仓库 → Actions → 启用 workflows（首次需要点一次 Enable）。

### 第 3 步：手动跑一次验证

Actions → `🖋️ MoBook Daily` → Run workflow。

### 内置定时（北京时间）

```yaml
schedule:
  - cron: "13 0 * * *"    # 每天 08:13（北京时间，UTC+8）
```

> GitHub 的 schedule 可能延迟，不能保证准点；错过窗口时手动点一次 Run workflow 即可。

---

## 🔧 环境变量

| 变量 | 必填 | 说明 |
| :--- | :---: | :--- |
| `MOBOOK_TOKENS` | 至少一种 | 账号令牌，每行一个：裸 token / 整段账号 JSON / `备注:token` |
| `TZ` | 否 | 时区；Actions 已设 `Asia/Shanghai` |

> 也可用 `--dir <总库目录>` 代替环境变量（两者同时给时合并去重）。仓库本身**不保存**任何 token。

---

## ⌨️ 命令行参数

| 参数 | 说明 |
| :--- | :--- |
| （无） | 全流程：查询活动 → 未领领取 → 回读确认 → 墨滴余额 |
| `--query` | 只查询签到状态与墨滴余额（不领取） |
| `--dry-run` | 只读预览：显示今日是否会领取，不发写请求 |
| `--only N` | 只跑第 N 个账号（从 1 开始） |
| `--json` | 以 JSON 输出结果 |
| `--dir DIR` | 从总库目录读取 `*.json` 账号文件 |
| `--timeout SEC` | 单次请求超时秒数（默认 20） |
| `--version` | 打印版本 |

```bash
python3 mobook_daily.py                          # 全流程
python3 mobook_daily.py --query                  # 只查询
python3 mobook_daily.py --dry-run                # 只读预览
python3 mobook_daily.py --only 2                 # 只跑第 2 个账号
python3 mobook_daily.py --json                   # JSON 输出
python3 mobook_daily.py --dir /path/to/总库       # 从目录读取账号
```

---

## 🧭 结果语义

| 结果码 | 成功 | 含义 |
| :--- | :---: | :--- |
| `claimed` | 是 | 本次签到成功：领取后回读 `checkinStatus=1` |
| `already` | 是 | 今日已领：查询时 `checkinStatus=1`（幂等） |
| `pending` | 是 | 只读模式（`--query` / `--dry-run`）下今日未领 |
| `no_activity` | 否 | 当前没有签到活动（或活动已结束） |
| `failed` | 否 | 网络 / 鉴权 / 接口错误，或领取后回读仍未签到 |

退出码：`0` = 没有 `failed`；`1` = 至少一个账号 `failed`；`2` = 参数或账号配置错误。

---

## ✅ 成功判据

| 场景 | 必须满足 |
| :--- | :--- |
| 今日已签到 | 运行前查询 `checkinStatus==1` |
| 本次签到 | `dailyCheckin` 后**重新查询**，`checkinStatus==1` |
| 奖励确认 | 回读 `checkinDays` / `totalPoints`；墨滴余额 `pointAmount` 可读（余额读取失败只记 warning，不改变签到结论） |
| 幂等 | 已签到账号不重复调用 `dailyCheckin` |
| 只读 | `--query` / `--dry-run` 不发送 `dailyCheckin` |

> 领取接口返回 HTTP 200 不算成功，必须回读 `checkinStatus==1` 才记 `claimed`；回读仍为 0 记 `failed`。

---

## 🧪 实测

2026-12-17（北京时间）用账号库两个真实账号实跑（日志已脱敏，不包含 token）：

| 账号 | userId | 场景 | 结果 |
| :--- | :---: | :--- | :--- |
| AELV2817 | 114426 | 今日已领，`--query --only 1` | `✅ 今日已签到（连签 1 天 · 累计 1000 墨滴）· 墨滴余额 10999` |
| SJFE9130 | 114433 | 今日未领，`--only 2` 实跑领取 | `🎉 签到成功 +1000 墨滴（回读 checkinStatus=1 · 连签 1 天 · 累计 1000 墨滴）· 墨滴余额 9977 → 10977` |

活动：墨滴·11期（`activityId=41`），周期 `2026-12-01 00:00:00 ~ 2026-12-20 23:59:59`，每日 +1000 墨滴。

实跑输出节选：

```text
MoBook Daily v1.0.0 · 2026-12-17 09:45:28（北京时间）· 账号 1 个
──────────────────────────────────────────────
[1/1] SJFE9130 · userId 114433 · appId 10 · token [已脱敏]
  活动：墨滴·11期（#41） · 2026-12-01 00:00:00 ~ 2026-12-20 23:59:59 · 每日 +1000 墨滴
  🎉 签到成功 +1000 墨滴（回读 checkinStatus=1 · 连签 1 天 · 累计 1000 墨滴） · 墨滴余额 10977
──────────────────────────────────────────────
汇总：账号 1 · 本次签到 1 · 已领 0 · 未领 0 · 无活动 0 · 失败 0
```

随后用同一账号再跑一次，回读为 `✅ 今日已签到`（幂等，不重复领取）；`--dry-run` 在领取前输出
`⏳ [dry-run] 今日未签到，将领取 +1000 墨滴（未发送写请求）`，未发送写请求。

---

## 🧪 测试

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q mobook_daily.py tests
```

离线测试（mock 响应，不联网）覆盖：JWT payload 解析与身份回退、三种账号格式与多行 JSON、目录加载、
请求头与 query 串、脱敏、活动查询、无活动、401 / 接口错误、领取 + 回读确认、已领幂等、
`--query` / `--dry-run`、领取后回读失败、余额读取失败降级、网络重试、CLI 退出码与 JSON 输出。

---

## 🧠 设计原则

- **回读为准**：`dailyCheckin` 只是回执，成功与否以重新查询的 `checkinStatus==1` 为准。
- **幂等**：查询到 `checkinStatus==1` 直接记 `already`，不重复领取。
- **只读安全**：`--query` / `--dry-run` 不发送任何写请求。
- **明确文案**：已领、未领、无活动、鉴权失败、领取失败、回读失败都有对应的中文说明。
- **脱敏**：报告与 JSON 只显示 token 前后几位（`eyJhbG…3f9a` 形态）；异常文本中的 JWT 统一替换为 `[token]`。
- **有限重试**：网络错误 / 5xx 重试 2 次；401/403 与业务错误不重试。

---

## 🔒 隐私

脚本**不含任何账号、手机号、Token 或设备信息**，所有凭据均由环境变量（或 GitHub Secrets、`--dir` 指定的外部目录）注入。请妥善保管你的 `MOBOOK_TOKENS`——`mobook_tokens.json`、`.env`、日志与缓存已由 `.gitignore` 排除，**切勿手动提交**。

---

## 📁 目录结构

```text
MoBook-Daily/
├── .github/
│   └── workflows/
│       ├── mobook.yml           # GitHub Actions 定时工作流（08:13 北京时间 + 手动触发）
│       └── test.yml             # 离线单测（push / PR）
├── tests/
│   └── test_mobook_daily.py     # 50 个离线单测（mock 响应，不联网）
├── mobook_daily.py              # 主脚本（签到 / 回读 / 余额 / 报告）
├── requirements.txt             # 依赖（仅 requests）
├── .gitignore                   # 屏蔽凭据 / 运行数据
├── CHANGELOG.md                 # 更新日志
├── LICENSE                      # MIT 许可证
└── README.md
```

---

## 📦 版本与发布

- **当前发布版**：`v1.0.0`（2026-12-17，首个正式版）
- **每次更新单独发一个 Release**：编号 `v1.0.0` → `v1.1.0` …依次递增，**历史版本保留可下载**
- 每个 Release 都带完整包 zip、各脚本单文件、`notes.md` 与 `SHA256SUMS.txt` 校验文件
- 下载页：<https://github.com/L0NE-6/MoBook-Daily/releases>

---

## ⚠️ 免责声明

本项目仅供 **学习与个人自动化** 使用。请遵守 MoBook 服务条款，使用风险自负。

---

## ✦ 星轨 Star Trail

> 每一次 Star 都是一枚信号灯。这里记录 MoBook Daily 的轨迹，也提醒我继续把自动化做得更稳、更透明。

<a href="https://star-history.com/#L0NE-6/MoBook-Daily&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=L0NE-6/MoBook-Daily&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=L0NE-6/MoBook-Daily&type=Date" />
    <img alt="MoBook Daily Star Trail" src="https://api.star-history.com/svg?repos=L0NE-6/MoBook-Daily&type=Date" />
  </picture>
</a>

---

<div align="center">
  <sub>L0NE-6 · DAILY SIGNAL &nbsp;|&nbsp; 点个 <b>Star</b>，让下一轮自动化有迹可循 ✨</sub>
</div>
