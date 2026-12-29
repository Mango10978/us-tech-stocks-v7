#!/usr/bin/env python3
"""分批发布到 Litehost（2026-12-25 用户要求“分批”）。

实测结论：Litehost `update_project_files` 是**全量替换**——只发子集会把
项目里其它文件删掉（2026-12-25 对数据项目实测：只发 index.html 后
universe.json/symbols.json 变 404，随即全量恢复）。所以同项目内不能拆
多批，分批只能按项目拆：

- 批次1 主站项目 us-tech-stocks：index.html + 主站 JSON（gzip+base64 包装，
  清单见 security_monitor.FILES，含 data_sources.json 数据源健康清单——
  数据批已近上限，故放主批，gzip 后约2KB）
- 批次2 数据项目 us-tech-stocks-data：index.html + universe/symbols/
  universe_indicators/fundamentals/api/finnhub_extra/cf_ai.json

规范：
- 每批 payload（--arguments-json 单参数）控制在 MAX_PAYLOAD=110KB 内
  （平台/OS 单参数上限约128KB，留余量）。
- 超限先自动瘦身（数据批：代码目录名称逐级截短，仅发布副本，本地保留
  完整版）；仍超限则跳过该批并记日志，线上旧版保持可用，不整批失败——
  另一批照常发布。
- 发布失败自动重试一次；重试仍失败抛错，线上旧版不受影响（全量替换
  只在成功时生效）。
- 文件锁串行化所有发布，防止多个 timer 并发发布互相覆盖/批准卡堆积。
- 每批大小与结果写入 security.log（同时 print 到 stdout 供 update.log）。
- 主站发布前重算 CSP 哈希、成功后同步完整性清单（security_monitor）。

所有 updater 的 publish() 统一委托本模块。CLI：
  python3 publish_lib.py --dry-run   # 只算各批大小不发布
  python3 publish_lib.py --main      # 只发主站批
  python3 publish_lib.py --data      # 只发数据批
  python3 publish_lib.py --all       # 两批都发（一批失败另一批继续）
"""
import argparse, base64, datetime, fcntl, gzip, json, pathlib, re, subprocess, sys, time
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
MAIN_PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
DATA_CONFIG = BASE / "universe_config.json"
DATA_SLUG = "us-tech-stocks-data"
MAX_PAYLOAD = 118_000          # 每批上限（平台单参数约128KB，留10KB余量；2026-12-27指标文件加入后主站约116KB）
LOG = BASE / "security.log"
LOCK = BASE / ".publish.lock"
BJ = ZoneInfo("Asia/Shanghai")

DATA_INDEX = ("<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
              "<title>美股分析数据文件</title><body style=\"background:#000;color:#f5f5f7;"
              "font-family:sans-serif;padding:20px\">这是 https://us-tech-stocks.litepage.site "
              "的预置池与代码目录数据文件（universe.json / symbols.json，gzip+base64 包装，"
              "前端搜索时懒加载），不是独立页面。</body></html>")


class BatchTooLarge(RuntimeError):
    pass


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [publish] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _payload_bytes(args):
    return len(json.dumps(args, ensure_ascii=False).encode("utf-8"))


def _gz_wrap_text(text):
    gz = base64.b64encode(gzip.compress(text.encode("utf-8"), 9)).decode()
    return json.dumps({"gz": gz}, separators=(",", ":"))


# ---------- 批次构建 ----------

def build_main_files():
    """主站批：index.html 原文 + JSON 瘦身 gzip 包装（security_monitor._compact）。"""
    sys.path.insert(0, str(BASE))
    import security_monitor as sm
    sm.fix_csp()
    import public_filter as pf
    files = []
    for name in sm.FILES:
        p = BASE / name
        if p.exists():
            text = pf.public_text(name, p.read_text(encoding="utf-8"))
            files.append({"path": name,
                          "content": sm._compact(name, text)})
    return files


def _symbols_publish_text(name_len):
    """symbols.json 发布副本：名称截短到 name_len（本地完整版不动）。"""
    obj = json.loads((BASE / "symbols.json").read_text(encoding="utf-8"))
    rows = []
    for r in obj.get("rows") or []:
        parts = r.split("|")
        if len(parts) >= 2:
            parts[1] = parts[1][:name_len]
        rows.append("|".join(parts))
    obj = dict(obj, rows=rows)
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _universe_publish_text(name_len, spark_len):
    """universe.json 发布副本：名称/走势串截短（本地完整版不动）。"""
    import public_filter as pf
    obj = json.loads(pf.public_text("universe.json",
                      (BASE / "universe.json").read_text(encoding="utf-8")))
    rows = []
    for r in obj.get("rows") or []:
        r = list(r)
        if len(r) > 1 and isinstance(r[1], str):
            r[1] = r[1][:name_len]
        if len(r) > 16 and isinstance(r[16], str):
            r[16] = r[16][:spark_len]
        rows.append(r)
    return json.dumps(dict(obj, rows=rows), ensure_ascii=False,
                      separators=(",", ":"))


