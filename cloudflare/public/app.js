let token = "";
const $ = id => document.getElementById(id);
const notice = message => { $("status").textContent = message; };
async function api(path, body) {
  const response = await fetch(path, { method: body === undefined ? "GET" : "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body), credentials: "omit" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error ?? `HTTP ${response.status}`);
  return data;
}
function button(label, action) {
  const node = document.createElement("button"); node.textContent = label; node.type = "button";
  node.addEventListener("click", async () => {
    node.disabled = true;
    try { await action(); notice("操作成功"); } catch (error) { notice(error.message); }
    finally { node.disabled = false; }
  });
  return node;
}
function renderTargets(id, rows, kind) {
  const list = $(id); list.replaceChildren();
  for (const row of rows) {
    const item = document.createElement("li"), text = document.createElement("span");
    text.textContent = `${row.display_name} · ${row.user_id}`;
    item.append(text, button("移除", async () => {
      if (!confirm(`移除 ${row.display_name}？`)) return;
      await api("/api/targets/remove", { kind, user_id: row.user_id }); await refresh();
    })); list.append(item);
  }
  if (!rows.length) { const item = document.createElement("li"); item.textContent = "暂无目标"; list.append(item); }
}
async function refresh() {
  const state = await api("/api/state");
  $("panel").hidden = false; $("login").hidden = true;
  const empty = document.createElement("option"); empty.value = ""; empty.textContent = "未选择";
  $("chat").replaceChildren(empty);
  for (const chat of state.chats) {
    const option = document.createElement("option"); option.value = chat.chat_id;
    option.textContent = `${chat.title} · ${chat.chat_id} · ${chat.member_status}`;
    option.disabled = ["left", "kicked"].includes(chat.member_status); $("chat").append(option);
  }
  $("chat").value = state.settings.active_chat_id ?? "";
  $("enabled").checked = state.settings.auto_reply_enabled;
  $("cooldown").value = state.settings.cooldown_seconds;
  renderTargets("targets", state.targets, "clown"); renderTargets("llm-targets", state.llm_targets, "llm");
  $("summary").textContent = state.outbox_summary.map(row => `${row.status}: ${row.count}`).join(" · ") || "队列为空";
  $("outbox").replaceChildren();
  for (const row of state.outbox) {
    const tr = document.createElement("tr");
    for (const value of [row.id, row.kind, row.status, row.attempts, row.error ?? "—"]) {
      const td = document.createElement("td"); td.textContent = value; tr.append(td);
    }
    const td = document.createElement("td");
    if (row.status === "failed") td.append(button("重试", async () => {
      if (!confirm("重试可能重复送达，确认重新发送这条记录？")) return;
      await api("/api/outbox/retry", { id: row.id }); await refresh();
    }));
    tr.append(td); $("outbox").append(tr);
  }
}
$("login-form").addEventListener("submit", async event => {
  event.preventDefault(); token = $("token").value.trim(); $("token").value = "";
  try { await refresh(); notice("已登录"); } catch (error) { token = ""; notice(error.message); }
});
$("settings-form").addEventListener("submit", async event => {
  event.preventDefault();
  try {
    await api("/api/settings", { active_chat_id: $("chat").value ? Number($("chat").value) : null,
      auto_reply_enabled: $("enabled").checked, cooldown_seconds: Number($("cooldown").value) });
    await refresh(); notice("设置已保存");
  } catch (error) { notice(error.message); }
});
$("refresh").addEventListener("click", () => refresh().then(() => notice("已刷新"), error => notice(error.message)));
$("logout").addEventListener("click", () => {
  token = ""; $("panel").hidden = true; $("login").hidden = false;
  for (const id of ["targets", "llm-targets", "outbox"]) $(id).replaceChildren();
  notice("已退出");
});
