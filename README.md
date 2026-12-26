# BiliLuckyBot

**B站自动抽奖助手 / Bilibili automatic lottery bot**：哔哩哔哩抽奖参与工具，自动获取 UP 主（如“互动抽奖娘”）的抽奖合集动态，分类提取转发抽奖、互动抽奖等链接，自动参与。

## 功能

- 自动获取 UP 主动态（支持去重）
- 分类提取：转发抽奖、充电抽奖、预约抽奖、互动抽奖
- 智能解析抽奖要求（关注/转发/评论/点赞）
- 网络异常重试、风控/Cookie 失效停止任务，抽奖动作支持幂等跳过已完成步骤
- 完整操作日志（JSON Lines 格式）
- 中奖检测与 Server 酱推送
- Cookie 有效性检查与自动刷新
- 自动发现潜在抽奖聚合账号
- 批量清理旧动态
- 账号行为模拟：按兴趣画像自然浏览并低频点赞、投币、收藏、评论、关注、转发
- 行为预览、dry-run、每日配额、幂等与风控熔断
- Docker Compose 内置定时调度

## 快速部署（Docker Compose）

只需要 Docker 和 Docker Compose v2，不再需要青龙面板。

### 1. 首次启动

```bash
chmod +x deploy.sh

# 首次运行会生成 data/config.py 并提示编辑
./deploy.sh

# 编辑配置：至少填写 TARGET_UID、TARGET_UIDS /
# FLAT_FORWARD_UIDS、SERVERCHAN_SCKEY 等
nano data/config.py

# 重新执行，构建镜像并后台启动
./deploy.sh
```

如果项目根目录已经有 `config.py`，`./deploy.sh` 会自动复制到 `data/config.py`；已有的 `credential.json`、`state.db`、`participated.json`、`dynamics/` 等数据也会自动迁移到 `data/`，不会覆盖 `data/` 中已有文件。

> 从青龙面板迁移前，请先停用青龙中的旧任务，避免两套程序同时操作同一账号和状态文件。

### 2. 扫码登录

```bash
docker compose exec lottery python login_qrcode.py
```

打开终端打印的“登录链接”，用哔哩哔哩 App 扫码登录；二维码也会保存到 `data/qrcode.png`。登录成功后凭证保存到 `data/credential.json`，之后自动刷新，无需再次登录。

已有完整 `credential.json` 的迁移用户无需重新扫码。

### 3. 内置定时任务

容器启动后会自动按以下计划执行（时区 `Asia/Shanghai`）：

| 任务 | 时间 | 内容 |
|------|------|------|
| `check-cookie` | 每天 14:50 | 检查 Cookie，失效时通过 Server 酱推送 |
| `run` | 每天 10:00 | 爬取目标动态并自动参与抽奖 |
| `check-lottery` | 每天 09:00、21:00 | 检测中奖通知并推送 |
| `follow` | 每天 12:00 | 扫描关注流中的抽奖并参与 |
| `clean` | 每月 1 日 03:00 | 分批清理 90 天前的旧转发，每批 50 条直到清完 |
| `maintenance` | 每月 1 日 04:00 | 清理旧日志、行为库过期明细并压缩 SQLite 数据库 |

账号行为模拟不再使用固定时间任务，而是每天在 08:00–23:30 内动态安排 2–4 次、每次约 8–20 分钟的会话，并避开固定抽奖任务前后 25 分钟；固定抽奖任务始终优先执行。

推送依赖 `SERVERCHAN_SCKEY`：

- `check-lottery` 检测到新的中奖通知后通过 Server 酱推送，已推送的不会重复推送；通知匹配会排除“未中奖”等否定表达，并要求弱关键词带上抽奖上下文。
- `check-cookie` 在 Cookie 失效时通过 Server 酱提醒重新扫码。
- 定时任务以非零退出码结束时，会通过 Server 酱推送失败告警（需配置 `SERVERCHAN_SCKEY`）。

如果不需要关注流或清理任务，可以在 `deploy.sh` 前设置环境变量：

```bash
BILI_DISABLE_JOBS=follow ./deploy.sh
```

禁用行为模拟可使用 `BILI_DISABLE_JOBS=random-interact` 或 `BILI_DISABLE_JOBS=account-behavior`，也可以在 `data/config.py` 中设置 `BEHAVIOR_ENABLED = False`：

```bash
BILI_DISABLE_JOBS=account-behavior ./deploy.sh
```

只生成计划、不执行写操作进行预览：

```bash
BILI_BEHAVIOR_DRY_RUN=1 docker compose exec lottery python fetch.py behavior preview
```

### 4. 常用命令

```bash
# 查看实时日志
docker compose logs -f lottery

# 手动执行一次完整工作流
docker compose exec lottery python fetch.py run

# 手动执行中奖检测
docker compose exec lottery python fetch.py check-lottery

# 停止服务
docker compose down

# 重新构建并启动（更新代码后）
git pull && ./deploy.sh
```

### 数据目录

所有运行数据都保存在 `data/`：

