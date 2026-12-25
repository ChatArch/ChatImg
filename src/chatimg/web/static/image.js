'use strict';
const $ = id => document.getElementById(id);
const narrow = matchMedia('(max-width:1080px)');
const filenameOK = /^\d{8}T\d{6}Z-(?:[0-9a-f]{10}|[0-9a-f]{32})\.png$/;
let user = {}, caps, active, editing = false, pending = false, reference = null, records = [];
let shareEnabled = false;
let currentView = 'studio';
let adminState = null;
let editingChannelId = null;

function message(text = '', error = false) {
  $('message').textContent = text;
  $('message').classList.toggle('error', error);
}
function warn(error) { message(error.message || '请求失败，请稍后重试。', true); }
function chMessage(text = '', error = false) {
  $('chMsg').textContent = text;
  $('chMsg').classList.toggle('error', error);
}
function theme(modeName) {
  document.documentElement.dataset.theme = modeName;
  try { localStorage.setItem('chatimg.theme', modeName); } catch {}
}
try { theme(localStorage.getItem('chatimg.theme') || (matchMedia('(prefers-color-scheme:dark)').matches ? 'dark' : 'light')); } catch {}
$('theme').onclick = () => theme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
document.querySelectorAll('.toggle').forEach(b => b.onclick = () => document.body.classList.toggle(narrow.matches ? 'open' : 'collapsed'));
const hideSide = () => document.body.classList.remove('open');
$('shade').onclick = hideSide;
document.addEventListener('keydown', e => { if (e.key === 'Escape') hideSide(); });

async function api(path, body, method) {
  const args = {credentials:'same-origin', cache:'no-store'};
  const verb = method || (body !== undefined ? 'POST' : 'GET');
  args.method = verb;
  if (verb !== 'GET' && verb !== 'HEAD') {
    args.headers = {};
    if (user.csrf_token) args.headers['X-CSRF-Token'] = user.csrf_token;
    if (body !== undefined) {
      args.headers['Content-Type'] = 'application/json';
      args.body = JSON.stringify(body);
    }
  }
  const response = await fetch(path, args);
  let data;
  try { data = await response.json(); } catch { throw new Error('服务器未返回有效结果，请先查看历史，避免重复提交。'); }
  if (!response.ok || data.ok === false) {
    if (response.status === 401) {
      $('resetGuest').hidden = !caps?.allow_guest;
      $('signIn').hidden = false;
    }
    throw new Error(data.error?.message || (typeof data.error === 'string' ? data.error : '请求失败，请检查设置。'));
  }
  return data;
}

function setPrompt(value) {
  $('prompt').value = value;
  $('length').textContent = value.length + ' / 1800';
}
$('prompt').oninput = () => {
  $('length').textContent = $('prompt').value.length + ' / 1800';
  message();
};

const examples = {
  '雪山晨光':'横构图，晨光落在起伏的雪峰上，远处山峦隐入蓝色薄雾，柔和的金色高光，细腻自然摄影。',
  '城市雨夜':'雨后的街巷，一辆蓝色自行车停在暖光橱窗旁。低机位，路面积水倒映霓虹，电影质感。',
  '静物海报':'暖灰色棚拍背景，哑光绿色陶瓷瓶与一枝白色山茶，柔和侧逆光，干净留白，杂志封面构图。'
};
for (const [label, text] of Object.entries(examples)) {
  const button = document.createElement('button');
  button.textContent = label;
  button.onclick = () => {
    if (pending) return;
    setPrompt(text); message(); $('prompt').focus();
  };
  $('examples').append(button);
}

function activeOpenAIChannels() {
  if (!caps?.admin || !Array.isArray(caps.openai_channels)) return [];
  return caps.openai_channels.filter(c => c.enabled && c.configured);
}
function selectedOpenAIChannel() {
  if (!caps?.admin) return null;
  const list = activeOpenAIChannels();
  if (!list.length) return null;
  const chosen = $('channel').value;
  return list.find(c => c.id === chosen) || list.find(c => c.is_default) || list[0];
}
function effectiveChannels() {
  if (!caps) return [];
  const base = caps.channels || [];
  if (!caps.admin) return base;
  const ch = selectedOpenAIChannel();
  const nonGpt = base.filter(s => !s.id.startsWith('gpt-image-2-'));
  const apiMode = ch ? ch.api_mode : (caps.api_mode || 'responses');
  const sizes = apiMode === 'responses' ? ['1024x1024', '1536x1024'] : ['1024x1024', '1536x1024', '1024x1536'];
  const gptPresets = [
    {id:'gpt-image-2-low', label:'GPT Image 2 · 快速', edit:true, sizes, configured:!!ch},
    {id:'gpt-image-2-medium', label:'GPT Image 2 · 标准', edit:true, sizes, configured:!!ch},
  ];
  if (apiMode === 'images') {
    gptPresets.push({id:'gpt-image-2-high', label:'GPT Image 2 · 精细', edit:true, sizes, configured:!!ch});
  }
  return [...gptPresets, ...nonGpt];
}
function selected() { return effectiveChannels().find(x => x.id === $('model').value); }

