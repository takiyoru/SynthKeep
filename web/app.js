/* SynthKeep 前端逻辑 · 原生 JS，无框架依赖 */
const $ = (id) => document.getElementById(id);
let API = null;                 // pywebview 注入的后端接口
let games = [];
let groups = [];                // 分组列表 [{id,name,count,editable}]
let activeGroup = '__all__';    // 当前筛选分组：__all__ 表示全部
let running = {};               // gid -> {pid, seconds}
let sortKey = 'name';
let sortAsc = true;
let viewMode = 'grid';
let searchTerm = '';
// v4.8.4：游戏库分组面板是否收起（点「游戏库」按钮切换，跨启动记忆）
// v4.8.9：默认改为收起——只有用户显式展开过（存了 '0'）才展开，
// 首次运行或没存过一律收起，避免一开软件侧边栏就铺满一长串分组。
let libGroupCollapsed = true;
try { libGroupCollapsed = localStorage.getItem('sk_lib_collapsed') !== '0'; } catch (_) {}
let pendingCover = '';          // 添加弹窗选中的封面（本地路径）
let editCover = '';             // 编辑弹窗选中的封面
let confirmAction = null;
let groupAction = null;         // 分组弹窗回调
let ctxTargetGid = '__all__';   // v3.0 右键菜单作用的分组
// v4.3：虚拟父级目录「未知游戏」——与「全部游戏」同级，不是一个真实分组
const UNKNOWN_GROUP = '__unknown__';
/* 资料是否齐全（v4.6.4 与后端 _is_meta_complete 同一口径）：
   中文名 + 原名 + 开发商 + Bangumi 评分 + 封面 五项齐备即算完整。
   不再要求必须有简介——冷门作品常常真没有简介，不该因此被丢进「未知游戏」。 */
function isMetaComplete(g) {
  const has = v => !!(v && String(v).trim());
  return has(g.name) && has(g.name_orig) && has(g.developer)
    && g.bgm_rating !== null && g.bgm_rating !== undefined
    && has(g.cover);
}
function isMetaMissing(g) { return !isMetaComplete(g); }
function unknownGames() { return games.filter(isMetaMissing); }
let settings = {};              // 全局设置（LE 路径等）
let actualCols = 6;             // v2.8：layoutGrid 按窗口宽度实时算出的列数
let actualRows = 3;             // v2.8：分页/左右滚动按窗口高度实时算出的行数
let pageMode = 'vertical';      // v2.5 翻页模式：vertical / horizontal / paged
let coverShape = 'portrait';    // v2.5 封面比例：portrait / landscape / square
let curPage = 1;                // v2.5 分页展示当前页码
// v2.9 分组文件夹 / 游戏详情
let groupEditGid = null;        // 正在编辑的分组 id
let pendingGroupCover = '';     // 新选择的文件夹封面（本地路径）
let clearGroupCoverFlag = false;// 是否清除自定义封面
let detailGid = null;           // 当前详情弹窗的游戏 id
let detailChildId = null;       // 从详情弹窗右侧打开的子弹窗 id
// v1.9 批量选择与自动化管理
let selectMode = false;
let selected = new Set();
let bulkTagMode = 'add';        // v3.1 标签管理模式：add / remove / replace
let appConfirmResolve = null;   // v3.1 应用内确认弹窗的 Promise 回调
let autoMode = 'meta';    // v3.16 资料补全是强制第一步，默认选中
// v4.1：本机是否跑过「添加游戏资料」。持久化到 localStorage，重启后不再因为
// 几款查不到资料的冷门作品被要求重跑整个第一步。
let metaStepDone = (function () {
  try { return localStorage.getItem('sk_meta_done') === '1'; } catch (_) { return false; }
})();
function markMetaStepDone() {
  metaStepDone = true;
  try { localStorage.setItem('sk_meta_done', '1'); } catch (_) {}
}
let autoProposals = null;
let delTargets = [];
// v3.15 分组折叠 + 资料同步
let collapsedGroups = new Set();  // 收起的分组 id（含 '__all__' 表示收起整个分组树）
let syncing = false;              // 同步进行中，防止重复点击

/* ==================== v2.6 视口自适应规则（统一入口） ====================
   窗口只限制最小尺寸 640×360（main.py），不限制最大。
   前端所有布局计算以下限为准，窗口再大也靠「卡片舒适区 + 自动增列」自然适配。
   分档与所有数值集中在此，CSS 只消费这里写出的 CSS 变量（--sidebar-w 等），
   不再在 CSS/JS 各处散落 magic number。 */
const VIEW_RANGE = {
  MIN_W: 640,
  MIN_H: 360,
  GAP: 18,                       // 与 CSS .game-grid 的 gap 一致
  // 侧栏宽度分档（按视口宽）。compact 用图标模式，narrow 收窄，normal 完整。
  SIDEBAR: { compact: 64, narrow: 214, normal: 272 },
  TIER: { compact: 880, narrow: 1280 },  // <880 紧凑；<1280 收窄；>=1280 正常
  // v2.8：卡片不再由用户指定每行数量。列数/行数完全由窗口尺寸实时计算，
  // 卡片宽度始终填满可用宽度，并保持在舒适区内（窗口越宽自动增列）。
  // v4.1：MAX 从 260 提到 320——此前卡片被死锁在 140~260，窗口从 1080p 拉到 4K
  // 只增列不放大（实测 178→187px），横版封面尤其显得永远那么小。
  // v4.3.3：DIV 抽出为常量。卡宽 = clamp(mainW/DIV, TARGET, MAX)，三种展示模式共用。
  CARD: { MIN: 140, MAX: 320, TARGET: 190, DIV: 9 },
  // 分页只保留「每页行数上限」和「相对滚动模式的卡宽系数」。
  // v4.3.3：删掉独立的 MIN/MAX/TARGET 窄曲线（mainW/14、上限 200）——它让分页卡宽
  // 比滚动模式小 40%，切换模式时卡片尺寸跳变，观感割裂。现在只按 SCALE 微缩 10%，
  // 既保住分页的密度，又和上下/左右滚动的卡片几乎同尺寸。
  PAGED: { SCALE: 0.9, MAX_ROWS: 12 },
  // v4.3.4 形状补偿：让横版/正方卡片的视觉面积达到竖版的 AREA_MIN，
  // 避免横版因 16:9 太扁而显得只有竖版一半大。MAX_SCALE 防止极端放大。
  SHAPE: { AREA_MIN: 0.88, MAX_SCALE: 1.65 },
  HINFO: 48,                     // 卡片底部名字条高度（v2.9 卡片只留封面+名字）
  MAX_COLS: 30,
  MAX_ROWS: 12,
  LIST_PER_PAGE: 20,             // 列表视图分页固定每页 20 个
};

// 只做最小尺寸保护，不设上限：窗口再大，卡片宽度仍受 CARD.MAX 约束、自动增列
function clampViewW() { return Math.max(VIEW_RANGE.MIN_W, window.innerWidth); }
function clampViewH() { return Math.max(VIEW_RANGE.MIN_H, window.innerHeight); }
// 视口宽 → 档位：compact(<880) / narrow(<1280) / normal(>=1280)
function viewTier(vw) { return vw < VIEW_RANGE.TIER.compact ? 'compact' : vw < VIEW_RANGE.TIER.narrow ? 'narrow' : 'normal'; }
let allTags = [];               // v1.3 全局标签库 [{id,name,color,count}]
let activeTag = '__all__';      // v1.3 当前标签筛选：__all__ 表示不过滤
// v3.11：游玩状态（来自 Bangumi 账户导入），与分组/标签快捷筛选互斥
const PLAY_STATUS = [
  { key: 'want',    label: '想玩',  color: '#5b8def' },
  { key: 'doing',   label: '在玩',  color: '#2fbf71' },
  { key: 'done',    label: '玩过',  color: '#8b5cf6' },
  { key: 'onhold',  label: '搁置',  color: '#f0a23c' },
  { key: 'dropped', label: '抛弃',  color: '#e8505b' },
];
let activeStatus = '__all__';   // 右侧状态统计的快捷筛选
function statusInfo(key) { return PLAY_STATUS.find(s => s.key === key) || null; }
// v1.9.9：筛选弹窗的独立状态（分组 + 标签 + 状态 AND），与左侧互斥的快捷筛选分开存放
const adv = { active: false, group: '__all__', tag: '__all__', status: '__all__' };
let playStats = null;           // v1.3 时段统计
let systemPrefersDark = true;   // v1.3 系统色调偏好
// v2.0 运行模式
let offlineMode = false;        // 离线模式：前端同步禁用联网按钮
let bigscreen = false;          // 大屏模式是否激活
let bsGames = [];               // 当前分组下的全部游戏
let bsFocus = 0;                // 大屏焦点下标（相对 bsGames）
let bsFocusEl = null;           // 当前高亮卡片节点，移动焦点只改旧/新两个元素
let bsCols = 4;                 // 当前网格列数（由 bsMeasure 按视口算）
let bsGroup = '__all__';        // 大屏分组筛选（__all__ = 全部分组）
let bsLayoutKey = '';           // 布局签名，视口尺寸变化时才重算卡片大小
let bsPadConnected = false;     // 是否有手柄连接
let bsPadPrev = {};             // 手柄上一帧按键状态（边沿检测）
let bsPadRaf = 0;               // 手柄轮询 rAF 句柄
let bsLastNav = 0;              // 导航节流时间戳
let bsPadEventBound = false;    // v2.0.6：gamepadconnected 事件是否已绑定
let bsPadHintShown = false;     // v2.0.6：是否已显示过"按键激活"引导
let bsNativePad = false;        // v2.0.6：是否由后端 SDL2 手柄服务接管（true 时不再跑浏览器轮询）
let activePadKind = 'xbox';     // v2.0.10：最近使用的手柄类型（xbox / playstation），决定键位提示
let bsMenuIdx = 0;              // v2.0.10：菜单当前高亮项（0=退出大屏，1=退出程序）

/* v2.0.12：PS 的功能符号用 CSS 矢量绘制（字符 □ ≡ ✕ ○ 字形偏小且随字体飘），
   尺寸用 em 跟随字号，保证在色块里撑开且居中。 */
const PAD_SYM = {
  '□': '<span class="pad-sym ps-box"></span>',
  '○': '<span class="pad-sym ps-circle"></span>',
  '✕': '<span class="pad-sym ps-cross"></span>',
  '≡': '<span class="pad-sym ps-bars"><i></i><i></i><i></i></span>',
};
function padKeyHTML(label) {
  return PAD_SYM[label] || label;
}

/* v2.0.10：两套手柄的按键名。PS 手柄没有 A/B/LB/RB，用 ✕/○/L1/R1 表示。 */
const PAD_LABELS = {
  // Xbox：□→X、✕→A、≡→Start
  xbox: {
    launch: 'X', menu: 'Start', back: 'B', groupL: 'LB', groupR: 'RB',
    exitBig: 'A', quitApp: 'A', confirm: 'A',
  },
  // PS：启动=□、退出/确认=✕、菜单=≡（Options 三横杠）、返回=○
  playstation: {
    launch: '□', menu: '≡', back: '○', groupL: 'L1', groupR: 'R1',
    exitBig: '✕', quitApp: '✕', confirm: '✕',
  },
};

const PRESETS = [
  {name:'樱粉',   accent:'#d6336c', accent2:'#f06595', bg:'#14161c'},
  {name:'深海蓝', accent:'#3b82f6', accent2:'#60a5fa', bg:'#0f1620'},
  {name:'翠绿',   accent:'#10b981', accent2:'#34d399', bg:'#0f1a17'},
  {name:'电光紫', accent:'#7d55e6', accent2:'#5666f7', bg:'#12101e'},
  {name:'琥珀橙', accent:'#f59e0b', accent2:'#fbbf24', bg:'#1a1710'},
  {name:'暗金',    accent:'#b07c28', accent2:'#deae4e', bg:'#17140d'},
  // v4.6.1 新增四色，凑成十种
  {name:'青碧',   accent:'#06b6d4', accent2:'#22d3ee', bg:'#0d1719'},
  {name:'绯红',   accent:'#ef4444', accent2:'#f87171', bg:'#1a1112'},
  {name:'电光蓝', accent:'#5666f7', accent2:'#818cf8', bg:'#101226'},
  {name:'青柠',   accent:'#84cc16', accent2:'#a3e635', bg:'#161a0d'},
];

/* ---------- 初始化 ---------- */
// 兜底：任何未捕获的 API 异常都弹出提示，避免"点了没反应"的静默失败
window.addEventListener('unhandledrejection', e => {
  const msg = (e.reason && e.reason.message) || e.reason || '未知错误';
  console.error('操作失败:', e.reason);
  try { toast('操作失败：' + msg, 'err'); } catch (_) {}
});

// 监听系统色调偏好（供"跟随系统"模式使用）
if (window.matchMedia) {
  const mq = window.matchMedia('(prefers-color-scheme: dark)');
  systemPrefersDark = mq.matches;
  const onSchemeChange = e => { systemPrefersDark = e.matches; if (currentColorMode === 'system') applyColorMode(); };
  if (mq.addEventListener) mq.addEventListener('change', onSchemeChange);
  else if (mq.addListener) mq.addListener(onSchemeChange);
}

window.addEventListener('pywebviewready', async () => {
  API = window.pywebview.api;
  // v4.5：数据加载逐项容错。此前一串裸 await，任一环节抛错（主题/库文件损坏、
  // 权限异常）就中断整个回调，bindEvents/定时器永不执行 → 全部按钮失灵。
  const safe = async (label, fn) => { try { await fn(); } catch (e) { console.warn('启动步骤失败:', label, e); } };
  await safe('主题', applyThemeFromBackend);
  try { loadCollapsedGroups(); } catch (e) { console.warn('启动步骤失败: 折叠状态', e); }
  await safe('游戏列表', refreshGames);
  await safe('分组/标签/统计', () => Promise.all([refreshGroups(), refreshTags(), loadPlayStats()]));
  await safe('设置', loadSettings);
  await safe('LE 配置', loadLE);
  // 以下为「必须执行」的交互初始化，独立 try，确保即便数据加载有异常也不影响可用性
  try { bindEvents(); } catch (e) { console.warn('bindEvents 失败', e); }
  try { bindSaveBackupEvents(); } catch (e) { console.warn('备份事件绑定失败', e); }  // v1.4.0
  try {
    // v1.9.8：启动时也走一次 switchView，让顶栏标题与点击导航后的状态完全一致
      const libBtn = document.querySelector('.nav-item[data-view="library"]');
      if (libBtn) switchView('library', libBtn);
    // v4.6：不再强制展开分组面板——由 renderGroups 按有无内容决定，空库时不显示空条
  } catch (e) { console.warn('初始视图失败', e); }
  setInterval(tickRunning, 1000);      // 实时计时刷新
  setInterval(softRefresh, 8000);      // 低频同步，检测进程结束
  setInterval(pollEvents, 150);        // v4.5：事件兜底轮询（跨线程 evaluate_js 失败时）
  // v4.7.9：关于页「内核」= WebView2 运行时版本（支持格式已移至背景音乐面板）
  (async () => {
    try {
      const info = await API.get_about_info();
      if (info && info.ok && $('aboutWv'))
        $('aboutWv').textContent = info.webview2 ? ('WebView2 ' + info.webview2) : '未检测到';
    } catch (_) {}
  })();
});

// 供后端回调：核心分发（不带去重，由 __gvHook / pollEvents 调用）
function _dispatchHook(name, args) {
  if (name === 'session_ended' || name === 'games_changed') {
    refreshGames().then(() => {
      // v4.8.9：游戏关闭后，若当前正开着该游戏的详情弹窗，同步刷新按钮状态
      // （此前只刷列表不刷详情，「结束记录」按钮一直亮着，看起来像还得手动点）
      if (name === 'session_ended' && detailGid === args[0] && detailIsOpen()) {
        openDetail(args[0]);
      }
    });
    refreshGroups(); loadPlayStats();
    if (name === 'session_ended') {
      const secs = args[1];
      toast(`游戏已关闭，本次游玩 ${fmtDur(secs)}`, 'ok');
    }
  }
  // v1.7 一键导入进度回调
  if (name === 'scan_progress') setScanProgress(args[0], args[1]);
  // v1.9 自动化管理进度回调
  if (name === 'auto_progress') setAutoProgress(args[0], args[1]);
  // v3.15 单游戏 / 批量同步进度回调
  if (name === 'sync_progress') setSyncProgress(args[0], args[1], args[2]);
  // v2.0.6 后端手柄事件（SDL2 读取，替代/兜底浏览器 Gamepad API）
  if (name === 'pad_event') onPadEvent(args[0]);
}

// v4.5：事件序号去重——即时推送和轮询兜底可能送到同一事件，只处理序号更大的
let _gvLastSeq = 0;
function _hookOnce(name, args, seq) {
  if (seq == null) { _dispatchHook(name, args); return; }   // 旧后端无序号，直接处理
  if (seq <= _gvLastSeq) return;
  _gvLastSeq = seq;
  _dispatchHook(name, args);
}

// 供后端即时回调（第三参数是 seq）
window.__gvHook = (name, args, seq) => _hookOnce(name, args, seq);

// v4.5：轮询兜底。跨线程 evaluate_js 失败时事件仍在后端队列里，这里拉回来补发。
async function pollEvents() {
  if (!API || !API.pull_events) return;
  try {
    const items = await API.pull_events();
    if (Array.isArray(items)) for (const it of items) _hookOnce(it[1], it[2], it[0]);
  } catch (e) { /* 拉取失败忽略，下轮重试 */ }
}

/* ---------- 数据 ---------- */
async function refreshGames(opts) {
  if (!API) return;
  const silent = !!(opts && opts.silent);
  const prevKeys = Object.keys(running).sort().join(',');
  const prevCount = games.length;
  games = await API.list_games();
  const newRunning = await API.get_running();
  // v1.4.0：后端回 start 时间戳，前端用 now-start 单点计算，
  // 不再叠加 _at 偏移（旧逻辑把刷新间隔重复计时，导致运行时长虚高、与结算对不上）
  running = newRunning;
  $('navCount').textContent = games.length;
  // v4.3.8：游戏数量变化时同步分组列表（全部游戏/未知游戏的计数与显隐都依赖 games）。
  // render() 不调 renderGroups，没有这一步，任何「只刷游戏不刷分组」的路径都会让
  // 侧栏停在旧状态——启动竞态导致的空白侧栏正是这么来的。
  if (games.length !== prevCount) renderGroups();
  renderStatusFilter();   // v3.11：状态计数取自 games，数据变了就同步
  // v1.5：静默轮询（每 8 秒）只在「运行状态或游戏数量真的变了」时重绘，
  // 否则整表重建会导致封面重新加载、卡片一直闪。
  if (!silent) { render(); return; }
  if (Object.keys(running).sort().join(',') !== prevKeys || games.length !== prevCount) render();
}

async function softRefresh() {
  if (!API || document.hidden) return;
  await refreshGames({ silent: true });   // 静默同步：无变化不重绘，避免卡片闪烁
}

async function refreshGroups() {
  if (!API) return;
  groups = await API.list_groups();
  // v2.9：默认分组现在也是可进入的文件夹，不再强制回退
  if (activeGroup !== '__all__') {
    const cur = groups.find(g => g.id === activeGroup);
    if (!cur) activeGroup = '__all__';
  }
  renderGroups();
}

/* ---------- v1.3 标签 / 统计 数据 ---------- */
async function refreshTags() {
  if (!API) return;
  allTags = await API.list_tags();
  if (activeTag !== '__all__' && !allTags.some(t => t.id === activeTag)) activeTag = '__all__';
  renderTagFilter();
}

async function loadPlayStats() {
  if (!API) return;
  playStats = await API.get_play_stats();
  updateStats();
}

/* ---------- 分组渲染（v1.4：分组作为游戏库子面板，隐藏「未分组」默认分组） ---------- */
function groupChildren(parentId) {
  const pid = parentId === '__all__' ? '' : (parentId || '');
  return groups.filter(g => (g.parent_id || '') === pid);
}
function groupById(gid) { return groups.find(g => g.id === gid); }
function groupDepth(gid) {
  let d = 0, cur = groupById(gid), guard = 0;
  while (cur && cur.parent_id && guard++ < 20) { d++; cur = groupById(cur.parent_id); }
  return d;
}
function groupTotal(gid) {
  const g = groupById(gid);
  if (g && typeof g.total === 'number') return g.total;
  const kids = groupChildren(gid);
  return (g ? (g.count || 0) : 0) + kids.reduce((n, k) => n + groupTotal(k.id), 0);
}
/* v3.0：某分组及其全部子孙的 id 集合（标签分组按父组范围筛选用） */
function groupScopeIds(gid) {
  const out = new Set();
  if (!gid) return out;
  const stack = [gid];
  while (stack.length) {
    const cur = stack.pop();
    if (out.has(cur)) continue;
    out.add(cur);
    groupChildren(cur).forEach(c => stack.push(c.id));
  }
  return out;
}

/* v3.15：分组折叠状态持久化 */
function loadCollapsedGroups() {
  try {
    const raw = localStorage.getItem('sk_collapsed_groups');
    collapsedGroups = new Set(raw ? JSON.parse(raw) : []);
  } catch (_) { collapsedGroups = new Set(); }
}
function saveCollapsedGroups() {
  try { localStorage.setItem('sk_collapsed_groups', JSON.stringify([...collapsedGroups])); } catch (_) {}
}

function renderGroups() {
  const allCount = games.length;
  // v3.15：折叠箭头。foldBtn(gid, hasKids, collapsed) 生成可点击的展开/收起三角。
  const foldBtn = (key, hasKids) => {
    if (!hasKids) return '<span class="g-fold-spacer"></span>';
    const closed = collapsedGroups.has(key);
    return `<span class="g-fold${closed ? ' collapsed' : ''}" data-fold="${key}" title="${closed ? '展开' : '收起'}"><svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M6 9l6 6 6-6"/></svg></span>`;
  };
  const rootKids = groupChildren('__all__');
  const unknownCount = unknownGames().length;
  // v4.3：与「全部游戏」同级的虚拟父节点「未知游戏」。
  // v4.3.7：两个父节点各自按数量独立显隐——数量归零就消失，不再要求整个库为空：
  //   · 未知游戏：资料齐全后该目录清零 → 节点自动消失
  //   · 全部游戏：库里没有游戏时消失（此时未知必然也是 0，两个一起不见）
  const items = [];
  if (allCount > 0) {
    items.push(
    `<div class="group-item root-item ${(!adv.active && activeTag === '__all__' && activeStatus === '__all__' && activeGroup === '__all__') ? 'active' : ''}" data-gid="__all__" style="padding-left:4px">
       ${foldBtn('__all__', rootKids.length > 0)}
       <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>
       <span class="g-name">全部游戏</span><span class="g-count">${allCount}</span>
     </div>`);
  }
  if (unknownCount > 0) {
    items.push(
    `<div class="group-item root-item unknown-item ${(!adv.active && activeTag === '__all__' && activeStatus === '__all__' && activeGroup === UNKNOWN_GROUP) ? 'active' : ''}" data-gid="${UNKNOWN_GROUP}" style="padding-left:4px">
       <span class="g-fold-spacer"></span>
       <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M9.4 9.2a2.7 2.7 0 1 1 4.2 2.3c-.9.6-1.6 1.2-1.6 2.4"/><circle cx="12" cy="17.2" r=".9" fill="currentColor" stroke="none"/></svg>
       <span class="g-name">未知游戏</span><span class="g-count">${unknownCount}</span>
     </div>`);
  }
  // v4.6：分组列表为空时把整个面板隐藏，不再留一条空的粉色装饰条
  const finishGroups = () => {
    const html = items.join('');
    $('groupList').innerHTML = html;
    // v4.8.4：重绘后仍尊重「已收起」状态与当前视图（此前无条件 block，会把收起顶回来）
    applyGroupSectionVisibility();
  };
  // 「全部游戏」收起时，整个分组树都不渲染
  if (collapsedGroups.has('__all__')) {
    finishGroups();
    return;
  }
  // v2.10：按 parent_id 递归渲染；v3.0 支持三级标签分组（一个游戏可属多个）
  const walk = (parentId, depth) => {
    if (depth > 2) return;
    const kids = groupChildren(parentId).sort((a, b) => a.name.localeCompare(b.name, 'zh'));
    for (const g of kids) {
      const isTag = !!g.is_tag;
      const hasKids = depth < 2 && groupChildren(g.id).length > 0;
      const closed = collapsedGroups.has(g.id);
      const tools = `<span class="g-tools"><span class="g-tool" data-gact="rename" data-gid="${g.id}" title="重命名">✎</span><span class="g-tool" data-gact="del" data-gid="${g.id}" title="删除">×</span></span>`;
      const cnt = groupTotal(g.id);
      const cls = ['group-item'];
      if (depth === 1) cls.push('sub');
      if (depth >= 2) cls.push('sub2');
      if (isTag) cls.push('tag-group');
      if (!adv.active && activeTag === '__all__' && activeStatus === '__all__' && activeGroup === g.id) cls.push('active');
      const icon = isTag
        ? `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2"><path d="M20.6 13.4 12 22l-9-9V3h10z"/><circle cx="7" cy="8" r="1.5"/></svg>`
        : `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>`;
      items.push(`<div class="${cls.join(' ')}" data-gid="${g.id}" style="padding-left:${4 + depth * 15}px">
        ${foldBtn(g.id, hasKids)}${icon}
        <span class="g-name" title="${esc(g.name)}">${esc(g.name)}</span><span class="g-count">${cnt}</span>${tools}
      </div>`);
      if (hasKids && !closed) walk(g.id, depth + 1);
    }
  };
  walk('', 0);
  finishGroups();
}

function groupOptions(selectedId) {
  const rows = ['<option value="">无</option>'];
  const walk = (parentId, depth) => {
    if (depth > 20) return;
    groupChildren(parentId).sort((a, b) => a.name.localeCompare(b.name, 'zh')).forEach(g => {
      // v3.0：标签分组由标签自动生成，不能作为游戏归属目标
      const dis = g.is_tag ? ' disabled' : '';
      const mark = g.is_tag ? '（标签组）' : '';
      rows.push(`<option value="${g.id}"${dis} ${g.id === selectedId ? 'selected' : ''}>${'　'.repeat(depth)}${depth ? '└ ' : ''}${esc(g.name)}${mark}</option>`);
      walk(g.id, depth + 1);
    });
  };
  walk('', 0);
  return rows.join('');
}

/* ---------- 渲染 ---------- */
/* 按当前排序设置排序（文件夹视图里的散落游戏也复用） */
function sortGameList(list) {
  list.sort((a, b) => {
    let r = 0;
    switch (sortKey) {
      case 'name': {
        const an = a.name_orig || a.name || '', bn = b.name_orig || b.name || '';
        r = an.localeCompare(bn, 'zh'); break;
      }
      case 'size': r = (a.size_bytes||0) - (b.size_bytes||0); break;
      case 'time': r = (a.total_seconds||0) - (b.total_seconds||0); break;
      case 'last': r = (a.last_played||0) - (b.last_played||0); break;
      // v5.0.0：评分拆成两个口径——
      // 社区评分按 Bangumi 条目评分（bgm_rating），我的评分按个人打分（rating）。
      // 未评分的统一按 -1 处理，排在最后（与原来「评价」的手感一致）。
      case 'bgm_rating':
        r = (b.bgm_rating === null || b.bgm_rating === undefined || b.bgm_rating === '' ? -1 : Number(b.bgm_rating)) -
            (a.bgm_rating === null || a.bgm_rating === undefined || a.bgm_rating === '' ? -1 : Number(a.bgm_rating));
        break;
      case 'rating':
        r = (b.rating === null || b.rating === undefined ? -1 : b.rating) -
            (a.rating === null || a.rating === undefined ? -1 : a.rating);
        break;
    }
    return sortAsc ? r : -r;
  });
  return list;
}

