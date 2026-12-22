"""Broker directory shown in the command center and the virtual HQ.

Status strings describe what is actually connected in this process; nothing is
reported as connected unless the runtime holds a working adapter for it.
"""
from __future__ import annotations

from titan.adapters.abyan import AbyanBroker


def directory(rt) -> list[dict]:
    testnet = getattr(rt, "execution_venue", "") == "Binance Spot testnet"
    abyan = getattr(rt, "abyan", None)
    et = getattr(rt, "etoro", None)
    et_state = (rt.store.get("etoro:status") or {}).get("state") if et else None
    et_on = bool(et and et.connected)
    return [
        {"key": "paper", "ar": "المحاكي الورقي", "en": "Paper simulator", "markets": ["crypto_spot"],
         "status": "connected", "mode": "PAPER", "detail_en": f"connected ({getattr(rt, 'execution_venue', '')})",
         "detail_ar": "متصل (محاكاة محلية)" if not testnet else "متصل (شبكة اختبار Binance)"},
        {"key": "binance", "ar": "Binance", "en": "Binance", "markets": ["crypto_spot"],
         "status": "testnet" if testnet else "data_only", "mode": "PAPER",
         "detail_en": "market data: public API. Execution: " + ("Spot TESTNET (test funds)" if testnet
                                                                 else "not connected (needs testnet keys)"),
         "detail_ar": "بيانات عامة. التنفيذ: " + ("شبكة الاختبار (أموال تجريبية)" if testnet else "غير متصل (يحتاج مفاتيح testnet)")},
        {"key": "abyan", "ar": "أبيان تداول", "en": "Abyan Trading", "markets": ["us_equity", "us_options"],
         "status": "paper_only" if isinstance(abyan, AbyanBroker) else "not_configured", "mode": "PAPER",
         "detail_en": "paper simulation via ExecutionGateway; live: unavailable (no public server API, "
                      "orders need in-app confirmation)",
         "detail_ar": "محاكاة ورقية عبر بوابة التنفيذ؛ الحي غير متاح (لا توجد واجهة برمجية عامة، والأوامر تحتاج تأكيدًا داخل التطبيق)"},
        {"key": "etoro", "ar": "eToro", "en": "eToro",
         "markets": ["stocks", "etf", "crypto_spot", "fx", "indices", "commodities"],
         "status": "paper_only" if et_on else "not_configured", "mode": "PAPER",
         "detail_en": "official MCP server, read-only; paper simulation via ExecutionGateway; real trading disabled in code. "
                      + ("connected" if et_on else "key refused by eToro" if et_state == "auth_failed" else "not connected"),
         "detail_ar": "الخادم الرسمي للقراءة فقط؛ محاكاة ورقية عبر بوابة التنفيذ؛ التداول الحقيقي معطل برمجيًا. "
                      + ("متصل" if et_on else "المفتاح مرفوض من eToro" if et_state == "auth_failed" else "غير متصل")},
        {"key": "ibkr", "ar": "Interactive Brokers", "en": "Interactive Brokers", "markets": ["us_equity", "us_options"],
         "status": "not_configured", "mode": "PAPER",
         "detail_en": "not connected (needs IB Gateway + paper account login)",
         "detail_ar": "غير متصل (يحتاج IB Gateway وتسجيل دخول الحساب التجريبي)"},
        {"key": "sahmk", "ar": "SAHMK (بيانات السوق السعودي)", "en": "SAHMK (Saudi market data)",
         "markets": ["saudi_equity"], "status": "not_configured", "mode": "DATA",
         "detail_en": ("API key set; data client not implemented yet" if rt.secrets_has("sahmk_api_key")
                       else "not configured (needs SAHMK API key; data only, no order routing)"),
         "detail_ar": ("المفتاح محفوظ؛ عميل البيانات لم يُنفَّذ بعد" if rt.secrets_has("sahmk_api_key")
                       else "غير مهيأ (يحتاج مفتاح SAHMK؛ بيانات فقط بلا تنفيذ أوامر)")},
        {"key": "saudi", "ar": "وسيط سعودي (تداول)", "en": "Saudi broker", "markets": ["saudi_equity"],
         "status": "unavailable", "mode": "PAPER",
         "detail_en": "not connected (no verified authorized execution API)",
         "detail_ar": "غير متصل (لا توجد واجهة تنفيذ معتمدة موثقة)"},
    ]
