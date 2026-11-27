// PO Desk front end. Plain JS, no build step.
// The UI hides buttons a user can't use, but that is convenience only:
// every rule is enforced again by the API (see app/workflow.py).
"use strict";

let ME = null;
const view = document.getElementById("view");

// ------------------------------------------------------------ helpers
// h() builds DOM nodes; text always goes in via textContent, never innerHTML,
// so a vendor name like "<script>" is shown, not run.
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

async function api(method, path, body, isForm) {
  const opts = { method, headers: {}, credentials: "same-origin" };
  if (body !== undefined) {
    if (isForm) opts.body = body;
    else { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  }
  let res;
  try { res = await fetch(path, opts); }
  catch { throw { status: 0, detail: "Can't reach the server. Check your connection and try again.", errors: [] }; }
  const data = await res.json().catch(() => ({}));
  // Session expired mid-use: drop back to the login screen (once).
  if (res.status === 401 && ME && !path.startsWith("/api/auth/")) { ME = null; route(); }
  if (!res.ok) throw { status: res.status, detail: data.detail || "Something went wrong.", errors: data.errors || [] };
  return data;
}

function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 4000);
}

const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 2 });
const money = (p) => (p === null || p === undefined ? "—" : inr.format(p / 100));
const plainMoney = (p) => (p === null || p === undefined ? "" : (p / 100).toFixed(2));
const dmy = (iso) => (iso ? iso.slice(0, 10).split("-").reverse().join("-") : "");
const when = (iso) => new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
const badge = (s) => h("span", { class: `badge ${s}` }, s);
const go = (hash) => { if (location.hash === hash) route(); else location.hash = hash; };

// ------------------------------------------------------------ routing
window.addEventListener("hashchange", route);
document.getElementById("logout").addEventListener("click", async () => {
  await api("POST", "/api/auth/logout").catch(() => {});
  ME = null; go("#/login");
});

