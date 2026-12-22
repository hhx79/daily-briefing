/* ==========================================================================
   《今日邸报》 (Daily Briefing) v5.0 — Institutional Console Application
   Zero-dependency vanilla JS, XSS-safe DOM updates, Light/Dark theme engine
   ========================================================================== */

let STATE = null;
let CANDIDATES = [];
let SELECTED_URLS = new Set();
let POLL_TIMER = null;
let COUNTDOWN_TIMER = null;
let TODO_ITEMS = [];
let TODO_RAW_MODE = false;
let LAST_SUBSCRIBERS = [];
let TOAST_TIMER = null;

const THEME_STORAGE_KEY = 'briefing_theme';

const WORKSPACE_TITLES = {
  dashboard: '总览与图文预览',
  curator: '信息选择与精编',
  sources: '内容与信源调控',
  agent: '发信智能体与个性化',
  integrations: 'API、邮箱、订阅者与自迭代',
};

const ACCENT_PALETTE = [
  { name: '鎏金铜（旗舰默认）', hex: '#b88a44' },
  { name: '朱砂红（经典暖调）', hex: '#a4492c' },
  { name: '石板青', hex: '#165b6b' },
  { name: '普鲁士蓝', hex: '#2b5876' },
  { name: '松石绿', hex: '#146c43' },
  { name: '酒红', hex: '#8c2d3d' },
  { name: '绛紫', hex: '#6b3c70' },
  { name: '石墨灰', hex: '#384652' },
];

const HEADER_PALETTE = [
  { name: '深靛蓝（旗舰默认）', hex: '#12243b' },
  { name: '墨青（经典）', hex: '#18252e' },
  { name: '午夜蓝', hex: '#0e1a2f' },
  { name: '黛绿', hex: '#14302d' },
  { name: '深栗褐', hex: '#2d1f1a' },
  { name: '炭黑', hex: '#1b1f24' },
  { name: '暮紫', hex: '#241c33' },
  { name: '深海蓝', hex: '#123142' },
];

/* --------------------------------------------------------------------------
   SECURITY & FORMATTING UTILITIES
   -------------------------------------------------------------------------- */
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, m => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[m]));
}

