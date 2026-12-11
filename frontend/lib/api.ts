export type Source = "binance" | "demo";
export type Point = { time: number; value: number };
export type Bar = { time: number; open: number; high: number; low: number; close: number; volume: number };

export type Status = {
  environment: "paper" | "live";
  live_trading_enabled: boolean;
  kill_switch: { engaged: boolean; note: string };
  hard_caps: {
    planning_capital_sar: number; ibkr_options_max_sar: number; withdrawals_allowed: boolean;
    auto_transfers_allowed: boolean; max_futures_leverage: number;
  };
  server_time: string;
};
export type WatchItem = { symbol: string; market: string; currency: string; name_en: string; name_ar: string; live_data: boolean };
export type Markets = {
  markets: { id: string; source: string; connected: boolean; live_trading: boolean }[];
  watchlist: WatchItem[];
};
export type BarsResponse = {
  symbol: string; interval: string; source: Source; demo: boolean; bars: Bar[];
  indicators: Record<"sma20" | "ema50" | "bb_upper" | "bb_mid" | "bb_lower" | "rsi14" | "macd" | "macd_signal" | "macd_hist", Point[]>;
};
export type Portfolio = {
  environment: string; connected_accounts: unknown[]; positions: unknown[]; equity_sar: number | null;
  allocation: { planning_capital_sar: number; allocated_sar: number; split_decided: boolean; options_bucket_max_sar: number };
  risk_limits: { default_per_account: Record<string, number | boolean>; ceilings: Record<string, number>; max_age_s: Record<string, number> };
  note: string;
};
export type Metrics = Partial<Record<"periods" | "total_return" | "cagr" | "ann_vol" | "sharpe" | "mean_return_t_stat" |
  "max_drawdown" | "orders" | "turnover" | "exposure" | "costs_paid_est", number | null>>;
export type BacktestResponse = {
  symbol: string; interval: string; source: Source; demo: boolean;
  strategy: { name: string; fast: number; slow: number };
  equity: Point[]; benchmark: Point[]; metrics: Metrics; benchmark_metrics: Metrics;
  cost_model: Record<string, number | null>;
  trades: { time: number; from: number; to: number; price: number }[];
  notes: string[];
};

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export async function getJson<T>(path: string, params?: Record<string, string | number>): Promise<T> {
  const qs = params ? "?" + new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)])).toString() : "";
  let r: Response;
  try {
    r = await fetch(`/api/${path}${qs}`, { cache: "no-store" });
  } catch {
    throw new ApiError(0, "network");
  }
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail ?? detail; } catch { /* proxy error page */ }
    throw new ApiError(r.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return r.json() as Promise<T>;
}

export const fmtPct = (v: number | null | undefined, lang: string) =>
  v == null ? "—" : (v * 100).toLocaleString(lang === "ar" ? "ar-SA-u-nu-latn" : "en-US", { maximumFractionDigits: 2 }) + "%";
export const fmtNum = (v: number | null | undefined, lang: string, digits = 2) =>
  v == null ? "—" : v.toLocaleString(lang === "ar" ? "ar-SA-u-nu-latn" : "en-US", { maximumFractionDigits: digits });
export const fmtTime = (unix: number, lang: string) =>
  new Date(unix * 1000).toLocaleString(lang === "ar" ? "ar-SA-u-nu-latn-ca-gregory" : "en-GB", { timeZone: "Asia/Riyadh", dateStyle: "medium", timeStyle: "short" });
