// Safe Markdown rendering and dependency-free SVG charts.
export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function inline(s) {
  return s
    .replace(/`([^`]+)`/g, (_, c) => `<code>${c}</code>`)
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
}

export function md(src) {
  const text = esc(src || '');
  const blocks = []; // protect fenced code
  let t = text.replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) => { blocks.push(`<pre><code>${code.replace(/\n$/, '')}</code></pre>`); return `\u0000${blocks.length - 1}\u0000`; });
  const out = []; const lines = t.split('\n'); let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^\u0000\d+\u0000$/.test(l.trim())) { out.push(blocks[+l.trim().slice(1, -1)]); i++; continue; }
    if (/^#{1,6}\s/.test(l)) { const n = l.match(/^#+/)[0].length; out.push(`<h${Math.min(n + 1, 4)}>${inline(l.replace(/^#+\s/, ''))}</h${Math.min(n + 1, 4)}>`); i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|?[\s:-]+\|/.test(lines[i + 1])) {
      const row = (r) => r.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
      let h = `<table><tr>${row(l).map((c) => `<th>${inline(c)}</th>`).join('')}</tr>`; i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) { h += `<tr>${row(lines[i]).map((c) => `<td>${inline(c)}</td>`).join('')}</tr>`; i++; }
      out.push(h + '</table>'); continue;
    }
    if (/^\s*([-*•]|\d+\.)\s+/.test(l)) {
      const ordered = /^\s*\d+\./.test(l); const items = [];
      while (i < lines.length && /^\s*([-*•]|\d+\.)\s+/.test(lines[i])) { items.push(`<li>${inline(lines[i].replace(/^\s*([-*•]|\d+\.)\s+/, ''))}</li>`); i++; }
      out.push(`<${ordered ? 'ol' : 'ul'}>${items.join('')}</${ordered ? 'ol' : 'ul'}>`); continue;
    }
    if (/^&gt;\s?/.test(l)) {
      const q = []; while (i < lines.length && /^&gt;\s?/.test(lines[i])) { q.push(inline(lines[i].replace(/^&gt;\s?/, ''))); i++; }
      out.push(`<blockquote>${q.join('<br>')}</blockquote>`); continue;
    }
    if (!l.trim()) { i++; continue; }
    const para = []; while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|\s*([-*•]|\d+\.)\s+|&gt;|\u0000)/.test(lines[i])) { para.push(inline(lines[i])); i++; }
    if (para.length) out.push(`<p>${para.join('<br>')}</p>`); else { out.push(inline(l)); i++; }
  }
  return out.join('');
}

const PALETTE = ['#36e0ff', '#7a8cff', '#3dffc5', '#ffb347', '#ff6bd6', '#ffd400', '#9dff5c', '#ff4d6d'];
const fmt = (v) => (Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(1) + 'M' : Math.abs(v) >= 1e3 ? (v / 1e3).toFixed(1) + 'k' : +(+v).toFixed(2));

function axes(W, H, P, min, max) {
  let g = ''; const ticks = 4;
  for (let k = 0; k <= ticks; k++) {
    const v = min + ((max - min) * k) / ticks, y = H - P - ((v - min) / (max - min || 1)) * (H - 2 * P);
    g += `<line x1="${P}" x2="${W - 8}" y1="${y}" y2="${y}" stroke="rgba(80,200,255,.12)"/><text x="${P - 6}" y="${y + 3}" fill="#6f8aa6" font-size="10" text-anchor="end">${fmt(v)}</text>`;
  }
  return g;
}

function legend(series, W) {
  return series.length > 1 ? series.map((s, i) => `<text x="${W - 10}" y="${14 + i * 14}" fill="${PALETTE[i % 8]}" font-size="10.5" text-anchor="end">● ${esc(s.name)}</text>`).join('') : '';
}

