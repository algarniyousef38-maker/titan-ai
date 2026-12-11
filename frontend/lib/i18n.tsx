"use client";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

export type Lang = "ar" | "en";

const dict = {
  appName: { ar: "تايتن AI", en: "TITAN AI" },
  navDashboard: { ar: "لوحة التحكم", en: "Dashboard" },
  navChart: { ar: "الرسم البياني", en: "Chart" },
  navPortfolio: { ar: "المحفظة والمخاطر", en: "Portfolio & risk" },
  navBacktest: { ar: "اختبار الاستراتيجيات", en: "Backtest" },
  paperMode: { ar: "وضع ورقي (تجريبي)", en: "PAPER mode" },
  liveOff: { ar: "التداول الحقيقي متوقف", en: "Live trading OFF" },
  liveOn: { ar: "التداول الحقيقي مفعّل", en: "Live trading ON" },
  bannerText: {
    ar: "لا تُرسل أي أوامر حقيقية. هذه الواجهة للقراءة فقط.",
    en: "No real orders are sent. This dashboard is read-only.",
  },
  demoWatermark: { ar: "بيانات تجريبية مولّدة — ليست أسعار سوق", en: "SYNTHETIC DEMO DATA — not market prices" },
  dataSource: { ar: "مصدر البيانات", en: "Data source" },
  srcLive: { ar: "بيانات السوق (Binance)", en: "Market data (Binance)" },
  srcDemo: { ar: "تجريبية", en: "Demo" },
  useDemo: { ar: "استخدم البيانات التجريبية", en: "Use demo data" },
  backendDown: {
    ar: "الخادم الخلفي لا يعمل. شغّله أولاً (انظر README).",
    en: "Backend is not running. Start it first (see README).",
  },
  binanceDown: {
    ar: "تعذّر الوصول إلى Binance من هذا الجهاز (شبكة أو قيود جغرافية).",
    en: "Binance could not be reached from this machine (network or region block).",
  },
  noLiveSource: { ar: "لا يوجد مصدر بيانات حيّة متصل لهذا الرمز بعد.", en: "No live data source is connected for this symbol yet." },
  loading: { ar: "جاري التحميل…", en: "Loading…" },
  environment: { ar: "البيئة", en: "Environment" },
  killSwitch: { ar: "مفتاح الإيقاف الطارئ", en: "Kill switch" },
  engaged: { ar: "مفعّل", en: "Engaged" },
  notEngaged: { ar: "غير مفعّل", en: "Not engaged" },
  hardCaps: { ar: "الحدود الصارمة", en: "Hard caps" },
  planningCapital: { ar: "رأس المال المخطط", en: "Planning capital" },
  optionsCap: { ar: "حد الخيارات (IBKR)", en: "Options cap (IBKR)" },
  withdrawals: { ar: "السحب والتحويل", en: "Withdrawals & transfers" },
  blocked: { ar: "ممنوع", en: "Blocked" },
  maxLeverage: { ar: "أقصى رافعة (عقود آجلة)", en: "Max leverage (futures)" },
  markets: { ar: "الأسواق", en: "Markets" },
  market: { ar: "السوق", en: "Market" },
  source: { ar: "المصدر", en: "Source" },
  dataConnected: { ar: "البيانات", en: "Data" },
  connected: { ar: "متصل", en: "Connected" },
  notConnected: { ar: "غير متصل", en: "Not connected" },
  liveTrading: { ar: "تداول حقيقي", en: "Live trading" },
  off: { ar: "متوقف", en: "Off" },
  watchlist: { ar: "قائمة المتابعة", en: "Watchlist" },
  symbol: { ar: "الرمز", en: "Symbol" },
  name: { ar: "الاسم", en: "Name" },
  open: { ar: "عرض", en: "Open" },
  liveDataAvail: { ar: "بيانات حيّة متاحة", en: "Live data available" },
  demoOnly: { ar: "تجريبي فقط", en: "Demo only" },
  interval: { ar: "الإطار الزمني", en: "Interval" },
  indicators: { ar: "المؤشرات", en: "Indicators" },
  lastClose: { ar: "آخر إغلاق", en: "Last close" },
  change: { ar: "التغير", en: "Change" },
  bars: { ar: "شموع", en: "bars" },
  equity: { ar: "قيمة المحفظة", en: "Equity" },
  noAccounts: {
    ar: "لا يوجد حساب وسيط أو حساب ورقي متصل بعد، لذلك لا توجد أرصدة أو مراكز.",
    en: "No broker or paper account is connected yet, so there are no balances or positions.",
  },
  positions: { ar: "المراكز المفتوحة", en: "Open positions" },
  none: { ar: "لا يوجد", en: "None" },
  allocation: { ar: "توزيع رأس المال", en: "Capital allocation" },
  allocated: { ar: "المخصص للأتمتة", en: "Allocated to automation" },
  splitPending: { ar: "توزيع رأس المال على الأسواق لم يُحدد بعد (قرار المالك).", en: "Split across markets not decided yet (owner decision)." },
  riskLimits: { ar: "حدود المخاطر الافتراضية لكل حساب", en: "Default risk limits per account" },
  ceiling: { ar: "السقف الأعلى", en: "Ceiling" },
  value: { ar: "القيمة", en: "Value" },
  limit: { ar: "الحد", en: "Limit" },
  strategy: { ar: "الاستراتيجية", en: "Strategy" },
  smaCross: { ar: "تقاطع المتوسطات", en: "SMA crossover" },
  rsiRev: { ar: "ارتداد RSI", en: "RSI mean reversion" },
  buyHold: { ar: "شراء واحتفاظ", en: "Buy & hold" },
  fast: { ar: "سريع", en: "Fast" },
  slow: { ar: "بطيء", en: "Slow" },
  feeBps: { ar: "العمولة (نقطة أساس)", en: "Fee (bps)" },
  capital: { ar: "رأس المال (ريال)", en: "Capital (SAR)" },
  run: { ar: "تشغيل", en: "Run" },
  results: { ar: "النتائج", en: "Results" },
  strategyCol: { ar: "الاستراتيجية", en: "Strategy" },
  benchmark: { ar: "الشراء والاحتفاظ", en: "Buy & hold" },
  totalReturn: { ar: "العائد الكلي", en: "Total return" },
  cagr: { ar: "العائد السنوي المركب", en: "CAGR" },
  annVol: { ar: "التذبذب السنوي", en: "Annual volatility" },
  sharpe: { ar: "نسبة شارب", en: "Sharpe" },
  maxDd: { ar: "أقصى تراجع", en: "Max drawdown" },
  orders: { ar: "عدد الأوامر", en: "Orders" },
  exposure: { ar: "نسبة التعرض", en: "Exposure" },
  costs: { ar: "التكاليف المقدرة", en: "Estimated costs" },
  trades: { ar: "الصفقات", en: "Trades" },
  time: { ar: "الوقت", en: "Time" },
  action: { ar: "الإجراء", en: "Action" },
  price: { ar: "سعر التنفيذ", en: "Fill price" },
  enter: { ar: "دخول", en: "Enter" },
  exit: { ar: "خروج", en: "Exit" },
  costModel: { ar: "نموذج التكاليف", en: "Cost model" },
  notes: { ar: "ملاحظات", en: "Notes" },
  btDisclaimer: {
    ar: "نتيجة بحثية فقط وليست دليلاً على استراتيجية مربحة. تشغيل واحد داخل العينة، بدون اختبار متدحرج.",
    en: "Research output only, not evidence of a profitable strategy. Single in-sample run, no walk-forward.",
  },
  error: { ar: "خطأ", en: "Error" },
  readOnly: { ar: "للقراءة فقط", en: "Read-only" },
} as const;

