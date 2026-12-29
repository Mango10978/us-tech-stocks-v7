#!/usr/bin/env python3
"""补跑因 VM 替换丢失定时器而错过的每日更新。

systemd timer 的 Persistent 时间戳存在 /var/lib/systemd/timers，
VM 替换后连同 unit 一起丢失，重新安装后不会补跑错过的时点。
本脚本在 install-systemd.sh 末尾后台运行：找出最近 18 小时内
已过时点、输出文件还没更新、且未补跑过的每日任务，按原顺序
逐个启动对应 service（脚本自身会跳过美股休市日）。
"""
import argparse
import datetime
import fcntl
import json
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
BJ = ZoneInfo("Asia/Shanghai")
STAMP = BASE / ".catchup_stamp.json"
LOCK = BASE / ".catchup.lock"

# (service, 输出文件, [(星期 Mon=0, 时, 分), ...])  与 systemd/*.timer 一致
JOBS = [
    ("stock-web-backtest", "backtest.json", [(d, 6, 30) for d in range(1, 6)]),
    ("stock-web-analyst", "analyst_targets.json", [(d, 6, 40) for d in range(1, 6)]),
    ("stock-web-extra", "extra_data.json", [(d, 6, 50) for d in range(1, 6)]),
    ("stock-web-universe", "universe.json", [(d, 6, 55) for d in range(1, 6)]),
    ("stock-web-scores", "scores.json", [(d, 7, 0) for d in range(1, 6)]),
    ("stock-web-ai-models", "ai_models.json", [(d, 7, 10) for d in range(1, 6)]),
    ("stock-web-indicators", "indicators.json", [(d, 7, 5) for d in range(1, 6)]),
    ("stock-web-fundamentals", "fundamentals.json", [(d, 7, 30) for d in range(1, 6)]),
    ("stock-web-finnhub-extra", "finnhub_extra.json", [(d, 7, 40) for d in range(1, 6)]),
    ("stock-web-cf-ai", "cf_ai.json", [(d, 7, 50) for d in range(1, 6)]),
    ("stock-web-darkpool-gex", "darkpool_gex.json",
     [(d, 21, 0) for d in range(0, 5)] + [(d, 23, 30) for d in range(0, 5)]
     + [(d, 2, 0) for d in range(1, 6)]),
]


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [catchup] {msg}"
    print(line, flush=True)
    try:
        with open(BASE / "update.log", "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def last_slot(slots, now):
    best = None
    for back in range(0, 4):
        day = (now - datetime.timedelta(days=back)).date()
        for weekday, hh, mm in slots:
            if day.weekday() != weekday:
                continue
            slot = datetime.datetime(day.year, day.month, day.day, hh, mm, tzinfo=BJ)
            if slot <= now and (best is None or slot > best):
                best = slot
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    lock_f = open(LOCK, "w")
    try:
        fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another catchup is running, skip")
        return 0

    now = datetime.datetime.now(BJ)
    try:
        stamp = json.loads(STAMP.read_text())
    except (OSError, ValueError):
        stamp = {}

    due = []
    for service, outfile, slots in JOBS:
        slot = last_slot(slots, now)
        if slot is None or now - slot > datetime.timedelta(hours=18):
            continue
        key = f"{service}@{slot.isoformat()}"
        if key in stamp:
            continue
        out = BASE / outfile
        mtime = (datetime.datetime.fromtimestamp(out.stat().st_mtime, BJ)
                 if out.exists() else None)
        if mtime is not None and mtime >= slot:
            continue
        due.append((slot, service, key))

    if not due:
        log("no missed daily update")
        return 0

    for slot, service, key in sorted(due):
        if args.dry_run:
            log(f"dry-run: would start {service} (missed {slot:%Y-%m-%d %H:%M})")
            continue
        log(f"starting {service} (missed {slot:%Y-%m-%d %H:%M})")
        stamp[key] = now.isoformat(timespec="seconds")
        # 先记账再启动，避免启动失败时每小时重复补跑同一时点
        STAMP.write_text(json.dumps(stamp, ensure_ascii=False, indent=1))
        r = subprocess.run(["systemctl", "start", f"{service}.service"],
                           capture_output=True, text=True, timeout=1200)
        log(f"{service} exit={r.returncode}"
            + (f" {r.stderr.strip()[:200]}" if r.returncode else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
