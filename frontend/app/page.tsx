"use client";
import Link from "next/link";
import type { Markets, Status } from "@/lib/api";
import { fmtNum } from "@/lib/api";
import { marketNames, useI18n } from "@/lib/i18n";
import { useApi } from "@/lib/useApi";
import { ErrorBox } from "@/components/Common";

export default function Dashboard() {
  const { t, lang } = useI18n();
  const status = useApi<Status>("status");
  const markets = useApi<Markets>("markets");
  if (status.error) return <ErrorBox error={status.error} />;
  const s = status.data;
  return (
    <div className="stack">
      <section className="cards">
        <div className="card">
          <div className="label">{t("environment")}</div>
          <div className="big paper-text">{s ? t("paperMode") : t("loading")}</div>
        </div>
        <div className="card">
          <div className="label">{t("liveTrading")}</div>
          <div className="big off-text">{s?.live_trading_enabled ? t("liveOn") : t("liveOff")}</div>
        </div>
        <div className="card">
          <div className="label">{t("killSwitch")}</div>
          <div className="big">{s ? (s.kill_switch.engaged ? t("engaged") : t("notEngaged")) : "—"}</div>
        </div>
      </section>

      {s && (
        <section className="panel">
          <h2>{t("hardCaps")}</h2>
          <div className="cards">
            <div className="card"><div className="label">{t("planningCapital")}</div><div className="big" dir="ltr">{fmtNum(s.hard_caps.planning_capital_sar, lang, 0)} SAR</div></div>
            <div className="card"><div className="label">{t("optionsCap")}</div><div className="big" dir="ltr">{fmtNum(s.hard_caps.ibkr_options_max_sar, lang, 0)} SAR</div></div>
            <div className="card"><div className="label">{t("withdrawals")}</div><div className="big off-text">{t("blocked")}</div></div>
            <div className="card"><div className="label">{t("maxLeverage")}</div><div className="big" dir="ltr">{fmtNum(s.hard_caps.max_futures_leverage, lang, 0)}×</div></div>
          </div>
        </section>
      )}

      <section className="panel">
        <h2>{t("markets")}</h2>
        {markets.error ? <ErrorBox error={markets.error} /> : (
          <table>
            <thead><tr><th>{t("market")}</th><th>{t("source")}</th><th>{t("dataConnected")}</th><th>{t("liveTrading")}</th></tr></thead>
            <tbody>
              {markets.data?.markets.map((m) => (
                <tr key={m.id}>
                  <td>{marketNames[m.id]?.[lang] ?? m.id}</td>
                  <td className="muted" dir="ltr">{m.source}</td>
                  <td><span className={`tag ${m.connected ? "ok" : "warn"}`}>{m.connected ? t("connected") : t("notConnected")}</span></td>
                  <td><span className="tag off">{t("off")}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="panel">
        <h2>{t("watchlist")}</h2>
        <table>
          <thead><tr><th>{t("symbol")}</th><th>{t("name")}</th><th>{t("market")}</th><th>{t("dataConnected")}</th><th></th></tr></thead>
          <tbody>
            {markets.data?.watchlist.map((w) => (
              <tr key={w.symbol}>
                <td dir="ltr" className="mono">{w.symbol}</td>
                <td>{lang === "ar" ? w.name_ar : w.name_en}</td>
                <td>{marketNames[w.market]?.[lang]}</td>
                <td><span className={`tag ${w.live_data ? "ok" : "warn"}`}>{w.live_data ? t("liveDataAvail") : t("demoOnly")}</span></td>
                <td><Link href={`/chart?symbol=${w.symbol}`}>{t("open")}</Link></td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