function visibleGames() {
  // v4.3 虚拟目录「未知游戏」：只显示资料不全的游戏。资料补齐后会自动从这里消失
  // （等价于「移入全部游戏」），无需真的改动 group_id。
  if (activeGroup === UNKNOWN_GROUP) {
    return sortGameList(games.filter(g => {
      const matchSearch = !searchTerm || (g.name || '').toLowerCase().includes(searchTerm.toLowerCase());
      if (!matchSearch || !isMetaMissing(g)) return false;
      if (adv.active) {
        const matchTag = adv.tag === '__all__' || (g.tags || []).includes(adv.tag);
        const matchStatus = adv.status === '__all__' || (g.play_status || '') === adv.status;
        return matchTag && matchStatus;
      }
      return true;
    }));
  }
  let list = games.filter(g => {
    const matchSearch = !searchTerm || g.name.toLowerCase().includes(searchTerm.toLowerCase());
    if (adv.active) {
      // v3.11：筛选弹窗=分组 + 标签 + 游玩状态，三者 AND，搜索词同时生效
      const matchGroup = adv.group === '__all__' || g.group_id === adv.group;
      const matchTag = adv.tag === '__all__' || (g.tags || []).includes(adv.tag);
      const matchStatus = adv.status === '__all__' || (g.play_status || '') === adv.status;
      return matchSearch && matchGroup && matchTag && matchStatus;
    }
    // v1.9.9 左侧快捷筛选：分组 / 标签 / 状态互斥，只按被选中的那一方过滤
    if (activeStatus !== '__all__') return matchSearch && (g.play_status || '') === activeStatus;
    if (activeTag !== '__all__') return matchSearch && (g.tags || []).includes(activeTag);
    if (activeGroup !== '__all__') {
      const ag = groupById(activeGroup);
      // v3.0 三级标签分组：父组子树内 + 带该标签
      if (ag && ag.is_tag) {
        const scope = groupScopeIds(ag.parent_id);
        return matchSearch && scope.has(g.group_id || '') && (g.tags || []).includes(ag.tag_id);
      }
      return matchSearch && g.group_id === activeGroup;
    }
    return matchSearch;
  });
  return sortGameList(list);
}

/* ---------- v1.3 标签筛选条渲染 ---------- */
function tagColor(name) {
  // 依据标签名生成稳定色（后端已给 color 时以后端为准）
  const t = allTags.find(x => x.name === name);
  if (t && t.color) return t.color;
  let h = 0; for (const c of name) h = c.charCodeAt(0) + ((h << 5) - h);
  return `hsl(${Math.abs(h) % 360} 65% 55%)`;
}
function renderTagFilter() {
  const box = $('tagSideList');
  if (!box) return;
  // 参考：右侧竖排标签 + 数量（按数量降序）
  const totalGames = games.length;
  const rows = [`<div class="tag-side-row ${(!adv.active && activeGroup==='__all__' && activeTag==='__all__' && activeStatus==='__all__')?'active':''}" data-tag="__all__">
      <span class="ts-name">全部游戏</span><span class="ts-count">${totalGames}</span>
    </div>`];
  const sorted = [...allTags].sort((a, b) => (b.count||0) - (a.count||0) || a.name.localeCompare(b.name,'zh'));
  sorted.forEach(t => {
    rows.push(`<div class="tag-side-row ${(!adv.active && activeGroup==='__all__' && activeTag===t.id && activeStatus==='__all__')?'active':''}" data-tag="${t.id}">
      <span class="ts-dot" style="background:${esc(t.color||tagColor(t.name))}"></span>
      <span class="ts-name" title="${esc(t.name)}">${esc(t.name)}</span>
      <span class="ts-count">${t.count||0}</span>
    </div>`);
  });
  if (!allTags.length) {
    rows.push('<div class="tag-side-empty">还没有标签<br>在「编辑游戏」中可新建</div>');
  }
  box.innerHTML = rows.join('');
  box.querySelectorAll('[data-tag]').forEach(el => {
    el.onclick = () => setQuickTag(el.dataset.tag);
  });
}

/* v3.11：右侧状态统计（想玩 / 在玩 / 玩过 / 搁置 / 抛弃） */
function renderStatusFilter() {
  const box = $('statusSideList');
  if (!box) return;
  const counts = {};
  games.forEach(g => { const s = g.play_status || ''; if (s) counts[s] = (counts[s]||0) + 1; });
  const rows = PLAY_STATUS.map(s => `
    <div class="tag-side-row ${(!adv.active && activeStatus===s.key)?'active':''}" data-status="${s.key}">
      <span class="ts-dot" style="background:${s.color}"></span>
      <span class="ts-name">${s.label}</span>
      <span class="ts-count">${counts[s.key]||0}</span>
    </div>`);
  if (!Object.keys(counts).length) {
    rows.push('<div class="tag-side-empty">还没有状态数据<br>在「自动化管理 → 导入账户数据」导入</div>');
  }
  box.innerHTML = rows.join('');
  box.querySelectorAll('[data-status]').forEach(el => {
    el.onclick = () => setQuickStatus(el.dataset.status);
  });
}

/* ---------- v1.9.9 筛选：左侧快捷筛选互斥 + 弹窗组合筛选 ---------- */
function clearAdvFilter() {
  if (!adv.active) return false;
  adv.active = false; adv.group = '__all__'; adv.tag = '__all__'; adv.status = '__all__';
  return true;
}
function syncFilterUi() {
  renderGroups();
  renderTagFilter();
  renderStatusFilter();
  const label = $('filterBtnLabel');
  if (label) label.textContent = adv.active ? '筛选中' : '筛选';
  const btn = $('filterBtn');
  if (btn) btn.classList.toggle('active', adv.active);
}
function setQuickGroup(gid) {
  clearAdvFilter();
  activeGroup = gid; activeTag = '__all__'; activeStatus = '__all__';
  syncFilterUi();
  render();
}
function setQuickTag(tid) {
  clearAdvFilter();
  activeTag = tid; activeGroup = '__all__'; activeStatus = '__all__';
  syncFilterUi();
  render();
}
function setQuickStatus(status) {
  clearAdvFilter();
  activeStatus = (status === activeStatus) ? '__all__' : status;
  activeGroup = '__all__'; activeTag = '__all__';
  syncFilterUi();
  render();
}
function openFilterModal() {
  $('filterSearchInput').value = searchTerm;
  $('filterGroupSelect').innerHTML = '<option value="__all__">全部分组</option>' + groupOptions('');
  const sorted = [...allTags].sort((a,b)=>(b.count||0)-(a.count||0)||a.name.localeCompare(b.name,'zh'));
  $('filterTagSelect').innerHTML = '<option value="__all__">全部标签</option>' + sorted.map(t=>`<option value="${t.id}">${esc(t.name)}（${t.count||0}）</option>`).join('');
  if ($('filterStatusSelect')) {
    $('filterStatusSelect').innerHTML = '<option value="__all__">全部状态</option>' +
      PLAY_STATUS.map(s => `<option value="${s.key}">${s.label}</option>`).join('');
    $('filterStatusSelect').value = adv.active ? adv.status : '__all__';
  }
  $('filterGroupSelect').value = adv.active ? adv.group : '__all__';
  $('filterTagSelect').value = adv.active ? adv.tag : '__all__';
  show('filterModal');
}
function applyFilter() {
  searchTerm = ($('filterSearchInput').value || '').trim();
  adv.group = $('filterGroupSelect').value;
  adv.tag = $('filterTagSelect').value;
  adv.status = $('filterStatusSelect') ? $('filterStatusSelect').value : '__all__';
  adv.active = !!(searchTerm || adv.group !== '__all__' || adv.tag !== '__all__' || adv.status !== '__all__');
  activeGroup = '__all__'; activeTag = '__all__'; activeStatus = '__all__';
  hide('filterModal');
  syncFilterUi();
  render();
}
function resetFilterForm() {
  $('filterSearchInput').value = '';
  $('filterGroupSelect').value = '__all__';
  $('filterTagSelect').value = '__all__';
  if ($('filterStatusSelect')) $('filterStatusSelect').value = '__all__';
}

/* v2.10：全部游戏 / 有子文件夹的文件夹，网格视图先显示文件夹 + 直属游戏 */
/* v3.19 修复分页被文件夹视图吞掉：
   原条件 `activeGroup === '__all__'` 让根目录【永远】走文件夹视图，而该分支会
   ① 把当前层全部游戏一次性平铺（不分页）② 强制 `pager` 隐藏，导致「分页展示」
   选了也没页码。现在改为：
   - 分页模式下不启用文件夹视图（分页的本质就是按固定数量截断 + 翻页）；
   - 当前层没有子文件夹时也不需要文件夹视图，直接走正常网格/分页。 */
function isFolderView() {
  return viewMode === 'grid' && pageMode !== 'paged'
    && activeTag === '__all__' && activeStatus === '__all__'
    && !adv.active && !searchTerm
    && groupChildren(activeGroup).length > 0;
}

function folderBackTarget() {
  const g = activeGroup === '__all__' ? null : groupById(activeGroup);
  return (g && g.parent_id) ? g.parent_id : '__all__';
}

function updateFolderBack() {
  const b = $('folderBackBtn');
  if (!b) return;
  if (activeGroup === '__all__' || activeGroup === UNKNOWN_GROUP || viewMode !== 'grid') { b.style.display = 'none'; return; }
  b.style.display = '';
  const pid = folderBackTarget();
  const parent = pid === '__all__' ? null : groupById(pid);
  b.textContent = '← ' + (parent ? parent.name : '全部文件夹');
}

function directGamesForLevel() {
  if (activeGroup === '__all__') {
    const ids = new Set(groups.map(g => g.id));
    return games.filter(g => !g.group_id || !ids.has(g.group_id));
  }
  return games.filter(g => g.group_id === activeGroup);
}

function renderFolders(list) {
  const el = $('folderGrid');
  if (!el) return;
  el.innerHTML = (list || []).slice().sort((a, b) => a.name.localeCompare(b.name, 'zh')).map(g => {
    const src = g.cover || g.preview || '';
    const art = src
      ? `<img src="/__file__/${esc(src)}" alt="" onerror="this.style.display='none'">`
      : `<div class="fc-placeholder"><svg viewBox="0 0 24 24" width="42" height="42" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg></div>`;
    return `
    <div class="folder-card size-${g.size || 'medium'}" data-gid="${esc(g.id)}" title="${esc(g.name)}">
      <div class="fc-cover">${art}</div>
      <div class="fc-bar">
        <span class="fc-name">${esc(g.name)}</span>
        <span class="fc-count">${groupTotal(g.id)}</span>
      </div>
      <button class="fc-edit" type="button" data-gedit="${esc(g.id)}" title="编辑文件夹">✎</button>
    </div>`;
  }).join('');
}

/* v4.3：未知游戏视图只保留「自动检测 / 新建文件夹 / 选择」；其余目录保持完整工具栏 */
function updateToolbarForGroup() {
  const unk = activeGroup === UNKNOWN_GROUP;
  // 未知游戏视图不显示筛选/添加按钮。
  ['filterBtn', 'addGameBtn', 'autoManageBtn'].forEach(id => {
    const el = $(id); if (el) el.style.display = unk ? 'none' : '';
  });
  const ad = $('autoDetectBtn'); if (ad) ad.style.display = unk ? '' : 'none';
}

function render() {
  // v4.3.7：未知游戏数量归零后该父节点会自动消失。如果此时正停留在「未知游戏」视图，
  // 继续留着会看到一片空白 + 侧栏无高亮，这里自动退回「全部游戏」。
  // v4.3.8：切换后立即同步侧栏高亮（render 平时不动分组列表，只在真正切换时刷一次）。
  if (activeGroup === UNKNOWN_GROUP && unknownGames().length === 0) {
    activeGroup = '__all__';
    renderGroups();
  }
  updateToolbarForGroup();
  const list = visibleGames();
  const libEmpty = games.length === 0;
  const listEmpty = list.length === 0;
  updateFolderBack();
  // v2.10：文件夹层级视图
  if (isFolderView()) {
    document.body.dataset.viewmode = 'grid';
    document.body.dataset.folderview = '1';
    const subs = groupChildren(activeGroup);
    const direct = sortGameList(directGamesForLevel());
    // v1.5.2 修：v4.7.9 曾认为「游戏都归在各级分组里」，于是当前层只要有子文件夹就把
    // 游戏网格整个 display:none 并跳过渲染。结果未分组（或分组已被删除）的游戏在
    // 「全部游戏」里彻底消失——侧栏写着 116，文件夹只装 90，剩下 26 款人间蒸发。
    // 现在文件夹在上、本层直属游戏在下，同屏显示。
    const hasSubs = subs.length > 0;
    const hasDirect = direct.length > 0;
    $('folderGrid').style.display = hasSubs ? 'flex' : 'none';
    renderFolders(subs);
    $('gameGrid').style.display = hasDirect ? 'grid' : 'none';
    if (hasDirect) renderGrid(direct);
    const dhead = $('directGamesHead');
    if (dhead) {
      const showHead = hasSubs && hasDirect;
      dhead.style.display = showHead ? 'block' : 'none';
      if (showHead) {
        dhead.textContent = (activeGroup === '__all__' ? '未分组' : '直接在此层的游戏')
                            + ' · ' + direct.length;
      }
    }
    $('gameList').style.display = 'none';
    $('pager').style.display = 'none';
    $('pager').innerHTML = '';
    const es = $('emptyState');
    if (!hasSubs && !hasDirect) {
      es.style.display = 'block';
      es.querySelector('h2').textContent = activeGroup === '__all__' ? '游戏库还是空的' : '这个文件夹还是空的';
      es.querySelector('p').textContent = activeGroup === '__all__'
        ? '点上方「一键导入游戏」自动扫描，或「手动添加游戏」自己选程序。'
        : '点上方「新建文件夹」建立子文件夹，或用「选择 → 批量管理」把游戏移进来。';
    } else {
      es.style.display = 'none';
    }
    updateStats();
    updateLibBars();
    if (bigscreen) { renderFsHints(); fsApplyCardFocus(); }
    return;
  }
  $('folderGrid').style.display = 'none';
  if ($('directGamesHead')) $('directGamesHead').style.display = 'none';
  document.body.dataset.folderview = '0';
  // v2.8：分页数量完全跟随窗口。网格 = 实时列数 × 实时行数；列表固定 20 个/页。
  const V = VIEW_RANGE;
  const perPage = pageMode === 'paged'
    ? (viewMode === 'list' ? V.LIST_PER_PAGE : Math.max(1, actualCols * actualRows))
    : Math.max(1, list.length);
  const totalPages = Math.max(1, Math.ceil(list.length / perPage));
  if (curPage > totalPages) curPage = totalPages;
  const shown = pageMode === 'paged' ? list.slice((curPage - 1) * perPage, curPage * perPage) : list;
  renderPager(totalPages, list.length);
  const es = $('emptyState');
  if (libEmpty) {
    es.style.display = 'block';
    es.querySelector('h2').textContent = '游戏库还是空的';
    es.querySelector('p').textContent = '点上方「一键导入游戏」自动扫描，或「手动添加游戏」自己选程序。';
  } else if (listEmpty) {
    es.style.display = 'block';
    es.querySelector('h2').textContent = '没有符合条件的游戏';
    es.querySelector('p').textContent = '试试调整筛选条件，或点工具栏「筛选」清除搜索/分组/标签。';
  } else {
    es.style.display = 'none';
  }
  // v2.6.4：标记当前视图模式，供 CSS 区分「横向滚动仅作用于网格视图」
  // （此前横向模式的 overflow:hidden 会把列表视图也锁死，导致列表滚不动）
  document.body.dataset.viewmode = viewMode;
  // v2.5：不要内联写 grid——横向滚动模式需要 CSS 把它切成 flex 一行
  $('gameGrid').style.display = (viewMode === 'grid' && !listEmpty) ? '' : 'none';
  $('gameList').style.display = (viewMode === 'list' && !listEmpty) ? 'flex' : 'none';
  if (listEmpty) { updateStats(); updateLibBars(); return; }
  if (viewMode === 'grid') renderGrid(shown); else renderList(shown);
  updateStats();
  updateLibBars();
  if (bigscreen) { renderFsHints(); if (fsCurrentView() === 'library') fsApplyCardFocus(); else fsApplyElemFocus(); }
}

/* v2.5 分页页码：主题配色，页码过多时折叠中间 */
function renderPager(total, totalCount) {
  const el = $('pager');
  if (!el) return;
  if (pageMode !== 'paged' || total <= 1) { el.style.display = 'none'; el.innerHTML = ''; return; }
  el.style.display = 'flex';
  const btn = (n, label, dis, act) =>
    `<button data-page="${n}" ${dis ? 'disabled' : ''} ${act ? 'class="active"' : ''}>${label}</button>`;
  let nums = [];
  if (total <= 9) {
    for (let i = 1; i <= total; i++) nums.push(i);
  } else {
    const set = new Set([1, 2, total - 1, total, curPage - 1, curPage, curPage + 1]);
    set.forEach(n => { if (n >= 1 && n <= total) nums.push(n); });
    nums.sort((a, b) => a - b);
  }
  let html = btn(curPage - 1, '‹', curPage <= 1, false);
  let last = 0;
  for (const n of nums) {
    if (last && n - last > 1) html += '<span class="pager-info">…</span>';
    html += btn(n, String(n), false, n === curPage);
    last = n;
  }
  html += btn(curPage + 1, '›', curPage >= total, false);
  html += `<span class="pager-info">共 ${totalCount} 款 · 第 ${curPage}/${total} 页</span>`;
  el.innerHTML = html;
  el.querySelectorAll('button[data-page]').forEach(b => b.onclick = () => {
    curPage = parseInt(b.dataset.page, 10) || 1;
    render();
    const m = $('libraryMain'); if (m) m.scrollTop = 0;
  });
}

/* v2.5 常驻主题滚动条：随内容更新位置/长度，并支持拖动 */
function updateLibBars() {
  const main = $('libraryMain');
  const grid = $('gameGrid');
  if (!main) return;
  const vt = $('libVThumb'), vb = $('libVBar');
  if (vt && vb) {
    const range = main.scrollHeight - main.clientHeight;
    if (range > 2) {
      vb.style.visibility = 'visible';
      const ratio = main.clientHeight / main.scrollHeight;
      const h = Math.max(36, Math.min(vb.clientHeight - 4, vb.clientHeight * ratio));
      vt.style.height = h + 'px';
      vt.style.top = ((vb.clientHeight - h - 4) * (main.scrollTop / range) + 2) + 'px';
    } else {
      vb.style.visibility = 'hidden';
    }
  }
  const ht = $('libHThumb'), hb = $('libHBar');
  if (ht && hb && grid) {
    const range = grid.scrollWidth - grid.clientWidth;
    if (pageMode === 'horizontal' && viewMode === 'grid' && range > 2) {
      hb.style.visibility = 'visible';
      const ratio = grid.clientWidth / grid.scrollWidth;
      const w = Math.max(36, Math.min(hb.clientWidth - 4, hb.clientWidth * ratio));
      ht.style.width = w + 'px';
      ht.style.left = ((hb.clientWidth - w - 4) * (grid.scrollLeft / range) + 2) + 'px';
    } else {
      hb.style.visibility = 'hidden';
    }
  }
}

function coverHTML(g, cls) {
  constPlaceholder = `<div class="${cls}"><div class="ph-letter">${esc((g.name||'?').slice(0,1).toUpperCase())}</div></div>`;
  if (g.cover) return `<img class="${cls}" src="/__file__/${esc(g.cover)}" onerror="this.outerHTML='${constPlaceholder.replace(/'/g,"\\'")}'">`;
  return constPlaceholder;
}

function renderGrid(list) {
  $('gameGrid').innerHTML = list.map(g => {
    const isRun = !!running[g.id];
    // v2.9：网格卡片只保留封面 + 游戏名，其余信息与操作统一放进详情弹窗
    const mainName = g.name_orig || g.name || '';
    const pick = selectMode
      ? `<input type="checkbox" class="pick-box" data-pick="${g.id}" ${selected.has(g.id) ? 'checked' : ''}>`
      : '';
    // v3.11：左上角游玩状态（导入 Bangumi 账户数据后才有）
    const st = statusInfo(g.play_status);
    const stTag = st
      ? `<div class="card-status" style="background:${st.color};${selectMode ? 'top:34px' : ''}">${st.label}</div>`
      : '';
    return `
    <div class="game-card ${selected.has(g.id) ? 'selected' : ''}" data-id="${g.id}">
      <div class="card-cover">
        ${pick}
        ${stTag}
        ${g.cover ? `<img src="/__file__/${esc(g.cover)}" onerror="this.style.display='none'">` : `<div class="cover-placeholder"><span class="ph-letter">${esc((mainName||'?').slice(0,1).toUpperCase())}</span></div>`}
        ${isRun ? `<div class="running-tag"><span class="dot"></span>运行中 <span data-live="${g.id}">${fmtDur(g.live_seconds||0)}</span></div>` : ''}
      </div>
      <div class="card-name" title="${esc(mainName)}">${esc(mainName)}</div>
    </div>`;
  }).join('');
}

// 生成 10 星评分条：按 0-10 分填充实星（支持半星显示更直观）
function starBar(rating) {
  const v = Number(rating);
  let stars = '';
  for (let i = 1; i <= 10; i++) {
    stars += `<span class="star-unit ${v >= i ? 'full' : (v >= i - 0.5 ? 'half' : '')}">★</span>`;
  }
  return `<span class="list-stars">${stars}</span><span class="list-score">${v.toFixed(1)}</span>`;
}

function renderList(list) {
  $('gameList').innerHTML = list.map(g => {
    const isRun = !!running[g.id];
    const mainName = g.name_orig || g.name || '';
    const cover = g.cover
      ? `<img class="list-cover" src="/__file__/${esc(g.cover)}" onerror="this.outerHTML=this.dataset.ph" data-ph='<div class="list-cover">${esc((mainName||"?").slice(0,1))}</div>'>`
      : `<div class="list-cover">${(mainName||'?').slice(0,1).toUpperCase()}</div>`;
    const hasRating = g.rating !== null && g.rating !== undefined;
    // v2.6.4：Bangumi 社区评分（与「我的评分」并列显示）
    const hasBgm = g.bgm_rating !== null && g.bgm_rating !== undefined && g.bgm_rating !== '';
    const tagsHtml = (g.tags && g.tags.length)
      ? g.tags.map(tid => { const t = allTags.find(x=>x.id===tid); return t ? esc(t.name) : ''; }).filter(Boolean).join(' · ')
      : '';
    // v1.5：信息改为多行排版（标题+评分 / 元信息 / 评论），窄窗口下不再挤成一坨
    const metaBits = [];
    if (g.name_orig && g.name && g.name !== g.name_orig) metaBits.push('中文 ' + esc(g.name));
    if (tagsHtml) metaBits.push(tagsHtml);   // tagsHtml 已转义
    metaBits.push(g.last_played ? '最后运行 ' + fmtDate(g.last_played) : '尚未运行');
    metaBits.push('总时长 ' + esc(g.total_text || '—'));
    metaBits.push('占用 ' + esc(g.size_text || '—'));
    const metaHtml = metaBits.map((b, i) => (i ? '<span class="dot">·</span>' : '') + b).join('');
    return `
    <div class="list-row ${selected.has(g.id) ? 'selected' : ''}" data-id="${g.id}">
      ${selectMode ? `<input type="checkbox" class="list-pick" data-pick="${g.id}" ${selected.has(g.id) ? 'checked' : ''}>` : ''}
      ${cover}
      <div class="list-info">
        <div class="list-title">
          <span class="t" title="${esc([mainName, g.name].filter(Boolean).join(' / '))}">${esc(mainName)}</span>
          ${hasBgm ? `<span class="list-badge bgm" title="Bangumi 社区评分">Bangumi ${Number(g.bgm_rating).toFixed(1)}</span>` : ''}
          ${hasRating ? `<span class="list-badge" title="我的评分">★ ${Number(g.rating).toFixed(1)}</span>` : ''}
          ${statusInfo(g.play_status) ? `<span class="list-badge status" style="border-color:${statusInfo(g.play_status).color};color:${statusInfo(g.play_status).color}">${statusInfo(g.play_status).label}</span>` : ''}
        </div>
        <div class="m">${metaHtml}</div>
        ${g.comment ? `<div class="list-comment" title="${esc(g.comment)}">${esc(g.comment)}</div>` : ''}
      </div>
      <div class="list-actions">
        <button class="action-play ${isRun?'running':''}" data-act="play">${isRun?'结束记录':'▶ 启动'}</button>
        <button class="icon-btn" data-act="review" title="评价">${starIcon()}</button>
        <button class="icon-btn" data-act="save" title="打开存档位置" ${g.save_path?'':'disabled'}>${saveIcon()}</button>
        <button class="icon-btn" data-act="edit" title="编辑">${editIcon()}</button>
        <button class="icon-btn" data-act="del" title="删除">${trashIcon()}</button>
      </div>
    </div>`;
  }).join('');
}

/* ---------- 统计 ---------- */
function fmtHours(sec){ return ((sec||0)/3600).toFixed(1); }
let statSort = { key: 'total', asc: false };   // v1.5.3 统计表排序：默认按累计时长降序
let rankPeriod = 'day';   // v1.7 时长排行周期：day / week / month / year
function statValue(g, st, key) {
  switch (key) {
    case 'name':   return (g.name || '').toLowerCase();
    case 'rating': return (g.rating === null || g.rating === undefined) ? -1 : Number(g.rating);
    case 'today':  return (st.today || {})[g.id] || 0;
    case 'week':   return (st.week  || {})[g.id] || 0;
    case 'month':  return (st.month || {})[g.id] || 0;
    case 'year':   return (st.year  || {})[g.id] || 0;
    case 'total':  return g.total_seconds || 0;
    case 'size':   return g.size_bytes || 0;
  }
  return 0;
}
function updateStats() {
  const totalSec = games.reduce((s,g)=>s+(g.total_seconds||0),0);
  const totalSize = games.reduce((s,g)=>s+(g.size_bytes||0),0);
  const runCount = Object.keys(running).length;
  $('statCount').textContent = games.length;
  $('statTime').textContent = fmtHours(totalSec);
  $('statSize').textContent = (totalSize/1024/1024/1024).toFixed(1);
  $('statRunning').textContent = runCount;

  // v1.3 时段卡片（用默认值兜底：后端数据缺字段时也不至于整页渲染报错）
  const st = Object.assign(
    {today_total:0, week_total:0, month_total:0, year_total:0,
     today:{}, week:{}, month:{}, year:{}},
    playStats || {});
  $('statToday').textContent = fmtHours(st.today_total);
  $('statWeek').textContent = fmtHours(st.week_total);
  $('statMonth').textContent = fmtHours(st.month_total);
  $('statYear').textContent = fmtHours(st.year_total);   // v1.5.3 今年

  // v1.3 统计表格（v1.5.3：支持点表头排序）
  const tb = $('statTableBody');
  if (tb) {
    const sorted = [...games].sort((a, b) => {
      const va = statValue(a, st, statSort.key);
      const vb = statValue(b, st, statSort.key);
      let r = (typeof va === 'string') ? va.localeCompare(vb, 'zh') : (va - vb);
      return statSort.asc ? r : -r;
    });
    tb.innerHTML = sorted.length ? sorted.map(g => {
      const rating = (g.rating===null||g.rating===undefined) ? '—' : Number(g.rating).toFixed(1);
      return `<tr>
        <td>${esc(g.name)}</td>
        <td>${rating==='—'?'—':'★ '+rating}</td>
        <td class="num">${fmtHours((st.today||{})[g.id])}</td>
        <td class="num">${fmtHours((st.week||{})[g.id])}</td>
        <td class="num">${fmtHours((st.month||{})[g.id])}</td>
        <td class="num">${fmtHours((st.year||{})[g.id])}</td>
        <td class="num">${fmtHours(g.total_seconds)}</td>
        <td class="num">${esc(g.size_text||'')}</td>
      </tr>`;
    }).join('') : '<tr><td colspan="8" style="color:var(--text-mute);text-align:center">暂无游戏数据</td></tr>';
    // 表头排序指示
    document.querySelectorAll('.stat-table th.sortable').forEach(th => {
      const on = th.dataset.sort === statSort.key;
      th.classList.toggle('sorted', on);
      th.classList.toggle('asc', on && statSort.asc);
    });
  }

  renderRank(st);
}

