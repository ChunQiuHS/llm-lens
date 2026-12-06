"""单页看板：自包含 HTML（无外链 CDN），每 5 秒拉取一次统计。"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from . import __version__

router = APIRouter(tags=["dashboard"])

DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>llm-lens · 本地 LLM 调用观测</title>
<style>
  :root {
    --bg: #0b1020;
    --panel: #121a31;
    --panel-2: #182242;
    --border: #243154;
    --text: #e8edf9;
    --muted: #8d9bbd;
    --accent: #5eead4;
    --accent-2: #818cf8;
    --warn: #fbbf24;
    --err: #fb7185;
    --ok: #34d399;
    --shadow: 0 18px 45px rgba(2, 6, 23, .45);
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body {
    min-height: 100vh;
    background:
      radial-gradient(900px 500px at 85% -10%, rgba(129, 140, 248, .18), transparent 60%),
      radial-gradient(700px 400px at 0% 0%, rgba(94, 234, 212, .10), transparent 55%),
      var(--bg);
    color: var(--text);
    font-family: ui-sans-serif, -apple-system, "Segoe UI", "Microsoft YaHei", Roboto, Helvetica, Arial, sans-serif;
    font-size: 14px;
    line-height: 1.5;
  }
  .wrap { max-width: 1240px; margin: 0 auto; padding: 28px 24px 40px; }
  header { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; margin-bottom: 24px; }
  .logo {
    width: 42px; height: 42px; border-radius: 13px;
    display: grid; place-items: center;
    background: linear-gradient(135deg, rgba(94,234,212,.22), rgba(129,140,248,.28));
    border: 1px solid rgba(94,234,212,.35);
    color: var(--accent); font-size: 22px; font-weight: 700;
    box-shadow: 0 0 30px rgba(94,234,212,.18);
  }
  h1 { font-size: 21px; margin: 0; letter-spacing: .2px; }
  .sub { color: var(--muted); font-size: 12.5px; margin-top: 2px; }
  .spacer { flex: 1; }
  .chip {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px; color: var(--accent);
    background: rgba(94,234,212,.08);
    border: 1px solid rgba(94,234,212,.25);
    border-radius: 999px; padding: 6px 12px;
  }
  .live { display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: 12.5px; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: #475569; transition: .3s; }
  .dot.on { background: var(--ok); box-shadow: 0 0 10px rgba(52,211,153,.9); }
  .cards { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; }
  .card {
    background: linear-gradient(180deg, var(--panel-2), var(--panel));
    border: 1px solid var(--border); border-radius: 16px;
    padding: 18px 20px; box-shadow: var(--shadow); position: relative; overflow: hidden;
  }
  .card::after {
    content: ""; position: absolute; inset: 0 0 auto 0; height: 2px;
    background: linear-gradient(90deg, var(--accent), var(--accent-2));
    opacity: .65;
  }
  .card .label { color: var(--muted); font-size: 12.5px; letter-spacing: .3px; }
  .card .value { font-size: 27px; font-weight: 650; margin: 6px 0 2px; letter-spacing: .3px; }
  .card .hint { color: var(--muted); font-size: 11.5px; }
  .latency {
    margin-top: 14px; display: flex; gap: 22px; flex-wrap: wrap;
    background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
    padding: 12px 18px; color: var(--muted); font-size: 12.5px;
  }
  .latency b { color: var(--text); font-size: 15px; font-weight: 600; }
  .grid { display: grid; grid-template-columns: 1.55fr 1fr; gap: 14px; margin-top: 14px; }
  .panel {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 16px; padding: 18px 20px; box-shadow: var(--shadow);
  }
  .panel h2 { font-size: 14px; margin: 0 0 16px; font-weight: 600; letter-spacing: .3px; }
  .panel h2 span { color: var(--muted); font-weight: 400; font-size: 12px; margin-left: 8px; }
  .chart {
    display: flex; align-items: stretch; gap: 8px;
    height: 210px; padding-top: 6px;
  }
  .bar-col { flex: 1; display: flex; flex-direction: column; align-items: center; min-width: 0; }
  .bar-value { color: var(--muted); font-size: 10.5px; height: 16px; }
  .bar-track {
    flex: 1; width: 100%; display: flex; align-items: flex-end; justify-content: center;
    background: linear-gradient(180deg, transparent, rgba(129,140,248,.06));
    border-radius: 6px;
  }
  .bar {
    width: 62%; max-width: 46px; min-height: 2px; border-radius: 6px 6px 3px 3px;
    background: linear-gradient(180deg, var(--accent), rgba(94,234,212,.28));
    box-shadow: 0 0 16px rgba(94,234,212,.18);
    transition: height .45s ease;
  }
  .bar-label { color: var(--muted); font-size: 10.5px; margin-top: 7px; white-space: nowrap; }
  table { width: 100%; border-collapse: collapse; }
  th {
    text-align: left; color: var(--muted); font-weight: 500; font-size: 11.5px;
    padding: 0 10px 10px; border-bottom: 1px solid var(--border); white-space: nowrap;
  }
  td { padding: 10px; border-bottom: 1px solid rgba(36,49,84,.55); font-size: 12.5px; vertical-align: middle; }
  tbody tr:last-child td { border-bottom: none; }
  tbody tr:hover { background: rgba(129,140,248,.06); }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
  .muted { color: var(--muted); }
  .right { text-align: right; }
  .pill {
    display: inline-block; padding: 2px 8px; border-radius: 999px;
    font-size: 11px; font-weight: 600; border: 1px solid transparent;
  }
  .pill.ok { color: var(--ok); background: rgba(52,211,153,.10); border-color: rgba(52,211,153,.28); }
  .pill.warn { color: var(--warn); background: rgba(251,191,36,.10); border-color: rgba(251,191,36,.28); }
  .pill.err { color: var(--err); background: rgba(251,113,133,.10); border-color: rgba(251,113,133,.28); }
  .tag {
    display: inline-block; padding: 2px 7px; border-radius: 6px; font-size: 11px;
    color: var(--accent-2); background: rgba(129,140,248,.10); border: 1px solid rgba(129,140,248,.24);
  }
  .preview { max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--muted); }
  .empty { text-align: center; color: var(--muted); padding: 28px 10px !important; }
  .calls-panel { margin-top: 14px; }
  footer { color: var(--muted); font-size: 12px; text-align: center; margin-top: 22px; }
  @media (max-width: 980px) {
    .cards { grid-template-columns: repeat(2, 1fr); }
    .grid { grid-template-columns: 1fr; }
  }
  @media (max-width: 620px) {
    .cards { grid-template-columns: 1fr; }
    .wrap { padding: 20px 14px 30px; }
    .preview { max-width: 160px; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="logo">◎</div>
    <div>
      <h1>llm-lens</h1>
      <div class="sub">本地 LLM 调用观测代理 · 数据只存本机 SQLite</div>
    </div>
    <div class="spacer"></div>
    <div class="chip">http://127.0.0.1:8787/v1</div>
    <div class="live"><span class="dot" id="live-dot"></span><span id="updated">加载中…</span></div>
  </header>

  <section class="cards" id="cards"></section>
  <div class="latency" id="latency">延迟分位数加载中…</div>

  <section class="grid">
    <div class="panel">
      <h2>调用趋势<span>最近 7 天 · 柱高为调用次数</span></h2>
      <div class="chart" id="chart"></div>
    </div>
    <div class="panel">
      <h2>按模型<span>成本为估算值</span></h2>
      <table>
        <thead>
          <tr><th>模型</th><th class="right">调用</th><th class="right">Token</th><th class="right">成本</th><th class="right">P/均延迟</th></tr>
        </thead>
        <tbody id="model-body">
          <tr><td colspan="5" class="empty">暂无数据</td></tr>
        </tbody>
      </table>
    </div>
  </section>

  <section class="panel calls-panel">
    <h2>最近调用<span>最新 20 条</span></h2>
    <div style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th>时间</th><th>项目</th><th>模型</th><th>状态</th>
            <th class="right">Token</th><th class="right">成本</th><th class="right">延迟</th>
            <th class="right">TTFT</th><th>类型</th><th>Preview</th>
          </tr>
        </thead>
        <tbody id="calls-body">
          <tr><td colspan="10" class="empty">暂无调用记录</td></tr>
        </tbody>
      </table>
    </div>
  </section>

  <footer>llm-lens 0.1.0 · 每 5 秒自动刷新 · 不记录完整 prompt / API key</footer>
</div>

<script>
(function () {
  const $ = (sel) => document.querySelector(sel);
  const esc = (value) => String(value === null || value === undefined ? '' : value)
    .replace(/[&<>"']/g, (ch) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
  const fmtInt = (value) => Number(value || 0).toLocaleString('zh-CN');
  const fmtCost = (value) => '$' + Number(value || 0).toFixed(6);
  const fmtMs = (value) => (value === null || value === undefined) ? '—' : Math.round(Number(value)) + ' ms';
  const fmtTime = (value) => {
    const date = new Date(value);
    return isNaN(date.getTime()) ? esc(value) : date.toLocaleString('zh-CN', { hour12: false });
  };

  function card(label, value, hint) {
    return '<div class="card"><div class="label">' + label + '</div><div class="value">' +
      value + '</div><div class="hint">' + hint + '</div></div>';
  }

  function statusPill(status, error) {
    if (error === 'client_disconnect') return '<span class="pill warn">disconnect</span>';
    if (error && (!status || status < 400)) return '<span class="pill err">error</span>';
    if (status && status >= 500) return '<span class="pill err">' + status + '</span>';
    if (status && status >= 400) return '<span class="pill warn">' + status + '</span>';
    return '<span class="pill ok">' + (status || 200) + '</span>';
  }

  function renderStats(stats) {
    const totals = stats.totals || {};
    $('#cards').innerHTML = [
      card('调用次数', fmtInt(totals.calls), '最近 ' + (stats.days || 7) + ' 天'),
      card('Token 总量', fmtInt(totals.tokens), 'prompt + completion'),
      card('估算成本', fmtCost(totals.cost), '按内置价格表（USD）'),
      card('错误率', (Number(totals.error_rate || 0) * 100).toFixed(1) + '%', '状态≥400 或 error 非空')
    ].join('');

    const latency = stats.latency || {};
    $('#latency').innerHTML =
      '<span>延迟 P50 <b>' + fmtMs(latency.p50) + '</b></span>' +
      '<span>延迟 P95 <b>' + fmtMs(latency.p95) + '</b></span>' +
      '<span>样本 <b>' + fmtInt(latency.samples) + '</b></span>' +
      '<span class="muted" style="margin-left:auto">延迟为端到端耗时（含上游与代理）</span>';

    const rows = stats.by_day || [];
    const max = Math.max.apply(null, rows.map((row) => row.calls).concat([1]));
    $('#chart').innerHTML = rows.map((row) => {
      const height = row.calls ? Math.max(4, Math.round(row.calls / max * 100)) : 0;
      const title = row.date + ' · ' + row.calls + ' 次 · ' + fmtCost(row.cost);
      return '<div class="bar-col" title="' + esc(title) + '">' +
        '<div class="bar-value">' + (row.calls || '') + '</div>' +
        '<div class="bar-track"><div class="bar" style="height:' + height + '%"></div></div>' +
        '<div class="bar-label">' + esc(String(row.date).slice(5)) + '</div></div>';
    }).join('');

    const models = stats.by_model || [];
    $('#model-body').innerHTML = models.length ? models.map((row) =>
      '<tr><td class="mono">' + esc(row.model) + '</td>' +
      '<td class="right">' + fmtInt(row.calls) + '</td>' +
      '<td class="right">' + fmtInt(row.tokens) + '</td>' +
      '<td class="right">' + fmtCost(row.cost) + '</td>' +
      '<td class="right muted">' + fmtMs(row.avg_latency_ms) + '</td></tr>'
    ).join('') : '<tr><td colspan="5" class="empty">暂无数据</td></tr>';
  }

  function renderCalls(calls) {
    $('#calls-body').innerHTML = calls.length ? calls.map((call) =>
      '<tr>' +
      '<td class="muted" style="white-space:nowrap">' + fmtTime(call.created_at) + '</td>' +
      '<td><span class="tag">' + esc(call.project) + '</span></td>' +
      '<td class="mono">' + esc(call.model || 'unknown') + '</td>' +
      '<td>' + statusPill(call.status, call.error) + '</td>' +
      '<td class="right">' + fmtInt(call.total_tokens) + '</td>' +
      '<td class="right">' + fmtCost(call.cost) + '</td>' +
      '<td class="right muted">' + fmtMs(call.latency_ms) + '</td>' +
      '<td class="right muted">' + fmtMs(call.ttft_ms) + '</td>' +
      '<td>' + (call.stream ? '<span class="tag">SSE</span>' : '<span class="muted">JSON</span>') + '</td>' +
      '<td class="preview" title="' + esc(call.preview) + '">' + esc(call.preview) + '</td>' +
      '</tr>'
    ).join('') : '<tr><td colspan="10" class="empty">暂无调用记录，把 OpenAI SDK 的 base_url 指向本代理即可开始采集。</td></tr>';
  }

  async function refresh() {
    try {
      const responses = await Promise.all([
        fetch('/api/stats?days=7', { cache: 'no-store' }),
        fetch('/api/calls?limit=20', { cache: 'no-store' })
      ]);
      if (!responses[0].ok || !responses[1].ok) {
        throw new Error('HTTP ' + responses[0].status + '/' + responses[1].status);
      }
      const stats = await responses[0].json();
      const calls = await responses[1].json();
      renderStats(stats);
      renderCalls(calls);
      $('#live-dot').classList.add('on');
      $('#updated').textContent = '更新于 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });
    } catch (err) {
      $('#live-dot').classList.remove('on');
      $('#updated').textContent = '刷新失败：' + err.message;
    }
  }

  refresh();
  setInterval(refresh, 5000);
})();
</script>
</body>
</html>
"""


@router.get("/", response_class=HTMLResponse)
async def dashboard() -> HTMLResponse:
    return HTMLResponse(
        DASHBOARD_HTML.replace("llm-lens 0.1.0", f"llm-lens {__version__}")
    )
