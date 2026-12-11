"use client";
import { useEffect, useRef } from "react";
import {
  CandlestickSeries, ColorType, createChart, HistogramSeries, LineSeries,
  type IChartApi, type UTCTimestamp,
} from "lightweight-charts";
import type { BarsResponse, Point } from "@/lib/api";

export type IndicatorFlags = { sma20: boolean; ema50: boolean; bb: boolean; volume: boolean; rsi: boolean; macd: boolean };

const C = { up: "#16a34a", down: "#dc2626", sma: "#f59e0b", ema: "#8b5cf6", bb: "#64748b", rsi: "#0ea5e9", macd: "#2563eb", sig: "#f97316" };
const ts = (p: Point[]) => p.map((x) => ({ time: x.time as UTCTimestamp, value: x.value }));

export function baseOptions(height: number) {
  return {
    height,
    autoSize: true,
    layout: { background: { type: ColorType.Solid, color: "#0f172a" }, textColor: "#cbd5e1", panes: { separatorColor: "#334155" } },
    grid: { vertLines: { color: "#1e293b" }, horzLines: { color: "#1e293b" } },
    timeScale: { timeVisible: true, secondsVisible: false, borderColor: "#334155" },
    rightPriceScale: { borderColor: "#334155" },
    localization: { locale: "en-US" },
  } as const;
}

export function PriceChart({ data, flags }: { data: BarsResponse; flags: IndicatorFlags }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!el.current) return;
    const chart: IChartApi = createChart(el.current, baseOptions(560));
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down,
    });
    candles.setData(data.bars.map((b) => ({ time: b.time as UTCTimestamp, open: b.open, high: b.high, low: b.low, close: b.close })));
    const ind = data.indicators;
    if (flags.sma20) chart.addSeries(LineSeries, { color: C.sma, lineWidth: 2, priceLineVisible: false, title: "SMA20" }).setData(ts(ind.sma20));
    if (flags.ema50) chart.addSeries(LineSeries, { color: C.ema, lineWidth: 2, priceLineVisible: false, title: "EMA50" }).setData(ts(ind.ema50));
    if (flags.bb) {
      for (const k of ["bb_upper", "bb_mid", "bb_lower"] as const) {
        chart.addSeries(LineSeries, { color: C.bb, lineWidth: 1, lineStyle: k === "bb_mid" ? 2 : 0, priceLineVisible: false, lastValueVisible: false })
          .setData(ts(ind[k]));
      }
    }
    if (flags.volume) {
      const v = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
      v.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
      v.setData(data.bars.map((b) => ({ time: b.time as UTCTimestamp, value: b.volume, color: b.close >= b.open ? "#16a34a66" : "#dc262666" })));
    }
    let pane = 1;
    if (flags.rsi) {
      const r = chart.addSeries(LineSeries, { color: C.rsi, lineWidth: 2, priceLineVisible: false, title: "RSI14" }, pane);
      r.setData(ts(ind.rsi14));
      r.createPriceLine({ price: 70, color: "#dc2626", lineStyle: 2, lineWidth: 1, axisLabelVisible: false, title: "" });
      r.createPriceLine({ price: 30, color: "#16a34a", lineStyle: 2, lineWidth: 1, axisLabelVisible: false, title: "" });
      pane++;
    }
    if (flags.macd) {
      chart.addSeries(HistogramSeries, { priceLineVisible: false, lastValueVisible: false }, pane)
        .setData(ind.macd_hist.map((p) => ({ time: p.time as UTCTimestamp, value: p.value, color: p.value >= 0 ? "#16a34a99" : "#dc262699" })));
      chart.addSeries(LineSeries, { color: C.macd, lineWidth: 2, priceLineVisible: false, title: "MACD" }, pane).setData(ts(ind.macd));
      chart.addSeries(LineSeries, { color: C.sig, lineWidth: 1, priceLineVisible: false, title: "Signal" }, pane).setData(ts(ind.macd_signal));
    }
    const panes = chart.panes();
    panes[0]?.setStretchFactor(3);
    for (const p of panes.slice(1)) p.setStretchFactor(1);
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [data, flags]);
  // Charts read left-to-right in both languages (time axis), so force LTR here.
  return <div dir="ltr" ref={el} className="chart" data-testid="price-chart" />;
}