/* v1.7：按时段渲染时长排行 + 环比变化（与统计表同框） */
const RANK_PERIODS = {
  day:   { cur:'today',  prev:'yesterday', label:'今日时长', cmp:'对比昨日' },
  week:  { cur:'week',   prev:'lastweek',  label:'本周时长', cmp:'对比上周' },
  month: { cur:'month',  prev:'lastmonth', label:'本月时长', cmp:'对比上月' },
  year:  { cur:'year',   prev:'lastyear',  label:'今年时长', cmp:'对比去年' },
};
function renderRank(st) {
  const cfg = RANK_PERIODS[rankPeriod] || RANK_PERIODS.day;
  const cmpLabel = $('rankCompareLabel');
  if (cmpLabel) cmpLabel.textContent = cfg.cmp + '（红↑增长 / 绿↓下降）';
  document.querySelectorAll('.rank-tab').forEach(b=>b.classList.toggle('active', b.dataset.period===rankPeriod));

  const cur = st[cfg.cur] || {};
  const prev = st[cfg.prev] || {};
  const ranked = games.map(g => ({
    g, cur: cur[g.id] || 0, prev: prev[g.id] || 0
  })).sort((a,b)=>b.cur-a.cur).filter(x=>x.cur>0).slice(0,8);
  const max = ranked[0]?.cur || 1;
  const list = $('rankList');
  if (!list) return;
  list.innerHTML = ranked.length ? ranked.map((x,i)=>{
    const delta = x.cur - x.prev;
    let change = '<span class="rank-change flat">—</span>';
    if (x.prev > 0) {
      const pct = Math.round(delta / x.prev * 100);
      const cls = delta > 0 ? 'up' : delta < 0 ? 'down' : 'flat';
      const arrow = delta > 0 ? '▲' : delta < 0 ? '▼' : '—';
      change = `<span class="rank-change ${cls}">${arrow} ${Math.abs(pct)}%</span>`;
    } else if (x.cur > 0) {
      change = '<span class="rank-change up">▲ 新增</span>';   // 上期为 0，本期有时长
    }
    return `
    <div class="rank-item">
      <div class="rank-num">${i+1}</div>
      <div class="rank-name" title="${esc(x.g.name)}">${esc(x.g.name)}</div>
      <div class="rank-bar-wrap"><div class="rank-bar" style="width:${Math.max(3, x.cur/max*100)}%"></div></div>
      <div class="rank-val">${fmtHours(x.cur)}h</div>
      ${change}
    </div>`;
  }).join('') : `<p style="color:var(--text-mute)">${cfg.label}还没有数据，先玩几款游戏吧。</p>`;
}

/* ---------- 实时计时 ---------- */
function tickRunning() {
  document.querySelectorAll('[data-live]').forEach(el => {
    const gid = el.dataset.live;
    if (running[gid]) {
      const s = running[gid];
      // v1.4.0：优先用后端给的会话开始时间戳算；老后端没有 start 时退回 seconds
      const sec = s.start ? Math.max(0, Math.floor(Date.now()/1000 - s.start))
                          : (s.seconds || 0);
      el.textContent = fmtDur(sec);
    }
  });
}

