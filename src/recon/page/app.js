const $ = (id) => document.getElementById(id);
const count = (n) => n.toLocaleString("vi-VN");
const money = (n) => `${count(n)} đ`;
const day = (iso) => iso.split("-").reverse().slice(0, 2).join("/");
const time = (iso) => new Date(iso).toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" });
const bare = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/g, "d").replace(/Đ/g, "D").toUpperCase();

const NAMES = {
  changed: "Cần duyệt lại",
  unknown: "Cần quyết định",
  several: "Nhiều lỗi",
  wrong_ref: "Gắn tiền vào đơn",
  missing_record: "Thiếu bản ghi",
  amount_mismatch: "Trả lệch số tiền",
  batch_mismatch: "Lô tiền bị lệch",
  refund_missing: "Chưa hoàn tiền",
  refund_unrecorded: "Hoàn tiền chưa ghi",
  duplicate: "Trả hai lần",
  timing: "Tiền về kỳ sau",
  fee_mismatch: "Cổng thu sai phí",
  ok: "Không phải lỗi",
  done: "Đã duyệt",
};
const CHANNELS = { gate_a: "cổng A", gate_b: "cổng B", transfer: "chuyển khoản" };
const via = (channel) => CHANNELS[channel] || channel;
const nameOf = (label) => label.split("+").map((kind) => NAMES[kind]).join(", ").toLowerCase();
const titleOf = (r) =>
  r.gone ? "Không còn trong danh sách lệch"
    : r.batch ? `Lô tiền ${via(r.batch.channel)} ngày ${day(r.batch.payout)}` : r.customer || "Không có đơn hàng";
// Các dòng của bảng tổng kết không phải là một loại lệch.
const SUMS = {
  orders: "Đơn ghi đã thanh toán",
  carried: "Kỳ trước chuyển sang",
  past: "Đơn kỳ trước, nay thu hoặc hoàn nốt",
  fees: "Phí cổng theo hợp đồng",
  charges: "Phí khác cổng trừ vào lô tiền",
  came: "Tiền vào không ghi đúng mã đơn",
  went: "Tiền ra không ghi mã đơn",
};
const STEP = 50; // số mục hiện thêm mỗi lần
const state = { group: "unknown", q: "", take: STEP, rows: [], ref: "" };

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

function afterTyping(action) {
  let typing;
  return () => {
    clearTimeout(typing);
    typing = setTimeout(guard(action), 250);
  };
}

function askName() {
  if ($("actor").value.trim()) return true;
  $("actor").focus();
  toast("Ghi tên người duyệt trước đã.", { error: true });
  return false;
}

async function load() {
  const found = await api(`cases?${new URLSearchParams({ group: state.group, q: state.q, take: state.take })}`);
  state.rows = found.rows;
  $("notice").textContent = found.notice;
  $("notice").hidden = !found.notice;
  if (found.changed) found.groups = { changed: found.changed, ...found.groups };
  const left = Object.values(found.groups).reduce((a, b) => a + b, 0);
  $("progress").textContent = `Sao kê đến ${day(found.cutoff)}, đã duyệt ${count(found.done)} trên ${count(found.done + left)} mục lệch`;
  const tab = (key, n, kind) =>
    h("button", {
      type: "button",
      className: kind,
      ariaCurrent: String(!state.q && key === state.group),
      onclick: guard(async () => {
        state.group = key;
        state.q = $("find").value = "";
        await openFirst();
      }),
    }, h("span", {}, NAMES[key]), h("span", {}, count(n)));
  $("groups").replaceChildren(
    ...Object.entries(found.groups).map(([key, n]) => tab(key, n, ["changed", "unknown"].includes(key) && n ? "urgent" : "")),
    tab("done", found.done, "done"),
  );
  drawQueue(found);
  return found.groups;
}

