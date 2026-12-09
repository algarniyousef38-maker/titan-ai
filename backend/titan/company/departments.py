"""TITAN CAPITAL AI: the 20 departments.

Every role maps to a `function` that exists in titan.company.functions.
A role whose data source is not configured still has its function, but the
function reports `blocked` with the reason instead of inventing output.

Headcount is the number of registered agent identities for the role.
Identities are rows in the registry; they cost nothing until a task
activates one (lazy activation). The totals add up to exactly 100,000.
"""
from __future__ import annotations

from dataclasses import dataclass

TOTAL_AGENTS = 100_000


@dataclass(frozen=True)
class Role:
    key: str
    ar: str
    en: str
    function: str        # handler key in titan.company.functions
    headcount: int


@dataclass(frozen=True)
class Department:
    key: str
    num: int
    ar: str
    en: str
    manager_ar: str
    manager_en: str
    mission_ar: str
    mission_en: str
    authorities: tuple[str, ...]     # permission codes (see PERMISSIONS)
    kpis: tuple[str, ...]            # KPI keys computed in titan.company.kpi
    roles: tuple[Role, ...]

    @property
    def headcount(self) -> int:
        return sum(r.headcount for r in self.roles)


# Permission codes. No department has a permission that moves money,
# changes risk limits or enables live trading: those do not exist as codes.
PERMISSIONS = {
    "read_market": ("قراءة بيانات السوق", "Read market data"),
    "read_portfolio": ("قراءة المحفظة", "Read portfolio"),
    "propose_trade": ("اقتراح صفقة (لا تنفيذ)", "Propose trade (no execution)"),
    "review_trade": ("مراجعة الصفقات", "Review proposals"),
    "size_position": ("تحديد حجم المركز ضمن الحدود", "Size positions within limits"),
    "submit_paper": ("إرسال أوامر ورقية عبر بوابة التنفيذ", "Submit paper orders via gateway"),
    "engage_kill_switch": ("تفعيل إيقاف الطوارئ", "Engage kill switch"),
    "propose_strategy": ("اقتراح استراتيجية", "Propose strategy"),
    "run_backtest": ("تشغيل اختبار تاريخي", "Run backtests"),
    "promote_strategy": ("ترقية إصدار استراتيجية بعد الاختبار", "Promote tested strategy version"),
    "rollback_strategy": ("التراجع عن إصدار", "Roll back strategy version"),
    "audit_read": ("قراءة كل السجلات", "Read all logs"),
    "use_local_llm": ("استخدام النموذج المحلي", "Use local LLM"),
    "use_claude": ("استخدام Claude (معطّل افتراضيًا)", "Use Claude (off by default)"),
}


def _d(num, key, ar, en, mgr_ar, mgr_en, mis_ar, mis_en, auth, kpis, roles):
    return Department(key, num, ar, en, mgr_ar, mgr_en, mis_ar, mis_en, tuple(auth), tuple(kpis),
                      tuple(Role(*r) for r in roles))


