'use strict';
const $ = id => document.getElementById(id);
const narrow = matchMedia('(max-width:1080px)');
const filenameOK = /^\d{8}T\d{6}Z-(?:[0-9a-f]{10}|[0-9a-f]{32})\.png$/;
let user = {}, caps, active, editing = false, pending = false, reference = null, records = [];
let shareEnabled = false;
function message(text = '', error = false) {
  $('message').textContent = text;
  $('message').classList.toggle('error', error);
}
function warn(error) { message(error.message || '请求失败，请稍后重试。', true); }
function theme(mode) {
  document.documentElement.dataset.theme = mode;
  try { localStorage.setItem('chatimg.theme', mode); } catch {}
}
try { theme(localStorage.getItem('chatimg.theme') || (matchMedia('(prefers-color-scheme:dark)').matches ? 'dark' : 'light')); } catch {}
$('theme').onclick = () => theme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
document.querySelectorAll('.toggle').forEach(b => b.onclick = () => document.body.classList.toggle(narrow.matches ? 'open' : 'collapsed'));
const hideSide = () => document.body.classList.remove('open');
$('shade').onclick = hideSide;
document.addEventListener('keydown', e => { if (e.key === 'Escape') hideSide(); });
async function api(path, body) {
  const args = {credentials:'same-origin', cache:'no-store'};
  if (body) {
    args.method = 'POST';
    args.headers = {'Content-Type':'application/json'};
    if (user.csrf_token) args.headers['X-CSRF-Token'] = user.csrf_token;
    args.body = JSON.stringify(body);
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
function selected() { return caps.channels.find(x => x.id === $('model').value); }
function configure() {
  const spec = selected();
  if (!spec) { $('submit').disabled = true; return; }
  const previous = $('size').value;
  $('size').replaceChildren(...spec.sizes.map(dim => new Option(dim.includes(':') ? dim + ' · 2K' : dim.replace('x',' × '), dim)));
  if (spec.sizes.includes(previous)) $('size').value = previous;
  const extended = editing || !spec.id.startsWith('gpt-image-2-');
  const needLogin = !user.authenticated && (extended || !caps.allow_guest);
  $('signIn').hidden = !needLogin;
  let problem = '';
  if (!spec.configured) problem = '此模型尚未配置，请选择其他模型。';
  else if (needLogin) problem = '登录后可使用已授权的通道。';
  else if (extended && !caps.admin) problem = '改图与扩展通道仅向工作台管理员开放。';
  else if (extended && !caps.extended_limit) problem = '管理员已暂停改图与扩展通道。';
  $('submit').disabled = !!problem;
  let note = '本次生成 1 张图片，按所选通道计费。';
  if (spec.id === 'kling-image-4.0') note = '可灵国内图片 API · 单张 2K，按开发者平台图片额度计费。';
  if (spec.id.startsWith('local:')) note = '使用本地 GPU 生成 1 张图片。';
  if (!user.authenticated && caps.allow_guest) note += ' 访客结果凭链接访问，不进入作品库。';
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
  const list = caps.channels.filter(s => edit ? s.edit : !s.edit_only);
  $('model').replaceChildren(...list.map(s => new Option(s.label + (s.configured ? '' : ' · 未配置'), s.id)));
  $('model').value = list.find(s => s.id === current)?.id || list.find(s => s.configured)?.id || list[0]?.id || '';
  configure();
}
$('create').onclick = () => mode(false);
$('edit').onclick = () => mode(true);
$('model').onchange = configure;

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
function navigate(archive) {
  if (pending) return;
  hideSide();
  $('archive').hidden = !archive;
  $('work').hidden = archive;
  $(archive ? 'studio' : 'library').removeAttribute('aria-current');
  $(archive ? 'library' : 'studio').setAttribute('aria-current','page');
  $('title').textContent = archive ? '作品库' : '图片创作';
  document.querySelector('main').scrollTop = 0;
}
$('studio').onclick = () => navigate(false);
$('library').onclick = () => { navigate(true); loadHistory(); };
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
    $('meta').textContent = [item.width + ' × ' + item.height, (item.bytes / 1024).toFixed(0) + ' KB'].join(' · ');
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
  navigate(false); changeReference(null); setPrompt(''); show(null); mode(false); $('prompt').focus();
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
  sub.textContent = new Date(item.created_at * 1000).toLocaleString() + ' · ' + item.width + ' × ' + item.height;
  info.append(label, sub); b.append(img, info);
  b.onclick = () => {
    if (pending) return;
    navigate(false); changeReference(null); mode(false, item.model);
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
  } catch (e) { $('recent').textContent = $('grid').textContent = '无法读取历史，请重新登录。'; }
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
  const body = {prompt, model:$('model').value, size:$('size').value};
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
async function init() {
  [user,caps] = await Promise.all([api('/login/session'), api('/api/capabilities')]);
  $('account').textContent = user.authenticated ? '已登录' : '访客';
  $('member').hidden = !user.authenticated; $('login').hidden = !!user.authenticated;
  $('who').textContent = user.email || '';
  for (const [key, name] of [['video','视频工作台'],['voice','语音工作台']]) {
    if (!caps.links?.[key]) continue;
    const link = document.createElement('a');
    link.href = caps.links[key]; link.textContent = name;
    link.append($('login').querySelector('svg').cloneNode(true)); $('links').append(link);
  }
  mode(editing);
  loadHistory();
  const share = await api('/api/share/capabilities').catch(() => ({}));
  shareEnabled = !!share.configured;
  const image = new URL(location.href).searchParams.get('image');
  if (image && filenameOK.test(image)) show(await api('/api/images/' + image));
}
init().catch(warn);