function drawQueue({ total, sure }) {
  const { rows, q } = state;
  const more = rows.length < total;
  $("queue").replaceChildren(
    h("div", { className: "bulk" },
      h("span", { className: "soft" }, rows.length ? (more ? `${count(rows.length)} mục đầu trên ${count(total)}` : `${count(total)} mục`) : ""),
      // Đề xuất dựa vào mô hình đọc thì phải xem từng đơn, chỉ duyệt chung phần do luật kết luận.
      sure.count > 1 && h("button", { type: "button", onclick: () => askGroup(sure) }, `Duyệt chung ${count(sure.count)} mục`)),
    ...rows.map((r) =>
      h("button", {
        type: "button", className: "row", id: `row-${r.ref}`,
        ariaCurrent: String(r.ref === state.ref),
        onclick: guard(() => open(r.ref)),
      },
        h("span", {}, titleOf(r)),
        h("span", { className: "money" }, r.gone ? "" : money(r.amount)),
        h("span", {}, r.decision ? `${r.decision.actor} duyệt: ${nameOf(r.decision.label)}` : r.reason))),
    more ? h("button", { type: "button", className: "more", onclick: guard(async () => {
      state.take = rows.length + STEP;
      await load();
    }) }, "Xem thêm") : "",
    rows.length ? "" : h("p", { className: "empty" }, q ? "Không tìm thấy đơn nào." : "Nhóm này đã xong."),
  );
}