function populateChannelSelect(preferredChannelId) {
  if (!caps?.admin) {
    $('channelRow').hidden = true;
    return;
  }
  const list = activeOpenAIChannels();
  const prev = preferredChannelId || $('channel').value;
  if (!list.length) {
    $('channel').replaceChildren(new Option('暂无可用 GPT 渠道（请先到渠道管理配置）', ''));
    $('channel').disabled = true;
  } else {
    $('channel').disabled = false;
    $('channel').replaceChildren(...list.map(ch => {
      const tags = [];
      if (ch.is_default) tags.push('默认');
      tags.push(ch.kind === 'codex' ? 'Codex' : 'API Key');
      tags.push(ch.api_mode === 'images' ? 'Images' : 'Responses');
      return new Option(`${ch.label}（${tags.join(' · ')}）`, ch.id);
    }));
    const target = list.find(c => c.id === prev)?.id || caps.default_channel_id || list[0].id;
    $('channel').value = target;
  }
  const enabledCount = list.length;
  const totalCount = (caps.openai_channels || []).length;
  $('channelCount').textContent = totalCount ? `${enabledCount}/${totalCount}` : '';
}

function configure() {
  const spec = selected();
  if (!spec) { $('submit').disabled = true; return; }
  const isGpt = spec.id.startsWith('gpt-image-2-');
  $('channelRow').hidden = !(caps.admin && isGpt);
  const previous = $('size').value;
  $('size').replaceChildren(...spec.sizes.map(dim => new Option(dim.includes(':') ? dim + ' · 2K' : dim.replace('x',' × '), dim)));
  if (spec.sizes.includes(previous)) $('size').value = previous;
  const extended = editing || !isGpt;
  const needLogin = !user.authenticated && (extended || !caps.allow_guest);
  $('signIn').hidden = !needLogin;
  let problem = '';
  if (!spec.configured) problem = isGpt && caps.admin ? '暂无已启用的 GPT 渠道，请前往「渠道管理」启用或新增。' : '此模型尚未配置，请选择其他模型。';
  else if (needLogin) problem = '登录后可使用已授权的通道。';
  else if (extended && !caps.admin) problem = '改图与扩展通道仅向工作台管理员开放。';
  else if (extended && !caps.extended_limit) problem = '管理员已暂停改图与扩展通道。';
  $('submit').disabled = !!problem;
  let note = '本次生成 1 张图片，按所选通道计费。';
  if (isGpt && caps.admin) {
    const ch = selectedOpenAIChannel();
    if (ch) {
      const kindText = ch.kind === 'codex' ? 'Codex / Responses' : (ch.api_mode === 'images' ? '官方 Images API' : 'OpenAI API / Responses');
      note = `通过「${ch.label}」（${kindText}）生成 1 张图片。`;
    }
  } else if (spec.id === 'kling-image-4.0') note = '可灵国内图片 API · 单张 2K，按开发者平台图片额度计费。';
  else if (spec.id.startsWith('local:')) note = '使用本地 GPU 生成 1 张图片。';
  if (!user.authenticated && caps.allow_guest) note += ' 访客使用管理员指定的默认渠道，结果凭链接访问。';
  $('notice').textContent = problem || note;
  message();
}

function mode(edit, preferred) {
  editing = edit;
  $('create').setAttribute('aria-pressed', String(!edit));
  $('edit').setAttribute('aria-pressed', String(edit));
  $('input').hidden = !edit;
  $('prompt').placeholder = edit ? '希望改动哪些细节？哪些内容需要保留？' : '描述主体、场景、光线和画面风格…';
  $('submit').querySelector('span').textContent = edit ? '生成改图' : '生成图片';
  if (!caps) return;
  const current = preferred || $('model').value;
  const list = effectiveChannels().filter(s => edit ? s.edit : !s.edit_only);
  $('model').replaceChildren(...list.map(s => new Option(s.label + (s.configured ? '' : ' · 未配置'), s.id)));
  $('model').value = list.find(s => s.id === current)?.id || list.find(s => s.configured)?.id || list[0]?.id || '';
  configure();
}
$('create').onclick = () => mode(false);
$('edit').onclick = () => mode(true);
$('model').onchange = configure;
$('channel').onchange = () => {
  const currentModel = $('model').value;
  mode(editing, currentModel);
};