export type Key = keyof typeof dict;

type Ctx = { lang: Lang; setLang: (l: Lang) => void; t: (k: Key) => string };
const I18n = createContext<Ctx | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Lang>("ar");
  useEffect(() => {
    const saved = window.localStorage.getItem("titan.lang");
    if (saved === "en" || saved === "ar") setLangState(saved);
  }, []);
  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
  }, [lang]);
  const setLang = useCallback((l: Lang) => {
    window.localStorage.setItem("titan.lang", l);
    setLangState(l);
  }, []);
  const t = useCallback((k: Key) => dict[k][lang], [lang]);
  return <I18n.Provider value={{ lang, setLang, t }}>{children}</I18n.Provider>;
}

export function useI18n(): Ctx {
  const c = useContext(I18n);
  if (!c) throw new Error("useI18n outside provider");
  return c;
}

export const marketNames: Record<string, { ar: string; en: string }> = {
  saudi_equity: { ar: "الأسهم السعودية", en: "Saudi equities" },
  us_equity: { ar: "الأسهم الأمريكية", en: "US equities" },
  us_options: { ar: "الخيارات الأمريكية", en: "US options" },
  crypto_spot: { ar: "العملات الرقمية (فوري)", en: "Crypto spot" },
  crypto_usdm_futures: { ar: "العقود الآجلة USD-M", en: "Crypto USD-M futures" },
  fx: { ar: "العملات (فوركس)", en: "FX" },
};

export const limitNames: Record<string, { ar: string; en: string }> = {
  max_position_pct: { ar: "أقصى حجم مركز", en: "Max position size" },
  risk_per_trade_pct: { ar: "المخاطرة لكل صفقة", en: "Risk per trade" },
  daily_loss_limit_pct: { ar: "حد الخسارة اليومي", en: "Daily loss limit" },
  max_drawdown_pct: { ar: "أقصى تراجع", en: "Max drawdown" },
  max_leverage: { ar: "الرافعة", en: "Leverage" },
  allow_short: { ar: "البيع على المكشوف", en: "Short selling" },
  max_spread_bps: { ar: "أقصى فارق سعري (نقطة أساس)", en: "Max spread (bps)" },
  max_slippage_bps: { ar: "أقصى انزلاق (نقطة أساس)", en: "Max slippage (bps)" },
  max_quote_age_s: { ar: "أقصى عمر للسعر (ث)", en: "Max quote age (s)" },
  max_heartbeat_age_s: { ar: "أقصى انقطاع اتصال (ث)", en: "Max heartbeat age (s)" },
  max_reconciliation_age_s: { ar: "أقصى مدة بدون مطابقة (ث)", en: "Max reconciliation age (s)" },
  duplicate_window_s: { ar: "نافذة منع التكرار (ث)", en: "Duplicate window (s)" },
  max_open_positions: { ar: "أقصى عدد مراكز", en: "Max open positions" },
};
