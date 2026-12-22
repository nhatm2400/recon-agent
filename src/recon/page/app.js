const $ = (id) => document.getElementById(id);
const money = (n) => `${n.toLocaleString("vi-VN")} đ`;
const day = (iso) => iso.split("-").reverse().slice(0, 2).join("/");
const time = (iso) => new Date(iso).toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" });
const bare = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/g, "d").replace(/Đ/g, "D").toUpperCase();

const NAMES = {
  unknown: "Cần quyết định",
  wrong_ref: "Gắn tiền vào đơn",
  missing_record: "Thiếu bản ghi",
  refund_unrecorded: "Hoàn tiền chưa ghi",
  duplicate: "Trả hai lần",
  timing: "Tiền về kỳ sau",
  fee_mismatch: "Cổng thu sai phí",
  ok: "Không phải lỗi",
  done: "Đã duyệt",
};
const state = { group: "unknown", q: "", rows: [], ref: "" };

// Mọi chữ trên trang đều đi qua đây dưới dạng text, vì nội dung chuyển khoản do người lạ viết.
function h(tag, props = {}, ...children) {
  const el = Object.assign(document.createElement(tag), props);
  el.append(...children.flat().filter((c) => c || c === 0));
  return el;
}

async function api(path, data) {
  const options = data && {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ actor: $("actor").value, ...data }),
  };
  const response = await fetch(`/api/${path}`, options || {});
  const found = await response.json();
  if (!response.ok) throw new Error(found.error);
  return found;
}

let hiding;
function toast(text, { error = false, undo } = {}) {
  const el = $("toast");
  el.className = error ? "error" : "";
  el.replaceChildren(h("span", {}, text));
  if (undo) el.append(h("button", { type: "button", onclick: undo }, "Hủy duyệt"));
  el.hidden = false;
  clearTimeout(hiding);
  hiding = setTimeout(() => (el.hidden = true), error ? 9000 : 6000);
}

const guard = (action) => async (...args) => {
  try {
    await action(...args);
  } catch (e) {
    toast(e.message, { error: true });
  }
};

function askName() {
  if ($("actor").value.trim()) return true;
  $("actor").focus();
  toast("Ghi tên người duyệt trước đã.", { error: true });
  return false;
}

async function load() {
  const found = await api(`cases?${new URLSearchParams({ group: state.group, q: state.q })}`);
  state.rows = found.rows;
  const left = Object.values(found.groups).reduce((a, b) => a + b, 0);
  $("progress").textContent = `Đã duyệt ${found.done} trên ${found.done + left} đơn lệch`;
  const tab = (key, count, kind) =>
    h("button", {
      type: "button",
      className: kind,
      ariaCurrent: String(!state.q && key === state.group),
      onclick: guard(async () => {
        state.group = key;
        state.q = $("find").value = "";
        await openFirst();
      }),
    }, h("span", {}, NAMES[key]), h("span", {}, count.toLocaleString("vi-VN")));
  $("groups").replaceChildren(
    ...Object.entries(found.groups).map(([key, n]) => tab(key, n, key === "unknown" && n ? "urgent" : "")),
    tab("done", found.done, "done"),
  );
  drawQueue(found.total);
}

function drawQueue(total) {
  const { rows, group, q } = state;
  const shown = rows.length < total ? `${rows.length} đơn đầu trên ${total.toLocaleString("vi-VN")}` : `${total} đơn`;
  // Đề xuất dựa vào mô hình đọc thì phải xem từng đơn, chỉ duyệt hàng loạt phần do luật kết luận.
  const sure = q || group === "done" ? [] : rows.filter((r) => !r.by_model);
  $("queue").replaceChildren(
    h("div", { className: "bulk" },
      h("span", { className: "soft" }, rows.length ? shown : ""),
      sure.length > 1 && h("button", { type: "button", onclick: guard(() => approveAll(sure)) }, `Duyệt ${sure.length} đơn theo luật`)),
    ...rows.map((r) =>
      h("button", {
        type: "button", className: "row", id: `row-${r.ref}`,
        ariaCurrent: String(r.ref === state.ref),
        onclick: guard(() => open(r.ref)),
      },
        h("span", {}, r.customer || "Không có đơn hàng"),
        h("span", { className: "money" }, money(r.amount)),
        h("span", {}, r.decision ? `${NAMES[r.decision.label]}, ${r.decision.actor} duyệt` : r.reason))),
    rows.length ? "" : h("p", { className: "empty" }, q ? "Không tìm thấy đơn nào." : "Nhóm này đã xong."),
  );
}

async function openFirst() {
  await load();
  if (state.rows.length) await open(state.rows[0].ref);
  else {
    state.ref = "";
    $("case").replaceChildren(h("p", { className: "empty" }, "Chọn nhóm khác ở bên trái để làm tiếp."));
  }
}

async function open(ref) {
  const found = await api(`cases/${encodeURIComponent(ref)}`);
  state.ref = ref;
  for (const row of document.querySelectorAll("#queue .row"))
    row.ariaCurrent = String(row.id === `row-${ref}`);
  $(`row-${ref}`)?.scrollIntoView({ block: "nearest" });
  drawCase(found);
}

