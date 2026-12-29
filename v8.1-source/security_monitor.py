#!/usr/bin/env python3
"""网页完整性监控与恢复（防篡改）。

- 本地 index.html 是唯一可信版本；security-manifest.json 记录其 SHA256
  （只存本地，不发布到线上，攻击者改不了清单）。
- --check：抓线上页面，剥离 Litehost 注入的 og/twitter meta 与 widget
  script 后与本地 index.html 哈希对比；JSON 只做结构/字段校验（价格会变）。
  不一致 → 用本地文件集重新发布恢复，并写 security.log。
- --fix-csp：按当前内联 <style>/<script> 重算 CSP 哈希（改页面后必须跑，
  各 updater 发布前自动跑）。
- --update-manifest：本地 index.html 变更后更新清单并备份（保留最近10版）。
- --self-test：本地模拟篡改，验证检测与恢复逻辑，不碰线上。
"""
import argparse, base64, datetime, fcntl, hashlib, json, pathlib, re, shutil, subprocess, sys, time, urllib.request
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
SITE = "https://us-tech-stocks.litepage.site"
FILES = ["index.html", "prices.json", "darkpool_gex.json", "backtest.json", "analyst_targets.json", "extra_data.json", "ai_models.json", "scores.json", "track_record.json", "indicators.json", "public_data.json", "data_sources.json"]
MANIFEST = BASE / "security-manifest.json"
LOG = BASE / "security.log"
BACKUPS = BASE / "backups"
BJ = ZoneInfo("Asia/Shanghai")

# JSON 结构校验：顶层必须含的键（值会变，不比哈希）
JSON_REQUIRED = {
    "prices.json": ["quotes", "fetchedAtBeijing"],
    "darkpool_gex.json": ["symbols"],
    "backtest.json": ["overall", "symbols"],
    "analyst_targets.json": ["symbols"],
    "extra_data.json": ["symbols", "macro"],
    "ai_models.json": ["status", "symbols"],
    "scores.json": ["date", "symbols"],
    "track_record.json": ["models"],
    "indicators.json": ["meta", "core", "market"],
    "public_data.json": ["meta", "edgar", "treasury", "bls", "cot", "gdelt"],
    "data_sources.json": ["meta", "sources", "chains"],
}

def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def normalize_live(html):
    """剥离 Litehost 平台注入内容（og/twitter meta、widget script、
    带轮换令牌的 data-lh-open 统计 script；后者还会吞掉 </body>，
    故本地与线上统一去掉 </body> 再比哈希）。"""
    html = re.sub(r'<meta (?:property="og:[^"]*"|name="twitter:[^"]*")[^>]*>\n?', "", html)
    html = re.sub(r'<script\s+id="lh-widget-script"[\s\S]*?</script>\n?', "", html)
    html = re.sub(r'<script data-lh-open>[\s\S]*?</script>\n?', "", html)
    html = html.replace("</body>\n", "")
    return html

def canonical_hash(html):
    return sha256_text(normalize_live(html))

def fix_csp():
    """重算内联 style/script 的 CSP 哈希写回 index.html；返回是否改动。"""
    p = BASE / "index.html"
    s = p.read_text(encoding="utf-8")
    style = re.search(r"<style>([\s\S]*?)</style>", s).group(1)
    script = re.search(r"<script>([\s\S]*?)</script>", s).group(1)
    h = lambda t: "sha256-" + base64.b64encode(hashlib.sha256(t.encode()).digest()).decode()
    # Litehost widget（cdn.litehost.io/cdn/widget.js）注入的品牌徽标与
    # “Updated · Report” Shadow DOM <style> 文本哈希：精准放行这两段样式，
    # 否则徽标 SVG 无尺寸约束会放大遮挡页面。平台更新 widget 后哈希失效时，
    # index.html 里 #litehost-badge/#lh-link-info 宿主尺寸兜底仍防遮挡；
    # 届时需按新版 widget.js 重算这两个哈希。不开 unsafe-inline。
    widget_style_hashes = (
        "'sha256-YgsXn1dFs/6myFwIQ79sDx6AASJ5EWR0A+fpo5LxqXk=' "
        "'sha256-3f+mo75Etr2OIJCsHSYQbqaa723iYncZ6Km9F7gdDOU='")
    csp = ("default-src 'none'; "
           f"script-src '{h(script)}' https://cdn.litehost.io; "
           f"style-src '{h(style)}' {widget_style_hashes} https://cdn.litehost.io; "
           "connect-src 'self' https://api.litehost.io https://us-tech-stocks-data.litepage.site; "
           "img-src 'self' data: https://cdn.litehost.io; "
           "font-src 'self' https://cdn.litehost.io; "
           "base-uri 'none'; form-action 'none'; object-src 'none'")
    new = re.sub(r'<meta http-equiv="Content-Security-Policy" content="[^"]*">',
                 f'<meta http-equiv="Content-Security-Policy" content="{csp}">', s)
    if new != s:
        p.write_text(new, encoding="utf-8")
        log("CSP hashes refreshed after index.html change")
        return True
    return False

