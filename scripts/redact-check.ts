/**
 * 公开仓推送前的脱敏闸门。命中任一规则即退出 1,并只打印文件名与规则名(不回显命中内容)。
 *
 * 用法: bun run scripts/redact-check.ts <file...>
 * 额外私有词:环境变量 REDACT_EXTRA_TERMS(逗号分隔,例如本机用户名/真名),不写进仓库。
 */
import { readFileSync } from "node:fs";

const rules: Array<[string, RegExp]> = [
  ["absolute-user-path", /\/(Users|home)\/[A-Za-z0-9._-]+\//],
  ["volume-path", /\/Volumes\/[^\s)]+/],
  ["feishu-chat-id", /\boc_[0-9a-f]{20,}\b/],
  ["feishu-app-id", /\bcli_[0-9a-f]{16}\b/],
  ["feishu-message-id", /\bom_x?[0-9a-f]{20,}\b/],
  ["private-ip", /\b(10\.\d+|192\.168|172\.(1[6-9]|2\d|3[01]))\.\d+\.\d+\b/],
  ["email", /[A-Za-z0-9._%+-]+@(?!noreply\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}/],
  ["secret-like", /\b(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|fc-[a-f0-9]{24,}|xox[bp]-[A-Za-z0-9-]{10,})\b/],
];
const extra = (process.env.REDACT_EXTRA_TERMS || "").split(",").map((s) => s.trim()).filter(Boolean);

let bad = 0;
for (const f of process.argv.slice(2)) {
  const text = readFileSync(f, "utf8");
  for (const [name, re] of rules) if (re.test(text)) { console.error(`[redact] ${f}: ${name}`); bad++; }
  extra.forEach((t, i) => { if (text.includes(t)) { console.error(`[redact] ${f}: extra-term#${i + 1}`); bad++; } });
}
if (bad) process.exit(1);
console.log(`[redact] ok (${process.argv.length - 2} files)`);
