"use client";
import type { ApiError, Source } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { useSource } from "@/lib/source";

export function SourcePicker() {
  const { t } = useI18n();
  const { source, setSource } = useSource();
  return (
    <label className="field">
      <span>{t("dataSource")}</span>
      <select value={source} onChange={(e) => setSource(e.target.value as Source)} data-testid="source">
        <option value="binance">{t("srcLive")}</option>
        <option value="demo">{t("srcDemo")}</option>
      </select>
    </label>
  );
}

export function ErrorBox({ error }: { error: ApiError }) {
  const { t } = useI18n();
  const { source, setSource } = useSource();
  const backendDown = error.status === 0 || error.status === 500 || error.status === 504;
  return (
    <div className="error" role="alert">
      <strong>{t("error")}:</strong> {backendDown ? t("backendDown") : error.status === 502 ? t("binanceDown") : error.status === 409 ? t("noLiveSource") : error.message}
      {!backendDown && source !== "demo" && (error.status === 502 || error.status === 409) && (
        <button onClick={() => setSource("demo")}>{t("useDemo")}</button>
      )}
    </div>
  );
}

export function DemoWatermark({ show }: { show: boolean }) {
  const { t } = useI18n();
  if (!show) return null;
  return <div className="demo-mark" data-testid="demo-mark">{t("demoWatermark")}</div>;
}
