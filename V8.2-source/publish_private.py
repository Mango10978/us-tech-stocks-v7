#!/usr/bin/env python3
"""私人全量版发布：AES-256-GCM 客户端加密（PBKDF2-SHA256 30万次）。

2026-12-27 界面恢复 12月26日公开版完整样子（private_app.html 为当时
页面模板，仅去掉内嵌价格快照、数据改读加密包）。因单批发布上限约
128KB，拆两个加密项目（与当时主站+数据站架构一致）：
- 私人主站：解锁页 index.html + data.enc.json（界面模板+核心20全量数据）
- 私人数据站：pool.enc.json（预置池546只+预置池指标，点开排名/搜索懒加载解密）
两包同密码、同 PBKDF2 盐派生密钥（不同 IV）；搜索代码目录为公开数据，
沿用公开数据站。托管上只有密文，密码只存本机 private_config.json
（chmod 600，不进公开文件/日志）。定时器每 5 分钟跑，哈希未变跳过。
"""
import base64, ctypes, gzip, hashlib, json, os, pathlib, re, secrets, string, subprocess, sys

BASE = pathlib.Path.home() / "workspace" / "stock-web"
CFG = BASE / "private_config.json"
VERSION_FILE = BASE / "private_version.json"  # 版本计数持久化，每次实际发布递增
ITER = 600_000  # OWASP PBKDF2-SHA256 建议下限（审计修复，原30万）
POOL_INDEX = ("<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
              "<meta name=\"robots\" content=\"noindex,nofollow\">"
              "<title>美股分析私人数据</title><body style=\"background:#000;color:#f5f5f7;"
              "font-family:sans-serif;padding:20px\">私人版加密数据文件，不是独立页面。</body></html>")


def _load_cfg():
    if CFG.exists():
        cfg = json.loads(CFG.read_text(encoding="utf-8"))
    else:
        alphabet = string.ascii_letters + string.digits
        cfg = {"password": "".join(secrets.choice(alphabet) for _ in range(16)),
               "slug": "us-tech-stocks-p-" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6)),
               "project_id": None, "last_hash": None}
    if not cfg.get("pool_slug"):
        cfg["pool_slug"] = "us-tech-stocks-pd-" + "".join(
            secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6))
        cfg["pool_project_id"] = None
    return cfg


def _load_version():
    try:
        return int(json.loads(VERSION_FILE.read_text(encoding="utf-8"))["version"])
    except Exception:
        return 0


