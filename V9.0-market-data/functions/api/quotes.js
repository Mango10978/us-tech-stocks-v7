const SYMBOL_RE = /^[A-Z][A-Z0-9.-]{0,9}$/;
const MAX_SYMBOLS = 20;
const FINNHUB_FALLBACK_LIMIT = 8;

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store, max-age=0",
      "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer"
    }
  });
}

function ageSeconds(timestamp) {
  const ms = Date.parse(timestamp);
  return Number.isFinite(ms) ? Math.max(0, Math.round((Date.now() - ms) / 1000)) : null;
}

function normalizeAlpaca(symbol, snap) {
  const trade = snap?.latestTrade;
  const quote = snap?.latestQuote;
  const tradePrice = Number(trade?.p);
  const bid = Number(quote?.bp);
  const ask = Number(quote?.ap);
  const hasTrade = Number.isFinite(tradePrice) && tradePrice > 0;
  const hasMid = Number.isFinite(bid) && bid > 0 && Number.isFinite(ask) && ask >= bid;
  if (!hasTrade && !hasMid) return null;
  const timestamp = hasTrade ? trade.t : quote.t;
  const priceType = hasTrade ? "last_trade" : "bid_ask_midpoint";
  const price = hasTrade ? tradePrice : (bid + ask) / 2;
  const previousClose = Number(snap?.prevDailyBar?.c);
  const change = Number.isFinite(previousClose) && previousClose > 0 ? price - previousClose : null;
  const changePct = change == null ? null : change / previousClose * 100;
  const age = ageSeconds(timestamp);
  return {
    symbol, price, change, changePct, previousClose: Number.isFinite(previousClose) ? previousClose : null,
    timestamp, ageSeconds: age, priceType, source: "Alpaca", feed: "IEX",
    status: age != null && age <= 180 ? "fresh" : "stale",
    delayNote: "免费 Basic 计划仅 IEX 单交易所数据，不代表全美市场成交价"
  };
}

async function fetchWithTimeout(url, init = {}, timeoutMs = 9000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort("timeout"), timeoutMs);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function alpacaSnapshots(symbols, env) {
  if (!env.ALPACA_API_KEY || !env.ALPACA_SECRET_KEY) return {};
  const url = new URL("https://data.alpaca.markets/v2/stocks/snapshots");
  url.searchParams.set("symbols", symbols.join(","));
  url.searchParams.set("feed", "iex");
  const response = await fetchWithTimeout(url, {
    headers: {
      "APCA-API-KEY-ID": env.ALPACA_API_KEY,
      "APCA-API-SECRET-KEY": env.ALPACA_SECRET_KEY
    }
  });
  if (!response.ok) throw new Error("Alpaca HTTP " + response.status);
  return await response.json();
}

async function mapLimit(items, limit, worker) {
  const results = new Array(items.length);
  let cursor = 0;
  const runners = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (cursor < items.length) {
      const index = cursor++;
      results[index] = await worker(items[index]);
    }
  });
  await Promise.all(runners);
  return results;
}

async function finnhubQuote(symbol, env) {
  const token = env.FINNHUB_API_KEY;
  if (!token) return null;
  const url = new URL("https://finnhub.io/api/v1/quote");
  url.searchParams.set("symbol", symbol);
  const response = await fetchWithTimeout(url, {
    headers: { "X-Finnhub-Token": token }
  });
  if (!response.ok) throw new Error("Finnhub HTTP " + response.status);
  const q = await response.json();
  const price = Number(q.c);
  if (!Number.isFinite(price) || price <= 0 || !Number(q.t)) return null;
  const timestamp = new Date(Number(q.t) * 1000).toISOString();
  const age = ageSeconds(timestamp);
  const previousClose = Number(q.pc);
  const change = Number.isFinite(previousClose) && previousClose > 0 ? price - previousClose : null;
  return {
    symbol, price, change, changePct: Number.isFinite(Number(q.dp)) ? Number(q.dp) : null,
    previousClose: Number.isFinite(previousClose) ? previousClose : null,
    timestamp, ageSeconds: age, priceType: "last_trade", source: "Finnhub",
    feed: "US stock quote", status: age != null && age <= 180 ? "fresh" : "stale",
    delayNote: "按 Finnhub 账户实际权限及数据授权条款使用"
  };
}

