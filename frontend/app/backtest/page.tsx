"use client";
import { useState } from "react";
import type { BacktestResponse, Markets, Metrics } from "@/lib/api";
import { fmtNum, fmtPct, fmtTime } from "@/lib/api";
import { useI18n, type Key } from "@/lib/i18n";
import { useSource } from "@/lib/source";
import { useApi } from "@/lib/useApi";
import { DemoWatermark, ErrorBox, SourcePicker } from "@/components/Common";
import { EquityChart } from "@/components/EquityChart";

type Form = { symbol: string; interval: string; strategy: string; fast: number; slow: number; fee_bps: number; capital_sar: number };

const ROWS: { key: keyof Metrics; label: Key; kind: "pct" | "num" | "int" | "sar" }[] = [
  { key: "total_return", label: "totalReturn", kind: "pct" },
  { key: "cagr", label: "cagr", kind: "pct" },
  { key: "ann_vol", label: "annVol", kind: "pct" },
  { key: "sharpe", label: "sharpe", kind: "num" },
  { key: "max_drawdown", label: "maxDd", kind: "pct" },
  { key: "orders", label: "orders", kind: "int" },
  { key: "exposure", label: "exposure", kind: "pct" },
  { key: "costs_paid_est", label: "costs", kind: "sar" },
];

export default function BacktestPage() {
  const { t, lang } = useI18n();
  const { source } = useSource();
  const markets = useApi<Markets>("markets");
  const [form, setForm] = useState<Form>({ symbol: "BTCUSDT", interval: "1d", strategy: "sma_cross", fast: 20, slow: 50, fee_bps: 10, capital_sar: 1000 });
  const [query, setQuery] = useState<Record<string, string | number> | null>(null);
  const res = useApi<BacktestResponse>(query ? "backtest" : null, query ?? undefined);
  const d = res.data;
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setForm({ ...form, [k]: v });
  const fmt = (v: number | null | undefined, kind: string) =>
    kind === "pct" ? fmtPct(v, lang) : kind === "int" ? fmtNum(v, lang, 0) : kind === "sar" ? `${fmtNum(v, lang, 2)} SAR` : fmtNum(v, lang, 2);

  return (
    <div className="stack">
      <form className="toolbar" onSubmit={(e) => { e.preventDefault(); setQuery({ ...form, source, limit: 500 }); }}>
        <label className="field"><span>{t("symbol")}</span>
          <select value={form.symbol} onChange={(e) => set("symbol", e.target.value)}>
            {markets.data?.watchlist.map((w) => <option key={w.symbol} value={w.symbol}>{w.symbol}</option>)}
          </select>
        </label>
        <label className="field"><span>{t("interval")}</span>
          <select value={form.interval} onChange={(e) => set("interval", e.target.value)}>
            {["1h", "4h", "1d", "1w"].map((i) => <option key={i}>{i}</option>)}
          </select>
        </label>
        <label className="field"><span>{t("strategy")}</span>
          <select value={form.strategy} onChange={(e) => set("strategy", e.target.value)} data-testid="strategy">
            <option value="sma_cross">{t("smaCross")}</option>
            <option value="rsi_reversion">{t("rsiRev")}</option>
            <option value="buy_hold">{t("buyHold")}</option>
          </select>
        </label>
        {form.strategy === "sma_cross" && (<>
          <label className="field small"><span>{t("fast")}</span><input type="number" min={2} max={200} value={form.fast} onChange={(e) => set("fast", +e.target.value)} /></label>
          <label className="field small"><span>{t("slow")}</span><input type="number" min={3} max={400} value={form.slow} onChange={(e) => set("slow", +e.target.value)} /></label>
        </>)}
        <label className="field small"><span>{t("feeBps")}</span><input type="number" min={0} max={100} step={0.5} value={form.fee_bps} onChange={(e) => set("fee_bps", +e.target.value)} /></label>
        <label className="field small"><span>{t("capital")}</span><input type="number" min={1} max={5000} value={form.capital_sar} onChange={(e) => set("capital_sar", +e.target.value)} /></label>
        <SourcePicker />
        <button type="submit" className="primary" data-testid="run">{t("run")}</button>
      </form>

      <div className="notice">{t("btDisclaimer")}</div>
      {res.error && <ErrorBox error={res.error} />}
      {res.loading && <p className="muted">{t("loading")}</p>}
      {d && !res.error && (<>
        <section className="panel">
          <h2>{t("results")} — <span dir="ltr">{d.symbol} {d.interval}</span></h2>
          <div className="chart-wrap">
            <DemoWatermark show={d.demo} />
            <EquityChart data={d} labels={{ strategy: t("strategyCol"), benchmark: t("benchmark") }} />
          </div>
        </section>
        <section className="grid2">
          <div className="panel">
            <table data-testid="metrics">
              <thead><tr><th></th><th>{t("strategyCol")}</th><th>{t("benchmark")}</th></tr></thead>
              <tbody>
                {ROWS.map((r) => (
                  <tr key={r.key}>
                    <td>{t(r.label)}</td>
                    <td dir="ltr">{fmt(d.metrics[r.key], r.kind)}</td>
                    <td dir="ltr" className="muted">{r.key in d.benchmark_metrics ? fmt(d.benchmark_metrics[r.key], r.kind) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <h3>{t("costModel")}</h3>
            <p className="muted" dir="ltr">fee {d.cost_model.fee_bps} bps · half-spread {d.cost_model.half_spread_bps} bps · slippage {d.cost_model.slippage_bps} bps</p>
            <h3>{t("notes")}</h3>
            <ul className="muted" dir="ltr">{d.notes.map((n) => <li key={n}>{n}</li>)}</ul>
          </div>
          <div className="panel scroll">
            <h3>{t("trades")} ({d.trades.length})</h3>
            <table>
              <thead><tr><th>{t("time")}</th><th>{t("action")}</th><th>{t("price")}</th></tr></thead>
              <tbody>
                {d.trades.map((tr) => (
                  <tr key={tr.time}>
                    <td>{fmtTime(tr.time, lang)}</td>
                    <td className={tr.to > tr.from ? "up" : "down"}>{tr.to > tr.from ? t("enter") : t("exit")}</td>
                    <td dir="ltr">{fmtNum(tr.price, lang, 4)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </>)}
    </div>
  );
}
