#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
chmod +x .githooks/pre-commit scripts/install_hooks.sh
git config core.hooksPath .githooks
echo "已安装 pre-commit 凭据检查钩子（仅当前仓库生效）。"