async function openFirst() {
  state.take = STEP;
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

const sum = (rows, key) => rows.reduce((total, r) => total + r[key], 0);

function node(title, rows, empty, calm) {
  const found = rows.flat().filter(Boolean);
  return h("div", { className: found.length ? "node" : calm ? "node none calm" : "node none" },
    h("h3", {}, title), found.length ? found : h("p", { className: calm ? "soft" : "bad" }, empty));
}

// Mỗi đơn hoặc mỗi lô là một chuỗi các nguồn. `ends` là các ô, `links` là tình trạng chỗ nối.
function chain(found) {
  const { order, batch, settlement, bank } = found.facts;
  const late = found.label.includes("timing");
  const lines = bank.map((b) => [
    h("p", { className: "sum" }, money(b.amount)),
    h("p", {}, `Về ngày ${day(b.booked)}`),
    h("p", {}, h("code", {}, b.line_id)),
  ]);
  if (batch) {
    const link = sum(bank, "amount") === batch.net ? "" : late ? "wait" : "broken";
    return draw([link],
      node("File quyết toán", [
        h("p", { className: "sum" }, money(batch.net)),
        h("p", {}, `${count(batch.count)} giao dịch qua ${via(batch.channel)}`),
        h("p", {}, `Hẹn chuyển ngày ${day(batch.payout)}`),
      ]),
      node("Ngân hàng", lines, late ? "Chưa đến ngày tiền về" : "Không có dòng nào mang mã lô này", late));
  }
  const refunded = order?.status === "refunded", past = order?.received !== undefined;
  const expected = order && (refunded ? 0 : order.amount) - (past ? order.received : 0);
  const first = node("Đơn hàng", order ? [
    h("p", { className: "sum" }, money(order.amount)),
    h("p", {}, `Đặt ngày ${day(order.created)}, trả ${order.channel === "transfer" ? "bằng" : "qua"} ${via(order.channel)}`),
    h("p", {}, refunded ? "Ghi là đã hoàn tiền" : "Ghi là đã thanh toán"),
    past && h("p", {}, `Đơn kỳ trước, đã thu ${money(order.received)}`),
  ] : [], "Không có đơn nào mang mã này");
  if (order?.channel === "transfer") {
    const link = bank.length && sum(bank, "amount") === expected ? "" : late ? "wait" : "broken";
    const none = late ? "Chưa hết hạn chuyển khoản" : found.facts.shared.length ? "Chỉ có khoản ghi chung với đơn khác" : past ? "Kỳ này không có dòng nào ghi mã đơn này" : "Không có dòng nào ghi mã đơn này";
    return draw([link], first, node("Ngân hàng", lines, none, late));
  }
  const wrong = settlement.some((s) => s.fee !== s.agreed);
  const second = found.batches.some((b) => b.bad && b.booked) ? "broken" : found.batches.every((b) => b.booked) ? "" : "wait";
  const links = [settlement.length && sum(settlement, "gross") === expected && !wrong ? "" : late ? "wait" : "broken"];
  const ends = [first, node("Cổng thanh toán", settlement.map((s) => [
    h("p", { className: "sum" }, money(s.gross)),
    h("p", {}, `${s.type === "refund" ? "Hoàn tiền" : "Khách trả"} ngày ${day(s.paid)}`),
    s.fee !== s.agreed ? h("p", { className: "bad" }, `Phí ${money(s.fee)}, hợp đồng ${money(s.agreed)}`)
      : s.fee > 0 && h("p", {}, `Phí ${money(s.fee)}`),
  ]), late ? "File quyết toán chưa có đến ngày này" : past ? "Kỳ này cổng không có giao dịch" : "Cổng không có giao dịch", late)];
  if (found.batches.length) {
    links.push(second);
    ends.push(node("Ngân hàng, theo lô", found.batches.map((b) => [
      h("p", { className: "sum" }, money(b.net)),
      h("p", { className: b.bad && b.booked ? "bad" : "" }, b.booked ? `Về ngày ${day(b.booked)}${b.bad ? ", bị lệch" : ""}` : `Hẹn chuyển ngày ${day(b.payout)}`),
      h("p", {}, h("code", {}, b.ref)),
    ])));
  }
  return draw(links, ...ends);
}

const draw = (links, ...ends) =>
  h("div", { className: `chain of${ends.length}` }, ends.flatMap((end, i) => (i ? [h("div", { className: `link ${links[i - 1]}` }), end] : [end])));

function leftOut({ facts: { batch, settlement } }) {
  if (!batch || !settlement.length) return null;
  return h("section", {},
    h("h3", {}, "Giao dịch có số tiền đúng bằng phần thiếu"),
    h("div", { className: "lines" }, settlement.map((s) =>
      h("div", { className: "line" }, h("p", {}, h("code", {}, `${s.txn_id} ${s.ref}`)),
        h("p", { className: "soft" }, `${money(s.gross)}, trừ phí ${money(s.fee)} còn ${money(s.net)}, khách trả ngày ${day(s.paid)}`)))));
}

const owner = (l, ref) =>
  l.linked_to && l.linked_to !== ref ? `Đã gắn cho đơn ${l.linked_to}`
    : l.claimed_by && l.claimed_by !== ref ? `Đang được đề xuất cho đơn ${l.claimed_by}` : "";

const lineBox = (l, note = "", picked = false) =>
  h("div", { className: picked ? "line pick" : "line" }, h("p", {}, memo(l)),
    h("p", { className: "soft" }, `${l.line_id} · ${money(l.amount)} ngày ${day(l.booked)}`, note && ` · ${note}`));

function shared({ facts }) {
  if (!facts.shared.length) return null;
  return h("section", {}, h("h3", {}, "Tiền về ghi nhiều mã đơn, số tiền không bằng tổng các đơn"),
    h("div", { className: "lines" }, facts.shared.map((l) => lineBox(l))));
}

function possible(found) {
  const lines = found.facts.possible_bank;
  if (!lines.length) return null;
  const note = (l) => {
    const other = owner(l, found.ref);
    if (other || !l.reading) return other;
    if (l.reading.suspicious) return "Có câu tìm cách điều khiển máy đọc";
    if (!l.reading.payee) return "Người gửi không ghi tên";
    const others = l.reading.names.filter((n) => n !== l.reading.payee);
    return `Trả cho ${l.reading.payee}` + (others.length ? `, có nhắc ${others.join(", ")}` : "");
  };
  return h("section", {},
    h("h3", {}, "Khoản chưa rõ của ai, có thể là của đơn này"),
    h("div", { className: "lines" }, lines.map((l) => lineBox(l, note(l), l.line_id === (found.decision || found).bank_id))));
}

// Mỗi lỗi một câu: tên lỗi và việc cần làm.
const say = ({ label, bank_id, actions }) =>
  label === "ok" ? ["Không phải lỗi"] : label.split("+").map((kind, i) =>
    kind === "wrong_ref" ? `Gắn ${bank_id} vào đơn` : `${NAMES[kind]}: ${actions[i].toLowerCase()}`);

function drawCase(found) {
  const el = $("case");
  el.replaceChildren(...[
    h("div", {}, h("h2", {}, titleOf(found)),
      h("p", { className: "soft" }, h("code", {}, found.ref), found.carried && " · chờ tiền từ kỳ trước")),
    ...(found.gone ? [] : [chain(found), leftOut(found), shared(found), possible(found)]),
    found.decision ? decided(found) : verdict(found),
  ].filter(Boolean));
  el.scrollTop = 0;
}

function decided({ ref, decision: d, gone, changed }) {
  const note = h("textarea", { id: "undo-note" });
  const old = gone || changed;
  return h("section", { className: old ? "verdict person" : "verdict" },
    h("p", { className: "say" }, `Đã duyệt: ${nameOf(d.label)}${d.bank_id ? ` ${d.bank_id}` : ""}`),
    old && h("p", {}, `Số liệu đã đổi từ sau lúc duyệt nên quyết định này không còn được tính. ${gone ? "Hãy hủy nó." : "Hãy hủy rồi duyệt lại."}`),
    h("p", { className: "soft" }, `${d.actor}, ${time(d.at)}${d.note ? `. Ghi chú: ${d.note}` : ""}`),
    h("details", {}, h("summary", {}, "Hủy duyệt"), h("label", { className: "note" }, "Lý do hủy", note),
      h("p", {}, h("button", { type: "button", onclick: guard(() => undo(ref, note.value, gone)) }, "Hủy quyết định này"))));
}

// Tiền về trễ, trả thiếu hay trả hộ thì chỉ người duyệt mới biết là của đơn nào.
function finder(found, options) {
  const lines = h("div", { className: "lines" });
  const note = (l) => {
    const gap = l.amount - found.amount;
    return [gap && `${gap > 0 ? "Thừa" : "Thiếu"} ${money(Math.abs(gap))}`, owner(l, found.ref)].filter(Boolean).join(" · ");
  };
  const look = async () => {
    const q = input.value.trim();
    const { total, rows } = await api(`lines/${encodeURIComponent(found.ref)}?${new URLSearchParams({ q })}`);
    if (q !== input.value.trim()) return; // đã gõ tiếp, câu trả lời này cũ rồi
    const more = total > rows.length ? `Còn ${count(total - rows.length)} khoản nữa, gõ thêm để lọc.`
      : rows.length ? "" : q ? "Không có khoản nào như vậy." : "Không có khoản nào khác đúng số tiền này.";
    lines.replaceChildren(
      ...rows.map((l) => h("label", {},
        h("input", { type: "radio", name: "option", value: options.push(l) - 1, disabled: !!l.linked_to }), lineBox(l, note(l)))),
      h("p", { className: "soft" }, more));
  };
  const input = h("input", {
    type: "search", placeholder: "Tên, số tiền hoặc mã giao dịch", ariaLabel: "Tìm khoản khác trong sao kê",
    oninput: afterTyping(look),
    onfocus: guard(async () => lines.firstChild || (await look())),
    onkeydown: (e) => e.key === "Enter" && e.preventDefault(), // không để Enter gửi luôn kết luận
  });
  return h("div", {}, h("p", {}, "Hoặc tìm khoản khác trong sao kê"), input, lines);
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
      others.map((o, i) => h("label", {}, h("input", { type: "radio", name: "option", value: i }), h("span", {}, say(o).join(". ")))),
      found.waiting && finder(found, others),
      h("label", { className: "note" }, "Lý do", note),
      h("div", {}, h("button", { className: person ? "main" : "" }, "Duyệt kết luận này"))));
  if (person) return h("section", { className: "verdict person" }, h("p", { className: "say" }, "Chưa đủ căn cứ để đề xuất"), h("p", {}, found.reason), pick);
  return h("section", { className: "verdict" },
    say(found.options[own]).map((line) => h("p", { className: "say" }, line)),
    h("p", {}, found.reason),
    h("p", { className: "soft" }, found.by_model ? "Dựa vào tên mô hình đọc được trong nội dung chuyển khoản, hãy xem lại trước khi duyệt." : "Kết luận bằng luật, không dùng mô hình."),
    h("p", {}, h("button", { id: "approve", type: "button", className: "main", title: "Ctrl + Enter", onclick: guard(() => approve(found, found)) }, "Duyệt đề xuất")),
    h("details", {}, h("summary", {}, "Chọn kết luận khác"), pick));
}

