![BiliKoi · 锦鲤跃出水面，游向一张抽奖券](docs/assets/bilikoi.png)

# BiliKoi · B 站抽奖助手

**让好运游过来。** 订阅常看的抽奖合集，自动整理参与条件和进度，开奖后通过 Server 酱接收提醒。

[![CI](https://github.com/Echolaris/BiliKoi/actions/workflows/ci.yml/badge.svg)](https://github.com/Echolaris/BiliKoi/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-19658b)](pyproject.toml)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose-19658b)](docker-compose.yml)
[![MIT](https://img.shields.io/badge/License-MIT-d95723)](LICENSE)

[首次试用](#首次试用) · [定时运行](#定时运行) · [配置示例](config.py.example) · [完整手册](docs/GUIDE.md) · [命令速查](docs/GUIDE.md#命令速查)

BiliKoi is a self-hosted Bilibili lottery assistant for discovering giveaways, tracking entries and receiving win notifications.

| 你关心的事 | BiliKoi 怎么处理 |
| --- | --- |
| 今天有哪些抽奖？ | 从指定 UP 主和关注流收集动态，识别转发、互动、预约和充电抽奖。 |
| 哪些已经参加过？ | 解析关注、转发、评论和点赞要求，按步骤记录进度，重试时跳过已完成的动作。 |
| 开奖消息在哪？ | 检查通知和私信中的中奖线索，可选推送到 Server 酱。最终结果以原通知为准。 |

## 首次试用

准备好 Git 和 Docker Compose v2 或以上版本。下面使用一次性容器，只获取指定 UP 主的动态并分类，**不启动调度器，也不会自动参与抽奖**。

```bash
git clone https://github.com/Echolaris/BiliKoi.git
cd BiliKoi
mkdir -p data
cp -n config.py.example data/config.py
export PUID="$(id -u)" PGID="$(id -g)"
docker compose build lottery
docker compose run --rm lottery python login_qrcode.py
```

用哔哩哔哩 App 扫码。二维码和登录凭证保存在本机 `data/` 目录，请勿分享或提交。把下面的 `123456` 换成你想查看的 UP 主 UID。

```bash
docker compose run --rm lottery python fetch.py fetch 123456
docker compose run --rm lottery python fetch.py status
```

运行一段时间后，用 `status` 可以离线查看参与记录和待重试任务。以下是使用本地示例数据得到的输出节选。

```text
=== 抽奖状态 ===
已参与: 12  失败待重试: 1  失败已耗尽: 0  已跳过: 0
候选来源: candidate=0 enabled=0 ignored=0  来源游标: 0
```

## 定时运行

> [!IMPORTANT]
> 直接运行 `./deploy.sh` 会启动定时任务。默认配置会自动参与抽奖、扫描关注流，并启用可能点赞、投币、评论、转发或关注的行为模拟。每月还会自动删除 90 天前的旧转发，范围不限于抽奖记录。

初次部署建议先只开通知检查和本地维护。在仓库根目录的 `.env` 中加入下面这行。如果已配置该变量，请合并已有禁用项。

```dotenv
BILI_DISABLE_JOBS=run,follow,clean,account-behavior
```

在 `data/config.py` 中填写 `TARGET_UID`，需要推送时再填 `SERVERCHAN_SCKEY`。确认设置后启动服务。

```bash
./deploy.sh
docker compose exec lottery python fetch.py status
```

想自动参与指定 UP 主的抽奖时，从禁用列表中移除 `run`，再执行 `./deploy.sh`。默认每天北京时间 10:00 执行。其他任务可在[调度说明](docs/GUIDE.md#3-内置定时任务)中查看。

## 从 BiliLuckyBot 升级

在原目录更新 Git 远端即可，已有的 `data/`、Compose 服务名 `lottery` 和 Python 模块名 `bilibili_lottery` 保持不变。更新前先备份数据并检查任务开关。

```bash
git remote set-url origin https://github.com/Echolaris/BiliKoi.git
git pull --ff-only
```

使用 SSH 的仓库可将远端设为 `git@github.com:Echolaris/BiliKoi.git`。按原部署方式重建服务即可。

[本地开发与测试](docs/GUIDE.md#本地运行) · [反馈问题](https://github.com/Echolaris/BiliKoi/issues) · [MIT License](LICENSE)