/* ---------- 事件 ---------- */
function bindEvents() {
  // 导航
  document.querySelectorAll('.nav-item').forEach(btn => {
    btn.onclick = () => {
      // v4.8.4：已经在游戏库时，再点「游戏库」＝收起/展开分组面板（不重新进视图）
      if (btn.dataset.view === 'library' && btn.classList.contains('active')) {
        libGroupCollapsed = !libGroupCollapsed;
        try { localStorage.setItem('sk_lib_collapsed', libGroupCollapsed ? '1' : '0'); } catch(_) {}
        applyGroupSectionVisibility();
        return;
      }
      // 从其他视图进入游戏库时默认展开，避免点进来一片「什么都没发生」
      if (btn.dataset.view === 'library' && libGroupCollapsed) {
        libGroupCollapsed = false;
        try { localStorage.setItem('sk_lib_collapsed', '0'); } catch(_) {}
      }
      // v5.0.5：点「设置」父项时，若已在某个设置子页则切换子菜单展开/收起
      if (btn.hasAttribute('data-settings-parent')) {
        const subnav = $('settingsSubnav');
        const caret = $('settingsCaret');
        if (subnav && btn.classList.contains('active')) {
          const collapsed = subnav.classList.toggle('nav-collapsed');
          if (caret) caret.style.transform = collapsed ? 'rotate(-90deg)' : '';
          return;
        }
        if (subnav) subnav.classList.remove('nav-collapsed');
        if (caret) caret.style.transform = '';
      }
      switchView(btn.dataset.view, btn);
    };
  });
  // 添加游戏
  $('addGameBtn').onclick = () => { resetAddForm(); show('addModal'); };
  // v5.2：一键导入游戏入口（工具栏按钮 + 扫描弹窗绑定）
  $('autoImportBtn').onclick = startAutoImport;
  // scanModal 绑定保留（「扫描自定义目录」复用同一套目录选择逻辑）。
  $('scanCancelBtn').onclick = () => { if (!scanBusy) hide('scanModal'); };
  $('scanCloseBtn').onclick = () => hide('scanModal');
  $('scanCustomBtn').onclick = scanCustomFolder;
  $('scanPickDirBtn').onclick = scanCustomFolder;
  $('scanImportBtn').onclick = importSelectedCandidates;
  $('scanSelectAll').onchange = (e) => {
    document.querySelectorAll('.scan-cand-row input[type=checkbox]').forEach(cb => { cb.checked = e.target.checked; });
  };
  $('pickExeBtn').onclick = async () => { const p = await API.pick_game_file(); if(p){ $('gExe').value = p; if(!$('gName').value) $('gName').value = nameFromPath(p); } };
  $('pickCoverBtn').onclick = async () => {
    const p = await API.pick_cover_file();
    if (!p) return;
    pendingCover = p;
    setFileName('coverFileName', p);
    await setPreview('coverPreview', p);
  };
  $('pickSaveBtn').onclick = async () => { const p = await API.pick_save_dir(); if(p) $('gSavePath').value = p; };
  $('saveGameBtn').onclick = saveGame;

  // 分组（v1.4：创建入口改为右键「全部游戏」）
  $('saveGroupBtn').onclick = saveGroup;
  $('groupNameInput').onkeydown = e => { if(e.key === 'Enter') saveGroup(); };
  $('ctxCreateGroup').onclick = () => {
    hideCtxMenu();
    // v3.0：在右键目标分组下新建子分组
    openGroupModal('new', null, '', ctxTargetGid === '__all__' ? '' : ctxTargetGid);
  };
  /* v4.1 撤销分组：删掉该节点下的全部下级分组（递归），游戏回到该节点本身 */
  if ($('ctxCollapseGroup')) $('ctxCollapseGroup').onclick = async () => {
    const gid = ctxTargetGid;
    hideCtxMenu();
    const scope = gid === '__all__' ? '' : gid;
    const nodeName = gid === '__all__' ? '全部游戏' : ((groupById(gid) || {}).name || '该分组');
    const kids = groupChildren(scope);
    if (!kids.length) return toast('这个分组下面没有子分组', 'err');
    const okGo = await appConfirm(
      gid === '__all__'
        ? `会删除全部 ${kids.length} 个一级分组及其所有下级分组，游戏全部回到「全部游戏」。该操作不可撤销。`
        : `会删除「${nodeName}」下全部 ${kids.length} 个下级分组（含更深的层级），里面的游戏回到「${nodeName}」。该操作不可撤销。`,
      '撤销分组');
    if (!okGo) return;
    const r = await API.collapse_group(gid);
    if (!r || !r.ok) return toast((r && r.msg) || '撤销失败', 'err');
    toast(`已删除 ${r.collapsed} 个分组，${r.moved} 款游戏回到上一级`, 'ok');
    if (activeGroup !== '__all__' && !groupById(activeGroup)) activeGroup = '__all__';
    await Promise.all([refreshGames(), refreshGroups()]);
    render();
  };
  /* v4.3：清空虚拟父节点（只删库记录，不删本机游戏文件） */
  if ($('ctxClearScope')) $('ctxClearScope').onclick = async () => {
    const gid = ctxTargetGid;
    hideCtxMenu();
    const isUnknown = gid === UNKNOWN_GROUP;
    const name = isUnknown ? '未知游戏' : '全部游戏';
    const n = isUnknown ? unknownGames().length : games.length;
    if (!n) return toast(`「${name}」里没有游戏`, 'ok');
    const okGo = await appConfirm(
      `确定清空「${name}」中的 ${n} 款游戏吗？\n\n只会删除软件库里的记录，不会删除本机游戏文件。此操作不可撤销。`,
      `清空${name}`);
    if (!okGo) return;
    const r = await API.clear_library(gid);
    if (!r || !r.ok) return toast((r && r.msg) || '清空失败', 'err');
    toast(`已清空 ${r.deleted} 款游戏的库记录，本机文件未删除`, 'ok');
    selected.clear();
    if (activeGroup !== '__all__' && activeGroup !== UNKNOWN_GROUP && !groupById(activeGroup)) activeGroup = '__all__';
    await Promise.all([refreshGames(), refreshGroups(), refreshTags()]);
    render();
  };
  // v3.0 自动分组：一级按开发商 → 二级；二级按标签 → 三级
  if ($('ctxAutoGroup')) $('ctxAutoGroup').onclick = async () => {
    const gid = ctxTargetGid;
    hideCtxMenu();
    if (!gid || gid === '__all__') return;
    const g = groupById(gid);
    if (!g) return;
    const depth = groupDepth(gid);
    const btnText = depth === 0 ? '按开发商自动分组' : '按标签自动分组';
    const okGo = await appConfirm(`确定对该分组执行「${btnText}」吗？\n\n${depth === 0
      ? '会按游戏开发商在本分组下自动建立二级文件夹，并把游戏移入对应文件夹。'
      : '会按游戏标签在本分组下自动建立三级文件夹；一个游戏可同时出现在多个标签分组里。'}`, '自动分组');
    if (!okGo) return;
    try {
      const r = depth === 0
        ? await API.auto_group_by_developer(gid)
        : await API.auto_group_by_tag(gid);
      if (!r || !r.ok) return toast((r && r.msg) || '自动分组失败', 'err');
      await refreshGroups();
      render();
      if (depth === 0) {
        toast(`已按开发商创建 ${r.created} 个分组，移动 ${r.moved} 款游戏` +
          (r.skipped ? `（${r.skipped} 款无开发商信息已跳过）` : ''), 'ok');
      } else {
        toast(`已按标签创建 ${r.created} 个三级分组`, 'ok');
      }
    } catch (err) { toast('自动分组失败：' + ((err && err.message) || err), 'err'); }
  };
  // v2.9 返回文件夹 / 文件夹编辑
  if ($('folderBackBtn')) $('folderBackBtn').onclick = () => setQuickGroup(folderBackTarget());
  if ($('newFolderBtn')) $('newFolderBtn').onclick = () =>
    openGroupModal('new', null, '', (activeGroup === '__all__' || activeGroup === UNKNOWN_GROUP) ? '' : activeGroup);
  if ($('pickGroupCoverBtn')) $('pickGroupCoverBtn').onclick = async () => {
    const p = await API.pick_cover_file();
    if (!p) return;
    pendingGroupCover = p; clearGroupCoverFlag = false;
    await setPreview('gEditCover', p);
  };
  if ($('clearGroupCoverBtn')) $('clearGroupCoverBtn').onclick = () => {
    pendingGroupCover = ''; clearGroupCoverFlag = true;
    setCoverPreview('gEditCover', '', '使用组内游戏封面');
  };
  if ($('saveGroupEditBtn')) $('saveGroupEditBtn').onclick = saveGroupEdit;
  if ($('deleteGroupEditBtn')) $('deleteGroupEditBtn').onclick = () => {
    const g = groupById(groupEditGid);
    if (!g) return;
    const parent = g.parent_id || '__all__';
    showConfirm('删除文件夹',
      `确定删除文件夹「${g.name}」吗？\n它下面的子文件夹也会一起删除；游戏本身不会被删除，会回到「全部游戏」。`,
      async () => {
        const r = await API.delete_group(g.id);
        if (!r.ok) return toast(r.msg || '删除失败', 'err');
        hide('groupEditModal');
        if (activeGroup === g.id || !groupById(activeGroup)) activeGroup = parent;
        await Promise.all([refreshGroups(), refreshGames()]);
        render();
        toast('文件夹已删除', 'ok');
      });
  };
  document.querySelectorAll('#gEditSizeRow .folder-size-btn').forEach(b => {
    b.onclick = () => {
      document.querySelectorAll('#gEditSizeRow .folder-size-btn').forEach(x => x.classList.remove('active'));
      b.classList.add('active');
    };
  });
  // 文件夹卡片：点击进入，右上角编辑按钮打开编辑弹窗
  document.addEventListener('click', e => {
    const ed = e.target.closest('[data-gedit]');
    if (ed) { e.stopPropagation(); openGroupEdit(ed.dataset.gedit); return; }
    const fc = e.target.closest('.folder-card');
    if (fc) setQuickGroup(fc.dataset.gid);
  });
  // v3.0 分组右键：全部游戏=建一级；一级=建二级+按开发商自动；二级=建三级+按标签自动
  $('groupList').addEventListener('contextmenu', e => {
    const item = e.target.closest('.group-item');
    if (!item) return;
    e.preventDefault();
    e.stopPropagation();              // 阻止冒泡到 document，否则菜单刚显示就被隐藏
    const gid = item.dataset.gid;
    const createLabel = $('ctxCreateGroupLabel');
    const autoLabel = $('ctxAutoGroupLabel');
    const autoBtn = $('ctxAutoGroup');
    // v4.3：「全部游戏」和「未知游戏」都是虚拟父节点，右键多一项「清空」
    const clearBtn = $('ctxClearScope'), clearLabel = $('ctxClearScopeLabel');
    const isVirtualRoot = (gid === '__all__' || gid === UNKNOWN_GROUP);
    if (clearBtn) {
      clearBtn.style.display = isVirtualRoot ? '' : 'none';
      if (clearLabel) clearLabel.textContent = gid === UNKNOWN_GROUP ? '清空未知游戏' : '清空全部游戏';
    }
    if (gid === '__all__') {
      ctxTargetGid = '__all__';
      if (createLabel) createLabel.textContent = '新建分组';
      if (autoBtn) autoBtn.style.display = 'none';
      setCollapseMenuItem('__all__', 0);
    } else if (gid === UNKNOWN_GROUP) {
      ctxTargetGid = UNKNOWN_GROUP;
      if (createLabel) createLabel.textContent = '新建分组';
      if (autoBtn) autoBtn.style.display = 'none';
      const cb = $('ctxCollapseGroup'); if (cb) cb.style.display = 'none';
    } else {
      const g = groupById(gid);
      const depth = groupDepth(gid);
      // 三级（标签）分组不再支持建子组 / 自动分组
      if ((g && g.is_tag) || depth >= 2) return;
      ctxTargetGid = gid;
      if (createLabel) createLabel.textContent = '新建分组';
      if (autoLabel) autoLabel.textContent = '自动分组';
      if (autoBtn) autoBtn.style.display = '';
      setCollapseMenuItem(gid, depth);
    }
    showCtxMenu(e.clientX, e.clientY);
  });
  // 点击别处关闭右键菜单
  document.addEventListener('click', () => hideCtxMenu());
  document.addEventListener('contextmenu', e => {
    if (!e.target.closest('#groupCtxMenu')) hideCtxMenu();
  });
  window.addEventListener('resize', () => {
    hideCtxMenu(); layoutGridDebounced();
    // v1.3.2：窗口拖动时会连续触发 resize，每次都是一次 JS→Python 桥接。
    // 以前直接调，连发几十次会把内嵌窗口反复 SetWindowPos，加个防抖。
    if (typeof syncEmbedWeb === 'function') {
      clearTimeout(window.__embResizeT);
      window.__embResizeT = setTimeout(syncEmbedWeb, 130);
    }
  });

  // 编辑
  // v4.9.0：浏览时默认打开当前游戏 exe 所在目录，而不是上次随便打开过的目录
  $('pickExeBtn2').onclick = async () => {
    const cur = ($('eExe') && $('eExe').value || '').trim();
    const dir = cur ? cur.replace(/\\/g, '/').replace(/\/[^/]*$/, '') : '';
    const p = await API.pick_game_file(dir);
    if (p) { $('eExe').value = p; checkExeWarn(); }
  };
  // v3.18：手动改 exe 路径时同步检查是否为工具程序
  if ($('eExe')) $('eExe').oninput = checkExeWarn;
  $('pickCoverBtn2').onclick = async () => {
    const p = await API.pick_cover_file();
    if (!p) return;
    editCover = p;
    setFileName('eCoverFileName', p);
    await setPreview('eCoverPreview', p);
  };
  $('pickSaveBtn2').onclick = async () => { const p = await API.pick_save_dir(); if(p) $('eSavePath').value = p; };
  $('saveEditBtn').onclick = saveEdit;

  // v1.9.9 筛选弹窗（搜索已移入）/排序/视图
  $('filterBtn').onclick = openFilterModal;
  $('filterApplyBtn').onclick = applyFilter;
  $('filterResetBtn').onclick = resetFilterForm;
  $('filterSearchInput').onkeydown = e => { if (e.key === 'Enter') applyFilter(); };
  $('sortSelect').onchange = e => { sortKey = e.target.value; render(); };
  $('sortDirBtn').onclick = () => { sortAsc = !sortAsc; $('sortDirBtn').style.transform = sortAsc?'':'rotate(180deg)'; render(); };
  $('gridBtn').onclick = () => setViewMode('grid');
  $('listBtn').onclick = () => setViewMode('list');
  bindDisplayOptions();

  // 关闭弹窗
  // 弹窗只通过显式关闭按钮（右上角 × / 取消）关闭；点遮罩空白处不再自动关闭，避免误触丢失已填内容
  document.querySelectorAll('[data-close]').forEach(b => b.onclick = () => hide(b.dataset.close));
  $('confirmCancel').onclick = () => hide('confirmModal');
  $('confirmOk').onclick = () => { hide('confirmModal'); if(confirmAction) confirmAction(); };

  // 恢复初始设置：v1.5 去掉「确认清除」输入项，直接在弹窗点「永久清除」即执行
  $('resetDataCancel').onclick = () => hide('resetDataModal');
  $('resetDataConfirm').onclick = doResetAllData;

  // 皮肤
  renderPresets();
  $('colorModeSelect').onchange = e => setColorMode(e.target.value);
  $('accentColor').oninput = e => liveTheme('accent', e.target.value);
  $('accent2Color').oninput = e => liveTheme('accent2', e.target.value);
  $('bgColor').oninput = e => liveTheme('bg_color', e.target.value);
  // v1.5.3 自定义文字颜色；「跟随主题」清空后回到当前色调模式的默认色
  $('textColor').oninput = e => liveTheme('text_color', e.target.value);
  $('resetTextColorBtn').onclick = async () => {
    const t = await API.get_theme();
    t.text_color = '';
    applyTheme(t);
    applyColorMode();
    await API.set_theme(t.accent, t.accent2, t.bg_color, t.card_alpha, t.bg_alpha, 1, '');
    syncThemeInputs(await API.get_theme());
    toast('文字颜色已跟随主题', 'ok');
  };
  // v4.7：界面透明度（原「卡片透明度」+「界面缩放」两个滑块删掉，合并为一个），
  // 复用 card_alpha 字段——它本就作用于统计卡、设置面板、本机配置框等界面元素。
  $('panelAlphaRange').oninput = e => { $('panelAlphaVal').textContent = e.target.value+'%'; liveTheme('card_alpha', e.target.value/100); };
  // 背景强度：100% 完全透明 / 0% 完全不透明（滑块取反，存储层 bg_alpha 仍是不透明度，
  // 这样已有配置观感不变）。
  $('bgAlphaRange').oninput = e => { $('bgAlphaVal').textContent = e.target.value+'%'; liveTheme('bg_alpha', 1 - e.target.value/100); };
  $('pickBgBtn').onclick = async () => { const p = await API.pick_bg_file(); if(p){ const r = await API.set_bg_image(p); if(r.ok){ await applyThemeFromBackend(); toast('背景已更新','ok'); } } };
  $('clearBgBtn').onclick = async () => { await API.clear_bg_image(); await applyThemeFromBackend(); toast('已移除背景','ok'); };
  // v4.7.7：改名「恢复默认设定」，只重置颜色设定（色调模式/主/辅/背景/文字色/界面透明度），
  // 不动背景图片与桌面歌词样式
  $('resetThemeBtn').onclick = async () => {
    await API.reset_color_settings();
    await applyThemeFromBackend();
    syncThemeInputs(await API.get_theme());
    toast('颜色设定已恢复默认','ok');
  };

  // v1.5.3 统计表：点表头排序（名称默认升序，数值默认降序）
  document.querySelectorAll('.stat-table th.sortable').forEach(th => {
    th.onclick = () => {
      const k = th.dataset.sort;
      if (statSort.key === k) statSort.asc = !statSort.asc;
      else { statSort.key = k; statSort.asc = (k === 'name'); }
      updateStats();
    };
  });

  // v1.7 时长排行周期切换
  document.querySelectorAll('.rank-tab').forEach(b => {
    b.onclick = () => { rankPeriod = b.dataset.period; updateStats(); };
  });

  // v4.6：运行模式（离线 / 大屏）开关与事件绑定已移除，源码见 _backup_bigscreen_v45

  // 设置视图
  $('savePermBtn').onclick = async () => {
    const r = await API.set_unelevated_game($('unelevatedGameChk').checked);
    if (r.ok) { await loadSettings(); toast('启动权限设置已保存', 'ok'); }
    else toast(r.msg || '保存失败', 'err');
  };
  $('openDataDir2').onclick = () => API.open_data_dir();
  $('exportDataBtn').onclick = doExportData;
  $('importPvnBtn').onclick = doImportPvn;
  $('importAdmBtn').onclick = doImportAdmPackage;
  $('recalcSizeBtn').onclick = async () => {
    const btn = $('recalcSizeBtn'), st = $('recalcSizeState');
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '统计中…';
    if (st) st.textContent = '正在遍历游戏目录，大文件可能稍慢';
    try {
      const r = await API.recalc_sizes();
      if (r && r.ok) {
        const n = (r.changed || []).length;
        if (st) st.textContent = `已重算 ${r.total} 款，更新 ${n} 款`;
        await refreshGames();
        render();
        toast(n ? `占用空间已重算，${n} 款有变化` : '占用空间已确认无误', 'ok');
      } else {
        toast((r && r.msg) || '重算失败', 'err');
        if (st) st.textContent = '';
      }
    } catch (e) {
      toast('重算失败：' + ((e && e.message) || e), 'err');
      if (st) st.textContent = '';
    } finally {
      btn.disabled = false;
      btn.textContent = old || '重新计算占用空间';
    }
  };
  // v4.9.0：重新扫描启动路径——先预览清单，用户确认后再应用
  if ($('rescanPathBtn')) $('rescanPathBtn').onclick = async () => {
    const btn = $('rescanPathBtn'), st = $('rescanPathState'), box = $('rescanPathPreview');
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '扫描中…';
    if (st) st.textContent = '正在检查库里的启动路径';
    try {
      const r = await API.rescan_launch_paths(false);
      if (!r || !r.ok) throw new Error((r && r.msg) || '扫描失败');
      const plans = r.plans || [];
      if (!plans.length) {
        if (box) { box.style.display = 'none'; box.innerHTML = ''; }
        if (st) st.textContent = '未发现抓错的启动路径，无需修正';
        toast('所有启动路径都已正确', 'ok');
        return;
      }
      // 渲染预览清单（游戏名 + 旧路径 → 新路径 + 原因）
      if (box) {
        box.innerHTML = '<div style="font-weight:600;margin-bottom:6px">发现 ' + plans.length + ' 处可修正：</div>'
          + plans.map((p, i) => `<div style="padding:5px 0;border-top:1px solid var(--border-tertiary)">
              <div><b>${esc(p.name)}</b> <span style="opacity:.7">· ${esc(p.reason)}</span></div>
              <div style="opacity:.7;font-size:11px;word-break:break-all">旧 ${esc(p.old)}</div>
              <div style="color:var(--accent);font-size:11px;word-break:break-all">新 ${esc(p.new)}</div>
            </div>`).join('')
          + '<div style="margin-top:8px;display:flex;gap:8px"><button class="secondary-btn" id="rescanApplyBtn">确认修正这 ' + plans.length + ' 项</button><button class="ghost-btn" id="rescanCancelBtn">取消</button></div>';
        box.style.display = 'block';
        $('rescanApplyBtn').onclick = async () => {
          const applyBtn = $('rescanApplyBtn');
          applyBtn.disabled = true; applyBtn.textContent = '修正中…';
          try {
            const ar = await API.rescan_launch_paths(true);
            if (ar && ar.ok) {
              if (st) st.textContent = `已修正 ${ar.applied} 处`;
              toast(`已修正 ${ar.applied} 处启动路径`, 'ok');
              box.style.display = 'none'; box.innerHTML = '';
              await refreshGames(); render();
            } else toast((ar && ar.msg) || '修正失败', 'err');
          } catch (e) { toast('修正失败：' + ((e && e.message) || e), 'err'); }
        };
        $('rescanCancelBtn').onclick = () => { box.style.display = 'none'; box.innerHTML = ''; if (st) st.textContent = ''; };
      }
      if (st) st.textContent = `发现 ${plans.length} 处，请确认清单`;
    } catch (e) {
      toast('扫描失败：' + ((e && e.message) || e), 'err');
      if (st) st.textContent = '';
    } finally {
      btn.disabled = false;
      btn.textContent = old || '重新扫描启动路径';
    }
  };
  $('resetDataBtn').onclick = askResetAllData;
  // v4.6：清除分组数据 / 清除资料数据
  if ($('clearGroupsBtn')) $('clearGroupsBtn').onclick = async () => {
    const okGo = await appConfirm('确定清除所有分组数据吗？游戏会回到「全部游戏」，游戏本身不受影响。', '清除分组数据');
    if (!okGo) return;
    try {
      const r = await API.clear_groups_data();
      if (!r || !r.ok) return toast((r && r.msg) || '清除失败', 'err');
      toast(`已清除 ${r.groups} 个分组`, 'ok');
      activeGroup = '__all__';
      await Promise.all([refreshGames(), refreshGroups()]);
      render();
    } catch (e) { toast('清除失败：' + (e.message || e), 'err'); }
  };
  if ($('clearMetaBtn')) $('clearMetaBtn').onclick = async () => {
    const okGo = await appConfirm('确定清除全部游戏资料吗？包括联网补全的资料、Bangumi 账户导入的数据与所有游戏标签；游戏本身与游玩时长不受影响。', '清除资料数据');
    if (!okGo) return;
    try {
      const r = await API.clear_meta_data();
      if (!r || !r.ok) return toast((r && r.msg) || '清除失败', 'err');
      toast(`已清除 ${r.games} 款游戏的资料与 ${r.tags} 个标签`, 'ok');
      await Promise.all([refreshGames(), refreshGroups(), refreshTags()]);
      render();
    } catch (e) { toast('清除失败：' + (e.message || e), 'err'); }
  };
  // Locale Emulator 集成
  $('leDetectBtn').onclick = async () => { await loadLE(''); toast(leInfo && leInfo.ok ? '已检测到 Locale Emulator' : '未检测到 Locale Emulator', leInfo && leInfo.ok ? 'ok' : 'err'); };
  $('leBrowseBtn').onclick = async () => {
    const p = await API.pick_le_file();
    if (!p) return;
    await loadLE(p);
    toast(leInfo && leInfo.ok ? '已设置 LE 路径' : '该文件不是 LEProc.exe', leInfo && leInfo.ok ? 'ok' : 'err');
  };
  $('leSaveBtn').onclick = async () => {
    if (!leInfo || !leInfo.ok) return toast('请先检测或指定 LE', 'err');
    const guid = $('leProfileSelect').value;
    const r = await API.set_le_profile(guid);
    if (r.ok) { leInfo.guid = guid; renderLE(); toast('LE 配置已保存', 'ok'); }
    else toast(r.msg || '保存失败', 'err');
  };
  $('saveAutostartBtn').onclick = async () => {
    const r = await API.set_autostart($('autostartChk').checked);
    if (r.ok) toast('开机自启动设置已保存', 'ok');
    else toast(r.msg || '保存失败', 'err');
  };

  // v1.7.5 网络与资料库：自动探测代理端口
  const redetect = $('netRedetectBtn');
  if (redetect) redetect.onclick = async () => {
    redetect.disabled = true;
    const old = redetect.textContent;
    redetect.textContent = '检测中…';
    try {
      const r = await API.detect_proxy_now();
      await refreshNetworkStatus(true);
      if (r && r.found) toast('已连接代理 ' + String(r.found).replace(/^https?:\/\//, ''), 'ok');
      else toast('未发现可用代理端口，Bangumi 将不可用', '');
    } catch (e) {
      toast('检测失败：' + ((e && e.message) || e), 'err');
    } finally {
      redetect.disabled = false;
      redetect.textContent = old || '重新检测';
    }
  };
  const saveProxy = $('proxySaveBtn');
  if (saveProxy) saveProxy.onclick = async () => {
    const r = await API.set_manual_proxy(($('proxyInput') || {}).value || '');
    if (r && r.ok) { toast('代理设置已保存', 'ok'); await refreshNetworkStatus(true); }
    else toast((r && r.msg) || '保存失败', 'err');
  };

  // v3.4 Bangumi 个人访问令牌
  if ($('bgmTokenSaveBtn')) $('bgmTokenSaveBtn').onclick = async () => {
    const tok = ($('bgmTokenInput') || {}).value || '';
    try {
      const r = await API.set_bgm_token(tok);
      if (!r || !r.ok) return toast((r && r.msg) || '保存失败', 'err');
      setBgmTokenUI(!!r.configured);
      toast(r.configured ? 'Bangumi 令牌已保存' : 'Bangumi 令牌已清除', 'ok');
    } catch (e) { toast('保存失败：' + ((e && e.message) || e), 'err'); }
  };
  if ($('bgmTokenVerifyBtn')) $('bgmTokenVerifyBtn').onclick = async () => {
    if (offlineMode) return toast('离线模式下无法验证', 'err');
    const btn = $('bgmTokenVerifyBtn');
    const typed = (($('bgmTokenInput') || {}).value || '').trim();
    btn.disabled = true;
    try {
      const r = await API.verify_bgm_token(typed || null);
      if (r && r.ok) {
        setBgmTokenUI(true, true);
        toast(`令牌有效${r.username ? '：' + r.username : ''}`, 'ok');
      } else toast((r && r.msg) || '验证失败', 'err');
    } catch (e) { toast('验证失败：' + ((e && e.message) || e), 'err'); }
    finally { btn.disabled = false; }
  };

  // v3.9：只用应用内窗口登录，不再调用系统浏览器
  if ($('bgmLoginBtn')) $('bgmLoginBtn').onclick = () => startBgmLogin();
  if ($('bgmCancelBtn')) $('bgmCancelBtn').onclick = cancelBgmLogin;
  if ($('bgmLogoutBtn')) $('bgmLogoutBtn').onclick = async () => {
    stopBgmWait();
    try {
      await API.set_bgm_token('');
      setBgmTokenUI(false);
      if ($('bgmTokenInput')) $('bgmTokenInput').value = '';
      toast('已退出 Bangumi 登录', 'ok');
    } catch (e) { toast('退出失败：' + ((e && e.message) || e), 'err'); }
  };
  // 后端推来的授权结果（与轮询互为兜底，统一走 finishBgmLogin）
  window.addEventListener('bgm-oauth-result', e => finishBgmLogin(e.detail || {}));

  // v1.3 标签 / 评分 / 导出
  $('addTagBtn').onclick = addNewTag;
  $('newTagName').onkeydown = e => { if (e.key === 'Enter') addNewTag(); };
  $('tagModalDone').onclick = () => {
    hide('tagModal');
    // 编辑弹窗开着时，同步刷新其标签选择器（保留当前勾选）
    const eOpened = $('editModal') && $('editModal').style.display === 'flex';
    if (eOpened) renderTagPicker('eTagPicker', pickedTags('eTagPicker').split(',').filter(Boolean));
  };
  $('eManageTagsBtn').onclick = openTagModal;
  $('saveReviewBtn').onclick = saveReview;
  $('exportReviewsBtn').onclick = async () => {
    const r = await API.export_reviews();
    if (r.ok) toast('评价汇总已导出到 SynthKeep_Data/评价汇总.txt', 'ok');
    else toast(r.msg || '导出失败', 'err');
  };

  // 事件委托：分组列表
  $('groupList').onclick = e => {
    // v3.15：点折叠箭头只切换展开/收起，不触发分组筛选
    const fold = e.target.closest('[data-fold]');
    if (fold) {
      e.stopPropagation();
      const key = fold.dataset.fold;
      if (collapsedGroups.has(key)) collapsedGroups.delete(key);
      else collapsedGroups.add(key);
      saveCollapsedGroups();
      renderGroups();
      return;
    }
    const tool = e.target.closest('[data-gact]');
    if (tool) {
      e.stopPropagation();
      const gid = tool.dataset.gid;
      const g = groups.find(x => x.id === gid);
      if (tool.dataset.gact === 'rename') openGroupModal('rename', gid, g?.name);
      else if (tool.dataset.gact === 'del') askDeleteGroup(gid, g?.name);
      return;
    }
    const item = e.target.closest('.group-item');
    if (item) setQuickGroup(item.dataset.gid);
  };

  // v1.9 批量选择 / 删除 / 自动化管理
  $('selectModeBtn').onclick = () => { if (selectMode) exitSelectMode(); else enterSelectMode(); };
  $('bulkExitBtn').onclick = exitSelectMode;
  $('selectAllChk').onchange = e => {
    const list = visibleGames();
    if (e.target.checked) list.forEach(g => selected.add(g.id));
    else selected.clear();
    render();
    updateBulkBar();
  };
  // v3.1 分组管理（一级 + 二级联动）
  if ($('bulkGroupBtn')) $('bulkGroupBtn').onclick = openBulkGroup;
  if ($('bulkGroupL1')) $('bulkGroupL1').onchange = () => fillBulkGroupL2($('bulkGroupL1').value);
  if ($('bulkGroupOk')) $('bulkGroupOk').onclick = applyBulkGroup;
  // v3.15 批量同步资料
  if ($('bulkSyncBtn')) $('bulkSyncBtn').onclick = () => syncGames([...selected]);
  if ($('syncCloseBtn')) $('syncCloseBtn').onclick = () => hide('syncModal');

  // v3.1 标签管理（新建 / 选择 / 当前标签删除 / 添加·删除·替换）
  if ($('bulkTagBtn')) $('bulkTagBtn').onclick = openBulkTag;
  if ($('bulkTagModes')) $('bulkTagModes').addEventListener('click', e => {
    const b = e.target.closest('.bm-mode');
    if (b) setBulkTagMode(b.dataset.mode);
  });
  if ($('bulkNewTagBtn')) $('bulkNewTagBtn').onclick = addBulkNewTag;
  if ($('bulkNewTagInput')) $('bulkNewTagInput').onkeydown = e => {
    if (e.key === 'Enter') { e.preventDefault(); addBulkNewTag(); }
  };
  if ($('bulkTagOk')) $('bulkTagOk').onclick = applyBulkTag;

  // v3.1 应用内确认弹窗
  if ($('appConfirmOk')) $('appConfirmOk').onclick = () => closeAppConfirm(true);
  if ($('appConfirmCancel')) $('appConfirmCancel').onclick = () => closeAppConfirm(false);
  $('bulkDelBtn').onclick = () => openDeleteModal([...selected]);

  $('delFilesChk').onchange = e => {
    const on = e.target.checked;
    $('delWarn').style.display = on ? 'block' : 'none';
    $('delOkBtn').textContent = on ? '删除记录和文件' : '仅删除记录';
  };
  $('delCancelBtn').onclick = () => hide('deleteModal');
  $('delOkBtn').onclick = doDeleteConfirm;

  if ($('autoManageBtn')) $('autoManageBtn').onclick = openAutoModal;
  if ($('autoDetectBtn')) $('autoDetectBtn').onclick = autoDetectUnknown;
  document.querySelectorAll('#autoModes .auto-mode').forEach(b => {
    b.onclick = () => setAutoMode(b.dataset.mode);
  });
  $('autoStartBtn').onclick = runAutoAnalyze;
  $('autoStopBtn').onclick = stopAutoAnalyze;
  $('autoApplyBtn').onclick = applyAutoResult;
  $('autoCancelBtn').onclick = () => hide('autoModal');
  $('autoResult').addEventListener('change', e => {
    const cb = e.target.closest('.auto-off');
    if (!cb || !autoProposals) return;
    const p = autoProposals.find(x => x.id === cb.dataset.id);
    if (p) p._off = !cb.checked;
  });

  // 选择模式：勾选框变化
  document.addEventListener('change', e => {
    const cb = e.target.closest('[data-pick]');
    if (cb) togglePick(cb.dataset.pick, cb.checked);
  });
  // 选择模式：点卡片任意位置切换选中（不触发卡片按钮）
  document.addEventListener('click', e => {
    if (!selectMode) return;
    if (e.target.closest('[data-pick]') || e.target.closest('[data-act]') || e.target.closest('.bulkbar')) return;
    const row = e.target.closest('.game-card, .list-row');
    if (row) togglePick(row.dataset.id);
  });

  // 事件委托：卡片按钮
  document.addEventListener('click', async e => {
    if (selectMode) return;                 // 选择模式下不响应启动/编辑等操作
    const btn = e.target.closest('[data-act]');
    if (!btn) return;
    const row = btn.closest('[data-id]');
    if (!row) return;
    const gid = row.dataset.id;
    const act = btn.dataset.act;
    if (act === 'play') doLaunch(gid);
    else if (act === 'review') openReview(gid);
    else if (act === 'save') openSave(gid);
    else if (act === 'edit') openEdit(gid);
    else if (act === 'del') askDelete(gid);
  });

  // v2.9 游戏详情弹窗：点卡片/列表行打开
  document.addEventListener('click', e => {
    if (selectMode) return;
    // 详情弹窗底部操作
    const dact = e.target.closest('[data-detail-act]');
    if (dact && detailGid) {
      const act = dact.dataset.detailAct;
      if (act === 'play') doLaunch(detailGid);
      else if (act === 'review') openReview(detailGid);
      else if (act === 'save') openSaveBackup(detailGid);   // v1.5.4：存档与备份合并为一个入口
      else if (act === 'backup') openSaveBackup(detailGid);
      else if (act === 'edit') openEdit(detailGid);
      else if (act === 'sync') syncGames([detailGid], { detail: true });
      else if (act === 'del') askDelete(detailGid);
      return;
    }
    const row = e.target.closest('.game-card, .list-row');
    if (!row) return;
    if (e.target.closest('[data-act], [data-pick], button, input')) return;
    openDetail(row.dataset.id);
  });

  // 详情与右侧子弹窗组合尺寸变化时重新居中
  window.addEventListener('resize', () => {
    if (detailChildId) layoutDetailPair();
  });

  // v3.0：移除卡片拖拽（可用性差），改用「批量管理」弹窗调整分组与标签
}

/* ---------- 分组操作 ---------- */
function openGroupModal(mode, gid, name, parentId) {
  groupAction = { mode, gid, parentId: parentId || '' };
  let title = '重命名文件夹';
  if (mode === 'new') {
    const pd = parentId ? groupDepth(parentId) : -1;
    title = pd < 0 ? '新建一级文件夹' : pd === 0 ? '新建二级文件夹' : pd === 1 ? '新建三级文件夹' : '新建文件夹';
  }
  $('groupModalTitle').textContent = title;
  $('groupNameInput').value = name || '';
  show('groupModal');
  setTimeout(() => $('groupNameInput').focus(), 50);
}

async function saveGroup() {
  if (!groupAction) return;
  const name = $('groupNameInput').value.trim();
  if (!name) return toast('请输入文件夹名称', 'err');
  let r;
  if (groupAction.mode === 'new') r = await API.add_group(name, groupAction.parentId || '');
  else r = await API.rename_group(groupAction.gid, name);
  if (r.ok) {
    hide('groupModal');
    toast(groupAction.mode === 'new' ? '文件夹已创建' : '文件夹已重命名', 'ok');
    await refreshGroups();
    render();
  } else {
    toast(r.msg, 'err');
  }
}

function askDeleteGroup(gid, name) {
  showConfirm('删除文件夹', `确定删除文件夹「${name}」吗？\n它下面的子文件夹也会一起删除；游戏本身不会被删除，会回到「全部游戏」。`, async () => {
    const r = await API.delete_group(gid);
    if (r.ok) {
      toast('文件夹已删除', 'ok');
      await Promise.all([refreshGroups(), refreshGames()]);
      render();
    } else toast(r.msg, 'err');
  });
}

/* ---------- v2.9 分组文件夹编辑 ---------- */
function openGroupEdit(gid) {
  const g = groups.find(x => x.id === gid);
  if (!g) return;
  groupEditGid = gid;
  pendingGroupCover = '';
  clearGroupCoverFlag = false;
  $('gEditId').value = gid;
  $('gEditName').value = g.name || '';
  $('gEditName').disabled = false;
  const size = g.size || 'medium';
  document.querySelectorAll('#gEditSizeRow .folder-size-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.gsize === size));
  const src = g.cover || g.preview || '';
  setCoverPreview('gEditCover', src ? `/__file__/${src}` : '', '使用组内游戏封面');
  show('groupEditModal');
}

async function saveGroupEdit() {
  if (!groupEditGid) return;
  const sizeBtn = document.querySelector('#gEditSizeRow .folder-size-btn.active');
  const size = sizeBtn ? sizeBtn.dataset.gsize : 'medium';
  const name = $('gEditName').value.trim();
  const r = await API.update_group(groupEditGid, name, size);
  if (!r.ok) return toast(r.msg || '保存失败', 'err');
  if (pendingGroupCover) {
    const cr = await API.set_group_cover(groupEditGid, pendingGroupCover);
    if (!cr.ok) return toast(cr.msg || '封面上传失败', 'err');
  } else if (clearGroupCoverFlag) {
    await API.clear_group_cover(groupEditGid);
  }
  hide('groupEditModal');
  toast('文件夹已保存', 'ok');
  await refreshGroups();
  render();
}

/* ---------- 操作 ---------- */
async function saveGame() {
  const name = $('gName').value.trim();
  const exe = $('gExe').value.trim();
  if (!exe) return toast('请选择游戏程序','err');
  const runJp = $('gRunJp').checked;
  if (runJp && !(leInfo && leInfo.ok)) return toast('未检测到 Locale Emulator，请先在「设置 → 运行环境」检测或指定', 'err');
  const r = await API.add_game(
    name, exe, $('gArgs').value.trim(), pendingCover, true, $('gGroup').value,
    $('gRunAdmin').checked, runJp, $('gSavePath').value.trim()
  );
  if (r.ok) {
    await API.set_game_tags(r.game.id, pickedTags('gTagPicker'));
    hide('addModal'); toast('已添加到游戏库','ok');
    await Promise.all([refreshGames(), refreshGroups(), refreshTags()]);
    render();
  } else toast(r.msg,'err');
}

function resetAddForm() {
  $('gName').value=''; $('gExe').value=''; $('gArgs').value='';
  $('gRunAdmin').checked=false; $('gRunJp').checked=false; $('gSavePath').value='';
  pendingCover=''; setPreview('coverPreview','');
  setFileName('coverFileName', '');
  $('gGroup').innerHTML = groupOptions(activeGroup !== '__all__' ? activeGroup : '');
  renderTagPicker('gTagPicker', []);
}

/* v3.18：编辑弹窗里识别「工具 exe」（FileChecker / 存档工具 / 引擎设置等），给用户提醒 */
const TOOL_EXE_HINTS = new Set([
  'filechecker', 'filecheck', 'opensavefolder', 'savefolder', 'savedata',
  'エンジン設定', 'エンジン設定ツール', '发动机设定', 'enginesettings',
  'ファイル破損チェックツール', '文件损坏检查工具',
  'alpharomdie', '-alpharomdie', 'bootmenu', 'vcredist', 'dxsetup', 'directx',
]);
function exeStem(p) {
  const s = String(p || '').replace(/\\/g, '/');
  const f = s.split('/').pop() || '';
  return f.replace(/\.exe$/i, '').trim().toLowerCase();
}
function checkExeWarn() {
  const el = $('eExeWarn');
  if (!el) return;
  const stem = exeStem($('eExe').value);
  if (stem && TOOL_EXE_HINTS.has(stem)) {
    el.textContent = '⚠ 这看起来是工具 / 校验程序，不是游戏本体。请改选真正的游戏主程序，或删除该条目。';
    el.style.display = 'block';
  } else {
    el.style.display = 'none';
  }
}

function openEdit(gid) {
  const g = games.find(x=>x.id===gid);
  if(!g) return;
  $('eId').value=g.id; $('eName').value=g.name; $('eNameOrig').value=g.name_orig||''; $('eExe').value=g.exe; $('eArgs').value=g.args||'';
  $('eRunAdmin').checked=!!g.run_as_admin;
  $('eRunJp').checked=!!g.run_japanese;
  renderLE();   // 刷新弹窗内的 LE 提示行
  $('eSavePath').value=g.save_path||'';
  if ($('eSummary')) $('eSummary').value = g.summary || '';   // v4.6.4 游戏简介可编辑
  $('eGroup').innerHTML = groupOptions(g.group_id);
  renderTagPicker('eTagPicker', g.tags || []);
  editCover='';
  // 已存在的封面走本地 HTTP 静态服务，可直接预览
  setCoverPreview('eCoverPreview', g.cover ? `/__file__/${g.cover}` : '');
  setFileName('eCoverFileName', g.cover ? '当前封面：已设置' : '当前无封面');
  show('editModal');
  checkExeWarn();
  if (detailIsOpen()) setDetailChild('editModal');
}

async function saveEdit() {
  // pywebview 桥接按位置参数调用，必须逐个传参（不能传对象）
  const runJp = $('eRunJp').checked;
  if (runJp && !(leInfo && leInfo.ok)) return toast('未检测到 Locale Emulator，请先在「设置 → 运行环境」检测或指定', 'err');
  const r = await API.update_game(
    $('eId').value,
    $('eName').value.trim(),
    $('eExe').value.trim(),
    $('eArgs').value.trim(),
    $('eGroup').value,
    $('eRunAdmin').checked,
    runJp,
    $('eSavePath').value.trim(),
    $('eNameOrig').value.trim(),
    null,   // developer：编辑弹窗不提供修改，传 null 表示不改动
    $('eSummary') ? $('eSummary').value.trim() : null   // v4.6.4 游戏简介
  );
  if(!r.ok) return toast(r.msg,'err');
  await API.set_game_tags($('eId').value, pickedTags('eTagPicker'));
  if(editCover) await API.set_cover($('eId').value, editCover);
  hide('editModal'); toast('已保存','ok');
  await Promise.all([refreshGames(), refreshGroups(), refreshTags()]);
  render();
  if (detailGid) openDetail(detailGid);
}

async function doLaunch(gid) {
  if (running[gid]) {
    showConfirm('结束计时', '确定结束这款游戏的时长记录吗？（不会关闭游戏本身）', async () => {
      const r = await API.stop_tracking(gid);
      if(r.ok){ toast('已结束记录','ok'); await refreshGames(); if (detailGid === gid) openDetail(gid); }
      else toast(r.msg,'err');
    });
    return;
  }
  const r = await API.launch_game(gid);
  // v4.9.5：启动成功后自动关掉详情弹窗，不再挡在游戏前面
  if(r.ok){ toast('游戏已启动，开始计时','ok'); await refreshGames(); if (detailIsOpen() && detailGid === gid) closeDetail(); }
  else toast(r.msg,'err');
}

async function openSave(gid) {
  const r = await API.open_save_path(gid);
  if(!r.ok) toast(r.msg, 'err');
}

/* ---------- v1.4.0 存档备份管理 ---------- */
let saveBackupGid = null;
async function openSaveBackup(gid) {
  saveBackupGid = gid;
  const g = games.find(x => x.id === gid);
  if ($('saveModalGame')) $('saveModalGame').textContent = (g && g.name) || gid;
  // v1.4.6：弹窗不堆叠——打开备份窗时自动关掉详情窗（关闭备份窗不回弹），
  // 且备份窗层级高于详情窗，避免被盖在下面。
  const dm = $('detailModal');
  if (dm && dm.style.display !== 'none') dm.style.display = 'none';
  // 回填设置开关
  try {
    const s = await API.get_settings();
    if ($('autoBackupChk')) $('autoBackupChk').checked = !!s.auto_backup_save;
    if ($('maxSaveBackups')) $('maxSaveBackups').value = s.max_save_backups || 10;
  } catch (e) {}
  if ($('saveModal')) $('saveModal').style.display = 'flex';
  updateSavePathNow((g && g.save_path) || '');
  $('saveScanList').style.display = 'none';
  await renderSaveList();
}

// v1.4.6：备份窗顶部的当前存档目录展示
function updateSavePathNow(p) {
  const el = $('savePathNow'); if (!el) return;
  el.textContent = p ? ('存档目录：' + p) : '存档目录：未设置（点右边按钮自动扫描）';
}

async function renderSaveList() {
  const box = $('saveList'); if (!box || !saveBackupGid) return;
  box.innerHTML = '<p class="hint">读取中…</p>';
  try {
    const r = await API.list_saves(saveBackupGid);
    const list = (r && r.saves) || [];
    if (!list.length) {
      box.innerHTML = '<p class="hint">还没有备份。先在「编辑游戏」里设置存档位置，再点「立即备份」。</p>';
      return;
    }
    box.innerHTML = list.map(s => {
      const t = new Date((s.time || 0) * 1000);
      const ts = isNaN(t.getTime()) ? '-' : t.toLocaleString('zh-CN', {hour12:false});
      const kb = Math.round((s.size || 0) / 1024);
      return `<div class="save-item${s.pinned ? ' pinned' : ''}" data-save="${esc(s.id)}">
        <div class="save-info">
          <div class="save-time">${esc(ts)} ${s.pinned ? '<span class="save-pin">已锁定</span>' : ''}</div>
          <div class="save-meta">${esc(s.note || (s.manual ? '手动备份' : '自动备份'))} · ${s.files || 0} 个文件 · ${kb} KB${s.exists === false ? ' · <span style="color:var(--danger)">文件缺失</span>' : ''}</div>
        </div>
        <div class="save-ops">
          <button class="mini-btn" data-save-op="restore" data-id="${esc(s.id)}">恢复</button>
          <button class="mini-btn" data-save-op="pin" data-id="${esc(s.id)}">${s.pinned ? '解锁' : '锁定'}</button>
          <button class="mini-btn danger" data-save-op="delete" data-id="${esc(s.id)}">删除</button>
        </div>
      </div>`;
    }).join('');
  } catch (e) {
    box.innerHTML = '<p class="hint" style="color:var(--danger)">读取失败：' + esc(String(e && e.message || e)) + '</p>';
  }
}

function bindSaveBackupEvents() {
  if ($('saveNowBtn')) $('saveNowBtn').onclick = async () => {
    if (!saveBackupGid) return;
    $('saveNowBtn').disabled = true;
    try {
      const r = await API.backup_save(saveBackupGid, '手动备份');
      toast(r.ok ? ('备份完成，' + r.files + ' 个文件') : (r.msg || '备份失败'), r.ok ? 'ok' : 'err');
      if (r.ok) await renderSaveList();
    } catch (e) { toast('备份失败：' + ((e && e.message) || e), 'err'); }
    finally { $('saveNowBtn').disabled = false; }
  };
  // v1.5.4：后并入「打开存档目录」——原来该功能是详情页独立按钮，与备份窗合并后
  // 挪到这里，避免「存档」和「备份」两个按钮各开一半功能。
  if ($('saveOpenDirBtn')) $('saveOpenDirBtn').onclick = () => {
    if (!saveBackupGid) return;
    openSave(saveBackupGid);
  };
  if ($('autoBackupChk')) $('autoBackupChk').onchange = async () => {
    try {
      const s = await API.get_settings();
      s.auto_backup_save = $('autoBackupChk').checked;
      await API.set_settings(s);
      toast(s.auto_backup_save ? '已开启退出自动备份' : '已关闭自动备份', 'ok');
    } catch (e) { toast('保存设置失败', 'err'); }
  };
  if ($('maxSaveBackups')) $('maxSaveBackups').onchange = async () => {
    try {
      const s = await API.get_settings();
      s.max_save_backups = parseInt($('maxSaveBackups').value, 10) || 10;
      await API.set_settings(s);
      toast('保留份数已保存', 'ok');
    } catch (e) {}
  };
  // v1.4.6：自动扫描存档目录——不再要求手动翻路径填进「编辑游戏」
  if ($('saveScanBtn')) $('saveScanBtn').onclick = async () => {
    if (!saveBackupGid) return;
    const btn = $('saveScanBtn'), box = $('saveScanList');
    btn.disabled = true; btn.textContent = '扫描中…';
    try {
      const r = await API.scan_save_dirs(saveBackupGid);
      if (!r || !r.ok) { toast((r && r.msg) || '扫描失败', 'err'); return; }
      updateSavePathNow(r.current);
      const dirs = r.dirs || [];
      if (!dirs.length) {
        box.style.display = '';
        box.innerHTML = '<p class="hint" style="padding:8px 12px">没扫到候选目录。这游戏的存档可能存到注册表指向的特殊位置，请手动在「编辑游戏 → 存档位置」里填。</p>';
        return;
      }
      box.style.display = '';
      box.innerHTML = dirs.map(d =>
        '<div class="save-item save-cand" data-savepath="' + esc(d.path) + '">' +
        '<div class="save-info"><div class="save-meta" style="white-space:normal">' + esc(d.path) +
        '</div><div class="save-pin" style="margin-left:0">' + esc(d.how) + '</div></div>' +
        '<button class="mini-btn" type="button">采用</button></div>').join('');
    } catch (e) { toast('扫描失败：' + ((e && e.message) || e), 'err'); }
    finally { btn.disabled = false; btn.textContent = '自动扫描存档目录'; }
  };
  if ($('saveScanList')) $('saveScanList').onclick = async e => {
    const item = e.target.closest('.save-cand'); if (!item || !saveBackupGid) return;
    const p = item.dataset.savepath;
    try {
      const r = await API.set_save_path(saveBackupGid, p);
      if (r && r.ok) {
        toast('存档目录已设置', 'ok');
        updateSavePathNow(p);
        const g = games.find(x => x.id === saveBackupGid);
        if (g) g.save_path = p;
        $('saveScanList').style.display = 'none';
      } else toast((r && r.msg) || '设置失败', 'err');
    } catch (err) { toast('设置失败：' + ((err && err.message) || err), 'err'); }
  };
  if ($('saveList')) $('saveList').onclick = async e => {
    const btn = e.target.closest('[data-save-op]'); if (!btn || !saveBackupGid) return;
    const op = btn.dataset.saveOp, id = btn.dataset.id;
    if (op === 'restore') {
      if (!confirm('确定恢复这份备份？比备份更新的存档会被保护、不会被覆盖。')) return;
      try {
        const r = await API.restore_save(saveBackupGid, id);
        toast(r.ok ? ('已恢复 ' + r.restored + ' 个文件') : (r.msg || '恢复失败'), r.ok ? 'ok' : 'err');
      } catch (err) { toast('恢复失败：' + ((err && err.message) || err), 'err'); }
    } else if (op === 'pin') {
      try {
        await API.toggle_save_pin(saveBackupGid, id);
        await renderSaveList();
      } catch (err) { toast('操作失败', 'err'); }
    } else if (op === 'delete') {
      if (!confirm('确定删除这份备份？此操作不可恢复。')) return;
      try {
        const r = await API.delete_save(saveBackupGid, id);
        toast(r.ok ? '已删除' : (r.msg || '删除失败'), r.ok ? 'ok' : 'err');
        if (r.ok) await renderSaveList();
      } catch (err) { toast('删除失败', 'err'); }
    }
  };
}

/* ---------- v1.9 删除：可选「只删记录」或「连文件夹一起删」 ---------- */
function askDelete(gid) { openDeleteModal([gid]); }

async function openDeleteModal(gids) {
  delTargets = gids.slice();
  const names = games.filter(g => gids.includes(g.id)).map(g => g.name);
  const multi = gids.length > 1;
  $('delTitle').textContent = multi ? `删除 ${gids.length} 款游戏` : '删除游戏';
  $('delMsg').textContent = multi
    ? `将从游戏库移除 ${gids.length} 款游戏：${names.slice(0, 3).join('、')}${names.length > 3 ? ' 等' : ''}。`
    : `将从游戏库移除「${names[0] || ''}」。`;
  $('delFilesChk').checked = false;
  $('delWarn').style.display = 'none';
  $('delOkBtn').textContent = '仅删除记录';
  $('delPaths').innerHTML = '<div>正在读取游戏目录…</div>';
  show('deleteModal');
  if (detailIsOpen()) setDetailChild('deleteModal');
  let items = [];
  try {
    const r = await API.preview_delete(gids);
    items = (r && r.items) || [];
  } catch (e) { items = []; }
  $('delPaths').innerHTML = items.length
    ? items.map(it => `<div>${esc(it.name)} → <code>${esc(it.root || '—')}</code>${
        it.can_delete ? '' : ` <span style="color:#e5534b">（${esc(it.reason || '不可删除')}）</span>`}</div>`).join('')
    : '<div>没有可显示的本地路径</div>';
  const canDel = items.some(it => it.can_delete);
  $('delFilesChk').disabled = !canDel;
  if (!canDel) $('delPaths').insertAdjacentHTML('beforeend',
    '<div style="margin-top:6px">这些记录没有定位到安全的游戏目录，只能删除记录。</div>');
}

async function doDeleteConfirm() {
  const delFiles = !!$('delFilesChk').checked;
  const btn = $('delOkBtn');
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = delFiles ? '正在删除文件…' : '删除中…';
  try {
    let okCount = 0, failed = [];
    if (delTargets.length === 1) {
      const r = await API.delete_game(delTargets[0], delFiles);
      if (r.ok) okCount = 1; else failed.push(r.msg || '删除失败');
    } else {
      const r = await API.bulk_delete(delTargets, delFiles);
      okCount = r.deleted || 0;
      failed = r.failed || [];
    }
    hide('deleteModal');
    // v3.18：被删游戏若正开着编辑 / 评价弹窗，一并关闭（此前只剩编辑弹窗挂在界面上）
    if (okCount) {
      const editId = $('eId') ? $('eId').value : '';
      if (editId && delTargets.includes(editId)) {
        hide('editModal');
        if (detailChildId === 'editModal') detailChildId = null;
      }
      if (delTargets.includes(detailGid)) closeDetail();
    }
    if (okCount) toast(delFiles ? `已删除 ${okCount} 款游戏及其文件` : `已删除 ${okCount} 条记录`, 'ok');
    if (failed.length) toast(`${failed.length} 款未能删除：${failed[0]}`, 'err');
    await Promise.all([refreshGames(), refreshGroups(), refreshTags(), loadPlayStats()]);
    if (selectMode) { delTargets.forEach(id => selected.delete(id)); }
    render();
    updateBulkBar();
  } catch (e) {
    toast('删除失败：' + ((e && e.message) || e), 'err');
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

/* ---------- v1.9 批量选择 ---------- */
function enterSelectMode() {
  selectMode = true;
  selected.clear();
  if ($('bulkBar')) $('bulkBar').style.display = 'flex';
  if ($('selectModeBtn')) $('selectModeBtn').classList.add('active');
  render();
  updateBulkBar();
}
function exitSelectMode() {
  selectMode = false;
  selected.clear();
  if ($('bulkBar')) $('bulkBar').style.display = 'none';
  if ($('selectModeBtn')) $('selectModeBtn').classList.remove('active');
  render();
  updateBulkBar();
}
function togglePick(gid, checked) {
  if (checked === undefined) checked = !selected.has(gid);
  if (checked) selected.add(gid); else selected.delete(gid);
  document.querySelectorAll(`[data-id="${gid}"]`).forEach(el => {
    el.classList.toggle('selected', checked);
    const cb = el.querySelector('[data-pick]');
    if (cb) cb.checked = checked;
  });
  updateBulkBar();
}
function updateBulkBar() {
  const n = selected.size;
  if ($('bulkCount')) $('bulkCount').textContent = `已选 ${n} 项`;
  ['bulkSyncBtn', 'bulkGroupBtn', 'bulkTagBtn', 'bulkDelBtn'].forEach(id => {
    const b = $(id); if (b) b.disabled = n === 0;
  });
  const all = $('selectAllChk');
  if (all) {
    const list = visibleGames();
    all.checked = list.length > 0 && list.every(g => selected.has(g.id));
    all.indeterminate = n > 0 && !all.checked;
  }
}

/* ---------- v3.1 应用内确认弹窗（替代原生 confirm，跟随主题） ---------- */
function appConfirm(msg, title) {
  return new Promise(resolve => {
    appConfirmResolve = resolve;
    if ($('appConfirmTitle')) $('appConfirmTitle').textContent = title || '确认';
    if ($('appConfirmMsg')) $('appConfirmMsg').textContent = msg || '';
    show('appConfirmModal');
  });
}
function closeAppConfirm(ok) {
  hide('appConfirmModal');
  const fn = appConfirmResolve;
  appConfirmResolve = null;
  if (fn) fn(!!ok);
}

/* ---------- v3.1 分组管理（一级 + 二级联动） ---------- */
function openBulkGroup() {
  if (!selected.size) return toast('请先选择游戏', 'err');
  // v5.2：移出分组一律清空归属 → 回到「全部游戏」（此前在分组内操作只会退回上一级）
  const noneLabel = '移出分组（回到全部游戏）';
  if ($('bulkGroupHint')) $('bulkGroupHint').textContent =
    `将把选中的 ${selected.size} 款游戏移动到以下分组。选「移出分组」会清空分组归属，回到全部游戏。`;
  const roots = groupChildren('').slice().sort((a, b) => a.name.localeCompare(b.name, 'zh'));
  if ($('bulkGroupL1')) {
    $('bulkGroupL1').innerHTML = '<option value="">不更改</option>' +
      `<option value="__none__">${esc(noneLabel)}</option>` +
      roots.map(g => `<option value="${g.id}">${esc(g.name)}</option>`).join('');
  }
  fillBulkGroupL2('');
  show('bulkGroupModal');
}

function fillBulkGroupL2(l1id) {
  const L2 = $('bulkGroupL2');
  if (!L2) return;
  if (!l1id || l1id === '__none__') {
    L2.innerHTML = '<option value="">跟随一级</option>';
    L2.disabled = true;
    return;
  }
  L2.disabled = false;
  const kids = groupChildren(l1id).filter(g => !g.is_tag)
    .sort((a, b) => a.name.localeCompare(b.name, 'zh'));
  L2.innerHTML = '<option value="">（仅一级分组）</option>' +
    kids.map(g => `<option value="${g.id}">${esc(g.name)}</option>`).join('');
}

async function applyBulkGroup() {
  const l1 = $('bulkGroupL1') ? $('bulkGroupL1').value : '';
  if (!l1) return toast('请选择目标分组（或选「移出分组」回到全部游戏）', 'err');
  // v5.2：__none__ = 移出所有分组 → 清空 group_id，游戏回到「全部游戏」
  const target = l1 === '__none__'
    ? ''
    : (($('bulkGroupL2') && $('bulkGroupL2').value) || l1);
  const r = await API.bulk_set_group([...selected], target);
  if (!r || !r.ok) return toast((r && r.msg) || '操作失败', 'err');
  hide('bulkGroupModal');
  toast(`已移动 ${r.count} 款游戏`, 'ok');
  await Promise.all([refreshGames(), refreshGroups()]);
  // v3.13：分组已经改完，这批游戏可能已不在当前视图里，直接结束选择模式
  exitSelectMode();
}

/* ---------- v3.1 标签管理 ---------- */
function bulkCommonTags() {
  const sel = games.filter(g => selected.has(g.id));
  if (!sel.length) return [];
  let common = new Set(sel[0].tags || []);
  for (const g of sel.slice(1)) {
    const s = new Set(g.tags || []);
    common = new Set([...common].filter(t => s.has(t)));
  }
  return [...common];
}

function openBulkTag() {
  if (!selected.size) return toast('请先选择游戏', 'err');
  if ($('bulkNewTagInput')) $('bulkNewTagInput').value = '';
  setBulkTagMode('add');
  renderTagPicker('bulkTagPicker', []);
  renderBulkCurTags();
  show('bulkTagModal');
}

function renderBulkCurTags() {
  const box = $('bulkCurTags');
  if (!box) return;
  const ids = bulkCommonTags();
  const tags = ids.map(tid => allTags.find(t => t.id === tid)).filter(Boolean);
  if (!tags.length) {
    box.innerHTML = '<span class="cur-tags-empty">这些游戏暂无共同标签</span>';
    return;
  }
  box.innerHTML = tags.map(t => {
    const c = esc(t.color || tagColor(t.name));
    return `<span class="cur-tag" style="border-color:${c};color:${c}">
      <span class="cur-tag-n">${esc(t.name)}</span>
      <button type="button" class="cur-tag-x" data-rmtag="${t.id}" title="从这些游戏上移除">×</button>
    </span>`;
  }).join('');
  box.querySelectorAll('[data-rmtag]').forEach(btn => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        const r = await API.bulk_update([...selected], null, [], [btn.dataset.rmtag], null);
        if (!r || !r.ok) return toast((r && r.msg) || '移除失败', 'err');
        await refreshGames();
        render();
        renderBulkCurTags();
        toast('已移除标签', 'ok');
      } catch (e) {
        toast('移除失败：' + ((e && e.message) || e), 'err');
      } finally {
        btn.disabled = false;
      }
    };
  });
}

function setBulkTagMode(mode) {
  bulkTagMode = mode;
  document.querySelectorAll('#bulkTagModes .bm-mode')
    .forEach(b => b.classList.toggle('active', b.dataset.mode === mode));
  const hint = $('bulkTagHint');
  if (hint) hint.textContent =
    mode === 'add' ? `勾选要追加到选中 ${selected.size} 款游戏的标签（不清除已有标签）。`
    : mode === 'remove' ? `勾选的标签将从选中 ${selected.size} 款游戏上移除。`
    : `选中 ${selected.size} 款游戏的全部标签将被替换为勾选项（不勾选则清空标签）。`;
}

async function addBulkNewTag() {
  const inp = $('bulkNewTagInput');
  const name = (inp && inp.value || '').trim();
  if (!name) return toast('请输入标签名', 'err');
  const exist = allTags.find(t => t.name === name);
  if (exist) {
    const chip = document.querySelector(`#bulkTagPicker [data-tid="${exist.id}"]`);
    if (chip && !chip.classList.contains('checked')) chip.click();
    if (inp) inp.value = '';
    return toast('标签已存在，已为你勾选', 'ok');
  }
  const color = TAG_PALETTE[allTags.length % TAG_PALETTE.length];
  const r = await API.add_tag(name, color);
  if (!r || !r.ok) return toast((r && r.msg) || '新建失败', 'err');
  await refreshTags();
  const sel = pickedTags('bulkTagPicker').split(',').filter(Boolean);
  const nid = r.tag && r.tag.id;
  if (nid && !sel.includes(nid)) sel.push(nid);
  renderTagPicker('bulkTagPicker', sel);
  if (inp) inp.value = '';
  toast('已新建标签并勾选', 'ok');
}

async function applyBulkTag() {
  const picked = pickedTags('bulkTagPicker').split(',').filter(Boolean);
  if (bulkTagMode !== 'replace' && !picked.length) return toast('请至少选择一个标签', 'err');
  const add = bulkTagMode === 'add' ? picked : [];
  const rem = bulkTagMode === 'remove' ? picked : [];
  const rep = bulkTagMode === 'replace' ? picked : null;
  const r = await API.bulk_update([...selected], null, add, rem, rep);
  if (!r || !r.ok) return toast((r && r.msg) || '操作失败', 'err');
  hide('bulkTagModal');
  toast(`已更新 ${r.count} 款游戏的标签`, 'ok');
  await Promise.all([refreshGames(), refreshTags()]);
  render();
}

/* ---------- v1.9 自动化管理 ---------- */
function setAutoProgress(pct, msg) {
  const bar = $('autoProgress'), st = $('autoStage');
  if (bar) bar.style.width = Math.max(0, Math.min(100, pct || 0)) + '%';
  if (st && msg) st.textContent = msg;
}

/* v3.16 资料补全强制第一步：缺资料且本次会话没跑过 meta 时，除 meta 外的模式全部置灰 */
function missingMetaCount() {
  // v4.6.4：统一走 isMetaMissing（中文名+原名+开发商+BGM评分齐全即算完整，不要求简介）
  return games.filter(isMetaMissing).length;
}
/* v4.1：容差判定。此前只要还剩 1 款冷门作品查不到资料就判「没做第一步」，
   用户明明补过整库、重启后又被要求重跑。现在：
   - 缺失量 ≤ max(8, 总数 15%) → 视为资料已就绪（冷门作品放弃即可）；
     15% 是按实际库调的：232 款里有 31 款（13.4%）查不到，5% 的阈值会一直拦住；
   - 本机跑过一次且成功 → 永久记住（localStorage），重启不再拦。 */
function metaStepNeeded() {
  const total = games.length;
  if (!total) return false;
  const missing = missingMetaCount();
  if (!missing) return false;
  if (metaStepDone) return false;
  return missing > Math.max(8, Math.ceil(total * 0.15));
}
function updateAutoModeLock() {
  const missing = missingMetaCount();
  const unlocked = !metaStepNeeded();
  document.querySelectorAll('#autoModes .auto-mode').forEach(b => {
    if (b.dataset.mode === 'meta') return;
    b.classList.toggle('locked', !unlocked);
    b.disabled = !unlocked;
    if (!unlocked) b.classList.remove('active');
  });
  const hint = $('autoLockHint');
  if (hint) {
    hint.style.display = unlocked ? 'none' : 'block';
    hint.textContent = unlocked
      ? ''
      : `还有 ${missing} 款游戏缺少资料（原名 / 简介），要先执行一次「添加游戏资料」才能解锁后续步骤。冷门作品查不到属正常，跑过一次即可`;
  }
  // 当前选中的模式被锁时，回落到 meta
  if (!unlocked && autoMode !== 'meta') setAutoMode('meta');
  return unlocked;
}

/* v3.17：未登录 Bangumi 时，资料分析页显示提示（R18 条目详情接口会 404） */
async function refreshBgmLoginHint() {
  const el = $('autoBgmLoginHint');   // v4.5：指向自动化弹窗专属提示，不与设置页共用 id
  if (!el) return;
  try {
    const st = (API && API.bgm_status) ? await API.bgm_status() : null;
    if (st && st.ok && !st.logged_in) {
      el.innerHTML = st.expired
        ? '⚠ 登录已过期：R18 条目的简介 / 评分 / 标签可能获取不到。请到「高级设置 → Bangumi 账号」重新登录后再补资料。'
        : '⚠ 未登录 Bangumi 账户：R18 条目的简介 / 评分 / 标签可能获取不到（未登录时详情接口返回 404）。建议先到「高级设置 → Bangumi 账号」登录，补资料会更完整。';
      el.style.display = 'block';
    } else {
      el.style.display = 'none';
    }
  } catch (_) {
    el.style.display = 'none';
  }
}

function setAutoMode(mode) {
  // v3.16 资料未补全时，除 meta 外的模式处于锁定状态
  const btn = document.querySelector(`#autoModes .auto-mode[data-mode="${mode}"]`);
  if (btn && btn.disabled) { toast('请先执行「添加游戏资料」，资料正确后才能进行这一步', 'err'); return; }
  autoMode = mode;
  document.querySelectorAll('#autoModes .auto-mode').forEach(b => {
    b.classList.toggle('active', b.dataset.mode === mode);
  });
  autoProposals = null;
  $('autoResult').innerHTML = '';
  $('autoApplyBtn').style.display = 'none';
  $('autoStartBtn').style.display = '';
  const stopBtn = $('autoStopBtn');
  if (stopBtn) { stopBtn.style.display = 'none'; stopBtn.disabled = false; stopBtn.textContent = '停止分析'; }
  $('autoStage').textContent = '';
}

async function runAutoAnalyze() {
  // v3.18：移除「仅处理选中的游戏」——自动化管理一律处理整个游戏库
  const gids = null;
  const btn = $('autoStartBtn'), stopBtn = $('autoStopBtn');
  btn.disabled = true;
  btn.textContent = '分析中…';
  if (stopBtn) { stopBtn.style.display = ''; stopBtn.disabled = false; stopBtn.textContent = '停止分析'; }
  $('autoProgressWrap').style.display = 'block';
  $('autoResult').innerHTML = '';
  $('autoApplyBtn').style.display = 'none';
  setAutoProgress(2, '正在连接资料库…');
  try {
    const r = autoMode === 'collections'
      ? await API.import_bgm_collections(false)
      : await API.auto_organize(autoMode, gids, 10, false);
    // v3.11：账户导入是「一次拉取全部收藏再本地匹配」，选中的范围在前端收窄
    if (r && r.ok && autoMode === 'collections' && gids) {
      const keepSet = new Set(gids);
      r.proposals = (r.proposals || []).filter(p => keepSet.has(p.id));
    }
    // v2.6.4：用户点了「停止分析」
    if (r && r.cancelled) {
      setAutoProgress(0, '已停止分析');
      $('autoStage').textContent = '已停止分析';
      toast('已停止分析');
      return;
    }
    if (!r || !r.ok) {
      setAutoProgress(0, (r && r.msg) || '分析失败');
      toast((r && r.msg) || '分析失败', 'err');
      return;
    }
    autoProposals = r.proposals || [];
    renderAutoResult(r);
    const usable = autoProposals.filter(p => !p.skip).length;
    if (usable) {
      $('autoApplyBtn').style.display = '';
      $('autoStartBtn').style.display = 'none';
    }
  } catch (e) {
    setAutoProgress(0, '分析失败：' + ((e && e.message) || e));
    toast('分析失败：' + ((e && e.message) || e), 'err');
  } finally {
    btn.disabled = false;
    btn.textContent = '开始分析';
    if (stopBtn) stopBtn.style.display = 'none';
  }
}

/* v2.6.4：停止分析 —— 通知后端中断，正在进行的网络请求会在当前批次结束后收尾 */
async function stopAutoAnalyze() {
  const stopBtn = $('autoStopBtn');
  if (stopBtn) { stopBtn.disabled = true; stopBtn.textContent = '正在停止…'; }
  setAutoProgress(0, '正在停止…');
  try {
    if (API && API.cancel_auto_organize) await API.cancel_auto_organize();
  } catch (e) { /* 忽略：后端可能已返回 */ }
}

function renderAutoResult(r) {
  const ps = r.proposals || [];
  const skipped = ps.filter(p => p.skip).length;
  const failed = (r.failed || []).length;
  $('autoResult').innerHTML = ps.map(p => {
    let val;
    if (autoMode === 'tags') val = (p.tags || []).join('、');
    else if (autoMode === 'meta') {
      const bits = [];
      if (p.name_orig) bits.push(`原名：${p.name_orig}`);
      if (p.bgm_rating !== null && p.bgm_rating !== undefined) bits.push(`Bangumi ${Number(p.bgm_rating).toFixed(1)}`);
      if (p.summary) bits.push(`简介：${p.summary_source || '已获取'}`);
      if (p.cover_url) bits.push(p.has_cover ? '封面已有，跳过' : '下载封面');
      val = bits.join(' ｜ ');
    } else if (autoMode === 'collections') {
      const bits = [];
      const si = statusInfo(p.status);
      if (si) bits.push(si.label);
      if (p.rate !== null && p.rate !== undefined) bits.push(`我的评分 ${Number(p.rate).toFixed(1)}`);
      if ((p.tags || []).length) bits.push(`标签 ${p.tags.length} 个`);
      if (p.comment) bits.push('有评价');
      val = bits.join(' ｜ ');
    } else val = p.category || '';
    const srcTxt = autoMode === 'meta'
      ? (p.meta_source || '')
      : autoMode === 'collections'
        ? 'Bangumi 账户'
        : [...(p.sources || []), p.local_pc].filter(Boolean).join(' / ');
    return `<label class="auto-row${p.skip ? ' skip' : ''}">
      <input type="checkbox" class="auto-off" data-id="${p.id}"${p.skip ? ' disabled' : ' checked'}>
      <span class="an">${esc(p.name)}</span>
      <span class="ac">${esc(val) || '资料不足'}</span>
      <span class="srcs">${esc(srcTxt)}</span>
    </label>`;
  }).join('') || '<p class="hint">没有分析结果</p>';
  if (autoMode === 'collections') {
    const acc = r.account_total || r.total_collections || 0;
    setAutoProgress(100, `账户共 ${acc} 条游戏收藏，匹配本地 ${ps.length} 款`
      + (r.note ? `（${r.note}）` : ''));
  } else {
    setAutoProgress(100, `共 ${ps.length} 款：可应用 ${ps.length - skipped} 款，跳过 ${skipped} 款${failed ? `，失败 ${failed} 款` : ''}`);
  }
}

async function applyAutoResult() {
  if (!autoProposals || !autoProposals.length) return;
  // v3.13：不再用白名单挑选字段 —— 之前漏了 developer / name_cn，
  // 预览里明明抓到了开发商，应用时却整包丢掉，导致库里一个开发商都没有。
  const keep = autoProposals.filter(p => !p.skip && !p._off)
    .map(p => {
      const o = Object.assign({}, p, { skip: false });
      delete o._off;
      return o;
    });
  if (!keep.length) return toast('没有可应用的项', 'err');
  const btn = $('autoApplyBtn');
  btn.disabled = true;
  btn.textContent = '应用中…';
  try {
    // v3.11：账户数据导入走专用接口（预览里取消勾选的项不写入）
    const r = autoMode === 'collections'
      ? await API.import_bgm_collections(true, keep.map(p => p.id))
      : await API.apply_auto_plan(autoMode, keep);
    if (r && r.ok) {
      const created = (r.created_groups || []).length;
      const what = autoMode === 'meta' ? '已补全' : (autoMode === 'collections' ? '已导入' : '已应用');
      const tagTxt = r.created_tags ? `，新建标签 ${r.created_tags} 个` : '';
      toast(`${what} ${r.applied} 款${created ? `，新建分组 ${created} 个` : ''}${tagTxt}`, 'ok');
      hide('autoModal');
      await Promise.all([refreshGames(), refreshGroups(), refreshTags()]);
      render();
      updateBulkBar();
      // v3.16 第一步完成后重新评估：资料全齐则解锁后续模式
      if (autoMode === 'meta') {
        markMetaStepDone();
        const still = missingMetaCount();
        if (still === 0) toast('资料已全部就绪，分组 / 标签 / 账户数据步骤已解锁', 'ok');
        else toast(`仍有 ${still} 款游戏未匹配到资料（多为冷门作品），后续步骤已解锁`, 'ok');
      }
    } else {
      toast((r && r.msg) || '应用失败', 'err');
    }
  } catch (e) {
    toast('应用失败：' + ((e && e.message) || e), 'err');
  } finally {
    btn.disabled = false;
    btn.textContent = '应用结果';
  }
}

/* ==================== v3.15 单游戏 / 批量同步资料 ==================== */
/* v4.3.1：count 是「11/23」这类纯数字进度，显示在进度条右侧（替代原「同步资料 11/23」） */
function setSyncProgress(pct, msg, count) {
  const bar = $('syncProgress'), st = $('syncStage'), cnt = $('syncCount');
  if (bar) bar.style.width = Math.max(0, Math.min(100, pct || 0)) + '%';
  if (st) st.textContent = msg || '';
  if (cnt) cnt.textContent = count || '';
}

/* gids 为空数组时同步当前详情弹窗的游戏；传数组则批量同步 */
async function syncGames(gids, opts) {
  if (syncing) { toast('正在同步中，请稍候'); return; }
  const list = (gids && gids.length) ? gids : (detailGid ? [detailGid] : []);
  if (!list.length) { toast('没有可同步的游戏', 'err'); return; }
  const single = list.length === 1;
  const detect = !!(opts && opts.autoDetect);
  syncing = true;
  // v4.3.7：所有同步场景统一用「分析资料」文案——它本质就是重新分析并补齐资料，
  // 此前只有未知游戏的自动检测叫「分析」，从列表/批量/详情点进来仍显示「同步资料」，
  // 同一个弹窗两套说法，用户看到的正是这一处漏改。
  const titleEl = $('syncTitle');
  if (titleEl) titleEl.textContent = '分析资料';
  const subtitle = $('syncSubtitle');
  if (subtitle) subtitle.textContent = detect
    ? (single ? '正在分析该游戏的资料…'
              : `正在分析 ${list.length} 款游戏的资料，补齐的将自动归入「全部游戏」…`)
    : (single ? '正在分析该游戏的联网资料与账户数据…'
              : `正在分析 ${list.length} 款游戏的联网资料与账户数据…`);
  setSyncProgress(2, '正在连接资料库…');
  const closeBtn = $('syncCloseBtn');
  if (closeBtn) closeBtn.style.display = 'none';
  show('syncModal');
  try {
    const r = await API.sync_games(list, 8);
    if (r && r.ok) {
      const acc = r.account_msg || '';
      const doneMsg = detect
        ? `分析完成：${r.meta_updated || 0} 款资料已补齐，补齐的已归入「全部游戏」` + (acc ? `，${acc}` : '')
        : `分析完成：联网资料已更新（原名 / 译名 / 评分 / 简介 / 开发商 / 封面）${r.meta_updated ? `，涉及 ${r.meta_updated} 款` : ''}` + (acc ? `，${acc}` : '');
      setSyncProgress(100, doneMsg);
      // v3.16 同步同样完成了资料修正，视为第一步已做
      markMetaStepDone();
      await Promise.all([refreshGames(), refreshGroups(), refreshTags()]);
      render();
      updateBulkBar();
      // 单游戏同步后刷新详情弹窗，让新资料立即可见
      if (single && detailGid && (opts && opts.detail)) openDetail(detailGid);
      if (closeBtn) closeBtn.style.display = '';
    } else {
      setSyncProgress(0, (r && r.msg) || '同步失败');
      toast((r && r.msg) || '同步失败', 'err');
      if (closeBtn) closeBtn.style.display = '';
    }
  } catch (e) {
    setSyncProgress(0, '同步失败：' + ((e && e.message) || e));
    toast('同步失败：' + ((e && e.message) || e), 'err');
    if (closeBtn) closeBtn.style.display = '';
  } finally {
    syncing = false;
  }
}

/* v4.3：未知游戏的「自动检测」——重抓这批游戏的资料，补齐的自然离开未知目录 */
async function autoDetectUnknown() {
  if (syncing) return;   // v4.5：已有同步在跑时不重复触发，也避免误报「检测完成 0 款」
  const list = unknownGames();
  if (!list.length) return toast('未知游戏里没有待检测的游戏', 'ok');
  const before = list.length;
  await syncGames(list.map(g => g.id), { autoDetect: true });
  const left = unknownGames().length;
  const moved = before - left;
  if (moved > 0) toast(`检测完成：${moved} 款资料已齐全，已归入「全部游戏」`, 'ok');
  else toast('检测完成：这些游戏仍未匹配到完整资料，可先登录 Bangumi 再试', 'ok');
}

/* v4.6：离线模式（applyOfflineUI / toggleOfflineMode）已移除，源码见 _backup_bigscreen_v45 */

/* ---------- 大屏模式（v4.6 已从界面移除，代码保留但 bigscreen 恒为 false） ---------- */
/* ==================== v2.6.5 全屏模式 ====================
   旧「大屏模式」的独立界面已移除。现在开启全屏模式只是让主界面全屏运行，
   底部固定显示键位提示，并让手柄/方向键操作游戏库、统计、设置、本机配置等所有界面。 */

let fsCardIdx = 0;      // 游戏库当前焦点卡片
let fsElemIdx = 0;      // 统计/设置等界面的当前焦点控件
let fsMenuIdx = 0;      // 全屏菜单高亮项
const FS_VIEWS = ['library', 'stats', 'settings'];

function fsCurrentView() {
  for (const v of FS_VIEWS) {
    const el = $('view-' + v);
    if (el && el.style.display !== 'none' && el.offsetParent !== null) return v;
  }
  return 'library';
}
function fsActiveViewEl() {
  for (const v of FS_VIEWS) {
    const el = $('view-' + v);
    if (el && el.style.display !== 'none' && el.offsetParent !== null) return el;
  }
  return null;
}

/* LB / RB：在 游戏库 → 统计 → 设置 → 本机配置 之间循环切换 */
function fsSwitchView(dir) {
  let i = FS_VIEWS.indexOf(fsCurrentView());
  if (i < 0) i = 0;
  i = (i + dir + FS_VIEWS.length) % FS_VIEWS.length;
  const v = FS_VIEWS[i];
  const btn = document.querySelector('.nav-item[data-view="' + v + '"]');
  if (btn) switchView(v, btn);
  setTimeout(fsResetFocus, 60);
}

function fsCards() {
  const sel = document.body.dataset.folderview === '1' ? '.folder-card' : '#gameGrid .game-card';
  return [...document.querySelectorAll(sel)];
}

function fsApplyCardFocus() {
  const cards = fsCards();
  if (!cards.length) return;
  fsCardIdx = Math.max(0, Math.min(cards.length - 1, fsCardIdx));
  cards.forEach((c, i) => c.classList.toggle('fs-focus', i === fsCardIdx));
  const c = cards[fsCardIdx];
  if (c) c.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}
function fsMoveCard(dx, dy) {
  const cards = fsCards();
  if (!cards.length) return;
  const cols = Math.max(1, actualCols || 1);
  const next = fsCardIdx + dx + dy * cols;
  const clamped = Math.max(0, Math.min(cards.length - 1, next));
  if (clamped === fsCardIdx) return;
  fsCardIdx = clamped;
  fsApplyCardFocus();
}

function fsElems() {
  const v = fsActiveViewEl();
  if (!v) return [];
  return [...v.querySelectorAll('button, input, select, [tabindex]')]
    .filter(el => el.offsetParent !== null && !el.disabled);
}
function fsApplyElemFocus() {
  const els = fsElems();
  if (!els.length) return;
  fsElemIdx = Math.max(0, Math.min(els.length - 1, fsElemIdx));
  els.forEach((e, i) => e.classList.toggle('fs-focus', i === fsElemIdx));
  const e = els[fsElemIdx];
  if (e) {
    try { e.focus({ preventScroll: true }); } catch (_) {}
    e.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
}
function fsMoveElem(d) {
  const els = fsElems();
  if (!els.length) return;
  fsElemIdx = (fsElemIdx + d + els.length) % els.length;
  fsApplyElemFocus();
}

function fsResetFocus() {
  document.querySelectorAll('.fs-focus').forEach(e => e.classList.remove('fs-focus'));
  fsCardIdx = 0;
  fsElemIdx = 0;
  if (fsCurrentView() === 'library') fsApplyCardFocus(); else fsApplyElemFocus();
  renderFsHints();
}

/* 方向键 / 摇杆 */
function fsNav(dir) {
  if (!bigscreen) return;
  if (fsMenuOpen()) {
    if (dir === 'up') fsMenuMove(-1);
    else if (dir === 'down') fsMenuMove(1);
    return;
  }
  if (fsCurrentView() === 'library') {
    const map = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] };
    const m = map[dir];
    if (m) fsMoveCard(m[0], m[1]);
  } else {
    if (dir === 'up' || dir === 'left') fsMoveElem(-1);
    else if (dir === 'down' || dir === 'right') fsMoveElem(1);
  }
}

/* 确认键：游戏库启动焦点游戏；其它界面点击当前焦点控件 */
function fsActivate() {
  if (!bigscreen) return;
  if (fsMenuOpen()) { fsMenuConfirm(); return; }
  if (fsCurrentView() === 'library') {
    const cards = fsCards();
    const c = cards[fsCardIdx];
    if (c && c.dataset.id) doLaunch(c.dataset.id);
    else if (c && c.dataset.gid) setQuickGroup(c.dataset.gid);
  } else {
    const els = fsElems();
    const e = els[fsElemIdx];
    if (e) e.click();
  }
}

function fsMenuOpen() {
  const m = $('fsMenu');
  return !!m && m.style.display === 'block';
}
function toggleFsMenu(force) {
  const menu = $('fsMenu');
  if (!menu) return;
  const show = (force === undefined) ? menu.style.display === 'none' : force;
  menu.style.display = show ? 'block' : 'none';
  const pw = $('fsPowerBtn');
  if (pw) pw.classList.toggle('active', show);
  if (show) { fsMenuIdx = 0; updateFsMenuFocus(); }
}
function updateFsMenuFocus() {
  const menu = $('fsMenu');
  if (!menu) return;
  menu.querySelectorAll('.fs-menu-item').forEach((el, i) => {
    el.classList.toggle('active', i === fsMenuIdx);
  });
}
function fsMenuMove(d) {
  fsMenuIdx = (fsMenuIdx + d + 2) % 2;
  updateFsMenuFocus();
}
function fsMenuRun(idx) {
  if (idx === 0) { exitFullscreen(); }
  else { try { API.exit_app(); } catch (_) {} }
}
function fsMenuConfirm() { fsMenuRun(fsMenuIdx); }

/* 底部键位提示：按当前视图 + 手柄类型渲染 */
function renderFsHints() {
  const L = PAD_LABELS[activePadKind] || PAD_LABELS.xbox;
  const kp = (label) => '<kbd class="kp' + (PAD_SYM[label] ? ' sym' : '') + '">' + padKeyHTML(label) + '</kbd>';
  const h = $('fsHints');
  if (h) {
    const dash = '<kbd class="kp">◀</kbd><kbd class="kp">▶</kbd><kbd class="kp">▲</kbd><kbd class="kp">▼</kbd>';
    const lib = fsCurrentView() === 'library';
    h.innerHTML =
      '<span class="fs-hint">' + dash + ' ' + (lib ? '选择游戏' : '选择项目') + '</span>' +
      '<span class="fs-hint">' + kp(L.launch) + ' ' + (lib ? '启动' : '确认') + '</span>' +
      '<span class="fs-hint">' + kp(L.groupL) + kp(L.groupR) + ' 切换页面</span>' +
      '<span class="fs-hint">' + kp(L.menu) + ' 菜单</span>';
  }
  const ek = $('fsExitKbd'); if (ek) ek.innerHTML = padKeyHTML(L.exitBig);
  const qk = $('fsQuitKbd'); if (qk) qk.innerHTML = padKeyHTML(L.quitApp);
  updateFsMenuFocus();
}

async function enterFullscreen() {
  // v4.6：大屏/全屏模式已下线，此函数保留仅为日后重新上线，当前一律不激活
  return;
  if (bigscreen) return;
  bigscreen = true;
  document.body.dataset.fullscreen = '1';
  const bar = $('fsBar');
  if (bar) bar.style.display = 'flex';
  if ($('bigscreenChk')) $('bigscreenChk').checked = true;
  renderFsHints();
  setTimeout(fsResetFocus, 80);
  try { await API.set_bigscreen(true); } catch (_) {}
  try { await API.toggle_fullscreen(); } catch (_) {}
  startGamepadLoop();
}

async function exitFullscreen() {
  if (!bigscreen) return;
  bigscreen = false;
  toggleFsMenu(false);
  document.body.dataset.fullscreen = '0';
  const bar = $('fsBar');
  if (bar) bar.style.display = 'none';
  if ($('bigscreenChk')) $('bigscreenChk').checked = false;
  document.querySelectorAll('.fs-focus').forEach(e => e.classList.remove('fs-focus'));
  stopGamepadLoop();
  try { await API.set_bigscreen(false); } catch (_) {}
  try { await API.toggle_fullscreen(); } catch (_) {}
}

/* ---------- 手柄：浏览器原生 Gamepad API（标准映射，Xbox / PS 通用） ---------- */
// 标准映射按钮：0=A/Cross, 1=B/Circle, 8=Back/Share, 9=Start/Options,
// 12=↑/D-up, 13=↓, 14=←, 15=→, 4=LB/L1, 5=RB/R1；axes[0/1]=左摇杆

/**
 * v2.0.6 根因修复：WebView2 / Edge Chromium 的 getGamepads() 返回的是
 * GamepadList（类数组），并非真正数组，不能用 for...of 遍历（会抛 TypeError，
 * 被外层 catch 吞掉，导致手柄永远"识别不到"）。这里统一用 length + 下标读取。
 */
function readGamepads() {
  try {
    const list = navigator.getGamepads ? navigator.getGamepads() : null;
    if (!list) return [];
    const out = [];
    const n = list.length | 0;
    for (let i = 0; i < n; i++) { const p = list[i]; if (p) out.push(p); }
    return out;
  } catch (_) { return []; }
}

/** 顶部手柄指示灯：连接=主色高亮，未连接=暗；title 给出排查信息 */
function updatePadIndicator(connected, pad) {
  const el = $('bsPadIndicator');
  if (!el) return;
  el.classList.toggle('connected', !!connected);
  const id = pad && (pad.id || pad.mapping);
  el.title = connected
    ? ('手柄已连接' + (id ? ' · ' + String(id).slice(0, 60) : ''))
    : '未检测到手柄：请按一下手柄上任意键以激活';
}

/**
 * v2.0.6：尽早注册 gamepadconnected / gamepaddisconnected。
 * Chromium 要求手柄在页面内"按键激活"后才上报，事件监听能第一时间捕获，
 * 不依赖是否已经进入大屏。
 */
function bindGamepadEvents() {
  if (bsPadEventBound) return;
  bsPadEventBound = true;
  window.addEventListener('gamepadconnected', e => {
    bsPadConnected = true;
    const pad = e && e.gamepad;
    updatePadIndicator(true, pad);
    if (bigscreen) {
      toast('🎮 手柄已连接' + (pad && pad.id ? ' · ' + String(pad.id).slice(0, 28) : ''), 'ok');
      bsPadPrev = {};
    }
  });
  window.addEventListener('gamepaddisconnected', () => {
    bsPadConnected = false;
    bsPadPrev = {};
    updatePadIndicator(false, null);
  });
}

async function startGamepadLoop() {
  bindGamepadEvents();
  // v2.0.6：优先使用后端 SDL2 手柄服务（绕开 WebView2 的 Gamepad API 限制）
  try {
    if (API && API.gamepad_status) {
      const st = await API.gamepad_status();
      if (!bigscreen) return;                 // 查询期间已退出大屏
      if (st && st.ok) {
        bsNativePad = true;
        bsPadConnected = !!(st.count > 0);
        // v2.0.10：按已连接手柄的类型初始化键位提示
        const kinds = st.kinds || [];
        if (kinds.length) {
          activePadKind = kinds.length === 1
            ? kinds[0]
            : (kinds.includes('xbox') ? 'xbox' : kinds[0]);
        }
        renderFsHints();
        updatePadIndicator(bsPadConnected, { id: (st.names || []).join(' / ') });
        if (!bsPadConnected) {
          bsPadHintShown = true;
          toast('如使用手柄，请确认已连接；连接后会自动识别', '');
        }
        return;                               // 后端接管，不再跑浏览器轮询
      }
      if (st) console.warn('后端手柄服务未就绪:', st.error || st);
    } else {
      console.warn('后端未暴露 gamepad_status，回退浏览器方案');
    }
  } catch (e) {
    console.warn('手柄服务调用失败，回退浏览器方案:', e);
  }

  // 后端不可用 → 回退到浏览器 Gamepad API
  bsNativePad = false;
  if (bsPadRaf) return;
  const poll = () => {
    if (!bigscreen) { bsPadRaf = 0; return; }
    try {
      const pads = readGamepads();
      let pad = null;
      for (const p of pads) {
        // v2.0.6：放宽判定——有按钮映射即视为可用，不苛求 connected===true
        if (p && p.buttons && p.buttons.length) { pad = p; break; }
      }
      if (pad) {
        if (!bsPadConnected) {
          bsPadConnected = true;
          updatePadIndicator(true, pad);
          const name = pad.id || pad.mapping || 'Gamepad';
          toast('🎮 手柄已连接 · ' + String(name).slice(0, 30), 'ok');
          bsPadPrev = {};
        }
        handleGamepad(pad);
      } else if (bsPadConnected) {
        bsPadConnected = false;
        bsPadPrev = {};
        updatePadIndicator(false, null);
      } else if (!bsPadHintShown) {
        // 首次进入大屏仍未检测到：引导用户按一下手柄任意键（Chromium 激活策略）
        bsPadHintShown = true;
        toast('如使用手柄，请按一下手柄上任意键以连接', '');
      }
    } catch (_) {}
    bsPadRaf = requestAnimationFrame(poll);
  };
  bsPadRaf = requestAnimationFrame(poll);
}
function stopGamepadLoop() {
  if (bsPadRaf) { cancelAnimationFrame(bsPadRaf); bsPadRaf = 0; }
  bsPadConnected = false;
  bsPadPrev = {};
}

function handleGamepad(pad) {
  const b = i => !!(pad.buttons[i] && pad.buttons[i].pressed);
  const cur = { 0:b(0), 1:b(1), 4:b(4), 5:b(5), 8:b(8), 9:b(9), 12:b(12), 13:b(13), 14:b(14), 15:b(15) };
  const pressed = k => cur[k] && !bsPadPrev[k];       // 边沿触发：只在按下的那一帧响应
  const now = Date.now();
  const navReady = now - bsLastNav > 110;

  if (pressed(9)) { toggleFsMenu(); bsPadPrev = cur; return; }               // Start：退出菜单
  if (pressed(1)) {                                                          // B：菜单开→关，菜单关→开
    const menu = $('fsMenu');
    if (menu && menu.style.display === 'block') toggleFsMenu(false);
    else toggleFsMenu(true);
    bsPadPrev = cur; return;
  }
  const menuOpen = $('fsMenu') && $('fsMenu').style.display === 'block';
  if (menuOpen) { bsPadPrev = cur; return; }

  if (pressed(2)) fsActivate();                                         // X / □：启动
  if (pressed(4)) fsSwitchView(-1);                                           // v2.0.2 LB：上一个分组
  if (pressed(5)) fsSwitchView(1);                                            // v2.0.2 RB：下一个分组
  if (navReady) {
    const ax = pad.axes[0] || 0, ay = pad.axes[1] || 0;
    if (pressed(14) || ax < -0.5) fsNav('left');
    else if (pressed(15) || ax > 0.5) fsNav('right');
    else if (pressed(12) || ay < -0.5) fsNav('up');
    else if (pressed(13) || ay > 0.5) fsNav('down');
    else { bsPadPrev = cur; return; }
    bsLastNav = now;
  }
  bsPadPrev = cur;
}

/**
 * v2.0.6：处理后端 SDL2 手柄事件（type: connect / disconnect / button / nav）。
 * 后端已把 DualSense / Xbox 类手柄统一成标准布局，这里只需做界面动作。
 */
function onPadEvent(ev) {
  if (!ev || !ev.type) return;

  // v2.0.10：按手柄类型自动切换键位提示（Xbox 用 A/B/LB/RB，PS 用 ✕/○/L1/R1）
  if (ev.type === 'connect') {
    bsPadConnected = true;
    const names = ev.names || [];
    const kinds = ev.kinds || [];
    const k = kinds.length === 1 ? kinds[0] : (kinds.includes('xbox') ? 'xbox' : (kinds[0] || ''));
    if (k && k !== activePadKind) { activePadKind = k; if (bigscreen) renderFsHints(); }
    updatePadIndicator(true, { id: names.join(' / ') });
    if (bigscreen && names.length) {
      toast('🎮 手柄已连接 · ' + String(names[0]).slice(0, 30), 'ok');
    }
    return;
  }
  if (ev.type === 'disconnect') {
    bsPadConnected = false;
    updatePadIndicator(false, null);
    return;
  }

  // 事件自带来源手柄类型：谁在用就切到谁的键位提示
  if (ev.kind && ev.kind !== activePadKind) {
    activePadKind = ev.kind;
    if (bigscreen) renderFsHints();
  }

  if (!bigscreen) return;                 // 非大屏只同步连接状态，不响应导航

  const menuOpen = !!($('fsMenu') && $('fsMenu').style.display === 'block');

  if (ev.type === 'button') {
    if (menuOpen) {
      // v2.0.11：菜单内统一用「确认键」——✕（PS）/ A（Xbox），默认高亮「退出大屏模式」
      if (ev.name === 'A') { fsMenuConfirm(); return; }
      // ≡（菜单键）/ Start 再按一次收起；○ / B 作为返回
      if (ev.name === 'START' || ev.name === 'B') { toggleFsMenu(false); return; }
      if (ev.name === 'UP') { fsMenuMove(-1); return; }
      if (ev.name === 'DOWN') { fsMenuMove(1); return; }
      return;
    }
    switch (ev.name) {
      case 'X': fsActivate(); break;          // □ / X：启动游戏
      case 'START': toggleFsMenu(true); break;     // ≡ / Start：菜单
      case 'B': toggleFsMenu(true); break;         // ○ / B：也可唤出菜单
      case 'LB': fsSwitchView(-1); break;           // LB / L1：上一分组
      case 'RB': fsSwitchView(1); break;            // RB / R1：下一分组
      default: break;
    }
    return;
  }

  if (ev.type === 'nav') {
    if (menuOpen) {
      if (ev.dir === 'up') fsMenuMove(-1);
      else if (ev.dir === 'down') fsMenuMove(1);
      return;
    }
    fsNav(ev.dir);
  }
}

/* ---------- 设置 ---------- */
/* v3.5：Bangumi 登录状态显示 */
function setBgmTokenUI(configured, verified, name) {
  const st = $('bgmTokenState');
  if (st) {
    st.textContent = configured ? (name ? '已登录 · ' + name : '已登录') : '未登录';
    st.classList.toggle('ok', !!configured);
  }
  const out = $('bgmLogoutBtn');
  if (out) out.style.display = configured ? '' : 'none';
  if (!bgmWait)
    setBgmHint(configured ? '登录状态保存在本机，令牌到期后会自动续期。' : '');
  const th = $('bgmTokenHint');
  if (th) th.textContent = configured ? '已登录时无需手动填令牌。' : '留空并保存即清除令牌。';
}

/* ==================== v3.7 Bangumi 登录等待流程 ====================
   以前只靠后端推事件，一旦用户在授权过程中被带到别的页面，
   前端就无限等待、毫无反馈。现在：默认系统浏览器授权 + 轮询 +
   180 秒超时 + 可取消。 */
const BGM_WAIT_MS = 180000;
let bgmWait = null;   // {timer, t0, inWindow}

function setBgmHint(text) {
  const h = $('bgmLoginHint');
  if (!h) return;
  h.textContent = text || '';
  h.style.display = text ? '' : 'none';
}

function stopBgmWait() {
  if (bgmWait) { clearInterval(bgmWait.timer); bgmWait = null; }
  const c = $('bgmCancelBtn');
  if (c) c.style.display = 'none';
}

async function startBgmLogin() {
  if (offlineMode) return toast('离线模式下无法登录', 'err');
  const btn = $('bgmLoginBtn');
  if (btn) btn.disabled = true;
  try {
    const r = await API.open_bgm_window();
    if (!r || !r.ok) { toast((r && r.msg) || '打开登录窗口失败', 'err'); return; }
    toast('已打开登录窗口，请在其中完成授权', 'ok');
    beginBgmWait(true);
  } catch (e) {
    toast('启动登录失败：' + ((e && e.message) || e), 'err');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function beginBgmWait(inWindow) {
  stopBgmWait();
  const c = $('bgmCancelBtn');
  if (c) c.style.display = '';
  const t0 = Date.now();
  const paint = () => {
    const s = Math.floor((Date.now() - t0) / 1000);
    setBgmHint((inWindow
      ? '已打开登录窗口，请在其中完成授权…'
      : '已打开浏览器，请在浏览器里完成授权，完成后这里会自动更新…')
      + `（已等待 ${s} 秒）`);
  };
  paint();
  bgmWait = {
    t0,
    timer: setInterval(async () => {
      if (!bgmWait) return;
      paint();
      let res = null;
      try { res = await API.bgm_oauth_poll(); } catch (_) { return; }
      if (!bgmWait) return;
      if (res) { finishBgmLogin(res); return; }
      if (Date.now() - t0 > BGM_WAIT_MS) {
        stopBgmWait();
        setBgmHint('授权超时，请重新点登录。');
        toast('授权超时，请重新登录', 'err');
      }
    }, 1000),
  };
}

function finishBgmLogin(r) {
  if (!bgmWait) return;      // 已结束过，忽略重复推送
  stopBgmWait();
  if (r && r.ok) {
    setBgmTokenUI(true, true, r.username);
    toast('Bangumi 登录成功' + (r.username ? '：' + r.username : ''), 'ok');
  } else {
    setBgmTokenUI(false);
    toast((r && r.msg) || '授权失败', 'err');
  }
}

async function cancelBgmLogin() {
  try { await API.bgm_oauth_cancel(); } catch (_) {}
  stopBgmWait();
  setBgmHint('');
  toast('已取消登录', 'ok');
}

async function loadSettings() {
  if (!API) return;
  settings = await API.get_settings();
  if ($('unelevatedGameChk')) $('unelevatedGameChk').checked = settings.unelevated_game !== false;
  if ($('autostartChk')) $('autostartChk').checked = !!(await API.get_autostart());
  // v4.6：离线模式已移除，联网功能始终可用
  offlineMode = false;
  // v3.4：Bangumi 令牌状态
  try {
    const bt = await API.get_bgm_token();
    if (bt && bt.ok) {
      if ($('bgmTokenInput')) $('bgmTokenInput').value = bt.token || '';
      setBgmTokenUI(!!bt.configured, false, settings.bgm_username || '');
    }
  } catch (_) {}
  // v4.6：运行模式（离线/大屏）已移除
  // v2.8：不再读取「每行数量」，列数完全由窗口尺寸实时计算
  pageMode = ['vertical', 'horizontal', 'paged'].includes(settings.display_mode) ? settings.display_mode : 'vertical';
  coverShape = ['portrait', 'landscape', 'square'].includes(settings.cover_shape) ? settings.cover_shape : 'portrait';
  applyDisplayOptions(false);
}

/* v2.5.1：把显示选项弹层定位到视口内，避开侧栏与窗口边缘。
   弹层改为 position:fixed 后必须用 JS 给 left/top，否则会固定在左上角。 */
function positionDisplayPop() {
  const btn = $('displayOptBtn'), pop = $('displayPop');
  if (!btn || !pop || pop.style.display === 'none') return;
  const br = btn.getBoundingClientRect();
  const pw = pop.offsetWidth || 352;
  const ph = pop.offsetHeight || 300;
  const pad = 10;
  // 优先：右边缘对齐按钮右边缘；再钳制在 [侧栏右缘, 视口右缘] 内，避免被侧栏/窗口裁掉
  const sidebar = document.querySelector('.sidebar');
  const minLeft = sidebar ? Math.max(pad, sidebar.getBoundingClientRect().right + 8) : pad;
  const maxLeft = Math.max(minLeft, window.innerWidth - pw - pad);
  let left = br.right - pw;
  left = Math.max(minLeft, Math.min(left, maxLeft));
  // 优先在按钮下方；下方空间不够则翻到上方；最后钳制在视口内
  let top = br.bottom + 8;
  if (top + ph > window.innerHeight - pad) top = br.top - ph - 8;
  if (top < pad) top = pad;
  pop.style.left = Math.round(left) + 'px';
  pop.style.top = Math.round(top) + 'px';
}

/* v2.5 显示选项交互：弹层、滚轮转发、自定义滚动条拖动 */
function bindDisplayOptions() {
  const btn = $('displayOptBtn'), pop = $('displayPop'), opts = $('displayOpts');
  if (btn && pop && opts) {
    btn.onclick = e => {
      e.stopPropagation();
      const show = pop.style.display === 'none';
      pop.style.display = show ? 'block' : 'none';
      btn.classList.toggle('active', show);
      if (show) {
        pop.style.visibility = 'hidden';   // 先隐藏测量，避免闪现在 0,0
        positionDisplayPop();
        requestAnimationFrame(() => { pop.style.visibility = ''; });
      }
    };
    document.addEventListener('click', e => {
      if (pop.style.display !== 'none' && !opts.contains(e.target)) {
        pop.style.display = 'none'; btn.classList.remove('active');
      }
    });
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && pop.style.display !== 'none') {
        pop.style.display = 'none'; btn.classList.remove('active');
      }
    });
  }
  document.querySelectorAll('#pageModeRow .dp-btn').forEach(b => b.onclick = () => {
    pageMode = b.dataset.mode;
    applyDisplayOptions();
    if (pop) { pop.style.display = 'none'; if (btn) btn.classList.remove('active'); }
  });
  document.querySelectorAll('#coverShapeRow .dp-btn').forEach(b => b.onclick = () => {
    coverShape = b.dataset.shape;
    applyDisplayOptions();
  });

  const main = $('libraryMain'), grid = $('gameGrid');
  // 滚轮：竖向模式滚动主区；横向模式把竖滚轮转成横滚（WebView2 内嵌滚动不可靠）
  const lib = $('view-library');
  if (lib) lib.addEventListener('wheel', e => {
    if (pop && pop.style.display !== 'none' && pop.contains(e.target)) return;
    // v2.6.4：只有「网格视图 + 横向模式」才滚横向网格；列表视图始终竖向滚 main
    const isHoriz = pageMode === 'horizontal' && viewMode === 'grid';
    const sc = isHoriz ? grid : main;
    if (!sc) return;
    const max = isHoriz ? sc.scrollWidth - sc.clientWidth : sc.scrollHeight - sc.clientHeight;
    if (max <= 2) return;
    const delta = isHoriz ? (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) : e.deltaY;
    if (!delta) return;
    const before = isHoriz ? sc.scrollLeft : sc.scrollTop;
    if (isHoriz) sc.scrollLeft += delta; else sc.scrollTop += delta;
    const after = isHoriz ? sc.scrollLeft : sc.scrollTop;
    if (after !== before) e.preventDefault();
  }, { passive: false });

  if (main) main.addEventListener('scroll', updateLibBars);
  if (grid) grid.addEventListener('scroll', updateLibBars);
  window.addEventListener('resize', () => {
    layoutGridDebounced(); updateLibBars(); positionDisplayPop();
  });
  bindBarDrag('libVThumb', 'libVBar', r => {
    if (main) main.scrollTop = r * (main.scrollHeight - main.clientHeight);
  });
  bindBarDrag('libHThumb', 'libHBar', r => {
    if (grid) grid.scrollLeft = r * (grid.scrollWidth - grid.clientWidth);
  });
}