```
data/
├── config.py            # 配置（不要提交到 git）
├── credential.json      # 登录凭证（自动刷新）
├── state.db             # 参与状态、游标、已发现来源
├── behavior.db          # 行为计划、画像、内容池、动作幂等与熔断
├── job_runs.json        # 最近定时任务运行记录（供 status 查看）
├── clean_checkpoint.json # 旧动态清理断点（清理完成后自动删除）
├── dynamics/            # 动态缓存和分类结果
├── logs/                # 每日操作日志（保留 7 天）
└── qrcode.png           # 最近一次登录二维码
```

备份时复制整个 `data/` 目录即可。

## 本地运行

本地开发仍可使用 `uv`，依赖以 `pyproject.toml` 和 `uv.lock` 为准；`requirements.txt` 已同步列出相同依赖供 pip 环境参考：

```bash
uv sync
cp config.py.example config.py
# 编辑 config.py
uv run python login_qrcode.py
uv run python fetch.py run
```

本地运行时数据默认保存在项目根目录；如果项目下存在 `data/config.py`（Docker 部署目录），会自动使用 `data/`。也可以通过 `BILI_LOTTERY_DATA_DIR` 显式指定数据目录（Docker 部署使用 `/app/data`）。

### 测试

开发依赖（pytest、pytest-cov）通过 `pyproject.toml` 的 dev 分组管理：

```bash
uv sync
uv run pytest
uv run pytest --cov=bilibili_lottery --cov-report=term-missing
```

GitHub Actions 会在 push 和 pull request 时自动运行同样的测试与覆盖率统计。

### 凭证注入与安全

除了 `credential.json`，还支持以下环境变量：

- `BILI_CREDENTIAL_FILE`：指定凭证文件路径（建议放在仓库目录之外）。
- `BILI_CREDENTIAL_JSON`：直接提供凭证 JSON 字符串；启用后不会把刷新后的凭证写回磁盘，仅在当前进程有效。
- `fetch.py status` 会检查凭证文件权限，权限过宽时提示执行 `chmod 600 credential.json`。

`./deploy.sh` 会把 `data/` 权限收紧为 `700`，并把 `data/config.py`、`data/credential.json` 调整为 `600`。程序不会把 Cookie 发送给 Bilibili 以外的服务；Server 酱推送内容不包含凭证。异常日志与状态库中的错误信息会先脱敏再输出或保存。

#### 防止误提交凭据

仓库提供本地 pre-commit 钩子和 CI 检查，用于拦截常见的 Cookie、Server 酱密钥及运行数据文件误提交。安装本地钩子：

```bash
bash scripts/install_hooks.sh
```

也可以在提交前手动检查全部已跟踪文件：

```bash
uv run python -m bilibili_lottery.secret_guard --tracked
```

真实 `config.py`、`credential.json`、`data/`、SQLite 数据库和日志已被 `.gitignore` 忽略。`.env`、`.env.*`（`.env.example` 除外）和 `*.log` 也会被忽略。不要为了“方便”使用 `git add -f` 强制添加这些文件。

如果曾经误提交或误推送密钥：

1. 立即重新扫码登录使旧 Cookie 失效，并在 Server 酱后台重置 `SERVERCHAN_SCKEY`。
2. 仅在新提交中删除文件不够，旧提交历史仍可被读取；需要使用 `git filter-repo` 等工具清理历史后强制推送，并通知协作者重新克隆。
3. 本地钩子只覆盖常见误操作，提交前仍应检查 `git diff --cached`；CI 只能在推送后发现问题。

## 配置说明

完整配置项见 `config.py.example`。常用项：

```python
# 主目标 UP 主 UID
TARGET_UID = 3546776042736296

# 额外汇总账号 UID
TARGET_UIDS = [100680137]

# 平铺转发模式账号：正文中直接包含其他抽奖动态链接
FLAT_FORWARD_UIDS = [100680137]

# 动态最大时效（小时），默认 168（7 天）
MAX_DYNAMIC_AGE_HOURS = 168

# 每次 run 最多处理多少条待参与抽奖（按发现时间从新到旧）
# 未处理完的候选会保留在状态库中，下轮继续；默认 100
MAX_DYNAMICS_TO_PROCESS = 100

# Server 酱推送，留空不推送
SERVERCHAN_SCKEY = ""

# 关注流扫描排除的作者 UID
EXCLUDE_UIDS = []
```

### 账号行为模拟配置

所有行为配置均有内置默认值，现有 `config.py` 无需修改即可运行；完整示例见 `config.py.example`：

