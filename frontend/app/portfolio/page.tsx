"use client";
import type { Portfolio } from "@/lib/api";
import { fmtNum, fmtPct } from "@/lib/api";
import { limitNames, useI18n } from "@/lib/i18n";
import { useApi } from "@/lib/useApi";
import { ErrorBox } from "@/components/Common";

export default function PortfolioPage() {
  const { t, lang } = useI18n();
  const { data, error } = useApi<Portfolio>("portfolio");
  if (error) return <ErrorBox error={error} />;
  if (!data) return <p className="muted">{t("loading")}</p>;
  const a = data.allocation;
  const lim = data.risk_limits.default_per_account;
  const show = (k: string, v: number | boolean) =>
    typeof v === "boolean" ? (v ? "✓" : t("off")) : k.endsWith("_pct") ? fmtPct(v, lang) : k === "max_leverage" ? `${v}×` : fmtNum(v, lang, 0);

  return (
    <div className="stack">
      <div className="notice">{t("noAccounts")}</div>
      <section className="cards">
        <div className="card"><div className="label">{t("equity")}</div><div className="big">—</div></div>
        <div className="card"><div className="label">{t("planningCapital")}</div><div className="big">{fmtNum(a.planning_capital_sar, lang, 0)} SAR</div></div>
        <div className="card"><div className="label">{t("allocated")}</div><div className="big">{fmtNum(a.allocated_sar, lang, 0)} SAR</div></div>
        <div className="card"><div className="label">{t("optionsCap")}</div><div className="big">{fmtNum(a.options_bucket_max_sar, lang, 0)} SAR</div></div>
      </section>

      <section className="panel">
        <h2>{t("allocation")}</h2>
        <div className="meter" aria-label={t("allocated")}>
          <div style={{ inlineSize: `${(a.allocated_sar / a.planning_capital_sar) * 100}%` }} />
        </div>
        {!a.split_decided && <p className="muted">{t("splitPending")}</p>}
      </section>

      <section className="panel">
        <h2>{t("positions")}</h2>
        {data.positions.length === 0 ? <p className="muted">{t("none")}</p> : null}
      </section>

      <section className="panel">
        <h2>{t("riskLimits")}</h2>
        <table>
          <thead><tr><th>{t("limit")}</th><th>{t("value")}</th><th>{t("ceiling")}</th></tr></thead>
          <tbody>
            {Object.entries(lim).filter(([k]) => k in limitNames).map(([k, v]) => {
              const ceil = data.risk_limits.ceilings[k] ?? data.risk_limits.max_age_s[k];
              return (
                <tr key={k}>
                  <td>{limitNames[k][lang]}</td>
                  <td dir="ltr">{show(k, v)}</td>
                  <td dir="ltr" className="muted">{ceil == null ? (k === "max_leverage" ? "3× (futures)" : "—") : show(k, ceil)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>
    </div>
  );
}