function changeReference(file) {
  if (pending) return;
  message();
  if (file && (!['image/png','image/webp','image/jpeg'].includes(file.type) || file.size > 2097152)) {
    message('请使用 2 MiB 以内的 PNG、JPEG 或 WebP 图片。', true);
    file = null;
  }
  reference = file;
  $('thumb').hidden = $('clear').hidden = !file;
  $('fileLabel').textContent = file ? file.name || '当前图片' : '点击选择或拖入参考图';
  $('file').value = '';
  $('thumb').removeAttribute('src');
  if (file) {
    const reader = new FileReader();
    reader.onload = () => { if (reference === file) $('thumb').src = reader.result; };
    reader.onerror = () => { changeReference(null); message('读取参考图失败。', true); };
    reader.readAsDataURL(file);
  }
}
$('file').onchange = () => changeReference($('file').files[0]);
$('drop').ondragover = e => e.preventDefault();
$('drop').ondrop = e => { e.preventDefault(); changeReference(e.dataTransfer.files[0]); };
$('clear').onclick = () => changeReference(null);

function navigate(view) {
  if (pending) return;
  if (view === 'channels' && !caps?.admin) return;
  currentView = view;
  hideSide();
  $('work').hidden = view !== 'studio';
  $('archive').hidden = view !== 'archive';
  $('channelsView').hidden = view !== 'channels';
  for (const [v, btnId] of [['studio','studio'],['archive','library'],['channels','channelsNav']]) {
    if (v === view) $(btnId).setAttribute('aria-current', 'page');
    else $(btnId).removeAttribute('aria-current');
  }
  $('title').textContent = view === 'archive' ? '作品库' : (view === 'channels' ? '渠道管理' : '图片创作');
  document.querySelector('main').scrollTop = 0;
  if (view === 'archive') loadHistory();
  if (view === 'channels') loadAdminChannels();
}
$('studio').onclick = () => navigate('studio');
$('library').onclick = () => navigate('archive');
$('channelsNav').onclick = () => navigate('channels');
$('manageChannelsLink').onclick = () => navigate('channels');