DEPARTMENTS: tuple[Department, ...] = (
    _d(1, "executive", "الإدارة التنفيذية", "Executive Office", "الرئيس التنفيذي", "Chief Executive Officer",
       "تنسيق الإدارات وإصدار التقرير اليومي ومتابعة الأهداف", "Coordinate departments, daily report, goals",
       ["read_market", "read_portfolio", "engage_kill_switch", "audit_read", "use_local_llm", "use_claude"],
       ["tasks_done", "error_rate", "report_freshness"],
       [("ceo_staff", "مكتب الرئيس التنفيذي", "CEO staff", "exec.report", 200),
        ("coordinator", "منسق الإدارات", "Department coordinator", "exec.health", 1800)]),
    _d(2, "technical", "التحليل الفني", "Technical Analysis", "مدير التحليل الفني", "Head of Technical Analysis",
       "حساب المؤشرات وتوليد الإشارات لكل أداة", "Compute indicators and signals per instrument",
       ["read_market", "propose_trade"], ["signals_generated", "signal_hit_rate"],
       [("indicator_analyst", "محلل مؤشرات", "Indicator analyst", "ta.indicators", 4000),
        ("signal_analyst", "محلل إشارات", "Signal analyst", "ta.signal", 4000)]),
    _d(3, "fundamental", "التحليل الأساسي", "Fundamental Analysis", "مدير التحليل الأساسي", "Head of Fundamentals",
       "قراءة القوائم المالية من مصادر رسمية (SEC EDGAR)", "Read filings from official sources (SEC EDGAR)",
       ["read_market"], ["filings_read"],
       [("filings_analyst", "محلل إفصاحات", "Filings analyst", "fundamental.edgar", 5000)]),
    _d(4, "quant", "التداول الكمي", "Quantitative Trading", "مدير التداول الكمي", "Head of Quant",
       "قياس العائد والتقلب والارتباط", "Measure returns, volatility, correlation",
       ["read_market", "run_backtest", "propose_trade"], ["stats_computed"],
       [("quant_researcher", "باحث كمي", "Quant researcher", "quant.stats", 6000)]),
    _d(5, "ai_forecast", "الذكاء الاصطناعي والتنبؤ", "AI & Forecasting", "مدير التنبؤ", "Head of Forecasting",
       "تنبؤ إحصائي بالتقلب والاتجاه مع قياس الخطأ", "Statistical volatility/trend forecasts with error tracking",
       ["read_market", "use_local_llm"], ["forecasts_made", "forecast_error"],
       [("forecaster", "متنبئ إحصائي", "Statistical forecaster", "ai.forecast", 6000)]),
    _d(6, "us_equities", "الأسهم الأمريكية", "US Equities", "مدير الأسهم الأمريكية", "Head of US Equities",
       "مراقبة الأسهم الأمريكية (بيانات يومية مؤجلة حتى ربط IBKR)", "Monitor US equities (delayed daily data until IBKR)",
       ["read_market", "propose_trade"], ["symbols_monitored"],
       [("us_desk", "متداول الأسهم الأمريكية", "US desk analyst", "us.monitor", 6000)]),
    _d(7, "saudi_equities", "الأسهم السعودية", "Saudi Equities", "مدير الأسهم السعودية", "Head of Saudi Equities",
       "مراقبة تداول ببيانات يومية مؤجلة (التداول يتطلب مزودًا مرخصًا ووسيطًا معتمدًا)",
       "Monitor Tadawul with delayed daily data (trading needs a licensed feed and an authorised broker)",
       ["read_market", "propose_trade"], ["symbols_monitored"],
       [("saudi_desk", "محلل السوق السعودي", "Saudi desk analyst", "saudi.monitor", 6000)]),
    _d(8, "crypto", "العملات الرقمية", "Crypto", "مدير العملات الرقمية", "Head of Crypto",
       "مراقبة وتداول العملات الرقمية (ورقي)", "Monitor and paper-trade crypto",
       ["read_market", "propose_trade"], ["symbols_monitored", "signals_generated"],
       [("crypto_desk", "متداول العملات الرقمية", "Crypto desk", "crypto.monitor", 6000)]),
    _d(9, "options", "الأوبشن والمشتقات", "Options & Derivatives", "مدير المشتقات", "Head of Derivatives",
       "تسعير الأوبشن وفحص سقف 100 ريال", "Price options and check the 100 SAR cap",
       ["read_market", "propose_trade"], ["contracts_priced"],
       [("options_pricer", "مُسعِّر أوبشن", "Options pricer", "options.price", 4000)]),
    _d(10, "macro", "الاقتصاد العالمي", "Global Macro", "مدير الاقتصاد الكلي", "Head of Macro",
       "متابعة البيانات الاقتصادية (يتطلب مفتاح FRED مجاني)", "Track macro data (needs free FRED key)",
       ["read_market"], ["releases_read"],
       [("macro_analyst", "محلل اقتصادي", "Macro analyst", "macro.monitor", 4000)]),
    _d(11, "news", "الأخبار والمشاعر", "News & Sentiment", "مدير الأخبار", "Head of News",
       "قراءة الأخبار وقياس المشاعر (يتطلب مصدر أخبار)", "Read news and score sentiment (needs a source)",
       ["read_market", "use_local_llm"], ["articles_scored"],
       [("news_analyst", "محلل أخبار", "News analyst", "news.sentiment", 5000)]),
    _d(12, "risk", "إدارة المخاطر", "Risk Management", "مدير المخاطر", "Chief Risk Officer",
       "قياس المخاطر ومراقبة الحدود وتفعيل الإيقاف عند الخرق", "Measure risk, watch limits, engage kill switch",
       ["read_portfolio", "review_trade", "size_position", "engage_kill_switch", "audit_read"],
       ["drawdown", "limit_breaches"],
       [("risk_monitor", "مراقب مخاطر", "Risk monitor", "risk.report", 3000),
        ("reviewer", "مراجع مستقل", "Independent reviewer", "review.lens", 3000)]),
    _d(13, "strategy_lab", "ابتكار الاستراتيجيات", "Strategy Innovation", "مدير الابتكار", "Head of Strategy Lab",
       "توليد صيغ جديدة من الاستراتيجيات للاختبار", "Generate strategy variants for testing",
       ["propose_strategy", "run_backtest"], ["variants_proposed"],
       [("strategist", "مصمم استراتيجيات", "Strategist", "strategy.mutate", 5000)]),
    _d(14, "backtesting", "الاختبارات التاريخية", "Backtesting", "مدير الاختبارات", "Head of Backtesting",
       "اختبار تاريخي مع تكاليف وبيانات خارج العينة", "Backtests with costs and out-of-sample data",
       ["run_backtest", "read_market"], ["backtests_run"],
       [("backtester", "مختبر تاريخي", "Backtester", "quant.backtest", 4000),
        ("research_scientist", "باحث تجارب", "Research scientist", "research.run", 1000),
        ("market_researcher", "باحث الأسواق (السعودي/الأمريكي/الكريبتو)", "Multi-market researcher",
         "research.markets", 1000)]),
    _d(15, "portfolio", "إدارة المحافظ", "Portfolio Management", "مدير المحافظ", "Head of Portfolio",
       "تقييم المراكز والأرباح والخسائر وتحديد الأحجام", "Mark positions, P&L, sizing",
       ["read_portfolio", "size_position", "submit_paper"], ["equity", "pnl"],
       [("pm", "مدير محفظة", "Portfolio manager", "portfolio.mark", 4000)]),
    _d(16, "monitoring", "مراقبة الأسواق", "Market Surveillance", "مدير المراقبة", "Head of Surveillance",
       "جلب الأسعار الحية ومتابعة جلسات الأسواق", "Fetch live quotes, follow market sessions",
       ["read_market"], ["quotes_fetched", "feed_latency"],
       [("watcher", "مراقب سوق", "Market watcher", "market.scan", 6000)]),
    _d(17, "data_eng", "هندسة البيانات", "Data Engineering", "مدير البيانات", "Head of Data",
       "فحص جودة البيانات والفجوات والتأخير", "Check data quality, gaps, staleness",
       ["read_market", "audit_read"], ["quality_checks", "issues_found"],
       [("data_engineer", "مهندس بيانات", "Data engineer", "data.quality", 5000)]),
    _d(18, "security", "الأمن السيبراني", "Cybersecurity", "مدير الأمن", "CISO",
       "التحقق من سلامة الحدود والأسرار ونطاق الشبكة", "Verify caps integrity, secrets, network binding",
       ["audit_read", "engage_kill_switch"], ["audits_passed"],
       [("sec_auditor", "مدقق أمني", "Security auditor", "security.audit", 4000)]),
    _d(19, "compliance", "التدقيق والامتثال", "Audit & Compliance", "مدير الامتثال", "Chief Compliance Officer",
       "التأكد أن كل أمر مر عبر محرك المخاطر ولا يوجد تداول حقيقي", "Ensure every order passed risk; no live orders",
       ["audit_read"], ["audits_passed"],
       [("compliance_officer", "مسؤول امتثال", "Compliance officer", "compliance.audit", 3000)]),
    _d(20, "improvement", "التطوير الذاتي وتحسين الأداء", "Self-Improvement", "مدير التطوير", "Head of Improvement",
       "تقييم الإصدارات المرشحة وترقيتها أو التراجع عنها", "Evaluate, promote or roll back candidate versions",
       ["run_backtest", "promote_strategy", "rollback_strategy"], ["promotions", "rollbacks"],
       [("improver", "مهندس تحسين", "Improvement engineer", "improve.evaluate", 3000)]),
)

DEPT_BY_KEY = {d.key: d for d in DEPARTMENTS}


def all_roles():
    for d in DEPARTMENTS:
        for r in d.roles:
            yield d, r


assert sum(d.headcount for d in DEPARTMENTS) == TOTAL_AGENTS, sum(d.headcount for d in DEPARTMENTS)
assert len(DEPARTMENTS) == 20