function memo(line) {
  const name = line.reading?.payee;
  const at = name ? bare(line.memo).indexOf(name) : -1;
  if (at < 0 || bare(line.memo).length !== line.memo.length) return h("code", {}, line.memo);
  const end = at + name.length;
  return h("code", {}, line.memo.slice(0, at), h("mark", {}, line.memo.slice(at, end)), line.memo.slice(end));
}

function chain({ facts, agreed_fee }) {
  const { order, settlement, bank } = facts;
  const sum = (rows, key) => rows.reduce((a, r) => a + r[key], 0);
  const expected = order ? (order.status === "refunded" ? 0 : order.amount) : null;
  const first = order && settlement.length && sum(settlement, "gross") === expected ? "" : "broken";
  const waiting = settlement.some((s) => !bank.length && s.payout.slice(0, 7) > s.paid.slice(0, 7));
  const second = bank.length && sum(settlement, "net") === sum(bank, "amount") ? "" : waiting ? "wait" : "broken";
  const pays = settlement.filter((s) => s.type === "payment");
  const node = (title, rows, empty, calm) =>
    h("div", { className: rows.length ? "node" : calm ? "node none calm" : "node none" },
      h("h3", {}, title), rows.length ? rows : h("p", { className: calm ? "soft" : "bad" }, empty));
  return h("div", { className: "chain" },
    node("Đơn hàng", order ? [
      h("p", { className: "sum" }, money(order.amount)),
      h("p", {}, `Đặt ngày ${day(order.created)}`),
      h("p", {}, order.status === "refunded" ? "Ghi là đã hoàn tiền" : "Ghi là đã thanh toán"),
    ] : [], "Không có đơn nào mang mã này"),
    h("div", { className: `link ${first}` }),
    node("Cổng thanh toán", settlement.flatMap((s) => [
      h("p", { className: "sum" }, money(s.gross)),
      s.type === "refund" ? h("p", {}, `Hoàn tiền ngày ${day(s.paid)}`) : h("p", {}, `Khách trả ngày ${day(s.paid)}`),
      s.fee ? h("p", { className: agreed_fee !== null && s.fee !== agreed_fee ? "bad" : "" },
        `Phí ${money(s.fee)}` + (agreed_fee !== null && s.fee !== agreed_fee ? `, hợp đồng ${money(agreed_fee)}` : "")) : null,
      h("p", {}, `Hẹn chuyển ${money(s.net)} ngày ${day(s.payout)}`),
    ]).filter(Boolean), "Cổng không có giao dịch"),
    h("div", { className: `link ${second}` }),
    node("Ngân hàng", bank.flatMap((b) => [
      h("p", { className: "sum" }, money(b.amount)),
      h("p", {}, `Về ngày ${day(b.booked)}`),
      h("p", {}, h("code", {}, b.line_id)),
    ]), waiting ? "Chưa đến ngày tiền về" : pays.length ? "Không có dòng nào ghi mã đơn này" : "Không có tiền về", waiting));
}

function possible(found) {
  const lines = found.facts.possible_bank;
  if (!lines.length) return null;
  const note = (l) => {
    if (l.linked_to && l.linked_to !== found.ref) return `Đã gắn cho đơn ${l.linked_to}`;
    if (l.claimed_by && l.claimed_by !== found.ref) return `Đang được đề xuất cho đơn ${l.claimed_by}`;
    if (!l.reading) return "";
    if (l.reading.suspicious) return "Có câu tìm cách điều khiển máy đọc";
    if (!l.reading.payee) return "Người gửi không ghi tên";
    const others = l.reading.names.filter((n) => n !== l.reading.payee);
    return `Trả cho ${l.reading.payee}` + (others.length ? `, có nhắc ${others.join(", ")}` : "");
  };
  return h("section", {},
    h("h3", {}, "Tiền về đúng ngày, đúng số nhưng không ghi mã đơn"),
    h("div", { className: "lines" }, lines.map((l) =>
      h("div", { className: l.line_id === found.bank_id ? "line pick" : "line" },
        h("p", {}, memo(l)),
        h("p", { className: "soft" }, `${l.line_id} · ${money(l.amount)} ngày ${day(l.booked)}`, note(l) && ` · ${note(l)}`)))));
}

const say = (o) =>
  o.label === "wrong_ref" ? `Gắn ${o.bank_id} vào đơn` : o.label === "ok" ? "Không phải lỗi" : `${NAMES[o.label]}: ${o.action.toLowerCase()}`;

function drawCase(found) {
  const el = $("case");
  el.replaceChildren(...[
    h("div", {}, h("h2", {}, found.customer || "Giao dịch không có đơn"), h("p", { className: "soft" }, h("code", {}, found.ref))),
    chain(found), possible(found),
    found.decision ? decided(found) : verdict(found),
  ].filter(Boolean));
  el.scrollTop = 0;
}

