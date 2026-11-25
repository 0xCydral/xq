// Benchmark ground truth, independent of xq's code: FxTwitter v2 directly, cross-checked with syndication.
// usage: node gt.mjs > gt.json
const B = 'https://api.fxtwitter.com/2';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// Fail loudly: an error body must never be read as "no results" (the first run did exactly that).
const get = async (url, tries = 3) => {
  await sleep(700);
  const r = await fetch(url, { headers: { 'user-agent': 'xq-bench/0.1' }, signal: AbortSignal.timeout(25000) });
  const j = await r.json().catch(() => null);
  if (r.ok && j && (j.code === undefined || j.code === 200)) return j;
  console.error(`GT fetch failed ${r.status} code=${j?.code} msg=${j?.message} url=${url}`);
  if (tries > 1) { await sleep(3000); return get(url, tries - 1); }
  throw new Error(`ground truth fetch failed: ${url}`);
};
const synToken = (id) => ((Number(id) / 1e15) * Math.PI).toString(36).replace(/(0+|\.)/g, '');
const syn = (id) => get(`https://cdn.syndication.twimg.com/tweet-result?${new URLSearchParams({ id, lang: 'en', token: synToken(id) })}`);
const words8 = (t) => (t ?? '').replace(/\s+/g, ' ').trim().split(' ').slice(0, 8).join(' ');
const gt = {};

// B1 post + quote + video
{
  const p = (await get(`${B}/status/2107615261893464226`)).status;
  const s = await syn('2107615261893464226');
  gt.B1 = {
    author: p.author.screen_name, text: p.text, raw_text: p.raw_text?.text,
    quote: { id: p.quote?.id, author: p.quote?.author?.screen_name, text: p.quote?.text },
    video: { has: (p.media?.videos?.length ?? 0) > 0, seconds: p.media?.videos?.[0]?.duration },
    syn_check: { text: s.text, quote_author: s.quoted_tweet?.user?.screen_name },
  };
}
// B2 long post + article
{
  const p = (await get(`${B}/status/2103101321209597981`)).status;
  const s = await syn('2103101321209597981');
  const a = (await get(`${B}/status/2101982527871131955`)).status.article;
  const words = (a.content?.blocks ?? []).map((b) => b.text ?? '').join(' ').split(/\s+/).filter(Boolean).length;
  gt.B2 = { text: p.text, text_len: p.text.length, syn_len: s.text?.length, title: a.title, words };
}
// B3 thread
{
  const t = await get(`${B}/thread/2105734199286345742`);
  gt.B3 = (t.thread ?? []).map((p) => ({ id: p.id, author: p.author.screen_name, first8: words8(p.text) }));
}
// B4 replies by others, most liked (first page, likes ranking)
{
  const c = await get(`${B}/conversation/2105721434807083061?ranking_mode=likes`);
  const others = (c.replies ?? []).filter((p) => p.author.screen_name !== 'ClaudeDevs').sort((x, y) => y.likes - x.likes);
  gt.B4 = { page_size: c.replies?.length, top5: others.slice(0, 5).map((p) => ({ id: p.id, handle: p.author.screen_name, likes: p.likes })), next6to8: others.slice(5, 8).map((p) => ({ handle: p.author.screen_name, likes: p.likes })) };
}
// B5 ClaudeDevs >= 1000 likes since 2026-10-01: search pages AND timeline, compared
{
  const q = encodeURIComponent('from:ClaudeDevs since:2026-10-01 min_faves:1000');
  let cursor = '', found = [];
  for (let i = 0; i < 6; i++) {
    const r = await get(`${B}/search?q=${q}&count=20${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`);
    const res = r.results ?? [];
    found.push(...res);
    if (!res.length || !r.cursor?.bottom) break;
    cursor = r.cursor.bottom;
  }
  const since = Date.parse('2026-10-01T00:00:00Z') / 1000;
  let tl = [], tcur = '';
  for (let i = 0; i < 4; i++) {
    const r = await get(`${B}/profile/ClaudeDevs/statuses?count=20${tcur ? `&cursor=${encodeURIComponent(tcur)}` : ''}`);
    const res = r.results ?? [];
    tl.push(...res);
    if (!res.length || res.at(-1).created_timestamp < since || !r.cursor?.bottom) break;
    tcur = r.cursor.bottom;
  }
  const fromTl = tl.filter((p) => p.author.screen_name === 'ClaudeDevs' && !p.reposted_by && p.created_timestamp >= since && p.likes >= 1000);
  const ids = (a) => [...new Set(a.map((p) => p.id))].sort();
  gt.B5 = {
    search: ids(found), timeline: ids(fromTl),
    union: [...new Set([...ids(found), ...ids(fromTl)])].sort(),
    detail: Object.fromEntries([...found, ...fromTl].map((p) => [p.id, { date: new Date(p.created_timestamp * 1000).toISOString().slice(0, 10), likes: p.likes }])),
  };
}
// B6 theo followers + 3 most recent original posts
{
  const u = (await get(`${B}/profile/theo`)).user;
  const st = await get(`${B}/profile/theo/statuses?count=20`);
  const orig = (st.results ?? []).filter((p) => p.author.screen_name === 'theo' && !p.reposted_by && !p.replying_to);
  gt.B6 = { followers: u.followers, recent3: orig.slice(0, 3).map((p) => ({ id: p.id, first8: words8(p.text), at: p.created_at })) };
}
console.log(JSON.stringify(gt, null, 1));
