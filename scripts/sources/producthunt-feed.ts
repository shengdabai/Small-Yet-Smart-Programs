/**
 * Product Hunt 公开 Atom feed 采集器(每日用)
 *
 * https://www.producthunt.com/feed 免 key、经本机代理可直连(2026-12-10 实测 200)。
 * 只取名称、一句话介绍、链接和发布时间;feed 不带票数,signal_score 给固定基线 50,
 * 让它进入评分池(评分门槛 signal_score >= 50)。作者名不入库(公开仓脱敏)。
 */
import { upsertCandidate } from "../db.ts";
import { fetchWithTimeout } from "../lib/fetch.ts";

const FEED = "https://www.producthunt.com/feed";
const BASELINE = 50;

function decode(s: string): string {
  return s
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, "&");
}

export type FeedEntry = { id: string; title: string; url: string; tagline: string; published: string };

export function parseFeed(xml: string): FeedEntry[] {
  const out: FeedEntry[] = [];
  for (const m of xml.matchAll(/<entry>([\s\S]*?)<\/entry>/g)) {
    const e = m[1];
    const id = /<id>[^<]*Post\/(\d+)<\/id>/.exec(e)?.[1];
    const title = /<title>([\s\S]*?)<\/title>/.exec(e)?.[1]?.trim();
    const url = /<link rel="alternate" type="text\/html" href="([^"]+)"/.exec(e)?.[1];
    const published = /<published>([^<]+)<\/published>/.exec(e)?.[1] ?? "";
    const html = decode(/<content type="html">([\s\S]*?)<\/content>/.exec(e)?.[1] ?? "");
    const tagline = (/<p>\s*([\s\S]*?)\s*<\/p>/.exec(html)?.[1] ?? "").replace(/<[^>]+>/g, "").trim();
    if (id && title && url) out.push({ id, title: decode(title), url, tagline, published });
  }
  return out;
}

export async function fetchProductHuntFeed(): Promise<number> {
  // Bun 偶发 ECONNRESET(curl 同时可达),重试一次再算失败
  let res: Response;
  try {
    res = await fetchWithTimeout(FEED);
  } catch {
    await new Promise((r) => setTimeout(r, 3000));
    res = await fetchWithTimeout(FEED);
  }
  if (!res.ok) throw new Error(`Product Hunt feed ${res.status}`);
  const entries = parseFeed(await res.text());
  let newCount = 0;
  for (const p of entries) {
    const { is_new } = upsertCandidate({
      source: "producthunt",
      external_id: p.id,
      name: p.title,
      url: p.url,
      title: p.title,
      description: p.tagline,
      signal_score: BASELINE,
      raw_payload: { published: p.published, via: "atom-feed" },
    });
    if (is_new) newCount++;
  }
  console.log(`[producthunt] fetched=${entries.length}  new=${newCount}`);
  return newCount;
}

if (import.meta.main) {
  await fetchProductHuntFeed();
}