function show(item) {
  if (item && !filenameOK.test(item.filename)) throw new Error('无法识别图片。');
  active = item;
  $('view').hidden = $('actions').hidden = !item;
  $('empty').hidden = !!item;
  $('shared').hidden = true;
  const url = new URL(location.href);
  if (item) {
    $('save').href = $('result').src = '/generated/' + item.filename;
    $('save').download = item.filename;
    const parts = [];
    if (item.channel_label) parts.push(item.channel_label);
    parts.push(item.width + ' × ' + item.height);
    parts.push((item.bytes / 1024).toFixed(0) + ' KB');
    $('meta').textContent = parts.join(' · ');
    $('share').hidden = !shareEnabled;
    $('again').hidden = !caps.admin;
    url.searchParams.set('image',item.filename);
  } else {
    $('result').removeAttribute('src'); $('save').removeAttribute('href'); $('meta').textContent = '';
    url.searchParams.delete('image');
  }
  history.replaceState(null,'',url);
}
$('new').onclick = () => {
  if (pending) return;
  navigate('studio'); changeReference(null); setPrompt(''); show(null); mode(false); $('prompt').focus();
};
$('view').onclick = () => { $('lightbox').querySelector('img').src = $('result').src; $('lightbox').showModal(); };
$('close').onclick = () => $('lightbox').close();
$('again').onclick = async () => {
  const old = active;
  try {
    const res = await fetch('/generated/' + old.filename);
    if (!res.ok) throw new Error('无法读取原图，请检查登录状态。');
    const file = await res.blob();
    if (old !== active || pending) return;
    mode(true);
    changeReference(file); $('prompt').focus();
  } catch (e) { warn(e); }
};
function tile(item) {
  const b = document.createElement('button');
  const img = new Image();
  img.alt = ''; img.loading = 'lazy'; img.src = '/generated/' + item.filename;
  const info = document.createElement('div'), label = document.createElement('b'), sub = document.createElement('small');
  label.textContent = item.prompt;
  const metaParts = [new Date(item.created_at * 1000).toLocaleString(), item.width + ' × ' + item.height];
  if (item.channel_label) metaParts.push(item.channel_label);
  sub.textContent = metaParts.join(' · ');
  info.append(label, sub); b.append(img, info);
  b.onclick = () => {
    if (pending) return;
    navigate('studio'); changeReference(null);
    if (item.channel_id && caps?.admin) populateChannelSelect(item.channel_id);
    mode(false, item.model);
    if (selected()?.sizes.includes(item.size)) $('size').value = item.size;
    setPrompt(item.prompt); show(item);
    if (narrow.matches) $('canvas').scrollIntoView({block:'center'});
  };
  return b;
}
async function loadHistory(offset = 0) {
  if (!user.authenticated) {
    $('recent').replaceChildren(); $('grid').replaceChildren();
    const p = document.createElement('p'); p.textContent = '登录后可查看历史作品。';
    $('recent').append(p.cloneNode(true)); $('grid').append(p);
    return;
  }
  try {
    const page = await api('/api/history?limit=24&offset=' + offset);
    records = [...records.slice(0, offset), ...page.items.filter(i => filenameOK.test(i.filename))];
    $('count').textContent = page.total || '';
    $('recent').replaceChildren(...records.slice(0,12).map(tile));
    $('grid').replaceChildren(...records.map(tile));
    if (!records.length) {
      const p = document.createElement('p'); p.textContent = '还没有保存的作品。';
      $('recent').append(p.cloneNode(true)); $('grid').append(p);
    }
    $('more').hidden = records.length >= page.total;
  } catch { $('recent').textContent = $('grid').textContent = '无法读取历史，请重新登录。'; }
}
$('more').onclick = () => loadHistory(records.length);
$('refresh').onclick = () => loadHistory();
$('logout').onclick = async () => {
  if (pending) return;
  try { await api('/api/logout',{}); location.replace('/'); } catch(e) { warn(e); }
};
$('resetGuest').onclick = async () => {
  try { await api('/api/guest/reset',{}); location.replace('/'); } catch(e) { warn(e); }
};
$('share').onclick = async () => {
  if (!active || pending || !confirm('将当前图片上传到 ChatShare，任何持有链接的人都可访问。确认公开分享？')) return;
  const item = active;
  $('share').disabled = true;
  try {
    const data = await api('/api/share',{filename:item.filename});
    if (active === item) {
      $('shared').querySelector('input').value = data.url;
      $('shared').hidden = false;
    }
  } catch(e) { warn(e); }
  finally { $('share').disabled = false; }
};
$('copy').onclick = async () => {
  const input = $('shared').querySelector('input');
  try { await navigator.clipboard.writeText(input.value); message('链接已复制。'); }
  catch { input.select(); message('请手动复制选中的链接。'); }
};
$('form').onsubmit = async e => {
  e.preventDefault();
  if (pending || !caps || $('submit').disabled) return;
  const prompt = $('prompt').value.trim();
  if (!prompt) { message('请先填写画面描述。', true); $('prompt').focus(); return; }
  const modelVal = $('model').value;
  const body = {prompt, model: modelVal, size:$('size').value};
  if (caps.admin && modelVal.startsWith('gpt-image-2-') && $('channel').value) {
    body.channel_id = $('channel').value;
  }
  if (editing) {
    const data = $('thumb').getAttribute('src');
    if (!reference || !data?.startsWith('data:image/')) { message('请先选择有效的参考图。', true); return; }
    body.reference = data.split(',')[1];
  }
  pending = $('editor').disabled = true;
  $('busy').hidden = false; $('actions').hidden = $('shared').hidden = true;
  $('timer').textContent = '正在绘制…';
  const start = Date.now();
  const ticker = setInterval(() => { $('timer').textContent = '正在绘制 · ' + Math.floor((Date.now() - start)/1000) + ' 秒'; }, 1000);
  message('请保留此页面，生成期间无需重复提交。');
  if (narrow.matches) $('canvas').scrollIntoView({block:'center'});
  try {
    const item = await api('/api/generate',body);
    show(item); message('生成完成，用时 ' + item.elapsed_sec + ' 秒。');
    await loadHistory();
  } catch(e) { warn(e); $('actions').hidden = !active; $('message').scrollIntoView({block:'nearest'}); }
  finally { clearInterval(ticker); pending = $('editor').disabled = false; $('busy').hidden = true; }
};

/* ---------------- Admin Channel Management ---------------- */

function pill(text, cls = '') {
  const el = document.createElement('span');
  el.className = cls ? `pill ${cls}` : 'pill';
  el.textContent = text;
  return el;
}

function toggleSourceFields() {
  const src = $('cfSource').value;
  $('cfProfileBlock').hidden = src !== 'profile';
  $('cfInlineBlock').hidden = src !== 'inline';
  $('cfProfile').required = src === 'profile';
  $('cfInlineBase').required = src === 'inline';
  $('cfInlineKey').required = src === 'inline' && !editingChannelId;
}
$('cfSource').onchange = toggleSourceFields;

$('cfKind').onchange = () => {
  if (!editingChannelId) {
    const isApi = $('cfKind').value === 'openai_api';
    $('cfMode').value = isApi ? 'images' : 'responses';
    $('cfAllowGuest').checked = !isApi;
  }
};

$('cfProfileSelect').onchange = () => {
  const val = $('cfProfileSelect').value;
  if (val) {
    $('cfProfile').value = val;
    if (!$('cfLabel').value.trim()) {
      $('cfLabel').value = ($('cfKind').value === 'codex' ? 'Codex · ' : 'OpenAI · ') + val;
    }
  }
};