/* v2.5.1：滚动条拖动改用 Pointer Events + setPointerCapture。
   旧的 document mousemove/mouseup 在 WebView2 里快速拖出滑块范围时会丢事件，
   导致「拖不动」。Pointer Capture 把后续事件锁定到滑块，直到松手，稳定可靠。 */
function bindBarDrag(thumbId, barId, onRatio) {
  const t = $(thumbId), b = $(barId);
  if (!t || !b) return;
  const vertical = thumbId === 'libVThumb';
  const posOf = e => vertical ? e.clientY : e.clientX;
  // v2.5.1：统一用 getBoundingClientRect 的 width/height。
  // 旧版对 DOMRect 取 clientWidth/clientHeight（不存在）会得到 NaN，travel 变 NaN，拖动永远算不出比例。
  const lenOf = rect => vertical ? rect.height : rect.width;

  // 由指针坐标算出滚动比例并应用
  const applyFromPointer = (clientPos, grab) => {
    const br = b.getBoundingClientRect();
    const tr = t.getBoundingClientRect();
    const travel = lenOf(br) - lenOf(tr) - 4;
    const p = clientPos - (vertical ? br.top : br.left) - grab - 2;
    const ratio = travel > 0 ? Math.max(0, Math.min(1, p / travel)) : 0;
    onRatio(ratio);
    updateLibBars();
  };

  // 滑块拖动：捕获指针，拖动全程不丢事件
  t.addEventListener('pointerdown', e => {
    e.preventDefault(); e.stopPropagation();
    t.classList.add('dragging');
    const tr = t.getBoundingClientRect();
    const grab = posOf(e) - (vertical ? tr.top : tr.left);
    try { t.setPointerCapture(e.pointerId); } catch (_) {}
    const move = ev => { ev.preventDefault(); applyFromPointer(posOf(ev), grab); };
    const up = () => {
      t.removeEventListener('pointermove', move);
      t.removeEventListener('pointerup', up);
      t.removeEventListener('pointercancel', up);
      try { t.releasePointerCapture(e.pointerId); } catch (_) {}
      t.classList.remove('dragging');
    };
    t.addEventListener('pointermove', move);
    t.addEventListener('pointerup', up);
    t.addEventListener('pointercancel', up);
  });

  // 点击轨道：滑块中心对准点击处并跳转
  b.addEventListener('pointerdown', e => {
    if (e.target === t) return;
    e.preventDefault();
    const tr = t.getBoundingClientRect();
    applyFromPointer(posOf(e), lenOf(tr) / 2);
  });
}