- `BEHAVIOR_ENABLED`：默认 `True`，设为 `False` 关闭行为模拟。
- `BEHAVIOR_INTEREST_KEYWORDS` / `BEHAVIOR_INTEREST_TIDS` / `BEHAVIOR_INTEREST_UPS`：显式兴趣关键词、分区与 UP 主。
- `BEHAVIOR_EXCLUDE_KEYWORDS` / `BEHAVIOR_EXCLUDE_UPS`：额外排除内容与作者。
- `BEHAVIOR_ACTIONS`：允许动作集合，默认 `like`、`coin`、`favorite`、`comment`、`repost`、`follow`。
- `BEHAVIOR_DAILY_LIMITS`：下调每日上限，只能低于默认值，`0` 可关闭动作；`coin` 按硬币枚数计。
- `BEHAVIOR_REPOST_DAILY`：每天固定转发几条非抽奖动态，默认 `2`，不能超过 `BEHAVIOR_DAILY_LIMITS["repost"]`。
- `BEHAVIOR_MIN_COIN_RESERVE`：投币后保留的最低硬币数，默认 `10`。
- `BEHAVIOR_WATCH_HISTORY`：是否上报观看进度，默认 `True`。

行为引擎每天在活跃时段安排会话，优先根据历史、关注、收藏与显式配置消费内容；画像信号少于 10 时进入冷启动，只浏览与点赞。每日外部 API 调用上限为 120 次、单会话 60 次，写操作单次尝试且通过 `action_log` 幂等去重，不确定结果不会自动重试。遇到登录失效、风控/限流或连续失败会持久化熔断并保守停止。

手动填写凭证时使用 `CREDENTIAL` 字典；推荐始终使用扫码登录生成 `credential.json`，并保留自动刷新令牌。

## 常用命令（CLI）

```bash
# 扫码登录
python login_qrcode.py

# 完整工作流：获取动态 → 分类 → 参与抽奖
python fetch.py run

# 仅获取指定 UID 的动态
python fetch.py fetch <uid>

# 检测中奖通知并推送
python fetch.py check-lottery

# 检查 Cookie 有效性
python fetch.py check-cookie

# 查看配置、凭证安全、抽奖状态、最近任务与下次计划（离线，不受运行锁阻塞）
python fetch.py status

# 迁移旧版 participated.json / crawled_ids.json 到 state.db（先预览，确认后归档旧文件）
python fetch.py migrate
python fetch.py migrate --confirm

# 清理旧日志、行为库过期明细并压缩 SQLite 数据库
python fetch.py maintenance

# 扫描关注流并参与
python fetch.py follow

# 生成或查看行为计划（仅本地数据库）
python fetch.py behavior plan [--date YYYY-MM-DD]

# 预览下一次行为会话（不执行任何写接口）
python fetch.py behavior preview

# 查看今日计划、剩余配额、最近动作、API 调用与熔断状态
python fetch.py behavior status

# 执行调度器指定的行为会话
python fetch.py behavior run-session --session-id <id>

# 立即执行一次行为会话（兼容入口，可选浏览数量上限）
python fetch.py random [N]

# 预览 90 天前的旧转发（一次性扫描，确认后每批最多删除 50 条）
python fetch.py clean --days 90

# 清理 90 天前的旧转发（分批限速删除，直到全部完成）
python fetch.py clean --days 90 --confirm

# 清理所有类型的旧动态
python fetch.py clean --days 90 --all --confirm

# 自动发现潜在聚合账号
python fetch.py discover

# 查看/启用/忽略候选来源
python fetch.py sources
python fetch.py sources enable <uid>
python fetch.py sources ignore <uid>
```

## 工作流程

```
1. 获取动态
   └─ 通过来源适配器获取目标账号与关注流的动态

2. 分类提取
   └─ 解析 opus 正文、专栏页面，提取具体抽奖链接
   └─ 平铺账号过滤内部合集/充电跳转链接

3. 去重判断
   └─ state.db 记录已参与、失败次数和来源游标
   └─ 已参与的永久跳过，失败项有限重试

4. 自动参与
   └─ 解析抽奖要求（关注/转发/评论/点赞）
   └─ 按需执行操作，失败重试 3 次，随机延迟 2-5 秒

5. 推送与日志
   └─ check-lottery / check-cookie 通过 Server 酱推送
   └─ logs/YYYY-MM-DD.log 记录日志，保留 7 天
```

## 注意事项

- 凭证信息仅本地和你的服务器使用，不会上传；不要提交 `data/` 或 `config.py`。
- 行为模拟产生的 `behavior.db`、日志和预览不会输出 Cookie/Token；预览与 `BILI_BEHAVIOR_DRY_RUN=1` 不调用写接口。
- 建议保持合理的任务间隔，避免频繁写操作触发风控；遇到风控或登录失效请先处理后再恢复运行。旧动态清理中断后会保留 `clean_checkpoint.json`，同账号重新运行相同清理命令会直接续删剩余条目而不再重新扫描。
- Cookie 约 30 天有效；`credential.json` 包含刷新令牌时会自动续期，失效时按推送提醒重新扫码。
- `participated.json` 和 `crawled_ids.json` 是旧版状态文件；程序会自动导入 `state.db`，建议运行一次 `python fetch.py migrate --confirm` 归档旧文件，避免长期保留双份状态。
- 首次更换运行环境后，建议先手动执行 `docker compose exec lottery python fetch.py check-cookie` 验证登录状态。

## 开源协议

本项目采用 [MIT License](LICENSE) 开源。
