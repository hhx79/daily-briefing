# 今日邸报多语种智能采编分发系统 V1.0（Daily Briefing）

**基于 Python 3.12 标准库的零第三方依赖多语种图文简报采编与个性化分发系统**

[![Version: V1.0](https://img.shields.io/badge/Version-V1.0-12243B.svg)](#)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-12243B.svg)](https://www.python.org/)
[![Dependencies: Zero](https://img.shields.io/badge/Dependencies-Zero-B88A44.svg)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-146C43.svg)](LICENSE)

---

## 一、项目简介

**今日邸报（Daily Briefing）** 是一套面向个人高密度阅读与团队/商业化订阅分发的自动化图文晨报采编系统。整个系统完全基于 **Python 3.12 标准库**构建，无需安装任何第三方 Python 或前端构建依赖，开箱即用。

系统将新闻生产解耦为**“一手信源采集 → 本地确定性防幻觉校验 → 多语种按需翻译缓存 → 点对点个性化装配 → 跨客户端图文邮件幂等投递”**五层架构，并提供仅限本机回环（`127.0.0.1`）访问的轻量化图形采编控制台。

---

## 二、核心特性

1. **零第三方依赖与极简部署**
   - 仅依赖 Python 3.12 标准库（`http.server`、`sqlite3`、`urllib`、`smtplib`、`email`、`ctypes`），无需 `pip install` 或 `npm build`。
2. **一手信源采集与防幻觉硬门禁**
   - 白名单 HTTPS 索引抓取（支持 RSS / Atom / JSON / HTML 索引页）、正文去噪提纯、确定性发布日期与机构身份校验、官方原文首图魔数校验与本地缓存。
   - 内置确定性硬门禁（`src/briefing/editorial/gate.py`）：强制每条事实附带来自本地缓存原文的 ≥12 字逐字摘录（`quote`）、SHA-256 缓存防篡改、30 天跨日去重、URL 白名单收敛与 UTF-8 乱码拦截。
3. **9 语种支持与按需翻译缓存**
   - 支持 `zh-CN` 简体中文、`zh-TW` 繁體中文、`en` English、`ja` 日本語、`ru` Русский、`fr` Français、`de` Deutsch、`la` Latina（*Acta Diurna*）、`zh-en` 中英双语。
   - 按语种缓存译文（`cache/<date>/i18n/`），同语种订阅者共享同一份翻译结果，纯中文读者零额外翻译消耗。
4. **动态多领域架构（头版核心 + 专属增刊）**
   - 保留全员共享的报纸核心头版（`core`），同时支持开启或自定义任意行业专属增刊领域（`supplement`），内置半导体、新能源、生物医药、全球财经等预设增刊及免费一手 RSS 源。
5. **用户侧写驱动与点对点独立内容**
   - 支持为每位收件人独立配置称呼、角色、语种、订阅增刊、加权/屏蔽词、精读/极速摘要模式、专属天气城市与可选 AI 专属关联解读。
   - **私密待办按收件人分文件严格隔离**（`inbox/todo.md` 及 `inbox/todos/<sha256[:16]>.md`），100% 本地解析与拼装，永不发送至外部大模型、绝不跨收件人串发。
6. **国际财经杂志风图形控制台与邮件排版**
   - **控制台（Web Console）**：纯白高对比浅色报刊 / 深靛蓝暗夜指挥双主题一键切换、固定左侧机构导航栏、5 大功能工作区、双引擎定时调度（控制台心跳 + Windows 计划任务同步）、收件人视角与 9 语种实时预览。
   - **图文邮件（Email Template）**：680px 纯表格 + 100% 内联样式 + MSO 条件注释，原生兼容主流桌面与移动端邮件客户端，支持 CID 品牌徽标与官方新闻配图内嵌。
7. **金融级幂等投递与凭据保护**
   - SQLite WAL 持久化账本按 `(date, recipient)` 记录独立 `body_hash` 与投递状态（`pending` → `in_flight` → `accepted` / `uncertain`），中途异常自动熔断防重复发送。
   - Windows 平台支持 DPAPI CurrentUser 本机加密保存 API Key 与 SMTP 授权码（控制台永不回显明文），亦支持环境变量注入。

---

## 三、目录结构

```text
daily-briefing/
├── run.py                          # 命令行统一入口
├── pyproject.toml                  # Python 项目元数据（零第三方依赖）
├── 启动控制台.cmd                   # Windows 一键启动本地控制台
├── 设置大模型密钥.cmd                # Windows DPAPI 密钥安全配置脚本
├── config/                         # 业务配置文件（均已预置通用占位模板）
│   ├── edition.json                # 刊物策略、动态领域、主题配色与天气定位
│   ├── delivery.json               # SMTP、定时计划与投递保留策略
│   ├── llm.json                    # OpenAI 兼容大模型端点与分角色路由
│   └── sources.json                # HTTPS 白名单一手信源索引表
├── prompts/
│   └── cctv_editorial_prompt.md    # 采编文风提示词模板
├── scripts/                        # Windows 辅助脚本（WinHTTP 抓取、计划任务等）
├── inbox/
│   └── todo.md                     # 本机私密待办模板
├── docs/
│   └── SOFTWARE_MANUAL.md          # 软件架构与用户操作手册
└── src/briefing/                   # 核心源代码包
    ├── cli.py                      # CLI 子命令分发
    ├── pipeline.py                 # 主编排流水线
    ├── core/                       # 运行时、文件锁、DPAPI、SQLite 持久化账本
    ├── collectors/                 # 白名单抓取、正文提纯、元数据核验、配图下载
    ├── llm/                        # OpenAI 兼容客户端与 Token 成本账本
    ├── editorial/                  # 并发采编引擎与零幻觉硬门禁
    ├── i18n/                       # 9 语种本地化词典与按需缓存翻译器
    ├── personal/                   # 三层点对点装配、本地待办与动态城市天气
    ├── rendering/                  # Markdown 与纯表格杂志级 HTML 渲染引擎
    ├── delivery/                   # 通用 SMTP 投递、CID 内嵌与告警去重
    ├── scheduler/                  # 控制台心跳与 Windows 计划任务双引擎调度
    ├── evolution/                  # 信源健康度与离线沙盒评估模块
    └── console/                    # 127.0.0.1 控制台后端及模块化前端资源
```

---

## 四、快速开始

### 环境要求
- Python **3.12+**（无需安装任何第三方库）
- 支持 Windows（完整支持 DPAPI 与任务计划同步）及 Linux / macOS（通过环境变量配置密钥）

### 1. 启动轻量化图形控制台（推荐）
```bash
python run.py console --port 8765
```
Windows 用户也可直接双击根目录下的 `启动控制台.cmd`。启动后自动打开 `http://127.0.0.1:8765/`：
1. 在 **「API、邮箱与订阅者」** 标签页填入 OpenAI 兼容大模型 API Key、发件邮箱 SMTP 信息及收件人列表，并点击连通探针测试；
2. 在 **「内容与信源调控」** 中按需开启/新建行业领域与 HTTPS 信源；
3. 在 **「总览与图文预览」** 点击生成今日图文日报并预览多语种与不同收件人视角效果；
4. 确认无误后关闭 `test_mode` 测试保护开关，按需启用定时发信。

### 2. 常用命令行指令
```bash
# 检查配置与密钥就绪状态
python run.py check-setup

# 零大模型成本探测所有已启用信源与天气接口
python run.py probe-sources

# 生成当日完整图文日报（仅生成预览，不发送邮件）
python run.py generate-acceptance

# 查看当日 Token 与费用明细
python run.py cost-report

# 查看当前生产阶段与收件人回执状态
python run.py status

# 按定时策略执行单次调度检查（适用于系统计划任务）
python run.py tick
```

### 3. 环境变量配置（跨平台通用）
复制 `.env.example` 为 `.env` 或直接导出环境变量：
```bash
BRIEFING_LLM_API_KEY=your-openai-compatible-api-key
BRIEFING_SMTP_CODE=your-smtp-auth-code
```

---

## 五、安全与隐私声明

- 本地控制台严格绑定回环地址 `127.0.0.1`，并校验跨站 `Origin` 请求头，禁止局域网或公网暴露。
- 静态资源路由实施严格路径归一化与目录越界拦截，返回 `X-Content-Type-Options: nosniff`。
- 私密待办仅在本机内存解析和拼装，不进入任何外部大模型请求载荷。
- 开源仓库不包含任何密钥、数据库、历史缓存或真实用户邮箱数据。

---

## 六、著作权与开源许可

- **软件全称与版本**：今日邸报多语种智能采编分发系统 V1.0
- **共同作者 / 维护者**：[@hhx79](https://github.com/hhx79)、[@M0t1sO-0](https://github.com/M0t1sO-0)
- **开发完成日期**：2026-12-22 ｜ **首次公开发表日期**：2026-12-23
- **开源协议**：本项目采用 [MIT License](LICENSE) 开源发布，详见 [NOTICE](NOTICE) 权属声明及 [docs/SOFTWARE_MANUAL.md](docs/SOFTWARE_MANUAL.md)。开源许可不代表著作权人放弃软件著作权。
