// Reliability of FxTwitter v2 endpoints right now: N calls each, interleaved, ~1.3 s apart.
const B = 'https://api.fxtwitter.com/2';
const EPS = {
  status: `${B}/status/2105721434807083061`, // account-free upstream (TweetResultByRestId)
  statuses: `${B}/profile/theo/statuses?count=20`,
  search: `${B}/search?q=${encodeURIComponent('claude code')}&count=20`,
  conversation: `${B}/conversation/2105721434807083061`,
  profile: `${B}/profile/theo`,
};
const N = Number(process.argv[2] ?? 8);
const stats = Object.fromEntries(Object.keys(EPS).map((k) => [k, { ok: 0, fail: [], ms: [] }]));
for (let i = 0; i < N; i++) {
  for (const [k, url] of Object.entries(EPS)) {
    const t0 = Date.now();
    let tag;
    try {
      const r = await fetch(url, { headers: { 'user-agent': 'xq/0.1' }, signal: AbortSignal.timeout(20000) });
      const j = await r.json().catch(() => null);
      const n = j?.results?.length ?? j?.replies?.length ?? (j?.status || j?.user ? 1 : 0);
      tag = r.ok && j && (j.code === undefined || j.code === 200) && n > 0 ? 'ok' : `${r.status}/${j?.code}/${String(j?.message ?? '').slice(0, 40)}/n=${n}`;
    } catch (e) { tag = `ERR ${e.name}`; }
    const s = stats[k];
    s.ms.push(Date.now() - t0);
    if (tag === 'ok') s.ok++; else s.fail.push(tag);
    await new Promise((r) => setTimeout(r, 1300));
  }
}
for (const [k, s] of Object.entries(stats)) {
  const ms = s.ms.sort((a, b) => a - b);
  console.log(`${k.padEnd(13)} ok ${s.ok}/${N}  p50 ${ms[Math.floor(ms.length / 2)]}ms  max ${ms.at(-1)}ms  ${s.fail.length ? 'fails: ' + [...new Set(s.fail)].join(' | ') : ''}`);
}
