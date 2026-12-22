#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
umask 077

if ! command -v docker >/dev/null 2>&1; then
    echo "未检测到 Docker，请先安装 Docker Engine 或 Docker Desktop"
    exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
    echo "未检测到 Docker Compose v2，请先安装 docker-compose-plugin"
    exit 1
fi

if [ ! -f data/config.py ]; then
    mkdir -p data
    if [ -f config.py ]; then
        cp -p config.py data/config.py
        echo "已复制根目录 config.py 到 data/config.py"
    else
        cp -p config.py.example data/config.py
        echo "首次部署：请编辑 data/config.py 填写配置，然后重新运行 ./deploy.sh"
        exit 1
    fi
fi

mkdir -p data

# 迁移原有数据文件，仅在 data 目录中不存在对应文件时复制
for file in credential.json state.db state.db-wal state.db-shm \
            participated.json crawled_ids.json notified_winnings.json; do
    if [ -f "$file" ] && [ ! -e "data/$file" ]; then
        cp -p "$file" "data/$file"
    fi
done
if [ -d dynamics ] && [ ! -d data/dynamics ]; then
    cp -a dynamics data/dynamics
fi

chmod 700 data
if [ -f data/config.py ]; then
    chmod 600 data/config.py
fi
if [ -f data/credential.json ]; then
    chmod 600 data/credential.json
fi

if [ ! -f data/config.py ] || grep -q "your_sessdata_here" data/config.py; then
    echo "提示：data/config.py 中仍是示例配置，请确认 TARGET_UID、SERVERCHAN_SCKEY 和凭证已填写"
fi

export PUID="$(id -u)"
export PGID="$(id -g)"

echo "正在构建并启动 bilibili-lottery..."
docker compose up -d --build

echo
echo "部署完成。常用命令："
echo "  查看日志: docker compose logs -f lottery"
echo "  扫码登录: docker compose exec lottery python login_qrcode.py"
echo "  停止服务: docker compose down"
echo "  更新重部署: git pull && ./deploy.sh"
echo "  启用防误提交: bash scripts/install_hooks.sh"
