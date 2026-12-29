#!/bin/sh
# 手动恢复：把本地可信文件集重新发布到 Litehost 同一 URL。
# 用法：sh ~/workspace/stock-web/restore.sh [备份文件名]
# 带参数时先用 backups/ 里的该版 index.html 覆盖本地再发布。
set -e
cd /home/hatch/workspace/stock-web
if [ -n "$1" ]; then
  cp "backups/$1" index.html
  echo "restored index.html from backups/$1"
fi
python3 security_monitor.py --fix-csp --update-manifest --publish
python3 security_monitor.py --check