async function approve({ ref, digest: seen }, { label, bank_id, note = "", digest = seen }) {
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

function askGroup({ count: n, amount, seal }) {
  if (!askName()) return;
  const { group } = state;
  $("group-title").textContent = `Duyệt chung ${count(n)} mục "${NAMES[group]}"?`;
  $("group-note").textContent = `Trị giá ${money(amount)}, tất cả do luật kết luận. Nên xem vài mục đầu danh sách trước, vì đó là các khoản lớn nhất. Duyệt nhầm thì phải hủy từng mục.`;
  $("group-yes").textContent = `Duyệt ${count(n)} mục`;
  $("group").returnValue = "";
  $("group").onclose = guard(async () => {
    if ($("group").returnValue !== "yes") return;
    const { saved } = await api("decide-group", { group, seal });
    toast(`Đã duyệt ${count(saved)} mục.`);
    await openFirst();
  });
  $("group").showModal();
}

async function undo(ref, note, gone = false) {
  if (!askName()) return;
  await api("undo", { ref, note });
  toast(`Đã hủy duyệt ${ref}.`);
  if (gone) return openFirst();
  await load();
  await open(ref);
}

$("open-audit").onclick = guard(async () => {
  const { total, problems, lines } = await api("audit");
  $("health").className = problems.length ? "bad" : "good";
  $("health").textContent = problems.length ? problems.join(" ") : `Nguyên vẹn, ${total} dòng, sổ khớp với nhật ký.`;
  $("lines").replaceChildren(...lines.map((l) => h("tr", {},
    h("td", {}, time(l.at)), h("td", {}, l.actor), h("td", {}, h("code", {}, l.ref)),
    h("td", {}, l.event === "undo" ? "Hủy duyệt" : `Duyệt: ${nameOf(l.detail.label)} ${l.detail.bank_id}`,
      l.detail.note && h("p", { className: "soft" }, l.detail.note)))));
  $("audit").showModal();
});

$("open-summary").onclick = guard(async () => {
  const { rows, total, statement, unclaimed } = await api("summary");
  const gap = total - statement;
  $("balance").className = gap ? "bad" : "good";
  $("balance").textContent = gap ? `Còn lệch ${money(gap)} chưa rõ lý do, hãy kiểm lại ba file dữ liệu.` : "Khớp từng đồng: cộng từng mục ra đúng tổng sao kê.";
  const line = (name, n, amount, className = "") =>
    h("tr", { className }, h("td", {}, name), h("td", {}, n ? count(n) : ""), h("td", {}, money(amount)));
  $("sums").replaceChildren(
    ...rows.map(([key, n, amount]) => line(SUMS[key] || NAMES[key], n, amount)),
    line("Cộng lại", 0, total, "total"), line("Tổng sao kê", 0, statement, "total"));
  $("unclaimed").replaceChildren(
    `${count(unclaimed.count)} khoản tiền vào chưa đơn nào nhận, tổng ${money(unclaimed.amount)}. `,
    unclaimed.count ? h("a", { href: "/api/unclaimed.csv", download: "" }, "Tải danh sách") : "");
  $("summary").showModal();
});

$("find").oninput = afterTyping(async () => {
  state.q = $("find").value.trim();
  await openFirst();
});
$("actor").value = localStorage.getItem("actor") || "";
$("actor").onchange = () => localStorage.setItem("actor", $("actor").value.trim());
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey)) return;
  e.preventDefault();
  // Đang ghi lý do cho kết luận khác thì gửi kết luận đó, không phải đề xuất.
  if (e.target.form) e.target.form.requestSubmit();
  else $("approve")?.click();
});

guard(async () => {
  const groups = await load();
  state.group = ["changed", "unknown"].find((key) => groups[key]) || "wrong_ref";
  await openFirst();
})();