/* v2.5 应用显示选项到界面（save=true 时同时持久化） */
function applyDisplayOptions(save = true) {
  document.body.dataset.pagemode = pageMode;
  document.body.dataset.covershape = coverShape;
  document.querySelectorAll('#pageModeRow .dp-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.mode === pageMode));
  document.querySelectorAll('#coverShapeRow .dp-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.shape === coverShape));
  const hints = {
    vertical: '上下滚动：鼠标滚轮上下浏览卡片',
    horizontal: '左右滚动：鼠标滚轮左右浏览卡片，也可拖动下方滚动条',
    paged: '分页展示：每页数量随窗口大小自动计算，底部页码切换'
  };
  if ($('dpHint')) $('dpHint').textContent = hints[pageMode] || hints.vertical;
  curPage = 1;
  layoutGrid();
  render();
  if (save && API && API.set_display_settings) {
    Promise.resolve(API.set_display_settings(pageMode, coverShape)).catch(() => {});
  }
}


/* ==================== v2.8 视口自适应引擎 ====================
   输入：实际视口宽高（仅下限 640×360，不设上限）。
   输出：侧栏宽度档位 + 网格列数/行数 + 卡片宽高（全部写 CSS 变量）。
   规则：
   1) 侧栏按视口宽分三档，<880 用 64px 图标模式，给内容区让出最大空间；
   2) 列数由可用宽度实时计算：按目标卡宽取整后钳制，保证卡宽始终在
      [CARD.MIN, CARD.MAX] 舒适区；卡片等分填满整行，左右不留白；
   3) 左右滚动/分页：行数由可用高度实时计算，每排高度等分填满，
      上下不留白；左右滚动卡片宽由「排高 - 信息区」按封面比例反推；
   4) 分页每页 = 实时列数 × 实时行数；列表分页固定 20 个/页。
   所有中间量集中在此，避免散落 magic number。 */
function layoutGrid() {
  const main = document.querySelector('.library-main');
  if (!main) return;
  const cs = getComputedStyle(main);
  const padL = parseFloat(cs.paddingLeft) || 0;
  const padR = parseFloat(cs.paddingRight) || 0;
  const padT = parseFloat(cs.paddingTop) || 0;
  const padB = parseFloat(cs.paddingBottom) || 0;
  // 用内容盒宽高计算，padding 由 CSS 控制在 ≤30px，不参与卡片等分
  const mainW = Math.max(1, main.clientWidth - padL - padR);
  const mainH = Math.max(1, main.clientHeight - padT - padB);
  if (!mainW || !mainH) return;

  const V = VIEW_RANGE;
  const vw = clampViewW(), vh = clampViewH();
  const tier = viewTier(vw);

  // (1) 侧栏宽度档位 → CSS 变量（body[data-tier] 供 CSS 控制文字显隐）
  document.documentElement.style.setProperty('--sidebar-w', V.SIDEBAR[tier] + 'px');
  document.body.dataset.tier = tier;

  // 列数：完全由可用宽度计算，不再受「每行数量」限制。
  // 目标卡宽取整 → 钳制到「不小于 MIN / 不大于 MAX」的列数区间。
  const fitCols = (conf) => {
    const byMin = Math.max(1, Math.min(V.MAX_COLS, Math.floor((mainW + V.GAP) / (conf.MIN + V.GAP))));
    const byMax = Math.max(1, Math.ceil((mainW + V.GAP) / (conf.MAX + V.GAP)));
    // v4.3.4：用 floor 而非 round——列数取整时宁可让卡片略大于目标，也不要偏小。
    // 形状补偿依赖实际卡宽接近 targetW，round 会在 2560 等分辨率下把横版压回 6 列，
    // 面积掉到 78%；floor 让它选 5 列、面积回到 100%+（用户要「至少 80%」）。
    const target = Math.max(1, Math.floor((mainW + V.GAP) / (conf.TARGET + V.GAP)));
    return Math.max(1, Math.min(byMin, Math.max(byMax, target)));
  };

  // (2) 统一卡宽基准：三种展示模式共用同一条目标卡宽曲线；封面比例只按「视觉面积」
  //     做补偿（v4.3.4），不再让横版只剩竖版 37% 的封面高、47% 的卡片面积。
  //     - v4.3.3 之前：左右滚动用行高反推卡宽，横版比竖版宽 2.7 倍；分页又走窄曲线小 40%。
  //     - v4.3.3：宽度完全恒定 → 横版封面只有 0.56×卡宽，看起来又扁又小。
  //     - v4.3.4：先算竖版基准卡宽，再按「卡片面积 ≥ 竖版 88%」反解当前比例所需宽度。
  //       竖 2:3 / 横 16:9 / 方 1:1 三者视觉体量接近，但比例仍严格生效（不拉伸变形）。
  const ratio = coverShape === 'landscape' ? 16 / 9 : coverShape === 'square' ? 1 : 2 / 3;
  const cardTarget = Math.round(Math.min(V.CARD.MAX, Math.max(V.CARD.TARGET, mainW / V.CARD.DIV)));
  const pagedTarget = Math.round(cardTarget * V.PAGED.SCALE);
  const baseTarget = pageMode === 'paged' ? pagedTarget : cardTarget;

  // 竖版整卡面积（含名字条）作为基准，横版/正方按 AREA_MIN 反解宽度
  const portraitArea = baseTarget * (baseTarget * 1.5 + V.HINFO);
  const targetArea = portraitArea * V.SHAPE.AREA_MIN;
  let shapeScale = 1;
  if (ratio !== 2 / 3) {
    // 解 w²/ratio + HINFO·w = targetArea
    const w = (-V.HINFO + Math.sqrt(V.HINFO * V.HINFO + 4 * targetArea / ratio)) * ratio / 2;
    shapeScale = Math.max(1, Math.min(V.SHAPE.MAX_SCALE, w / baseTarget));
  }
  const targetW = Math.round(baseTarget * shapeScale);
  // MAX 同步放大，否则 fitCols 的 byMax 会把横版卡宽硬压回 320
  const conf = Object.assign({}, V.CARD, { TARGET: targetW, MAX: Math.round(V.CARD.MAX * shapeScale) });
  const cols = fitCols(conf);
  const prevCols = actualCols, prevRows = actualRows;
  actualCols = cols;
  document.documentElement.style.setProperty('--grid-cols', String(cols));

  // 卡片宽 = 可用宽度等分（填满整行，左右留白 0）
  const cardW = (mainW - V.GAP * (cols - 1)) / cols;
  document.documentElement.style.setProperty('--card-w', cardW.toFixed(2) + 'px');

  // (3) 封面严格按所选比例：竖 2:3 / 横 16:9 / 方 1:1（ratio 见步骤 2）
  const coverH = cardW / ratio;
  // 整卡高 = 封面 + 名字条 + 上下各 1px 边框（.game-card 有 1px border，
  // 漏算会让分页按行高排布时溢出 1~3px，触发多余的纵向滚动条）
  const cardH = coverH + V.HINFO + 2;
  document.documentElement.style.setProperty('--hinfo-h', V.HINFO + 'px');
  document.documentElement.style.setProperty('--hcover-h', Math.round(coverH) + 'px');
  document.documentElement.style.setProperty('--card-h', Math.round(cardH) + 'px');

  // (4) 行数：一律由「整卡高」反推，三种模式同一套算法。
  //     分页：行高均分可用高度，卡片在行内垂直居中（剩余空间自然成为行间距）。
  //     左右滚动：行高恰好等于整卡高，剩余空间摊到行间距，避免卡片被拉长留白。
  let rows;
  if (pageMode === 'paged') {
    rows = Math.max(1, Math.min(V.PAGED.MAX_ROWS,
      Math.floor((mainH + V.GAP) / (cardH + V.GAP))));
    // 行高向下取整：grid 总高 = rows×rowH + gaps 必定 ≤ mainH，
    // 不会因为 subpixel 累计溢出几像素、凭空多出一条纵向滚动条。
    const rowH = Math.max(cardH, Math.floor((mainH - V.GAP * (rows - 1)) / rows));
    document.documentElement.style.setProperty('--paged-rows', String(rows));
    document.documentElement.style.setProperty('--paged-row-h', rowH + 'px');
    document.documentElement.style.setProperty('--hrows', String(rows));
    document.documentElement.style.setProperty('--hrow-h', rowH + 'px');
  } else if (pageMode === 'horizontal') {
    rows = Math.max(1, Math.min(V.MAX_ROWS,
      Math.floor((mainH + V.GAP) / (cardH + V.GAP))));
    // 行高固定 = 整卡高，绝不让卡片被 1fr 拉伸；剩余高度均分成行间距（限幅，避免过散）
    let rowGap = rows > 1 ? (mainH - rows * cardH) / (rows - 1) : V.GAP;
    rowGap = Math.max(V.GAP, Math.min(V.GAP * 2.4, rowGap));
    document.documentElement.style.setProperty('--hcover-h', Math.round(coverH) + 'px');
    document.documentElement.style.setProperty('--hrow-h', cardH.toFixed(2) + 'px');
    document.documentElement.style.setProperty('--hrow-gap', rowGap.toFixed(2) + 'px');
    document.documentElement.style.setProperty('--hrows', String(rows));
  } else {
    // 上下滚动：行数不限，这里只记录一屏能放几行（供缩放对比与调试）
    rows = Math.max(1, Math.floor((mainH + V.GAP) / (cardH + V.GAP)));
  }
  actualRows = rows;

  updateLibBars();

  // (5) 窗口缩放自适应：列数/行数变化会改变分页每页数量，分页模式下重排当前页。
  //     用短防抖，避免拖拽窗口时每帧重建卡片。
  if ((prevCols !== cols || prevRows !== rows) && pageMode === 'paged') {
    clearTimeout(_pagedRerenderTimer);
    _pagedRerenderTimer = setTimeout(() => render(), 50);
  }
}
let _gridRaf = 0;
let _pagedRerenderTimer = 0;
function layoutGridDebounced() {
  cancelAnimationFrame(_gridRaf);
  _gridRaf = requestAnimationFrame(layoutGrid);
}

/* ---------- Locale Emulator 集成 ---------- */
let leInfo = null;            // {ok, path, profiles[], guid, source, msg}
async function loadLE(path) {
  if (!API) return;
  try { leInfo = await API.detect_le(path || ''); }
  catch (e) { leInfo = { ok: false, msg: '检测失败：' + (e.message || e), profiles: [] }; }
  renderLE();
}
function leProfileName(guid) {
  const p = (leInfo && leInfo.profiles || []).find(x => x.guid === guid);
  return p ? p.name : '';
}
function renderLE() {
  const pathEl = $('lePathText'), sel = $('leProfileSelect'), state = $('leStateText');
  const ok = !!(leInfo && leInfo.ok);
  if (pathEl) {
    pathEl.textContent = ok ? leInfo.path : (leInfo && leInfo.msg) || '未检测到';
    pathEl.classList.toggle('bad', !ok);
  }
  if (sel) {
    const list = (leInfo && leInfo.profiles) || [];
    if (!ok || !list.length) {
      sel.innerHTML = '<option value="">未检测到可用配置</option>';
      sel.disabled = true;
    } else {
      sel.disabled = false;
      sel.innerHTML = list.map(p =>
        `<option value="${esc(p.guid)}" ${p.guid === leInfo.guid ? 'selected' : ''}>${esc(p.name)}${p.location ? ' · ' + esc(p.location) : ''}</option>`
      ).join('');
    }
  }
  if (state) {
    state.textContent = ok
      ? `已就绪（来源：${leInfo.source || '自动检测'}）${leInfo.config ? '，配置文件 ' + leInfo.config : ''}`
      : (leInfo && leInfo.msg) || '未检测到 Locale Emulator';
  }
  // 两个弹窗里的提示行
  const hint = ok
    ? `将使用 LE 配置：${leProfileName(leInfo.guid) || '默认日文配置'}`
    : '未检测到 Locale Emulator，可到「设置 → 运行环境」检测或手动指定 LEProc.exe；也可右键 exe 手动转区（不计时）';
  ['gLeHint', 'eLeHint'].forEach(id => { const el = $(id); if (el) el.textContent = hint; });
}

/* ---------- v1.3 标签管理 ---------- */
function renderTagPicker(containerId, selectedIds) {
  const el = $(containerId);
  if (!el) return;
  const sel = Array.isArray(selectedIds) ? selectedIds : [];
  if (!allTags.length) {
    el.innerHTML = '<span class="tag-empty">暂无标签，请点击下方标签管理</span>';
    return;
  }
  el.innerHTML = allTags.map(t =>
    `<span class="tag-chip ${sel.includes(t.id)?'checked':''}" data-tid="${t.id}" style="background:${esc(t.color||tagColor(t.name))}">${esc(t.name)}</span>`
  ).join('');
  el.querySelectorAll('[data-tid]').forEach(chip => {
    chip.onclick = () => chip.classList.toggle('checked');
  });
}
function pickedTags(containerId) {
  const el = $(containerId);
  if (!el) return '';
  return [...el.querySelectorAll('.tag-chip.checked')].map(c => c.dataset.tid).join(',');
}

const TAG_PALETTE = ['#8b5cf6','#3b82f6','#10b981','#f59e0b','#ef4444','#ec4899','#06b6d4','#84cc16'];
async function addNewTag() {
  const name = $('newTagName').value.trim();
  if (!name) return toast('请输入标签名称', 'err');
  const color = TAG_PALETTE[allTags.length % TAG_PALETTE.length];
  const r = await API.add_tag(name, color);
  if (r.ok) {
    $('newTagName').value = '';
    await refreshTags();
    renderTagManageList(); renderTagFilter();
    // 同步更新正在打开的表单选择器
    renderTagPicker('gTagPicker', pickedTags('gTagPicker').split(',').filter(Boolean));
    renderTagPicker('eTagPicker', pickedTags('eTagPicker').split(',').filter(Boolean));
    toast('标签已创建', 'ok');
  } else toast(r.msg, 'err');
}

function openTagModal() {
  renderTagManageList();
  $('newTagName').value = '';
  show('tagModal');
}
function renderTagManageList() {
  const el = $('tagManageList');
  if (!el) return;
  if (!allTags.length) { el.innerHTML = '<p style="color:var(--text-mute);font-size:12.5px">暂无标签，先在上方输入名称添加。</p>'; return; }
  el.innerHTML = allTags.map(t => `
    <div class="tag-manage-row" data-row="${t.id}">
      <span class="tag-chip" style="background:${esc(t.color||tagColor(t.name))}">${esc(t.name)}</span>
      <span class="tm-count">${t.count||0} 款游戏</span>
      <span class="tm-act" data-rtag="${t.id}" title="重命名">✎</span>
      <span class="tm-del" data-deltag="${t.id}" title="删除标签">×</span>
    </div>`).join('');
  // 重命名：行内直接变成输入框，回车/失焦保存，Esc 取消
  el.querySelectorAll('[data-rtag]').forEach(btn => {
    btn.onclick = () => {
      const tid = btn.dataset.rtag;
      const t = allTags.find(x => x.id === tid);
      const row = el.querySelector(`[data-row="${tid}"]`);
      if (!row || row.querySelector('.tm-input')) return;
      const chip = row.querySelector('.tag-chip');
      const input = document.createElement('input');
      input.type = 'text';
      input.className = 'tag-input tm-input';
      input.maxLength = 16;
      input.value = t ? t.name : '';
      chip.replaceWith(input);
      input.focus(); input.select();
      let done = false;
      const commit = async (save) => {
        if (done) return;
        done = true;
        const name = input.value.trim();
        if (!save || !name || (t && name === t.name)) { renderTagManageList(); return; }
        const r = await API.rename_tag(tid, name);
        if (!r.ok) { toast(r.msg || '重命名失败', 'err'); renderTagManageList(); return; }
        await refreshTags(); renderTagManageList(); renderTagFilter();
        renderTagPicker('eTagPicker', pickedTags('eTagPicker').split(',').filter(Boolean));
        renderTagPicker('gTagPicker', pickedTags('gTagPicker').split(',').filter(Boolean));
        toast('标签已重命名', 'ok');
      };
      input.onkeydown = e => {
        if (e.key === 'Enter') { e.preventDefault(); commit(true); }
        else if (e.key === 'Escape') { e.preventDefault(); commit(false); }
      };
      input.onblur = () => commit(true);
    };
  });
  el.querySelectorAll('[data-deltag]').forEach(btn => {
    btn.onclick = () => {
      const tid = btn.dataset.deltag;
      const t = allTags.find(x=>x.id===tid);
      showConfirm('删除标签', `确定删除标签「${t?.name}」吗？游戏中该标签也会被移除。`, async () => {
        const r = await API.delete_tag(tid);
        if (r.ok) { await refreshTags(); await refreshGames(); renderTagManageList(); renderTagFilter(); render(); toast('标签已删除','ok'); }
        else toast(r.msg,'err');
      });
    };
  });
}

/* ---------- v1.3 评分评论 ---------- */
function openReview(gid) {
  const g = games.find(x=>x.id===gid);
  if (!g) return;
  $('reviewGid').value = gid;
  $('reviewTitle').textContent = `评价 · ${g.name}`;
  // v2.4：Bangumi 评分（社区分）与「我的评分」分开展示
  const bgm = g.bgm_rating;
  $('bgmScoreValue').textContent = (bgm === null || bgm === undefined) ? '—' : `${Number(bgm).toFixed(1)} / 10`;
  $('bgmScoreHint').textContent = (bgm === null || bgm === undefined)
    ? '暂无 Bangumi 评分，可用「自动化管理 → 自动添加游戏资料」获取'
    : '来自 Bangumi 社区评分';
  $('ratingInput').value = (g.rating===null||g.rating===undefined) ? '' : g.rating;
  $('commentInput').value = g.comment || '';
  show('reviewModal');
  if (detailIsOpen()) setDetailChild('reviewModal');
}
async function saveReview() {
  const gid = $('reviewGid').value;
  const ratingRaw = $('ratingInput').value.trim();
  let r;
  if (ratingRaw === '') {
    r = await API.set_rating(gid, -1);
  } else {
    const v = Number(ratingRaw);
    if (isNaN(v) || v < 0 || v > 10) return toast('评分需在 0-10 之间', 'err');
    r = await API.set_rating(gid, v);
  }
  if (!r.ok) return toast(r.msg, 'err');
  await API.set_comment(gid, $('commentInput').value);
  hide('reviewModal');
  toast('评价已保存', 'ok');
  await refreshGames(); loadPlayStats();
  if (detailGid) openDetail(detailGid);
}

/* ---------- 皮肤 ---------- */
let currentColorMode = 'light';
let currentTheme = null;

async function applyThemeFromBackend() {
  const t = await API.get_theme();
  currentTheme = t;
  currentColorMode = t.color_mode || 'light';
  applyTheme(t);
  applyColorMode();
  syncThemeInputs(t);
}

function resolvedDark() {
  if (currentColorMode === 'system') return systemPrefersDark;
  return currentColorMode !== 'light';
}

function applyColorMode() {
  const dark = resolvedDark();
  document.body.setAttribute('data-mode', dark ? 'dark' : 'light');
  // 跟随色调的字体/背景：深色保留用户背景色，浅色强制浅背景
  if (currentTheme) {
    const r = document.documentElement.style;
    if (!dark) {
      r.setProperty('--bg-color', '#eef1f6');
    } else {
      r.setProperty('--bg-color', currentTheme.bg_color || '#14161c');
    }
  }
}

async function setColorMode(mode) {
  currentColorMode = mode;
  applyColorMode();
  await API.set_color_mode(mode);
}

function applyTheme(t) {
  const r = document.documentElement.style;
  currentTheme = t;
  r.setProperty('--accent', t.accent);
  r.setProperty('--accent2', t.accent2);
  // 背景色由 applyColorMode 统一决定（浅色模式强制浅底）
  if (resolvedDark()) r.setProperty('--bg-color', t.bg_color);
  r.setProperty('--card-alpha', t.card_alpha);
  // v4.7：「界面缩放」滑块已删，字号固定 1.0。
  // 旧配置里残留的 font_scale=1.3 会一直生效导致全局字号偏大，这里强制归位。
  r.setProperty('--font-scale', 1);
  // v1.5.3 自定义文字色：空字符串表示跟随当前色调模式（移除内联覆盖即可）
  if (t.text_color) r.setProperty('--text', t.text_color);
  else r.removeProperty('--text');
  // 生成 rgb 变量供 rgba 使用
  const hex = t.accent.replace('#','');
  const rgb = [0,2,4].map(i=>parseInt(hex.substr(i,2),16));
  r.setProperty('--accent-rgb', rgb.join(','));
  // v1.5.7：辅助色同样产出 rgb 变量（rgba 场景需要）
  const hex2 = (t.accent2||t.accent).replace('#','');
  const rgb2 = [0,2,4].map(i=>parseInt(hex2.substr(i,2),16));
  r.setProperty('--accent2-rgb', rgb2.join(','));
  // 警示色跟随一次（自定义色调时也能拿到配套的 rgba 分量）
  r.setProperty('--danger-rgb', '226,86,111');
  const bg = $('bgLayer');
  // v4.5：背景 URL 来自可导入的 theme.json，先转义引号/反斜杠再拼进 CSS，防注入
  const cssUrl = u => `url("${String(u).replace(/["'\\\n\r]/g,'') }")`;
  if (t.bg_url) {
    bg.style.backgroundImage = cssUrl(t.bg_url);
    bg.classList.add('has-bg');
    bg.style.opacity = (t.bg_alpha !== undefined ? t.bg_alpha : 0.7);
  } else { bg.style.backgroundImage=''; bg.classList.remove('has-bg'); bg.style.opacity=''; }
  // 背景预览
  const bp = $('bgPreview');
  if (t.bg_url) { bp.style.backgroundImage = cssUrl(t.bg_url); bp.innerHTML=''; }
  else { bp.style.backgroundImage=''; bp.innerHTML='<span>无背景图</span>'; }
}

let _themeSaveTimer = 0;
async function liveTheme(key, value) {
  // v4.6.5：拖动滑块时只做本地即时预览，不写盘。
  // 此前 oninput 每移动一像素就 get_theme + set_theme 写一次文件，
  // 在 Windows 上 os.replace 高频撞车 → 直接抛 WinError 5「拒绝访问」。
  if (!currentTheme) return;
  currentTheme[key] = value;
  applyTheme(currentTheme);
  applyColorMode();
  // 停手 300ms 后只落盘一次
  clearTimeout(_themeSaveTimer);
  _themeSaveTimer = setTimeout(() => { flushTheme(); }, 300);
}

async function flushTheme() {
  const t = currentTheme;
  if (!t) return;
  try {
    // 逐个传参（不能传对象）；bg_url 是派生字段，不回传
    // v4.7：font_scale 固定 1.0（界面缩放已移除），顺便把旧配置里的 1.3 写回 1.0
    await API.set_theme(t.accent, t.accent2, t.bg_color, t.card_alpha,
                        t.bg_alpha, 1, t.text_color || '');
  } catch (e) {
    toast('保存主题失败：' + ((e && e.message) || e), 'err');
  }
}

function syncThemeInputs(t) {  if ($('colorModeSelect')) $('colorModeSelect').value = t.color_mode || 'light';
  $('accentColor').value = t.accent;
  $('accent2Color').value = t.accent2;
  $('bgColor').value = t.bg_color;
  if ($('textColor')) $('textColor').value = t.text_color || (resolvedDark() ? '#eef1f7' : '#161c28');
  // v4.7：界面透明度滑块（复用 card_alpha）
  if ($('panelAlphaRange')) {
    $('panelAlphaRange').value = Math.round(t.card_alpha*100);
    $('panelAlphaVal').textContent = Math.round(t.card_alpha*100)+'%';
  }
  const ba = t.bg_alpha !== undefined ? t.bg_alpha : 0.7;
  // 滑块显示的是「透明度」= 1 - 不透明度（100% 完全透明 / 0% 完全不透明）
  $('bgAlphaRange').value = Math.round((1 - ba)*100);
  $('bgAlphaVal').textContent = Math.round((1 - ba)*100)+'%';
  PRESETS.forEach((p,i)=>{
    const el = $(`preset-${i}`);
    if(el) el.classList.toggle('active', p.accent.toLowerCase()===t.accent.toLowerCase());
  });
}

function renderPresets() {
  $('presetRow').innerHTML = PRESETS.map((p,i)=>`
    <div class="preset" id="preset-${i}" data-i="${i}">
      <div class="preset-swatch" style="background:linear-gradient(135deg,${p.accent},${p.accent2})"></div>
      <span>${p.name}</span>
    </div>`).join('');
  document.querySelectorAll('.preset').forEach(el=>{
    el.onclick = async () => {
      const p = PRESETS[+el.dataset.i];
      await API.set_theme(p.accent, p.accent2, p.bg);
      await applyThemeFromBackend();
      toast(`已应用「${p.name}」配色`,'ok');
    };
  });
}

/* ---------- 工具函数 ---------- */
async function refreshNetworkStatus(probe) {
  const dot = $('netDot'), text = $('netText'), inp = $('proxyInput');
  if (!dot || !text) return;
  if (offlineMode) { dot.className = 'net-dot bad'; text.textContent = '离线模式已开启 · 网络连接已阻断'; return; }
  text.textContent = '正在检测…';
  dot.className = 'net-dot';
  try {
    const r = await API.get_network_status(!!probe);
    if (!r || !r.ok) { dot.className = 'net-dot bad'; text.textContent = '检测失败'; return; }
    if (inp && document.activeElement !== inp) inp.value = r.manual || '';
    const label = { manual: '手动代理', system: '系统代理', auto: '自动探测端口', direct: '' }[r.source] || '';
    const addr = r.proxy ? String(r.proxy).replace(/^https?:\/\//, '') : '';
    let msg = addr ? `${label} ${addr}` : '未检测到代理，使用直连';
    const bgm = r.sources && r.sources.Bangumi;
    if (bgm) msg += bgm.ok ? ' · Bangumi 可用' : ' · Bangumi 不可用（需开启代理/VPN）';
    text.textContent = msg;
    const ok = bgm ? bgm.ok : !!addr;
    dot.className = 'net-dot ' + (ok ? 'ok' : (addr ? 'warn' : 'bad'));
  } catch (e) {
    dot.className = 'net-dot bad';
    text.textContent = '检测失败：' + ((e && e.message) || e);
  }
}

/* v4.8.4：分组面板显隐收敛——只有「在游戏库视图 + 有分组 + 未收起」才显示。
   之前分组重绘（8 秒一次刷新）会无条件 display:block，把用户收起的状态顶回来。 */
function applyGroupSectionVisibility() {
  const gsec = $('groupSection');
  if (!gsec) return;
  const hasGroups = !!($('groupList') && $('groupList').innerHTML.trim());
  const libView = $('view-library');
  const onLibrary = !!libView && libView.style.display !== 'none';
  gsec.style.display = (onLibrary && hasGroups && !libGroupCollapsed) ? 'block' : 'none';
  const btn = document.querySelector('.nav-item[data-view="library"]');
  if (btn) btn.classList.toggle('lib-collapsed', !!libGroupCollapsed);
}


/* ============================================================================
   视图切换（switchView / setViewMode）
============================================================================ */
function switchView(view, btn) {
  document.querySelectorAll('.nav-item').forEach(b=>b.classList.remove('active'));
  btn.classList.add('active');
  const titles = {
    library:['游戏管理', '可自动化的游戏管理工具'],   // v1.9 与其他页统一为上下两行
    stats:['游戏统计','你的游戏数据一览'],
    settings:['设置','皮肤外观、运行环境与数据管理'],   // 旧入口兼容
    'settings-system':['系统设置','开机启动、运行环境、权限与数据管理'],
    'settings-skin':['外观设置','配色主题、背景图片'],
    'settings-advanced':['高级设置','网络代理与 Bangumi 账号'],
    'settings-about':['软件信息','版本信息与隐私说明']
  };
  const mainTitle = titles[view][0];
  $('viewTitle').textContent = mainTitle;
  $('viewTitle').style.display = mainTitle ? 'block' : 'none';
  $('viewSubtitle').textContent = titles[view][1];
  $('viewSubtitle').classList.toggle('hero', !mainTitle);   // 无大标题时副标题升格
  // v2.5 修复：不能内联写 display:block——#view-library 需要 CSS 的 display:flex
  // 才能让内部 .library-main 形成定高滚动容器（此前内联 block 覆盖了 flex，
  // 导致内容撑满、滚动条失效、滚轮无反应）。其余视图清空内联值即可用默认 block。
  ['library','stats','ai','settings'].forEach(v=> { const el=$('view-'+v); if(el) el.style.display = v===view?'':'none'; });
  // v5.0.5：设置拆成五个子页，全部挂在 #view-settings 下，按 data-settings-view 切换
  const isSettingsSub = view.indexOf('settings-') === 0 && view !== 'settings';
  if (isSettingsSub) {
    const root = $('view-settings');
    if (root) root.style.display = '';
    document.querySelectorAll('#view-settings .settings-view').forEach(v=> {
      v.style.display = (v.dataset.settingsView === view) ? '' : 'none';
      v.classList.toggle('active', v.dataset.settingsView === view);
    });
    // 侧栏：父项与对应子项高亮，确保子菜单展开
    const parent = $('settingsNavBtn');
    if (parent) parent.classList.add('active');
    document.querySelectorAll('[data-settings-sub]').forEach(b=> {
      b.classList.toggle('active', b.dataset.view === view);
    });
    const subnav = $('settingsSubnav');
    if (subnav) subnav.classList.remove('nav-collapsed');
    const caret = $('settingsCaret');
    if (caret) caret.style.transform = '';
  }
  // v1.7.5：进入网络代理相关页时刷新网络/代理状态（不主动探测，秒回）
  if (view === 'settings' || view === 'settings-advanced') refreshNetworkStatus(false);
  // v1.9：离开游戏库时退出批量选择，避免状态残留
  if (view !== 'library' && selectMode) exitSelectMode();
  // v1.7：「添加游戏」只在游戏库显示，其他视图隐藏
  const addBtn = $('addGameBtn');
  if (addBtn) addBtn.style.display = (view === 'library') ? '' : 'none';
  // v1.4：分组作为「游戏库」子面板，仅在游戏库视图且确有分组内容时展开
  // v4.6：空库时不再显示空的粉色装饰条
  // v4.8.4：统一走 applyGroupSectionVisibility，兼顾「点击收起」状态
  applyGroupSectionVisibility();
  if (view === 'library') { layoutGrid(); render(); }   // 切回游戏库时按当前窗口重算并重绘分页
  hideCtxMenu();
  if(view==='stats') updateStats();
  // v2.6.5：全屏模式下切换界面时刷新底部键位提示与焦点（含鼠标点侧栏切换）
  if (bigscreen) { renderFsHints(); setTimeout(fsResetFocus, 60); }
}
function setViewMode(m) {
  viewMode=m;
  $('gridBtn').classList.toggle('active',m==='grid');
  $('listBtn').classList.toggle('active',m==='list');
  render();
}
/* ---------- 封面预览 ---------- */
// 渲染封面预览：url 为空则显示占位文字
function setCoverPreview(id, url, emptyText) {
  const el = $(id);
  if (!el) return;
  el.style.backgroundImage = '';
  if (url) {
    el.innerHTML = `<img src="${url}" alt="封面预览">`;
    el.classList.add('has-cover');
  } else {
    el.innerHTML = `<span>${emptyText || '无封面'}</span>`;
    el.classList.remove('has-cover');
  }
}
// 页面运行在 http://127.0.0.1 源下，无法直接读 file:// 本地路径，
// 因此选图后由后端把图片转成 data URL 回传，预览才稳定可见。
async function setPreview(id, path) {
  const el = $(id);
  if (!el) return;
  if (!path) { setCoverPreview(id, ''); return; }
  el.innerHTML = '<span class="pv-loading">读取预览…</span>';
  el.classList.remove('has-cover');
  let url = '';
  try { url = await API.image_data_url(path); } catch (_) { url = ''; }
  if (!url) url = 'file:///' + String(path).replace(/\\/g, '/');  // 兜底
  setCoverPreview(id, url);
}
// 显示所选封面文件名
function setFileName(id, path) {
  const el = $(id);
  if (!el) return;
  if (!path) { el.textContent = '未选择图片'; return; }
  const parts = String(path).split(/[\\/]/);
  el.textContent = '已选择：' + (parts[parts.length - 1] || path);
}
function detailIsOpen() {
  return !!detailGid && $('detailModal') && $('detailModal').style.display !== 'none';
}

function openDetail(gid) {
  const g = games.find(x => x.id === gid);
  if (!g) return;
  detailGid = gid;
  const mainName = g.name_orig || g.name || '未命名游戏';
  const sub = (g.name_orig && g.name && g.name !== g.name_orig) ? g.name : '';
  const coverEl = $('gdCover');
  coverEl.innerHTML = g.cover
    ? `<img src="/__file__/${esc(g.cover)}" alt="" onerror="this.style.display='none'">`
    : `<div class="gd-cover-ph">${esc((mainName || '?').slice(0, 1).toUpperCase())}</div>`;
  $('gdName').textContent = mainName;
  $('gdNameSub').textContent = sub;
  $('gdNameSub').style.display = sub ? '' : 'none';
  // v3.1 开发商
  const dev = (g.developer || '').trim();
  const devEl = $('gdDev');
  if (devEl) {
    devEl.classList.toggle('empty', !dev);
    const dv = devEl.querySelector('.gd-dev-v');
    if (dv) dv.textContent = dev || '未知';
  }
  // v3.1 评分移到左侧游戏名下方
  const scoreEl = $('gdScore');
  if (scoreEl) {
    const parts = [];
    if (g.rating !== null && g.rating !== undefined && g.rating !== '')
      parts.push('我的 ' + Number(g.rating).toFixed(1));
    if (g.bgm_rate !== null && g.bgm_rate !== undefined && g.bgm_rate !== '')
      parts.push('BGM 我 ' + Number(g.bgm_rate).toFixed(1));   // v3.11 导入的玩家评分
    if (g.bgm_rating !== null && g.bgm_rating !== undefined && g.bgm_rating !== '')
      parts.push('BGM ' + Number(g.bgm_rating).toFixed(1));
    $('gdScoreV').textContent = parts.length ? parts.join(' · ') : '暂无';
    scoreEl.classList.toggle('empty', !parts.length);
  }
  // v3.1 右侧只保留文字评价；v3.11 附带导入的 Bangumi 个人评价
  const rv = $('gdReview');
  if (rv) {
    const cmt = (g.comment || '').trim();
    const gcmt = (g.bgm_comment || '').trim();
    const bits = [];
    if (cmt) bits.push(`<div class="gdr-comment">${esc(cmt)}</div>`);
    if (gcmt) bits.push(`<div class="gdr-comment gdr-bgm"><span class="gdr-k">Bangumi</span>${esc(gcmt)}</div>`);
    rv.innerHTML = bits.length ? bits.join('')
      : '<div class="gdr-comment empty">还没有评价</div>';
  }
  const desc = (g.summary || '').trim();
  $('gdDesc').textContent = desc || '暂无介绍';
  $('gdDesc').classList.toggle('empty', !desc);
  const tagIds = g.tags || [];
  const tags = tagIds.map(tid => allTags.find(t => t.id === tid)).filter(Boolean);
  $('gdTags').innerHTML = tags.length
    ? tags.map(t => `<span class="gd-tag" style="border-color:${esc(t.color || tagColor(t.name))};color:${esc(t.color || tagColor(t.name))}">${esc(t.name)}</span>`).join('')
    : '<span class="gd-empty">暂无标签</span>';
  $('gdPlayBtn').textContent = running[gid] ? '结束记录' : '启动';
  show('detailModal');
}

function closeDetail() {
  if (detailChildId) {
    const c = detailChildId;
    detailChildId = null;
    const cm = $(c);
    if (cm) cm.style.display = 'none';
  }
  resetPairStyles();
  hide('detailModal');
  detailGid = null;
}

function resetPairStyles() {
  const dm = $('detailModal'), dc = $('detailCard');
  if (dm && dm.dataset.hiddenByChild === '1') {
    dm.style.display = 'flex';
    dm.dataset.hiddenByChild = '';
  }
  if (dc) dc.style.transform = '';
  document.querySelectorAll('.modal-mask.pair-child').forEach(m => {
    m.classList.remove('pair-child');
    m.style.background = '';
    m.style.pointerEvents = '';
    const mm = m.querySelector('.modal');
    if (mm) mm.style.transform = '';
  });
}

function setDetailChild(id) {
  if (!detailIsOpen()) return;
  detailChildId = id;
  requestAnimationFrame(layoutDetailPair);
}

/* 详情在主弹窗左侧、操作弹窗在右侧，两者整体居中 */
function layoutDetailPair() {
  if (!detailIsOpen() || !detailChildId) { resetPairStyles(); return; }
  const dm = $('detailModal'), dc = $('detailCard');
  const cm = $(detailChildId);
  if (!cm || cm.style.display === 'none') { resetPairStyles(); return; }
  const cc = cm.querySelector('.modal');
  if (!dc || !cc) return;
  const vw = window.innerWidth;
  const gap = 14;
  const dw = dc.offsetWidth, cw = cc.offsetWidth;
  dc.style.transform = '';
  cc.style.transform = '';
  if (dw + gap + cw > vw - 24) {
    // 窗口太窄：详情暂时让位，子弹窗单独居中
    dm.dataset.hiddenByChild = '1';
    dm.style.display = 'none';
    cm.classList.remove('pair-child');
    cm.style.background = '';
    cm.style.pointerEvents = '';
    return;
  }
  dm.style.display = 'flex';
  dm.dataset.hiddenByChild = '';
  cm.classList.add('pair-child');
  dc.style.transform = `translateX(${-(gap + cw) / 2}px)`;
  cc.style.transform = `translateX(${(dw + gap) / 2}px)`;
}

function openAutoModal() { if ($('autoModal')) show('autoModal'); }
function show(id){ $(id).style.display='flex'; }
function hide(id){
  const el = $(id);
  if (el) el.style.display = 'none';
  if (id === detailChildId) {
    detailChildId = null;
    resetPairStyles();
  }
  if (id === 'detailModal') {
    if (detailChildId) {
      const c = detailChildId;
      detailChildId = null;
      const cm = $(c);
      if (cm) cm.style.display = 'none';
    }
    resetPairStyles();
    detailGid = null;
  }
}
/* v1.4 分组右键菜单：按鼠标坐标定位，避免超出窗口 */
/* v4.1 撤销分组菜单项：只有该节点下面确实存在子分组时才显示（否则没东西可撤）。
   注意不能过滤 is_tag——二级分组的下一级正是三级「标签虚拟组」，滤掉会导致二级
   永远没有这个菜单项。删掉标签组后游戏归属不变（本来就在二级里），符合预期。 */
function setCollapseMenuItem(gid, depth) {
  const btn = $('ctxCollapseGroup'), label = $('ctxCollapseGroupLabel');
  if (!btn) return;
  const scope = gid === '__all__' ? '' : gid;
  const kids = groupChildren(scope);
  const show = depth <= 1 && kids.length > 0;
  btn.style.display = show ? '' : 'none';
  if (label) label.textContent = gid === '__all__' ? '撤销全部分组' : '撤销分组';
}
function showCtxMenu(x, y){
  const m = $('groupCtxMenu');
  m.style.display = 'block';
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(4, Math.min(x, window.innerWidth - w - 6)) + 'px';
  m.style.top  = Math.max(4, Math.min(y, window.innerHeight - h - 6)) + 'px';
}
function hideCtxMenu(){ const m = $('groupCtxMenu'); if (m) m.style.display = 'none'; }
function showConfirm(title,msg,fn){
  $('confirmTitle').textContent=title;
  $('confirmMsg').textContent=msg;
  confirmAction=fn;
  show('confirmModal');
  if (detailIsOpen()) setDetailChild('confirmModal');
}

/* ---------- 恢复初始设置（清除全部用户数据） ---------- */
function askResetAllData() {
  show('resetDataModal');
}
async function doResetAllData() {
  const r = await API.reset_all_data();
  hide('resetDataModal');
  if (!r || !r.ok) return toast((r && r.msg) || '清除失败', 'err');

  // 清空前端内存状态，回到初始空库
  games = []; groups = []; allTags = []; running = {};
  activeGroup = '__all__'; activeTag = '__all__';
  adv.active = false; adv.group = '__all__'; adv.tag = '__all__'; adv.status = '__all__';
  searchTerm = ''; sortKey = 'name'; sortAsc = true;
  pendingCover = ''; editCover = '';
  playStats = null;
  try { $('filterSearchInput') && ($('filterSearchInput').value = ''); } catch (_) {}

  // 重新拉取后端状态（此时各数据文件已被删除，load_* 会返回默认空值）
  await Promise.all([refreshGames(), refreshGroups(), refreshTags(), loadPlayStats()]);
  await loadSettings();
  await loadLE();
  await applyThemeFromBackend();   // 主题恢复默认
  try { render(); } catch (_) {}
  try { syncFilterUi(); } catch (_) {}
  toast('已恢复初始设置，所有用户数据已清除', 'ok');
}

/* ---------- v1.4 从 PotatoVN 数据包导入统计数据 ---------- */
async function doImportPvn() {
  const btn = $('importPvnBtn');
  const state = $('pvnImportState');
  const dir = await API.pick_potatovn_archive();
  if (!dir) return;                       // 用户取消了压缩包选择
  btn.disabled = true;
  if (state) state.textContent = '正在导入，请稍候…';
  try {
    const r = await API.import_potatovn(dir);
    if (!r || !r.ok) {
      if (state) state.textContent = '';
      return toast((r && r.msg) || '导入失败', 'err');
    }
    const linkTxt = r.linked ? `，关联路径 ${r.linked} 款` : '';
    if (state) state.textContent = `已导入 ${r.imported} 款 · 共 ${r.hours} 小时${linkTxt}`;
    let msg = `导入完成：新增 ${r.imported} 款，时长 ${r.hours} 小时`;
    if (r.covers) msg += `，封面 ${r.covers} 张`;
    if (r.linked) msg += `，关联路径 ${r.linked} 款`;
    if (r.skipped) msg += `，跳过重名 ${r.skipped} 款`;
    toast(msg, 'ok');
    await Promise.all([refreshGames(), refreshGroups(), refreshTags(), loadPlayStats()]);
    render();
  } catch (e) {
    if (state) state.textContent = '';
    toast('导入出错：' + ((e && e.message) || e), 'err');
  } finally {
    btn.disabled = false;
  }
}

/* ---------- v1.7.1 一键导入游戏（平台扫描 + 进度条 + 候选确认） ---------- */
let scanCandidates = [];      // 当前扫描到的候选
let scanBusy = false;

function setScanProgress(pct, msg) {
  const bar = $('scanProgress'), pt = $('scanPct'), stage = $('scanStage');
  if (bar) bar.style.width = Math.max(0, Math.min(100, pct)) + '%';
  if (pt) pt.textContent = Math.round(pct) + '%';
  if (stage && msg) stage.textContent = msg;
}
function scanLog(msg) {
  const ul = $('scanLog');
  if (!ul) return;
  const li = document.createElement('li');
  li.textContent = msg;
  ul.appendChild(li);
  ul.scrollTop = ul.scrollHeight;
}

function renderScanCandidates() {
  const box = $('scanCandidates'), list = $('scanCandList'), cnt = $('scanCandCount');
  if (!box || !list) return;
  list.innerHTML = '';
  if (!scanCandidates.length) { box.style.display = 'none'; return; }
  scanCandidates.forEach((c, i) => {
    const row = document.createElement('label');
    row.className = 'scan-cand-row';
    row.title = c.exe || '';
    const cb = document.createElement('input');
    cb.type = 'checkbox'; cb.checked = true; cb.dataset.idx = i;
    const main = document.createElement('div');
    main.className = 'scan-cand-main';
    const nm = document.createElement('div'); nm.className = 'scan-cand-name'; nm.textContent = c.name || '';
    const pa = document.createElement('div'); pa.className = 'scan-cand-path'; pa.textContent = c.exe || '';
    main.appendChild(nm); main.appendChild(pa);
    const plat = document.createElement('span');
    plat.className = 'scan-cand-plat'; plat.textContent = c.platform || '';
    row.appendChild(cb); row.appendChild(main); row.appendChild(plat);
    const hits = c.meta && c.meta.sources
      ? Object.keys(c.meta.sources).filter(k => (c.meta.sources[k] || []).length) : [];
    if (hits.length) {
      const tag = document.createElement('span');
      tag.className = 'scan-cand-meta';
      tag.textContent = hits.join('/');
      tag.title = '已匹配资料：' + hits.join('、');
      row.appendChild(tag);
    }
    list.appendChild(row);
  });
  if (cnt) cnt.textContent = `找到 ${scanCandidates.length} 款游戏（可取消勾选）`;
  const all = $('scanSelectAll'); if (all) all.checked = true;
  box.style.display = '';
}

function resetScanModal() {
  scanCandidates = [];
  const ul = $('scanLog'); if (ul) ul.innerHTML = '';
  const box = $('scanCandidates'); if (box) box.style.display = 'none';
  const list = $('scanCandList'); if (list) list.innerHTML = '';
  const all = $('scanSelectAll'); if (all) all.checked = true;
  const custom = $('scanCustom'); if (custom) custom.style.display = 'none';
  const cbtn = $('scanCustomBtn'); if (cbtn) cbtn.style.display = 'none';
  const ibtn = $('scanImportBtn'); if (ibtn) ibtn.style.display = 'none';
  const close = $('scanCloseBtn'); if (close) close.style.display = 'none';
  const cancel = $('scanCancelBtn'); if (cancel) cancel.style.display = '';
  const dir = $('scanCustomDir'); if (dir) dir.textContent = '';
  const title = $('scanTitle'); if (title) title.textContent = '一键导入游戏';
  setScanProgress(0, '正在准备扫描…');
}

async function enrichScanMeta(cands) {
  // v4.6.3：扫描弹窗的「联网补全资料」选项与逻辑已移除，导入时不再自动联网抓资料
  return;
}

// v5.2：恢复「一键导入游戏」入口（v1.4.11 起被误删，扫描逻辑一直都在）
async function startAutoImport() {
  resetScanModal();
  show('scanModal');
  scanBusy = true;
  setScanProgress(8, '正在扫描 Steam / WeGame / Epic / Ubisoft / EA…');
  try {
    const found = await API.scan_platform_games();
    scanCandidates = Array.isArray(found) ? found : [];
    setScanProgress(100, `平台扫描完成，找到 ${scanCandidates.length} 款候选游戏`);
    const byPlat = {};
    scanCandidates.forEach(c => { byPlat[c.platform] = (byPlat[c.platform] || 0) + 1; });
    Object.keys(byPlat).forEach(p => scanLog(`${p}：${byPlat[p]} 款`));
    if (!scanCandidates.length) scanLog('主流平台未发现游戏，可尝试扫描自定义目录。');
    await enrichScanMeta(scanCandidates);
    renderScanCandidates();
    finishScan(false);
  } catch (e) {
    setScanProgress(100, '扫描出错：' + ((e && e.message) || e));
    scanLog('错误：' + ((e && e.message) || e));
    finishScan(false);
  } finally {
    scanBusy = false;
  }
}

async function importSelectedCandidates() {
  if (scanBusy || !scanCandidates.length) return;
  const checked = [...document.querySelectorAll('.scan-cand-row input[type=checkbox]')]
    .filter(cb => cb.checked).map(cb => scanCandidates[Number(cb.dataset.idx)]).filter(Boolean);
  if (!checked.length) { toast('请先勾选要导入的游戏', 'err'); return; }
  scanBusy = true;
  const btn = $('scanImportBtn'); if (btn) btn.disabled = true;
  try {
    setScanProgress(85, `正在导入 ${checked.length} 款游戏…`);
    const r = await API.import_scanned_games(checked);
    setScanProgress(100, `完成：新增 ${r.imported || 0} 款，跳过重复 ${r.skipped || 0} 款`);
    scanLog(`已入库 ${r.imported || 0} 款，跳过 ${r.skipped || 0} 款`);
    await Promise.all([refreshGames(), refreshGroups(), refreshTags()]);
    render();
    finishScan(true);
    toast(`一键导入完成：新增 ${r.imported || 0} 款`, 'ok');
  } catch (e) {
    setScanProgress(100, '导入出错：' + ((e && e.message) || e));
    scanLog('错误：' + ((e && e.message) || e));
    finishScan(false);
  } finally {
    scanBusy = false;
    if (btn) btn.disabled = false;
  }
}

async function scanCustomFolder() {
  const dir = await API.browse_file('dir');
  if (!dir || !dir[0]) return;
  const folder = dir[0];
  $('scanCustomDir').textContent = folder;
  setScanProgress(10, '正在扫描自定义目录…');
  scanBusy = true;
  try {
    // v4.6.3：扫描弹窗的「联网补全资料」选项已移除，扫描一律不联网
    const found = await API.scan_custom_dir(folder, false);
    const fresh = (found || []).filter(c => !scanCandidates.some(x => x.exe.toLowerCase() === c.exe.toLowerCase()));
    scanCandidates = scanCandidates.concat(fresh);
    scanLog(`自定义目录找到 ${(found||[]).length} 款，其中新增 ${fresh.length} 款`);
    await enrichScanMeta(fresh);
    setScanProgress(100, `共 ${scanCandidates.length} 款候选，请确认后导入`);
    renderScanCandidates();
    finishScan(false);
  } catch (e) {
    setScanProgress(100, '扫描出错：' + ((e && e.message) || e));
    finishScan(false);
  } finally {
    scanBusy = false;
  }
}

function finishScan(imported) {
  const cancel = $('scanCancelBtn'); if (cancel) cancel.style.display = 'none';
  const close = $('scanCloseBtn'); if (close) close.style.display = '';
  const custom = $('scanCustom'); if (custom) custom.style.display = '';
  const cbtn = $('scanCustomBtn'); if (cbtn) cbtn.style.display = '';
  const ibtn = $('scanImportBtn'); if (ibtn) ibtn.style.display = imported ? 'none' : '';
}

/* ---------- v1.5 导出 / 导入 SynthKeep 数据包 ---------- */
async function doExportData() {
  const btn = $('exportDataBtn');
  const state = $('exportState');
  btn.disabled = true;
  if (state) state.textContent = '正在导出…';
  try {
    const r = await API.export_data_package();
    if (!r || !r.ok) {
      if (state) state.textContent = '';
      if (r && r.cancelled) return;             // 用户取消选择，不报错
      return toast((r && r.msg) || '导出失败', 'err');
    }
    const mb = (r.size / 1024 / 1024).toFixed(1);
    if (state) state.textContent = `已导出 ${mb} MB`;
    toast(`数据已导出：${r.path}`, 'ok');
  } catch (e) {
    if (state) state.textContent = '';
    toast('导出出错：' + ((e && e.message) || e), 'err');
  } finally {
    btn.disabled = false;
  }
}

async function doImportAdmPackage() {
  const btn = $('importAdmBtn');
  const state = $('pvnImportState');
  btn.disabled = true;
  if (state) state.textContent = '正在导入，请稍候…';
  try {
    const r = await API.import_data_package();
    if (!r || !r.ok) {
      if (state) state.textContent = '';
      if (r && r.cancelled) return;
      return toast((r && r.msg) || '导入失败', 'err');
    }
    if (state) state.textContent = `已恢复 ${r.games} 款游戏`;
    toast(`SynthKeep 数据包已导入：共 ${r.games} 款游戏`, 'ok');
    // 数据包里可能含主题/设置，全部重新加载
    await applyThemeFromBackend();
    await Promise.all([refreshGames(), refreshGroups(), refreshTags(), loadPlayStats()]);
    await loadSettings();
    await loadLE();
    render();
  } catch (e) {
    if (state) state.textContent = '';
    toast('导入出错：' + ((e && e.message) || e), 'err');
  } finally {
    btn.disabled = false;
  }
}
let toastTimer;
function toast(msg,type=''){
  const t=$('toast'); t.textContent=msg; t.className='toast '+type; t.style.display='block';
  clearTimeout(toastTimer); toastTimer=setTimeout(()=>t.style.display='none',2800);
}
function esc(s){ return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function nameFromPath(p){ const n=p.split(/[\\/]/).pop(); return n.replace(/\.exe$/i,''); }
function fmtDur(sec){
  sec=Math.floor(sec||0); const h=Math.floor(sec/3600), m=Math.floor(sec%3600/60), s=sec%60;
  if(h) return `${h}小时${m}分`; if(m) return `${m}分${s}秒`; return `${s}秒`;
}
function fmtDate(ts){
  const d=new Date(ts*1000); const now=new Date();
  const same=d.toDateString()===now.toDateString();
  if(same) return '今天 '+d.toTimeString().slice(0,5);
  return `${d.getMonth()+1}月${d.getDate()}日`;
}
/* 图标 */
function playIcon(){return '<svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';}
function clockIcon(){return '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>';}
function diskIcon(){return '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18v12H3z"/><path d="M7 6v3M7 15v3"/></svg>';}
function editIcon(){return '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2 2 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>';}
function trashIcon(){return '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v5M14 11v5"/></svg>';}
function saveIcon(){return '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 4h13l3 3v13H4z"/><path d="M8 4v5h8V4M8 20v-6h8v6"/></svg>';}
function starIcon(){return '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="m12 2 3 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.9 21l1.2-6.8-5-4.9 6.9-1Z"/></svg>';}
