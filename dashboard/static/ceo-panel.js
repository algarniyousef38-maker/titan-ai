let ceoPanel = null;

function mountCEOPanel() {
 const slot = document.getElementById("ceoSlot");
 if (!slot) return;
 if (!ceoPanel) ceoPanel = createCEOPanel();
 slot.appendChild(ceoPanel);
}

function createCEOPanel() {
 const panel = document.createElement("section");
 panel.className = "card";
 panel.dir = "rtl";
 panel.lang = "ar";
 panel.style.marginBottom = "12px";
 panel.innerHTML = `
  <h3>محادثة الرئيس التنفيذي والأقسام</h3>
  <form id="ceoForm">
   <label for="ceoDepartment">القسم</label>
   <select id="ceoDepartment" style="max-width:100%">
    <option value="">الرئيس التنفيذي والأقسام المعنية</option>
    ${(D.dept || []).map(d => `<option value="${esc(d.key)}">${esc(d.ar)}</option>`).join("")}
   </select>
   <label for="ceoQuestion" style="display:block;margin-top:8px">سؤالك أو طلب التقرير</label>
   <textarea id="ceoQuestion" dir="auto" rows="3" maxlength="4000" required
    style="display:block;width:100%;box-sizing:border-box;margin:6px 0;resize:vertical"
    placeholder="اطلب تقريرًا من مكاتب الأسهم السعودية والأمريكية والتحليل الكمي وهندسة البيانات وأبيان"></textarea>
   <button type="submit" class="primary">إرسال</button>
  </form>
  <p id="ceoStatus" class="sub" role="status"></p>
  <div id="ceoReplies" style="overflow-wrap:anywhere"></div>
  <button type="button" id="liveMarkets">توليد تقرير الأسواق الحية الآن</button>
  <p id="liveMarketsStatus" class="sub" role="status"></p>
  <div id="liveMarketsReport"></div>`;
 const find = selector => panel.querySelector(selector);
 const form = find("form");
 const question = find("#ceoQuestion");
 const send = find("[type=submit]");
 const chatStatus = find("#ceoStatus");
 const replies = find("#ceoReplies");
 form.onsubmit = async event => {
  event.preventDefault();
  const text = question.value.trim();
  if (send.disabled) return;
  if (!text) {
   chatStatus.textContent = "اكتب سؤالًا أو طلب تقرير.";
   return;
  }
  send.disabled = true;
  chatStatus.textContent = "جارٍ إعداد الرد التنفيذي…";
  try {
   const result = await api("/api/ceo/ask", {method:"POST", body:JSON.stringify({
    question: text, department: find("#ceoDepartment").value || null
   })});
   const article = document.createElement("article");
   article.innerHTML = `<h4>طلب المالك</h4>${ceoText(text)}<h4>رد الرئيس التنفيذي</h4>
    ${result.report_ts ? `<p class="sub">وقت بيانات التقرير <bdi>${esc(ftime(result.report_ts))}</bdi></p>` : ""}
    ${ceoText(result.reply)}
    ${(result.departments || []).map(d => `<h4>${esc(d.name)}</h4>${ceoText(d.text)}`).join("")}`;
   replies.prepend(article);
   if (replies.childElementCount > 10) replies.lastElementChild.remove();
   if (question.value.trim() === text) question.value = "";
   chatStatus.textContent = "وصل الرد التنفيذي.";
  } catch (error) {
   chatStatus.textContent = requestError(error, "تعذّر إعداد الرد التنفيذي. حاول مرة أخرى.");
  } finally {
   send.disabled = false;
  }
 };
 const markets = find("#liveMarkets");
 const marketStatus = find("#liveMarketsStatus");
 markets.onclick = async () => {
  markets.disabled = true;
  marketStatus.textContent = "جارٍ جلب بيانات الأسواق…";
  try {
   const report = await api("/api/reports/markets");
   find("#liveMarketsReport").innerHTML = renderLiveMarkets(report);
   marketStatus.textContent = "تم تحديث تقرير الأسواق.";
  } catch (error) {
   marketStatus.textContent = requestError(error, "تعذّر تحديث التقرير. حاول مرة أخرى.");
  } finally {
   markets.disabled = false;
  }
 };
 return panel;
}

function requestError(error, fallback) {
 try {
  const detail = JSON.parse(error.message).detail;
  return typeof detail === "string" ? detail : fallback;
 } catch {
  return fallback;
 }
}

function ceoText(text) {
 return `<p dir="auto" style="white-space:pre-wrap">${esc(text)}</p>`;
}

function marketTable(title, headers, rows) {
 return `<h4>${esc(title)}</h4><div style="overflow:auto"><table aria-label="${esc(title)}">
  <thead><tr>${headers.map(h => `<th scope="col">${esc(h)}</th>`).join("")}</tr></thead>
  <tbody>${rows.map(row => `<tr>${row.map(value => `<td><bdi>${esc(value ?? "—")}</bdi></td>`).join("")}</tr>`).join("")
  || `<tr><td colspan="${headers.length}">غير متاح</td></tr>`}</tbody></table></div>`;
}

function renderLiveMarkets(report) {
 const desks = report.desks || {};
 const prices = ["الرمز", "السعر", "العملة", "التغير اليومي", "الحجم", "المصدر"];
 const priceRow = r => [r.symbol, num(r.price, 6), r.currency, pct(r.chg_1d), num(r.volume, 0), r.source];
 const stockTable = (key, title) => {
  const data = desks[key]?.data;
  const rows = (data?.rows || []).map(r => [
   r.name_ar ? `${r.symbol} · ${r.name_ar}` : r.symbol, ...priceRow(r).slice(1),
   r.date, num(r.rsi14), num(r.sma20), num(r.sma50), pct(r.vol20_ann)
  ]);
  return marketTable(title, [...prices, "تاريخ الشمعة", "RSI 14", "SMA 20", "SMA 50", "تقلب ٢٠ يومًا"], rows)
   + (data?.errors?.length ? ceoText(data.errors.join("\n")) : "");
 };
 const crypto = report.crypto || {};
 const quant = desks.quant?.status === "ok" ? desks.quant.data : {};
 const quantRows = Object.entries(quant).filter(([key]) => key !== "correlation" && key !== "errors")
  .map(([symbol, r]) => [symbol, num(r.bars, 0), pct(r.ann_vol), pct(r.ret_1y),
   pct(r.max_drawdown), num(r.sharpe_0rf), pct(r.var95_1bar)]);
 return `<p class="sub">وقت التقرير <bdi>${esc(ftime(report.ts))}</bdi> · قد تتأخر بيانات الأسعار</p>`
  + stockTable("saudi_equities", "الأسهم السعودية")
  + stockTable("us_equities", "الأسهم الأمريكية")
  + `<p class="sub">مصدر تسعير أبيان الورقي <bdi>${esc(report.sources?.abyan_paper_quotes || "غير متاح")}</bdi></p>`
  + marketTable("العملات الرقمية", prices, (crypto.rows || []).map(priceRow))
  + (crypto.missing?.length ? ceoText(`غير متاح: ${crypto.missing.join("، ")}`) : "")
  + marketTable("التحليل الكمي", ["الرمز", "الشموع", "التقلب السنوي", "عائد سنة", "أقصى تراجع", "شارب", "VaR 95%"], quantRows);
}