export function chart(kind, data) {
  const W = 520, H = 260, P = 42;
  if (kind === 'pie') {
    const vals = (data.values || []).map(Number), total = vals.reduce((a, b) => a + b, 0) || 1; let a = -Math.PI / 2, g = '';
    vals.forEach((v, i) => {
      const a2 = a + (v / total) * Math.PI * 2, large = a2 - a > Math.PI ? 1 : 0, r = 95, cx = 150, cy = 130;
      g += `<path d="M${cx},${cy} L${cx + r * Math.cos(a)},${cy + r * Math.sin(a)} A${r},${r} 0 ${large} 1 ${cx + r * Math.cos(a2)},${cy + r * Math.sin(a2)} Z" fill="${PALETTE[i % 8]}" fill-opacity=".8" stroke="#02050b"/>`;
      g += `<text x="290" y="${40 + i * 18}" fill="${PALETTE[i % 8]}" font-size="12">● ${esc(data.labels?.[i])} — ${fmt(v)} (${((v / total) * 100).toFixed(1)}%)</text>`;
      a = a2;
    });
    return `<svg viewBox="0 0 ${W} ${H}">${g}</svg>`;
  }
  const series = (data.series || []).map((s) => ({ name: s.name, values: s.values || [] }));
  if (kind === 'scatter') {
    const pts = series.flatMap((s) => s.values); const xs = pts.map((p) => +p[0]), ys = pts.map((p) => +p[1]);
    const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(0, ...ys), Math.max(...ys)];
    let g = axes(W, H, P, y0, y1);
    series.forEach((s, si) => s.values.forEach(([x, y]) => {
      g += `<circle cx="${P + ((x - x0) / (x1 - x0 || 1)) * (W - P - 16)}" cy="${H - P - ((y - y0) / (y1 - y0 || 1)) * (H - 2 * P)}" r="3.5" fill="${PALETTE[si % 8]}" fill-opacity=".85"/>`;
    }));
    return `<svg viewBox="0 0 ${W} ${H}">${g}${legend(series, W)}</svg>`;
  }
  const labels = data.labels || [], all = series.flatMap((s) => s.values.map(Number));
  const min = Math.min(0, ...all), max = Math.max(...all, 0) || 1;
  const n = Math.max(labels.length, ...series.map((s) => s.values.length)); const cw = (W - P - 16) / Math.max(n, 1);
  const y = (v) => H - P - ((v - min) / (max - min || 1)) * (H - 2 * P);
  let g = axes(W, H, P, min, max);
  labels.forEach((l, i) => { if (n <= 16 || i % Math.ceil(n / 16) === 0) g += `<text x="${P + cw * i + cw / 2}" y="${H - P + 15}" fill="#6f8aa6" font-size="10" text-anchor="middle">${esc(String(l).slice(0, 10))}</text>`; });
  if (kind === 'line') {
    series.forEach((s, si) => {
      const pts = s.values.map((v, i) => `${P + cw * i + cw / 2},${y(+v)}`).join(' ');
      g += `<polyline points="${pts}" fill="none" stroke="${PALETTE[si % 8]}" stroke-width="2"/>`;
      s.values.forEach((v, i) => (g += `<circle cx="${P + cw * i + cw / 2}" cy="${y(+v)}" r="2.6" fill="${PALETTE[si % 8]}"><title>${esc(labels[i])}: ${v}</title></circle>`));
    });
  } else {
    const bw = (cw * 0.72) / Math.max(series.length, 1);
    series.forEach((s, si) => s.values.forEach((v, i) => {
      const x = P + cw * i + cw * 0.14 + si * bw, top = y(Math.max(+v, 0)), h = Math.abs(y(+v) - y(0));
      g += `<rect x="${x}" y="${top}" width="${bw - 2}" height="${h}" fill="${PALETTE[si % 8]}" fill-opacity=".75" rx="2"><title>${esc(labels[i])}: ${v}</title></rect>`;
      if (n * series.length <= 12) g += `<text x="${x + bw / 2 - 1}" y="${top - 4}" fill="#d9ecff" font-size="10" text-anchor="middle">${fmt(+v)}</text>`;
    }));
  }
  return `<svg viewBox="0 0 ${W} ${H}">${g}${legend(series, W)}</svg>`;
}

export function visual(v) {
  const { kind, title, data = {} } = v; let body = '';
  if (kind === 'table') {
    body = `<table><tr>${(data.columns || []).map((c) => `<th>${esc(c)}</th>`).join('')}</tr>${(data.rows || []).slice(0, 200).map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join('')}</tr>`).join('')}</table>`;
  } else if (kind === 'markdown') {
    body = `<div class="msg-md">${md(data.text || '')}</div>`;
  } else if (kind === 'metric') {
    body = `<div class="metrics">${(data.items || []).map((m) => `<div class="metric"><div class="v">${esc(m.value)}</div><div class="l">${esc(m.label)}</div>${m.delta ? `<div class="dl">${esc(m.delta)}</div>` : ''}</div>`).join('')}</div>`;
  } else {
    try { body = chart(kind, data); } catch (e) { body = `<pre>${esc(JSON.stringify(data, null, 1))}</pre>`; }
  }
  return `<div class="viz"><div class="vt">${esc(title)}</div>${body}</div>`;
}