function populateProfileOptions(selectedProfile = '') {
  const list = adminState?.available_profiles || [];
  const opts = [new Option('— 选择本机已配置的 OpenAI Profile（或下方手填）—', '')];
  for (const p of list) {
    const suffix = [p.api_base ? new URL(p.api_base).host : '未设地址', p.has_key ? '有密钥' : '缺密钥'].join(' · ');
    opts.push(new Option(`${p.profile}（${suffix}）`, p.profile));
  }
  $('cfProfileSelect').replaceChildren(...opts);
  $('cfProfileSelect').value = list.some(p => p.profile === selectedProfile) ? selectedProfile : '';
}

function openChannelEditor(channel = null) {
  chMessage();
  editingChannelId = channel ? channel.id : null;
  $('channelEditor').hidden = false;
  $('presetRow').hidden = !!channel;
  $('editorTitle').textContent = channel ? `编辑渠道：${channel.label}` : '新增 GPT / OpenAI 渠道';
  $('cfId').disabled = !!channel;
  $('cfInlineKey').value = '';
  $('cfInlineKey').placeholder = channel && channel.source === 'inline' && channel.has_key
    ? '留空保持现有密钥不变'
    : '输入 API Key（保存后不回显）';

  if (channel) {
    $('cfLabel').value = channel.label || '';
    $('cfId').value = channel.id || '';
    $('cfKind').value = channel.kind || 'codex';
    $('cfMode').value = channel.api_mode || 'responses';
    $('cfSource').value = channel.source || 'profile';
    $('cfHostModel').value = channel.host_model || '';
    $('cfProfile').value = channel.profile || '';
    $('cfProfileBase').value = channel.source === 'profile' ? (channel.api_base || '') : '';
    $('cfInlineBase').value = channel.source === 'inline' ? (channel.api_base || '') : '';
    $('cfNotes').value = channel.notes || '';
    $('cfEnabled').checked = !!channel.enabled;
    $('cfAllowGuest').checked = !!channel.allow_guest;
    $('cfSetDefault').checked = !!channel.is_default;
    populateProfileOptions(channel.profile || '');
  } else {
    applyPreset('codex');
  }
  toggleSourceFields();
  $('channelEditor').scrollIntoView({behavior:'smooth', block:'nearest'});
}

function applyPreset(name) {
  editingChannelId = null;
  $('cfId').disabled = false;
  $('cfId').value = '';
  $('cfLabel').value = '';
  $('cfInlineKey').value = '';
  $('cfInlineKey').placeholder = '输入 API Key（保存后不回显）';
  $('cfProfile').value = '';
  $('cfProfileBase').value = '';
  $('cfNotes').value = '';
  $('cfEnabled').checked = true;
  $('cfSetDefault').checked = false;
  populateProfileOptions('');

  if (name === 'codex') {
    $('cfKind').value = 'codex';
    $('cfMode').value = 'responses';
    $('cfSource').value = 'profile';
    $('cfHostModel').value = 'gpt-5.6-sol';
    $('cfInlineBase').value = '';
    $('cfAllowGuest').checked = true;
  } else if (name === 'openai_api') {
    $('cfKind').value = 'openai_api';
    $('cfMode').value = 'images';
    $('cfSource').value = 'inline';
    $('cfHostModel').value = '';
    $('cfInlineBase').value = 'https://api.openai.com/v1';
    $('cfAllowGuest').checked = false;
  } else {
    $('cfKind').value = 'openai_api';
    $('cfMode').value = 'images';
    $('cfSource').value = 'inline';
    $('cfHostModel').value = '';
    $('cfInlineBase').value = '';
    $('cfAllowGuest').checked = false;
  }
  toggleSourceFields();
}

document.querySelectorAll('[data-preset]').forEach(btn => {
  btn.onclick = () => applyPreset(btn.dataset.preset);
});
$('addChannel').onclick = () => openChannelEditor(null);
$('cancelEditor').onclick = $('cfCancel').onclick = () => { $('channelEditor').hidden = true; editingChannelId = null; };

async function syncCapabilitiesAfterAdminChange() {
  caps = await api('/api/capabilities');
  populateChannelSelect();
  mode(editing);
}

