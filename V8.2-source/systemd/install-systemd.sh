#!/bin/sh
# Reinstall after VM replacement: canonical units live in ~/workspace/stock-web/systemd/
set -e
cp /home/hatch/workspace/stock-web/systemd/stock-web-prices.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-prices.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-darkpool-gex.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-darkpool-gex.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-backtest.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-backtest.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-analyst.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-analyst.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-extra.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-extra.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-ai-models.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-ai-models.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-universe.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-universe.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-scores.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-scores.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-security.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-security.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-indicators.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-indicators.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-fundamentals.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-fundamentals.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-finnhub-extra.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-finnhub-extra.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-cf-ai.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-cf-ai.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-edgar.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-edgar.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-public-data.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-public-data.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-private.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-private.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-massive-daily.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-massive-daily.timer /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-fred-macro.service /etc/systemd/system/
cp /home/hatch/workspace/stock-web/systemd/stock-web-fred-macro.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now stock-web-prices.timer
systemctl enable --now stock-web-darkpool-gex.timer
systemctl enable --now stock-web-backtest.timer
systemctl enable --now stock-web-analyst.timer
systemctl enable --now stock-web-extra.timer
systemctl enable --now stock-web-ai-models.timer
systemctl enable --now stock-web-universe.timer
systemctl enable --now stock-web-scores.timer
systemctl enable --now stock-web-security.timer
systemctl enable --now stock-web-indicators.timer
systemctl enable --now stock-web-fundamentals.timer
systemctl enable --now stock-web-finnhub-extra.timer
systemctl enable --now stock-web-cf-ai.timer
systemctl enable --now stock-web-edgar.timer
# stock-web-public-data.timer 已按用户要求停用（2026-12-27），勿自动启用；恢复需用户确认
systemctl disable --now stock-web-public-data.timer || true
# stock-web-private.timer 已按用户要求暂停发布（2026-12-28），勿自动启用；恢复需用户确认。价格校准后台（stock-web-prices.timer）保留。
systemctl disable --now stock-web-private.timer || true
systemctl enable --now stock-web-massive-daily.timer
systemctl enable --now stock-web-fred-macro.timer
systemctl list-timers stock-web-prices.timer stock-web-darkpool-gex.timer stock-web-backtest.timer stock-web-analyst.timer stock-web-extra.timer stock-web-ai-models.timer stock-web-universe.timer stock-web-scores.timer stock-web-security.timer stock-web-indicators.timer --no-pager
# VM 替换会连 Persistent 时间戳一起丢，错过的每日时点不会自动补跑；
# 后台补跑最近 18 小时内错过且输出未更新的任务（休市日脚本自身跳过）。
nohup /usr/bin/python3 /home/hatch/workspace/stock-web/catchup_missed.py >/dev/null 2>&1 &
