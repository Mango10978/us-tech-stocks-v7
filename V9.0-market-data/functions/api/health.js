export async function onRequestGet({ env }) {
  const configured = {
    alpaca: Boolean(env.ALPACA_API_KEY && env.ALPACA_SECRET_KEY),
    finnhub: Boolean(env.FINNHUB_API_KEY)
  };
  return new Response(JSON.stringify({
    ok: configured.alpaca || configured.finnhub,
    service: "V9.0 Market Data API",
    version: "9.0.0",
    providers: configured,
    checkedAt: new Date().toISOString(),
    note: "此接口只检查密钥是否配置，不代表上游行情请求已成功。"
  }), { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}