$('channelForm').onsubmit = async e => {
  e.preventDefault();
  chMessage();
  const source = $('cfSource').value;
  const payload = {
    label: $('cfLabel').value.trim(),
    kind: $('cfKind').value,
    source,
    api_mode: $('cfMode').value,
    host_model: $('cfHostModel').value.trim(),
    notes: $('cfNotes').value.trim(),
    enabled: $('cfEnabled').checked,
    allow_guest: $('cfAllowGuest').checked,
    set_default: $('cfSetDefault').checked,
  };
  if (!editingChannelId && $('cfId').value.trim()) {
    payload.id = $('cfId').value.trim();
  }
  if (source === 'profile') {
    payload.profile = $('cfProfile').value.trim();
    payload.api_base = $('cfProfileBase').value.trim();
  } else {
    payload.api_base = $('cfInlineBase').value.trim();
    if ($('cfInlineKey').value.trim()) {
      payload.api_key = $('cfInlineKey').value.trim();
    }
  }
  $('cfSave').disabled = true;
  try {
    if (editingChannelId) {
      adminState = await api('/api/admin/channels/' + encodeURIComponent(editingChannelId), payload, 'PUT');
      chMessage('渠道已更新并即时生效。');
    } else {
      adminState = await api('/api/admin/channels', payload, 'POST');
      chMessage('新渠道已保存并即时生效。');
    }
    $('channelEditor').hidden = true;
    editingChannelId = null;
    renderAdminChannels();
    await syncCapabilitiesAfterAdminChange();
  } catch (err) {
    chMessage(err.message || '保存失败，请检查表单。', true);
  } finally {
    $('cfSave').disabled = false;
  }
};

function renderOpenAICard(ch) {
  const card = document.createElement('article');
  card.className = 'ch-card' + (ch.is_default ? ' is-default' : '') + (ch.enabled ? '' : ' disabled');

  const top = document.createElement('div');
  top.className = 'ch-card-top';
  const titleWrap = document.createElement('div');
  titleWrap.className = 'ch-card-title';
  const strong = document.createElement('strong');
  strong.textContent = ch.label;
  const code = document.createElement('code');
  code.textContent = ch.id + (ch.managed ? '' : ' · 启动配置');
  titleWrap.append(strong, code);

  const pills = document.createElement('div');
  pills.className = 'pills';
  pills.append(pill(ch.kind === 'codex' ? 'GPT Codex' : 'OpenAI API Key', 'accent'));
  pills.append(pill(ch.api_mode === 'images' ? 'Images' : 'Responses'));
  if (ch.is_default) pills.append(pill('默认', 'ok'));
  if (ch.is_guest_default) pills.append(pill('访客默认', 'ok'));
  if (!ch.enabled) pills.append(pill('已停用', 'warn'));
  else if (!ch.configured) pills.append(pill('未就绪', 'err'));
  else pills.append(pill('就绪', 'ok'));
  top.append(titleWrap, pills);

  const meta = document.createElement('div');
  meta.className = 'ch-meta';
  const entries = [
    ['凭据来源', ch.source === 'profile' ? `ChatEnv: ${ch.profile || 'default'}` : (ch.has_key ? '页面内联密钥（已存 0600）' : '内联密钥缺失')],
    ['接口地址', ch.api_base || '未配置'],
    ['载体模型', ch.api_mode === 'responses' ? (ch.host_model || '默认') : '不适用（直连 Images）'],
    ['访客许可', ch.allow_guest ? '允许作为访客默认' : '仅管理员可用'],
  ];
  for (const [k, v] of entries) {
    const row = document.createElement('div');
    const lbl = document.createElement('span');
    lbl.textContent = k + '：';
    row.append(lbl, document.createTextNode(v));
    row.title = `${k}：${v}`;
    meta.append(row);
  }

  card.append(top, meta);
  if (ch.issue || ch.notes) {
    const note = document.createElement('div');
    note.className = 'ch-note';
    note.textContent = ch.issue ? `配置提示：${ch.issue}` : ch.notes;
    card.append(note);
  }

  const probeBox = document.createElement('div');
  probeBox.className = 'ch-probe';
  probeBox.hidden = true;
  card.append(probeBox);

  const actions = document.createElement('div');
  actions.className = 'ch-actions';

  const probeBtn = document.createElement('button');
  probeBtn.type = 'button'; probeBtn.className = 'mini-btn'; probeBtn.textContent = '测试连通';
  probeBtn.onclick = async () => {
    probeBtn.disabled = true;
    probeBox.hidden = false;
    probeBox.className = 'ch-probe';
    probeBox.textContent = '正在只读检测 GET /models（零计费）…';
    try {
      const r = await api('/api/admin/channels/' + encodeURIComponent(ch.id) + '/probe', {}, 'POST');
      probeBox.className = 'ch-probe ' + (r.reachable ? 'ok' : 'err');
      probeBox.textContent = `${r.message}${r.elapsed_ms ? ` · ${r.elapsed_ms} ms` : ''}`;
    } catch (err) {
      probeBox.className = 'ch-probe err';
      probeBox.textContent = err.message || '探针请求失败';
    } finally {
      probeBtn.disabled = false;
    }
  };
  actions.append(probeBtn);

  if (ch.managed && ch.enabled && ch.configured && !ch.is_default) {
    const defBtn = document.createElement('button');
    defBtn.type = 'button'; defBtn.className = 'mini-btn'; defBtn.textContent = '设为默认';
    defBtn.onclick = async () => {
      try {
        adminState = await api('/api/admin/channels/' + encodeURIComponent(ch.id) + '/select', {role:'default'}, 'POST');
        chMessage(`已将「${ch.label}」设为管理员默认渠道。`);
        renderAdminChannels();
        await syncCapabilitiesAfterAdminChange();
      } catch (err) { chMessage(err.message, true); }
    };
    actions.append(defBtn);
  }

  if (ch.managed && adminState?.allow_guest && ch.enabled && ch.configured && ch.allow_guest && !ch.is_guest_default) {
    const guestBtn = document.createElement('button');
    guestBtn.type = 'button'; guestBtn.className = 'mini-btn'; guestBtn.textContent = '设为访客默认';
    guestBtn.onclick = async () => {
      try {
        adminState = await api('/api/admin/channels/' + encodeURIComponent(ch.id) + '/select', {role:'guest'}, 'POST');
        chMessage(`已将「${ch.label}」设为访客默认文生图渠道。`);
        renderAdminChannels();
        await syncCapabilitiesAfterAdminChange();
      } catch (err) { chMessage(err.message, true); }
    };
    actions.append(guestBtn);
  }

  if (ch.managed) {
    const toggleBtn = document.createElement('button');
    toggleBtn.type = 'button'; toggleBtn.className = 'mini-btn';
    toggleBtn.textContent = ch.enabled ? '停用' : '启用';
    toggleBtn.onclick = async () => {
      try {
        adminState = await api('/api/admin/channels/' + encodeURIComponent(ch.id), {enabled: !ch.enabled}, 'PUT');
        chMessage(`已${ch.enabled ? '停用' : '启用'}「${ch.label}」。`);
        renderAdminChannels();
        await syncCapabilitiesAfterAdminChange();
      } catch (err) { chMessage(err.message, true); }
    };
    actions.append(toggleBtn);

    const editBtn = document.createElement('button');
    editBtn.type = 'button'; editBtn.className = 'mini-btn'; editBtn.textContent = '编辑';
    editBtn.onclick = () => openChannelEditor(ch);
    actions.append(editBtn);

    const delBtn = document.createElement('button');
    delBtn.type = 'button'; delBtn.className = 'mini-btn danger'; delBtn.textContent = '删除';
    delBtn.onclick = async () => {
      if (!confirm(`确认删除渠道「${ch.label}」？`)) return;
      try {
        adminState = await api('/api/admin/channels/' + encodeURIComponent(ch.id), undefined, 'DELETE');
        chMessage(`已删除渠道「${ch.label}」。`);
        renderAdminChannels();
        await syncCapabilitiesAfterAdminChange();
      } catch (err) { chMessage(err.message, true); }
    };
    actions.append(delBtn);
  }

  card.append(actions);
  return card;
}

