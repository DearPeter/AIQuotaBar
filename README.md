# AIQuotaBar（额度条）— macOS 菜单栏额度监控

macOS 菜单栏实时显示各家 AI 服务的额度与余额，纯原生实现，**零第三方 Python 依赖**（系统 Python 3 + PyObjC，macOS 自带）。

![平台](https://img.shields.io/badge/macOS-12%2B-blue) ![依赖](https://img.shields.io/badge/dependencies-none-green) ![license](https://img.shields.io/badge/license-MIT-lightgrey)

---

## 功能

| 提供方 | 展示内容 | 数据来源 |
|---|---|---|
| **DeepSeek** | 余额（充值 / 赠送拆分，¥） | `GET https://api.deepseek.com/user/balance` |
| **百炼 Bailian** | 5 小时 / 本周 / 本月 三个窗口的已用% + 重置时间 | 控制台网关 `bailian-cs.console.aliyun.com`，回退 `bl usage token-plan` |
| **MiniMax** | 5 小时额度 % + 重置时间 | `GET api.minimaxi.com/v1/api/openplatform/coding_plan/remains` |
| **MiniMax** | 本周额度 % + 重置时间 | 同上（`current_weekly_remaining_percent`） |
| **MiniMax** | 积分余额（赠送 / 订阅 / 充值分桶）+ 到期日 | `GET www.minimaxi.com/backend/account/token_plan_credit`（需网页登录态） |

菜单栏图标模式下也可用摘要行，例如 `MM96·W49·积分24.7k`（设置 → 显示模式可切换「图标 / 图标+文字 / 文字」）。

---

## 安装

```bash
./build_app.sh                 # 构建 build/AIQuotaBar.app
./install.sh                   # 装到 /Applications + 注册开机自启
./install.sh ~/Applications    # 或装到用户目录（不需要管理员权限）
./uninstall.sh                 # 卸载（保留配置与日志）
```

> `install.sh` 会把 LaunchAgent 的 `ProgramArguments` 指向**实际安装路径**，并同步
> `tools/refresh_minimax_cookie.py` 到 `~/Library/Application Support/AIQuotaBar/`。

---

## 首次配置

配置文件：`~/Library/Application Support/AIQuotaBar/config.json`（权限 0600）。

1. **DeepSeek** — 菜单 → 设置 → 填 API Key（[platform.deepseek.com](https://platform.deepseek.com) → API Keys）。
2. **百炼** — 终端执行一次 `bl auth login --console` 完成浏览器授权登录，之后应用自动直连控制台查询。
3. **MiniMax** — API Key 留空时自动回退读取 `~/.mmx/config.json`（`mmx` CLI 已配置即可直接用，区域 cn）。
4. **MiniMax 积分** — 无需手动配置：应用会尝试从本机 Chrome / Edge / Brave 的 Cookies 库读取
   `platform.minimax.cn` 的 `_token` / `_sid`，拼成 Cookie 查询积分接口。

### MiniMax 积分的权限限制（重要）

macOS 会拦截 GUI App 读取浏览器目录，应用自身常常拿不到 Cookies：

```
credit: listdir .../Google/Chrome err [Errno 1] Operation not permitted
```

三种解决方式，任选其一：

| 方式 | 操作 | 适用 |
|---|---|---|
| 给 App 完全磁盘访问 | 系统设置 → 隐私与安全性 → 完全磁盘访问 → 添加 AIQuotaBar | 长期最省心，每次刷新自动跟随登录态 |
| 手动刷新脚本 | `python3 "$HOME/Library/Application Support/AIQuotaBar/refresh_minimax_cookie.py"` 然后 `killall AIQuotaBar && open -a AIQuotaBar` | 终端已有完全磁盘访问时 |
| 设置页粘贴 Cookie | 设置 → 积分 Cookie | 兜底 |

---

## 换 MiniMax API Key 时要同步的三处

| 位置 | 用途 |
|---|---|
| `~/.dsh/.credentials.yaml` → `MINIMAX_CN_API_KEY` | DSH 自身的模型调用 |
| `~/Library/Application Support/AIQuotaBar/config.json` → `minimax.apiKey` | 本应用的额度查询 |
| `~/.mmx/config.json` → `api_key` | `mmx` CLI |

三处必须一致，否则会出现「DSH 能用但菜单栏查不到」的情况（服务端对失效 key 一律返回 `invalid api key`，看起来像「Cookie 丢失」）。

---

## 百炼套餐计量口径

百炼个人套餐同时存在两种计量口径，应用**两种都支持**并自动选择可用的一种：

| 口径 | 字段 | 说明 |
|---|---|---|
| 滚动窗口 | `per5HourPercentage` / `per1WeekPercentage` | 5 小时 / 7 天滚动限额 |
| **按月（新）** | `per1MonthPercentage` / `per1MonthResetTime` | 月度限额，到期重置 |

> ⚠️ `bl usage token-plan` **只认滚动窗口字段**；按月计量的套餐会返回空 `{}`（表现为「套餐无额度数据」，
> 尽管账户明明有额度）。因此本应用改为**直连控制台网关**并通用解析所有 `per*Percentage` 窗口，
> 仅在控制台不可用时才回退到 CLI。

---

## 数据接口速览

| 数据 | 接口 |
|---|---|
| DeepSeek 余额 | `GET https://api.deepseek.com/user/balance` |
| 百炼 Token Plan | `GET https://bailian-cs.console.aliyun.com/cli/api.json`（读 `~/.bailian` 登录态）<br>回退：`bl usage token-plan --output json` |
| MiniMax Token Plan | `GET https://api.minimaxi.com/v1/api/openplatform/coding_plan/remains`（cn） |
| MiniMax 积分 | `GET https://www.minimaxi.com/backend/account/token_plan_credit`（需 Cookie） |

---

## 开发

```bash
python3 test_logic.py        # 离线单元测试（mock HTTP/CLI，13 项断言）
python3 app.py --check      # 命令行抓一次全量数据，JSON 输出
```

### 目录结构

```
AIQuotaBar/
├── app.py                        # 主程序（菜单栏 UI + 四个 provider 的抓取与解析）
├── launcher.c                    # Mach-O 启动器：让 NSBundle.mainBundle() 指向本 App
├── Info.plist.j2                 # App bundle 元数据模板
├── build_app.sh                  # 编译 → build/AIQuotaBar.app
├── install.sh / uninstall.sh     # 安装 / 卸载 + LaunchAgent 注册
├── test_logic.py                 # 离线单元测试
├── tools/
│   └── refresh_minimax_cookie.py # 从浏览器导出 MiniMax 登录态到配置
└── .gitignore
```

`app.py` 是**单文件发布形态**（运行时被复制进 App bundle 的 `Resources/`），因此不拆分模块，
以保证「构建产物 == 仓库源码」这一可验证性。

### 安全性

- 日志写入前统一脱敏：`sk-***`，且 `api_key` / `cookie` / `token` / `access_token` / `refresh_token` 字段打码；日志文件权限 600。
- 配置 `config.json` 权限 600，存放在 `~/Library/Application Support/AIQuotaBar/`。
- `config.json`、`*.log`、`snapshot.json` 均已在 `.gitignore` 中排除，**不进入版本库**。

---

## 已知限制

- MiniMax 积分依赖网页登录态，**没有公开 API**；Key 调用积分接口一律返回 `current_credits_balance: 0`。
- 百炼需 `bl auth login --console` 授权；控制台登录态过期时需要重新授权。
- 应用为 **LSUIElement**（无 Dock 图标），设置入口在菜单栏图标右键菜单。
