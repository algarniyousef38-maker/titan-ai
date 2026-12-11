"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import type { Status } from "@/lib/api";
import { useI18n, type Key } from "@/lib/i18n";
import { useApi } from "@/lib/useApi";

const NAV: { href: string; key: Key }[] = [
  { href: "/", key: "navDashboard" },
  { href: "/chart", key: "navChart" },
  { href: "/portfolio", key: "navPortfolio" },
  { href: "/backtest", key: "navBacktest" },
];

export function ModeBanner() {
  const { t } = useI18n();
  const { data } = useApi<Status>("status");
  const live = data?.live_trading_enabled === true;
  return (
    <div className={`mode-banner ${live ? "live" : "paper"}`} role="status" data-testid="mode-banner">
      <span className="pill">{live ? t("liveOn") : t("paperMode")}</span>
      {!live && <span className="pill off">{t("liveOff")}</span>}
      <span>{t("bannerText")}</span>
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const { t, lang, setLang } = useI18n();
  const path = usePathname();
  return (
    <>
      <ModeBanner />
      <header className="top">
        <div className="brand">{t("appName")}</div>
        <nav>
          {NAV.map((n) => (
            <Link key={n.href} href={n.href} className={path === n.href ? "active" : ""}>{t(n.key)}</Link>
          ))}
        </nav>
        <button className="lang" onClick={() => setLang(lang === "ar" ? "en" : "ar")} aria-label="language">
          {lang === "ar" ? "English" : "العربية"}
        </button>
      </header>
      <main>{children}</main>
    </>
  );
}