function renderExtensionCard(ext) {
  const card = document.createElement('article');
  card.className = 'ch-card' + (ext.enabled ? '' : ' disabled');

  const top = document.createElement('div');
  top.className = 'ch-card-top';
  const titleWrap = document.createElement('div');
  titleWrap.className = 'ch-card-title';
  const strong = document.createElement('strong');
  strong.textContent = ext.label;
  const code = document.createElement('code');
  code.textContent = ext.models.join(' · ');
  titleWrap.append(strong, code);

  const pills = document.createElement('div');
  pills.className = 'pills';
  const srcMap = {inline:'页面密钥', env:'环境变量', local:'本地目录', none:'未配置密钥'};
  pills.append(pill(srcMap[ext.key_source] || ext.key_source));
  if (!ext.enabled) pills.append(pill('已停用', 'warn'));
  else if (ext.configured) pills.append(pill('就绪', 'ok'));
  else pills.append(pill('未配置', 'warn'));
  top.append(titleWrap, pills);

  const desc = document.createElement('div');
  desc.className = 'ch-note';
  desc.textContent = ext.notes || ext.description;

  const actions = document.createElement('div');
  actions.className = 'ch-actions';

  const toggleBtn = document.createElement('button');
  toggleBtn.type = 'button'; toggleBtn.className = 'mini-btn';
  toggleBtn.textContent = ext.enabled ? '停用' : '启用';
  toggleBtn.onclick = async () => {
    try {
      adminState = await api('/api/admin/extensions/' + encodeURIComponent(ext.id), {enabled: !ext.enabled}, 'PUT');
      chMessage(`已${ext.enabled ? '停用' : '启用'}「${ext.label}」。`);
      renderAdminChannels();
      await syncCapabilitiesAfterAdminChange();
    } catch (err) { chMessage(err.message, true); }
  };
  actions.append(toggleBtn);

  const keyBox = document.createElement('div');
  keyBox.className = 'ext-key-box';
  keyBox.hidden = true;

  if (ext.supports_key) {
    const keyToggle = document.createElement('button');
    keyToggle.type = 'button'; keyToggle.className = 'mini-btn'; keyToggle.textContent = '配置密钥';
    keyToggle.onclick = () => { keyBox.hidden = !keyBox.hidden; };
    actions.append(keyToggle);

    const input = document.createElement('input');
    input.type = 'password'; input.autocomplete = 'off'; input.placeholder = '输入新的 API Key（保存后不回显）';
    const saveKey = document.createElement('button');
    saveKey.type = 'button'; saveKey.className = 'mini-btn'; saveKey.textContent = '保存密钥';
    saveKey.onclick = async () => {
      if (!input.value.trim()) { chMessage('请输入要保存的 API Key。', true); return; }
      try {
        adminState = await api('/api/admin/extensions/' + encodeURIComponent(ext.id), {api_key: input.value.trim(), enabled: true}, 'PUT');
        input.value = '';
        chMessage(`已更新「${ext.label}」密钥并启用。`);
        renderAdminChannels();
        await syncCapabilitiesAfterAdminChange();
      } catch (err) { chMessage(err.message, true); }
    };
    keyBox.append(input, saveKey);

    if (ext.key_source === 'inline') {
      const clearKey = document.createElement('button');
      clearKey.type = 'button'; clearKey.className = 'mini-btn danger'; clearKey.textContent = '清除页面密钥';
      clearKey.onclick = async () => {
        try {
          adminState = await api('/api/admin/extensions/' + encodeURIComponent(ext.id), {clear_api_key: true}, 'PUT');
          chMessage(`已清除「${ext.label}」的页面密钥。`);
          renderAdminChannels();
          await syncCapabilitiesAfterAdminChange();
        } catch (err) { chMessage(err.message, true); }
      };
      keyBox.append(clearKey);
    }
  }

  card.append(top, desc, actions, keyBox);
  return card;
}

