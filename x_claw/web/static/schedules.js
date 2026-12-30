'use strict';
const $ = id => document.getElementById(id);
const labels = {pending:'等待执行',running:'执行中',succeeded:'成功',failed:'失败',interrupted:'中断',cancelled:'已取消',needs_attention:'需要处理'};
let editing = null, offset = 0, total = 0;
const fmt = value => value == null ? '无' : new Date(value * 1000).toLocaleString();
function node(tag, value) { const el = document.createElement(tag); el.textContent = value; return el; }
async function api(path, method = 'GET', body) {
  const r = await fetch('/api/schedules' + path, {method, headers:{'Content-Type':'application/json'}, body:body === undefined ? undefined : JSON.stringify(body)});
  const data = await r.json();
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
  return data;
}
async function guarded(action) { try { await action(); $('status').textContent = ''; } catch(e) { $('status').textContent = e.message; } }
function button(text, action) {
  const b = node('button', text); b.type = 'button';
  b.onclick = async () => { b.disabled = true; try { await guarded(action); } finally { b.disabled = false; } };
  return b;
}
function fields() {
  $('daily-row').hidden = $('kind').value !== 'daily';
  $('interval-row').hidden = $('kind').value !== 'interval';
  $('once-row').hidden = $('kind').value !== 'once';
}
function reset() { editing = null; $('editor').reset(); $('form-title').textContent = '新建计划'; fields(); }
function edit(plan) {
  editing = plan.id;
  const d = plan.definition;
  for (const key of ['name','skill','model','kind']) $(key).value = d[key];
  $('daily').value = d.daily_time || '09:00'; $('interval').value = d.interval_seconds || 3600;
  $('zone').value = d.timezone; $('once').value = d.run_at ? new Date(d.run_at * 1000).toISOString() : '';
  $('enabled').checked = plan.enabled; $('inputs').value = JSON.stringify(d.inputs, null, 2);
  $('form-title').textContent = '编辑计划'; fields(); $('name').focus();
}
async function loadPlans() {
  const plans = await api(''); $('plans').replaceChildren();
  const selected = $('filter').value;
  $('filter').replaceChildren(new Option('全部（含已删除计划）',''));
  for (const plan of plans) {
    const d = plan.definition, card = document.createElement('article');
    card.append(node('h3', d.name), node('p', `${d.skill} · ${plan.enabled ? '已启用' : '已暂停 / 已结束'}`));
    const rule = d.kind === 'daily' ? `每天 ${d.daily_time} (${d.timezone})` : d.kind === 'interval' ? `每 ${d.interval_seconds} 秒` : `单次 ${fmt(d.run_at)}`;
    card.append(node('p', rule), node('p', `下次执行：${plan.enabled ? fmt(plan.next_run_at) : '无'}`));
    const actions = node('div',''); actions.className = 'actions';
    actions.append(button('编辑', () => edit(plan)), button(plan.enabled ? '暂停' : '启用', async () => {await api('/'+plan.id,'PATCH',{enabled:!plan.enabled}); await refresh();}),
      button('立即执行', async () => {await api('/'+plan.id+'/trigger','POST'); await loadHistory();}),
      button('删除', async () => {if (!confirm('删除此计划？执行历史仍会保留。')) return; await api('/'+plan.id,'DELETE'); if(editing === plan.id) reset(); await refresh();}));
    card.append(actions); $('plans').append(card); $('filter').append(new Option(d.name,plan.id));
  }
  if (plans.some(p => p.id === selected)) $('filter').value = selected;
  if (!plans.length) $('plans').append(node('p','暂无计划，请先创建技能，再配置执行时间。'));
}
async function loadHistory() {
  const params = new URLSearchParams({limit:'20',offset:String(offset)});
  if ($('filter').value) params.set('schedule_id',$('filter').value);
  const data = await api('/runs?'+params); total = data.total; $('history').replaceChildren();
  for (const run of data.runs) {
    const card = document.createElement('details');
    card.append(node('summary', `${fmt(run.created_at)} · ${run.definition.name} · ${labels[run.status] || run.status}`));
    card.append(node('p', `计划时间：${fmt(run.scheduled_at)}；开始：${fmt(run.started_at)}；结束：${fmt(run.finished_at)}`));
    card.append(node('p', `执行 ID：${run.id}`));
    if (run.error) card.append(node('p',run.error));
    if (run.result) card.append(node('pre', typeof run.result.content === 'string' ? run.result.content : JSON.stringify(run.result,null,2)));
    if (run.session_id) { const a = node('a','查看会话运行记录'); a.href = '/runs?session_id='+encodeURIComponent(run.session_id); card.append(a); }
    $('history').append(card);
  }
  if (!data.runs.length) $('history').append(node('p','暂无执行记录。'));
  $('page').textContent = `共 ${total} 条 · 第 ${Math.floor(offset/20)+1} 页`;
  $('prev').disabled = offset === 0; $('next').disabled = offset + 20 >= total;
}
async function refresh() { await loadPlans(); await loadHistory(); }
$('kind').onchange = fields; $('reset').onclick = reset;
$('refresh').onclick = () => guarded(refresh);
$('filter').onchange = () => {offset = 0; guarded(loadHistory);};
$('prev').onclick = () => {offset = Math.max(0,offset-20); guarded(loadHistory);};
$('next').onclick = () => {offset += 20; guarded(loadHistory);};
$('editor').onsubmit = async event => {
  event.preventDefault(); const submit = event.submitter; if(submit) submit.disabled = true;
  try { await guarded(async () => {
    const inputs = JSON.parse($('inputs').value);
    if (!inputs || Array.isArray(inputs) || typeof inputs !== 'object') throw new Error('输入参数须为 JSON 对象');
    const body = {name:$('name').value,skill:$('skill').value,model:$('model').value,kind:$('kind').value,timezone:$('zone').value,inputs,enabled:$('enabled').checked};
    if (body.kind === 'daily') body.daily_time = $('daily').value;
    if (body.kind === 'interval') body.interval_seconds = Number($('interval').value);
    if (body.kind === 'once') {
      if (!/(?:Z|[+-]\d{2}:\d{2})$/i.test($('once').value)) throw new Error('单次时间请带时区偏移，例如 +08:00');
      body.run_at = Date.parse($('once').value)/1000;
      if (!Number.isFinite(body.run_at)) throw new Error('执行时间无效');
    }
    await api(editing ? '/'+editing : '', editing ? 'PUT':'POST',body); reset(); await refresh();
  }); } finally { if(submit) submit.disabled = false; }
};
guarded(async () => {
  const responses = await Promise.all([fetch('/api/skills'),fetch('/api/models')]);
  if (responses.some(r=>!r.ok)) throw new Error('无法加载技能或模型');
  const [skills, models] = await Promise.all(responses.map(r=>r.json()));
  for (const skill of skills) $('skill').append(new Option(skill.name,skill.name));
  for (const model of models.models) $('model').append(new Option(model.name,model.name));
  $('model').value = models.default; fields(); await refresh();
});
// Poll execution history without disturbing a draft or replacing plan action buttons.
setInterval(() => { if (!document.hidden) guarded(loadHistory); }, 5000);