async function route() {
  if (!ME) {
    try { ME = await api("GET", "/api/auth/me"); } catch { ME = null; }
  }
  const bar = document.getElementById("topbar");
  bar.hidden = !ME;
  if (ME) document.getElementById("who").textContent = `${ME.full_name} · ${ME.roles.join(" + ").toLowerCase()}`;
  const hash = location.hash || "#/";
  if (!ME) return renderLogin();
  const m = hash.match(/^#\/po\/(\d+)$/);
  if (m) return renderPO(+m[1]);
  if (hash === "#/new") return renderNew();
  return renderList();
}

// ------------------------------------------------------------ login
function renderLogin() {
  const err = h("div", { class: "notice bad", hidden: true });
  const user = h("input", { id: "u", autocomplete: "username", required: true });
  const pass = h("input", { id: "p", type: "password", autocomplete: "current-password", required: true });
  const form = h("form", { class: "card login", onsubmit: async (e) => {
      e.preventDefault(); err.hidden = true;
      try {
        ME = await api("POST", "/api/auth/login", { username: user.value, password: pass.value });
        go("#/");
      } catch (x) { err.textContent = x.detail; err.hidden = false; }
    } },
    h("h1", {}, "Sign in"),
    h("p", { class: "muted" }, "PEP Brands purchase orders"),
    err,
    h("label", { for: "u" }, "Username"), user, h("div", { style: "height:10px" }),
    h("label", { for: "p" }, "Password"), pass, h("div", { style: "height:14px" }),
    h("button", { class: "primary", type: "submit" }, "Sign in"));
  view.replaceChildren(form);
  user.focus();
}

// ------------------------------------------------------------ list
let listTab = null;
async function renderList() {
  const isC = ME.roles.includes("CREATOR"), isA = ME.roles.includes("APPROVER");
  const tabs = [];
  if (isA) tabs.push(["queue", "Waiting for my decision"]);
  if (isC) tabs.push(["mine", "My POs"]);
  if (isA) tabs.push(["all", "All POs I can see"]);
  if (!tabs.find(([k]) => k === listTab)) listTab = tabs[0][0];

  let pos = [];
  try { pos = await api("GET", "/api/pos"); }
  catch (x) { view.replaceChildren(h("div", { class: "notice bad" }, x.detail)); return; }
  const shown = pos.filter((p) =>
    listTab === "queue" ? p.status === "SUBMITTED" && !p.is_mine :
    listTab === "mine" ? p.is_mine : true);

  const tabBar = h("div", { class: "tabs" }, tabs.map(([k, label]) =>
    h("button", { class: k === listTab ? "active" : "", onclick: () => { listTab = k; renderList(); } },
      label, k === "queue" ? ` (${pos.filter((p) => p.status === "SUBMITTED" && !p.is_mine).length})` : "")));

  const table = shown.length ? h("table", {},
    h("thead", {}, h("tr", {}, ["PO number", "Date", "Vendor", "Created by", "Status"].map((t) => h("th", {}, t)), h("th", { class: "num" }, "Total"))),
    h("tbody", {}, shown.map((p) => h("tr", { class: "clickable", onclick: () => go(`#/po/${p.id}`) },
      h("td", {}, p.po_number || h("span", { class: "muted" }, "(no number yet)")),
      h("td", {}, dmy(p.po_date)), h("td", {}, p.vendor_name || ""),
      h("td", {}, p.is_mine ? "You" : p.created_by), h("td", {}, badge(p.status)),
      h("td", { class: "num" }, money(p.document_total_paise))))))
    : h("p", { class: "muted" }, listTab === "queue" ? "Nothing is waiting for you. 🎉" : "No POs here yet.");

  view.replaceChildren(
    h("div", { class: "row" }, h("h1", {}, "Purchase orders"), h("span", { class: "spacer" }),
      isC ? h("a", { class: "btn primary", href: "#/new" }, "+ New PO") : null),
    tabBar, h("div", { class: "card" }, table));
}

// ------------------------------------------------------------ new PO
function renderNew() {
  const err = h("div", { class: "notice bad", hidden: true });
  const file = h("input", { type: "file", accept: "application/pdf,.pdf" });
  const btn = h("button", { class: "primary" }, "Upload and read");
  btn.onclick = async () => {
    err.hidden = true;
    const f = file.files[0];
    if (!f) { err.textContent = "Choose a PDF first."; err.hidden = false; return; }
    if (f.size > 5 * 1024 * 1024) { err.textContent = "The PDF is larger than 5 MB."; err.hidden = false; return; }
    const fd = new FormData(); fd.append("file", f);
    btn.disabled = true; btn.textContent = "Reading…";
    try { const po = await api("POST", "/api/pos/upload", fd, true); go(`#/po/${po.id}`); }
    catch (x) { err.textContent = x.detail; err.hidden = false; }
    finally { btn.disabled = false; btn.textContent = "Upload and read"; }
  };
  const manual = h("button", {}, "Start a blank PO instead");
  manual.onclick = async () => {
    try { const po = await api("POST", "/api/pos", {}); go(`#/po/${po.id}`); }
    catch (x) { err.textContent = x.detail; err.hidden = false; }
  };
  view.replaceChildren(h("h1", {}, "New purchase order"), err,
    h("div", { class: "card" },
      h("h2", {}, "Upload the PO PDF"),
      h("p", { class: "muted" }, "Digital PDFs are read automatically. You'll review every value before submitting. Max 5 MB."),
      h("div", { class: "drop" }, file), h("div", { style: "height:12px" }), btn),
    h("div", { class: "card" }, h("h2", {}, "No PDF?"), manual));
}

// ------------------------------------------------------------ PO page
async function renderPO(id, flash) {
  let po;
  try { po = await api("GET", `/api/pos/${id}`); }
  catch (x) { view.replaceChildren(h("div", { class: "notice bad" }, x.detail), h("a", { href: "#/" }, "← Back to list")); return; }

  const editable = po.can_edit;
  const errs = {}; // field -> message
  const fieldErr = (f) => errs[f] ? h("div", { class: "field-error" }, errs[f]) : null;
  const showErrors = (list) => { for (const k in errs) delete errs[k]; for (const e of list || []) errs[e.field] = e.message; };
  showErrors(po.errors);

  const msg = h("div");
  if (flash) msg.append(h("div", { class: `notice ${flash[0]}` }, flash[1]));

  // header fields
  const inp = {
    po_number: h("input", { value: po.po_number || "", disabled: !editable }),
    po_date: h("input", { value: dmy(po.po_date), placeholder: "DD-MM-YYYY", disabled: !editable }),
    vendor_name: h("input", { value: po.vendor_name || "", disabled: !editable }),
    document_total_paise: h("input", { value: plainMoney(po.document_total_paise), inputmode: "decimal", disabled: !editable }),
  };
  const fieldBox = (key, label) => h("div", {}, h("label", {}, label), inp[key], h("div", { "data-err": key }));

  // line items
  const rows = po.line_items.map((li) => ({
    sku: li.sku || "", description: li.description || "", quantity: li.quantity || "",
    unit_price: plainMoney(li.unit_price_paise), line_total: plainMoney(li.line_total_paise),
  }));
  const tbody = h("tbody");
  const paintRows = () => {
    tbody.replaceChildren(...rows.map((r, i) => {
      const cell = (k, cls, f) => {
        const el = h("input", { value: r[k], disabled: !editable, class: cls || "", "data-field": `line_items[${i}].${f || k}` });
        el.oninput = () => (r[k] = el.value);
        return h("td", {}, el);
      };
      return h("tr", {}, h("td", { class: "muted" }, i + 1), cell("sku"), cell("description"),
        cell("quantity", "", "quantity"), cell("unit_price", "", "unit_price_paise"), cell("line_total", "", "line_total_paise"),
        editable ? h("td", {}, h("button", { class: "link", title: "Remove row", onclick: () => { rows.splice(i, 1); paintRows(); } }, "✕")) : null);
    }));
    markErrors();
  };
  const items = h("table", { class: "items" },
    h("thead", {}, h("tr", {}, h("th", {}, "#"), h("th", {}, "SKU"), h("th", {}, "Description"), h("th", {}, "Qty"),
      h("th", {}, "Unit price ₹"), h("th", {}, "Line total ₹"), editable ? h("th") : null)), tbody);

  function markErrors() {
    for (const [k, el] of Object.entries(inp)) {
      el.classList.toggle("invalid", !!errs[k]);
      const slot = view.querySelector(`[data-err="${k}"]`) || null;
      if (slot) slot.replaceChildren(fieldErr(k) || "");
    }
    tbody.querySelectorAll("input[data-field]").forEach((el) => {
      el.classList.toggle("invalid", !!errs[el.dataset.field]);
      el.title = errs[el.dataset.field] || "";
    });
  }

  const payload = () => ({
    po_number: inp.po_number.value, po_date: inp.po_date.value, vendor_name: inp.vendor_name.value,
    document_total: inp.document_total_paise.value, line_items: rows,
  });

  async function save(quiet) {
    try {
      const updated = await api("PUT", `/api/pos/${id}`, payload());
      if (!quiet) renderPO(id, ["ok", "Saved."]);
      return updated;
    } catch (x) {
      showErrors(x.errors); markErrors(); errorList(x);
      return null;
    }
  }
  function errorList(x) {
    msg.replaceChildren(h("div", { class: "notice bad" }, x.detail,
      x.errors && x.errors.length ? h("ul", {}, x.errors.map((e) => h("li", {}, `${label(e.field)}: ${e.message}`))) : null));
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  // checks panel
  const c = po.checks || {};
  const checks = h("div", { class: "card" }, h("h2", { style: "margin-top:0" }, "Checks"),
    h("table", {}, h("tbody", {},
      h("tr", {}, h("td", {}, "Printed PO total"), h("td", { class: "num" }, money(po.document_total_paise))),
      h("tr", {}, h("td", {}, "Sum of line totals"), h("td", { class: "num" },
        c.line_items_checked === false ? "Line items not checked" : money(c.calculated_total_paise))),
      h("tr", {}, h("td", {}, "Totals match (within ₹1)"), h("td", { class: "num" },
        c.totals_match === true ? "✅ Yes" : c.totals_match === false ? "❌ No" : "—")))),
    po.errors.length
      ? h("div", { class: "notice warn", style: "margin:12px 0 0" }, `${po.errors.length} problem(s) to fix before submitting:`,
          h("ul", {}, po.errors.map((e) => h("li", {}, `${label(e.field)}: ${e.message}`))))
      : h("div", { class: "notice ok", style: "margin:12px 0 0" }, "All checks pass."));

  // actions
  const actions = h("div", { class: "row" });
  if (editable) {
    actions.append(
      h("button", { onclick: () => save(false) }, "Save draft"),
      h("button", { onclick: () => { rows.push({ sku: "", description: "", quantity: "", unit_price: "", line_total: "" }); paintRows(); } }, "+ Add line"),
      h("span", { class: "spacer" }),
      h("button", { class: "primary", onclick: async () => {
        if (!(await save(true))) return;
        try { await api("POST", `/api/pos/${id}/submit`, {}); renderPO(id, ["ok", po.status === "REJECTED" ? "Resubmitted for approval." : "Submitted for approval."]); }
        catch (x) { showErrors(x.errors); markErrors(); errorList(x); }
      } }, po.status === "REJECTED" ? "Save and resubmit" : "Save and submit"));
  }
  let decision = null;
  if (po.can_decide) {
    const reason = h("textarea", { rows: 2, placeholder: "Reason (required to reject)" });
    decision = h("div", { class: "card" }, h("h2", { style: "margin-top:0" }, "Your decision"),
      h("label", {}, "Remark / reason"), reason, h("div", { style: "height:10px" }),
      h("div", { class: "row" },
        h("button", { class: "good", onclick: async (e) => {
          e.target.disabled = true;
          try { await api("POST", `/api/pos/${id}/approve`, { remark: reason.value }); renderPO(id, ["ok", "Approved."]); }
          catch (x) { errorList(x); e.target.disabled = false; }
        } }, "Approve"),
        h("button", { class: "danger", onclick: async (e) => {
          if (!reason.value.trim()) { errorList({ detail: "Please give a reason for rejecting.", errors: [] }); reason.classList.add("invalid"); reason.focus(); return; }
          e.target.disabled = true;
          try { await api("POST", `/api/pos/${id}/reject`, { reason: reason.value }); renderPO(id, ["ok", "Rejected. The creator has been sent back the reason."]); }
          catch (x) { errorList(x); e.target.disabled = false; }
        } }, "Reject")));
  } else if (po.status === "SUBMITTED" && po.is_mine) {
    decision = h("div", { class: "notice info" }, "Waiting for a Finance approver. You can't approve your own PO.");
  }

  // banners
  const banners = [];
  if (po.status === "REJECTED" && po.rejection_reason)
    banners.push(h("div", { class: "notice bad" }, h("strong", {}, `Rejected by ${po.decided_by}: `), po.rejection_reason,
      po.is_mine ? " — fix the PO below and resubmit." : ""));
  if (po.status === "APPROVED")
    banners.push(h("div", { class: "notice ok" }, `Approved by ${po.decided_by} on ${when(po.decided_at)}. This PO is final.`));
  if (po.extraction_method === "unreadable" && editable)
    banners.push(h("div", { class: "notice warn" }, po.extraction_message || "This PDF can't be read automatically. Please enter the details by hand."));
  else if (po.extraction_message && editable)
    banners.push(h("div", { class: "notice info" }, po.extraction_message));

  const history = h("table", {},
    h("thead", {}, h("tr", {}, ["When", "Who", "Action", "Status", "Remark"].map((t) => h("th", {}, t)))),
    h("tbody", {}, po.history.map((e) => h("tr", {},
      h("td", {}, when(e.at)), h("td", {}, e.by), h("td", {}, e.action),
      h("td", {}, e.from_status && e.from_status !== e.to_status ? `${e.from_status} → ${e.to_status}` : e.to_status),
      h("td", {}, e.remark || "")))));

  view.replaceChildren(...[
    h("a", { href: "#/" }, "← All POs"),
    h("div", { class: "row", style: "margin-top:8px" },
      h("h1", { style: "margin:0" }, po.po_number || "New PO"), badge(po.status), h("span", { class: "spacer" }),
      po.has_pdf ? h("a", { class: "btn", href: `/api/pos/${id}/pdf`, target: "_blank", rel: "noopener" }, "📄 Original PDF") : null),
    h("p", { class: "muted" }, `Created by ${po.is_mine ? "you" : po.created_by} · read by: ${methodLabel(po.extraction_method)}`),
    msg, ...banners, decision,
    h("div", { class: "card" },
      h("div", { class: "grid" }, fieldBox("po_number", "PO number"), fieldBox("po_date", "PO date"),
        fieldBox("vendor_name", "Vendor"), fieldBox("document_total_paise", "PO total ₹ (as printed)")),
      h("h2", {}, "Line items"), items, h("div", { style: "height:12px" }), actions),
    checks,
    h("div", { class: "card" }, h("h2", { style: "margin-top:0" }, "History"), history),
  ].filter(Boolean));
  paintRows();
}

function methodLabel(m) {
  return { text_layer: "text layer (digital PDF)", ocr: "OCR (scanned)", unreadable: "manual entry (PDF unreadable)", manual: "manual entry" }[m] || m;
}
function label(field) {
  const m = field.match(/^line_items\[(\d+)\]\.(\w+)$/);
  const names = { po_number: "PO number", po_date: "PO date", vendor_name: "Vendor", document_total_paise: "PO total",
    quantity: "quantity", unit_price_paise: "unit price", line_total_paise: "line total", sku: "SKU", description: "description", reason: "Reason" };
  if (m) return `Line ${+m[1] + 1} ${names[m[2]] || m[2]}`;
  return names[field] || field;
}

route();
