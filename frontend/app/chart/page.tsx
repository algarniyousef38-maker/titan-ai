"use client";
import { Suspense, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import type { BarsResponse, Markets } from "@/lib/api";
import { fmtNum, fmtPct, fmtTime } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { useSource } from "@/lib/source";
import { useApi } from "@/lib/useApi";
import { DemoWatermark, ErrorBox, SourcePicker } from "@/components/Common";
import { PriceChart, type IndicatorFlags } from "@/components/PriceChart";

const INTERVALS = ["15m", "1h", "4h", "1d", "1w"];

function ChartView() {
  const { t, lang } = useI18n();
  const { source, ready } = useSource();
  const params = useSearchParams();
  const router = useRouter();
  const symbol = params.get("symbol") ?? "BTCUSDT";
  const [interval, setInterval] = useState("1d");
  const [flags, setFlags] = useState<IndicatorFlags>({ sma20: true, ema50: true, bb: false, volume: true, rsi: true, macd: true });
  const markets = useApi<Markets>("markets");
  const bars = useApi<BarsResponse>(ready ? "bars" : null, { symbol, interval, source, limit: 300 });
  const flagsMemo = useMemo(() => flags, [flags]);
  const d = bars.data;
  const last = d?.bars.at(-1);
  const prev = d?.bars.at(-2);

  return (
    <div className="stack">
      <section className="toolbar">
        <label className="field">
          <span>{t("symbol")}</span>
          <select value={symbol} onChange={(e) => router.replace(`/chart?symbol=${e.target.value}`)} data-testid="symbol">
            {markets.data?.watchlist.map((w) => (
              <option key={w.symbol} value={w.symbol}>{w.symbol} — {lang === "ar" ? w.name_ar : w.name_en}</option>
            )) ?? <option value={symbol}>{symbol}</option>}
          </select>
        </label>
        <label className="field">
          <span>{t("interval")}</span>
          <select value={interval} onChange={(e) => setInterval(e.target.value)}>
            {INTERVALS.map((i) => <option key={i} value={i}>{i}</option>)}
          </select>
        </label>
        <SourcePicker />
        <fieldset className="field checks">
          <legend>{t("indicators")}</legend>
          {(Object.keys(flags) as (keyof IndicatorFlags)[]).map((k) => (
            <label key={k}>
              <input type="checkbox" checked={flags[k]} onChange={(e) => setFlags({ ...flags, [k]: e.target.checked })} />
              <span dir="ltr">{{ sma20: "SMA 20", ema50: "EMA 50", bb: "Bollinger 20,2", volume: "Volume", rsi: "RSI 14", macd: "MACD 12,26,9" }[k]}</span>
            </label>
          ))}
        </fieldset>
      </section>

      {bars.error && <ErrorBox error={bars.error} />}
      {bars.loading && !d && <p className="muted">{t("loading")}</p>}
      {d && !bars.error && (
        <section className="panel">
          <div className="quote">
            <span className="mono big" dir="ltr">{d.symbol}</span>
            <span>{t("lastClose")}: <b dir="ltr">{fmtNum(last?.close, lang, 4)}</b></span>
            {last && prev && (
              <span className={last.close >= prev.close ? "up" : "down"} dir="ltr">{fmtPct(last.close / prev.close - 1, lang)}</span>
            )}
            <span className="muted">{last ? fmtTime(last.time, lang) : ""} · {d.bars.length} {t("bars")}</span>
          </div>
          <div className="chart-wrap">
            <DemoWatermark show={d.demo} />
            <PriceChart data={d} flags={flagsMemo} />
          </div>
        </section>
      )}
    </div>
  );
}

export default function ChartPage() {
  return <Suspense><ChartView /></Suspense>;
}