def _save_version(version):
    import datetime
    VERSION_FILE.write_text(json.dumps(
        {"version": version,
         "publishedAtBeijing": datetime.datetime.now(
             datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")},
        ensure_ascii=False, indent=1), encoding="utf-8")


def _save_cfg(cfg):
    CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(CFG, 0o600)


def _read(name):
    p = BASE / name
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        # 损坏文件不再读成空对象加密发布覆盖线上好数据（审计修复）
        raise RuntimeError(f"{name} 损坏无法解析，停止发布保留线上旧版: {e}")


def _slim_edgar():
    e = _read("edgar_fundamentals.json")
    meta = {k: (e.get("meta") or {}).get(k)
            for k in ("source", "generatedAtBeijing", "coverage", "attribution")}
    return {"meta": meta, "fields": e.get("fields"), "rows": e.get("rows") or []}


def _slim_massive():
    m = _read("massive_daily.json")
    core = ["NVDA","AMD","AVGO","MU","MRVL","AAPL","MSFT","META","NFLX","AMZN","GOOGL","TSLA","PLTR","ARM","SMCI","COIN","CRWD","PANW","ORCL","QCOM"]
    syms = m.get("symbols") or {}
    out = {}
    for s in core:
        if s in syms:
            v = dict(syms[s]); v.pop("date", None)
            for k in list(v):
                if isinstance(v[k], float):
                    v[k] = round(v[k], 2)
            out[s] = v
    return {"meta": m.get("meta"), "symbols": {s: {"c": out[s].get("c")} for s in out}}


def build_core_bundle():
    analyst = _read("analyst_targets.json")
    for s, v in (analyst.get("symbols") or {}).items():
        v["top"] = (v.get("targets") or [])[:4]
        v.pop("targets", None)
    data = {"prices": _read("prices.json"), "scores": _read("scores.json"),
            "indicators": _read("indicators.json"), "ai": _read("ai_models.json"),
            "darkgex": _read("darkpool_gex.json"), "analyst": analyst,
            "finnhub": _read("finnhub_extra.json"), "extra": _read("extra_data.json"),
            "cfai": _read("cf_ai.json"), "track": _read("track_record.json"),
            "backtest": _read("backtest.json"),
            "fundamentals": _read("fundamentals.json"),
            # 2026-12-27 合并公开版全部功能：公开数据库/数据源清单
            # （EDGAR 546行较大，放私人数据站懒加载，防核心批超128KB上限）
            "public": _read("public_data.json"),
            "datasources": _read("data_sources.json"),
            "massive": _slim_massive(),
            "fred": _read("fred_macro.json")}
    html = (BASE / "private_app.html").read_text(encoding="utf-8")
    return {"html": html, "data": data}


def build_pool_bundle():
    universe = _read("universe.json")
    rows = []
    for r in universe.get("rows") or []:
        r = list(r)
        if len(r) > 1 and isinstance(r[1], str):
            r[1] = r[1][:15]
        if len(r) > 16 and isinstance(r[16], str):
            r[16] = r[16][:30]
        rows.append(r)
    return {"universe": {"date": universe.get("date"),
                         "generatedAtBeijing": universe.get("generatedAtBeijing"),
                         "count": universe.get("count"),
                         "freshCount": universe.get("freshCount"),
                         "fields": universe.get("fields"), "rows": rows},
            "uind": _read("universe_indicators.json"),
            "edgar": _slim_edgar()}


def _aes_gcm_encrypt(key, iv, plaintext):
    lib = ctypes.CDLL("libcrypto.so.3")
    vp, ip = ctypes.c_void_p, ctypes.c_int
    lib.EVP_CIPHER_CTX_new.restype = vp
    lib.EVP_aes_256_gcm.restype = vp
    lib.EVP_EncryptInit_ex.argtypes = [vp, vp, vp, vp, vp]
    lib.EVP_CIPHER_CTX_ctrl.argtypes = [vp, ip, ip, vp]
    lib.EVP_EncryptUpdate.argtypes = [vp, vp, ctypes.POINTER(ip), vp, ip]
    lib.EVP_EncryptFinal_ex.argtypes = [vp, vp, ctypes.POINTER(ip)]
    lib.EVP_CIPHER_CTX_free.argtypes = [vp]
    key_b, iv_b = ctypes.create_string_buffer(key, len(key)), ctypes.create_string_buffer(iv, len(iv))
    pt_b = ctypes.create_string_buffer(plaintext, len(plaintext))
    ctx = lib.EVP_CIPHER_CTX_new()
    try:
        if lib.EVP_EncryptInit_ex(ctx, lib.EVP_aes_256_gcm(), None, None, None) != 1:
            raise RuntimeError("EVP init failed")
        if lib.EVP_CIPHER_CTX_ctrl(ctx, 0x9, len(iv), None) != 1:
            raise RuntimeError("EVP ivlen failed")
        if lib.EVP_EncryptInit_ex(ctx, None, None, key_b, iv_b) != 1:
            raise RuntimeError("EVP key init failed")
        out = ctypes.create_string_buffer(len(plaintext) + 16)
        outlen = ctypes.c_int(0)
        if lib.EVP_EncryptUpdate(ctx, out, ctypes.byref(outlen),
                                 pt_b, len(plaintext)) != 1:
            raise RuntimeError("EVP update failed")
        total = outlen.value
        finlen = ctypes.c_int(0)
        if lib.EVP_EncryptFinal_ex(ctx, ctypes.byref(out, total),
                                   ctypes.byref(finlen)) != 1:
            raise RuntimeError("EVP final failed")
        total += finlen.value
        tag = ctypes.create_string_buffer(16)
        if lib.EVP_CIPHER_CTX_ctrl(ctx, 0x10, 16, tag) != 1:
            raise RuntimeError("EVP tag failed")
        return out.raw[:total] + tag.raw
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def _encrypt_with_key(bundle, key):
    raw = gzip.compress(json.dumps(bundle, ensure_ascii=False,
                                   separators=(",", ":")).encode("utf-8"), 9)
    iv = os.urandom(12)
    ct = _aes_gcm_encrypt(key, iv, raw)
    return {"v": 1, "iv": base64.b64encode(iv).decode(),
            "ct": base64.b64encode(ct).decode()}


def _find_project_id(pl, slug):
    r = subprocess.run([pl.LITEHOST, "list_projects", "--arguments-json", "{}"],
                       capture_output=True, text=True, timeout=120)
    m = re.search(r'\\"id\\":\s*\\"([0-9a-f-]{36})\\"[\s\S]{0,300}?' + re.escape(slug),
                  r.stdout)
    return m.group(1) if m else None


def publish_private(force=False):
    sys.path.insert(0, str(BASE))
    import publish_lib as pl
    cfg = _load_cfg()
    core = build_core_bundle()
    pool = build_pool_bundle()
    # 发布前覆盖门槛校验：核心数据空/残缺时停止发布，保留线上旧版（审计修复）
    _d = core["data"]
    _checks = [
        ("prices.quotes", len((_d["prices"] or {}).get("quotes") or {}), 20),
        ("scores.symbols", len((_d["scores"] or {}).get("symbols") or {}), 20),
        ("indicators.core", len((_d["indicators"] or {}).get("core") or {}), 10),
        ("track.models", len((_d["track"] or {}).get("models") or {}), 1),
        ("universe.rows", len(pool["universe"]["rows"]), 400),
        ("edgar.rows", len(pool["edgar"].get("rows") or []), 400),
    ]
    _bad = [f"{n}={v}<{m}" for n, v, m in _checks if v < m]
    if _bad or "<script" not in core["html"]:
        raise RuntimeError("发布前校验失败，停止发布保留线上旧版: " + ",".join(_bad))
    loader = (BASE / "private_index.html").read_text(encoding="utf-8")
    # digest 纳入密码指纹与迭代数：只改密码/升ITER时也必须重新发布（审计修复）
    _pw_fp = hashlib.sha256(cfg["password"].encode()).hexdigest()
    digest = hashlib.sha256(json.dumps(
        {"core": core, "pool": pool, "loader": loader,
         "pw_fp": _pw_fp, "iter": ITER},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if not force and cfg.get("project_id") and cfg.get("pool_project_id") \
            and cfg.get("last_hash") == digest:
        pl.log("BATCH private SKIP unchanged")
        return "unchanged"
    # 版本号：digest 用占位符计算，无变化跳过不涨号；确认发布才递增注入
    # 页面底部（解锁页+应用页），两批都成功后才持久化计数，失败重试同号。
    version = _load_version() + 1
    core["html"] = core["html"].replace("__BUILD_VERSION__", f"v{version}")
    core["data"]["version"] = version
    loader = loader.replace("__BUILD_VERSION__", f"v{version}")
    # 固定盐（存本机配置）：两批发布非原子，若一批成功一批被拒/失败，
    # 随机盐会使主站与数据站密钥不一致、预置池/EDGAR评分解密失败
    # （2026-12-27 16:07 主批 approval_denied 实测）。固定盐后任一批
    # 单独更新都可解密；每包 IV 仍随机。密码变更时轮换盐。
    pw_fp = hashlib.sha256(cfg["password"].encode()).hexdigest()
    if not cfg.get("salt") or cfg.get("salt_pw_fp") != pw_fp:
        cfg["salt"] = base64.b64encode(os.urandom(16)).decode()
        cfg["salt_pw_fp"] = pw_fp
        _save_cfg(cfg)
    salt = base64.b64decode(cfg["salt"])
    key = hashlib.pbkdf2_hmac("sha256", cfg["password"].encode(), salt, ITER, 32)
    core_enc = dict(_encrypt_with_key(core, key), iter=ITER,
                    salt=base64.b64encode(salt).decode())
    pool_enc = _encrypt_with_key(pool, key)
    pool_origin = f"https://{cfg['pool_slug']}.litepage.site"
    with pl._PublishLock():
        # 先发私人数据站（解锁页要写它的地址）
        pool_files = [{"path": "index.html", "content": POOL_INDEX},
                      {"path": "pool.enc.json",
                       "content": json.dumps(pool_enc, separators=(",", ":"))}]
        if cfg.get("pool_project_id"):
            out_pool = pl._run_batch("private-pool", "update_project_files",
                                     {"project_id": cfg["pool_project_id"],
                                      "files": pool_files})
        else:
            out_pool = pl._run_batch("private-pool", "publish_site",
                                     {"title": "美股分析私人数据",
                                      "slug": cfg["pool_slug"], "files": pool_files})
            cfg["pool_project_id"] = _find_project_id(pl, cfg["pool_slug"])
            if not cfg["pool_project_id"]:
                pl.log("private pool project created but id not found; check manually")
        main_files = [{"path": "index.html",
                       "content": loader.replace("__POOL_ORIGIN_URL__", pool_origin)},
                      {"path": "data.enc.json",
                       "content": json.dumps(core_enc, separators=(",", ":"))}]
        if cfg.get("project_id"):
            out = pl._run_batch("private", "update_project_files",
                                {"project_id": cfg["project_id"], "files": main_files})
        else:
            out = pl._run_batch("private", "publish_site",
                                {"title": "美股分析私人版", "slug": cfg["slug"],
                                 "files": main_files})
            cfg["project_id"] = _find_project_id(pl, cfg["slug"])
            if not cfg["project_id"]:
                pl.log("private project created but id not found; check manually")
    cfg["last_hash"] = digest
    cfg["url"] = f"https://{cfg['slug']}.litepage.site"
    cfg["pool_url"] = pool_origin
    cfg["version"] = version
    _save_cfg(cfg)
    _save_version(version)
    pl.log(f"private published v{version}: {cfg['url']} pool={pool_origin}")
    return out


if __name__ == "__main__":
    print(publish_private(force="--force" in sys.argv)[:200])