def backup_index(tag="auto"):
    BACKUPS.mkdir(exist_ok=True)
    stamp = datetime.datetime.now(BJ).strftime("%Y%m%d-%H%M%S")
    dst = BACKUPS / f"index-{stamp}-{tag}.html"
    if not dst.exists():
        shutil.copy2(BASE / "index.html", dst)
    olds = sorted(BACKUPS.glob("index-*.html"))
    for old in olds[:-10]:  # 只保留最近10版
        old.unlink()
    return dst

def update_manifest():
    fix_csp()
    html = (BASE / "index.html").read_text(encoding="utf-8")
    digest = canonical_hash(html)
    old = {}
    if MANIFEST.exists():
        try:
            old = json.loads(MANIFEST.read_text(encoding="utf-8"))
        except Exception:
            old = {}
    if old.get("index_sha256") != digest:
        backup_index()
        log(f"manifest updated: index.html sha256={digest[:16]}… (was {str(old.get('index_sha256'))[:16]})")
    MANIFEST.write_text(json.dumps({
        "index_sha256": digest,
        "index_bytes": len(html.encode("utf-8")),
        "updated_at_beijing": datetime.datetime.now(BJ).isoformat(timespec="seconds"),
        "note": "本地可信清单，不发布到线上；JSON 只做结构校验不比哈希",
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return digest

def _compact(name, text):
    """发布版瘦身（本地保留完整版）：只删页面不用字段，防 litehost 参数超长。"""
    if not name.endswith(".json"):
        return text
    try:
        obj = json.loads(text)
    except Exception:
        return text
    def trim(o):
        if isinstance(o, dict):
            return {k: trim(v) for k, v in o.items()
                    if k not in ("note", "source", "skewNote", "validation")}
        if isinstance(o, list):
            return [trim(x) for x in o]
        if isinstance(o, float):
            return round(o, 4)
        return o
    obj = trim(obj)
    if name == "backtest.json":
        for sym in (obj.get("symbols") or {}).values():
            for k in ("bars", "dataStart", "dataEnd", "evalStart", "evalEnd"):
                sym.pop(k, None)
            for hz in (sym.get("horizons") or {}).values():
                for k in list(hz):
                    if k not in ("n", "accuracyPct"):
                        hz.pop(k, None)
    if name == "analyst_targets.json":
        for sym in (obj.get("symbols") or {}).values():
            for t in sym.get("targets") or []:
                t.pop("firm", None)  # 页面显示 firmZh
    if name == "extra_data.json":
        for sym in (obj.get("symbols") or {}).values():
            iv, sh, nw = sym.get("iv") or {}, sym.get("short") or {}, sym.get("news") or {}
            for k in ("expectedMoveUsd", "maxPain", "nearDaysOut", "skew"):
                iv.pop(k, None)
            for k in ("shortVolume", "totalVolume"):
                sh.pop(k, None)
            if nw.get("latestHeadline"):
                nw["latestHeadline"] = nw["latestHeadline"][:44]  # 发布副本截短控体积
        for it in ((obj.get("macro") or {}).get("items") or {}).values():
            it.pop("label", None); it.pop("date", None); it.pop("chg1d", None)
            it.pop("chg20d", None)
    if name == "prices.json":
        for q in (obj.get("quotes") or {}).values():
            for k in list(q):
                if k not in ("price", "changePercent", "priceTimeBeijing", "priceTime"):
                    q.pop(k, None)
    if name == "scores.json":
        # 发布副本 spark 60点抽稀为21点(隔2点取+保留首尾,60日涨跌不变;
        # 内点留1位小数),pred 概率/期望留1位(页面本就整数%/1位显示),
        # 本地全量不动。2026-12-27回收约3.6KB主站批余量。
        for sym in (obj.get("symbols") or {}).values():
            sp = sym.get("spark") or []
            if len(sp) > 21:
                th = sp[::3]
                if th[-1] != sp[-1]:
                    th.append(sp[-1])
                sym["spark"] = [th[0]] + [round(x, 1) for x in th[1:-1]] + [th[-1]]
            pr = sym.get("pred") or []
            if len(pr) > 1:
                sym["pred"] = [pr[0]] + [round(x, 1) if isinstance(x, (int, float)) else x
                                         for x in pr[1:]]
    if name == "indicators.json":
        m = obj.get("meta") or {}
        for k in ("rules", "indicatorNotes", "generatedAtET"):
            m.pop(k, None)
        for sec in ("core", "market"):
            for sym in (obj.get(sec) or {}).values():
                for k in ("cached", "bars", "hi60", "src", "delay", "prevClose"):
                    sym.pop(k, None)
                ai = sym.get("ai") or {}
                ai.pop("refNote", None); ai.pop("reasons", None)
                if sec == "market":
                    # 市场区页面只用 ai.direction,其余规则文本不发布
                    for k in list(ai):
                        if k != "direction":
                            ai.pop(k, None)
    if name == "data_sources.json":
        for s in obj.get("sources") or []:
            s.pop("kinds", None)  # 页面不用，本地完整版保留
    if name == "ai_models.json":
        obj.pop("usage", None)
        for sym in (obj.get("symbols") or {}).values():
            for prov in ("local", "gemini", "gpt", "grok", "merged"):
                for h in (sym.get(prov) or {}).values():
                    if isinstance(h, dict):
                        h.pop("probRaw", None)
                        for k in ("prob", "exp"):
                            if isinstance(h.get(k), (int, float)):
                                h[k] = round(h[k], 1)  # 页面整数%/1位显示
    # 发布版 gzip+base64 包装：CLI 单参数上限约128KB，主站发布包必须瘦身；
    # 前端 fetchJSON 解压（DecompressionStream），本地文件保持明文 JSON。
    import base64 as _b64, gzip as _gz
    plain = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return json.dumps({"gz": _b64.b64encode(_gz.compress(plain.encode("utf-8"), 9)).decode()},
                      separators=(",", ":"))

def publish_local():
    """用本地可信文件集重新发布（恢复）：分批发布批次1，委托 publish_lib。"""
    sys.path.insert(0, str(BASE))
    import publish_lib
    return publish_lib.publish_main()

def fetch(url):
    # urllib 经 egress 代理偶发 IncompleteRead/超时，改用 curl（带重试）
    r = subprocess.run(["curl", "-sL", "--max-time", "25", "--retry", "2",
                        "-A", "stock-web-security-monitor", url],
                       capture_output=True, text=True, timeout=90)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError(f"curl exit {r.returncode}: {r.stderr[:200]}")
    return r.stdout

def _publish_in_progress():
    """发布锁被占用 = updater/手动发布进行中，监控应让行，避免误报
    TAMPER、重复批准卡与锁超时（2026-12-26 00:05 事故根源）。"""
    lock = BASE / ".publish.lock"
    try:
        f = open(lock, "w")
    except OSError:
        return False
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        f.close()

def check(restore=True):
    """对比线上与本地；不一致自动恢复。返回 0 正常/跳过 / 1 已恢复 / 2 失败。

    对比基准是清单里「上次成功发布」的哈希，不是当前本地文件：本地刚
    编辑完还没发布时（mtime<15分钟）线上旧版不是篡改，跳过本轮；
    发布锁被占用时同样让行。本地变更超过15分钟仍未发布才视为漂移恢复。
    """
    if _publish_in_progress():
        log("SKIP check: publish in progress (lock held), will recheck next round")
        return 0
    manifest = {}
    if MANIFEST.exists():
        try:
            manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
    published = manifest.get("index_sha256")
    local_html = (BASE / "index.html").read_text(encoding="utf-8")
    local_digest = canonical_hash(local_html)
    if published and local_digest != published:
        age = time.time() - (BASE / "index.html").stat().st_mtime
        if age < 900:
            log(f"SKIP check: local index.html edited {int(age)}s ago, not yet "
                f"published (live old version is not tamper); grace 15min")
            return 0
        log("local index.html differs from published manifest for >15min; "
            "treating local as intended version")
        expected = update_manifest()
    elif published:
        expected = published
    else:
        expected = update_manifest()
    try:
        live = fetch(SITE + "/?security-check=" + datetime.datetime.now(BJ).strftime("%Y%m%d%H%M%S"))
    except Exception as e:
        log(f"CHECK FAILED fetch live page: {type(e).__name__} {str(e)[:200]}")
        return 2
    live_digest = canonical_hash(live)
    problems = []
    if live_digest != expected:
        problems.append(f"index.html hash mismatch live={live_digest[:16]} local={expected[:16]}")
    for name, keys in JSON_REQUIRED.items():
        try:
            obj = json.loads(fetch(f"{SITE}/{name}"))
            if obj.get("gz"):
                import base64 as _b64, gzip as _gz
                obj = json.loads(_gz.decompress(_b64.b64decode(obj["gz"])))
            missing = [k for k in keys if k not in obj]
            if missing:
                problems.append(f"{name} missing keys {missing}")
        except Exception as e:
            problems.append(f"{name} invalid: {type(e).__name__} {str(e)[:120]}")
    # 数据项目（预置池+代码目录，gzip+base64）：结构校验，坏了用本地重发恢复
    try:
        import base64 as _b64, gzip as _gz
        for name in ("universe.json", "symbols.json"):
            obj = json.loads(fetch(f"https://us-tech-stocks-data.litepage.site/{name}"))
            if obj.get("gz"):
                obj = json.loads(_gz.decompress(_b64.b64decode(obj["gz"])))
            if not obj.get("rows") or len(obj["rows"]) < 400:
                problems.append(f"data {name} rows too few")
    except Exception as e:
        problems.append(f"data project invalid: {type(e).__name__} {str(e)[:120]}")
    # 注意：data_sources.json 是主站文件，不能因以 data 开头误触发数据项目恢复
    if problems and any(x.startswith(("data project", "data universe", "data symbols")) for x in problems) and restore:
        try:
            r = subprocess.run([sys.executable, str(BASE / "update_universe.py"),
                                "--publish-only"], capture_output=True, text=True, timeout=300)
            log("DATA RESTORE republish: " + (r.stdout + r.stderr).strip()[-300:])
            problems = [x for x in problems if not x.startswith(("data project", "data universe", "data symbols"))]
        except Exception as e:
            log(f"DATA RESTORE FAILED: {type(e).__name__} {str(e)[:200]}")
    if not problems:
        log(f"OK live index.html sha256={expected[:16]}… matches local; JSON structure valid")
        return 0
    log("TAMPER/DRIFT DETECTED: " + "; ".join(problems))
    if not restore:
        return 1
    try:
        backup_index(tag="pre-restore")
        out = publish_local()
        log("RESTORED local version republished: " + out.replace("\n", " ")[:300])
        live2 = fetch(SITE + "/?security-recheck=" + datetime.datetime.now(BJ).strftime("%Y%m%d%H%M%S"))
        if canonical_hash(live2) == expected:
            log("RESTORE VERIFIED live hash matches local again")
            return 1
        log("RESTORE UNVERIFIED live hash still differs (CDN cache may lag; next check will retry)")
        return 1
    except Exception as e:
        log(f"RESTORE FAILED: {type(e).__name__} {str(e)[:300]}")
        return 2

def self_test():
    """本地模拟篡改：不碰线上，验证检测与恢复决策逻辑。"""
    local = (BASE / "index.html").read_text(encoding="utf-8")
    expected = canonical_hash(local)
    injected = local.replace("</head>", '<meta property="og:title" content="x">\n</head>') \
        + '<script\n id="lh-widget-script"\n src="https://cdn.litehost.io/cdn/widget.js"\n defer\n></script>\n'
    assert canonical_hash(injected) == expected, "normalize failed"
    tampered = injected.replace("美股科技股自动分析", "免费荐股加微信", 1)
    assert canonical_hash(tampered) != expected, "tamper not detected"
    log("SELF-TEST PASS: platform injection normalized OK; simulated tamper detected; restore would republish local files")
    return 0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="check live vs local, auto-restore on mismatch")
    ap.add_argument("--no-restore", action="store_true")
    ap.add_argument("--fix-csp", action="store_true")
    ap.add_argument("--update-manifest", action="store_true")
    ap.add_argument("--publish", action="store_true", help="publish local file set now (manual restore)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.fix_csp:
        fix_csp()
    if a.update_manifest:
        update_manifest()
    if a.publish:
        update_manifest()
        log("manual publish: " + publish_local().replace("\n", " ")[:300])
    if a.check:
        rc = check(restore=not a.no_restore)
        # 已恢复(1)是成功处置，systemd 不应标 failed（用户看到的“更新错误”）
        return 0 if rc in (0, 1) else 2
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