function decided({ ref, decision: d }) {
  const note = h("textarea", { id: "undo-note" });
  return h("section", { className: "verdict" },
    h("p", { className: "say" }, d.bank_id ? `Đã gắn ${d.bank_id} vào đơn` : `Đã duyệt: ${NAMES[d.label].toLowerCase()}`),
    h("p", { className: "soft" }, `${d.actor}, ${time(d.at)}${d.note ? `. Ghi chú: ${d.note}` : ""}`),
    h("details", {}, h("summary", {}, "Hủy duyệt"), h("label", { className: "note" }, "Lý do hủy", note),
      h("p", {}, h("button", { type: "button", onclick: guard(() => undo(ref, note.value)) }, "Hủy quyết định này"))));
}

function verdict(found) {
  const person = found.label === "unknown";
  const own = found.options.findIndex((o) => o.label === found.label && o.bank_id === found.bank_id);
  const others = found.options.filter((_, i) => i !== own);
  const note = h("textarea", { id: "note", placeholder: "Vì sao bạn chọn như vậy? Ví dụ: đã gọi hỏi khách" });
  const pick = h("form", {
    onsubmit: guard(async (e) => {
      e.preventDefault();
      const chosen = others[new FormData(e.target).get("option")];
      if (!chosen) throw new Error("Chọn một kết luận trước đã.");
      await approve(found, { ...chosen, note: note.value });
    }),
  },
    h("fieldset", {}, h("legend", {}, person ? "Bạn chọn kết luận" : ""),
      others.map((o, i) => h("label", {}, h("input", { type: "radio", name: "option", value: i }), h("span", {}, say(o)))),
      h("label", { className: "note" }, "Lý do", note),
      h("div", {}, h("button", { className: person ? "main" : "" }, "Duyệt kết luận này"))));
  if (person) return h("section", { className: "verdict person" }, h("p", { className: "say" }, "Chưa đủ căn cứ để đề xuất"), h("p", {}, found.reason), pick);
  return h("section", { className: "verdict" },
    h("p", { className: "say" }, say(found)),
    h("p", {}, found.reason),
    h("p", { className: "soft" }, found.by_model ? "Dựa vào tên mô hình đọc được trong nội dung chuyển khoản, hãy xem lại trước khi duyệt." : "Kết luận bằng luật, không dùng mô hình."),
    h("p", {}, h("button", { id: "approve", type: "button", className: "main", title: "Ctrl + Enter", onclick: guard(() => approve(found, found)) }, "Duyệt đề xuất")),
    h("details", {}, h("summary", {}, "Chọn kết luận khác"), pick));
}

async function approve({ ref, digest }, { label, bank_id, note = "" }) {
  if (!askName()) return;
  const at = state.rows.findIndex((r) => r.ref === ref);
  await api("decide", { choices: [{ ref, digest, label, bank_id, note }] });
  toast(`Đã duyệt ${ref}.`, { undo: guard(() => undo(ref, "bấm nhầm")) });
  await load();
  const next = state.rows[Math.min(Math.max(at, 0), state.rows.length - 1)];
  if (next && !state.q) await open(next.ref);
  else if (state.q) await open(ref);
  else await openFirst();
}

async function approveAll(rows) {
  if (!askName()) return;
  const choices = rows.map(({ ref, digest, label, bank_id }) => ({ ref, digest, label, bank_id, note: "" }));
  await api("decide", { choices });
  toast(`Đã duyệt ${choices.length} đơn.`);
  await openFirst();
}

async function undo(ref, note) {
  if (!askName()) return;
  await api("undo", { ref, note });
  toast(`Đã hủy duyệt ${ref}.`);
  await load();
  await open(ref);
}

$("open-audit").onclick = guard(async () => {
  const { total, problems, lines } = await api("audit");
  $("health").className = problems.length ? "bad" : "good";
  $("health").textContent = problems.length ? problems.join(" ") : `Nguyên vẹn, ${total} dòng, sổ khớp với nhật ký.`;
  $("lines").replaceChildren(...lines.map((l) => h("tr", {},
    h("td", {}, time(l.at)), h("td", {}, l.actor), h("td", {}, h("code", {}, l.ref)),
    h("td", {}, l.event === "undo" ? "Hủy duyệt" : `Duyệt: ${NAMES[l.detail.label].toLowerCase()} ${l.detail.bank_id}`,
      l.detail.note && h("p", { className: "soft" }, l.detail.note)))));
  $("audit").showModal();
});

let typing;
$("find").oninput = () => {
  clearTimeout(typing);
  typing = setTimeout(guard(async () => {
    state.q = $("find").value.trim();
    await openFirst();
  }), 250);
};
$("actor").value = localStorage.getItem("actor") || "";
$("actor").onchange = () => localStorage.setItem("actor", $("actor").value.trim());
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("approve")?.click();
});

guard(async () => {
  await load();
  const busy = document.querySelector("#groups .urgent") ? "unknown" : "wrong_ref";
  state.group = busy;
  await openFirst();
})();