export async function onRequestGet({ request, env }) {
  if (!env.MARKET_API_TOKEN) return json({ ok: false, error: "未配置 MARKET_API_TOKEN，行情接口已关闭" }, 503);
  if (request.headers.get("authorization") !== "Bearer " + env.MARKET_API_TOKEN) return json({ ok: false, error: "未授权访问" }, 401);
  const url = new URL(request.url);
  const raw = url.searchParams.get("symbols") || "";
  const symbols = [...new Set(raw.split(",").map(s => s.trim().toUpperCase()).filter(Boolean))];
  if (!symbols.length) return json({ ok: false, error: "请提供 symbols，例如 ?symbols=NVDA,AAPL" }, 400);
  if (symbols.length > MAX_SYMBOLS) return json({ ok: false, error: "单次最多查询 " + MAX_SYMBOLS + " 只股票" }, 400);
  if (symbols.some(s => !SYMBOL_RE.test(s))) return json({ ok: false, error: "股票代码格式不正确" }, 400);
  if (!env.ALPACA_API_KEY && !env.FINNHUB_API_KEY) {
    return json({ ok: false, error: "未配置行情密钥", setup: ["ALPACA_API_KEY", "ALPACA_SECRET_KEY", "FINNHUB_API_KEY"] }, 503);
  }

  const quotes = {};
  const errors = {};
  let alpacaUsed = false;
  if (env.ALPACA_API_KEY && env.ALPACA_SECRET_KEY) {
    try {
      const snapshots = await alpacaSnapshots(symbols, env);
      for (const symbol of symbols) {
        const q = normalizeAlpaca(symbol, snapshots?.[symbol]);
        if (q) { quotes[symbol] = q; alpacaUsed = true; }
      }
    } catch (error) {
      errors.alpaca = String(error?.message || "Alpaca request failed").slice(0, 120);
    }
  }

  const missing = symbols.filter(s => !quotes[s]);
  if (env.FINNHUB_API_KEY && missing.length) {
    const fallbackSymbols = missing.slice(0, FINNHUB_FALLBACK_LIMIT);
    const fallbackResults = await mapLimit(fallbackSymbols, 3, async symbol => {
      try { return { symbol, quote: await finnhubQuote(symbol, env) }; }
      catch (error) { return { symbol, error: String(error?.message || "Finnhub request failed").slice(0, 120) }; }
    });
    for (const item of fallbackResults) {
      if (item.quote) quotes[item.symbol] = item.quote;
      else if (item.error) errors[item.symbol] = item.error;
    }
    for (const symbol of missing.slice(FINNHUB_FALLBACK_LIMIT)) errors[symbol] = "本次备用源查询数量上限，稍后重试";
  }

  for (const symbol of symbols) if (!quotes[symbol] && !errors[symbol]) errors[symbol] = "当前数据源未返回有效成交价";
  const successCount = Object.keys(quotes).length;
  return json({
    ok: successCount > 0,
    requested: symbols.length,
    returned: successCount,
    quotes,
    errors,
    generatedAt: new Date().toISOString(),
    providerStatus: {
      alpacaConfigured: Boolean(env.ALPACA_API_KEY && env.ALPACA_SECRET_KEY),
      finnhubConfigured: Boolean(env.FINNHUB_API_KEY),
      alpacaUsed,
      note: "报价逐只附带来源、时间戳、时效状态；IEX 为单交易所行情"
    }
  }, successCount ? 200 : 502);
}
