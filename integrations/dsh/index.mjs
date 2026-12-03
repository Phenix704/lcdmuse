import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";

function noticeFor(event) {
  if (event.type === "approval/asked") return {kind: "waiting", text: "有个操作等你确认"};
  if (event.type === "approval/decided" && event.data?.outcome === "allowed-once") {
    return {kind: "working", text: "收到，继续处理"};
  }
  if (event.type === "turn/end") {
    switch (event.data?.reason?.kind) {
      case "completed": return {kind: "done", text: "这轮处理完了"};
      case "error": return {kind: "error", text: "这轮遇到错误，回 DSH 看看"};
    }
  }
}

async function send(notice) {
  const config = process.platform === "win32"
    ? process.env.APPDATA || join(homedir(), "AppData", "Roaming")
    : process.env.XDG_CONFIG_HOME || join(homedir(), ".config");
  const {port, token} = JSON.parse(await readFile(join(config, "lcdmuse", "runtime.json"), "utf8"));
  if (!Number.isInteger(port) || port < 1 || port > 65535 || !token) return;
  const response = await fetch(`http://127.0.0.1:${port}/mcp`, {
    method: "POST", redirect: "error", signal: AbortSignal.timeout(1500),
    headers: {"Content-Type": "application/json", "X-LCDMUSE-Token": token},
    body: JSON.stringify({jsonrpc: "2.0", id: 1, method: "tools/call",
      params: {name: "lcd_pet_say", arguments: notice}})
  });
  await response.body?.cancel();
}

export default {
  name: "lcdmuse-notices",
  apply(ctx) {
    let sending = false, pending;
    const reportedTurns = new WeakMap();
    async function drain() {
      sending = true;
      try {
        while (pending) {
          const notice = pending;
          pending = undefined;
          try { await send(notice); } catch { /* 托盘离线时，DSH 继续工作。 */ }
        }
      } finally { sending = false; }
    }
    ctx.on("session/event", (session, event) => {
      if (event.type === "tool/call" && event.data?.name?.endsWith("lcd_pet_say") &&
          ["done", "error"].includes(event.data.arguments?.kind)) {
        reportedTurns.set(session, event.data.turn);
      }
      if (event.type === "turn/end" && event.data?.reason?.kind === "completed" &&
          reportedTurns.has(session) && reportedTurns.get(session) === event.data.turn) return;
      const notice = noticeFor(event);
      if (notice) {
        pending = notice;
        if (!sending) void drain();
      }
    }, {global: true});
    ctx.on("dispose", () => { pending = undefined; });
  }
};
