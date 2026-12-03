(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const endpoint = '/api/admin/agents/mewhelp/releases';
  const target = byId('rollback-target');
  const buttons = ['rehearse', 'release-refresh', 'rollback'].map(byId);
  let pending = null;
  async function call(options) {
    const response = await fetch(endpoint, options);
    if (!response.ok) throw new Error(`请求失败（${response.status}）；可刷新记录后重试。`);
    return response.json();
  }
  async function refresh() {
    const {releases} = await call();
    target.replaceChildren();
    for (const row of releases.filter(row => row.status === 'verified')) {
      const option = new Option(`${row.id} · ${row.revision_id}`, row.id);
      option.dataset.revision = row.revision_id;
      target.add(option);
    }
    byId('releases').textContent = releases.length ? JSON.stringify(releases, null, 2) : '暂无发布记录。';
  }
  async function submit(rollback) {
    const revision = rollback ? target.selectedOptions[0]?.dataset.revision : byId('right').value;
    if (!revision) throw new Error('请先选择已有版本。');
    const source = rollback ? target.value : null;
    if (pending?.revision_id !== revision || pending.rollback_of !== source) {
      pending = {revision_id: revision, rollback_of: source, request_id: crypto.randomUUID()};
    }
    const row = await call({method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(pending)});
    pending = null;
    byId('release-message').textContent = `已记录 ${row.id}，状态 ${row.status}；在线 Agent 未变更。`;
    await refresh();
  }
  for (const button of buttons) button.onclick = async () => {
    buttons.forEach(item => {item.disabled = true;});
    byId('release-message').textContent = '';
    try {
      if (button.id === 'release-refresh') await refresh();
      else await submit(button.id === 'rollback');
    } catch (error) { byId('release-message').textContent = error.message; }
    finally {
      buttons.forEach(item => {item.disabled = false;});
      byId('rollback').disabled = !target.value;
    }
  };
})();
