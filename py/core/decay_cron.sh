#!/usr/bin/env bash
# 定时衰减入口。脚本自己定位项目根目录，crontab 里不用写死路径。
#
#   chmod +x core/decay_cron.sh
#   crontab -e
#   */5 * * * * /绝对路径/dafeiyu-emotion/core/decay_cron.sh

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

mkdir -p db
python3 -m core.emotion decay >> db/decay.log 2>&1
