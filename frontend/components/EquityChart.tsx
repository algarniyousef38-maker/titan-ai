"use client";
import { useEffect, useRef } from "react";
import { createChart, createSeriesMarkers, LineSeries, type UTCTimestamp } from "lightweight-charts";
import type { BacktestResponse } from "@/lib/api";
import { baseOptions } from "./PriceChart";

export function EquityChart({ data, labels }: { data: BacktestResponse; labels: { strategy: string; benchmark: string } }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, baseOptions(380));
    const eq = chart.addSeries(LineSeries, { color: "#22c55e", lineWidth: 2, title: labels.strategy, priceLineVisible: false });
    eq.setData(data.equity.map((p) => ({ time: p.time as UTCTimestamp, value: p.value })));
    chart.addSeries(LineSeries, { color: "#94a3b8", lineWidth: 1, lineStyle: 2, title: labels.benchmark, priceLineVisible: false })
      .setData(data.benchmark.map((p) => ({ time: p.time as UTCTimestamp, value: p.value })));
    createSeriesMarkers(eq, data.trades.map((tr) => ({
      time: tr.time as UTCTimestamp,
      position: tr.to > tr.from ? "belowBar" : "aboveBar",
      color: tr.to > tr.from ? "#22c55e" : "#ef4444",
      shape: tr.to > tr.from ? "arrowUp" : "arrowDown",
    })));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [data, labels.strategy, labels.benchmark]);
  return <div dir="ltr" ref={el} className="chart short" data-testid="equity-chart" />;
}