function escAttr(s) {
  return esc(s).replace(/`/g, '&#96;');
}

function safeHref(url) {
  const s = String(url ?? '').trim();
  if (/^https?:\/\//i.test(s)) return s;
  return '#';
}

function safeHex(val, fallback) {
  const s = String(val ?? '').trim();
  return /^#[0-9a-fA-F]{6}$/.test(s) ? s : fallback;
}

function toast(msg, kind = '') {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = msg;
  el.className = 'toast show' + (kind ? ' ' + kind : '');
  clearTimeout(TOAST_TIMER);
  TOAST_TIMER = setTimeout(() => el.classList.remove('show'), 3600);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

/* --------------------------------------------------------------------------
   THEME ENGINE (Light Editorial <-> Dark Command)
   -------------------------------------------------------------------------- */
function setTheme(theme) {
  const normalized = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', normalized);
  try {
    localStorage.setItem(THEME_STORAGE_KEY, normalized);
  } catch (_) {}
  syncThemeToggleButtons(normalized);
}

function syncThemeToggleButtons(theme) {
  document.querySelectorAll('[data-theme-value]').forEach(btn => {
    const isActive = btn.dataset.themeValue === theme;
    btn.classList.toggle('active', isActive);
    btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
  });
}

function initTheme() {
  const current = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  syncThemeToggleButtons(current);
}

/* --------------------------------------------------------------------------
   SIDEBAR NAVIGATION & MOBILE DRAWER
   -------------------------------------------------------------------------- */
function openMobileSidebar() {
  document.body.classList.add('sidebar-open');
  const btn = document.getElementById('sidebarToggleBtn');
  if (btn) btn.setAttribute('aria-expanded', 'true');
}

function closeMobileSidebar() {
  document.body.classList.remove('sidebar-open');
  const btn = document.getElementById('sidebarToggleBtn');
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

function toggleMobileSidebar() {
  if (document.body.classList.contains('sidebar-open')) {
    closeMobileSidebar();
  } else {
    openMobileSidebar();
  }
}

function switchTab(tabId, opts = {}) {
  const targetPanel = document.getElementById('tab-' + tabId);
  if (!targetPanel) return;

  document.querySelectorAll('[data-tab]').forEach(btn => {
    const active = btn.dataset.tab === tabId;
    btn.classList.toggle('active', active);
    if (active) {
      btn.setAttribute('aria-current', 'page');
    } else {
      btn.removeAttribute('aria-current');
    }
  });

  document.querySelectorAll('.tab-panel').forEach(panel => {
    panel.classList.toggle('active', panel.id === 'tab-' + tabId);
  });

  const titleEl = document.getElementById('activeWorkspaceTitle');
  if (titleEl && WORKSPACE_TITLES[tabId]) {
    titleEl.textContent = WORKSPACE_TITLES[tabId];
  }

  closeMobileSidebar();

  if (tabId === 'curator') loadCandidates();
  if (tabId === 'agent') {
    loadPrompt();
    if (!opts.skipTodoLoad) loadTodoItems();
  }
  if (tabId === 'integrations') loadSubscribers();
}

function jumpToScheduleCard() {
  switchTab('dashboard');
  const card = document.getElementById('scheduleCard');
  if (card) {
    card.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
}

/* --------------------------------------------------------------------------
   CORE STATE REFRESH & TOP STATUS RAIL
   -------------------------------------------------------------------------- */
async function refreshState() {
  const refreshBtn = document.getElementById('btnTopRefresh');
  if (refreshBtn) refreshBtn.setAttribute('aria-busy', 'true');
  try {
    STATE = await api('/api/state');
    renderTopbar();
    renderDashboard();
    renderScheduleCard();
    renderPolicyAndSources();
    renderAgentForm();
    renderIntegrationsForm();
    renderJobBanner(STATE.job);
    if (document.getElementById('tab-integrations')?.classList.contains('active')) {
      loadSubscribers();
    }
    if (STATE.job && STATE.job.running && !POLL_TIMER) startPolling();
  } catch (e) {
    toast('加载状态失败: ' + e.message, 'err');
  } finally {
    if (refreshBtn) refreshBtn.removeAttribute('aria-busy');
  }
}

function renderTopbar() {
  const ed = STATE.configs.edition;
  document.getElementById('topPubName').textContent = ed.publication_name || '今日邸报';
  document.getElementById('pillDate').textContent = '日期 ' + STATE.date;

  const pLlm = document.getElementById('pillLlm');
  pLlm.textContent = STATE.secrets.llm_configured
    ? ('LLM 已就绪 ' + STATE.secrets.llm_masked)
    : 'LLM 未配置';
  pLlm.className = 'pill pill-status ' + (STATE.secrets.llm_configured ? 'ok' : 'err');

  const pSmtp = document.getElementById('pillSmtp');
  pSmtp.textContent = STATE.secrets.smtp_configured
    ? ('SMTP 已就绪 ' + STATE.secrets.smtp_masked)
    : 'SMTP 未配置';
  pSmtp.className = 'pill pill-status ' + (STATE.secrets.smtp_configured ? 'ok' : 'err');

  const testMode = STATE.configs.delivery.delivery?.test_mode !== false;
  const pMode = document.getElementById('pillMode');
  pMode.textContent = testMode ? '安全测试模式 (test_mode)' : '正式投递模式';
  pMode.className = 'pill pill-status ' + (testMode ? 'warn' : 'ok');

  const sch = STATE.schedule_status || {};
  const pSch = document.getElementById('pillSched');
  pSch.textContent = sch.enabled ? (`定时已启 ${sch.delivery_time}`) : '定时未开启';
  pSch.className = 'pill pill-status ' + (sch.enabled ? 'ok' : '');
}

/* --------------------------------------------------------------------------
   TAB 1: SCHEDULE & DASHBOARD & PREVIEW
   -------------------------------------------------------------------------- */
function syncWeekdayChipClasses(containerSelector) {
  document.querySelectorAll(containerSelector + ' .weekday-chip').forEach(chip => {
    const cb = chip.querySelector('input[type="checkbox"]');
    if (cb) chip.classList.toggle('checked', cb.checked);
  });
}

function renderScheduleCard() {
  const sch = STATE.schedule_status || STATE.configs.delivery?.schedule || {};
  document.getElementById('schedEnabled').checked = !!sch.enabled;
  document.getElementById('schedProdTime').value = sch.production_time || '06:40';
  document.getElementById('schedDelivTime').value = sch.delivery_time || '07:30';
  document.getElementById('schedRetryUntil').value = sch.retry_until || '10:00';
  const days = new Set(sch.weekdays || ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']);
  document.querySelectorAll('#schedWeekdaysBar input[type="checkbox"]').forEach(cb => {
    cb.checked = days.has(cb.value);
  });
  syncWeekdayChipClasses('#schedWeekdaysBar');
  startScheduleCountdown();
}

function startScheduleCountdown() {
  if (COUNTDOWN_TIMER) clearInterval(COUNTDOWN_TIMER);
  const el = document.getElementById('schedCountdown');
  const sideEl = document.getElementById('sidebarSchedCountdown');
  const sideStatus = document.getElementById('sidebarSchedStatus');
  const sideDot = document.getElementById('sidebarSchedDot');
  const sch = STATE?.schedule_status || {};

  if (!sch.enabled) {
    if (el) el.textContent = '定时未开启（可随时手动一键出刊）';
    if (sideStatus) sideStatus.textContent = '定时未开启';
    if (sideDot) sideDot.classList.remove('active');
    if (sideEl) sideEl.textContent = '可随时手动出刊';
    return;
  }

  if (sideStatus) sideStatus.textContent = '自动定时运行中';
  if (sideDot) sideDot.classList.add('active');

  const targetIso = sch.next_action === 'delivery' ? sch.next_delivery_at : sch.next_production_at;
  const actionTxt = sch.next_action === 'delivery' ? '下次自动发信' : '下次自动采编';
  const shortTxt = sch.next_action === 'delivery' ? '下次发信' : '下次采编';

  const update = () => {
    if (!targetIso) {
      if (el) el.textContent = '已启用';
      if (sideEl) sideEl.textContent = '已启用定时调度';
      return;
    }
    const diff = Math.max(0, Math.floor((new Date(targetIso).getTime() - Date.now()) / 1000));
    const h = Math.floor(diff / 3600);
    const m = Math.floor((diff % 3600) / 60);
    const s = diff % 60;
    const hh = String(h).padStart(2, '0');
    const mm = String(m).padStart(2, '0');
    const ss = String(s).padStart(2, '0');
    if (el) el.textContent = `${actionTxt}倒计时：${h}小时 ${mm}分 ${ss}秒`;
    if (sideEl) sideEl.textContent = `${shortTxt} ${hh}:${mm}:${ss}`;
  };

  update();
  COUNTDOWN_TIMER = setInterval(update, 1000);
}

async function saveSchedule(syncWindows) {
  const weekdays = [];
  document.querySelectorAll('#schedWeekdaysBar input[type="checkbox"]:checked').forEach(cb => {
    weekdays.push(cb.value);
  });
  if (!weekdays.length) return toast('请至少勾选一个生效星期', 'err');
  try {
    const r = await api('/api/config/schedule', {
      method: 'POST',
      body: JSON.stringify({
        enabled: document.getElementById('schedEnabled').checked,
        production_time: document.getElementById('schedProdTime').value || '06:40',
        delivery_time: document.getElementById('schedDelivTime').value || '07:30',
        retry_until: document.getElementById('schedRetryUntil').value || '10:00',
        weekdays,
        sync_windows: !!syncWindows,
      }),
    });
    if (syncWindows) {
      const ws = r.windows_sync || {};
      toast(
        ws.ok
          ? `定时已保存并同步 Windows 计划任务 (${ws.detail})`
          : `配置已保存，但 Windows 同步失败: ${ws.detail}`,
        ws.ok ? 'ok' : 'err'
      );
    } else {
      toast('定时发信配置已保存', 'ok');
    }
    refreshState();
  } catch (e) {
    toast('保存定时失败: ' + e.message, 'err');
  }
}

function renderDashboard() {
  const iss = STATE.issue || {};
  const rm = STATE.ready_metrics || {};
  document.getElementById('kpiStage').textContent = iss.stage || '未运行';
  document.getElementById('kpiNewsCount').textContent = rm.news_count
    ? `${rm.news_count} 条 · ${rm.body_chars || 0} 字符 · 配图 ${rm.images_embedded ?? 0} 幅`
    : (iss.error || '等待生成');

  const u = STATE.today_usage || {};
  document.getElementById('kpiCost').textContent = '¥' + (u.cost_cny ?? 0).toFixed(4);
  document.getElementById('kpiCalls').textContent = `${u.calls || 0} 次调用 ($${(u.cost_usd || 0).toFixed(4)})`;

  document.getElementById('kpiRecip').textContent = (STATE.active_recipients || []).length + ' 位';
  const testMode = STATE.configs.delivery.delivery?.test_mode !== false;
  document.getElementById('kpiTestMode').textContent = testMode
    ? 'test_mode=true（仅允许验收发信）'
    : '正式投递已解锁';
  document.getElementById('btnProdSend').disabled = testMode;

  const acc = STATE.acceptance_issue;
  document.getElementById('lastAccStatus').textContent = acc
    ? `最近验收投递：${acc.stage} (${acc.updated?.slice(11, 19) || ''})`
    : '';

  const sel = document.getElementById('previewDaySelect');
  const curVal = sel.value;
  sel.innerHTML = '';
  const days = STATE.preview_days || [];
  if (!days.length) {
    const opt = document.createElement('option');
    opt.value = STATE.date;
    opt.textContent = `${STATE.date} (暂无预览)`;
    sel.appendChild(opt);
  } else {
    days.forEach(d => {
      const opt = document.createElement('option');
      opt.value = d;
      opt.textContent = d + (d === STATE.date ? ' (今日)' : '');
      sel.appendChild(opt);
    });
    if (curVal && days.includes(curVal)) sel.value = curVal;
  }

  const rSel = document.getElementById('previewRecipientSelect');
  const prevR = rSel.value;
  rSel.innerHTML = (STATE.preview_recipients || []).map(r =>
    `<option value="${escAttr(r.email)}">${esc(r.label)}</option>`
  ).join('');
  if ([...rSel.options].some(o => o.value === prevR)) rSel.value = prevR;

  const lSel = document.getElementById('previewLangSelect');
  const prevL = lSel.value;
  lSel.innerHTML = '<option value="">遵循收件人语种</option>' + (STATE.languages || []).map(l =>
    `<option value="${escAttr(l.code)}">${esc(l.label)}</option>`
  ).join('');
  if ([...lSel.options].some(o => o.value === prevL)) lSel.value = prevL;

  loadPreviewFrame();
}

function loadPreviewFrame() {
  if (!STATE) return;
  const day = document.getElementById('previewDaySelect').value || STATE.date;
  const email = document.getElementById('previewRecipientSelect')?.value || '';
  const lang = document.getElementById('previewLangSelect')?.value || '';
  const tr = document.getElementById('previewTranslateToggle')?.checked ? '1' : '0';
  const frame = document.getElementById('previewFrame');
  if (!frame) return;
  if (email || lang) {
    const qs = new URLSearchParams({ date: day, email, lang, translate: tr, t: String(Date.now()) });
    frame.src = `/api/preview/recipient?${qs.toString()}`;
  } else {
    frame.src = `/api/preview/${encodeURIComponent(day)}?t=${Date.now()}`;
  }
}

function setPreviewViewport(mode) {
  const isMobile = mode === 'mobile';
  const frame = document.getElementById('previewFrame');
  if (frame) frame.classList.toggle('mobile-viewport', isMobile);
  document.querySelectorAll('[data-preview-viewport]').forEach(btn => {
    const active = btn.dataset.previewViewport === (isMobile ? 'mobile' : 'desktop');
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
}

function renderJobBanner(job) {
  const b = document.getElementById('jobBanner');
  const logBox = document.getElementById('dashLogs');
  if (!job || !job.kind) {
    b.className = 'job-banner';
    return;
  }
  b.className = 'job-banner show ' + (job.running ? '' : (job.ok ? 'done' : 'failed'));
  document.getElementById('jobTitle').textContent = job.running
    ? `正在运行：${job.kind}`
    : (job.ok ? `任务完成：${job.kind}` : `任务失败：${job.kind}`);
  document.getElementById('jobDetail').textContent = job.detail || '';
  document.getElementById('jobElapsed').textContent = `耗时 ${job.elapsed_sec || 0}s`;
  if (job.logs && job.logs.length) {
    logBox.style.display = 'block';
    logBox.textContent = job.logs.join('\n');
    logBox.scrollTop = logBox.scrollHeight;
  }
}

async function startJob(kind, payload) {
  try {
    const snap = await api('/api/jobs/start', {
      method: 'POST',
      body: JSON.stringify({ kind, ...payload }),
    });
    renderJobBanner(snap);
    startPolling();
    toast('已启动后台任务：' + kind);
  } catch (e) {
    toast('启动失败：' + e.message, 'err');
  }
}

function startPolling() {
  if (POLL_TIMER) clearInterval(POLL_TIMER);
  POLL_TIMER = setInterval(async () => {
    try {
      const job = await api('/api/jobs/current');
      renderJobBanner(job);
      if (!job.running) {
        clearInterval(POLL_TIMER);
        POLL_TIMER = null;
        await refreshState();
        if (job.kind === 'fetch_candidates') loadCandidates();
        if (job.kind === 'weekly_review' && job.result) renderReviewBox(job.result);
        if (job.kind === 'replay_eval' && job.result) renderReplayResult(job.result);
        toast(
          job.ok ? `任务 ${job.kind} 已完成` : `任务 ${job.kind} 失败: ${job.error}`,
          job.ok ? 'ok' : 'err'
        );
      }
    } catch (_) {}
  }, 1500);
}

function confirmProductionSend() {
  if (!STATE) return;
  const n = (STATE.active_recipients || []).length;
  if (!confirm(`确认正式群发今天 (${STATE.date}) 的图文日报给全部 ${n} 位激活收件人吗？\n正式群发后将记录跨日去重并按策略清理旧刊。`)) {
    return;
  }
  startJob('send_production', {});
}

/* --------------------------------------------------------------------------
   TAB 2: CURATOR
   -------------------------------------------------------------------------- */
async function loadCandidates() {
  const prefs = STATE?.configs?.edition?.preferences || {};
  document.getElementById('prefBoost').value = (prefs.boost_keywords || []).join(', ');
  document.getElementById('prefBlock').value = (prefs.block_keywords || []).join(', ');
  document.getElementById('prefFreshness').value = prefs.freshness_hours || 72;

  const tf = document.getElementById('candTagFilter');
  const curTf = tf.value;
  tf.innerHTML = '<option value="">全部领域栏目</option>' + (STATE?.domains || []).map(d =>
    `<option value="${escAttr(d.id)}">${esc(d.names?.['zh-CN'] || d.id)} (${esc(d.id)})</option>`
  ).join('');
  if ([...tf.options].some(o => o.value === curTf)) tf.value = curTf;

  try {
    const res = await api('/api/candidates');
    CANDIDATES = res.candidates || [];
    renderCandidatesTable();
  } catch (e) {
    toast('读取候选池失败: ' + e.message, 'err');
  }
}

function renderCandidatesTable() {
  const q = (document.getElementById('candSearch').value || '').trim().toLowerCase();
  const tagF = document.getElementById('candTagFilter').value;
  const tb = document.getElementById('candTbody');
  const rows = CANDIDATES.filter(c => {
    if (tagF && !(c.tags || []).includes(tagF)) return false;
    if (q && !(`${c.title} ${c.primary_identity} ${c.url}`).toLowerCase().includes(q)) return false;
    return true;
  });

  document.getElementById('curatedCount').textContent = SELECTED_URLS.size;
  if (!rows.length) {
    tb.innerHTML = '<tr><td colspan="5" class="tbl-empty">暂无匹配候选，请点击上方「抓取最新候选池」。</td></tr>';
    return;
  }

  tb.innerHTML = rows.map(c => {
    const isSel = SELECTED_URLS.has(c.url);
    const tags = (c.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('');
    const boost = c.boosted ? '<span class="tag boost">加权命中</span>' : '';
    const href = safeHref(c.url);
    return `<tr class="${isSel ? 'is-selected' : ''}">
      <td><input type="checkbox" ${isSel ? 'checked' : ''} data-cand-url="${escAttr(c.url)}" aria-label="选择候选文章"></td>
      <td><strong>${esc(c.primary_identity || c.index_id)}</strong><div class="muted">${esc(c.index_id)}</div></td>
      <td>${tags}${boost}</td>
      <td><a href="${escAttr(href)}" target="_blank" rel="noopener noreferrer">${esc(c.title)}</a></td>
      <td class="muted tnum">${esc((c.published_at || '').slice(0, 10) || '待正文核验')}</td>
    </tr>`;
  }).join('');
}

function toggleCand(url, isChecked, rowEl) {
  if (isChecked) SELECTED_URLS.add(url);
  else SELECTED_URLS.delete(url);
  if (rowEl) rowEl.classList.toggle('is-selected', isChecked);
  document.getElementById('curatedCount').textContent = SELECTED_URLS.size;
}

function selectTopNCandidates(n) {
  SELECTED_URLS.clear();
  CANDIDATES.slice(0, n).forEach(c => SELECTED_URLS.add(c.url));
  renderCandidatesTable();
}

function clearCandidateSelection() {
  SELECTED_URLS.clear();
  renderCandidatesTable();
}

async function savePreferences() {
  const splitList = s => s.split(/[\n,，]+/).map(x => x.trim()).filter(Boolean);
  try {
    await api('/api/config/edition', {
      method: 'POST',
      body: JSON.stringify({
        preferences: {
          boost_keywords: splitList(document.getElementById('prefBoost').value),
          block_keywords: splitList(document.getElementById('prefBlock').value),
          freshness_hours: Number(document.getElementById('prefFreshness').value) || 72,
        },
      }),
    });
    toast('筛选偏好已保存', 'ok');
    await refreshState();
    loadCandidates();
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

function generateFromCurated() {
  const picked = CANDIDATES.filter(c => SELECTED_URLS.has(c.url));
  if (!picked.length) return toast('请先至少勾选 1 条候选新闻', 'err');
  startJob('generate_curated', { selected: picked });
}

/* --------------------------------------------------------------------------
   TAB 3: DYNAMIC DOMAINS, POLICY & SOURCES
   -------------------------------------------------------------------------- */
function renderPolicyAndSources() {
  const ed = STATE.configs.edition;
  const domains = STATE.domains || ed.domains || [];
  document.getElementById('domainsTbody').innerHTML = domains.map(d => {
    const zh = d.names?.['zh-CN'] || d.id;
    const en = d.names?.['en'] || '';
    const isSupp = d.tier === 'supplement';
    const nextTier = isSupp ? 'core' : 'supplement';
    const tierBadge = isSupp
      ? '<span class="tag supplement">专属增刊 (supplement)</span>'
      : '<span class="tag core">头版核心 (core)</span>';
    const dotColor = safeHex(d.accent, '#165b6b');
    return `<tr>
      <td><input type="checkbox" ${d.enabled !== false ? 'checked' : ''} data-action="toggle-domain" data-domain-id="${escAttr(d.id)}" aria-label="启用领域"></td>
      <td><span class="domain-dot" style="background:${dotColor};"></span><strong>${esc(zh)}</strong> <span class="muted">(${esc(d.id)}${en ? ' · ' + esc(en) : ''})</span></td>
      <td>
        ${tierBadge}
        <button type="button" class="btn sm" data-action="switch-domain-tier" data-domain-id="${escAttr(d.id)}" data-next-tier="${nextTier}">切换</button>
      </td>
      <td><input type="number" class="w-num-sm tnum" min="0" max="10" value="${Number(d.min_items ?? 1)}" data-action="update-domain-min" data-domain-id="${escAttr(d.id)}" aria-label="最低保障条数"></td>
      <td class="actions-cell"><button type="button" class="btn sm danger" data-action="delete-domain" data-domain-id="${escAttr(d.id)}">删除</button></td>
    </tr>`;
  }).join('');

  document.getElementById('polNewsMin').value = ed.news_min;
  document.getElementById('polNewsMax').value = ed.news_max;
  document.getElementById('polCharsMin').value = ed.body_chars_min;
  document.getElementById('polCharsMax').value = ed.body_chars_max;
  document.getElementById('polCharsTarget').value = ed.body_chars_target;
  document.getElementById('polMinutes').value = ed.reading_minutes;
  document.getElementById('polEnableImages').checked = ed.preferences?.enable_images !== false;

  const qWrap = document.getElementById('sectionQuotaInputs');
  const headings = ed.section_headings || {};
  qWrap.innerHTML = Object.entries(ed.sections || {}).map(([k, v]) => `
    <div class="field">
      <label>${esc(headings[k] || k)} (${esc(k)})</label>
      <input type="number" class="tnum" data-sec-quota="${escAttr(k)}" min="0" max="10" value="${Number(v) || 0}">
    </div>
  `).join('');

  const tb = document.getElementById('sourcesTbody');
  const health = STATE.source_health_7d || {};
  tb.innerHTML = (STATE.configs.sources.indices || []).map(s => {
    const en = s.enabled !== false;
    const h = health[s.id];
    const hBadge = h
      ? `<span class="tag tnum ${h.days_failed ? 'err' : 'ok'}">成功${Number(h.days_ok)}/失败${Number(h.days_failed)}</span><span class="muted tnum">刊发 ${Number(h.published)}</span>`
      : '<span class="muted">暂无7天记录</span>';
    const tags = (s.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('');
    const href = safeHref(s.url);
    return `<tr>
      <td><input type="checkbox" ${en ? 'checked' : ''} data-action="toggle-source" data-source-id="${escAttr(s.id)}" aria-label="启用信源"></td>
      <td><strong>${esc(s.id)}</strong><div class="muted">${esc(s.primary_identity)}</div></td>
      <td>${tags}</td>
      <td class="url-cell"><a href="${escAttr(href)}" target="_blank" rel="noopener noreferrer">${esc(s.url)}</a></td>
      <td>${hBadge}</td>
      <td class="actions-cell">
        <button type="button" class="btn sm" data-action="probe-source" data-source-id="${escAttr(s.id)}">测试</button>
        ${s.id !== 'weather' ? `<button type="button" class="btn sm danger" data-action="delete-source" data-source-id="${escAttr(s.id)}">删除</button>` : ''}
      </td>
    </tr>`;
  }).join('');
}

async function addDomain() {
  const id = document.getElementById('newDomId').value.trim().toLowerCase();
  const name_zh = document.getElementById('newDomZh').value.trim();
  const name_en = document.getElementById('newDomEn').value.trim();
  const tier = document.getElementById('newDomTier').value;
  const accent = document.getElementById('newDomColor').value;
  const min_items = Number(document.getElementById('newDomMin').value) || 0;
  if (!id || !name_zh) return toast('请填写领域 ID 和中文名称', 'err');
  try {
    await api('/api/config/domains', {
      method: 'POST',
      body: JSON.stringify({ action: 'add', id, name_zh, name_en, tier, accent, min_items }),
    });
    document.getElementById('newDomId').value = '';
    document.getElementById('newDomZh').value = '';
    document.getElementById('newDomEn').value = '';
    toast(`自定义领域 ${name_zh} (${id}) 已添加`, 'ok');
    refreshState();
  } catch (e) {
    toast('添加领域失败: ' + e.message, 'err');
  }
}

async function toggleDomain(id, enabled) {
  try {
    await api('/api/config/domains', {
      method: 'POST',
      body: JSON.stringify({ action: 'toggle', id, enabled, sync_sources: true }),
    });
    toast(`领域 ${id} 已${enabled ? '启用（已同步开启配套信源）' : '停用'}`, 'ok');
    refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function switchDomainTier(id, tier) {
  try {
    await api('/api/config/domains', {
      method: 'POST',
      body: JSON.stringify({ action: 'update', id, tier }),
    });
    toast(`领域 ${id} 已切换为 ${tier === 'core' ? '头版核心' : '专属增刊'}`, 'ok');
    refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function updateDomainMin(id, val) {
  try {
    await api('/api/config/domains', {
      method: 'POST',
      body: JSON.stringify({ action: 'update', id, min_items: Number(val) || 0 }),
    });
    toast(`领域 ${id} 最低保障条数已更新`, 'ok');
    refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function deleteDomain(id) {
  if (!confirm(`确定删除领域 ${id} 吗？`)) return;
  try {
    await api('/api/config/domains', {
      method: 'POST',
      body: JSON.stringify({ action: 'delete', id }),
    });
    toast(`领域 ${id} 已删除`, 'ok');
    refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function savePolicy() {
  const sections = {};
  document.querySelectorAll('[data-sec-quota]').forEach(el => {
    sections[el.dataset.secQuota] = Number(el.value) || 0;
  });
  try {
    await api('/api/config/edition', {
      method: 'POST',
      body: JSON.stringify({
        news_min: Number(document.getElementById('polNewsMin').value),
        news_max: Number(document.getElementById('polNewsMax').value),
        body_chars_min: Number(document.getElementById('polCharsMin').value),
        body_chars_max: Number(document.getElementById('polCharsMax').value),
        body_chars_target: Number(document.getElementById('polCharsTarget').value),
        reading_minutes: Number(document.getElementById('polMinutes').value),
        sections,
        preferences: { enable_images: document.getElementById('polEnableImages').checked },
      }),
    });
    toast('内容与配额配置已保存', 'ok');
    refreshState();
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

async function toggleSource(id, enabled) {
  try {
    await api('/api/config/sources', {
      method: 'POST',
      body: JSON.stringify({ action: 'toggle', id, enabled }),
    });
    toast(`信源 ${id} 已${enabled ? '启用' : '停用'}`, 'ok');
    refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function addSource() {
  const tags = document.getElementById('newSrcTags').value
    .split(/[,，\s]+/)
    .map(x => x.trim())
    .filter(Boolean);
  try {
    await api('/api/config/sources', {
      method: 'POST',
      body: JSON.stringify({
        action: 'add',
        id: document.getElementById('newSrcId').value.trim(),
        primary_identity: document.getElementById('newSrcIdent').value.trim(),
        url: document.getElementById('newSrcUrl').value.trim(),
        tags,
      }),
    });
    document.getElementById('newSrcId').value = '';
    document.getElementById('newSrcIdent').value = '';
    document.getElementById('newSrcUrl').value = '';
    toast('自定义信源已添加并加入白名单', 'ok');
    refreshState();
  } catch (e) {
    toast('添加失败: ' + e.message, 'err');
  }
}

async function deleteSource(id) {
  if (!confirm(`确定删除信源 ${id} 吗？`)) return;
  try {
    await api('/api/config/sources', {
      method: 'POST',
      body: JSON.stringify({ action: 'delete', id }),
    });
    toast(`信源 ${id} 已删除`, 'ok');
    refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function probeOneSource(id) {
  toast(`正在单源探测 ${id}...`);
  try {
    const r = await api('/api/sources/probe-one', {
      method: 'POST',
      body: JSON.stringify({ id }),
    });
    toast(
      r.ok
        ? `${id} 连通成功：发现 ${r.candidate_count} 条候选 (${r.elapsed_seconds}s)`
        : `${id} 失败: ${r.error_code || r.http_status}`,
      r.ok ? 'ok' : 'err'
    );
  } catch (e) {
    toast('探测失败: ' + e.message, 'err');
  }
}

/* --------------------------------------------------------------------------
   TAB 4: AGENT, COLORS, WEATHER, PROMPT & VISUAL TODO
   -------------------------------------------------------------------------- */
function renderAgentForm() {
  const ed = STATE.configs.edition;
  const ag = ed.agent_profile || {};
  const po = ed.personal_overlay || {};
  const loc = po.location || {};

  document.getElementById('agMode').value = ag.mode || 'default';
  document.getElementById('agEditionMode').value = ed.mode || 'personal';
  document.getElementById('agPubName').value = ed.publication_name || '今日邸报';

  const dlSel = document.getElementById('agDefaultLang');
  dlSel.innerHTML = (STATE.languages || []).map(l =>
    `<option value="${escAttr(l.code)}">${esc(l.label)}</option>`
  ).join('');
  dlSel.value = ed.default_language || 'zh-CN';
  document.getElementById('agSalutation').value = po.salutation || '读者';

  const tRec = document.getElementById('todoRecipientSelect');
  const curTRec = tRec.value;
  tRec.innerHTML = (STATE.preview_recipients || []).map(r =>
    `<option value="${escAttr(r.email)}">${r.email ? esc(r.label) : '默认主待办 (inbox/todo.md)'}</option>`
  ).join('');
  if ([...tRec.options].some(o => o.value === curTRec)) tRec.value = curTRec;

  document.getElementById('agAccent').value = ag.theme_accent || '#b88a44';
  document.getElementById('agHeader').value = ag.theme_header || '#12243b';
  renderColorSwatches();
  syncColorFromText('accent');
  syncColorFromText('header');

  document.getElementById('agEnableTodo').checked = po.enable_local_todo !== false;
  document.getElementById('agEnableWeather').checked = po.enable_weather !== false;
  document.getElementById('agOpenTone').value = ag.opening_tone || '';
  document.getElementById('agCloseTone').value = ag.closing_tone || '';
  document.getElementById('agCommFooter').value = ed.commercial_overlay?.footer_note || '';
  document.getElementById('locCityName').value = loc.city_name || '北京';
  document.getElementById('locLabel').value = loc.label || '';
  document.getElementById('locLatLon').value = (loc.latitude != null && loc.longitude != null)
    ? `${loc.latitude}, ${loc.longitude}`
    : '39.9042, 116.4074';

  const csel = document.getElementById('cityPresetSelect');
  if (csel.options.length <= 1) {
    (STATE.presets.cities || []).forEach((c, idx) => {
      const o = document.createElement('option');
      o.value = idx;
      o.textContent = `${c.city_name}（${c.latitude}, ${c.longitude}）`;
      csel.appendChild(o);
    });
  }
}

function onAgentModeChange() {
  if (document.getElementById('agMode').value === 'default') resetAgentDefault(false);
}

function applyCityPreset() {
  const idx = document.getElementById('cityPresetSelect').value;
  if (idx === '') return;
  const c = STATE.presets.cities[Number(idx)];
  if (!c) return;
  document.getElementById('locCityName').value = c.city_name;
  document.getElementById('locLabel').value = c.label;
  document.getElementById('locLatLon').value = `${c.latitude}, ${c.longitude}`;
}

function renderColorSwatches() {
  const curA = (document.getElementById('agAccent').value || '#b88a44').toLowerCase();
  const curH = (document.getElementById('agHeader').value || '#12243b').toLowerCase();
  document.getElementById('accentSwatches').innerHTML = ACCENT_PALETTE.map(c =>
    `<button type="button" class="swatch ${curA === c.hex ? 'active' : ''}" style="background:${c.hex};" title="${escAttr(c.name)} (${c.hex})" aria-label="${escAttr(c.name)}" data-swatch-which="accent" data-swatch-hex="${c.hex}"></button>`
  ).join('');
  document.getElementById('headerSwatches').innerHTML = HEADER_PALETTE.map(c =>
    `<button type="button" class="swatch ${curH === c.hex ? 'active' : ''}" style="background:${c.hex};" title="${escAttr(c.name)} (${c.hex})" aria-label="${escAttr(c.name)}" data-swatch-which="header" data-swatch-hex="${c.hex}"></button>`
  ).join('');
}

function pickColorSwatch(which, hex) {
  document.getElementById(which === 'accent' ? 'agAccent' : 'agHeader').value = hex;
  document.getElementById(which === 'accent' ? 'agAccentPicker' : 'agHeaderPicker').value = hex;
  renderColorSwatches();
  updateThemeMiniPreview();
}

function syncColorFromPicker(which) {
  const hex = document.getElementById(which === 'accent' ? 'agAccentPicker' : 'agHeaderPicker').value;
  document.getElementById(which === 'accent' ? 'agAccent' : 'agHeader').value = hex;
  renderColorSwatches();
  updateThemeMiniPreview();
}

function syncColorFromText(which) {
  const val = document.getElementById(which === 'accent' ? 'agAccent' : 'agHeader').value.trim();
  if (/^#[0-9a-fA-F]{6}$/.test(val)) {
    document.getElementById(which === 'accent' ? 'agAccentPicker' : 'agHeaderPicker').value = val;
  }
  renderColorSwatches();
  updateThemeMiniPreview();
}

function updateThemeMiniPreview() {
  const accent = safeHex(document.getElementById('agAccent').value, '#b88a44');
  const header = safeHex(document.getElementById('agHeader').value, '#12243b');
  const box = document.getElementById('themeMiniPreview');
  if (box) {
    box.style.background = header;
    box.style.borderTopColor = accent;
    box.style.borderBottomColor = accent;
  }
  const badge = document.getElementById('themePreviewBadge');
  if (badge) badge.style.background = accent;
  const title = document.getElementById('themePreviewTitle');
  if (title) title.textContent = document.getElementById('agPubName').value.trim() || '今日邸报';
}

function resetAgentDefault(doSave = true) {
  document.getElementById('agMode').value = 'default';
  document.getElementById('agEditionMode').value = 'personal';
  document.getElementById('agPubName').value = '今日邸报';
  document.getElementById('agSalutation').value = '读者';
  document.getElementById('agAccent').value = '#b88a44';
  document.getElementById('agHeader').value = '#12243b';
  syncColorFromText('accent');
  syncColorFromText('header');
  document.getElementById('agEnableTodo').checked = true;
  document.getElementById('agEnableWeather').checked = true;
  document.getElementById('agOpenTone').value = '';
  document.getElementById('agCloseTone').value = '';
  if (doSave) saveAgentProfile();
}

async function saveAgentProfile() {
  const parts = document.getElementById('locLatLon').value.split(/[,，\s]+/).map(Number);
  if (parts.length < 2 || Number.isNaN(parts[0]) || Number.isNaN(parts[1])) {
    return toast('请输入合法的纬度与经度，如 31.2304, 121.4737', 'err');
  }
  const edMode = document.getElementById('agEditionMode').value;
  try {
    await api('/api/config/edition', {
      method: 'POST',
      body: JSON.stringify({
        publication_name: document.getElementById('agPubName').value.trim(),
        mode: edMode,
        default_language: document.getElementById('agDefaultLang').value || 'zh-CN',
        agent_profile: {
          mode: document.getElementById('agMode').value,
          theme_accent: document.getElementById('agAccent').value.trim(),
          theme_header: document.getElementById('agHeader').value.trim(),
          opening_tone: document.getElementById('agOpenTone').value.trim(),
          closing_tone: document.getElementById('agCloseTone').value.trim(),
        },
        personal_overlay: {
          enabled: edMode === 'personal',
          salutation: document.getElementById('agSalutation').value.trim(),
          enable_local_todo: document.getElementById('agEnableTodo').checked,
          enable_weather: document.getElementById('agEnableWeather').checked,
          location: {
            city_name: document.getElementById('locCityName').value.trim(),
            label: document.getElementById('locLabel').value.trim(),
            latitude: parts[0],
            longitude: parts[1],
            mode: 'city_reference',
          },
        },
        commercial_overlay: {
          enabled: edMode === 'commercial',
          footer_note: document.getElementById('agCommFooter').value.trim(),
        },
      }),
    });
    toast('发信智能体与天气定位已保存（已同步 Open-Meteo 坐标）', 'ok');
    refreshState();
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

async function loadPrompt() {
  try {
    const r = await api('/api/prompt');
    document.getElementById('promptEditor').value = r.content || '';
  } catch (e) {
    toast('读取提示词失败: ' + e.message, 'err');
  }
}

async function savePrompt() {
  try {
    await api('/api/prompt', {
      method: 'POST',
      body: JSON.stringify({ content: document.getElementById('promptEditor').value }),
    });
    toast('发信智能体提示词已保存', 'ok');
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

function setTodoDateOffset(deltaDays) {
  const base = STATE?.date ? new Date(STATE.date + 'T00:00:00') : new Date();
  base.setDate(base.getDate() + deltaDays);
  const y = base.getFullYear();
  const m = String(base.getMonth() + 1).padStart(2, '0');
  const d = String(base.getDate()).padStart(2, '0');
  document.getElementById('todoDateInput').value = `${y}-${m}-${d}`;
  loadTodoItems();
}

async function loadTodoItems() {
  const dateInput = document.getElementById('todoDateInput');
  if (!dateInput.value) dateInput.value = STATE?.date || new Date().toISOString().slice(0, 10);
  const day = dateInput.value;
  const email = document.getElementById('todoRecipientSelect')?.value || '';
  try {
    const qs = new URLSearchParams({ date: day, email });
    const r = await api('/api/todo/items?' + qs.toString());
    TODO_ITEMS = r.items || [];
    document.getElementById('todoEditor').value = r.raw || '';
    document.getElementById('todoFilePath').textContent = email
      ? `专属隔离文件 (${email})`
      : 'inbox/todo.md';
    renderTodoList();
  } catch (e) {
    toast('读取待办失败: ' + e.message, 'err');
  }
}

function renderTodoList() {
  const el = document.getElementById('todoList');
  if (!TODO_ITEMS.length) {
    el.innerHTML = '<div class="todo-empty">该日期暂无待办事项，在上方输入内容按回车即可快速添加。</div>';
    return;
  }
  el.innerHTML = TODO_ITEMS.map((it, idx) => {
    const tagCls = it.done
      ? 'ok'
      : (it.tag === '今日必须' || it.tag === '逾期与风险' ? 'err' : (it.tag === '等待他人' ? 'boost' : ''));
    return `<div class="todo-item ${it.done ? 'done' : ''}">
      <input type="checkbox" ${it.done ? 'checked' : ''} data-todo-action="toggle" data-todo-idx="${idx}" aria-label="切换待办完成状态">
      <span class="tag ${tagCls}">${esc(it.done ? '已完成' : it.tag)}</span>
      <span class="todo-text">${esc(it.text)}</span>
      <button type="button" class="btn sm danger" data-todo-action="remove" data-todo-idx="${idx}">删除</button>
    </div>`;
  }).join('');
}

async function persistTodoItems() {
  const day = document.getElementById('todoDateInput').value || STATE?.date;
  const email = document.getElementById('todoRecipientSelect')?.value || '';
  const r = await api('/api/todo/items', {
    method: 'POST',
    body: JSON.stringify({ date: day, email, items: TODO_ITEMS }),
  });
  TODO_ITEMS = r.items || [];
  document.getElementById('todoEditor').value = r.raw || '';
  renderTodoList();
}

async function addTodoItem() {
  const inp = document.getElementById('todoNewText');
  const text = inp.value.trim();
  if (!text) return;
  const tag = document.getElementById('todoNewTag').value;
  TODO_ITEMS.push({ text, tag, done: false });
  inp.value = '';
  try {
    await persistTodoItems();
    toast('待办已添加并保存', 'ok');
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

async function toggleTodoItem(idx, done) {
  if (!TODO_ITEMS[idx]) return;
  TODO_ITEMS[idx].done = done;
  if (!done && TODO_ITEMS[idx].tag === '已完成') TODO_ITEMS[idx].tag = '下一步行动';
  try {
    await persistTodoItems();
  } catch (e) {
    toast('更新失败: ' + e.message, 'err');
  }
}

async function removeTodoItem(idx) {
  TODO_ITEMS.splice(idx, 1);
  try {
    await persistTodoItems();
    toast('待办已删除', 'ok');
  } catch (e) {
    toast('删除失败: ' + e.message, 'err');
  }
}

function toggleTodoRawMode() {
  TODO_RAW_MODE = !TODO_RAW_MODE;
  document.getElementById('todoVisualPane').style.display = TODO_RAW_MODE ? 'none' : 'block';
  document.getElementById('todoRawPane').style.display = TODO_RAW_MODE ? 'block' : 'none';
  document.getElementById('btnTodoRawToggle').textContent = TODO_RAW_MODE ? '清单模式' : '源码模式';
}

async function saveTodoRaw() {
  const email = document.getElementById('todoRecipientSelect')?.value || '';
  try {
    await api('/api/todo', {
      method: 'POST',
      body: JSON.stringify({ email, content: document.getElementById('todoEditor').value }),
    });
    toast('本机待办已保存（永不发往外部模型）', 'ok');
    loadTodoItems();
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

/* --------------------------------------------------------------------------
   TAB 5: INTEGRATIONS, SUBSCRIBERS, PROFILE DRAWER & EVOLUTION
   -------------------------------------------------------------------------- */
function renderIntegrationsForm() {
  const llm = STATE.configs.llm;
  document.getElementById('llmBaseUrl').value = llm.base_url || '';
  document.getElementById('llmFastModel').value = llm.models?.fast?.model || '';
  document.getElementById('llmWriterModel').value = llm.models?.writer?.model || '';
  document.getElementById('llmAuditorModel').value = llm.models?.auditor?.model || '';
  document.getElementById('llmKeyStatus').textContent = STATE.secrets.llm_configured
    ? ('已加密保存 ' + STATE.secrets.llm_masked)
    : '未配置';

  const del = STATE.configs.delivery;
  const smtp = del.smtp || {};
  document.getElementById('smtpHost').value = smtp.host || '';
  document.getElementById('smtpPort').value = smtp.port || 465;
  document.getElementById('smtpSecurity').value = smtp.security || 'ssl';
  document.getElementById('smtpSender').value = smtp.sender_email || '';
  document.getElementById('smtpFromName').value = smtp.from_name || '';
  document.getElementById('smtpRecipients').value = (smtp.recipient_emails || []).join('\n');
  document.getElementById('smtpRecipMode').value = del.delivery?.recipient_mode || 'static';
  document.getElementById('smtpTestMode').checked = del.delivery?.test_mode !== false;
  document.getElementById('smtpWebhook').value = del.alerts?.webhook_url || '';
  document.getElementById('smtpKeyStatus').textContent = STATE.secrets.smtp_configured
    ? ('已加密保存 ' + STATE.secrets.smtp_masked)
    : '未配置';
  if (!document.getElementById('probeTargetEmail').value) {
    document.getElementById('probeTargetEmail').value = smtp.sender_email || '';
  }
}

function applyLlmPreset() {
  const map = {
    deepseek: ['https://api.deepseek.com/v1', 'deepseek-chat'],
    qwen: ['https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen-plus'],
    gemini: ['https://generativelanguage.googleapis.com/v1beta/openai', 'gemini-2.5-flash'],
    zhipu: ['https://open.bigmodel.cn/api/paas/v4', 'glm-4-plus'],
  };
  const v = map[document.getElementById('llmPresetSelect').value];
  if (!v) return;
  document.getElementById('llmBaseUrl').value = v[0];
  document.getElementById('llmFastModel').value = v[1];
  document.getElementById('llmWriterModel').value = v[1];
  document.getElementById('llmAuditorModel').value = v[1];
}

function applySmtpPreset() {
  const p = STATE?.presets?.smtp?.[document.getElementById('smtpPresetSelect').value];
  if (!p) return;
  document.getElementById('smtpHost').value = p.host;
  document.getElementById('smtpPort').value = p.port;
  document.getElementById('smtpSecurity').value = p.security;
}

async function saveLlmConfig() {
  try {
    await api('/api/config/llm', {
      method: 'POST',
      body: JSON.stringify({
        base_url: document.getElementById('llmBaseUrl').value.trim(),
        models: {
          fast: { model: document.getElementById('llmFastModel').value.trim() },
          writer: { model: document.getElementById('llmWriterModel').value.trim() },
          auditor: { model: document.getElementById('llmAuditorModel').value.trim() },
        },
        api_key: document.getElementById('llmApiKey').value.trim(),
      }),
    });
    document.getElementById('llmApiKey').value = '';
    toast('大模型配置与密钥已安全保存', 'ok');
    refreshState();
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

async function testLlm() {
  toast('正在发送 20-token 连通性探针...');
  try {
    const r = await api('/api/test/llm', { method: 'POST', body: '{}' });
    toast(`大模型连通正常：${r.model} (${r.latency_ms}ms, ${r.tokens} tokens)`, 'ok');
  } catch (e) {
    toast('大模型连通失败: ' + e.message, 'err');
  }
}

async function saveSmtpConfig() {
  const emails = document.getElementById('smtpRecipients').value
    .split(/[\n,，\s]+/)
    .map(x => x.trim())
    .filter(Boolean);
  try {
    await api('/api/config/smtp', {
      method: 'POST',
      body: JSON.stringify({
        host: document.getElementById('smtpHost').value.trim(),
        port: Number(document.getElementById('smtpPort').value) || 465,
        security: document.getElementById('smtpSecurity').value,
        sender_email: document.getElementById('smtpSender').value.trim(),
        from_name: document.getElementById('smtpFromName').value.trim(),
        recipient_emails: emails,
        recipient_mode: document.getElementById('smtpRecipMode').value,
        test_mode: document.getElementById('smtpTestMode').checked,
        webhook_url: document.getElementById('smtpWebhook').value.trim(),
        auth_code: document.getElementById('smtpAuthCode').value.trim(),
      }),
    });
    document.getElementById('smtpAuthCode').value = '';
    toast('发件邮箱与投递配置已保存', 'ok');
    refreshState();
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

async function testSmtp() {
  const target = document.getElementById('probeTargetEmail').value.trim();
  toast(`正在发送无污染探针邮件到 ${target}...`);
  try {
    const r = await api('/api/test/smtp', {
      method: 'POST',
      body: JSON.stringify({
        target_email: target,
        auth_code: document.getElementById('smtpAuthCode').value.trim(),
      }),
    });
    toast(
      r.ok ? `探针邮件发送成功 (SMTP ${r.smtp_code})` : `探针失败: ${r.status}`,
      r.ok ? 'ok' : 'err'
    );
  } catch (e) {
    toast('探针失败: ' + e.message, 'err');
  }
}

async function loadSubscribers() {
  try {
    const res = await api('/api/subscribers');
    const dbRows = res.subscribers || [];
    const byEmail = new Map(dbRows.map(r => [r.email.toLowerCase(), { ...r, is_static: false }]));
    (STATE?.configs?.delivery?.smtp?.recipient_emails || []).forEach(em => {
      const low = String(em || '').trim().toLowerCase();
      if (!low) return;
      if (byEmail.has(low)) {
        byEmail.get(low).is_static = true;
      } else {
        byEmail.set(low, {
          email: low,
          name: '',
          tier: 'personal',
          edition: 'personal',
          status: 'active',
          profile: {},
          is_static: true,
          not_in_db: true,
        });
      }
    });
    LAST_SUBSCRIBERS = Array.from(byEmail.values());
    const tb = document.getElementById('subTbody');
    if (!LAST_SUBSCRIBERS.length) {
      tb.innerHTML = '<tr><td colspan="5" class="tbl-empty">暂无收件人，可在上方添加或批量导入。</td></tr>';
      return;
    }
    tb.innerHTML = LAST_SUBSCRIBERS.map((s, idx) => {
      const p = s.profile || {};
      const lang = p.language || STATE?.configs?.edition?.default_language || 'zh-CN';
      const badges = [
        `<span class="tag">${esc(lang)}</span>`,
        p.reading_style === 'brief' ? '<span class="tag boost">极速摘要</span>' : '',
        (p.domains && p.domains.length) ? `<span class="tag">${esc(p.domains.join(','))}</span>` : '',
        p.weather_location?.city_name ? `<span class="tag ok">${esc(p.weather_location.city_name)}天气</span>` : '',
        p.ai_personalize ? '<span class="tag boost">AI导语</span>' : '',
      ].filter(Boolean).join('');
      const staticTag = s.is_static ? '<span class="tag boost">固定收件人</span>' : '';
      return `<tr>
        <td><strong>${esc(s.email)}</strong><div>${staticTag}</div></td>
        <td>${esc(p.salutation || s.name || '-')}<div class="muted">${esc(p.role || '')}</div></td>
        <td>${badges || '<span class="muted">沿用全局默认</span>'}</td>
        <td><span class="tag">${esc(s.edition)}</span> <span class="tag ${s.status === 'active' ? 'ok' : 'err'}">${esc(s.status)}</span></td>
        <td class="actions-cell">
          <button type="button" class="btn sm secondary" data-sub-action="profile" data-sub-idx="${idx}">侧写与待办</button>
          ${!s.not_in_db ? `<button type="button" class="btn sm" data-sub-action="toggle" data-sub-idx="${idx}">${s.status === 'active' ? '暂停' : '启用'}</button>` : ''}
          ${!s.not_in_db ? `<button type="button" class="btn sm danger" data-sub-action="delete" data-sub-idx="${idx}">删除</button>` : ''}
        </td>
      </tr>`;
    }).join('');
  } catch (e) {
    toast('读取订阅者失败: ' + e.message, 'err');
  }
}

function openProfileDrawer(email) {
  const row = LAST_SUBSCRIBERS.find(x => x.email === email) || { email, name: '', profile: {} };
  const p = row.profile || {};
  document.getElementById('profEmail').value = email;
  document.getElementById('profTitleEmail').textContent = email;
  document.getElementById('profSalutation').value = p.salutation ?? row.name ?? '';
  document.getElementById('profRole').value = p.role || '';

  const lSel = document.getElementById('profLang');
  lSel.innerHTML = (STATE.languages || []).map(l =>
    `<option value="${escAttr(l.code)}">${esc(l.label)}</option>`
  ).join('');
  lSel.value = p.language || STATE?.configs?.edition?.default_language || 'zh-CN';

  document.getElementById('profStyle').value = p.reading_style || 'full';
  document.getElementById('profMaxItems').value = p.max_items || STATE?.configs?.edition?.news_max || 14;
  document.getElementById('profBoost').value = (p.boost_keywords || []).join(', ');
  document.getElementById('profBlock').value = (p.block_keywords || []).join(', ');
  document.getElementById('profNote').value = p.personal_note || '';
  document.getElementById('profEnableTodo').checked = p.enable_todo !== false;
  document.getElementById('profEnableWeather').checked = p.enable_weather !== false;
  document.getElementById('profAiPersonalize').checked = !!p.ai_personalize;

  const chosen = new Set(p.domains || []);
  document.getElementById('profDomainChecks').innerHTML = (STATE.domains || []).map(d => {
    const zh = d.names?.['zh-CN'] || d.id;
    const tagHint = d.tier === 'supplement' ? ' [增刊]' : ' [头版]';
    const checked = chosen.has(d.id);
    return `<label class="weekday-chip ${checked ? 'checked' : ''}"><input type="checkbox" value="${escAttr(d.id)}" ${checked ? 'checked' : ''}> ${esc(zh)}${tagHint}</label>`;
  }).join('');

  const cSel = document.getElementById('profCityPreset');
  if (cSel.options.length <= 1) {
    (STATE.presets?.cities || []).forEach((c, i) => {
      const o = document.createElement('option');
      o.value = i;
      o.textContent = `${c.city_name}（${c.latitude}, ${c.longitude}）`;
      cSel.appendChild(o);
    });
  }
  cSel.value = '';
  const wl = p.weather_location || null;
  document.getElementById('profCityName').value = wl?.city_name || '';
  document.getElementById('profLatLon').value = (wl && wl.latitude != null && wl.longitude != null)
    ? `${wl.latitude}, ${wl.longitude}`
    : '';

  const drawer = document.getElementById('profileDrawer');
  drawer.classList.add('show');
  drawer.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function closeProfileDrawer() {
  document.getElementById('profileDrawer').classList.remove('show');
}

function applyProfCityPreset() {
  const idx = document.getElementById('profCityPreset').value;
  if (idx === '') {
    document.getElementById('profCityName').value = '';
    document.getElementById('profLatLon').value = '';
    return;
  }
  const c = STATE.presets.cities[Number(idx)];
  if (!c) return;
  document.getElementById('profCityName').value = c.city_name;
  document.getElementById('profLatLon').value = `${c.latitude}, ${c.longitude}`;
}

async function saveRecipientProfile() {
  const email = document.getElementById('profEmail').value.trim();
  if (!email) return;
  const splitList = s => s.split(/[\n,，]+/).map(x => x.trim()).filter(Boolean);
  const domains = [];
  document.querySelectorAll('#profDomainChecks input[type="checkbox"]:checked').forEach(cb => {
    domains.push(cb.value);
  });

  let weather_location = null;
  const cname = document.getElementById('profCityName').value.trim();
  const ll = document.getElementById('profLatLon').value.trim();
  if (cname && ll) {
    const parts = ll.split(/[,，\s]+/).map(Number);
    if (parts.length < 2 || Number.isNaN(parts[0]) || Number.isNaN(parts[1])) {
      return toast('专属城市经纬度格式不正确，例如 31.2304, 121.4737', 'err');
    }
    weather_location = {
      city_name: cname,
      label: cname + '市区',
      latitude: parts[0],
      longitude: parts[1],
      mode: 'city_reference',
    };
  }

  const profile = {
    salutation: document.getElementById('profSalutation').value.trim(),
    role: document.getElementById('profRole').value.trim(),
    language: document.getElementById('profLang').value || 'zh-CN',
    reading_style: document.getElementById('profStyle').value || 'full',
    max_items: Number(document.getElementById('profMaxItems').value) || 14,
    domains,
    boost_keywords: splitList(document.getElementById('profBoost').value),
    block_keywords: splitList(document.getElementById('profBlock').value),
    weather_location,
    personal_note: document.getElementById('profNote').value.trim(),
    enable_todo: document.getElementById('profEnableTodo').checked,
    enable_weather: document.getElementById('profEnableWeather').checked,
    ai_personalize: document.getElementById('profAiPersonalize').checked,
  };
  try {
    await api('/api/subscribers/profile', {
      method: 'POST',
      body: JSON.stringify({ email, name: profile.salutation, profile }),
    });
    toast(`已保存 ${email} 的点对点侧写配置`, 'ok');
    await refreshState();
    await loadSubscribers();
  } catch (e) {
    toast('保存侧写失败: ' + e.message, 'err');
  }
}

function jumpToRecipientTodo() {
  const email = document.getElementById('profEmail').value.trim();
  switchTab('agent', { skipTodoLoad: true });
  const sel = document.getElementById('todoRecipientSelect');
  if (sel && [...sel.options].some(o => o.value === email)) {
    sel.value = email;
  }
  loadTodoItems();
}

function jumpToRecipientPreview() {
  const email = document.getElementById('profEmail').value.trim();
  switchTab('dashboard');
  const sel = document.getElementById('previewRecipientSelect');
  if (sel && [...sel.options].some(o => o.value === email)) {
    sel.value = email;
  }
  const lSel = document.getElementById('previewLangSelect');
  if (lSel) lSel.value = '';
  loadPreviewFrame();
}

async function addSubscriber() {
  try {
    await api('/api/subscribers', {
      method: 'POST',
      body: JSON.stringify({
        email: document.getElementById('subEmail').value.trim(),
        name: document.getElementById('subName').value.trim(),
        edition: document.getElementById('subEdition').value,
        tier: document.getElementById('subTier').value,
        status: 'active',
      }),
    });
    document.getElementById('subEmail').value = '';
    document.getElementById('subName').value = '';
    toast('订阅者已保存', 'ok');
    loadSubscribers();
    refreshState();
  } catch (e) {
    toast('保存失败: ' + e.message, 'err');
  }
}

async function toggleSub(email, name, tier, edition, status) {
  try {
    await api('/api/subscribers', {
      method: 'POST',
      body: JSON.stringify({ email, name, tier, edition, status }),
    });
    loadSubscribers();
    refreshState();
  } catch (e) {
    toast('更新状态失败: ' + e.message, 'err');
  }
}

async function deleteSub(email) {
  if (!confirm(`确定删除订阅者 ${email}？`)) return;
  try {
    await api('/api/subscribers?email=' + encodeURIComponent(email), { method: 'DELETE' });
    loadSubscribers();
    refreshState();
  } catch (e) {
    toast('删除失败: ' + e.message, 'err');
  }
}

async function importSubscribers() {
  const csv = document.getElementById('subCsvInput').value.trim();
  if (!csv) return;
  try {
    const r = await api('/api/subscribers/import', {
      method: 'POST',
      body: JSON.stringify({ csv, edition: document.getElementById('subEdition').value }),
    });
    document.getElementById('subCsvInput').value = '';
    toast(`导入完成：新增/更新 ${r.imported} 条，跳过 ${r.skipped} 条`, 'ok');
    loadSubscribers();
    refreshState();
  } catch (e) {
    toast('导入失败: ' + e.message, 'err');
  }
}

async function loadWeeklyReview() {
  try {
    const rep = await api('/api/evolution/review?days=7');
    renderReviewBox(rep);
  } catch (e) {
    toast('体检失败: ' + e.message, 'err');
  }
}

function renderReviewBox(rep) {
  const s = rep.summary || {};
  const recs = (rep.recommendations || []).map(r =>
    `<li><strong>[${esc(r.priority)} / ${esc(r.area)}]</strong> ${esc(r.action)}</li>`
  ).join('');
  document.getElementById('reviewBox').innerHTML = `
    <div class="review-summary tnum">已分析近 <strong>${esc(rep.issues_analyzed)}</strong> 期 · 平均单期费用 <strong>¥${esc(s.avg_cost_cny ?? '-')}</strong> · 返工次数 <strong>${esc(s.total_repair_calls ?? 0)}</strong></div>
    <ul class="review-list">${recs}</ul>
  `;
}

function renderReplayResult(res) {
  document.getElementById('reviewBox').innerHTML = `
    <div class="review-summary tnum"><strong>沙盒 A/B 回放完成 (${esc(res.day)})</strong>：门禁 <strong>${res.gate_passed ? '通过' : '失败'}</strong> · 费用 <strong>¥${esc(res.replay_cost?.cost_cny ?? '-')}</strong> · 产物 <code>${esc(res.candidate_markdown_path || '')}</code></div>
  `;
}

function startReplayFromPrompt() {
  const day = document.getElementById('previewDaySelect')?.value || STATE?.date;
  startJob('replay_eval', { date: day });
}

/* --------------------------------------------------------------------------
   DELEGATED EVENT BINDINGS & BOOTSTRAP
   -------------------------------------------------------------------------- */
function bindAppEvents() {
  // Sidebar navigation
  document.querySelectorAll('.sidebar-nav button[data-tab]').forEach(btn => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  // Theme switch
  document.querySelectorAll('[data-theme-value]').forEach(btn => {
    btn.addEventListener('click', () => setTheme(btn.dataset.themeValue));
  });

  // Mobile sidebar drawer
  const toggleBtn = document.getElementById('sidebarToggleBtn');
  if (toggleBtn) toggleBtn.addEventListener('click', toggleMobileSidebar);
  const scrim = document.getElementById('sidebarScrim');
  if (scrim) scrim.addEventListener('click', closeMobileSidebar);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && document.body.classList.contains('sidebar-open')) {
      closeMobileSidebar();
    }
  });

  // Sidebar schedule widget jump
  const schedCardBtn = document.getElementById('sidebarSchedCard');
  if (schedCardBtn) schedCardBtn.addEventListener('click', jumpToScheduleCard);

  // Topbar quick refresh
  const topRefreshBtn = document.getElementById('btnTopRefresh');
  if (topRefreshBtn) topRefreshBtn.addEventListener('click', refreshState);

  // Preview viewport switcher
  document.querySelectorAll('[data-preview-viewport]').forEach(btn => {
    btn.addEventListener('click', () => setPreviewViewport(btn.dataset.previewViewport));
  });

  // Weekday chip visual sync
  const wdBar = document.getElementById('schedWeekdaysBar');
  if (wdBar) {
    wdBar.addEventListener('change', () => syncWeekdayChipClasses('#schedWeekdaysBar'));
  }
  const profDomBar = document.getElementById('profDomainChecks');
  if (profDomBar) {
    profDomBar.addEventListener('change', () => syncWeekdayChipClasses('#profDomainChecks'));
  }

  // Tab 2: Candidate selection delegation
  const candTbody = document.getElementById('candTbody');
  if (candTbody) {
    candTbody.addEventListener('change', e => {
      const cb = e.target.closest('input[type="checkbox"][data-cand-url]');
      if (!cb) return;
      toggleCand(cb.dataset.candUrl, cb.checked, cb.closest('tr'));
    });
  }

  // Tab 3: Domains table delegation
  const domainsTbody = document.getElementById('domainsTbody');
  if (domainsTbody) {
    domainsTbody.addEventListener('change', e => {
      const target = e.target;
      const did = target.dataset.domainId;
      if (!did) return;
      if (target.dataset.action === 'toggle-domain') {
        toggleDomain(did, target.checked);
      } else if (target.dataset.action === 'update-domain-min') {
        updateDomainMin(did, target.value);
      }
    });
    domainsTbody.addEventListener('click', e => {
      const btn = e.target.closest('button[data-action]');
      if (!btn) return;
      const did = btn.dataset.domainId;
      if (btn.dataset.action === 'switch-domain-tier') {
        switchDomainTier(did, btn.dataset.nextTier);
      } else if (btn.dataset.action === 'delete-domain') {
        deleteDomain(did);
      }
    });
  }

  // Tab 3: Sources table delegation
  const sourcesTbody = document.getElementById('sourcesTbody');
  if (sourcesTbody) {
    sourcesTbody.addEventListener('change', e => {
      const cb = e.target.closest('input[type="checkbox"][data-action="toggle-source"]');
      if (!cb) return;
      toggleSource(cb.dataset.sourceId, cb.checked);
    });
    sourcesTbody.addEventListener('click', e => {
      const btn = e.target.closest('button[data-action]');
      if (!btn) return;
      const sid = btn.dataset.sourceId;
      if (btn.dataset.action === 'probe-source') {
        probeOneSource(sid);
      } else if (btn.dataset.action === 'delete-source') {
        deleteSource(sid);
      }
    });
  }

  // Tab 4: Color swatch delegation
  ['accentSwatches', 'headerSwatches'].forEach(id => {
    const bar = document.getElementById(id);
    if (!bar) return;
    bar.addEventListener('click', e => {
      const btn = e.target.closest('button[data-swatch-which]');
      if (!btn) return;
      pickColorSwatch(btn.dataset.swatchWhich, btn.dataset.swatchHex);
    });
  });

  // Tab 4: Todo list delegation
  const todoList = document.getElementById('todoList');
  if (todoList) {
    todoList.addEventListener('change', e => {
      const cb = e.target.closest('input[type="checkbox"][data-todo-action="toggle"]');
      if (!cb) return;
      toggleTodoItem(Number(cb.dataset.todoIdx), cb.checked);
    });
    todoList.addEventListener('click', e => {
      const btn = e.target.closest('button[data-todo-action="remove"]');
      if (!btn) return;
      removeTodoItem(Number(btn.dataset.todoIdx));
    });
  }

  // Tab 5: Subscribers table delegation
  const subTbody = document.getElementById('subTbody');
  if (subTbody) {
    subTbody.addEventListener('click', e => {
      const btn = e.target.closest('button[data-sub-action]');
      if (!btn) return;
      const row = LAST_SUBSCRIBERS[Number(btn.dataset.subIdx)];
      if (!row) return;
      const act = btn.dataset.subAction;
      if (act === 'profile') {
        openProfileDrawer(row.email);
      } else if (act === 'toggle') {
        const nextStatus = row.status === 'active' ? 'paused' : 'active';
        toggleSub(row.email, row.name || '', row.tier || 'free', row.edition || 'commercial', nextStatus);
      } else if (act === 'delete') {
        deleteSub(row.email);
      }
    });
  }
}

initTheme();
bindAppEvents();
refreshState();