def build_data_files():
    """数据批：组合瘦身阶梯（symbols名称/universe名称/走势串）直到整批
    ≤110KB，尽量少伤搜索可读性；仅发布副本，本地保留完整版。"""
    sys.path.insert(0, str(BASE))
    cfg = {}
    if DATA_CONFIG.exists():
        try:
            cfg = json.loads(DATA_CONFIG.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    # (symbols名称, universe名称, 走势串长) 从无损到最瘦
    ladder = [(14, 15, 30), (12, 12, 24), (11, 12, 20), (11, 10, 16),
              (10, 10, 16), (9, 10, 12), (8, 8, 12), (6, 8, 8),
              (5, 6, 6), (4, 5, 4), (3, 4, 4), (3, 3, 4), (2, 3, 4)]
    files = None
    for sym_len, uni_len, spark_len in ladder:
        files = [{"path": "index.html", "content": DATA_INDEX},
                 {"path": "universe.json",
                  "content": _gz_wrap_text(_universe_publish_text(uni_len, spark_len))},
                 {"path": "symbols.json",
                  "content": _gz_wrap_text(_symbols_publish_text(sym_len))},
                 {"path": "universe_indicators.json",
                  "content": _gz_wrap_text(__import__("public_filter").public_text("universe_indicators.json", (BASE / "universe_indicators.json").read_text(encoding="utf-8"))) if (BASE / "universe_indicators.json").exists() else _gz_wrap_text("{}")},
                 {"path": "fundamentals.json",
                  "content": _gz_wrap_text(__import__("public_filter").public_text("fundamentals.json", (BASE / "fundamentals.json").read_text(encoding="utf-8"))) if (BASE / "fundamentals.json").exists() else _gz_wrap_text("{}")},
                 {"path": "api.json",
                  "content": _gz_wrap_text(__import__("public_filter").public_text("api.json", (BASE / "api.json").read_text(encoding="utf-8"))) if (BASE / "api.json").exists() else _gz_wrap_text("{}")},
                 {"path": "finnhub_extra.json",
                  "content": _gz_wrap_text(__import__("public_filter").public_text("finnhub_extra.json", (BASE / "finnhub_extra.json").read_text(encoding="utf-8"))) if (BASE / "finnhub_extra.json").exists() else _gz_wrap_text("{}")},
                 {"path": "edgar_fundamentals.json",
                  "content": _gz_wrap_text((BASE / "edgar_fundamentals.json").read_text(encoding="utf-8")) if (BASE / "edgar_fundamentals.json").exists() else _gz_wrap_text("{}")},
                 {"path": "cf_ai.json",
                  "content": _gz_wrap_text(__import__("public_filter").public_text("cf_ai.json", (BASE / "cf_ai.json").read_text(encoding="utf-8"))) if (BASE / "cf_ai.json").exists() else _gz_wrap_text("{}")}]
        size = _payload_bytes({"project_id": cfg.get("project_id") or "0" * 36,
                               "files": files})
        if size <= MAX_PAYLOAD:
            if (sym_len, uni_len, spark_len) != ladder[0]:
                log(f"data batch slimmed: symbols name<={sym_len}, universe "
                    f"name<={uni_len}/spark<={spark_len} -> {size} bytes")
            return files, cfg
    # 最瘦仍超限：返回最小版，由 _run_batch 判定跳过
    return files, cfg


# ---------- 批次执行 ----------

def _run_batch(label, cmd, args):
    """执行一批发布：超限跳过（抛 BatchTooLarge），失败重试一次。"""
    payload = json.dumps(args, ensure_ascii=False)
    size = len(payload.encode("utf-8"))
    names = ",".join(f["path"] for f in args.get("files") or [])
    if size > MAX_PAYLOAD:
        log(f"BATCH {label} SKIPPED too large: {size} bytes > {MAX_PAYLOAD} "
            f"files=[{names}]; live old version kept")
        raise BatchTooLarge(f"{label} batch {size} bytes > {MAX_PAYLOAD}")
    last_err = ""
    for attempt in (1, 2):
        try:
            # 批准等待+连接器排队可超240s（2026-12-27多次240s超时后
            # pending写入实际生效）；放宽到600s，超时不重试相同写入，
            # 避免 identical write pending 叠加，结果以线上哈希核对为准。
            r = subprocess.run([LITEHOST, cmd, "--arguments-json", payload],
                               capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            last_err = "litehost CLI timeout 600s (write may still be pending; verify live hash, do not retry identical)"
            log(f"BATCH {label} TIMEOUT attempt={attempt} size={size} bytes: {last_err}")
            break
        out = (r.stdout + r.stderr).strip()
        if r.returncode == 0 and '"isError":true' not in out.replace(" ", ""):
            log(f"BATCH {label} OK attempt={attempt} size={size} bytes files=[{names}]")
            return out[:400]
        last_err = out[:500]
        log(f"BATCH {label} FAIL attempt={attempt} size={size} bytes: {last_err[:200]}")
        if attempt == 1:
            time.sleep(5)
    raise RuntimeError(f"{label} publish failed after retry: {last_err}")


class _PublishLock:
    """串行化发布：等锁最多 900 秒，防并发覆盖与批准卡堆积。
    持锁方一次发布含重试最长约 2×240+5 秒，旧 180 秒上限必然在
    晨间多 updater 排队时超时报错（2026-12-26 00:08 lock timeout）。"""
    def __enter__(self):
        self.f = open(LOCK, "w")
        deadline = time.time() + 900
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.time() > deadline:
                    raise RuntimeError("publish lock timeout (another publish running)")
                time.sleep(2)

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def publish_main():
    """批次1：主站。成功后同步完整性清单。"""
    with _PublishLock():
        files = build_main_files()
        out = _run_batch("main", "update_project_files",
                         {"project_id": MAIN_PROJECT_ID, "files": files})
        sys.path.insert(0, str(BASE))
        import security_monitor as sm
        sm.update_manifest()
        return out


def publish_data():
    """批次2：数据项目。无 project_id 时首次 publish_site 建项目并存配置。"""
    with _PublishLock():
        files, cfg = build_data_files()
        if cfg.get("project_id"):
            return _run_batch("data", "update_project_files",
                              {"project_id": cfg["project_id"], "files": files})
        out = _run_batch("data", "publish_site",
                         {"title": "美股分析数据文件", "slug": DATA_SLUG, "files": files})
        r2 = subprocess.run([LITEHOST, "list_projects", "--arguments-json", "{}"],
                            capture_output=True, text=True, timeout=120)
        m = re.search(r'\\"id\\":\s*\\"([0-9a-f-]{36})\\",\s*\\"title\\":\s*\\"美股分析数据文件\\"',
                      r2.stdout)
        if m:
            cfg = {"project_id": m.group(1), "url": f"https://{DATA_SLUG}.litepage.site"}
            DATA_CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
            log(f"data project created: {cfg['url']} id={cfg['project_id']}")
        else:
            log("data project created but id not found in list_projects; check manually")
        return out


def publish_all():
    """两批都发：一批失败/跳过不影响另一批。返回 {label: ok/错误}。"""
    results = {}
    import publish_private
    for label, fn in (("main", publish_main), ("data", publish_data),
                      ("private", publish_private.publish_private)):
        try:
            fn()
            results[label] = "ok"
        except Exception as e:
            results[label] = f"{type(e).__name__}: {str(e)[:200]}"
            log(f"BATCH {label} not published: {results[label]}")
    return results


def dry_run():
    main_files = build_main_files()
    main_size = _payload_bytes({"project_id": MAIN_PROJECT_ID, "files": main_files})
    data_files, cfg = build_data_files()
    data_size = _payload_bytes({"project_id": cfg.get("project_id") or "0" * 36,
                                "files": data_files})
    for label, files, size in (("main", main_files, main_size),
                               ("data", data_files, data_size)):
        detail = ", ".join(f"{f['path']}={len(f['content'].encode())}B" for f in files)
        print(f"BATCH {label}: {size} bytes (limit {MAX_PAYLOAD}) [{detail}]")
    return main_size, data_size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--main", action="store_true")
    ap.add_argument("--data", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.dry_run:
        dry_run()
        return 0
    if a.all or not (a.main or a.data):
        results = publish_all()
        print(json.dumps(results, ensure_ascii=False))
        return 0 if all(v == "ok" for v in results.values()) else 1
    if a.main:
        publish_main()
    if a.data:
        publish_data()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