function renderAdminChannels() {
  if (!adminState) return;
  const list = adminState.openai_channels || [];
  const def = list.find(c => c.id === adminState.default_channel_id);
  const guest = list.find(c => c.id === adminState.guest_channel_id);
  const enabledCount = list.filter(c => c.enabled && c.configured).length;

  $('sumDefault').textContent = def ? def.label : '未设置';
  $('sumGuest').textContent = !adminState.allow_guest
    ? '全站关闭访客'
    : (guest ? guest.label : '未启用（访客暂不可生图）');
  $('clearGuestBtn').hidden = !(adminState.allow_guest && guest);
  $('sumCount').textContent = `${enabledCount} 可用 / 共 ${list.length} 个`;

  if (!list.length) {
    const p = document.createElement('p');
    p.className = 'ch-note';
    p.textContent = '尚未配置任何 GPT / OpenAI 渠道，点击右上角「新增渠道」开始添加。';
    $('openaiChannelList').replaceChildren(p);
  } else {
    $('openaiChannelList').replaceChildren(...list.map(renderOpenAICard));
  }
  $('extChannelList').replaceChildren(...(adminState.extension_channels || []).map(renderExtensionCard));
}

$('clearGuestBtn').onclick = async () => {
  try {
    adminState = await api('/api/admin/channels/guest-default', {channel_id: ''}, 'POST');
    chMessage('已清空访客默认文生图渠道。');
    renderAdminChannels();
    await syncCapabilitiesAfterAdminChange();
  } catch (err) { chMessage(err.message, true); }
};

async function loadAdminChannels() {
  chMessage();
  try {
    adminState = await api('/api/admin/channels');
    renderAdminChannels();
  } catch (err) {
    chMessage(err.message || '无法加载渠道配置。', true);
  }
}
$('refreshChannels').onclick = () => loadAdminChannels();

async function init() {
  [user,caps] = await Promise.all([api('/login/session'), api('/api/capabilities')]);
  $('account').textContent = user.authenticated ? (caps.admin ? '管理员' : '已登录') : '访客';
  $('member').hidden = !user.authenticated; $('login').hidden = !!user.authenticated;
  $('who').textContent = user.email || '';
  $('channelsNav').hidden = !caps.admin;
  for (const [key, name] of [['video','视频工作台'],['voice','语音工作台']]) {
    if (!caps.links?.[key]) continue;
    const link = document.createElement('a');
    link.href = caps.links[key]; link.textContent = name;
    link.append($('login').querySelector('svg').cloneNode(true)); $('links').append(link);
  }
  populateChannelSelect();
  mode(editing);
  loadHistory();
  const share = await api('/api/share/capabilities').catch(() => ({}));
  shareEnabled = !!share.configured;
  const image = new URL(location.href).searchParams.get('image');
  if (image && filenameOK.test(image)) show(await api('/api/images/' + image));
}
init().catch(warn);
