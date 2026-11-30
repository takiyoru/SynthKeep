# -*- coding: utf-8 -*-
"""SynthKeep 后端：游戏库、分组、进程计时、封面/皮肤文件管理。低占用设计：无第三方重依赖。"""
import os
import re
import sys
import json
import zipfile
import unicodedata
import time
import stat
import struct
import shutil
import string
import platform
import subprocess
import threading
import uuid
from pathlib import Path

# v2.3：内置二次元手游名录（本地资料补充，不联网也能命中）
try:
    import anime_mobile_catalog as _CATALOG_MOD
except Exception:          # 名录缺失时静默降级，绝不影响主程序启动
    _CATALOG_MOD = None

# ---------- 路径：数据目录固定在 exe 根目录 ----------
def _real_exe():
    """当前进程的真实 exe 路径；纯源码运行（python.exe）返回空串。

    v5.0.1：不能只看 sys.frozen——Nuitka 不设置该标记，而且它的 sys.executable
    在部分模式里指向 dist 下的 python.exe（甚至可能不存在）。所以先看
    argv[0]（用户双击的那个 exe），再看 sys.executable 是否像个真正的程序。
    """
    cands = []
    try:
        if sys.argv and sys.argv[0]:
            cands.append(os.path.abspath(sys.argv[0]))
    except Exception:
        pass
    try:
        if sys.executable:
            cands.append(os.path.abspath(sys.executable))
    except Exception:
        pass
    for c in cands:
        base = os.path.basename(c).lower()
        if c.lower().endswith(".exe") and not base.startswith("python") and os.path.isfile(c):
            return c
    return ""


def app_root():
    """打包后为 exe 所在目录，开发态为源码目录。"""
    exe = _real_exe()
    if exe:
        return Path(exe).resolve().parent
    # 开发态：源码独立放在 GameAdm_Source，数据目录跟随源码目录
    return Path(__file__).resolve().parent

ROOT = app_root()


def _resolve_data_dir():
    """v2.2 更名 SynthKeep：数据目录改为 SynthKeep_Data。

    依次兼容历史目录 SynthLib_Data / GameAdm_Data，找到就改名迁移；改名失败
    （比如被占用）就继续用旧目录，宁可用旧名字也绝不丢数据。
    """
    # v1.6.0：调试/预览用——SYNTHKEEP_DATA_DIR 可把数据目录指到别处（复制一份
    # 真实库来试皮肤，不碰正在运行的那份）；未设置时行为与以前完全一致。
    _override = os.environ.get("SYNTHKEEP_DATA_DIR")
    if _override:
        try:
            _p = Path(_override).expanduser().resolve()
            _p.mkdir(parents=True, exist_ok=True)
            return _p
        except Exception:
            pass
    new_dir = ROOT / "SynthKeep_Data"
    if new_dir.exists():
        return new_dir
    for old_name in ("SynthLib_Data", "GameAdm_Data"):
        old_dir = ROOT / old_name
        if old_dir.exists():
            try:
                old_dir.rename(new_dir)
                return new_dir
            except Exception:
                return old_dir
    return new_dir


DATA = _resolve_data_dir()
COVERS = DATA / "covers"
GROUP_COVERS = DATA / "group_covers"   # v2.9 分组文件夹封面
SKINS = DATA / "skins"
MUSIC = DATA / "music"                  # v2.11 背景音乐：用户添加的音频文件副本
SAVES = DATA / "saves"                  # v1.4.0 存档自动备份：saves/<gid>/<备份id>.zip
DB_FILE = DATA / "library.json"
THEME_FILE = DATA / "theme.json"
SETTINGS_FILE = DATA / "settings.json"
HISTORY_FILE = DATA / "history.json"   # v1.3 每日游玩时长明细
SYSINFO_FILE = DATA / "system_info.json"  # v1.3.4 本机配置缓存（仅点「重新读取」才刷新）
MUSIC_FILE = DATA / "music.json"       # v2.11 播放列表元数据（曲目/来源/音量）

for d in (DATA, COVERS, GROUP_COVERS, SKINS, MUSIC):
    d.mkdir(parents=True, exist_ok=True)

# 旧版默认分组 id：仅用于升级时把「未分组」迁移为未分类
DEFAULT_GROUP_ID = "_default"


def _new_id(prefix):
    """v4.5：生成不碰撞的内部 ID。毫秒时间戳同一毫秒内会重复，追加 uuid 段。"""
    return "%s%d%s" % (prefix, int(time.time() * 1000), uuid.uuid4().hex[:6])


def _gid_set(gids):
    """v4.5：归一化 gids——单字符串包成单元素集合，防止退化成「全库」操作。"""
    if isinstance(gids, str):
        return {gids} if gids else None
    if isinstance(gids, (list, tuple, set)) and gids:
        return set(gids)
    return None


def _safe_num(value, default=0.0, cast=float, lo=None, hi=None):
    """v4.5：数值安全转换——非法输入回退默认值，可选范围钳制。"""
    try:
        v = cast(value)
    except Exception:
        if default is None:
            return None
        v = cast(default)
    if lo is not None and v < lo:
        v = lo
    if hi is not None and v > hi:
        v = hi
    return v

# ---------- 存储 ----------
# v4.5：进程内读写锁——后台计时线程（_settle/_monitor_loop）与 API 调用
# 可能同时写库，RLock 保护单次文件写入，且可重入（外部已持锁时调用不死锁）。
_DB_LOCK = threading.RLock()

# v4.5：事件推送双通道。pywebview 从非 GUI 线程 evaluate_js 在部分平台会静默失败，
# 导致 pad_event（原生手柄导航 100% 依赖它）丢失。这里把事件同时放入线程安全队列，
# 前端高频轮询 pull_events 兜底，用递增序号去重。
_EVENT_QUEUE = []
_EVENT_SEQ = [0]
_EVENT_LOCK = threading.Lock()
_FONT_CACHE = None   # v4.7.3：本机字体族名缓存（首次读取注册表后复用）


def _load_json(path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        # v4.5：文件损坏时保留现场，避免下次保存用默认值覆盖导致整库丢失
        try:
            bak = path.with_name("%s.corrupt-%s" % (path.name, time.strftime("%Y%m%d-%H%M%S")))
            shutil.copy2(path, bak)
        except Exception:
            pass
    except Exception:
        pass
    return default


def _save_json(path, obj):
    # v4.5：原子写——先写临时文件再 os.replace，避免写入中途崩溃留下半截 JSON
    # v4.6.5：Windows 上 os.replace 可能因目标文件被占用/只读而抛 WinError 5，
    #         此时去掉只读属性重试，再不行就退化为直接覆盖写——宁可短暂非原子，
    #         也不能让用户「点一下透明度就报错」。
    with _DB_LOCK:
        tmp = path.with_name("%s.tmp-%d" % (path.name, threading.get_ident()))
        text = json.dumps(obj, ensure_ascii=False, indent=2)
        try:
            tmp.write_text(text, encoding="utf-8")
        except Exception:
            tmp = None
        if tmp is not None:
            try:
                os.replace(tmp, path)
                return
            except Exception:
                # 目标被占用/只读：尝试解除只读后再替换
                try:
                    if path.exists():
                        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
                    os.replace(tmp, path)
                    return
                except Exception:
                    pass
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
        # 最后兜底：直接覆盖写（非原子，但保证数据能落盘）
        try:
            if path.exists():
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except Exception:
            pass
        path.write_text(text, encoding="utf-8")

def _normalize_db(db):
    """兼容旧数据 + 保证分组结构完整 + v1.2 新字段。"""
    if not isinstance(db, dict):
        db = {}
    if "games" not in db or not isinstance(db["games"], list):
        db["games"] = []
    if "groups" not in db or not isinstance(db["groups"], list):
        db["groups"] = []
    # v2.10：彻底移除「未分组」分组；未分组游戏只属于「全部游戏」
    db["groups"] = [g for g in db["groups"] if g.get("id") != DEFAULT_GROUP_ID]
    for g in db["groups"]:
        g.setdefault("parent_id", "")
        g.setdefault("cover", "")
        # v3.0：三级「标签分组」标记（tag_id 非空即标签组，成员由标签动态决定）
        g.setdefault("tag_id", "")
        g.setdefault("is_tag", bool(g.get("tag_id")))
        if g.get("size") not in ("small", "medium", "large"):
            g["size"] = "medium"
        if g.get("parent_id") == g.get("id"):
            g["parent_id"] = ""
    valid_ids = {g["id"] for g in db["groups"]}
    # 父分组必须存在，否则提升为一级分组
    for g in db["groups"]:
        if g.get("parent_id") and g["parent_id"] not in valid_ids:
            g["parent_id"] = ""
    # 防御异常数据造成的父子环
    gmap = {g["id"]: g for g in db["groups"]}
    for g in db["groups"]:
        seen, cur, steps = {g["id"]}, g, 0
        while cur and cur.get("parent_id") and steps < 50:
            pid = cur["parent_id"]
            if pid in seen:
                g["parent_id"] = ""
                break
            seen.add(pid)
            cur = gmap.get(pid)
            steps += 1
    for g in db["games"]:
        if not g.get("group_id") or g["group_id"] == DEFAULT_GROUP_ID or g["group_id"] not in valid_ids:
            g["group_id"] = ""
        # v1.2 新增字段：旧数据补默认值
        g.setdefault("args", "")
        g.setdefault("run_as_admin", False)
        g.setdefault("run_japanese", False)
        g.setdefault("save_path", "")
        # v1.3 新增字段：标签 / 评分 / 评论
        g.setdefault("tags", [])
        g.setdefault("rating", None)   # None 表示未评分；0-10 浮点
        g.setdefault("comment", "")
        # v2.4 新增字段：原本名称（日文/英文原名）与 Bangumi 资料
        g.setdefault("name_orig", "")
        # v4.6.5：原名是否被用户手动改过——改过则在同步资料时优先用它查询
        g.setdefault("name_orig_manual", False)
        g.setdefault("bgm_rating", None)   # Bangumi 评分（0-10，community score）
        g.setdefault("bgm_id", "")         # Bangumi 条目 id
        g.setdefault("bgm_url", "")        # Bangumi 条目链接
        # v2.9：游戏简介（Bangumi → 萌娘百科 → Wikipedia 自动补全）
        g.setdefault("summary", "")
        # v3.0：开发商（Bangumi → VNDB → 萌娘百科 → Wikipedia 自动补全）
        g.setdefault("developer", "")
        # v3.11：Bangumi 账户数据（导入个人收藏时写入）
        g.setdefault("play_status", "")    # want / doing / done / onhold / dropped
        g.setdefault("bgm_rate", None)     # 玩家在 Bangumi 上的评分（0-10）
        g.setdefault("bgm_comment", "")    # 玩家在 Bangumi 上的评价
        # v1.4.0：Steam 关联（扫描本地 Steam 库时写入；exe 用 steam://rungameid/ 启动）
        g.setdefault("steam_appid", "")
    if "tags" not in db or not isinstance(db["tags"], list):
        db["tags"] = []   # 全局标签库 [{id,name,color}]
    return db

# v3.0 分组层级辅助（一级/二级/三级标签组）
def _group_depth(groups, gid):
    m = {g["id"]: g for g in groups}
    d, cur, guard = 0, m.get(gid), 0
    while cur and cur.get("parent_id") and guard < 20:
        d += 1
        cur = m.get(cur["parent_id"])
        guard += 1
    return d


def _group_subtree(groups, gid):
    """返回 gid 本身及其全部子孙的 id 集合。"""
    kids = {}
    for g in groups:
        kids.setdefault(g.get("parent_id") or "", []).append(g["id"])
    out, stack = set(), [gid]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.add(cur)
        stack.extend(kids.get(cur, []))
    return out


# v3.5 Bangumi OAuth 应用凭据（用户自行在 bgm.tv/dev/app 注册，仅 READ 权限）
# v5.2：凭据不入库——改为运行时读取。优先级：环境变量 BGM_CLIENT_ID/SECRET
#       → SynthKeep_Data/settings.json 的 bgm_client_id / bgm_client_secret。
BGM_REDIRECT_URI = "http://localhost:17321/callback"


def _bgm_keys():
    """读取 Bangumi OAuth 凭据（client_id, client_secret），找不到时返回空串。"""
    cid = os.environ.get("BGM_CLIENT_ID") or ""
    sec = os.environ.get("BGM_CLIENT_SECRET") or ""
    if not cid or not sec:
        try:
            st = load_settings()
            cid = cid or str(st.get("bgm_client_id") or "")
            sec = sec or str(st.get("bgm_client_secret") or "")
        except Exception:
            pass
    return cid, sec


def _read_clipboard_text():
    """v3.5：读取系统剪贴板纯文本（Windows 内置 API，零第三方依赖）。"""
    try:
        import ctypes
        from ctypes import wintypes
        CF_UNICODETEXT = 13
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.OpenClipboard.argtypes = [wintypes.HWND]
        u32.OpenClipboard.restype = wintypes.BOOL
        u32.GetClipboardData.argtypes = [wintypes.UINT]
        u32.GetClipboardData.restype = wintypes.HANDLE
        if not u32.OpenClipboard(None):
            return ""
        try:
            h = u32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return ""
            k32.GlobalLock.argtypes = [wintypes.HANDLE]
            k32.GlobalLock.restype = ctypes.c_void_p
            ptr = k32.GlobalLock(h)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr) or ""
            finally:
                k32.GlobalUnlock.argtypes = [wintypes.HANDLE]
                k32.GlobalUnlock(h)
        finally:
            u32.CloseClipboard()
    except Exception:
        return ""


def load_db():
    return _normalize_db(_load_json(DB_FILE, {}))

def save_db(db):
    _save_json(DB_FILE, _normalize_db(db))

def load_theme():
    t = _load_json(THEME_FILE, {})
    # 用默认值补全缺失字段，兼容旧主题文件（含 v1.2 的 bg_alpha）
    defaults = {
        "accent": "#7d55e6", "accent2": "#5666f7", "bg_image": "",
        "bg_color": "#12101e", "card_alpha": 0.85, "bg_alpha": 0.5,
        "font_scale": 1.0, "bg_version": 0,
        "color_mode": "light",  # v4.3.9: 默认浅色系；dark / light / system
        "text_color": "",       # v1.5.3 自定义文字色，空 = 跟随色调模式
    }
    for k, v in defaults.items():
        t.setdefault(k, v)
    return t

def save_theme(t):
    _save_json(THEME_FILE, t)

def load_settings():
    s = _load_json(SETTINGS_FILE, {})
    s.setdefault("le_path", "")   # Locale Emulator 主程序路径（全局）
    s.setdefault("le_guid", "")   # 选用的 LE 配置（profile）GUID
    # 游戏默认以普通权限(Medium IL)启动，兼容 Magpie 等窗口工具；关闭则全部继承管理员权限
    s.setdefault("unelevated_game", True)
    s.setdefault("autostart", False)   # v1.3 开机自启动
    s.setdefault("grid_cols", 6)       # v1.5 游戏库每行卡片数（5-8）
    s.setdefault("display_mode", "vertical")   # v2.5 翻页模式：vertical / horizontal / paged
    s.setdefault("cover_shape", "portrait")    # v2.5 封面比例：portrait / landscape / square
    # v4.6：离线模式 / 大屏模式已下线——旧配置里若为 True 会导致联网被静默阻断，
    # 这里强制归零，保证所有联网功能始终可用
    s["offline_mode"] = False
    s["bigscreen"] = False
    return s

def save_settings(s):
    _save_json(SETTINGS_FILE, s)


# ---------- v2.0 离线模式：全局网络开关 ----------
class OfflineModeError(RuntimeError):
    """离线模式下尝试联网时抛出，由各入口转成友好提示。"""
    pass


def offline_enabled():
    """是否处于离线模式。直接读设置文件，改开关后无需重启进程即时生效。"""
    try:
        return bool(load_settings().get("offline_mode", False))
    except Exception:
        return False


def _require_online():
    """网络层统一闸门：离线时立即拒绝，避免任何对外连接。"""
    if offline_enabled():
        raise OfflineModeError("离线模式已开启，联网功能不可用")


def _offline_result():
    """给前端 API 的统一离线返回值。"""
    return {"ok": False, "offline": True,
            "msg": "离线模式已开启，请在 设置 → 运行模式 中关闭后再使用联网功能"}

# ---------- Locale Emulator 集成（v1.3.2） ----------
LEPROC = "LEProc.exe"

def _exe_from_cmd(cmd):
    """从右键命令里抠出 exe 路径：`"D:\\LE\\LEProc.exe" "-runas" "{guid}" "%1"`"""
    m = re.match(r'\s*"([^"]+\.exe)"', cmd or "", re.I)
    if m:
        return m.group(1)
    m = re.match(r'\s*([^\s"]+\.exe)', cmd or "", re.I)
    return m.group(1) if m else ""

def _le_from_registry():
    """LE 的右键菜单若以命令行形式注册，可直接读到 LEProc 路径。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    paths = [
        (winreg.HKEY_CLASSES_ROOT, r"*\shell\LocaleEmulator"),
        (winreg.HKEY_CLASSES_ROOT, r"exefile\shell\LocaleEmulator"),
        (winreg.HKEY_CLASSES_ROOT, r"Directory\shell\LocaleEmulator"),
    ]
    for hive, base in paths:
        # 1) 直接命令
        try:
            with winreg.OpenKey(hive, base + r"\command") as k:
                exe = _exe_from_cmd(winreg.QueryValueEx(k, "")[0])
                if exe and os.path.isfile(exe):
                    return exe
        except OSError:
            pass
        # 2) 级联菜单：\shell\<项>\command
        try:
            with winreg.OpenKey(hive, base + r"\shell") as k:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(k, i); i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(hive, f"{base}\\shell\\{sub}\\command") as ck:
                            exe = _exe_from_cmd(winreg.QueryValueEx(ck, "")[0])
                            if exe and os.path.isfile(exe):
                                return exe
                    except OSError:
                        continue
        except OSError:
            pass
    return ""

def _le_roots():
    """候选安装根目录：Program Files、各盘根目录、用户目录等。"""
    roots = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "APPDATA", "ProgramData"):
        v = os.environ.get(env)
        if v:
            roots.append(v)
    if os.name == "nt":
        for ch in string.ascii_uppercase:
            base = f"{ch}:\\"
            if not os.path.isdir(base):
                continue
            roots += [os.path.join(base, "Program Files"), os.path.join(base, "Program Files (x86)"), base]
            try:
                for n in os.listdir(base):
                    if "locale" in n.lower():
                        roots.append(os.path.join(base, n))
            except Exception:
                pass
    seen, out = set(), []
    for r in roots:
        key = r.lower()
        if key not in seen:
            seen.add(key); out.append(r)
    return out

def find_le():
    """返回 (LEProc.exe 路径, 来源)。设置里的路径优先，其次注册表，最后扫盘。"""
    p = load_settings().get("le_path", "")
    if p and os.path.isfile(p):
        return p, "设置"
    p = _le_from_registry()
    if p:
        return p, "注册表"
    for root in _le_roots():
        direct = os.path.join(root, LEPROC)
        if os.path.isfile(direct):
            return direct, "自动检测"
        try:
            names = os.listdir(root)
        except Exception:
            continue
        for n in names:
            if "locale" not in n.lower():
                continue
            cand = os.path.join(root, n, LEPROC)
            if os.path.isfile(cand):
                return cand, "自动检测"
    return "", ""

def le_config_path(le_path):
    """LEConfig.xml 一般和 LEProc.exe 同目录。"""
    if not le_path:
        return ""
    cand = os.path.join(os.path.dirname(le_path), "LEConfig.xml")
    if os.path.isfile(cand):
        return cand
    alt = os.path.join(os.path.expandvars(r"%APPDATA%"), "LocaleEmulator", "LEConfig.xml")
    return alt if os.path.isfile(alt) else ""

def parse_le_profiles(cfg):
    """解析 LEConfig.xml 里的全局配置：Name / Guid / RunAsAdmin / Location。"""
    if not cfg or not os.path.isfile(cfg):
        return []
    try:
        text = Path(cfg).read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        return []
    out = []
    for m in re.finditer(r"<Profile\b([^>]*)>(.*?)</Profile>", text, re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        g = re.search(r'Guid\s*=\s*"([^"]+)"', attrs, re.I)
        if not g:
            continue
        n = re.search(r'Name\s*=\s*"([^"]*)"', attrs, re.I)
        admin = re.search(r"<RunAsAdmin>\s*(true|false)", body, re.I)
        loc = re.search(r"<Location>\s*([^<]*)</Location>", body, re.I)
        out.append({
            "guid": g.group(1),
            "name": (n.group(1) if n else g.group(1)),
            "admin": bool(admin and admin.group(1).lower() == "true"),
            "location": (loc.group(1).strip() if loc else ""),
        })
    return out

def load_history():
    """v1.3 每日时长明细：{gid: {YYYY-MM-DD: seconds}}。"""
    h = _load_json(HISTORY_FILE, {})
    return h if isinstance(h, dict) else {}

def save_history(h):
    _save_json(HISTORY_FILE, h)

# ---------- PotatoVN 导出包解析辅助（v1.4 数据导入） ----------
def _pv_val(v):
    """PotatoVN 的字段常包成 {Value, IsLock}，取出真正的值。"""
    if isinstance(v, dict):
        return v.get("Value")
    return v

def _pv_iso_ts(s):
    """ISO 时间串（2026-06-23T20:03:30.996+08:00）→ unix 时间戳；无效/占位返回 0。"""
    if not s or not isinstance(s, str):
        return 0
    if s.startswith("0001"):
        return 0
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(s.strip().replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0

def _pv_date_key(s):
    """PotatoVN 的 '2026/6/17' 日期键 → SynthKeep 的 'YYYY-MM-DD'；无法解析返回空串。"""
    m = re.match(r"\s*(\d{4})[/-](\d{1,2})[/-](\d{1,2})", str(s or ""))
    if not m:
        return ""
    return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))

# ---------- v1.7 一键导入：exe 启发式识别 ----------
_EXE_BLACKLIST = {
    "unins000.exe", "uninstall.exe", "setup.exe", "install.exe", "launcher.exe",
    "updater.exe", "update.exe", "crashreport.exe", "crashhandler.exe", "dxsetup.exe",
    "vcredist.exe", "directx_jun2010_redist.exe", "dotnetfx.exe", "dotnetfx40_full_x86_x64.exe",
    "vc_redist.x64.exe", "vc_redist.x86.exe", "openal32.exe", "physx_processor.exe",
    "ue4prereqsetup_x64.exe", "commonredist.exe", "activator.exe", "patcher.exe",
    "bootstrapper.exe", "gamelauncherhelper.exe", "easyanticheat_setup.exe",
}

# exe 名里出现这些词，通常是启动器/工具/依赖，而不是游戏本体
_EXE_BAD_WORDS = (
    "launcher", "prelauncher", "updater", "crash", "uninstall", "unins", "setup",
    "installer", "helper", "console", "redist", "vcredist", "dotnet", "directx",
    "dxsetup", "physx", "openal", "diagnostic", "resourcecompiler", "compiler",
    "benchmark", "patcher", "bootstrapper", "activation", "errorreport", "7za", "regsvr",
    "-test", "mux", "inject", "-page", "config", "vcredits", "vcruntime", "msvcp",
    "concrt", "hpatchz", "createdump", "webbooster", "safemode", "dxwebsetup", "oalinst",
    "crashhandler", "stateobjectcompiler", "d3dconfig", "versionselector", "overlayrenderer",
    "7z", "browser", "games", "install", "external", "webview", "bootstrap",
    "errrep", "errreport",
)
# v4.6.3：中文补丁/备份类关键词。galgame 目录普遍存在「免DVD补丁备份」「官方修正补丁备份」
# 「汉化补丁」「原版备份」这类子目录或 exe，此前只排除英文词，导致它们被整包当成一款游戏。
# 注意只用「补丁/备份/破解」等明确词，不单用「汉化」——否则会把「XX汉化版」游戏本目录误杀。
_PATCH_BAD_WORDS_CN = (
    "补丁", "备份", "破解", "免安装", "硬盘版", "绿色版", "綠色版",
    "修正档", "修正檔", "免dvd", "免cd", "nodvd", "nocd", "crack", "patch", "update",
    # v1.5.4：英文备份目录。实测 E:\galgame\爱之钥\Backup\アイカギ.exe 被当成另一款
    # 游戏入库——中文「备份」拦住了，英文 Backup 却漏了。只加带前缀/完整写法，
    # 不加裸 "bak"（会误伤 Baka 之类正常游戏名），也不加 "original"（会误伤
    # Divinity: Original Sin 这种带 original 的真游戏名）。
    "backup", "_bak", "-bak", "bak_", "原版", "旧版",
)

# v1.5.4：只在 **exe 名** 上判定的中文安装/卸载词。不能塞进 _PATCH_BAD_WORDS_CN，
# 因为那张表也用于目录名，而「XX安装版」这种目录恰恰是游戏本体。
# 实测：《对异形活祭神官缇娜》 汉化1.1安装与卸载程序.exe 被当成游戏主程序入库。
_EXE_BAD_WORDS_CN = ("安装", "卸载", "汉化包", "注册表", "说明", "readme")


def _is_patch_like(name):
    """判断目录名 / exe 名是否像补丁、备份、汉化等非游戏本体。"""
    low = str(name or "").strip().lower()
    if not low:
        return False
    return any(w in low for w in _PATCH_BAD_WORDS_CN)


# v1.5.3：语言分支目录。galgame（尤其 KIRIKIRI/XP3 引擎）常把一个游戏拆成
# 「其他语言 / 日语 / 繁体 / 简体中文 / English」等子目录，每个里面都有同名 exe。
# 它们是同一款游戏的语言版本，不是独立游戏——以前会被各自扫成一条记录，
# 结果「未知游戏」里出现「其他语言」这种名字，怎么都匹配不到资料。
# 只收明确的语言词，不用 jp/cn/tw 这类两字母（容易撞上正常游戏目录名）。
_LANG_DIR_WORDS = (
    "其他语言", "其它语言", "其他語言", "其它語言", "其他语言版", "语言", "語言",
    "语言包", "語言包", "多语言", "多語言",
    "日语", "日文", "日本語", "日语版", "日文版", "日本語版",
    "繁体", "繁體", "繁体中文", "繁體中文", "繁体版", "繁體版",
    "简体", "簡體", "简体中文", "簡體中文", "简体版", "簡體版",
    "中文", "中文版", "汉化", "漢化", "汉化版", "漢化版",
    "英文", "英文版", "english", "japanese", "chinese",
    # 单数 language 太容易撞上「Language of Love」这类正常游戏名，只留复数/明确词
    "languages", "locale", "localization", "localisation",
)


def _is_lang_dir(name):
    """目录名是否是「语言分支」文件夹（不是一款独立游戏）。

    只做完整名精确匹配，不按前缀切分——否则「Language of Love」会被切成
    「language」误判成语言目录。
    """
    low = str(name or "").strip().lower()
    if not low:
        return False
    return low in _LANG_DIR_WORDS
# 平台客户端自身目录，不能当成一款游戏
_PLATFORM_SKIP_DIRS = {
    "launcher", "launcher64", "engine", "overlay", "portal", "resources",
    "binaries", "redist", "_commonredist", "commonredist", "directx",
    "crashreporter", "crashreport", "support", "thirdparty", "cache",
}
_EXE_BAD_DIRS = {
    "_commonredist", "commonredist", "redist", "redistributable", "directx",
    "crashreporter", "crashreport", "support", "node_modules", "__pycache__",
    ".git", "d3d12_0", "d3d12", "thirdparty", "launcher", "overlay", "engine",
    "portal", "resources", "binaries", "cache", "crashsightlog",
}
# Steam 中不是游戏的共享运行库 / 运行时
_STEAM_NON_GAME_APPS = {"228980", "1070560", "1391110", "1628350", "1905180"}


def _is_meta_complete(g):
    """v4.6.4：判定一条游戏记录的资料是否齐全。

    用户定下的标准：**中文名 + 原名 + 开发商 + Bangumi 评分 + 封面** 五项齐备即算完整，
    不再要求必须抓到简介（有些冷门作品确实没有简介，不该因此被丢进「未知游戏」）。
    前端 isMetaComplete 使用同一套规则，改动时两边要同步。
    """
    def has(v):
        return bool(str(v or "").strip())
    return (has(g.get("name")) and has(g.get("name_orig"))
            and has(g.get("developer")) and g.get("bgm_rating") is not None
            and has(g.get("cover")))


def _norm_name(s):
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _name_tokens(s):
    """把 'The Witcher 3: Wild Hunt' 拆成可匹配的小词（含去复数）。"""
    out = []
    for t in re.findall(r"[a-z0-9]+", str(s or "").lower()):
        if len(t) >= 3:
            out.append(t)
            if t.endswith("s"):
                out.append(t[:-1])
        elif t.isdigit():
            out.append(t)
    return out


def _looks_like_game_exe(exe):
    """兼容旧调用：粗粒度判断一个 exe 是否像游戏主程序。"""
    p = Path(exe)
    low = p.name.lower()
    if low in _EXE_BLACKLIST:
        return False
    if any(w in low for w in _EXE_BAD_WORDS):
        return False
    return p.parent.name.lower() not in _EXE_BAD_DIRS


def _exe_score(exe, root, hint):
    """给候选 exe 打分；负数表示明确排除，分数越高越可能是游戏本体。"""
    p = Path(exe)
    if p.suffix.lower() != ".exe":
        return -999
    stem = p.stem.lower()
    if stem in _EXE_BLACKLIST or any(w in stem for w in _EXE_BAD_WORDS):
        return -999
    # v1.5.4：中文安装/卸载程序（「《XX》汉化1.1安装与卸载程序.exe」）不是游戏本体
    if any(w in p.stem for w in _EXE_BAD_WORDS_CN):
        return -999
    # v4.6.3：中文补丁/备份 exe（如「免DVD补丁备份.exe」「汉化补丁.exe」）不是游戏本体
    if _is_patch_like(p.stem):
        return -999
    try:
        rel = p.relative_to(root)
    except ValueError:
        return -999
    if any(part.lower() in _EXE_BAD_DIRS for part in rel.parts[:-1]):
        return -999
    # v4.6.3：exe 处在「免DVD补丁备份」「汉化补丁」这类子目录里，即使 exe 名正常也不是本体
    if any(_is_patch_like(part) for part in rel.parts[:-1]):
        return -999
    depth = max(0, len(rel.parts) - 1)
    score = 12 - depth * 3
    if p.parent == root:
        score += 6
    ref, sn = _norm_name(hint), _norm_name(stem)
    if ref and sn:
        if sn == ref:
            score += 40
        elif sn in ref or ref in sn:
            score += 22
        elif len(sn) >= 4 and len(ref) >= 4 and (sn[:5] in ref or ref[:5] in sn):
            score += 10
    for tok in set(_name_tokens(hint)):
        if tok in stem:
            score += 5
    # v4.8.9：galgame 一个目录里常有多个语言的启动程序（如 Game.exe / Game_cn.exe /
    # Game_CHS.exe），优先选中文版——用户实际要玩的是汉化版，抓错语言进去全是日文。
    # 用「分隔符 + 中文档位」匹配，避免把 china 这类普通词误判。
    if re.search(r"(?:^|[^a-z0-9])(?:cn|ch|chs|zh|zh_cn|zhcn|sc|simplified|schinese|simp)(?:$|[^a-z0-9])", stem):
        score += 30
    return score


def _find_game_exe(base, hint=None, max_depth=4):
    """在游戏安装目录里挑最可能的游戏主 exe：按游戏名匹配度 + 路径深度打分。"""
    try:
        base = Path(base)
        if not base.is_dir():
            return ""
        hint = hint or base.name
        best, best_score = "", 0
        for exe in _iter_game_exes(base, max_depth=max_depth, max_files=600):
            sc = _exe_score(exe, base, hint)
            if sc > best_score:
                best, best_score = str(exe), sc
        return best
    except Exception:
        return ""

def _find_game_exe_ranked(base, hint=None, max_depth=4, top=4):
    """同 _find_game_exe，但返回 [(分数, exe)] 排行榜。"""
    rows = []
    try:
        base = Path(base)
        if not base.is_dir():
            return rows
        hint = hint or base.name
        for exe in _iter_game_exes(base, max_depth=max_depth, max_files=600):
            sc = _exe_score(exe, base, hint)
            if sc > 0:
                rows.append((sc, str(exe)))
        rows.sort(key=lambda x: (-x[0], len(x[1])))
    except Exception:
        return []
    return rows[:max(1, int(top))]




def _platform_dirs(specs):
    """把 'ProgramFiles/Epic Games' 这类记号解析成真实路径（环境变量 + Program Files）。"""
    out = []
    env = dict(os.environ)
    for spec in specs:
        parts = spec.split("/")
        key = parts[0]
        if key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "APPDATA"):
            root = env.get(key)
            if not root:
                continue
            out.append(Path(root).joinpath(*parts[1:]))
        else:
            out.append(Path(spec))
    return out

def _scan_game_root(base):
    """扫描平台根目录（其每个子目录是一款游戏），返回 [(exe, name)]。"""
    res = []
    try:
        base = Path(base)
        if not base.is_dir():
            return res
        for gd in base.iterdir():
            if not gd.is_dir() or gd.name.lower() in _PLATFORM_SKIP_DIRS:
                continue
            exe = _find_game_exe(gd, hint=gd.name)
            if exe:
                res.append((exe, gd.name))
    except Exception:
        pass
    return res

def _iter_game_exes(root, max_depth=4, max_files=4000):
    """受控递归遍历 exe：限制深度与数量，跳过常见依赖目录。"""
    root = Path(root)
    count = 0
    skip_dirs = {"node_modules", "__pycache__", "redistributable", "_commonredist",
                 "CommonRedist", "DirectX", "redist", ".git"}
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            depth = Path(dirpath).relative_to(root).parts
            if len(depth) >= max_depth:
                dirnames[:] = []   # 不再深入，但本层的 exe 仍要检查
            else:
                dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for fn in filenames:
                if fn.lower().endswith(".exe"):
                    # v3.14：跳过工具/校验/存档文件夹 exe，避免它们被当成游戏本体
                    if _is_tool_exe(fn):
                        continue
                    count += 1
                    if count > max_files:
                        return
                    yield Path(dirpath) / fn
    except Exception:
        return

# ---------- v1.7.1 平台定位：注册表 + 跨盘游戏库 ----------
def _reg_values(paths, names):
    """读注册表字符串值（同时尝试 32/64 位视图）。"""
    out = []
    if os.name != "nt":
        return out
    try:
        import winreg
    except Exception:
        return out
    for hkey, sub in paths:
        for flag in (0, getattr(winreg, "KEY_WOW64_32KEY", 0), getattr(winreg, "KEY_WOW64_64KEY", 0)):
            try:
                with winreg.OpenKey(hkey, sub, 0, winreg.KEY_READ | flag) as k:
                    for n in names:
                        try:
                            v, _ = winreg.QueryValueEx(k, n)
                            if isinstance(v, str) and v.strip():
                                out.append(os.path.expandvars(v.strip()))
                        except OSError:
                            pass
            except OSError:
                pass
    return out


def _steam_roots():
    """从注册表 / 环境变量 / 运行中进程定位 Steam 安装目录（可能不在 C 盘）。"""
    roots = []
    if os.name == "nt":
        try:
            import winreg
            hkeys = (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)
        except Exception:
            hkeys = ()
        paths = []
        for h in hkeys:
            paths.append((h, r"Software\Valve\Steam"))
            paths.append((h, r"Software\WOW6432Node\Valve\Steam"))
        for v in _reg_values(paths, ["SteamPath", "InstallPath", "SourceInstallPath"]):
            if v:
                roots.append(v)
        # 便携版 Steam：从运行中的进程反查路径
        try:
            txt = _run_text(["powershell", "-NoProfile", "-Command",
                             "(Get-Process steam -ErrorAction SilentlyContinue).Path"], timeout=4)
            for line in txt.splitlines():
                line = line.strip()
                if line.lower().endswith("steam.exe"):
                    roots.append(str(Path(line).parent))
        except Exception:
            pass
    for envk in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(envk)
        if base:
            roots.append(str(Path(base) / "Steam"))
    uniq = []
    for r in roots:
        p = Path(r)
        if p.is_dir() and p not in uniq:
            uniq.append(p)
    return uniq


def _vdf_unescape(s):
    return s.replace(r"\\", "\\").replace(r"\/", "/").replace(r'\"', '"')


def _vdf_paths(text):
    """从 Steam VDF 里抓所有 "path" 值；新版/旧版 VDF 的空格差异都能处理。"""
    out = []
    for m in re.finditer(r'"path"\s*"([^"]*)"', text, re.I):
        p = _vdf_unescape(m.group(1)).strip()
        if p and os.path.isdir(p):
            out.append(p)
    return out


def _steam_libraries():
    """所有 Steam 库目录（安装目录 + libraryfolders.vdf 里的跨盘库）。"""
    libs = []
    for r in _steam_roots():
        if r not in libs:
            libs.append(r)
        vf = r / "steamapps" / "libraryfolders.vdf"
        if vf.is_file():
            try:
                for p in _vdf_paths(vf.read_text(encoding="utf-8", errors="ignore")):
                    pp = Path(p)
                    if pp.is_dir() and pp not in libs:
                        libs.append(pp)
            except Exception:
                pass
    return libs


# ---------- Steam 应用类型：区分「游戏」与「软件 / 工具」 ----------
# Steam 商店里除游戏外还有大量软件（Wallpaper Engine、OBS Studio、Blender、
# VTube Studio…），它们的 appmanifest 和游戏完全一样，只看清单/目录根本分不出来，
# 于是被整包当成游戏收进库。Steam 自己在 appinfo.vdf 里给每个 app 标了
# common.type（Game / Application / Tool / Music / Video / DLC…），按它判断才准。
_STEAM_META = {"key": None, "raw": b"", "strings": [], "types": {}, "non_game_dirs": None}


def _steam_appinfo_file():
    for r in _steam_roots():
        p = Path(r) / "appcache" / "appinfo.vdf"
        if p.is_file():
            return p
    return None


def _steam_load_appinfo():
    """读 appinfo.vdf 与键名字符串表（按文件 mtime 缓存，避免每次扫描重解析）。"""
    p = _steam_appinfo_file()
    if not p:
        return b"", []
    try:
        st = p.stat()
        key = (str(p), st.st_mtime, st.st_size)
    except Exception:
        return b"", []
    if _STEAM_META["key"] == key:
        return _STEAM_META["raw"], _STEAM_META["strings"]
    raw, strings = b"", []
    try:
        raw = p.read_bytes()
        # v29（2021 之后）：magic(4) universe(4) 字符串表偏移(8)，键名只存下标
        if len(raw) > 16 and raw[:4] == b"\x29\x44\x56\x07":
            off = struct.unpack_from("<Q", raw, 8)[0]
            if 0 < off < len(raw) - 4:
                n = struct.unpack_from("<I", raw, off)[0]
                pos, out = off + 4, []
                for _ in range(min(n, 2_000_000)):
                    e = raw.find(b"\0", pos)
                    if e < 0:
                        break
                    out.append(raw[pos:e].decode("utf-8", "ignore"))
                    pos = e + 1
                strings = out
    except Exception:
        raw, strings = b"", []
    _STEAM_META.update({"key": key, "raw": raw, "strings": strings,
                        "types": {}, "non_game_dirs": None})
    return raw, strings


def _steam_vdf_read(raw, pos, strings, depth=0):
    """解析 Steam 二进制 KV（键名用字符串表下标）。返回 (新位置, dict)。"""
    if depth > 32:
        raise ValueError("vdf too deep")
    out = {}
    while True:
        if pos >= len(raw):
            raise ValueError("vdf eof")
        t = raw[pos]
        pos += 1
        if t == 0x08:                     # 对象结束
            return pos, out
        ki = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        key = strings[ki] if ki < len(strings) else "#%d" % ki
        if t == 0x00:                     # 子对象
            pos, out[key] = _steam_vdf_read(raw, pos, strings, depth + 1)
        elif t == 0x01:                   # 字符串
            e = raw.find(b"\0", pos)
            if e < 0:
                raise ValueError("vdf eof")
            out[key] = raw[pos:e].decode("utf-8", "ignore")
            pos = e + 1
        elif t == 0x02:                   # int32
            out[key] = struct.unpack_from("<i", raw, pos)[0]
            pos += 4
        elif t in (0x03, 0x06):           # float / color：用不上，跳过
            pos += 4
        elif t == 0x07:                   # uint64
            pos += 8
        elif t == 0x0A:                   # int64
            pos += 8
        else:
            raise ValueError("vdf type %#x" % t)
    raise ValueError("vdf eof")


def _steam_app_type(appid):
    """查某个 appid 的类型（Game / Application / Tool…）；查不到返回空串。"""
    try:
        aid = int(appid)
    except Exception:
        return ""
    cache = _STEAM_META["types"]
    if aid in cache:
        return cache[aid]
    t = ""
    raw, strings = _steam_load_appinfo()
    if raw and strings:
        pat = b"\x02\x01\x00\x00\x00" + struct.pack("<I", aid)   # int32 + 键 appid
        pos = 0
        while True:
            i = raw.find(pat, pos)
            if i < 0:
                break
            pos = i + 1
            root = i - 5                    # 根对象：0x00 + 键下标(4)
            if root < 0 or raw[root] != 0x00:
                continue
            try:
                _, obj = _steam_vdf_read(raw, root, strings)
            except Exception:
                continue
            app = obj.get("appinfo") or {}
            if int(app.get("appid") or 0) != aid:
                continue
            t = str((app.get("common") or {}).get("type") or "")
            break
    cache[aid] = t
    return t


def _steam_is_game_app(appid):
    """这个 Steam app 是不是游戏。类型查不到时保守放行，绝不误删用户的游戏。"""
    t = _steam_app_type(appid)
    return (not t) or t.strip().lower() == "game"


def _steam_non_game_install_dirs():
    """已装的 Steam 应用里「不是游戏」的安装目录集合（小写绝对路径）。"""
    if _STEAM_META["non_game_dirs"] is not None:
        return _STEAM_META["non_game_dirs"]
    out = set()
    try:
        for lib in _steam_libraries():
            sa = lib / "steamapps"
            if not sa.is_dir():
                continue
            common = sa / "common"
            for mf in sa.glob("appmanifest_*.acf"):
                try:
                    txt = mf.read_text(encoding="utf-8", errors="ignore")
                    aid = re.search(r'"appid"\s+"(\d+)"', txt)
                    inst = re.search(r'"installdir"\s+"([^"]+)"', txt)
                    if not aid or not inst:
                        continue
                    if (aid.group(1) in _STEAM_NON_GAME_APPS
                            or not _steam_is_game_app(aid.group(1))):
                        out.add(str(common / inst.group(1)).lower())
                except Exception:
                    continue
    except Exception:
        pass
    _STEAM_META["non_game_dirs"] = out
    return out


def purge_steam_non_game_entries():
    """把之前误收进库的 Steam 软件/工具（如 Wallpaper Engine）清出库。

    只动 exe 明确落在「非游戏 Steam 应用」安装目录里的记录，其余一律不碰；
    返回被移除的条目名列表（改库前自动备份 library.json）。
    """
    dirs = _steam_non_game_install_dirs()
    if not dirs:
        return []
    try:
        db = load_db()
    except Exception:
        return []
    removed, keep = [], []
    for g in db.get("games") or []:
        exe = str(g.get("exe") or "").replace("/", "\\").lower()
        if exe and any(exe.startswith(d) for d in dirs):
            removed.append(str(g.get("name") or exe))
            continue
        keep.append(g)
    if removed:
        try:
            if DB_FILE.is_file():
                shutil.copy2(DB_FILE, DB_FILE.with_suffix(".json.bak-steamapp"))
        except Exception:
            pass
        db["games"] = keep
        save_db(db)
    return removed


def _scan_steam(emit=None):
    """扫描 Steam 全部库目录，返回 [{name, exe, platform}]。

    v5.0：按 appinfo.vdf 的 common.type 过滤掉软件/工具，只收真正的游戏。
    """
    libs = _steam_libraries()
    if emit:
        emit(12, "已定位 Steam 安装目录 %d 处，正在读取游戏库…" % len(_steam_roots()))
    if emit:
        emit(22, "发现 %d 个 Steam 库目录，正在解析游戏清单…" % len(libs))
    res, seen_dirs = [], set()
    non_game_dirs = set(_steam_non_game_install_dirs())   # 全是软件/工具的安装目录
    skip_names = {"steamworks shared", "steam controller configs"}
    for lib in libs:
        sa = lib / "steamapps"
        if not sa.is_dir():
            continue
        common = sa / "common"
        for mf in sa.glob("appmanifest_*.acf"):
            try:
                txt = mf.read_text(encoding="utf-8", errors="ignore")
                inst = re.search(r'"installdir"\s+"([^"]+)"', txt)
                if not inst:
                    continue
                base = common / inst.group(1)
                seen_dirs.add(str(base).lower())   # 先登记，避免兜底扫描重复收录
                appid = re.search(r'"appid"\s+"(\d+)"', txt)
                if appid and appid.group(1) in _STEAM_NON_GAME_APPS:
                    continue
                # v5.0：Steam 里的软件/工具（Wallpaper Engine、OBS、Blender…）不是游戏，
                # 它们的 appmanifest 和游戏一模一样，必须看 appinfo 的 common.type。
                if appid and not _steam_is_game_app(appid.group(1)):
                    non_game_dirs.add(str(base).lower())
                    continue
                nm = re.search(r'"name"\s+"([^"]+)"', txt)
                name = nm.group(1) if nm else inst.group(1)
                exe = _find_game_exe(base, hint=name)
                if exe:
                    res.append({"name": name, "exe": exe, "platform": "Steam"})
            except Exception:
                continue
        # 兜底：没有 appmanifest 的库目录，或漏登记的游戏
        if common.is_dir():
            try:
                for gd in common.iterdir():
                    if not gd.is_dir() or str(gd).lower() in seen_dirs or gd.name.lower() in skip_names:
                        continue
                    if str(gd).lower() in non_game_dirs:   # 已确认是软件/工具目录
                        continue
                    exe = _find_game_exe(gd, hint=gd.name)
                    if exe:
                        res.append({"name": gd.name, "exe": exe, "platform": "Steam"})
            except Exception:
                pass
    return res


def _uninstall_entries():
    """枚举卸载注册表里的全部 (DisplayName, InstallLocation)。"""
    out = []
    if os.name != "nt":
        return out
    try:
        import winreg
    except Exception:
        return out
    keys = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hkey, sub in keys:
        try:
            with winreg.OpenKey(hkey, sub) as parent:
                i = 0
                while True:
                    try:
                        child = winreg.EnumKey(parent, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(parent, child) as k:
                            try:
                                disp = str(winreg.QueryValueEx(k, "DisplayName")[0] or "")
                            except OSError:
                                disp = ""
                            try:
                                loc = str(winreg.QueryValueEx(k, "InstallLocation")[0] or "")
                            except OSError:
                                loc = ""
                            loc = os.path.expandvars(loc.strip())
                            if disp and loc and os.path.isdir(loc):
                                out.append((disp, loc))
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def _installed_app_locations(keywords):
    """从卸载注册表找匹配程序的安装目录（用于定位非 C 盘的平台客户端）。"""
    return [loc for disp, loc in _uninstall_entries()
            if any(kw in disp.lower() for kw in keywords)]


# ---------- 二次元手游 PC 端 / 聚合启动器 ----------
# (目录名, 平台, 显示名, 启动器相对路径, 游戏本体相对路径, 是否必须经过启动器)
_MOBILE_PC_DEFS = [
    ("Hypergryph Launcher", "鹰角启动器", "明日方舟：终末地",
     "Launcher.exe", "games/*/Endfield.exe", True),
    ("miHoYo Launcher", "米哈游启动器", "米哈游启动器",
     "launcher.exe", "games/*/*.exe", True),
    ("Neverness To Everness", "异环", "异环",
     "NTELauncher.exe", "NTELauncher/NTEGame.exe", True),   # v4.8.9：抓启动器，本体打不开
    ("Punishing Gray Raven", "战双帕弥什", "战双帕弥什",
     "launcher.exe", "", True),
    ("Wuthering Waves", "鸣潮", "鸣潮",
     "launcher.exe", "Wuthering Waves Game/Wuthering Waves.exe", True),   # v4.8.9：抓启动器
]


def _scan_mobile_launchers(emit=None):
    """扫描聚合启动器目录：区分「启动器 exe」和「实际计时的游戏 exe」。"""
    roots = []
    # 新名优先，兼容更名前设置过的旧环境变量
    env = (os.environ.get("SYNTHKEEP_MOBILE_ROOT")
           or os.environ.get("SYNTHLIB_MOBILE_ROOT")
           or os.environ.get("GAMEADM_MOBILE_ROOT", "")).strip()
    if env and Path(env).is_dir():
        roots.append(Path(env))
    for letter in "CDEFGH":
        p = Path("%s:\\mobile games" % letter)
        if p.is_dir() and p not in roots:
            roots.append(p)
    if emit:
        emit(72, "正在扫描二次元手游 PC 启动器（%d 个目录）…" % len(roots))
    res = []
    for root in roots:
        for dirname, platform, disp, launcher_rel, game_glob, need_launcher in _MOBILE_PC_DEFS:
            base = root / dirname
            if not base.is_dir():
                continue
            launcher = base / launcher_rel if launcher_rel else None
            has_launcher = bool(launcher and launcher.is_file())
            games = []
            if game_glob:
                games = [Path(x) for x in base.glob(game_glob)]
            if not games:
                games_dir = base / "games"
                if games_dir.is_dir():
                    try:
                        for gd in games_dir.iterdir():
                            if gd.is_dir():
                                exe = _find_game_exe(gd, hint=gd.name, max_depth=3)
                                if exe:
                                    games.append(Path(exe))
                    except Exception:
                        pass
            for ge in games:
                name = disp
                # 米哈游聚合启动器下可能同时装了多款游戏
                if dirname == "miHoYo Launcher" and ge.parent.name:
                    name = _MIHOYO_NAMES.get(ge.parent.name, disp)
                if need_launcher:
                    # v4.8.9：必须经启动器的手游，缺启动器时绝不能退而抓本体
                    # （本体 exe 单独启动会报错/打不开），只收启动器一次即可
                    if has_launcher and not any(r.get("exe") == str(launcher) and r.get("name") == name for r in res):
                        res.append({"name": name, "exe": str(launcher), "platform": platform,
                                    "launcher_game": True, "watch_exe": str(ge)})
                else:
                    res.append({"name": name, "exe": str(ge), "platform": platform})
            if not games and has_launcher:
                # 游戏本体尚未安装：仍收录启动器，方便统一打开
                res.append({"name": disp, "exe": str(launcher), "platform": platform})
    return res


_MIHOYO_NAMES = {
    "Genshin Impact Game": "原神",
    "Star Rail Game": "崩坏：星穹铁道",
    "Honkai Impact 3rd Game": "崩坏3",
    "Zenless Zone Zero Game": "绝区零",
}

# ---------- 进程存活检测（跨平台，零依赖） ----------
def _run_text(cmd, timeout=5):
    """跑系统命令并容错解码：Windows 进程列表是本地代码页(mbcs)，
    直接 text=True 在 UTF-8 模式的解释器里会解码崩溃。"""
    kwargs = dict(capture_output=True, timeout=timeout, creationflags=0x08000000 if os.name == "nt" else 0)
    if os.name == "nt":
        kwargs.update(encoding="mbcs", errors="replace")
    else:
        kwargs.update(text=True, errors="replace")
    try:
        return subprocess.run(cmd, **kwargs).stdout or ""
    except Exception:
        return ""

def _process_snapshot():
    """用 Toolhelp32 读进程快照，返回 {pid: 镜像名小写}。
    不用 tasklist：GUI 进程里 PATH/控制台可能不可靠，而且解析文本容易出错。"""
    if os.name != "nt":
        return {}
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD),
                        ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", wintypes.LONG),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260)]

        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID = ctypes.c_void_p(-1).value
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID:
            return {}
        out = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out[int(entry.th32ProcessID)] = entry.szExeFile.lower()
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        return out
    except Exception:
        return {}

def process_path(pid):
    """v1.4.0：取进程的可执行文件完整路径（QueryFullProcessImageNameW）。

    用它替代「进程名」做游戏归属判定：同名进程（如多个 python.exe / 启动器外壳）
    不会误判；PID 若被系统复用，路径不匹配也能识别出来。取不到返回空串。
    """
    if not pid or os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                        wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
            k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value.replace("\\", "/").lower()
            return ""
        finally:
            k32.CloseHandle(h)
    except Exception:
        return ""


def foreground_pids():
    """v1.4.0：当前前台窗口所属进程的 PID 集合（失焦暂停计时用）。

    Win32 GetForegroundWindow + GetWindowThreadProcessId，只读、开销极小。
    """
    if os.name != "nt":
        return set()
    try:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return set()
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        out = {int(pid.value)} if pid.value else set()
        # 前台可能是启动器/代理窗口，取其父进程链也一并算「游戏在前台」
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                            ("th32ProcessID", wintypes.DWORD),
                            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                            ("th32ParentProcessID", wintypes.DWORD),
                            ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                            ("szExeFile", wintypes.WCHAR * 260)]
            snap = k32.CreateToolhelp32Snapshot(0x2, 0)
            if snap and snap != ctypes.c_void_p(-1).value:
                e = PROCESSENTRY32W(); e.dwSize = ctypes.sizeof(e)
                k32.Process32FirstW(snap, ctypes.byref(e))
                while True:
                    if int(e.th32ProcessID) in out and e.th32ParentProcessID:
                        out.add(int(e.th32ParentProcessID))
                    if not k32.Process32NextW(snap, ctypes.byref(e)):
                        break
                k32.CloseHandle(snap)
        except Exception:
            pass
        return out
    except Exception:
        return set()


def pid_alive(pid):
    """Win32 句柄探测；失败再退回 tasklist。"""
    if not pid:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            SYNCHRONIZE = 0x00100000
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, int(pid))
            if not h:
                return False
            try:
                WAIT_TIMEOUT = 0x102
                return k32.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
            finally:
                k32.CloseHandle(h)
        except Exception:
            pass
        try:
            out = _run_text(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=3)
            return str(pid) in out
        except Exception:
            return True  # 检测失败时保守认为存活，避免误结束计时
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

def process_pids_by_name(exe_name):
    """返回镜像名等于 exe_name 的进程 PID 集合（用于提权/LE 启动后的存活检测）。"""
    if os.name != "nt" or not exe_name:
        return set()
    name_l = exe_name.lower()
    snap = _process_snapshot()
    if snap:
        return {pid for pid, name in snap.items() if name == name_l}
    # 兜底：快照拿不到时走 tasklist
    try:
        out = _run_text(["tasklist", "/FO", "CSV", "/NH"], timeout=5)
        result = set()
        for line in out.splitlines():
            parts = line.strip().split('","')
            if not parts or parts[0].lstrip('"').lower() != name_l:
                continue
            if len(parts) >= 2:
                try:
                    result.add(int(parts[1]))
                except ValueError:
                    pass
        return result
    except Exception:
        return set()

def launch_elevated(exe, args, cwd):
    """通过 ShellExecuteW(runas) 触发 UAC 提权启动。返回 (ok, msg)。"""
    if os.name != "nt":
        return False, "仅 Windows 支持提权启动"
    try:
        import ctypes
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, (args or None), (cwd or None), 1  # SW_SHOWNORMAL
        )
        code = int(ret)
        if code > 32:
            return True, ""
        if code == 5:
            return False, "已取消提权授权（UAC），游戏未启动"
        if code == 2:
            return False, "游戏文件未找到"
        return False, f"提权启动失败（错误码 {code}）"
    except Exception as e:
        return False, f"提权启动失败：{e}"

class UnelevatedProc:
    """CreateProcessWithTokenW 创建的进程句柄封装，模拟 Popen 的 pid/poll 接口。"""
    def __init__(self, pid, h_process):
        self.pid = pid
        self._h = h_process
        self._returncode = None
        # 复用同一个 WinDLL 实例，确保 64 位 HANDLE 的 argtypes 已声明、句柄不被截断
        import ctypes
        from ctypes import wintypes
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._k32.WaitForSingleObject.restype = wintypes.DWORD
        self._k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k32.CloseHandle.restype = wintypes.BOOL

    def poll(self):
        if self._returncode is not None:
            return self._returncode
        try:
            WAIT_OBJECT_0 = 0
            r = self._k32.WaitForSingleObject(self._h, 0)
            if r == WAIT_OBJECT_0:
                self._returncode = 0
                self._k32.CloseHandle(self._h)
                return 0
            return None  # WAIT_TIMEOUT=258：仍在运行；WAIT_FAILED 保守视为存活
        except Exception:
            return None

def launch_unelevated(exe, args, cwd):
    """借用 explorer.exe 的中完整性令牌(Medium IL)启动游戏。

    SynthKeep 自身因 uac_admin 以管理员权限运行，若直接用 subprocess.Popen 启动，
    游戏会继承 High IL，导致 Magpie 等窗口挂钩/注入类工具必须也以管理员运行（UIPI 限制）。
    此方法让游戏回到普通权限，同时保留 SynthKeep 自身提权（用于启动需管理员的游戏）。
    返回 (ok, proc_or_None, msg)。
    """
    if os.name != "nt":
        return False, None, "仅 Windows 支持降权启动"
    try:
        import ctypes
        from ctypes import wintypes
        # 关键：必须用 use_last_error=True 的 WinDLL，否则 get_last_error() 恒为 0
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)

        class STARTUPINFO(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                        ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

        class PROCESS_INFORMATION(ctypes.Structure):
            _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

        # ---- Win32 函数签名：64 位下必须声明，否则 HANDLE 被截断导致调用失败 ----
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE)]
        adv.OpenProcessToken.restype = wintypes.BOOL
        adv.DuplicateTokenEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                                         wintypes.DWORD, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE)]
        adv.DuplicateTokenEx.restype = wintypes.BOOL
        adv.CreateProcessWithTokenW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPWSTR,
            wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR,
            ctypes.POINTER(STARTUPINFO), ctypes.POINTER(PROCESS_INFORMATION)]
        adv.CreateProcessWithTokenW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD

        # 1) 找到 shell(explorer.exe) 的进程 PID
        shell_pids = process_pids_by_name("explorer.exe")
        if not shell_pids:
            return False, None, "未找到 explorer.exe，无法降权启动"

        # 2) 打开其令牌并复制为主令牌
        PROCESS_QUERY_INFORMATION = 0x0400
        TOKEN_DUPLICATE = 0x0002
        TOKEN_QUERY = 0x0008
        SecurityImpersonation = 2
        TokenPrimary = 1
        MAXIMUM_ALLOWED = 0x02000000

        h_token_dup = None
        for spid in shell_pids:
            h_shell = k32.OpenProcess(PROCESS_QUERY_INFORMATION, False, spid)
            if not h_shell:
                continue
            h_token = wintypes.HANDLE()
            ok = adv.OpenProcessToken(h_shell, TOKEN_DUPLICATE | TOKEN_QUERY,
                                      ctypes.byref(h_token))
            k32.CloseHandle(h_shell)
            if not ok:
                continue
            h_dup = wintypes.HANDLE()
            ok = adv.DuplicateTokenEx(
                h_token, MAXIMUM_ALLOWED, None, SecurityImpersonation, TokenPrimary,
                ctypes.byref(h_dup))
            k32.CloseHandle(h_token)
            if ok:
                h_token_dup = h_dup
                break
        if not h_token_dup:
            return False, None, "复制 explorer 令牌失败"

        # 3) 启用本进程的 SeImpersonatePrivilege（CreateProcessWithTokenW 必需）
        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]
        class LUID_AND_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]
        class TOKEN_PRIVILEGES(ctypes.Structure):
            _fields_ = [("PrivilegeCount", wintypes.DWORD),
                        ("Privileges", LUID_AND_ATTRIBUTES * 1)]
        adv.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                              ctypes.POINTER(LUID)]
        adv.LookupPrivilegeValueW.restype = wintypes.BOOL
        adv.AdjustTokenPrivileges.argtypes = [
            wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(TOKEN_PRIVILEGES),
            wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
        adv.AdjustTokenPrivileges.restype = wintypes.BOOL
        TOKEN_ADJUST_PRIVILEGES = 0x0020
        SE_PRIVILEGE_ENABLED = 0x00000002
        h_self = wintypes.HANDLE()
        if adv.OpenProcessToken(k32.GetCurrentProcess(),
                                TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY,
                                ctypes.byref(h_self)):
            tp = TOKEN_PRIVILEGES()
            tp.PrivilegeCount = 1
            tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED
            if adv.LookupPrivilegeValueW(None, "SeImpersonatePrivilege",
                                         ctypes.byref(tp.Privileges[0].Luid)):
                adv.AdjustTokenPrivileges(h_self, False, ctypes.byref(tp), 0, None, None)
            k32.CloseHandle(h_self)

        # 4) 用该令牌创建进程（继承 Medium IL）
        cmdline = ctypes.create_unicode_buffer(
            f'"{exe}"' + ((" " + args) if args else ""))
        si = STARTUPINFO()
        si.cb = ctypes.sizeof(STARTUPINFO)
        pi = PROCESS_INFORMATION()
        LOGON_WITH_PROFILE = 0x00000001
        ok = adv.CreateProcessWithTokenW(
            h_token_dup, LOGON_WITH_PROFILE, None, cmdline, 0,
            None, (cwd or None), ctypes.byref(si), ctypes.byref(pi))
        err = ctypes.get_last_error()
        k32.CloseHandle(h_token_dup)
        if not ok:
            return False, None, f"降权创建进程失败（错误码 {err}）"
        if pi.hThread:
            k32.CloseHandle(pi.hThread)
        return True, UnelevatedProc(int(pi.dwProcessId), pi.hProcess), ""
    except Exception as e:
        return False, None, f"降权启动异常：{e}"

def session_alive(sess, now):
    """统一存活检测：先看进程句柄/PID；LE、提权这类"启动器先退出、游戏另起进程"
    的场景，改用启动前的进程名快照做差集判断。
    注意：降权启动（UnelevatedProc）也走同一条链路——外壳进程（LEProc）退出后
    必须能落到 name_probe，否则日语游戏会秒被判死、时长记 0。"""
    proc = sess.proc
    if proc is not None:
        try:
            if proc.poll() is None:
                return True
        except Exception:
            pass
    if sess.pid and pid_alive(sess.pid):
        # v1.4.0：PID 存活但路径已变（PID 被系统复用给别的程序）→ 判定游戏已退出。
        # 取不到路径时（权限/已退出）保守认为仍存活，避免误结算。
        if getattr(sess, "exe_path", ""):
            cur = process_path(sess.pid)
            cur = str(cur).replace("\\", "/").lower()
            want = str(sess.exe_path).replace("\\", "/").lower()
            if cur and os.path.basename(cur) != os.path.basename(want) \
                    and cur not in want and want not in cur:
                return False
        return True
    if sess.name_probe:
        np = sess.name_probe
        current = process_pids_by_name(np["exe_name"])
        new_pids = current - set(np["baseline"])
        if new_pids:
            np["seen"] = True
            return True
        # 进程启动宽限期：尚未检测到新进程时先不结算
        if not np.get("seen") and now < np.get("grace_until", 0):
            return True
    return False

# ---------- 运行时会话 ----------
class Session:
    """一个正在运行的游戏会话。"""
    __slots__ = ("game_id", "pid", "start", "proc", "name_probe",
                 "exe_path", "paused_seconds", "pause_since")
    def __init__(self, game_id, pid, proc=None, name_probe=None, exe_path=""):
        self.game_id = game_id
        self.pid = pid
        self.start = time.time()
        self.proc = proc
        self.name_probe = name_probe  # 无 PID 启动方式的进程名探测上下文
        self.exe_path = str(exe_path or "").replace("\\", "/").lower()  # 游戏本体路径（PID 复用校验）
        self.paused_seconds = 0.0    # 失焦累计秒数（结算时从总时长扣除）
        self.pause_since = None      # 本次失焦开始时刻；None 表示当前在前台

_sessions = {}          # game_id -> Session
_sessions_lock = threading.Lock()
_api_ref = {"api": None}  # 供计时线程回调前端
_last_game_running = False  # v4.7.8 音频闪避：上次推送的「是否有游戏在运行」状态
_blur_cfg = {"on": True, "at": 0.0}  # v1.4.0 失焦暂停开关缓存


def _webview2_runtime_version():
    """v4.7.8：从注册表读 WebView2 运行时版本（读不到返回空串）。"""
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in (r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients",
                        r"SOFTWARE\Microsoft\EdgeUpdate\Clients"):
                try:
                    k = winreg.OpenKey(root, sub + r"\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}")
                    v, _t = winreg.QueryValueEx(k, "pv")
                    if v and v != "0.0.0.0":
                        return v
                except OSError:
                    continue
    except Exception:
        pass
    return ""

# ---------- 工具 ----------
# 这些目录名只是游戏本体的子目录，不能当作安装根（否则 60G 的游戏只算几百 MB）
_SIZE_SKIP_DIRS = {
    "bin", "x64", "x64_dx11", "x64_dx12", "x86", "win64", "win32", "win32_x64",
    "game", "games", "binary", "binaries", "launcher", "retail", "release",
    "shipping", "client", "app", "data", "datapack", "ntelauncher", "content",
    "engine", "build", "dist", "runtime",
}


def _game_root_for(exe, watch_exe=""):
    """推断游戏安装根目录，用于统计占用空间。

    直接算 exe 所在目录会严重偏小：赛博朋克在 `bin/x64`、巫师 3 在 `bin/x64_dx12`、
    异环在 `NTELauncher`，这些子目录通常只有几百 MB，真正几十 GB 的资源在同级。
    """
    try:
        p = Path(watch_exe if (watch_exe and os.path.isfile(watch_exe)) else exe)
        if not p.name:
            return os.path.dirname(exe)
        parts = list(p.parts)
        low = [x.lower() for x in parts]
        # Steam 库：steamapps/common/<installdir> 才是游戏根
        if "steamapps" in low:
            i = low.index("steamapps")
            if i + 2 < len(parts) and low[i + 1] == "common":
                root = Path(*parts[:i + 3])
                if root.is_dir():
                    return str(root)
        # 其余平台：从 exe 所在目录往上跳，跳过 bin/x64/launcher 这类子目录
        cur = p.parent
        for _ in range(5):
            if not cur.is_dir() or cur.parent == cur:
                break
            if cur.name.lower() not in _SIZE_SKIP_DIRS:
                return str(cur)
            cur = cur.parent
        return str(p.parent)
    except Exception:
        return os.path.dirname(exe)


# PotatoVN 会在游戏名前加装饰符号标注内容要素（如 🎀 表示含萝莉角色），
# 这些不是名称的一部分，也不作为标签使用 —— 只保留我们自己生成的中文标签。
_PVN_NAME_PREFIX = re.compile(r"^\s*(?:[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]+\s*)+")


def _clean_pvn_name(raw):
    s = str(raw or "").strip()
    prev = None
    while prev != s:
        prev = s
        s = _PVN_NAME_PREFIX.sub("", s).strip()
    return s


# 这些目录是「公共库 / 系统目录」，绝不允许整体删除（检查路径末段）
_FORBIDDEN_DELETE_NAMES = {
    "steamapps", "common", "steam", "steamlibrary", "program files",
    "program files (x86)", "windows", "users", "programdata", "system32", "games",
    "galgame", "mobile games", "epic games", "ubisoft", "ea games", "wegame",
    # v4.5：补齐用户目录与临时目录（此前只查末段且不含这些，导致误删整个桌面/文档）
    "desktop", "documents", "downloads", "temp", "桌面", "文档", "下载",
}

# 出现于路径「任意一段」即拒绝：系统核心目录 / 用户个人目录。
# 这些绝不能作为待删游戏目录的父级——否则 exe 放桌面时会把整个桌面 rmtree 掉。
_CRITICAL_DELETE_NAMES = {
    "windows", "system32", "syswow64", "programdata", "program files",
    "program files (x86)", "users", "appdata", "desktop", "documents", "downloads",
    "pictures", "videos", "favorites", "temp", "tmp",
    "桌面", "文档", "下载", "图片", "视频", "收藏夹",
}

# 用户主目录本身及其一级子目录（桌面/文档/下载…）——整目录删除是灾难，直接拒绝
def _protected_home_dirs():
    dirs = set()
    try:
        h = Path.home().resolve()
        dirs.add(h)
        for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music",
                     "Videos", "Favorites", "Links", "桌面", "文档", "下载", "图片", "音乐", "视频"):
            dirs.add(h / name)
    except Exception:
        pass
    for env in ("USERPROFILE", "PUBLIC"):
        try:
            base = os.environ.get(env)
            if not base:
                continue
            b = Path(base).resolve()
            dirs.add(b)
            for name in ("Desktop", "Documents", "Downloads", "桌面", "文档", "下载"):
                dirs.add(b / name)
        except Exception:
            pass
    return dirs


def _can_delete_root(root, exe):
    """校验「整个游戏目录」能否安全删除，返回 (是否允许, 原因)。

    防呆重点（v4.5 加固）：
    ① 不能删盘符根；② 路径任意一段命中系统/用户目录即拒绝；
    ③ 待删目录是用户主目录或其一级子目录即拒绝；④ 公共库/系统目录末段拒绝；
    ⑤ exe 必须真的在待删目录内。
    """
    try:
        rp = Path(root).resolve()
        ep = Path(exe).resolve()
    except Exception:
        return False, "路径无效"
    if not rp.is_dir():
        return False, "目录不存在"
    if rp != ep.parent and rp not in ep.parents:
        return False, "游戏程序不在该目录内"
    parts = [x.lower() for x in rp.parts]
    if len(parts) <= 2:
        return False, "不能删除盘符根目录"
    # 任意一段命中系统/用户目录（此前只查末段，Desktop/Documents 全部漏网）
    if any(p in _CRITICAL_DELETE_NAMES for p in parts):
        return False, "该路径位于系统或用户个人目录，拒绝整体删除"
    # 用户主目录或其一级子目录（桌面/文档/下载…）
    try:
        if rp in _protected_home_dirs():
            return False, "该目录是用户个人文件夹，拒绝整体删除"
    except Exception:
        pass
    if parts[-1] in _FORBIDDEN_DELETE_NAMES:
        return False, "该目录是公共库或系统目录（%s）" % rp.name
    if len(parts) <= 3 and parts[-1] in ("bin", "x64", "win64", "game"):
        return False, "疑似公共目录，拒绝删除"
    return True, ""


def dir_size(path):
    """统计目录占用空间（字节）。用 scandir 递归，比 os.walk + getsize 快一截。"""
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total

def fmt_size(n):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"

def fmt_duration(sec):
    sec = int(sec or 0)
    h, m = sec // 3600, (sec % 3600) // 60
    return f"{h}小时{m}分" if h else f"{m}分钟"

def safe_name(name):
    return "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "game"

# ---------- 本机配置读取（纯标准库，按需调用，不常驻） ----------
def _reg_read(path, name):
    """读取注册表字符串值，失败返回空串。"""
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
        val, _ = winreg.QueryValueEx(key, name)
        winreg.CloseKey(key)
        return str(val).strip() if val is not None else ""
    except Exception:
        return ""

def _ram_gb(v):
    try:
        return round(int(v) / 1024 / 1024 / 1024, 1)
    except Exception:
        return 0

def _physical_memory():
    """通过 Win32 GlobalMemoryStatusEx 读取物理内存总量（字节）。"""
    if os.name != "nt":
        return 0
    try:
        import ctypes
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        return int(stat.ullTotalPhys)
    except Exception:
        return 0

def _logical_drives():
    """枚举 Windows 逻辑磁盘及其容量。"""
    drives = []
    if os.name != "nt":
        return drives
    try:
        import string
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if not os.path.exists(root):
                continue
            try:
                import ctypes
                free = ctypes.c_ulonglong(0)
                total = ctypes.c_ulonglong(0)
                ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                    ctypes.c_wchar_p(root), None,
                    ctypes.byref(total), ctypes.byref(free))
                if ok:
                    drives.append({
                        "name": f"{letter}:",
                        "total": fmt_size(total.value),
                        "free": fmt_size(free.value),
                        "total_bytes": total.value,
                        "free_bytes": free.value,
                    })
            except Exception:
                pass
    except Exception:
        pass
    return drives

# Win11 从 build 22000 起；Win10 最终版为 19045。注册表 ProductName 在 Win11 仍写作 "Windows 10"，不可信。
_WIN11_BUILD_MIN = 22000
# EditionID -> 友好版本名
_EDITION_FRIENDLY = {
    "Professional": "Pro", "ProfessionalWorkstation": "Pro for Workstations",
    "Core": "Home", "CoreCountrySpecific": "Home China", "CoreSingleLanguage": "Home SL",
    "Enterprise": "Enterprise", "EnterpriseN": "Enterprise N",
    "Education": "Education", "ProEducation": "Pro Education",
    "Starter": "Starter", "Ultimate": "Ultimate",
}
# 虚拟/串流/远程显示适配器关键词：这些不是物理显卡，不应出现在 GPU 列表
_VIRTUAL_GPU_KEYWORDS = (
    "virtual display", "virtual monitor", "virtual graphics", "gameviewer",
    "parsec", "microsoft basic display", "remote display", "remote desktop",
    "rdp", "dummy", "virtualbox", "vmware", "hyper-v", "hyperv",
    "mirror", "vnc", "sunshine", "streaming", "虚拟显示", "串流", "远程显示",
)

def _windows_display_name(prod, build, edition, install_type):
    """返回可靠的 Windows 展示名，修正 Win11 被注册表误标为 Win10 的问题。"""
    try:
        build_int = int(str(build).strip())
    except Exception:
        build_int = 0
    prod_l = (prod or "").lower()
    install_l = (install_type or "").lower()
    # Server / 非客户端保持原样，不做 Win11 推断
    if "server" in prod_l or install_l == "server":
        return prod or "Windows Server"
    is_win11 = build_int >= _WIN11_BUILD_MIN or "windows 11" in prod_l
    family = "Windows 11" if is_win11 else ("Windows 10" if "windows 10" in prod_l else (prod or "Windows"))
    if family.startswith("Windows 1") and (is_win11 or "windows 10" in prod_l):
        # 追加版本后缀（Pro/Home/...）：优先 EditionID，回退从 ProductName 提取
        ed = _EDITION_FRIENDLY.get((edition or "").strip(), "")
        if not ed:
            for token in ("Enterprise", "Education", "Professional", "Pro", "Home", "Ultimate"):
                if token.lower() in prod_l:
                    ed = "Pro" if token == "Professional" else token
                    break
        if ed:
            family += " " + ed
    return family

def _is_virtual_gpu(name):
    n = (name or "").lower()
    return any(k in n for k in _VIRTUAL_GPU_KEYWORDS)

def _ps_json(script, timeout=25):
    """执行一段 PowerShell 并解析其 JSON 输出（仅 Windows，按需调用）。失败返回 None。"""
    if os.name != "nt":
        return None
    try:
        # 强制 PowerShell 输出 UTF-8，避免中文（内存/磁盘型号）在 GBK 下解码失败
        wrapped = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $OutputEncoding=[System.Text.Encoding]::UTF8; " + script
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", wrapped],
            capture_output=True, timeout=timeout,
            creationflags=0x08000000  # CREATE_NO_WINDOW
        )
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        if not out:
            return None
        # 只取第一段 JSON（[{...}] 或 {...}）
        start = min([i for i in (out.find("["), out.find("{")) if i >= 0] or [-1])
        if start < 0:
            return None
        return json.loads(out[start:])
    except Exception:
        return None

# ---------- v1.7.4 游戏资料库查询（VNDB / Bangumi） ----------
_DB_UA = {"User-Agent": "SynthKeep/2.6.6 (local game manager)"}


def _system_proxy():
    """读取 Windows 系统代理（含 VPN / 加速器设置的全局代理），返回 host:port 或空串。

    只取 HTTP(S) 代理，不返回 socks（urllib 不原生支持 socks）。
    """
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            try:
                enabled = winreg.QueryValueEx(k, "ProxyEnable")[0]
            except OSError:
                enabled = 0
            if not enabled:
                return ""
            try:
                server = str(winreg.QueryValueEx(k, "ProxyServer")[0] or "").strip()
            except OSError:
                return ""
    except Exception:
        return ""
    if not server:
        return ""
    # 形如 http=127.0.0.1:5188;https=127.0.0.1:5188;socks=127.0.0.1:5180
    if "=" in server:
        parts = {}
        for item in server.split(";"):
            if "=" in item:
                key, _, val = item.partition("=")
                parts[key.strip().lower()] = val.strip()
        return parts.get("https") or parts.get("http") or ""
    return server


# 常见代理客户端默认端口（Clash / mihomo / v2rayN / Shadowsocks / 各类加速器）
_PROXY_PORTS = (7890, 7897, 10809, 7891, 1080, 10808, 2080, 8080, 8888,
                5188, 2180, 3128, 8118, 1087, 8889)
_NEED_PROXY_HOSTS = ("api.bgm.tv", "bgm.tv")
_PROXY_SCAN = {"value": "", "ts": 0.0}   # 端口扫描结果缓存
_PROXY_SCAN_LOCK = threading.Lock()      # v4.5：singleflight，避免并发请求同时全量扫端口


def _port_open(port, host="127.0.0.1", timeout=0.12):
    """本地端口是否有人监听（代理软件通常只监听环回地址）。"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _proxy_works(proxy_url, timeout=2.5):
    """验证某个端口是否真的是可用的 HTTP 代理：能连上 api.bgm.tv 即可。

    收到任何 HTTP 响应（含 4xx/5xx）都说明隧道建立成功，视为可用。
    v2.0：离线模式下直接判定不可用，不发起探测。
    """
    _require_online()
    import urllib.error
    import urllib.request
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        req = urllib.request.Request("https://api.bgm.tv/", headers=dict(_DB_UA))
        with opener.open(req, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def _find_working_proxy(force=False, ttl=180, verify_timeout=2.5):
    """找出本机真正能用的代理：先验系统代理，再把常见端口逐个试一遍。

    只有「真能连上 api.bgm.tv」的端口才算数，所以代理软件换了端口、或系统代理
    指向已停掉的端口，都能自动纠正。结果缓存 ttl 秒，避免每次请求都重扫。
    v2.0：离线模式下不扫端口、不探测，直接返回空。
    """
    if offline_enabled():
        return ""
    now = time.time()
    if not force and _PROXY_SCAN["ts"] and now - _PROXY_SCAN["ts"] < ttl:
        return _PROXY_SCAN["value"]

    # v4.5：singleflight——同一时刻只允许一个线程全量扫描，其余等待复用结果。
    # 嵌套并发（_gather_game_meta 5 路数据源同时到期）此前会叠加成网络风暴。
    with _PROXY_SCAN_LOCK:
        now = time.time()
        if not force and _PROXY_SCAN["ts"] and now - _PROXY_SCAN["ts"] < ttl:
            return _PROXY_SCAN["value"]

        cands = []
        sp = _system_proxy()
        if sp:
            cands.append("http://" + sp)
        for p in _PROXY_PORTS:
            px = "http://127.0.0.1:%d" % p
            if px not in cands and _port_open(p):
                cands.append(px)

        found = ""
        if cands:
            try:
                from concurrent.futures import ThreadPoolExecutor

                def probe(px):
                    return px if _proxy_works(px, verify_timeout) else ""

                with ThreadPoolExecutor(max_workers=min(6, len(cands))) as ex:
                    for r in ex.map(probe, cands):
                        if r and not found:
                            found = r          # 按候选顺序取第一个真正可用的
            except Exception:
                found = ""
        _PROXY_SCAN["value"] = found
        _PROXY_SCAN["ts"] = time.time()   # 扫描完成后才记时间
        return found


def _detect_proxy(url=""):
    """按「手动设置 → 系统代理/扫端口」返回可用代理 URL，空串表示直连。

    只有需要翻墙的站点（Bangumi）才做完整验证与端口扫描，避免给 VNDB 这类
    可直连的请求凭空增加探测耗时。
    """
    try:
        manual = (load_settings().get("proxy") or "").strip()
    except Exception:
        manual = ""
    if manual:
        return manual if "://" in manual else "http://" + manual

    try:
        import urllib.parse
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except Exception:
        host = ""

    if any(host == h or host.endswith("." + h) for h in _NEED_PROXY_HOSTS):
        return _find_working_proxy()

    sp = _system_proxy()
    return "http://" + sp if sp else ""


def _bgm_store_tokens(d):
    """保存 Bangumi OAuth 令牌到设置（模块级，供自动刷新共用）。"""
    s = load_settings()
    s["bgm_token"] = str(d.get("access_token") or "").strip()
    if d.get("refresh_token"):
        s["bgm_refresh_token"] = str(d["refresh_token"]).strip()
    if d.get("user_id"):
        s["bgm_user_id"] = d["user_id"]
    exp = d.get("expires_in")
    s["bgm_token_expiry"] = time.time() + float(exp) if exp else 0
    save_settings(s)


def _bgm_do_refresh():
    """用 refresh_token 续期，成功返回 True。"""
    rt = str(load_settings().get("bgm_refresh_token") or "").strip()
    if not rt:
        return False
    txt = _http_text("https://bgm.tv/oauth/access_token", {
        "grant_type": "refresh_token",
        "client_id": _bgm_keys()[0], "client_secret": _bgm_keys()[1],
        "refresh_token": rt,
        "redirect_uri": BGM_REDIRECT_URI,
    }, timeout=12, form=True)
    try:
        d = json.loads(txt)
    except Exception:
        return False   # v4.5：Bangumi 返回畸形响应时安全失败，由调用方兜底
    if not d.get("access_token"):
        return False
    _bgm_store_tokens(d)
    return True


def _http_text(url, data=None, timeout=6, headers=None, proxy=None, form=False):
    """HTTP 请求：优先「手动代理 → 系统代理 → 自动扫端口 → 直连」，任一成功即返回。

    不读取 http_proxy / https_proxy 环境变量，避免被外部注入的失效代理带偏；
    代理不可用时自动降级直连，保证无网络环境也能快速失败而不是卡住。

    v2.0：离线模式下在此统一拒绝，杜绝任何对外连接。
    """
    _require_online()
    import urllib.error
    import urllib.request

    hdr = dict(_DB_UA)
    if headers:
        hdr.update(headers)
    # v3.4：Bangumi 个人访问令牌 —— 只发给 api.bgm.tv，绝不泄漏到第三方域名。
    # 集中在这里注入，所有 Bangumi 调用点（v0 搜索/详情、旧接口搜索）自动生效。
    if "api.bgm.tv" in url and "Authorization" not in hdr:
        try:
            st = load_settings()
            tok = str(st.get("bgm_token") or "").strip()
            # v3.5：OAuth 令牌 7 天过期，到期前用 refresh_token 自动续期
            exp = float(st.get("bgm_token_expiry") or 0)
            if tok and exp and st.get("bgm_refresh_token") and time.time() > exp - 300:
                try:
                    if _bgm_do_refresh():
                        tok = str(load_settings().get("bgm_token") or "").strip()
                except Exception:
                    pass
            if tok:
                hdr["Authorization"] = "Bearer " + tok
        except Exception:
            pass
    body = None
    if data is not None:
        if form:
            import urllib.parse
            body = urllib.parse.urlencode(data).encode("utf-8")
            hdr["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            hdr["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, headers=hdr,
                                 method="POST" if body is not None else "GET")

    chain = []
    if proxy:
        px = proxy.strip()
        chain.append(px if "://" in px else "http://" + px)
    else:
        auto = _detect_proxy(url)
        if auto:
            chain.append(auto)
    chain.append("")          # 最后兜底直连

    last = None
    for attempt in range(2):          # 代理偶发抖动时重试一次，避免误判数据源不可用
        for p in chain:
            try:
                if p:
                    opener = urllib.request.build_opener(
                        urllib.request.ProxyHandler({"http": p, "https": p}))
                else:
                    # 空 ProxyHandler 显式绕过环境变量里的代理
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(req, timeout=timeout) as resp:
                    return resp.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as he:
                # v4.5：代理层错误（407 鉴权 / 502/503/504 网关）继续降级到下一个节点；
                # 直连或目标站点的真实业务错误（4xx/其余 5xx）才抛出，重试无意义。
                if p and getattr(he, "code", 0) in (407, 502, 503, 504):
                    last = he
                    continue
                raise
            except Exception as e:
                last = e
                continue
        # 第二轮重新探测一次代理（可能刚启动/刚切换节点）
        if attempt == 0 and any(h in url for h in _NEED_PROXY_HOSTS):
            fresh = _find_working_proxy(force=True)
            if fresh and fresh not in chain:
                chain.insert(0, fresh)
    if last:
        raise last
    raise RuntimeError("请求失败")


def _http_bytes(url, timeout=12, headers=None):
    """下载二进制内容（封面图）。代理链与 _http_text 一致，离线模式直接拒绝。"""
    _require_online()
    import urllib.request

    hdr = dict(_DB_UA)
    hdr.setdefault("Accept", "image/*,*/*;q=0.8")
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, headers=hdr, method="GET")

    chain = []
    auto = _detect_proxy(url)
    if auto:
        chain.append(auto)
    chain.append("")              # 兜底直连

    last = None
    for p in chain:
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": p, "https": p}) if p
                else urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as e:
            last = e
            continue
    if last:
        raise last
    raise RuntimeError("下载失败")


def _save_cover_bytes(raw, gid, url=""):
    """把下载到的封面字节写入 covers/<gid>.<ext>，返回库内相对路径。

    扩展名优先看 URL，其次看文件头，实在认不出按 jpg 处理（WebView2 能显示）。
    """
    if not raw or len(raw) < 512:
        return ""
    low = (url or "").lower().split("?")[0]
    ext = ""
    for e in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        if low.endswith(e):
            ext = ".jpg" if e == ".jpeg" else e
            break
    if not ext:
        if raw[:3] == b"\xff\xd8\xff":
            ext = ".jpg"
        elif raw[:8] == b"\x89PNG\r\n\x1a\n":
            ext = ".png"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ext = ".webp"
        elif raw[:3] == b"GIF":
            ext = ".gif"
        else:
            ext = ".jpg"
    try:
        (COVERS / f"{gid}{ext}").write_bytes(raw)
    except Exception:
        return ""
    # v3.18：清理其它扩展名的旧封面，避免换了图片格式后旧图残留
    for e in (".jpg", ".png", ".webp", ".gif"):
        if e != ext:
            try:
                old = COVERS / f"{gid}{e}"
                if old.exists():
                    old.unlink()
            except Exception:
                pass
    return f"covers/{gid}{ext}"


def _query_variants(q):
    """v4.3.2 搜索降级变体（用户指定顺序）：全名 → 去空格 → 去中段符号 → 去副标题主名。

    Bangumi 旧接口搜索对空格 / 符号敏感：「ハルウソ -Passing Memories-」整名 0 条，
    短名「ハルウソ」第 1 条就是正主（140431 春天的谎言）。
    注意变体不动 +／数字——代数标记不可削（アマカノ2+ ≠ アマカノ2）。
    """
    q = str(q or "").strip()
    out, seen = [], {q}

    def add(v):
        v = (v or "").strip()
        if v and len(v) >= 3 and v not in seen:
            seen.add(v)
            out.append(v)

    base = re.sub(r"\s+", "", q)
    if re.search(r"\s", q):
        add(base)                                       # 1) 去空格
    add(re.sub(r"[-－—–*＊~〜～・·×]", "", base))       # 2) 去中段符号
    if re.search(r"[-－—–]", q):                        # 3) 去副标题（取主名）
        # 截断点：空格或 CJK/假名 后紧跟横杠——『春天的谎言 -Passing Memories』（候选名
        # 清洗后尾部横杠已丢，副标题在中段）与『ハルウソ-Passing Memories』（条目原样）
        # 都能切出『春天的谎言』/『ハルウソ』；纯英文内连字（Half-Life）不受影响。
        m = re.search(r"(?:(?<=\s)|(?<=[\u4e00-\u9fff\u3040-\u30ff]))[-－—–].*$", q)
        add(q[:m.start()] if m else re.sub(r"\s*[-－—–]\s*[^-－—–]*[-－—–]\s*$", "", q))
    return out


def _query_vndb(keyword, limit=3, timeout=6, with_tags=False):
    """VNDB Kana API v2：POST /kana/vn，免鉴权只读。

    with_tags=True 时附带结构化标签（自动分类用；tags 必须指定子字段，否则 400）。
    """
    base = "title, alttitle, released, rating, image.url, description"
    if with_tags:
        base += ", tags{id,name,rating,category}"
    payload = {
        "filters": ["search", "=", keyword],
        "results": max(1, min(int(limit), 10)),
    }

    def fetch(fields):
        p = dict(payload)
        p["fields"] = fields
        return json.loads(_http_text("https://api.vndb.org/kana/vn", p, timeout=timeout))

    # v3.0：带 developers 字段取开发商；万一字段不被接受，降级重试，绝不影响原有查询
    try:
        data = fetch(base + ", developers{id,name,original}")
    except Exception:
        data = fetch(base)
    out = []
    for r in data.get("results", []):
        vid = str(r.get("id") or "")
        img = r.get("image")
        cover = img.get("url", "") if isinstance(img, dict) else ""
        # v3.0：VNDB 开发商（取第一个 developer）
        dev = ""
        devs = r.get("developers") or []
        if devs and isinstance(devs[0], dict):
            dev = devs[0].get("name") or devs[0].get("original") or ""
        item = {"source": "VNDB", "id": vid, "title": r.get("title") or "",
                "title_alt": r.get("alttitle") or "",
                "url": ("https://vndb.org/" + vid) if vid else "",
                "cover": cover or "", "released": r.get("released") or "",
                "rating": r.get("rating"), "developer": dev.strip(),
                "desc": (r.get("description") or "")[:1200]}
        if with_tags:
            item["tags"] = [{"name": str(t.get("name") or ""),
                             "rating": t.get("rating") or 0,
                             "category": t.get("category") or ""}
                            for t in (r.get("tags") or []) if t.get("name")]
        out.append(item)
    return out


def _query_bangumi(keyword, limit=3, timeout=8):
    """Bangumi API v0：POST /v0/search/subjects，只查「游戏」条目（type=4）。

    国内直连通常被阻断，函数内部会自动走系统代理（VPN / 加速器），失败由调用方降级。
    """
    txt = _http_text("https://api.bgm.tv/v0/search/subjects?limit=%d&offset=0" %
                     max(1, min(int(limit), 10)),
                     {"keyword": keyword, "filter": {"type": [4]}},
                     timeout=timeout)
    data = json.loads(txt)
    out = []
    for r in data.get("data", []):
        sid = str(r.get("id") or "")
        imgs = r.get("images") or {}
        rating = r.get("rating") or {}
        cn, orig = r.get("name_cn") or "", r.get("name") or ""
        out.append({"source": "Bangumi", "id": sid,
                    "title": cn or orig,
                    "title_alt": orig if (cn and orig and cn != orig) else "",
                    "url": ("https://bgm.tv/subject/" + sid) if sid else "",
                    "cover": imgs.get("common") or imgs.get("grid") or "",
                    "released": r.get("date") or "", "rating": rating.get("score"),
                    "votes": rating.get("total") or 0,
                    "desc": (r.get("summary") or "")[:300]})
    return out


_DB_FUNCS = {"VNDB": _query_vndb, "Bangumi": _query_bangumi}


# ---------- v1.9 自动化管理：多源资料聚合 ----------
def _query_bangumi_detail(subject_id, timeout=10):
    """Bangumi 条目详情：拿 tags（按 count 降序）、平台、简介。

    搜索接口不返回标签，只有详情接口有，所以自动打标签必须走这一步。
    """
    txt = _http_text("https://api.bgm.tv/v0/subjects/%s" % subject_id, timeout=timeout)
    d = json.loads(txt)
    tags = []
    for t in (d.get("tags") or []):
        try:
            tags.append({"name": str(t.get("name") or ""), "count": int(t.get("count") or 0)})
        except Exception:
            continue
    tags.sort(key=lambda x: x["count"], reverse=True)
    return {
        "id": str(d.get("id") or subject_id),
        "title": d.get("name_cn") or d.get("name") or "",
        "platform": d.get("platform") or "",
        "summary": (d.get("summary") or "")[:600],
        "tags": tags,
        "meta_tags": d.get("meta_tags") or [],
        "score": (d.get("rating") or {}).get("score"),
    }


def _query_moegirl(name, timeout=10):
    """萌娘百科：无公开搜索 API（action-notallowed），直接抓条目页的隐藏分类。

    萌百的分类名非常规范（「角色扮演游戏」「米哈游作品」「网络游戏」等），
    对判定游戏性质和题材很有用。
    """
    import urllib.parse
    url = "https://zh.moegirl.org.cn/" + urllib.parse.quote(str(name))
    page = _http_text(url, timeout=timeout,
                      headers={"Accept": "text/html,application/xhtml+xml"})
    if not page or "萌娘百科" not in page:
        return {}
    cats, seen = [], set()
    for m in re.finditer(r'/Category:([^"#?]+)', page):
        c = urllib.parse.unquote(m.group(1)).replace("_", " ").strip()
        if not c or c in seen or "含有" in c or "需要" in c or "页面" in c:
            continue
        seen.add(c)
        cats.append(c)
        if len(cats) >= 25:
            break
    intro = ""
    m = re.search(r'<div class="mw-parser-output">\s*(.*?)</p>', page, re.S)
    if m:
        intro = re.sub(r"<[^>]+>", "", m.group(1))
        intro = re.sub(r"\s+", " ", intro).strip()[:400]
    # 信息框里的日文原名（jp_name）——用户自取中文名时，这是找回正确词条的关键
    jp = ""
    mj = re.search(r"jp_name\s*=\s*([^|}\n]+)", page)
    if mj:
        jp = re.sub(r"\s+", " ", mj.group(1)).strip()
    return {"categories": cats, "desc": intro, "jp_name": jp}


def _query_baike(name, timeout=8):
    """百度百科开放接口（bk_key 词条名），返回摘要；被限流时返回空。"""
    import urllib.parse
    url = ("https://baike.baidu.com/api/openapi/BaikeLemmaCardApi"
           "?scope=103&format=json&appid=379020&bk_key=" + urllib.parse.quote(str(name)) +
           "&bk_length=600")
    txt = _http_text(url, timeout=timeout, headers={"Accept": "application/json"})
    d = json.loads(txt)
    if not isinstance(d, dict) or not (d.get("title") or d.get("abstract")):
        return {}
    return {"title": str(d.get("title") or ""),
            "desc": re.sub(r"\s+", " ", str(d.get("abstract") or d.get("desc") or ""))[:400]}


# ---------- v1.9.1 标签统一中文 ----------
# Wikipedia 中文版多为繁体，做轻量繁简映射（不引入第三方依赖）
_TRAD_MAP = str.maketrans(
    # 繁体 → 简体（等长单字符映射，覆盖 Wikipedia 游戏分类常见用字）
    "險遊戲條獵電視覺說戀愛擬競擊經營戰動畫聲優編劇開發單機網絡聯園學懸驚癒續製資類軟體語會員個為與從後時間關種樣現實應當場節導監國華東萬無雙灣臺賽銀貨曉護衛夢虛殼線軌跡葉櫻綾瀨澤遙螢蘭麗繪裡靈島",
    "险游戏条猎电视觉说恋爱拟竞击经营战动画声优编剧开发单机网络联园学悬惊愈续制资类软体语会员个为与从后时间关种样现实应当场节导监国华东万无双湾台赛银货晓护卫梦虚壳线轨迹叶樱绫濑泽遥萤兰丽绘里灵岛"
)

# VNDB 标签是英文：统一译为中文，未收录的英文标签直接丢弃（只面向中文用户）
_VNDB_TAG_ZH = {
    "adv": "文字冒险", "avg": "文字冒险", "visual novel": "视觉小说",
    "romance": "恋爱", "comedy": "喜剧", "drama": "剧情", "mystery": "悬疑",
    "horror": "恐怖", "thriller": "惊悚", "psychological": "心理", "tragedy": "悲剧",
    "fantasy": "奇幻", "sci-fi": "科幻", "science fiction": "科幻",
    "high school": "校园", "school": "校园", "school life": "校园日常",
    "slice of life": "日常", "daily life": "日常", "family life": "家庭",
    "multiple endings": "多结局", "branching plot": "分支剧情",
    "male protagonist": "男性主角", "female protagonist": "女性主角",
    "heroine": "女主角", "protagonist": "主角",
    "miko heroine": "巫女女主", "kuudere heroine": "冷娇女主",
    "tsundere heroine": "傲娇女主", "yandere heroine": "病娇女主",
    "childhood friend": "青梅竹马", "older sister": "姐姐", "younger sister": "妹妹",
    "idol heroine": "偶像女主", "adult heroine": "成熟女主",
    "student heroine": "学生女主", "teacher heroine": "教师女主",
    "twin tail heroine": "双马尾女主", "heroine with glasses": "眼镜女主",
    "harem": "后宫", "reverse harem": "逆后宫", "yuri": "百合", "yaoi": "耽美",
    "adult": "成人向", "erotic": "成人向", "sexual content": "成人向",
    "action": "动作", "adventure": "冒险", "rpg": "角色扮演", "jrpg": "日式角色扮演",
    "shooter": "射击", "racing": "竞速", "strategy": "策略", "simulation": "模拟",
    "puzzle": "解谜", "sports": "体育", "fighting": "格斗", "card game": "卡牌",
    "open world": "开放世界", "sandbox": "沙盒", "roguelike": "肉鸽",
    "cyberpunk": "赛博朋克", "post-apocalyptic": "末世", "war": "战争",
    "magic": "魔法", "vampire": "吸血鬼", "ghost": "幽灵", "demon": "恶魔",
    "robot": "机器人", "mecha": "机甲", "space": "太空", "pirates": "海盗",
    "survival": "生存", "horror adventure": "恐怖冒险", "detective": "推理",
    "crime": "犯罪", "historical": "历史", "western": "西部", "mythology": "神话",
    "magic girl heroine": "魔法少女", "mahou shoujo heroine": "魔法少女",
    "trap protagonist": "伪娘主角", "crossdressing": "女装",
    "nun heroine": "修女女主", "princess heroine": "公主女主",
    "maid heroine": "女仆女主", "chief heroine": "主女主",
    "principal heroine": "主女主", "school dormitory": "宿舍",
    "summer": "夏日", "winter": "冬季", "christmas": "圣诞",
    "crying game": "催泪", "nakige": "催泪", "utsuge": "致郁",
    "comedy romance": "恋爱喜剧", "romantic comedy": "恋爱喜剧",
}

_TAG_BAD_WORDS = ("软件", "壁纸", "页面", "条目", "来源", "模板", "需要", "含有",
                  "分类", "小作品", "存疑", "维基", "帮助", "工具")


# v1.9.8 标签归一化：同义/近义标签统一成一个中文标签。
# 这些是「额外补充」标签 —— 在热门前 10 个之外，只要原始标签命中就一律附加。
# 关键词同时覆盖中文、日文与英文写法，以及「loli控」「死神loli」这类中英混写。
_TAG_NORMALIZE = {
    "丝袜": ["丝袜", "黑丝", "白丝", "连裤袜", "长筒袜", "黑丝长筒袜", "白丝长筒袜",
             "过膝袜", "及膝袜", "吊带袜", "网袜", "足交", "丝袜控", "黑丝控", "白丝控",
             "pantyhose", "tights", "stocking", "stockings", "thighhigh", "thigh-high",
             "thigh highs", "knee-high socks", "black stockings", "white stockings",
             "black pantyhose", "white pantyhose", "footjob", "foot job", "foot fetish"],
    "萝莉": ["萝莉", "萝莉控", "萝莉控战线", "死神萝莉", "哥特萝莉", "萝莉妈妈",
             "合法萝莉", "loli", "loli控", "loli控战线", "死神loli", "合法loli",
             "loli妈妈", "哥特loli", "lolicon", "gothic lolita", "gothloli",
             "loli mama", "legal lolicon", "loli-controlled"],
    "妹系": ["妹", "妹控", "实妹", "妹妹", "妹ゲー", "妹系", "义妹", "妹！", "妹!",
             "兄妹", "妹神", "妹控战线", "sister", "sister complex", "younger sister",
             "little sister", "siscon", "imouto", "stepsister", "half-sister",
             "brother-sister"],
    "姐系": ["姐", "姐姐", "姐控", "姐系", "实姐", "姐弟", "姐妹", "姊", "姊姊",
             "older sister", "big sister", "elder sister", "onee-san", "oneesan",
             "onee-sama", "big sister complex", "older sister complex"],
    "后宫": ["后宫", "双飞后宫", "真·后宫", "真・后宫", "真后宫", "全收后宫",
             "逆后宫", "harem", "reverse harem", "multiple lovers", "harem ending"],
    # v4.8.0：NTR 词表已移除——该标签争议性较大，不再自动归一化收录
    # （此前 v3.2 曾按用户要求收录 NTR / 寝取等词，2026-11-24 应用户要求删除）
}

# 姐系独占的强特征：这些词一旦出现就优先判姐系，避免「姐妹控」「older sister
# complex」之类复合词被妹系的「妹控」「sister complex」子串抢走。
_TAG_FORCE_ELDER = ("姐妹", "姐弟", "older sister", "big sister", "elder sister",
                    "onee-san", "oneesan", "onee-sama", "実姉", "姉妹", "姊妹")


def _normalize_tag_list(raw_items):
    """把原始标签映射成归一化标签，返回 [(归一化名, 最高热度)]。

    匹配顺序：姐系强特征 → 整词精确匹配 → 最长子串匹配。
    整词保证「姐妹」归姐系、「妹」归妹系；最长子串保证
    「black stockings」「sister complex」这类复合词归到正确的类别。
    """
    out = []
    for it in raw_items or []:
        nm = str(it.get("name") or "").strip()
        if not nm:
            continue
        low = nm.lower()
        # 1) 姐系复合词优先（姐妹 / 姐弟 / older sister ...）
        hit = "姐系" if any(k in low for k in _TAG_FORCE_ELDER) else ""
        # 2) 整词精确匹配
        if not hit:
            for cat, kws in _TAG_NORMALIZE.items():
                if any(low == kw.lower() for kw in kws):
                    hit = cat
                    break
        # 3) 最长子串匹配；长度相同时姐系优先，避免同长关键词按字典序误判
        if not hit:
            best_len, best_rank = 0, 99
            for cat, kws in _TAG_NORMALIZE.items():
                rank = 0 if cat == "姐系" else 1
                for kw in kws:
                    k = kw.lower()
                    if len(k) >= 2 and k in low and (
                            len(k) > best_len or
                            (len(k) == best_len and rank < best_rank)):
                        hit, best_len, best_rank = cat, len(k), rank
        if hit:
            score = float(it.get("score") or 0)
            prev = next((x for x in out if x[0] == hit), None)
            if prev is None:
                out.append([hit, score])
            elif score > prev[1]:
                prev[1] = score
    return [(n, s) for n, s in out]


def _to_simplified(s):
    try:
        return str(s or "").translate(_TRAD_MAP)
    except Exception:
        return str(s or "")


def _has_cjk(s):
    return any(("\u4e00" <= c <= "\u9fff") or ("\u3040" <= c <= "\u30ff")
               or ("\u3400" <= c <= "\u4dbf") for c in (s or ""))


def _clean_tag_name(raw, allow_short=False):
    """只保留中文/日文标签：纯英文、繁体、无意义分类一律清理。"""
    s = _to_simplified(str(raw or "").strip())
    if not s or len(s) > 16 or len(s) < (1 if allow_short else 2):
        return ""
    if not _has_cjk(s):
        return ""
    if re.match(r"^\d{4}年", s) or any(b in s for b in _TAG_BAD_WORDS):
        return ""
    return s


# ---------------- v1.3.4 标签受控词表 ----------------
# 解析侧按词表做白名单校验，杜绝每次叫法不同。

# 同义词 / 常见变体 → 标准词（归一后再查白名单）






def _vndb_tag_zh(raw):
    """VNDB 英文标签 → 中文；未收录则返回空（不输出英文）。

    规则表查不到时返回空。
    """
    k = str(raw or "").strip().lower()
    if k in _VNDB_TAG_ZH:
        return _VNDB_TAG_ZH[k]
    # 去掉常见修饰后二次匹配
    for tail in (" heroine", " protagonist", " game", " ending", " content"):
        if k.endswith(tail) and k[:-len(tail)] in _VNDB_TAG_ZH:
            return _VNDB_TAG_ZH[k[:-len(tail)]]
    return ""


_BGM_DB_CACHE = {"mtime": None, "games": None, "by_id": None, "by_name": None}


def _bgm_db_path():
    """打包后在 _MEIPASS/data，开发态在源码 data/；用户更新版优先。"""
    base = Path(getattr(sys, "_MEIPASS", ROOT)) if getattr(sys, "frozen", False) else ROOT
    user_file = DATA / "bgm_games_user.json"      # 用户可放更新版覆盖内置
    if user_file.exists():
        return user_file
    return base / "data" / "bgm_games.json"


def _bgm_db():
    """懒加载基底库（4MB，加载一次），返回游戏列表。"""
    p = _bgm_db_path()
    try:
        mt = p.stat().st_mtime_ns
    except Exception:
        return []
    if _BGM_DB_CACHE["games"] is not None and _BGM_DB_CACHE["mtime"] == mt:
        return _BGM_DB_CACHE["games"]
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        games = d.get("games") or []
    except Exception:
        games = []
    by_name = {}
    for g in games:
        for k in ("cn", "name"):
            t = re.sub(r"[\s\-—–_~～:：·・！!\"'“”‘’（）()\[\]【】]+", "",
                       unicodedata.normalize("NFKC", str(g.get(k) or "")).lower())
            if t:
                by_name.setdefault(t, g)
    _BGM_DB_CACHE.update({"mtime": mt, "games": games,
                          "by_id": {str(g.get("id")): g for g in games},
                          "by_name": by_name})
    return games


def bgm_lookup(name="", gid=""):
    """按名字（中文名/原名，归一化）或 ID 查 Bangumi 均分。返回 dict 或 None。"""
    games = _bgm_db()
    if gid:
        g = (_BGM_DB_CACHE.get("by_id") or {}).get(str(gid))
        if g:
            return g
    q = re.sub(r"[\s\-—–_~～:：·・！!\"'“”‘’（）()\[\]【】]+", "",
               unicodedata.normalize("NFKC", str(name or "")).lower())
    if not q:
        return None
    by_name = _BGM_DB_CACHE.get("by_name") or {}
    # 先查精确名（O(1)），没有再退到包含匹配
    if q in by_name:
        return by_name[q]
    best, best_score, best_len = None, 0, 9999
    for t, g in by_name.items():
        if (q in t or t in q) and len(q) >= 2:
            s = 70 - min(len(t) - len(q), 20) if q in t else 40
            if s > best_score or (s == best_score and len(t) < best_len):
                best, best_score, best_len = g, s, len(t)
    return best if best_score >= 60 else None


def bgm_top_games(query="", tag="", min_score=8.0, min_votes=20, limit=8):
    """按 Bangumi 社区均分从自带基底库筛游戏（不联网）。

    query 匹配中文名/原名；tag 匹配作品标签；both 可叠加。
    无 query/tag 时返回高分代表作（按 score 与 votes 综合）。
    """
    games = _bgm_db()
    try:
        ms = float(min_score)
    except Exception:
        ms = 8.0
    try:
        mv = int(min_votes)
    except Exception:
        mv = 20
    try:
        lim = max(1, min(int(limit), 20))
    except Exception:
        lim = 8
    q = str(query or "").strip().lower()
    tag = str(tag or "").strip().lower().lstrip("#")
    alias = {"ntr": ("ntr", "寝取", "netorare"), "寝取": ("ntr", "寝取", "netorare"),
             "纯爱": ("纯爱", "pure"), "百合": ("百合", "yuri"), "悬疑": ("悬疑", "推理")}
    tags = alias.get(tag, (tag,)) if tag else ()
    out = []
    for g in games:
        sc = float(g.get("score") or 0)
        if sc <= 0:
            continue
        # 收藏补的条目 votes=0、只有 collect（收藏人数 > 评分人数），
        # 用它做样本量代理但要打折：10 人收藏≈3 人评分，避免小样本 10 分排前面。
        votes = int(g.get("votes") or 0)
        proxy = votes if votes else int(int(g.get("collect") or 0) * 0.3)
        if proxy < mv:
            continue
        if q and not (q in str(g.get("cn") or "").lower()
                      or q in str(g.get("name") or "").lower()):
            continue
        if tags:
            # 词边界匹配：标签名必须含完整词，不能在 Contra/MINTROCKET 里命中 "ntr"
            gtags = [(str(t[0]).lower(), int(t[1]) if len(t) > 1 else 0)
                     for t in (g.get("tags") or []) if t]
            def hit_tag(name, keys):
                low = name.lower()
                for k in keys:
                    if not k:
                        continue
                    if re.match(r"[a-z]", k):
                        # 英文关键词用词边界：Contra/MINTROCKET 不该命中 ntr
                        if re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", low):
                            return True
                    elif k in low:      # 中文标签直接包含即可
                        return True
                return False
            # 标签打票数 >= 3 才算有效共识（过滤单人恶搞标签）
            matched = [t for t in gtags if t[1] >= 3 and hit_tag(t[0], tags)]
            if not matched:
                continue
        out.append(g)
    # 社区均分为主、样本量为辅：先按票数分档（有评分人数的优先），
    # 同档内再按均分排。避免冷门小样本 10 分压过 7000 人评的 9.4 分神作。
    def confidence(g):
        v = int(g.get("votes") or 0)
        c = v if v else int(int(g.get("collect") or 0) * 0.3)
        if v >= 500:
            return 3
        if v >= 50 or c >= 300:
            return 2
        return 1
    out.sort(key=lambda x: (confidence(x), float(x.get("score") or 0),
                            min(int(x.get("votes") or 0), 5000) / 5000.0),
             reverse=True)
    lines = []
    for g in out[:lim]:
        sc = float(g.get("score") or 0)
        votes = int(g.get("votes") or 0)
        bits = ["Bangumi 均分 %.1f" % sc]
        if votes:
            bits.append("%d 人评分" % votes)
        else:
            bits.append("约 %d 人收藏" % int(g.get("collect") or 0))
        if g.get("date"):
            bits.append(str(g["date"])[:10])
        tg = [str(t[0]) for t in (g.get("tags") or [])[:5] if t]
        if tg:
            bits.append("标签：" + "、".join(tg))
        lines.append("《%s》%s，Bangumi 链接 https://bgm.tv/subject/%s" %
                     (g.get("cn") or g.get("name") or ("条目" + str(g.get("id"))),
                      "，".join(bits), g.get("id")))
    head = "Bangumi 社区评分库共 %d 款游戏；符合条件 %d 款" % (len(games), len(out))
    if tag:
        head += "（标签 %s）" % tag
    return {"ok": True, "text": "\n".join([head] + lines),
            "count": len(out), "top": out[:lim], "total": len(games)}


_BGM_RANK_TAG_MAP = (
    (("ntr", "牛头人", "寝取"), "ntr"),
    (("纯爱",), "纯爱"),
    (("悬疑", "推理"), "悬疑"),
    (("百合",), "百合"),
    (("后宫",), "后宫"),
    (("拔作",), "拔作"),
    (("治愈",), "治愈"),
    (("galgame", "gal", "旮旯给木", "给木", "美少女游戏"), "galgame"),
)
















# 百科摘要里抠「日文名 / 原名 / 英文名」，用于回查正确词条
_ALIAS_PAT = re.compile(
    r"(?:日文名|日文名称|日文标题|日文片名|原名|英文名|英文名称|英文标题|罗马字名|"
    r"又名|日文|英文|正式名称)\s*[:：]\s*"
    r"([^\s，,。；;、（）()「」\[\]【】]{2,40})")


def _extract_aliases(text, limit=4):
    """从百科类文本里提取别名（日文名 / 原名 / 英文名等）。"""
    out = []
    if not text:
        return out
    for m in _ALIAS_PAT.finditer(str(text)):
        v = m.group(1).strip(" 　・:：-—－_")
        v = v.strip("「」『』\"'")
        if 1 < len(v) <= 40 and v not in out:
            out.append(v)
        if len(out) >= limit:
            break
    return out


def _query_wikipedia(name, timeout=8):
    """中文维基：拿分类（转简体）与日文跨语言标题，供别名回查使用。"""
    import urllib.parse
    api = "https://zh.wikipedia.org/w/api.php"
    search = (api + "?action=query&list=search&srsearch=" + urllib.parse.quote(str(name)) +
              "&format=json&srlimit=3&srnamespace=0")
    d = json.loads(_http_text(search, timeout=timeout, headers={"Accept": "application/json"}))
    titles = [x["title"] for x in (d.get("query", {}).get("search") or [])]
    if not titles:
        return {}
    # 只采用标题确实对得上的条目：Wikipedia 会把「约定之夏」搜成「王国之心」，
    # 不校验就会把完全不相干的分类和日文别名塞进来。
    best = next((t for t in titles if _title_match(name, t)), "")
    if not best:
        return {}
    detail = (api + "?action=query&titles=" + urllib.parse.quote(best) +
              "&prop=categories|langlinks|extracts&cllimit=40&lllang=ja"
              "&exintro=1&explaintext=1&format=json")
    d2 = json.loads(_http_text(detail, timeout=timeout, headers={"Accept": "application/json"}))
    pages = list((d2.get("query", {}).get("pages") or {}).values())
    pg = pages[0] if pages else {}
    cats = [c["title"].split(":", 1)[-1] for c in (pg.get("categories") or [])]
    ja = [x.get("*") or "" for x in (pg.get("langlinks") or [])]
    return {"title": best, "ja_title": (ja[0] if ja else ""),
            "categories": cats,
            "desc": re.sub(r"\s+", " ", str(pg.get("extract") or "")).strip()[:1500]}


def _title_norm(s):
    """v3.17 标题归一化：NFKC → 小写 → 去空格标点，但保留字母数字与 +（FD 标记）。

    旧实现把 + 一并删掉，导致「アマカノ2+」和「アマカノ２」归一化后完全相同，
    2+ 和 2 再也分不开 —— 这是续作 / FD 串味的直接原因之一。
    """
    if not s:
        return ""
    try:
        import unicodedata
        s = unicodedata.normalize("NFKC", str(s))
    except Exception:
        s = str(s)
    s = s.lower().replace("＋", "+")
    return re.sub(r"[^\w\u4e00-\u9fff+]", "", s)


# 罗马数字 → 阿拉伯数字（仅在独立词位置识别，避免英文单词里的 i/v/x 误判）
_ROMAN_MAP = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5",
              "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}


def _ver_digits(s):
    """v3.17 提取标题里的「代数」：阿拉伯数字 + 独立出现的罗马数字。

    「Rance IX」与「ランス9」必须被认成同一代，否则 VNDB 的罗马数字标题
    永远反查不到 Bangumi 的阿拉伯数字条目（兰斯6 / 兰斯9 全中此招）。
    注意这里在**原始串**上识别罗马数字（保留空格），norm 之后空格已丢失，
    「Rance IX」会粘成 ranceix 而识别不到。
    """
    out = set()
    raw = str(s or "")
    try:
        import unicodedata
        raw = unicodedata.normalize("NFKC", raw)
    except Exception:
        pass
    for m in re.findall(r"\d+", raw):
        out.add(m.lstrip("0") or "0")
    for m in re.finditer(r"(?<![A-Za-z])([IVX]{1,4})(?![A-Za-z])", raw):
        r = m.group(1).lower()
        if r in _ROMAN_MAP:
            out.add(_ROMAN_MAP[r])
    return out


def _fd_flag(s):
    """v3.17 是否资料片 / 加强版（FD / PLUS / 完全版 等），用于区分 2 与 2+。"""
    return bool(re.search(r"[+＋]|\bplus\b|\bfd\b|fandisc|fan\s*disc|ふぁんでぃすく|"
                          r"ファンディスク|完全版|増補版|アペンド|append", s, re.I))


def _bigram_sim(a, b):
    """字符 bigram 重合度（Jaccard），衡量两串字面相似度。"""
    if not a or not b:
        return 0.0
    if len(a) < 2:
        a2 = {a}
    else:
        a2 = {a[i:i + 2] for i in range(len(a) - 1)}
    if len(b) < 2:
        b2 = {b}
    else:
        b2 = {b[i:i + 2] for i in range(len(b) - 1)}
    inter = len(a2 & b2)
    union = len(a2 | b2) or 1
    return inter / union


# v1.5.4：以下短串虽然也长得像缩写，但它们表示平台 / 语言 / 格式 / 版本，
# 不属于「另一部作品」的标识，不能拿来做拒配门槛，否则正常条目全被判死。
_ABBR_IGNORE = {
    # 平台
    "pc", "psv", "psp", "ps1", "ps2", "ps3", "ps4", "ps5", "ns", "switch",
    "xbox", "win", "mac", "android", "ios",
    # 语言 / 区服
    "chs", "cht", "cn", "tw", "hk", "jp", "ja", "en", "us", "eu", "kr",
    "zh", "sc", "tc", "chs",
    # 格式 / 包装
    "hd", "vr", "dx", "ex", "repack", "rip", "iso", "rar", "zip", "7z",
    "exe", "bin", "dat", "arc", "xp3", "ogg", "wav", "mp3", "png",
    # 版本 / 结构
    "fd", "plus", "ver", "vol", "ep", "part", "dlc", "demo", "trial",
    # 虚词（名字里常见，不构成区分）
    "the", "of", "and", "to", "in", "on", "my", "no", "up", "a", "an",
}


def _abbr_tokens(name):
    """提取名字里的「副标题缩写」：hello_lady_nd → ['nd']、…牧羊人DS → ['DS']。

    galgame 的衍生作普遍写成「本体名 + 缩写」：ND = New Division、
    DS = Dreaming Sheep、HSD = 放課後しっぽデイズ。这类缩写既是**区分本传与 FD 的
    唯一线索**，又不是可以直接拿去搜的真名（搜 "hello_lady_nd" 永远搜不到），
    所以只能「保留 + 参与校验」，绝不能当噪声删掉——删掉就会拿本传资料冒充衍生作。

    只认名字**末尾**那一段，避免把 "hello" "lady" 这种正文词当成缩写。
    """
    s = str(name or "").strip()
    if not s:
        return []
    out = []

    def add(tok):
        tok = str(tok or "").strip("()（）[]【】~～")
        if not tok or tok.lower() in _ABBR_IGNORE:
            return
        # 形态判据：全大写 2-5 位（DS / HSD / ND），或全小写 2-3 位（hello_lady_nd）。
        # 「Sheep」「Luv」「Witch」「irae」「nine」这类正常单词（首字母大写或 4 位以上
        # 全小写）不算缩写——把它们当缩写会逼着标题也出现同一个词，反而把变体标题
        # （日文名 / 罗马字名）全判死。
        if not (re.fullmatch(r"[A-Z]{2,5}", tok) or re.fullmatch(r"[a-z]{2,3}", tok)):
            return
        if tok not in out:
            out.append(tok)

    # 1) 分隔符切分后的最后一段：hello_lady_nd / Game - New Division DS
    parts = [p for p in re.split(r"[\s_\-－—·.,、]+", s) if p]
    if parts:
        last = parts[-1].strip("()（）[]【】~～")
        if re.fullmatch(r"[A-Za-z]{2,5}", last):
            add(last)
    # 2) 紧贴中文末尾的大写短串：大图书馆的牧羊人DS
    m = re.search(r"[\u4e00-\u9fff]([A-Z]{2,5})$", s)
    if m:
        add(m.group(1))
    return out


def _abbr_free(name):
    """去掉副标题缩写后的名字，仅用于「再搜一次本传」，不可当作匹配结果。"""
    s = str(name or "").strip()
    toks = _abbr_tokens(s)
    if not toks:
        return s
    out = s
    for t in toks:
        out = re.sub(r"[\s_\-－—·.]*%s$" % re.escape(t), "", out)
        out = re.sub(r"%s$" % re.escape(t), "", out)
    return out.strip(" _-－—·.") or s


def _abbr_hit(token, title):
    """标题里是否以「独立词」形式出现该缩写（避免 nd 命中 and / index）。"""
    t = str(title or "")
    if not token or not t:
        return False
    return bool(re.search(r"(?:^|[^A-Za-z])%s(?:$|[^A-Za-z])" % re.escape(token), t, re.I))


def _abbr_expand_match(token, title):
    """缩写是否正好是标题里英文/罗马字各词的首字母：Dreaming Sheep → DS。

    这是最可靠的一条判据——副标题缩写几乎都是取首字母，而不是随手编的。
    「大図書館の羊飼い -Dreaming Sheep-」取 Dreaming/Sheep → DS，正好对上目录名
    「大图书馆的牧羊人DS」；「ハロー・レディ! -New Division-」取 New/Division → ND。
    """
    tok = str(token or "").strip().upper()
    if not tok:
        return False
    words = re.findall(r"[A-Za-z][A-Za-z'’]+", str(title or ""))
    core = [w for w in words
            if w.lower() not in ("the", "of", "and", "a", "an", "to", "in", "on", "de", "la")]
    if len(core) < 2:
        return False
    return "".join(w[0].upper() for w in core) == tok




def _shares_title(a, b, min_ratio=0.5):
    """两条标题是否共享同一个「本体名」，用于判定它们属于同一系列。

    缩写会撞车：「大图书馆的牧羊人DS」的 DS 是 Dreaming Sheep，但「大戦略DS」的
    DS 是 Nintendo DS——光看缩写会把它当成同系列。要求候选必须与本传共享足够多的
    汉字/假名（或足够高的 bigram 相似度）才能进候选池。
    """
    na, nb = _title_norm(a), _title_norm(b)
    if not na or not nb:
        return False
    ca = {c for c in na if not c.isascii()}
    cb = {c for c in nb if not c.isascii()}
    if ca and cb:
        return len(ca & cb) / len(ca) >= min_ratio
    return _bigram_sim(na, nb) >= min_ratio


def _abbr_deep_search(name, alias="", timeout=8):
    """缩写作品的兜底搜索：先找本传 → 再用本传官方名拉整个系列 → 按缩写挑。

    为什么不直接拿 "hello_lady_nd" 去搜：搜不到；为什么不把 nd 删掉用 "hello_lady"
    搜结果：那只会得到本传，等于用错资料冒充衍生作。

    这里利用的是旧版搜索接口的一个特性：用本传的官方名（日文原名）搜索时，
    接口会把这个系列的 FD / 续作一并返回（实测搜「ハロー・レディ」返回 7 条，
    含 -New Division- / -Superior Dynamis-；搜「大図書館の羊飼い」返回 4 条，
    含 -Dreaming Sheep- 与 ～放課後しっぽデイズ～）。而且它不需要登录，
    不像 /v0/subjects/{id}/subjects 关联接口那样未登录直接 404。

    找不到就返回 None——**不猜**。宁可让条目留在待确认里，也不给错的封面和评分。
    """
    toks = _abbr_tokens(name) or _abbr_tokens(alias)
    if not toks:
        return None

    def search(q, limit=6):
        got = []
        for fn in (_query_bangumi, _query_bangumi_legacy):
            try:
                got.extend(fn(q, limit, timeout) or [])
            except Exception:
                continue
        return got

    pool, base = [], None
    for q in (_abbr_free(name), _abbr_free(alias)):
        q = str(q or "").strip()
        if not q:
            continue
        got = search(q)
        pool.extend(got)
        if got:
            base = _pick_best_meta(got, (q,))
            # 拼音 / 罗马字目录名（hello_lady）和日文标题字面完全不重合，
            # _pick_best_meta 会判 0 分。此时若只返回一条，就是它了——
            # 搜索接口自己的相关性排序比字面比对更可信。
            if base is None and len(got) == 1:
                base = got[0]
            if base:
                break
    if not pool:
        return None
    # 没找到本传时不要硬猜：池子里可能混着大量同名噪声（搜 hello_lady 会返回
    # "Hello, world." / "Hello Charlotte" 一堆），没有本传就失去了「同系列」这个
    # 最硬的约束，此时任何缩写巧合都是误配，直接判 0。
    if not base:
        return None
    # 本传官方名（日文原名）再搜一次，把同系列条目全部拉进候选池
    if base:
        for q in (base.get("title_alt"), base.get("title")):
            q = str(q or "").strip()
            if q:
                pool.extend(search(q, 10))
    seen, uniq = set(), []
    for it in pool:
        sid = str(it.get("id") or "")
        if sid and sid not in seen:
            seen.add(sid)
            uniq.append(it)
    base_names = [c for c in ((base or {}).get("title"), (base or {}).get("title_alt")) if c]
    for it in uniq:
        cands = [c for c in (it.get("title"), it.get("title_alt")) if c]
        if not cands:
            continue
        # 必须是同一系列（共享本体名），挡掉「大戦略DS」这种缩写撞车
        if base_names and not any(_shares_title(b, c) for b in base_names for c in cands):
            continue
        if all(any(_abbr_expand_match(t, c) or _abbr_hit(t, c) for c in cands) for t in toks):
            return it
    return None


def _title_text_score(query, title):
    """v3.17 标题相似度评分（0-100）。取代旧布尔匹配，是补资料准确性的核心。

    分级 + 硬门槛：
      100  完全一致
      85   查询被标题包含（查询 >= 4 字）
      78   标题被查询包含（标题 >= 4 字）
      72   标题以查询开头（查询 >= 3 字）
      25+  字符 bigram 重合度 >= 0.5 时的相似分
      0    不匹配

    硬门槛（任一不满足直接 0，宁可漏配也不错配）：
      · 代数（阿拉伯 / 罗马数字）集合必须完全一致 —— 爱之钥2 不会配到 アイカギ3
      · FD 标记（+ / PLUS / 完全版…）必须一致 —— アマカノ2+ 不会配到 アマカノ2
    """
    if not query or not title:
        return 0
    q, t = _title_norm(query), _title_norm(title)
    if not q or not t:
        return 0
    # 代数一致性：用原始串提取（罗马数字需要空格边界），有数字的必须一模一样
    if _ver_digits(query) != _ver_digits(title):
        return 0
    # FD 标记一致性
    if _fd_flag(q) != _fd_flag(t):
        return 0
    # 缩写门槛（v1.5.4）：query 末尾带副标题缩写（ND / DS / HSD）时，标题里必须也
    # 出现同一个缩写。否则「hello_lady_nd」会被本传「ハロー・レディ!」以 85 分吃掉，
    # 把本传的封面 / 评分 / 简介灌进 FD 条目——这种错配比漏配更难被发现。
    # 宁可判 0 走人工确认，也不拿本传资料冒充衍生作。
    for _a in _abbr_tokens(query):
        if not _abbr_hit(_a, title):
            return 0
    if q == t:
        return 100
    if len(q) >= 4 and q in t:
        return 85
    if len(t) >= 4 and t in q:
        # v3.17：查询比标题多出实质内容（非数字、非标点）时，可能是 FD / 版本变体，
        # 不能直接认定是同一作（「夏娃年代记2 兰斯版」不能当成本体「夏娃年代记2」）。
        extra = q.replace(t, "", 1)
        if len(re.sub(r"[\d\W_]", "", extra)) >= 2:
            return 55
        return 78
    if len(q) >= 3 and t.startswith(q):
        return 72
    sim = _bigram_sim(q, t)
    return int(25 + 50 * sim) if sim >= 0.5 else 0


def _title_match(query, title):
    """判断搜索结果标题是否真的对得上查询名（v3.17 起改为调用评分函数）。

    旧实现有两个致命缺陷，已在本版修掉：
      1. 完全相同的中文短名（<5 字）被判不匹配 —— 「爱之钥2」vs「爱之钥2」返回 False，
         反而 0.6 前缀阈值的「爱之钥3」被判匹配，于是续作必然串味；
      2. 「兰斯9」vs「兰斯9 赫尔曼革命」被判不匹配 —— Bangumi 明明搜到正确条目，
         却被全部拒绝，最后掉到 VNDB，出现罗马字原名 + 空简介。
    """
    return _title_text_score(query, title) > 0


def _pick_best(items, name, extra_names=()):
    """从搜索结果里挑第一个标题匹配的条目（中/日/英原名任一命中即可）。"""
    for it in items or []:
        cands = [it.get("title"), it.get("title_alt"), it.get("alttitle")]
        for q in (name,) + tuple(extra_names or ()):
            if any(q and c and _title_match(q, c) for c in cands):
                return it
    return None


def _name_variants(name):
    """去掉副标题后生成备用查询名（「废村少女 外传 ~ 娇络梦见~」→「废村少女 外传」）。"""
    s = re.sub(r"[（(【\[].*?[)）】\]]", "", str(name or "")).strip()
    out = []
    for sep in ("~", "～", " - ", "－", "—", "：", ":", "｜", "|"):
        if sep in s:
            head = s.split(sep)[0].strip()
            if len(head) >= 2 and head not in out:
                out.append(head)
    if s != str(name or "").strip() and len(s) >= 2 and s not in out:
        out.append(s)
    return out[:3]


def _vndb_multi(name, timeout=8):
    """VNDB 首查无结果时，用去掉副标题的名称再试，并校验有共同汉字避免误匹配。"""
    r = _query_vndb(name, 3, timeout, True)
    if r:
        return r
    cn = set(c for c in str(name or "") if "\u4e00" <= c <= "\u9fff")
    for v in _name_variants(name):
        try:
            cand = _query_vndb(v, 3, timeout, True)
        except Exception:
            cand = []
        if not cand:
            continue
        head = str(cand[0].get("title") or "") + str(cand[0].get("title_alt") or "")
        if any(c in head for c in cn) or not cn:
            return cand
    return []


# 这些是通用目录名，不能当查询名用（否则会命中毫不相关的条目）
_GENERIC_NAMES = {"game", "games", "common", "bin", "x64", "win64", "steamapps",
                  "data", "app", "client", "program files", "desktop", "downloads",
                  "launcher", "start", "setup", "update", "tools", "temp"}

# v3.14：工具/补丁 exe 名（小写匹配）。这些不是游戏本体，扫描时若被选为主 exe，
# 会导致 exe 目录名丢失 → 补资料只能拿被污染的 name_orig 查询 → 系列续作串到前作。
# 典型：兰斯8 选成 OpenSaveFolder.exe、近月少女选成 エンジン設定.exe。
_TOOL_EXE_NAMES = {
    "opensavefolder", "savefolder", "save", "savedata", "savedir",
    "filechecker", "filecheck", "check", "checker", "fc",
    "发动机设定", "エンジン設定", "エンジン設定ツール", "enginesettings", "engine setting",
    "config", "configsetting", "setup", "install", "uninst", "uninstall",
    "bootmenu", "alpharomdie", "-alpharomdie", "patch", "crack", "launcher",
    "ファイル破損チェックツール", "文件损坏检查工具", "bgi", "esufordhds",
    "vcredist", "dxsetup", "directx", "以及", "readme", "help", "manual",
}


def _is_tool_exe(path):
    """判断一个 exe 是否是工具/补丁/校验程序，而非游戏本体。"""
    stem = Path(path).stem.strip().lower()
    return stem in _TOOL_EXE_NAMES


# v3.14：开发商名称归一化表。Bangumi / VNDB / 萌娘 对同一家厂商写法不一，
# 不归一化就会在「按开发商自动分组」时建出 ALICESOFT / Alice Soft / Alicesoft 三个组。
# key 为小写无空格/无标点的形式，value 为统一展示名。
_DEV_ALIAS = {
    "alicesoft": "ALICESOFT", "アリスソフト": "ALICESOFT", "アリスソフトalicesoft": "ALICESOFT",
    "あかべぇそふとつぅ": "あかべぇそふとつぅ", "akabeisoft2": "あかべぇそふとつぅ",
    "あかべぇそふとすりぃ": "あかべぇそふとすりぃ", "akabeisoft3": "あかべぇそふとすりぃ",
    "ゆずソフト": "ゆずソフト", "yuzusoft": "ゆずソフト", "ゆずソフトsour": "ゆずソフトSOUR",
    "purplesoftware": "Purple Software", "purple software": "Purple Software",
    "ユニゾンシフトブロッサム": "ユニゾンシフト：ブロッサム",
    "みるくふぁくとりー": "みるくふぁくとりー", "milkfactory": "みるくふぁくとりー（Milkfactory）",
    "みるくふぁくとりーmilkfactory": "みるくふぁくとりー（Milkfactory）",
}


def _normalize_developer(dev):
    """把开发商名归一到统一展示名；未知厂商原样返回（保留大小写）。"""
    s = str(dev or "").strip()
    if not s:
        return ""
    key = re.sub(r"[\s\-_・:：。，,（）()\[\]【】]", "", s).lower()
    return _DEV_ALIAS.get(key, s)


def _name_candidates(name, alias="", exe="", limit=4):
    """生成查询候选名，按可靠度排序。

    原名常带注音括号（さんえいち）、副标题后缀（Episode.3 / Vol.2），
    整词搜索会因为这些多出来的东西直接失败；而中文译名反而常常能搜到。
    所以原名生成多种变体依次尝试，中文名放后面兜底。
    """
    out = []

    def add(x):
        x = re.sub(r"\s+", " ", str(x or "").strip())
        if x and x not in out and 1 < len(x) <= 60:
            out.append(x)

    a = str(alias or "").strip()
    if a:
        add(a)
        add(re.sub(r"[（(][^）)]{0,14}[）)]", "", a).strip())        # 去注音括号
        add(re.split(r"\s+(?:Episode|Vol|Volume|Part|Chapter|前篇|後篇|后篇)", a)[0].strip())
        add(re.sub(r"[～~][^～~]*$", "", a).strip())                  # 去 〜...〜 尾巴
    add(name)
    if exe:
        try:
            p = Path(exe)
            for x in (p.stem, p.parent.name):
                if len(x) >= 4 and x.lower() not in _GENERIC_NAMES and x not in out:
                    add(x)
        except Exception:
            pass
    return out[:limit]


def _vndb_pick(results, q):
    """从 VNDB 结果里挑最贴切的一条。

    同名作品会返回多条（例如两个 Areas），必须按标题/别名比对挑对的那条；
    中文名场景下标题对不上（返回的是罗马字），此时相信 search 的排序取第一条。
    """
    best, best_score = None, 0
    for it in results or []:
        s = 0
        for fld in (it.get("title"), it.get("title_alt")):
            if fld and _title_match(q, fld):
                s = max(s, len(fld))
        if s > best_score:
            best, best_score = it, s
    if best:
        return best
    return (results or [None])[0]


def _pick_best_meta(items, queries):
    """补资料用：在多个标题匹配项里取「标题最像」的那条，票数只做同分时的次要参考。

    v3.17 起改为「相似度优先」：旧版只按评分人数（votes）挑，前作 / 人气作永远压过
    续作与 FD —— 搜「アマカノ2+」时 2 代票数(1887) 高于 2+(1336) 就被选走；
    搜「爱之钥2」时 3 代是唯一"匹配"项也被选走。现在先看标题评分（60 分/级差），
    只有评分相同才用票数决胜，彻底杜绝「人气高就赢」的串味。
    """
    best, best_key = None, None
    for it in items or []:
        cands = [it.get("title"), it.get("title_alt"), it.get("alttitle")]
        score = 0
        for q in queries:
            if not q:
                continue
            for c in cands:
                if c:
                    score = max(score, _title_text_score(q, c))
        if score <= 0:
            continue
        key = (score, int(it.get("votes") or 0))
        if best_key is None or key > best_key:
            best, best_key = it, key
    return best


def _query_bangumi_legacy(keyword, limit=5, timeout=8):
    """Bangumi 旧版搜索接口：容错比 v0 强（分词更松），用于 v0 搜不到时兜底。

    responseGroup=large 会直接带回评分与封面，R18 条目也能拿到（v0 详情接口对
    未登录请求会 404，而旧接口不受影响），所以补资料时它其实比详情接口更靠谱。
    """
    import urllib.parse
    url = ("https://api.bgm.tv/search/subject/%s?type=4&responseGroup=large&max_results=%d"
           % (urllib.parse.quote(str(keyword)), max(1, min(int(limit), 10))))
    d = json.loads(_http_text(url, timeout=timeout))
    out = []
    for r in (d.get("list") or []):
        sid = str(r.get("id") or "")
        if not sid:
            continue
        imgs = r.get("images") or {}
        rating = r.get("rating") or {}
        out.append({"source": "Bangumi", "id": sid,
                    "title": r.get("name_cn") or r.get("name") or "",
                    "title_alt": r.get("name") or "",
                    "url": "https://bgm.tv/subject/" + sid,
                    "cover": (imgs.get("large") or imgs.get("common")
                              or imgs.get("medium") or imgs.get("grid") or ""),
                    "released": r.get("air_date") or "",
                    "rating": rating.get("score"),
                    "votes": rating.get("total") or 0,
                    "desc": (r.get("summary") or "")[:300]})
    return out


# v3.0：从 Bangumi infobox 提取开发商（key 形如「开发」「游戏开发商」「品牌」）
_DEV_KEYWORDS = ("开发", "开发商", "开发公司", "游戏开发商", "制作公司", "品牌", "brand", "developer")


def _developer_from_infobox(infobox):
    for item in (infobox or []):
        if not isinstance(item, dict):
            continue
        kl = str(item.get("key") or "").strip().lower()
        if not kl or not any(kw.lower() in kl for kw in _DEV_KEYWORDS):
            continue
        val = item.get("value")
        if isinstance(val, list):
            parts = []
            for v in val:
                if isinstance(v, dict):
                    s = str(v.get("v") or "").strip()
                    if s:
                        parts.append(s)
                elif v:
                    parts.append(str(v).strip())
            val = " / ".join(parts)
        val = re.sub(r"\s+", " ", str(val or "")).strip()
        if val:
            return val[:80]
    return ""


def _aliases_from_infobox(infobox):
    """v3.17：从 Bangumi infobox 提取「别名」列表。

    Bangumi 搜索接口不返回别名，只有条目详情里有 —— 而「夏娃年代记2 兰斯版」
    这类用户文件夹名，往往正是条目别名，正文标题里根本搜不到，必须靠它兜底。
    """
    out = []
    for item in (infobox or []):
        if not isinstance(item, dict):
            continue
        kl = str(item.get("key") or "").strip().lower()
        if not kl or not ("别名" in kl or "alias" in kl or "別名" in kl):
            continue
        val = item.get("value")
        vals = val if isinstance(val, list) else [val]
        for v in vals:
            s = str(v.get("v") if isinstance(v, dict) else v or "").strip()
            s = re.sub(r"\s+", " ", s)
            if 2 <= len(s) <= 60 and s not in out:
                out.append(s)
    return out


def _developer_from_text(text):
    """从简介正文里抠开发商（萌娘 / 维基兜底用）。"""
    m = re.search(r"(?:游戏开发商|开发商|开发公司|制作公司|开发)\s*[：:]\s*([^\n，,。；;|]{2,40})",
                  str(text or ""))
    return m.group(1).strip() if m else ""


def _subject_detail_bangumi(sid, timeout=8):
    """Bangumi 条目详情：条目名(name) / 中文名 / 大图封面 / 社区评分 / 开发商。"""
    d = json.loads(_http_text("https://api.bgm.tv/v0/subjects/%s" % sid, timeout=timeout))
    imgs = d.get("images") or {}
    rating = d.get("rating") or {}
    return {"id": str(d.get("id") or sid),
            "name": d.get("name") or "",
            "name_cn": d.get("name_cn") or "",
            "cover": (imgs.get("large") or imgs.get("common")
                      or imgs.get("medium") or imgs.get("grid") or ""),
            "rating": rating.get("score"),
            "votes": rating.get("total") or 0,
            "summary": re.sub(r"\s+", " ", str(d.get("summary") or "")).strip()[:1500],
            # v3.0：开发商（infobox 里的「开发 / 游戏开发商 / 品牌」等）
            "developer": _developer_from_infobox(d.get("infobox")),
            # v3.17：别名（「文件夹名 = 别名」场景的兜底匹配用）
            "aliases": _aliases_from_infobox(d.get("infobox")),
            "url": "https://bgm.tv/subject/%s" % sid}


def _cn_from_hit(hit):
    """v3.18：从 Bangumi 搜索结果里取中文译名（legacy 的 title 即 name_cn）。

    只认「含汉字且不含假名」的标题，避免把日文原名或英文名当成中文译名覆盖进库。
    """
    ht = str((hit or {}).get("title") or "").strip()
    if not ht:
        return ""
    if re.search(r"[\u4e00-\u9fff]", ht) and not re.search(r"[\u3040-\u30ff]", ht):
        return ht
    return ""


def _match_by_alias(pool, query, timeout=6, limit=3):
    """v3.17：标题都匹配不上时，拉候选详情比对「别名」。

    用户给游戏建的文件夹名常常就是 Bangumi 条目的别名（如「夏娃年代记2 兰斯版」
    是「イブニクル2の主人公がランスだったら…もしもディスク」的别名），而搜索
    接口只按 name / name_cn 匹配，永远搜不到。这里对 pool 前几个候选拉详情，
    用别名再打一次分。R18 条目未登录时详情 404，会直接跳过（见登录提示）。
    """
    if not pool:
        return None
    seen, cands = set(), []
    for it in pool:
        sid = str(it.get("id") or "")
        if sid and sid not in seen:
            seen.add(sid)
            cands.append(it)
    best, best_sc = None, 0
    for it in cands[:limit]:
        try:
            d = _subject_detail_bangumi(it["id"], min(timeout, 6))
        except Exception:
            continue
        for al in (d.get("aliases") or []):
            sc = _title_text_score(query, al)
            if sc > best_sc:
                best, best_sc = it, sc
    return best if best_sc >= 70 else None


def _meta_candidate_groups(name, name_orig="", exe="", name_orig_manual=False):
    """把查询名分成三组，按可信度从高到低：

    primary   —— 库里的名字（用户看到的名字 + 清洗变体），最可信；
                 若 name_orig 是用户手动改过的（name_orig_manual），它排最前——
                 用户亲自填的原名一定比自动补的准，否则「改完原名点同步」会失效。
    secondary —— exe 文件名 / 目录名，通常是日文原名，但也可能是 bride.exe 这种碎词；
    tertiary  —— name_orig，可能是 PotatoVN 或上次补资料写错的（实测有把
                 「新妻LOVELY×CATION」写成「猛獣使いと王子様」的），最后才用。

    每个名字额外生成 NFKC 规范化版本：全角字母数字在 Bangumi / VNDB 里都是半角。
    """
    primary, secondary, tertiary = [], [], []

    def push(bucket, x):
        x = re.sub(r"\s+", " ", str(x or "")).strip(" 　-—_·")
        variants = [x]
        try:
            import unicodedata
            nf = unicodedata.normalize("NFKC", x)
            if nf != x:
                variants.append(nf)
        except Exception:
            pass
        for v in variants:
            if v and 2 <= len(v) <= 60 and v not in bucket:
                bucket.append(v)

    def feed(bucket, base):
        if not base:
            return
        s = str(base)
        variants = [s]
        # 去括号注释：如月金星(精简版) → 如月金星
        variants.append(re.sub(r"[（(【\[][^）)】\]]{0,20}[）)】\]]", "", s).strip())
        # 只去掉结尾的 ～副标题～；不按冒号/横杠切分——英文标题本身就叫
        # 「Fallout: New Vegas」「G-senjou no Maou - The Devil on G-String」，
        # 切出来的短词会匹配到整个系列（曾把 New Vegas 配成 Fallout 4）。
        variants.append(re.sub(r"[～~][^～~]*[～~]\s*$", "", s).strip())
        for v in list(variants):
            # 去掉常见的品类 / 版本尾巴：「雀魂麻将(MahjongSoul)」→「雀魂麻将」→「雀魂」
            variants.append(re.sub(r"(麻将|手游|单机版|官方版|中文版|汉化版|网络版)$", "",
                                   v).strip())
        for v in variants:
            push(bucket, v)

    # v3.14：exe 所在目录名优先。PotatoVN / 数据包导入的中文名常常标错（实测
    # 「兰斯9」被标成「兰斯8」、「近月少女的礼仪2」被标成「近月少女的礼仪」），
    # 而 exe 目录名通常是用户自己按游戏建的文件夹，才是正确线索。旧版把库名放
    # primary、目录名放 secondary，只要库名在 Bangumi 搜得到（哪怕搜到前作），
    # 目录名就永远没机会 → 系列续作全串到前作。含中日韩字符的目录名提到最前；
    # 纯 ASCII（如 jin2.1）多是无意义缩写，保持原位。
    exe_dir = ""
    if exe:
        try:
            p = Path(exe)
            exe_dir = p.parent.name
            has_cjk = bool(re.search(r"[\u3040-\u9fff\uac00-\ud7af]", exe_dir))
            # v3.18：代数冲突检测 —— 目录名与库名的代数不同时，目录名更可信。
            # 典型：exe 在 Amakano3\ 目录下，库名却被之前补错成「アマカノ2+」；
            # 纯 ASCII 的 Amakano3 也必须提到 primary 最前，否则永远用错名查询。
            ver_conflict = False
            try:
                dv, nv = _ver_digits(exe_dir), _ver_digits(name)
                if dv and nv and dv != nv:
                    ver_conflict = True
            except Exception:
                ver_conflict = False
            if (has_cjk or ver_conflict) and 3 <= len(exe_dir) <= 60 \
                    and exe_dir.lower() not in _GENERIC_NAMES:
                feed(primary, exe_dir)
            for x in (p.stem, exe_dir):
                if 4 <= len(x) <= 60 and x.lower() not in _GENERIC_NAMES:
                    push(secondary, x)
        except Exception:
            pass
    feed(primary, name)
    feed(tertiary, name_orig)
    # v4.6.5：用户手动改过的原名提到最前（放在 exe 目录名之前也不为过——
    # 那是人眼确认识的官方原名，比自动推断的目录名可靠得多）
    if name_orig_manual and str(name_orig or "").strip():
        manual = []
        feed(manual, name_orig)
        primary = manual + primary
    return primary[:6], secondary[:3], tertiary[:4]


def _meta_candidates(name, name_orig="", exe=""):
    """兼容旧调用：primary + secondary + tertiary 拼成一条候选链。"""
    a, b, c = _meta_candidate_groups(name, name_orig, exe)
    return a + b + c


def _summary_fallback(queries, timeout=6):
    """v1.4.1：不再用萌娘/百度/维基补简介（三个源用处不大且慢）。

    保留函数签名避免改调用方；简介来源现在只有 Bangumi / VNDB / DLSite。
    """
    return "", ""

def _developer_fallback(queries, timeout=6):
    """v1.4.1：不再用萌娘/维基抓开发商（同 _summary_fallback）。"""
    return "", ""

def _resolve_game_meta(name, name_orig="", exe="", timeout=8, name_orig_manual=False):
    """补资料专用解析（v2.4.1）：Bangumi 优先，VNDB 兜底，并用 VNDB 标题反查 Bangumi。

    查询顺序：库里名字（primary）→ VNDB（拿到官方标题后反查 Bangumi）→
    exe 目录名（secondary）→ 可能存在错误的原名（tertiary）。
    v4.6.5：name_orig_manual=True 时，手动改过的原名提到 primary 最前。
    返回 {"name_orig","cover","rating","bgm_id","bgm_url","source"}；
    条目名统一取 Bangumi 的 name（条目原名），评分取 Bangumi 社区评分。
    """
    primary, secondary, tertiary = _meta_candidate_groups(name, name_orig, exe, name_orig_manual)

    def bgm_lookup(queries, allow_alias=True):
        """按候选名依次查 Bangumi；标题确定命中(>=72)直接用，否则先试别名再退回低分匹配。"""
        def score_of(it, q):
            sc = 0
            for c in (it.get("title"), it.get("title_alt"), it.get("alttitle")):
                if c:
                    sc = max(sc, _title_text_score(q, c))
            return sc

        def search_pool(q):
            pool = []
            # 同一查询名同时打 v0 与旧接口，合并结果后按标题相似度取最优：
            # v0 对中文名相关性很差（搜「兰斯9」给兰斯5D/战国兰斯），旧接口才给正确条目。
            for fn in (_query_bangumi, _query_bangumi_legacy):
                try:
                    pool.extend(fn(q, 5, timeout) or [])
                except Exception:
                    continue
            return pool

        fallback = None
        for qi, q in enumerate(queries):
            pool = search_pool(q)
            hit = _pick_best_meta(pool, (q,)) if pool else None
            if hit and score_of(hit, q) >= 72:
                return hit
            # v4.3.2 渐进降级（用户指定顺序）：全名 → 去空格 → 去中段符号 → 去副标题主名。
            # 每一步都要通过相似度验收（>=72）才算命中，搜出噪音不会误选。
            # 之前只对「含假名且 0 结果」降级，『春天的谎言 -Passing Memories-』这类
            # 汉字标题（v0 有噪音、legacy 0 条）永远轮不到降级，正主明明搜得到。
            # 成本控制：只对前两个候选做变体级联——完全搜不到的冷门名跑满 4×2 个
            # 请求会把同步拖到几分钟；靠后的候选本来就弱，不值得花这个钱。
            variants = _query_variants(q) if qi < 2 else []
            best_low = hit
            for v in variants:
                vpool = search_pool(v)
                if not vpool:
                    continue
                vhit = _pick_best_meta(vpool, (v,))
                if vhit and score_of(vhit, v) >= 72:
                    return vhit
                if vhit and not best_low:
                    best_low = vhit
            hit = best_low
            # 标题不够确定：可能是「文件夹名 = 别名」的场景，先比对别名
            # （短名重搜已给出低分 hit 时不再让别名抢走）
            if allow_alias and pool and not hit:
                by_alias = _match_by_alias(pool, q, timeout)
                if by_alias:
                    return by_alias
            if hit and fallback is None:
                fallback = hit
        return fallback

    hit = None
    # v3.18：目录名与库名「代数」冲突时（exe 在 Amakano3\ 下、库名却被补错成アマカノ2+），
    # 纯罗马字目录名在 Bangumi 只能搜到假名标题、字面匹配不上。先用 VNDB 把罗马字换成
    # 日文原名（Amakano3 → アマカノ３），再拿日文名反查 Bangumi，才能锁定正确的代数。
    ver_conflict = False
    exe_dir = ""
    try:
        exe_dir = Path(exe).parent.name if exe else ""
        dv, nv = _ver_digits(exe_dir), _ver_digits(name)
        ver_conflict = bool(dv and nv and dv != nv)
    except Exception:
        pass
    if ver_conflict and exe_dir:
        try:
            vit = _vndb_pick(_query_vndb(exe_dir, 3, timeout), exe_dir)
        except Exception:
            vit = None
        alt = (vit or {}).get("title_alt")
        if alt:
            hit = bgm_lookup([alt], allow_alias=False)
    if not hit:
        hit = bgm_lookup(primary) if primary else None
    vndb_item = None
    if not hit:
        # VNDB 兜底；拿到官方标题后回头查 Bangumi（原标题命中率高得多）
        for q in (primary + secondary):
            try:
                r = _query_vndb(q, 5, timeout)
            except Exception:
                continue
            it = _vndb_pick(r, q)
            if it:
                vndb_item = it
                # v3.17：日文原名(title_alt)优先反查 —— title 是罗马字（Rance IX - ...），
                # 用它反查 Bangumi 几乎必失败；title_alt 才是「ランスIX－ヘルマン革命－」。
                extra = [x for x in (it.get("title_alt"), it.get("title")) if x]
                if extra:
                    hit = bgm_lookup(extra)
                break

    if not hit and secondary:
        hit = bgm_lookup(secondary)
    if not hit and tertiary:
        hit = bgm_lookup(tertiary)

    # v1.4.1：译名兜底不再走萌娘百科（该源已移除），保留别名去重与反查逻辑
    if not hit and not vndb_item and primary:
        # v1.4.1：不再从萌娘百科抠别名（该源已移除）；只保留已有的候选名去重逻辑
        aliases = []
        seen_alias = {x.lower() for x in (primary + secondary + tertiary)}
        cleaned = []
        for a in aliases:
            a = re.sub(r"\{\{[^}]*\}\}", "", str(a or "")).strip(" 　・:：-—－_\"'")
            if 2 <= len(a) <= 40 and a.lower() not in seen_alias and a not in cleaned:
                cleaned.append(a)
                seen_alias.add(a.lower())
        for a in cleaned[:2]:
            hit = bgm_lookup([a])
            if not hit:
                try:
                    r = _query_vndb(a, 5, timeout)
                    it = _vndb_pick(r, a)
                    if it:
                        vndb_item = it
                        extra = [x for x in (it.get("title_alt"), it.get("title")) if x]
                        if extra:
                            hit = bgm_lookup(extra)
                except Exception:
                    pass
            if hit or vndb_item:
                break

    if hit:
        detail = {}
        try:
            detail = _subject_detail_bangumi(hit["id"], timeout)
        except Exception:
            pass
        score = detail.get("rating")
        if score is None:
            score = hit.get("rating")
        if not score:          # 0 分 = 还没有人评分，按「无评分」处理
            score = None
        summary = re.sub(r"\s+", " ", str(detail.get("summary") or "")).strip()
        summary_src = "Bangumi" if summary else ""
        if not summary:
            # v3.3：详情接口对 R18 / 未登录条目常返回 404，但 Bangumi 旧接口
            # 的搜索结果自带 desc（已在 hit 里），先用它，再退萌娘 / 维基。
            summary = re.sub(r"\s+", " ", str(hit.get("desc") or "")).strip()
            summary_src = "Bangumi" if summary else ""
        if not summary:
            summary, summary_src = _summary_fallback(primary + secondary + tertiary, timeout)
        # v3.0 开发商：Bangumi infobox → 简介正文 → 萌娘/维基
        dev = detail.get("developer") or ""
        dev_src = "Bangumi" if dev else ""
        if not dev:
            dev = _developer_from_text(summary)
            dev_src = summary_src if dev else ""
        if not dev:
            dev, dev_src = _developer_fallback(primary + secondary + tertiary, timeout)
        # v3.3：Bangumi 详情 404 时简介里常没有开发信息，用 VNDB 的 developers 补齐。
        # 仅在开发商仍为空时查一次，不覆盖 Bangumi 已给出的封面 / 评分 / 简介。
        if not dev:
            for q in ([name_orig] if name_orig else []) + primary[:1]:
                try:
                    it = _vndb_pick(_query_vndb(q, 5, timeout), q)
                    if it and it.get("developer"):
                        dev = str(it["developer"]).strip()[:80]
                        dev_src = "VNDB"
                        break
                except Exception:
                    continue
        return {"name_orig": detail.get("name") or hit.get("title_alt") or hit.get("title") or "",
                # v2.6.4：Bangumi 中文译名，供「添加游戏资料」把库里中文名更新为标准译名
                # v3.18：R18 条目详情 404 时拿不到 name_cn，用 legacy 搜索里的中文标题兜底
                # （只认含汉字且不含假名的，避免把日文原名 / 英文名当译名覆盖进去）
                "name_cn": detail.get("name_cn") or _cn_from_hit(hit),
                "cover": detail.get("cover") or hit.get("cover") or "",
                "rating": score,
                "summary": summary,
                "summary_source": summary_src,
                "developer": dev,
                "developer_source": dev_src,
                "bgm_id": str(hit.get("id") or ""),
                "bgm_url": hit.get("url") or "",
                "source": "Bangumi"}

    if vndb_item:
        # v4.3.1：VNDB 命中时简介优先用自己的 description——此前只走萌娘/维基兜底，
        # VNDB 明明返回了 desc 却被晾着，导致一批只有 VNDB 收录的游戏简介永远为空。
        summary = (vndb_item.get("desc") or "").strip()
        summary_src = "VNDB" if summary else ""
        if not summary:
            summary, summary_src = _summary_fallback(primary + secondary + tertiary, timeout)
        # v3.0 开发商：VNDB developers → 简介正文 → 萌娘/维基
        dev = (vndb_item.get("developer") or "").strip()
        dev_src = "VNDB" if dev else ""
        if not dev:
            dev = _developer_from_text(summary)
            dev_src = summary_src if dev else ""
        if not dev:
            dev, dev_src = _developer_fallback(primary + secondary + tertiary, timeout)
        return {"name_orig": vndb_item.get("title_alt") or vndb_item.get("title") or "",
                "name_cn": "",
                "cover": vndb_item.get("cover") or "",
                "rating": None, "summary": summary, "summary_source": summary_src,
                "developer": dev, "developer_source": dev_src,
                "bgm_id": "", "bgm_url": vndb_item.get("url") or "",
                "source": "VNDB"}

    # v2.9：连 Bangumi / VNDB 都没命中时，仍尝试补一份简介
    summary, summary_src = _summary_fallback(primary + secondary + tertiary, timeout)
    if summary:
        dev = _developer_from_text(summary)
        dev_src = summary_src if dev else ""
        if not dev:
            dev, dev_src = _developer_fallback(primary + secondary + tertiary, timeout)
        return {"name_orig": "", "name_cn": "", "cover": "", "rating": None,
                "summary": summary, "summary_source": summary_src,
                "developer": dev, "developer_source": dev_src,
                "bgm_id": "", "bgm_url": "", "source": summary_src}
    return {}


def _gather_game_meta(name, exe="", timeout=8, alias=""):
    """聚合一个游戏在五个数据源上的资料。

    alias：可靠的原名（日文/英文）。有它时优先用它查 VNDB / Bangumi ——
    用户自取的中文名在库里常常搜不到，原名才是正确的钥匙。
    分别产出 `tags_texts`（结构化标签/分类）与 `desc_texts`（简介正文）。
    分类打分时标签权重远高于简介，避免简介里偶然出现的「射击」把赛车游戏带偏。
    """
    out = {"name": name, "exe": exe or "", "sources": {}, "errors": {},
           "tags_texts": [], "desc_texts": []}
    from concurrent.futures import ThreadPoolExecutor

    def safe(key, fn, *args):
        try:
            return key, fn(*args)
        except Exception as e:
            return key, {"__err__": str(e)[:100]}

    # 候选名：原名各种变体 → 中文译名 → exe 文件名/目录名
    cands = _name_candidates(name, alias, exe)
    extras = cands[:]
    qname = cands[0] if cands else name

    def vndb_job():
        for q in cands:
            try:
                r = _query_vndb(q, 3, timeout, True)
            except Exception:
                continue
            if r:
                it = _vndb_pick(r, q)
                if it:
                    return [it]
        return []

    def bangumi_job():
        # v3.17：v0 搜索对中文短名相关性很差（搜「兰斯9」给兰斯5D/战国兰斯），
        # 必须合并旧接口再用相似度挑，否则自动标签/分组拿不到 Bangumi 数据。
        for q in cands:
            pool = []
            for fn in (_query_bangumi, _query_bangumi_legacy):
                try:
                    pool.extend(fn(q, 3, timeout) or [])
                except Exception:
                    continue
            b = _pick_best_meta(pool, (q,))
            if b:
                return [b]
        # v1.5.4：名字带副标题缩写（ND / DS / HSD）时，字面匹配会被「缩写门槛」
        # 全部拒掉——这是有意的，因为本传资料不能当成衍生作的资料。此处改走
        # 「去缩写名 → 本传 → 同系列池 → 首字母缩写匹配」，把 DS 精确对到
        # -Dreaming Sheep-、ND 对到 -New Division-；对不上就返回空。
        try:
            hit = _abbr_deep_search(name, alias, timeout=timeout)
        except Exception:
            hit = None
        if hit:
            return [hit]
        return []

    def first_hit(fn):
        for q in cands:
            try:
                v = fn(q)
            except Exception:
                continue
            if v:
                return v
        return {}

    # v1.4.1：移除萌娘百科 / 百度百科 / 维基百科三个源（用处不大且拖慢聚合），
    # 元数据来源只留 VNDB + Bangumi（+ 详情接口）。
    jobs = [
        ("vndb", vndb_job),
        ("bangumi", bangumi_job),
    ]
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(safe, k, f) for k, f in jobs]
        for fut in futs:
            try:
                key, val = fut.result(timeout=timeout + 6)
            except Exception:
                continue
            if isinstance(val, dict) and "__err__" in val:
                out["errors"][key] = val["__err__"]
                continue
            out["sources"][key] = val

    # 1) 别名来源：v1.4.1 起不再从百科提取，只用候选名自身
    aliases = []

    # 2) VNDB：首查无结果时，用别名（含百科提取的原名）逐个模糊回查
    vndb_items = out["sources"].get("vndb") or []
    if not vndb_items:
        for a in aliases[:4]:
            try:
                cand = _query_vndb(a, 3, timeout, True)
            except Exception:
                cand = []
            if not cand:
                continue
            head = str(cand[0].get("title") or "") + " " + str(cand[0].get("title_alt") or "")
            if (_title_match(a, cand[0].get("title"))
                    or _title_match(a, cand[0].get("title_alt"))
                    or a.lower() in head.lower()):
                vndb_items = cand
                out["matched_alias"] = a
                break

    # VNDB 的 search 本身按多语言标题索引，中文名能搜到罗马字/日文标题的作品，
    # 返回结果的标题和用户给的中文名对不上是正常的 —— 不能用标题校验把它丢掉。
    v = vndb_items[0] if vndb_items else None
    if v:
        out["matched"] = {"vndb": v.get("title")}
        out["tags_texts"].append(v.get("title") or "")
        out["tags_texts"] += [t["name"] for t in (v.get("tags") or [])]
        out["desc_texts"].append(v.get("desc") or "")
        for a in (v.get("title_alt"), v.get("title")):
            if a and a not in aliases:
                aliases.append(a)
    else:
        out["sources"].pop("vndb", None)

    for x in extras:
        if x not in aliases:
            aliases.append(x)

    b = _pick_best(out["sources"].get("bangumi"), name, extras)
    if not b:
        # 中文名搜不到时，用资料源解析出的日文原名 / 罗马字名再查一次
        for a in aliases[:4]:
            try:
                r2 = _query_bangumi(a, 3, timeout)
            except Exception:
                continue
            b = _pick_best(r2, a)
            if b:
                out["matched_alias"] = a
                break
    if b:
        out.setdefault("matched", {})["bangumi"] = b.get("title")
        out["tags_texts"].append(b.get("title") or "")
        try:
            detail = _query_bangumi_detail(b.get("id"), timeout=timeout)
            out["sources"]["bangumi_detail"] = detail
            out["tags_texts"] += [t["name"] for t in detail.get("tags", [])]
            out["tags_texts"] += [str(x) for x in detail.get("meta_tags", [])]
            out["desc_texts"].append(detail.get("summary") or "")
        except Exception as e:
            out["errors"]["bangumi_detail"] = str(e)[:100]
    else:
        out["sources"].pop("bangumi", None)

    # v1.4.1：百科三源已移除，不再贡献标签/简介（mg/bk/wp 块已删）

    # 统一中文标签候选：Bangumi 数量 > VNDB 译名（v1.4.1 起无百科分类）
    cands = {}
    raw_items = []          # 全部原始标签（保留英文/日文原文，归一化规则要用）

    def add_cand(raw, score, src):
        nm = _clean_tag_name(raw)
        if not nm:
            return
        if nm not in cands or cands[nm]["score"] < score:
            cands[nm] = {"name": nm, "score": float(score or 0), "source": src}

    def add_raw(raw, score, src):
        nm = str(raw or "").strip()
        if nm:
            raw_items.append({"name": nm, "score": float(score or 0), "source": src})

    bd = out["sources"].get("bangumi_detail") or {}
    for t in (bd.get("tags") or []):
        add_raw(t.get("name"), t.get("count"), "Bangumi")
        add_cand(t.get("name"), int(t.get("count") or 1), "Bangumi")
    for t in (bd.get("meta_tags") or []):
        add_raw(t, 8, "Bangumi")
        add_cand(t, 8, "Bangumi")
    if v:
        for t in (v.get("tags") or []):
            sc = float(t.get("rating") or 1) * 10
            add_raw(t.get("name"), sc, "VNDB")
            zh = _vndb_tag_zh(t.get("name"))
            if zh:
                add_cand(zh, sc, "VNDB")
    # v1.4.1：百科三源已移除，不再往标签候选里加萌百/Wikipedia 分类

    out["aliases"] = aliases[:6]
    out["raw_tag_items"] = raw_items
    out["tag_candidates"] = sorted(cands.values(), key=lambda x: -x["score"])[:12]
    out["tags_texts"] = [t for t in out["tags_texts"] if t]
    out["desc_texts"] = [t for t in out["desc_texts"] if t]
    out["texts"] = out["tags_texts"] + out["desc_texts"]   # 兼容旧调用
    return out


# ---------- 分类规则 ----------
_NATURE_RULES = {
    "galgame": ["galgame", "美少女游戏", "视觉小说", "eroge", "恋爱冒险", "恋爱养成",
                "Galgame", "AVG", "ADV", "拔作", "泣きゲー"],
    "二次元手游": ["手机游戏", "移动游戏", "Android游戏", "IOS游戏", "iOS游戏", "手游",
                   "抽卡", "二次元手游", "米哈游", "鹰角网络", "库洛游戏", "gacha", "手游"],
    "单机游戏": ["单机游戏", "独立游戏", "买断制", "主机游戏", "单机", "Steam"],
    "网络游戏": ["网络游戏", "网游", "MMORPG", "多人在线", "联机", "在线对战", "电竞",
                 "电子竞技", "开箱", "赛季", "online"],
}

# 明确的网游信号：命中即判「网络游戏」，优先于平台路径与 galgame 判断。
# 只收「确实是在做多人网游」的词——「多人在线」「联机」这类描述词会把原神、
# 鸣潮这类联机手游误判成网游，所以不放进来。
# 网游信号分两档：
#   硬词 = 确实是 MMO（mmorpg / 大型多人），命中即判网络游戏，什么都不管；
#   软词 = 「网络游戏」这类泛词，很多二次元手游也带这个标签，
#          只有在不是手游客户端时才判网游（原神就属于这种）。
_STRONG_ONLINE = ("网络游戏", "网游")
_HARD_ONLINE = ("mmorpg", "大型多人", "多人在线游戏", "多人在线角色扮演", "mmorpg类")

# 同分时的优先级：网络 > galgame > 单机 > 手游
_NATURE_PRIORITY = {"网络游戏": 3, "galgame": 2, "单机游戏": 1, "二次元手游": 0}

_GENRE_RULES = {
    "射击": ["射击", "FPS", "第一人称射击", "第三人称射击", "枪战", "shooter", "弹幕射击",
             "打枪", "TPS"],
    "动作": ["动作", "ACT", "动作冒险", "动作角色扮演", "魂系", "soulslike", "平台跳跃",
             "格斗", "动作游戏", "砍杀"],
    "竞速": ["竞速", "赛车", "racing", "rac", "驾驶", "拉力", "漂移", "摩托"],
    "角色扮演": ["角色扮演", "RPG", "JRPG", "ARPG", "回合制", "角色养成", "剧情向"],
    "策略": ["策略", "战棋", "SLG", "塔防", "即时战略", "RTS", "4X", "卡牌", "自走棋",
             "模拟战略"],
    "经营模拟": ["经营", "模拟经营", "simulation", "建造", "农场", "养成", "牧场", "城市建造",
                 "模拟"],
    "音乐": ["音乐游戏", "音游", "节奏游戏", "rhythm", "音乐节奏", "打歌", "music game",
             "按键音乐", "下落式"],
    "文字冒险": ["文字冒险", "视觉小说", "ADV", "AVG", "galgame", "Galgame", "互动小说",
                 "文字游戏", "恋爱冒险", "声音小说"],
}


def _score_rules(meta, rules):
    """按关键词命中打分：结构化标签权重是简介的 6 倍，关键词越长越具体权重越高。"""
    tag_join = " ".join(meta.get("tags_texts") or []).lower()
    desc_join = " ".join(meta.get("desc_texts") or []).lower()
    scores = {}
    for cat, kws in rules.items():
        s, seen = 0, set()
        for kw in kws:
            k = kw.lower()
            if not k or k in seen:      # 规则表里大小写重复的词只计一次
                continue
            seen.add(k)
            if k in tag_join:
                s += len(kw) * 6         # 标签/分类里出现：强证据
            elif k in desc_join:
                s += len(kw)             # 只在简介里出现：弱证据
        scores[cat] = s
    return scores


# 判定 galgame 需要「强关键词」：VNDB 收录本身不够（大量带恋爱要素的 RPG 也在库里）
_STRONG_GALGAME = ("galgame", "美少女游戏", "视觉小说", "eroge", "拔作", "文字冒险",
                   "恋爱冒险", "avg", "adv")


def _catalog_hit(meta):
    """查内置二次元手游名录（v2.3）。

    依次用 游戏名 / 已知别名 / exe 路径的每一段目录名（去扩展名）去比对，
    这样 `...\\NIKKE\\nikke.exe`、`...\\Genshin Impact\\GenshinImpact.exe`
    这类英文短目录也能命中。名录是人工整理的确定资料，命中即采信，
    不再被简介里「网络游戏」「联机」之类的词带偏。
    """
    if _CATALOG_MOD is None:
        return None
    texts = [meta.get("name") or ""]
    texts.extend(meta.get("aliases") or [])
    exe = meta.get("exe") or ""
    if exe:
        for part in re.split(r"[\\/]+", exe):
            if part:
                texts.append(re.sub(r"\.(exe|bin|app|lnk)$", "", part, flags=re.I))
        texts.append(exe)
    try:
        return _CATALOG_MOD.match(*texts)
    except Exception:
        return None


def _kw_hit(text, kw):
    """关键词命中：英文/数字按词边界算，避免 adv 命中 advanced；
    中日文按子串算（中文没有分词，子串足够）。"""
    if not kw or not text:
        return False
    if re.fullmatch(r"[a-z0-9]+", kw):
        return re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", text) is not None
    return kw in text


def _classify_nature(meta):
    """判定游戏性质：galgame / 二次元手游 / 单机游戏 / 网络游戏。

    优先级（v2.3.1 重排）：
      0. 内置二次元手游名录命中 → 二次元手游；
      1. **结构化标签**里的硬 MMO 信号（mmorpg / 大型多人）→ 网络游戏；
      2. galgame 判定（VNDB 收录 / 强 galgame 标签 / galgame 目录）**先于任何软性网游词**——
         此前简介里出现一句「MMORPG / 网游」就能把 VNDB 收录的 galgame 抢到网络游戏
         （兰斯8 就是这么被误判的）；
      3. 标签里的软性网游词（网络游戏 / 网游）→ 网络游戏；
      4. 手游客户端路径 → 二次元手游；
      5. 简介里的网游证据要够具体（≥8 分，即「多人在线角色扮演」这类长词），
         单独一句 MMORPG 不算，避免「本作不是 MMORPG」把单机作品带沟里；
      6. 平台库 → 单机游戏，其余兜底单机。
    """
    exe = (meta.get("exe") or "").lower().replace("/", "\\")
    scores = _score_rules(meta, _NATURE_RULES)
    # 0) v2.3 内置二次元手游名录：确定的本地资料，优先级高于任何关键词猜测
    hit = _catalog_hit(meta)
    if hit:
        scores["二次元手游"] = max(scores.get("二次元手游", 0), 80)
        return "二次元手游", scores["二次元手游"], scores
    tags_join = " ".join(meta.get("tags_texts") or []).lower()
    desc_join = " ".join(meta.get("desc_texts") or []).lower()
    joined = tags_join + " " + desc_join

    is_mobile = ("mobile games" in exe or "mihoyo" in exe or "hypergryph" in exe)

    # 1) 只有「结构化标签」里的硬 MMO 信号才一票定网络游戏。
    #    简介里出现 mmorpg 不作数——兰斯8 的介绍里就有一句 MMORPG，
    #    直接把 VNDB 收录的 galgame 抢走了。
    if any(k in tags_join for k in _HARD_ONLINE):
        scores["网络游戏"] = scores.get("网络游戏", 0) + 30
        return "网络游戏", scores["网络游戏"], scores

    # 2) galgame 先于任何软性网游词：VNDB 收录 / 标签里的强 galgame 词 / galgame 目录
    gal_signals = []
    if meta.get("sources", {}).get("vndb"):
        gal_signals.append("vndb")
    if any(_kw_hit(tags_join, k) for k in _STRONG_GALGAME):
        gal_signals.append("tag")
    if "\\galgame" in exe:
        gal_signals.append("path")
    if gal_signals and not is_mobile:
        scores["galgame"] = max(scores.get("galgame", 0), 0) + (30 if "path" in gal_signals else 10)
        return "galgame", scores["galgame"], scores

    # 3) 标签里的软性网游词（网络游戏 / 网游）
    if not is_mobile and any(k in tags_join for k in _STRONG_ONLINE):
        scores["网络游戏"] = scores.get("网络游戏", 0) + 30
        return "网络游戏", scores["网络游戏"], scores

    # 4) 手游客户端路径
    if is_mobile:
        scores["二次元手游"] = scores.get("二次元手游", 0) + 40

    # 5) 简介里的网游证据：至少要命中「多人在线角色扮演」这类长词（≥8 分），
    #    单独一句 MMORPG / 网游 不够——否则「本作不是 MMORPG」也会被误判。
    if not is_mobile and scores.get("网络游戏", 0) >= 8:
        scores["网络游戏"] = scores.get("网络游戏", 0) + 30
        return "网络游戏", scores["网络游戏"], scores

    # 6) 任意平台库都算单机游戏（Steam / Epic / Ubisoft / EA / WeGame 一视同仁）
    if "steamapps" in exe:
        scores["单机游戏"] = scores.get("单机游戏", 0) + 14
    if any(k in exe for k in ("epic games", "ubisoft", "ea games", "origin games", "wegame")):
        scores["单机游戏"] = scores.get("单机游戏", 0) + 12

    if scores.get("二次元手游", 0) >= 12 and scores.get("网络游戏", 0) < 24:
        scores["二次元手游"] = scores.get("二次元手游", 0) + 8

    best = max(scores, key=lambda k: (scores.get(k, 0), _NATURE_PRIORITY.get(k, 0))) if scores else ""
    if not best or scores.get(best, 0) <= 0:
        # 没有任何信号 → 兜底归为单机游戏
        return "单机游戏", 1, scores
    return best, scores.get(best, 0), scores


_NON_GAME_HINTS = ("软件", "壁纸", "工具软件", "播放器", "编辑器")


def _is_non_game(meta):
    """壁纸引擎、启动器这类不是游戏，不该归入任何题材。"""
    name = (meta.get("name") or "").lower()
    if any(k in name for k in ("启动器", "launcher", "wallpaper", "壁纸")):
        return True
    tags = " ".join(meta.get("tags_texts") or []).lower()
    return any(k in tags for k in _NON_GAME_HINTS)


def _is_galgame(meta):
    """是不是 galgame：VNDB 有收录，或标签里明确写了 galgame / 视觉小说。"""
    if meta.get("sources", {}).get("vndb"):
        return True
    tags = " ".join(meta.get("tags_texts") or []).lower()
    return any(k in tags for k in ("galgame", "视觉小说", "美少女游戏", "文字冒险",
                                    "恋爱冒险", "互动小说"))


# galgame 的玩法细分：galgame 本质就是文字冒险，只有VNDB 标签里明确写了
# 「战棋 / RPG / 经营系统」这类玩法时，才允许偏离文字冒险。
_GALGAME_PLAY_TAGS = {
    "策略": ["strategy", "tactics", "tactical", "slg", "tower defense", "wargame",
             "grand strategy", "real-time strategy", "strategy game"],
    "角色扮演": ["rpg", "role playing", "battle system", "leveling", "level up",
                 "job change", "skill tree", "character growth", "party members",
                 "stat increase", "status effect"],
    "经营模拟": ["simulated economics", "raising simulation", "farm simulation",
                 "business simulation", "shopkeeping", "management sim",
                 "resource management", "time management", "raising sim"],
    "动作": ["action game", "real-time action", "side-scrolling action", "qte",
             "hack and slash"],
    "射击": ["shooter game", "shooting", "shmup", "bullet hell", "gun combat",
             "air combat"],
    "竞速": ["racing", "vehicle combat"],
}
_GALGAME_PLAY_MIN = 12       # 至少命中一个玩法关键词才改判


def _galgame_play_genre(meta):
    """galgame 的题材：默认「文字冒险」，只有明确的玩法标签才细分。"""
    scores = {c: 0 for c in _GALGAME_PLAY_TAGS}
    v = (meta.get("sources", {}).get("vndb") or [{}])[0]
    tags = [str(t.get("name") or "").lower() for t in (v.get("tags") or [])]
    for cat, kws in _GALGAME_PLAY_TAGS.items():
        for t in tags:
            for kw in kws:
                if kw in t:
                    scores[cat] += len(kw) * 6
    best = max(scores, key=lambda k: scores[k]) if scores else ""
    if best and scores[best] >= _GALGAME_PLAY_MIN:
        return best, scores[best], scores
    return "文字冒险", 30, scores


def _classify_genre(meta):
    """判定游戏题材（8 类）。galgame 一律先按文字冒险处理。"""
    if _is_non_game(meta):
        return "", 0, {}
    # v2.3：内置名录里写死了题材的，直接采信（音游、乙女这类联网标签很乱）
    hit = _catalog_hit(meta)
    if hit and hit.get("genre"):
        return hit["genre"], 80, {hit["genre"]: 80}
    if _is_galgame(meta):
        return _galgame_play_genre(meta)
    scores = _score_rules(meta, _GENRE_RULES)
    best = max(scores, key=lambda k: scores[k]) if scores else ""
    return best, scores.get(best, 0), scores


_NATURE_CHOICES = ("galgame", "二次元手游", "单机游戏", "网络游戏")
_GENRE_CHOICES = ("射击", "动作", "竞速", "角色扮演", "策略", "经营模拟", "音乐", "文字冒险")










def _lookup_one_meta(name, sources, timeout, dead=None, lock=None):
    """查单个游戏名。dead 为本次批次的熔断集合：某源一旦失败，后续游戏不再重试，
    避免 VPN 未开时每个名字都等一次超时、把整个扫描拖慢。"""
    results, errors = {}, {}
    for src in sources:
        if dead is not None and src in dead:
            continue
        fn = _DB_FUNCS.get(src)
        if not fn:
            continue
        try:
            results[src] = fn(name, timeout=timeout)
        except Exception as e:
            results[src] = []
            errors[src] = str(e)[:120]
            if dead is not None and lock is not None:
                with lock:
                    dead.add(src)
    return {"title": name, "sources": results, "errors": errors}


# ---------- 后端 API ----------
class Api:
    def __init__(self):
        _api_ref["api"] = self
        self._monitor = threading.Thread(target=self._monitor_loop, daemon=True)
        self._monitor.start()
        # v2.0.6：Python 端手柄服务。WebView2 的 Gamepad API 在 DS 蓝牙 / 非
        # XInput 设备上读不到，改由 SDL2 后端读取并用事件推给前端。
        self._gamepad = None
        try:
            import gamepad_service
            self._gamepad = gamepad_service.create_service(
                lambda ev: self._emit("pad_event", ev))
            self._gamepad.set_log(DATA / "pad_events.log")   # 事件日志，排查用
            self._gamepad.start()
            # 启动自检：2 秒后把手柄识别结果写入数据目录，方便排查
            threading.Thread(target=self._log_pad_status, daemon=True).start()
        except Exception as e:
            print(f"[gamepad] 服务启动失败: {e}", flush=True)

    def _log_pad_status(self):
        """v2.0.8：每 3 秒刷新一次手柄状态日志（含事件计数），便于排查
        「识别到了但按键没反应」到底是后端没收到还是前端没处理。"""
        while True:
            try:
                time.sleep(3.0)
                st = self.gamepad_status()
                (DATA / "gamepad.log").write_text(
                    json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass

    def gamepad_status(self):
        """前端查询后端手柄服务状态：{ok, ready, count, names, error}"""
        svc = getattr(self, "_gamepad", None)
        if not svc:
            return {"ok": False, "ready": False, "count": 0,
                    "names": [], "error": "手柄服务未启动"}
        return svc.status()

    # ---- 前端回调 ----
    def _emit(self, name, *args):
        # v4.5 双通道：即时推送（实时性好）+ 队列兜底（跨线程 evaluate_js 失败时用）
        with _EVENT_LOCK:
            _EVENT_SEQ[0] += 1
            seq = _EVENT_SEQ[0]
            _EVENT_QUEUE.append((seq, name, args))
            if len(_EVENT_QUEUE) > 512:   # 防止前端长时间不拉取时无限增长
                del _EVENT_QUEUE[:-512]
        try:
            import webview
            for w in webview.windows:
                w.evaluate_js(
                    f"window.__gvHook && window.__gvHook('{name}', "
                    f"{json.dumps(args, ensure_ascii=False)}, {seq});")
        except Exception:
            pass  # 静默失败可接受：pull_events 轮询会兜住同一事件

    def pull_events(self):
        """v4.5：前端轮询兜底接口，一次取走全部待处理事件 [seq, name, args]。"""
        with _EVENT_LOCK:
            items = list(_EVENT_QUEUE)
            _EVENT_QUEUE.clear()
        return [[s, n, list(a)] for s, n, a in items]

    # ---- 分组 ----
    def list_groups(self):
        """返回全部分组（含父子层级），每个带直接游戏数、封面与尺寸档位。
        v3.0：三级「标签分组」成员由标签动态决定，一个游戏可同时属于多个标签分组。"""
        db = load_db()
        groups = db["groups"]
        games = db["games"]
        groups.sort(key=lambda g: (g.get("parent_id") or "", g["name"]))
        direct = {}
        for game in games:
            gid = game.get("group_id") or ""
            direct[gid] = direct.get(gid, 0) + 1
        by_parent = {}
        for g in groups:
            by_parent.setdefault(g.get("parent_id") or "", []).append(g)

        sub_cache = {}

        def members_of(g):
            """普通组 = 直属游戏；标签组 = 父组子树内带该标签的游戏。"""
            if g.get("is_tag") and g.get("tag_id"):
                pid = g.get("parent_id") or ""
                if pid not in sub_cache:
                    sub_cache[pid] = _group_subtree(groups, pid) if pid else set()
                sub = sub_cache[pid]
                tid = g["tag_id"]
                return [x for x in games
                        if (x.get("group_id") or "") in sub and tid in (x.get("tags") or [])]
            return [x for x in games if (x.get("group_id") or "") == g["id"]]

        def total_of(gid, seen=None):
            """子树内实际游戏数；标签组不重复计入，避免 total 虚高。"""
            seen = seen or set()
            if gid in seen:
                return 0
            seen.add(gid)
            n = direct.get(gid, 0)
            for c in by_parent.get(gid, []):
                if c.get("is_tag"):
                    continue
                n += total_of(c["id"], seen)
            return n

        result = []
        for g in groups:
            ms = members_of(g)
            count = len(ms)
            preview = next((x.get("cover") for x in ms if x.get("cover")), "")
            is_tag = bool(g.get("is_tag"))
            result.append({"id": g["id"], "name": g["name"], "count": count,
                           "total": count if is_tag else total_of(g["id"]),
                           "parent_id": g.get("parent_id") or "",
                           "cover": g.get("cover") or "",
                           "preview": preview,
                           "size": g.get("size") or "medium",
                           "is_tag": is_tag,
                           "tag_id": g.get("tag_id") or ""})
        return result

    def add_group(self, name, parent_id=""):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "msg": "文件夹名不能为空"}
        parent_id = (parent_id or "").strip()
        db = load_db()
        if parent_id:
            parent = next((g for g in db["groups"] if g["id"] == parent_id), None)
            if not parent:
                return {"ok": False, "msg": "上级文件夹不存在"}
            # v3.0：最多三级；标签分组下不能再建子文件夹
            if parent.get("is_tag") or _group_depth(db["groups"], parent_id) >= 2:
                return {"ok": False, "msg": "最多支持三级文件夹"}
        if any(g["name"] == name for g in db["groups"]):
            return {"ok": False, "msg": "文件夹名已存在"}
        gid = _new_id("gp")
        db["groups"].append({"id": gid, "name": name, "parent_id": parent_id,
                             "cover": "", "size": "medium"})
        save_db(db)
        return {"ok": True, "group": {"id": gid, "name": name, "parent_id": parent_id,
                                      "count": 0, "total": 0, "editable": True}}

    def rename_group(self, gid, name):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "msg": "文件夹名不能为空"}
        db = load_db()
        for g in db["groups"]:
            if g["id"] == gid:
                if any(x["name"] == name and x["id"] != gid for x in db["groups"]):
                    return {"ok": False, "msg": "文件夹名已存在"}
                g["name"] = name
                save_db(db)
                return {"ok": True}
        return {"ok": False, "msg": "未找到文件夹"}

    def update_group(self, gid, name, size):
        """保存文件夹名称与大小档位。"""
        if size not in ("small", "medium", "large"):
            return {"ok": False, "msg": "无效的尺寸档位"}
        db = load_db()
        g = next((x for x in db["groups"] if x["id"] == gid), None)
        if not g:
            return {"ok": False, "msg": "未找到文件夹"}
        name = (name or "").strip()
        if not name:
            return {"ok": False, "msg": "文件夹名不能为空"}
        if any(x["name"] == name and x["id"] != gid for x in db["groups"]):
            return {"ok": False, "msg": "文件夹名已存在"}
        g["name"] = name
        g["size"] = size
        save_db(db)
        return {"ok": True, "group": {"id": gid, "name": g["name"],
                                      "cover": g.get("cover") or "", "size": size}}

    def set_group_cover(self, gid, path):
        """为分组文件夹设置自定义封面。"""
        if not path or not os.path.isfile(path):
            return {"ok": False, "msg": "图片文件不存在"}
        db = load_db()
        g = next((x for x in db["groups"] if x["id"] == gid), None)
        if not g:
            return {"ok": False, "msg": "未找到文件夹"}
        ext = Path(path).suffix.lower() or ".png"
        rel = f"group_covers/{gid}{ext}"
        try:
            shutil.copy2(path, GROUP_COVERS / f"{gid}{ext}")
        except Exception as e:
            return {"ok": False, "msg": "复制封面失败：" + str(e)[:100]}
        for old in GROUP_COVERS.glob(f"{gid}.*"):
            if old.name != f"{gid}{ext}":
                try:
                    old.unlink()
                except Exception:
                    pass
        g["cover"] = rel
        save_db(db)
        return {"ok": True, "cover": rel}

    def clear_group_cover(self, gid):
        """清除文件夹自定义封面（回退到组内首款游戏封面）。"""
        db = load_db()
        g = next((x for x in db["groups"] if x["id"] == gid), None)
        if not g:
            return {"ok": False, "msg": "未找到文件夹"}
        for old in GROUP_COVERS.glob(f"{gid}.*"):
            try:
                old.unlink()
            except Exception:
                pass
        g["cover"] = ""
        save_db(db)
        return {"ok": True}

    def delete_group(self, gid):
        """删除文件夹及其子文件夹；里面的游戏回到【被删文件夹的上一级】。

        v4.1：此前一律置空 group_id，导致「删掉二级分组 → 游戏掉回全部游戏」，
        明明是删二级属性却退到最外层。现在按层级归位：
        删一级 → 回根（全部游戏）；删二级 → 回一级；删三级 → 回二级。
        """
        db = load_db()
        node = next((g for g in db["groups"] if g["id"] == gid), None)
        if not node:
            return {"ok": False, "msg": "未找到文件夹"}
        parent = node.get("parent_id") or ""
        doomed, stack = set(), [gid]
        while stack:
            cur = stack.pop()
            if cur in doomed:
                continue
            doomed.add(cur)
            stack.extend(g["id"] for g in db["groups"] if g.get("parent_id") == cur)
        moved = 0
        for game in db["games"]:
            if game.get("group_id") in doomed:
                game["group_id"] = parent
                moved += 1
        db["groups"] = [g for g in db["groups"] if g["id"] not in doomed]
        save_db(db)
        for did in doomed:
            for old in GROUP_COVERS.glob(f"{did}.*"):
                try:
                    old.unlink()
                except Exception:
                    pass
        return {"ok": True, "deleted": len(doomed), "moved": moved, "parent": parent}

    def collapse_group(self, gid):
        """撤销分组：删除该节点下的【全部下级分组】（递归），里面的游戏回到该节点本身。

        - 右键「全部游戏」→ 清空所有分组，游戏全部回到全部游戏；
        - 右键一级分组 → 删掉它下面的所有二级/三级分组，游戏回到这个一级分组；
        - 右键二级分组 → 删掉三级分组，游戏回到这个二级分组。
        """
        db = load_db()
        gid = (gid or "").strip()
        if gid == "__all__":
            gid = ""
        if gid and not any(g["id"] == gid for g in db["groups"]):
            return {"ok": False, "msg": "分组不存在"}
        doomed, stack = set(), [gid]
        while stack:
            cur = stack.pop()
            for g in db["groups"]:
                if (g.get("parent_id") or "") == cur and g["id"] not in doomed:
                    doomed.add(g["id"])
                    stack.append(g["id"])
        if not doomed:
            return {"ok": True, "collapsed": 0, "moved": 0}
        moved = 0
        for game in db["games"]:
            if game.get("group_id") in doomed:
                game["group_id"] = gid
                moved += 1
        db["groups"] = [g for g in db["groups"] if g["id"] not in doomed]
        save_db(db)
        for did in doomed:
            for old in GROUP_COVERS.glob(f"{did}.*"):
                try:
                    old.unlink()
                except Exception:
                    pass
        return {"ok": True, "collapsed": len(doomed), "moved": moved}

    def clear_library(self, scope="__all__"):
        """清空虚拟父节点中的【库记录】——绝不删除本机游戏文件。

        - __all__：清空所有游戏 + 所有分组（视觉上「全部游戏」目录被清空/移除）
        - __unknown__：只删除资料不全的游戏记录（v4.6.4 起按 _is_meta_complete 判定）
        """
        db = load_db()
        scope = (scope or "").strip()
        # v4.5：白名单校验——未知 scope 一律拒绝，杜绝误传参数导致整库被清
        if scope not in ("__all__", "__unknown__"):
            return {"ok": False, "msg": "无效的清空范围：%s" % (scope or "空")}
        if scope == "__unknown__":
            doomed = {g["id"] for g in db["games"] if not _is_meta_complete(g)}
            db["games"] = [g for g in db["games"] if g["id"] not in doomed]
            n = len(doomed)
        else:
            n = len(db["games"])
            db["games"] = []
            db["groups"] = []
        save_db(db)
        return {"ok": True, "deleted": n, "scope": scope}

    def clear_groups_data(self):
        """v4.6：清除全部分组数据——删除所有分组，游戏回到「全部游戏」，不删游戏本身。"""
        with _DB_LOCK:
            db = load_db()
            n = len(db["groups"])
            db["groups"] = []
            for g in db["games"]:
                g["group_id"] = ""
            save_db(db)
        self._emit("games_changed", "")
        return {"ok": True, "groups": n}

    def clear_meta_data(self):
        """v4.6：清除全部资料数据——联网补全资料 + Bangumi 账户数据 + 所有游戏标签。

        游戏本体记录、exe 路径、游玩时长/历史保持不变。
        """
        with _DB_LOCK:
            db = load_db()
            # 资料字段（联网补全 + Bangumi 账户导入）清空回默认值
            reset_fields = {
                "name_orig": "", "summary": "", "developer": "",
                "bgm_rating": None, "bgm_id": "", "bgm_url": "",
                "rating": None, "comment": "",
                "play_status": "", "bgm_rate": None, "bgm_comment": "",
                "tags": [],
                "name_orig_manual": False,   # 原名清空了，手改标记一并复位
            }
            n = 0
            for g in db["games"]:
                before = any(g.get(k) not in (None, "", []) for k in reset_fields)
                for k, v in reset_fields.items():
                    g[k] = (list(v) if isinstance(v, list) else v)
                if before:
                    n += 1
            tags_n = len(db.get("tags", []))
            db["tags"] = []
            save_db(db)
        self._emit("games_changed", "")
        return {"ok": True, "games": n, "tags": tags_n}

    def move_game_to_group(self, gid, group_id):
        group_id = group_id or ""
        db = load_db()
        if group_id and not any(g["id"] == group_id for g in db["groups"]):
            return {"ok": False, "msg": "目标文件夹不存在"}
        # v3.0：标签分组是虚拟组（由标签决定），不能作为游戏归属
        tgt = next((g for g in db["groups"] if g["id"] == group_id), None)
        if tgt and tgt.get("is_tag"):
            return {"ok": False, "msg": "标签分组由标签自动生成，不能直接放入游戏"}
        for game in db["games"]:
            if game["id"] == gid:
                game["group_id"] = group_id
                save_db(db)
                return {"ok": True}
        return {"ok": False, "msg": "未找到游戏"}

    def auto_group_by_developer(self, parent_id):
        """v3.0：在一级分组下按开发商自动建二级分组，并把游戏归入对应组。"""
        parent_id = (parent_id or "").strip()
        db = load_db()
        parent = next((g for g in db["groups"] if g["id"] == parent_id), None)
        if not parent:
            return {"ok": False, "msg": "分组不存在"}
        if parent.get("is_tag") or _group_depth(db["groups"], parent_id) != 0:
            return {"ok": False, "msg": "只能在一级分组下按开发商自动分组"}
        sub = _group_subtree(db["groups"], parent_id)
        # v3.14：现有分组名也按归一化形式建索引，使 ALICESOFT / Alice Soft / Alicesoft
        # 归并到同一组；同名的多个旧组只保留第一个，其余在下方合并清理。
        children = {}
        dup_groups = []
        for g in db["groups"]:
            if (g.get("parent_id") or "") != parent_id or g.get("is_tag"):
                continue
            k = _normalize_developer((g.get("name") or "").strip())
            if k in children:
                dup_groups.append(g)
            else:
                children[k] = g
        # 把重复开发商组里的游戏改指到规范组，并删除空壳组
        created = skipped = moved = 0
        for dg in dup_groups:
            canon = children.get(_normalize_developer((dg.get("name") or "").strip()))
            if not canon:
                continue
            for gm in db["games"]:
                if (gm.get("group_id") or "") == dg["id"]:
                    gm["group_id"] = canon["id"]
                    moved += 1
            db["groups"].remove(dg)
        for game in db["games"]:
            if (game.get("group_id") or "") not in sub:
                continue
            dev = _normalize_developer((game.get("developer") or "").strip())
            if not dev:
                skipped += 1
                continue
            grp = children.get(dev)
            if not grp:
                grp = {"id": "gp" + uuid.uuid4().hex[:10], "name": dev,
                       "parent_id": parent_id, "cover": "", "size": "medium"}
                db["groups"].append(grp)
                children[dev] = grp
                created += 1
            if (game.get("group_id") or "") != grp["id"]:
                game["group_id"] = grp["id"]
                moved += 1
        save_db(db)
        return {"ok": True, "created": created, "moved": moved, "skipped": skipped}

    def auto_group_by_tag(self, parent_id):
        """v3.0：在二级分组下按标签自动建三级标签分组（一个游戏可属多个）。"""
        parent_id = (parent_id or "").strip()
        db = load_db()
        parent = next((g for g in db["groups"] if g["id"] == parent_id), None)
        if not parent:
            return {"ok": False, "msg": "分组不存在"}
        if parent.get("is_tag") or _group_depth(db["groups"], parent_id) != 1:
            return {"ok": False, "msg": "只能在二级分组下按标签自动分组"}
        sub = _group_subtree(db["groups"], parent_id)
        target = [x for x in db["games"] if (x.get("group_id") or "") in sub]
        tag_map = {t["id"]: t for t in db.get("tags", [])}
        used = set()
        for x in target:
            used.update(x.get("tags") or [])
        existing = {g.get("tag_id") for g in db["groups"]
                    if (g.get("parent_id") or "") == parent_id and g.get("is_tag")}
        created = 0
        for tid in used:
            t = tag_map.get(tid)
            if not t or tid in existing:
                continue
            gid = f"tg_{parent_id}_{tid}"
            if any(g["id"] == gid for g in db["groups"]):
                continue
            db["groups"].append({"id": gid, "name": t.get("name") or tid,
                                 "parent_id": parent_id, "cover": "", "size": "medium",
                                 "tag_id": tid, "is_tag": True})
            created += 1
        save_db(db)
        return {"ok": True, "created": created, "tags": len(used)}

    # ---- 游戏库 ----
    def list_games(self):
        db = load_db()
        group_map = {g["id"]: g["name"] for g in db["groups"]}
        with _sessions_lock:
            running = dict(_sessions)
        now = time.time()
        for g in db["games"]:
            s = running.get(g["id"])
            g["running"] = bool(s)
            g["live_seconds"] = int(now - s.start) if s else 0
            g["size_text"] = fmt_size(g.get("size_bytes", 0))
            g["total_text"] = fmt_duration(g.get("total_seconds", 0))
            g["group_name"] = group_map.get(g.get("group_id"), "")
        return db["games"]

    def add_game(self, name, exe, args="", cover_path="", calc_size=True, group_id=None,
                 run_as_admin=False, run_japanese=False, save_path="", name_orig="", developer=""):
        db = load_db()
        if not exe or not os.path.isfile(exe):
            return {"ok": False, "msg": "游戏路径不是有效文件"}
        gid = _new_id("g")
        cover_rel = ""
        if cover_path and os.path.isfile(cover_path):
            ext = Path(cover_path).suffix.lower() or ".png"
            cover_rel = f"covers/{gid}{ext}"
            shutil.copy2(cover_path, COVERS / f"{gid}{ext}")
        size = dir_size(_game_root_for(exe)) if calc_size else 0
        if not group_id or not any(g["id"] == group_id for g in db["groups"]):
            group_id = ""
        game = {
            "id": gid,
            "name": name or Path(exe).stem,
            "exe": exe,
            "args": args or "",
            "cover": cover_rel,
            "group_id": group_id,
            "size_bytes": size,
            "total_seconds": 0,
            "last_played": 0,
            "added_at": int(time.time()),
            "run_as_admin": bool(run_as_admin),
            "run_japanese": bool(run_japanese),
            "save_path": save_path or "",
            "name_orig": name_orig or "",   # v2.4 原本名称（日文/英文）
            "summary": "",                  # v2.9 游戏简介
            "developer": developer or "",   # v3.0 开发商
            "tags": [], "rating": None, "comment": "",  # v1.3
        }
        db["games"].append(game)
        save_db(db)
        return {"ok": True, "game": game}

    def update_game(self, gid, name=None, exe=None, args=None, group_id=None,
                    run_as_admin=None, run_japanese=None, save_path=None, name_orig=None,
                    developer=None, summary=None):
        """注意：pywebview 桥接按位置参数调用，不能用 **kwargs 签名。
        v4.6.4：新增 summary（游戏简介）——必须放在参数末尾，避免打乱已有位置参数。"""
        db = load_db()
        for g in db["games"]:
            if g["id"] == gid:
                if name is not None: g["name"] = name
                if exe is not None: g["exe"] = exe
                if args is not None: g["args"] = args
                if group_id is not None:
                    g["group_id"] = group_id if (not group_id or any(x["id"] == group_id for x in db["groups"])) else ""
                if run_as_admin is not None: g["run_as_admin"] = bool(run_as_admin)
                if run_japanese is not None: g["run_japanese"] = bool(run_japanese)
                if save_path is not None: g["save_path"] = save_path
                if name_orig is not None:
                    # v4.6.5：用户手动改过原名 → 打标记，同步资料时优先用它查询。
                    # 此前名原排在最末（怕 PotatoVN 写错），导致「改了原名点同步无效」。
                    if str(name_orig).strip() != str(g.get("name_orig") or "").strip():
                        g["name_orig_manual"] = True
                    g["name_orig"] = name_orig
                if developer is not None: g["developer"] = developer
                if summary is not None: g["summary"] = summary
                save_db(db)
                return {"ok": True}
        return {"ok": False, "msg": "未找到游戏"}

    def delete_game(self, gid, delete_files=False):
        """删除游戏。delete_files=True 时连同整个游戏文件夹一起删除。"""
        db = load_db()
        ok, why = self._delete_one(db, gid, bool(delete_files))
        if not ok:
            return {"ok": False, "msg": why}
        save_db(db)
        self._emit("games_changed", "")
        return {"ok": True}

    def preview_delete(self, gids):
        """返回待删除记录对应的游戏目录，供前端二次确认时展示。"""
        db = load_db()
        ids = set(gids or [])
        out = []
        for g in db["games"]:
            if g["id"] not in ids:
                continue
            root = _game_root_for(g.get("exe", ""), g.get("watch_exe", ""))
            ok, why = _can_delete_root(root, g.get("exe", ""))
            out.append({"id": g["id"], "name": g.get("name", ""), "root": root,
                        "can_delete": ok, "reason": why})
        return {"ok": True, "items": out}

    def set_cover(self, gid, cover_path):
        db = load_db()
        if not cover_path or not os.path.isfile(cover_path):
            return {"ok": False, "msg": "封面文件不存在"}
        ext = Path(cover_path).suffix.lower() or ".png"
        rel = f"covers/{gid}{ext}"
        for g in db["games"]:
            if g["id"] == gid:
                old_rel = g.get("cover") or ""
                # v4.5：先复制到临时文件再原子替换，成功后才删旧图——
                # 此前先删后复制，复制失败（占用/磁盘满）会导致封面永久丢失
                target = COVERS / f"{gid}{ext}"
                tmp = COVERS / f"{gid}{ext}.tmp-{threading.get_ident()}"
                try:
                    shutil.copy2(cover_path, tmp)
                    os.replace(tmp, target)
                except Exception as e:
                    try:
                        tmp.unlink(missing_ok=True)
                    except Exception:
                        pass
                    return {"ok": False, "msg": "保存封面失败：" + str(e)[:120]}
                # 新图已就位，删除旧图（扩展名不同才算两个文件）
                if old_rel and old_rel != rel:
                    try:
                        (DATA / old_rel).unlink(missing_ok=True)
                    except Exception:
                        pass
                g["cover"] = rel
                save_db(db)
                return {"ok": True, "cover": rel}
        return {"ok": False, "msg": "未找到游戏"}

    def refresh_size(self, gid):
        db = load_db()
        for g in db["games"]:
            if g["id"] == gid:
                g["size_bytes"] = dir_size(_game_root_for(g["exe"], g.get("watch_exe", "")))
                save_db(db)
                return {"ok": True, "size_text": fmt_size(g["size_bytes"])}
        return {"ok": False}

    def recalc_sizes(self):
        """批量重算占用空间：按游戏安装根目录统计，而不是 exe 所在的子目录。"""
        db = load_db()
        changed = []
        total = len(db["games"])
        for idx, g in enumerate(db["games"]):
            exe = g.get("exe", "")
            old = int(g.get("size_bytes") or 0)
            if not exe or not os.path.isfile(exe):
                continue
            root = _game_root_for(exe, g.get("watch_exe", ""))
            if not os.path.isdir(root):
                continue
            new = dir_size(root)
            g["size_bytes"] = new
            if abs(new - old) > 1024 * 1024:
                changed.append({"id": g["id"], "name": g.get("name", ""),
                                "old": old, "new": new})
            try:
                self._emit("size_progress", int((idx + 1) * 100 / max(1, total)),
                           "%d/%d %s" % (idx + 1, total, g.get("name", "")))
            except Exception:
                pass
        save_db(db)
        return {"ok": True, "total": total, "changed": changed}

    # ==================== v1.9 批量操作与自动化管理 ====================
    def bulk_set_group(self, gids, group_id):
        """批量移动到指定分组。"""
        ids = set(gids or [])
        if not ids:
            return {"ok": False, "msg": "没有选中游戏"}
        db = load_db()
        group_id = group_id or ""
        tgt = next((g for g in db["groups"] if g["id"] == group_id), None)
        if group_id and not tgt:
            return {"ok": False, "msg": "分组不存在"}
        # v3.0：标签分组是虚拟组，不能作为归属目标
        if tgt and tgt.get("is_tag"):
            return {"ok": False, "msg": "标签分组由标签自动生成，不能直接放入游戏"}
        n = 0
        for g in db["games"]:
            if g["id"] in ids:
                g["group_id"] = group_id
                n += 1
        save_db(db)
        return {"ok": True, "count": n}

    def bulk_add_tags(self, gids, tag_ids):
        """批量追加标签（不清除已有标签）。"""
        ids = set(gids or [])
        if not ids:
            return {"ok": False, "msg": "没有选中游戏"}
        db = load_db()
        valid = {t["id"] for t in db.get("tags", [])}
        add = [t for t in (tag_ids or []) if t in valid]
        if not add:
            return {"ok": False, "msg": "标签无效"}
        n = 0
        for g in db["games"]:
            if g["id"] not in ids:
                continue
            cur = list(g.get("tags") or [])
            for t in add:
                if t not in cur:
                    cur.append(t)
            g["tags"] = cur
            n += 1
        save_db(db)
        return {"ok": True, "count": n}

    def bulk_update(self, gids, group_id=None, tag_add=None, tag_remove=None, tag_replace=None):
        """v3.0 批量管理：一次调用同时处理分组与标签。

        group_id=None 表示不改分组；"" 表示移出所有分组。
        tag_replace 非 None 时整组覆盖，其次追加 tag_add、移除 tag_remove。
        """
        ids = set(gids or [])
        if not ids:
            return {"ok": False, "msg": "没有选中游戏"}
        db = load_db()
        valid_tags = {t["id"] for t in db.get("tags", [])}
        change_group = group_id is not None
        if change_group:
            gid = group_id or ""
            tgt = next((g for g in db["groups"] if g["id"] == gid), None)
            if gid and not tgt:
                return {"ok": False, "msg": "分组不存在"}
            if tgt and tgt.get("is_tag"):
                return {"ok": False, "msg": "标签分组由标签自动生成，不能直接放入游戏"}
        add = [t for t in (tag_add or []) if t in valid_tags]
        rem = set(t for t in (tag_remove or []) if t in valid_tags)
        rep = None
        if tag_replace is not None:
            rep = list(dict.fromkeys(t for t in tag_replace if t in valid_tags))
        n = 0
        for g in db["games"]:
            if g["id"] not in ids:
                continue
            if change_group:
                g["group_id"] = group_id or ""
            cur = list(g.get("tags") or [])
            if rep is not None:
                cur = list(rep)
            else:
                for t in add:
                    if t not in cur:
                        cur.append(t)
                if rem:
                    cur = [t for t in cur if t not in rem]
            g["tags"] = cur
            n += 1
        save_db(db)
        return {"ok": True, "count": n}

    def _delete_one(self, db, gid, delete_files=False):
        """删除单个游戏；delete_files=True 时整个游戏目录一并删除。返回 (ok, msg)。"""
        target = next((g for g in db["games"] if g["id"] == gid), None)
        if not target:
            return False, "未找到游戏"
        with _sessions_lock:
            if gid in _sessions:
                return False, "「%s」正在运行，请先结束记录" % target.get("name", "")
        if delete_files:
            exe = target.get("exe") or ""
            root = _game_root_for(exe, target.get("watch_exe", ""))
            ok, why = _can_delete_root(root, exe)
            if not ok:
                return False, "无法删除本地文件：%s" % why
            try:
                shutil.rmtree(root)
            except Exception as e:
                return False, "删除文件夹失败（可能正被占用）：%s" % str(e)[:120]
        if target.get("cover"):
            try:
                (DATA / target["cover"]).unlink(missing_ok=True)
            except Exception:
                pass
        db["games"] = [g for g in db["games"] if g["id"] != gid]
        return True, ""

    def bulk_delete(self, gids, delete_files=False):
        ids = list(gids or [])
        if not ids:
            return {"ok": False, "msg": "没有选中游戏"}
        db = load_db()
        done, failed = 0, []
        for gid in ids:
            ok, why = self._delete_one(db, gid, bool(delete_files))
            if ok:
                done += 1
            else:
                failed.append(why)
        save_db(db)
        self._emit("games_changed", "")
        return {"ok": True, "deleted": done, "failed": failed}

    def catalog_info(self):
        """v2.3：内置二次元手游名录概况，供界面显示「资料补充」规模。"""
        if _CATALOG_MOD is None:
            return {"ok": False, "count": 0, "titles": []}
        st = _CATALOG_MOD.stats()
        return {"ok": True, "count": st["count"], "titles": st["titles"]}

    def auto_organize(self, mode="nature", gids=None, limit_tags=10, apply=False, timeout=8):
        """一键自动化整理（v1.9 / v2.4 新增 meta）。

        mode: nature 按性质分组 / genre 按题材分组 / tags 打标签 /
              meta 补游戏资料（封面 + 原本名称 + Bangumi 评分）
        apply=False 只返回提案（供前端预览），True 时写入数据库。
        """
        if mode not in ("nature", "genre", "tags", "meta"):
            return {"ok": False, "msg": "未知的整理模式"}
        self._auto_cancelled = False     # v2.6.4：每次分析开始重置停止标志
        if offline_enabled():
            return _offline_result()
        db = load_db()
        gid_set = _gid_set(gids)   # v4.5：单字符串不再退化为全库
        targets = [g for g in db["games"] if (not gid_set or g["id"] in gid_set)]
        if not targets:
            return {"ok": False, "msg": "没有可整理的游戏"}
        total = len(targets)
        # v1.9.8：本地已有标签也参与归一化，手动打过「黑丝」「loli控」等旧标签时
        # 重跑自动标签同样会补上统一的中文标签。
        tag_name_map = {t["id"]: t.get("name", "") for t in db.get("tags", [])}

        def work(g):
            if mode == "meta":
                # v2.4.1：只走 Bangumi/VNDB 的专用解析，比五源聚合快很多
                rm = _resolve_game_meta(g.get("name", ""), g.get("name_orig", "") or "",
                                        g.get("exe", ""), timeout=timeout,
                                        name_orig_manual=bool(g.get("name_orig_manual")))
                summary = rm.get("summary") or ""
                summary_original = ""
                summary_translated = False
                return {"id": g["id"], "name": g.get("name", ""),
                        "sources": [rm.get("source")] if rm.get("source") else [],
                        "errors": {},
                        "name_orig": rm.get("name_orig") or "",
                        "name_cn": rm.get("name_cn") or "",   # v2.6.4：Bangumi 中文译名
                        "cover_url": rm.get("cover") or "",
                        "bgm_rating": rm.get("rating"), "bgm_id": rm.get("bgm_id") or "",
                        "bgm_url": rm.get("bgm_url") or "", "meta_source": rm.get("source") or "",
                        "summary": summary,
                        "summary_source": rm.get("summary_source") or "",
                        "summary_original": summary_original,
                        "summary_translated": summary_translated,
                        "developer": rm.get("developer") or "",
                        "developer_source": rm.get("developer_source") or "",
                        "has_cover": bool(g.get("cover")),
                        "skip": not (rm.get("name_orig") or rm.get("cover")
                                     or rm.get("rating") is not None or rm.get("name_cn")
                                     or rm.get("summary") or rm.get("developer"))}
            meta = _gather_game_meta(g.get("name", ""), g.get("exe", ""),
                                     timeout=timeout, alias=g.get("name_orig", "") or "")
            # v2.3：先查内置名录，命中就在结果里标明来源与 PC 端形态
            hit = _catalog_hit(meta)
            srcs = sorted([k for k in meta.get("sources", {}) if k != "bangumi_detail"])
            if hit:
                srcs.append("内置名录")
            item = {"id": g["id"], "name": g.get("name", ""),
                    "sources": srcs,
                    "errors": meta.get("errors") or {},
                    "catalog": (hit.get("zh") or hit.get("en") or "") if hit else "",
                    "local_pc": (_CATALOG_MOD.pc_label(hit.get("pc"))
                                 if (hit and _CATALOG_MOD) else "")}
            if mode == "tags":
                # 统一中文标签：Bangumi 高频标签优先，VNDB 英文已译为中文，
                # 社区标签做补充，全部过滤纯英文与繁体。
                cands = meta.get("tag_candidates") or []
                names = []
                for t in cands:
                    nm = t.get("name") or ""
                    if nm and nm not in names:
                        names.append(nm)
                    if len(names) >= limit_tags:
                        break
                # v1.9.8：归一化补充标签（丝袜 / 萝莉 / 妹系 / 姐系 / 后宫；v4.8.0 起不含 NTR）——
                # 热门前 10 个之外，只要原始标签或本地已有标签命中就一律附加。
                raw_items = list(meta.get("raw_tag_items") or [])
                raw_items += [{"name": n, "score": 0} for n in
                              (tag_name_map.get(t, "") for t in (g.get("tags") or [])) if n]
                norm = _normalize_tag_list(raw_items)
                item["normalized"] = [n for n, _s in norm]
                for nm, _sc in sorted(norm, key=lambda x: -x[1]):
                    if nm not in names:
                        names.append(nm)
                # v2.3：名录命中的作品补上两个最稳的标签，排在前面
                if hit:
                    extra = [t for t in ("二次元", "手游") if t not in names]
                    if extra:
                        names = extra + names
                        item["normalized"] = list(dict.fromkeys(extra + item["normalized"]))
                item["tags"] = names
                srcs = [t.get("source") for t in cands[:limit_tags]]
                srcs += ["归一化"] * max(0, len(names) - len(srcs))
                item["tag_sources"] = srcs[:len(names)]
                item["aliases"] = meta.get("aliases") or []
                item["skip"] = not names
            else:
                fn = _classify_genre if mode == "genre" else _classify_nature
                cat, score, scores = fn(meta)
                if mode == "genre":
                    # galgame 的题材基准就是文字冒险，资料缺失时用 galgame 身份兜底
                    nat, _ns, _nsc = _classify_nature(meta)
                    if (nat == "galgame" or _is_galgame(meta)) and (not cat or score < 30):
                        cat, score = "文字冒险", max(score, 30)
                item["category"] = cat
                item["score"] = score
                item["top"] = sorted(scores.items(), key=lambda x: -x[1])[:3]
                # 性质模式不再因分数低而跳过：所有游戏都必须落到某个性质分组
                item["skip"] = (not cat) if mode == "nature" else ((not cat) or score < 20)
            return item

        proposals, failed = [], []
        from concurrent.futures import ThreadPoolExecutor
        from concurrent.futures import TimeoutError as _FutTimeout
        ex = ThreadPoolExecutor(max_workers=5)
        cancelled = False
        _MISS = object()
        try:
            futs = [(g, ex.submit(work, g)) for g in targets]
            for i, (g, fut) in enumerate(futs):
                if getattr(self, "_auto_cancelled", False):
                    cancelled = True
                    break
                # v2.6.5：轮询等待（每 0.2 秒查一次停止标志）。
                # 旧版直接 fut.result(timeout=30+)，点「停止」后要等当前网络请求
                # 返回才检查标志，所以「正在停止…」会卡很久。
                got = _MISS
                while True:
                    if getattr(self, "_auto_cancelled", False):
                        cancelled = True
                        break
                    try:
                        got = fut.result(timeout=0.2)
                        break
                    except _FutTimeout:
                        continue
                    except Exception as e:
                        failed.append({"id": g["id"], "name": g.get("name", ""),
                                       "error": str(e)[:100]})
                        break
                if cancelled:
                    break
                if got is not _MISS:
                    proposals.append(got)
                try:
                    self._emit("auto_progress", int((i + 1) * 100 / max(1, total)),
                               "%d/%d %s" % (i + 1, total, g.get("name", "")))
                except Exception:
                    pass
        finally:
            # 停止时不等待剩余任务（cancel_futures 取消排队中的），保证「停止」即时生效
            try:
                ex.shutdown(wait=not cancelled, cancel_futures=True)
            except Exception:
                pass

        if cancelled:
            return {"ok": False, "cancelled": True, "msg": "已停止分析",
                    "mode": mode, "proposals": proposals, "failed": failed}

        created, applied = [], 0
        if apply:
            db2 = load_db()
            created, applied = self._apply_auto(db2, mode, proposals)
            save_db(db2)
            self._emit("games_changed", "")
        return {"ok": True, "mode": mode, "proposals": proposals, "failed": failed,
                "applied": applied, "created_groups": created,
                "proxy": _system_proxy()}

    def cancel_auto_organize(self):
        """v2.6.4：前端点「停止分析」时调用。
        只置标志位，正在跑的 auto_organize 在下一个进度检查点返回 cancelled。"""
        self._auto_cancelled = True
        return {"ok": True}

    def _apply_auto(self, db2, mode, proposals):
        """把预览方案写入数据库，返回 (新建分组名列表, 生效数量)。"""
        byid = {g["id"]: g for g in db2["games"]}
        created, applied = [], 0
        if mode == "meta":
            # v2.4：补原名 / Bangumi 评分 / 封面。已有封面的不动，避免覆盖自定义封面。
            # 封面下载并发 5 路，275 款也不会等太久。
            from concurrent.futures import ThreadPoolExecutor
            jobs = []
            for p in proposals:
                if p.get("skip"):
                    continue
                g = byid.get(p["id"])
                if not g:
                    continue
                if p.get("name_orig"):
                    g["name_orig"] = p["name_orig"]
                # v2.9：写入游戏简介（Bangumi → 萌娘百科 → Wikipedia）
                if p.get("summary"):
                    g["summary"] = p["summary"]
                # v3.0：写入开发商（Bangumi → VNDB → 萌娘百科 → Wikipedia）
                # v3.14：归一化开发商名，避免 ALICESOFT / Alice Soft / Alicesoft 建出多个分组
                if p.get("developer"):
                    g["developer"] = _normalize_developer(p["developer"])
                # v2.6.4：把中文名更新为 Bangumi 的中文译名（有译名才覆盖，避免清空）
                if p.get("name_cn"):
                    g["name"] = p["name_cn"]
                if p.get("bgm_rating") is not None:
                    g["bgm_rating"] = p["bgm_rating"]
                    g["bgm_id"] = p.get("bgm_id") or g.get("bgm_id", "")
                    g["bgm_url"] = p.get("bgm_url") or g.get("bgm_url", "")
                if p.get("cover_url"):
                    # v3.18：资料补全 / 同步时以联网封面为准，覆盖旧图。
                    # 旧版「已有封面就不动」是为了保护自定义封面，但补资料修好匹配后，
                    # 旧封面往往正是错配留下的错图，不覆盖就永远修不回来。
                    jobs.append((g, p["cover_url"]))
                applied += 1

            def grab(g, url):
                try:
                    rel = _save_cover_bytes(_http_bytes(url, timeout=12), g["id"], url)
                    if rel:
                        g["cover"] = rel
                except Exception:
                    pass

            if jobs:
                with ThreadPoolExecutor(max_workers=5) as ex:
                    list(ex.map(lambda t: grab(*t), jobs))
            return created, applied

        if mode == "tags":
            for p in proposals:
                g = byid.get(p["id"])
                if not g or not p.get("tags"):
                    continue
                tids = []
                for nm in p["tags"]:
                    t = next((x for x in db2["tags"] if x["name"] == nm), None)
                    if not t:
                        t = {"id": "t%d%02d" % (int(time.time() * 1000), len(db2["tags"])),
                             "name": nm, "color": ""}
                        while any(x["id"] == t["id"] for x in db2["tags"]):
                            t["id"] += "x"
                        db2["tags"].append(t)
                    tids.append(t["id"])
                cur = list(g.get("tags") or [])
                for t in tids:
                    if t not in cur:
                        cur.append(t)
                g["tags"] = cur
                applied += 1
            return created, applied

        for p in proposals:
            if p.get("skip") or not p.get("category"):
                continue
            g = byid.get(p["id"])
            if not g:
                continue
            name = p["category"]
            grp = next((x for x in db2["groups"]
                        if (x.get("name") or "").lower() == name.lower()), None)
            if not grp:
                new_id = "gp%d" % int(time.time() * 1000)
                while any(x["id"] == new_id for x in db2["groups"]):
                    new_id += "x"
                grp = {"id": new_id, "name": name}
                db2["groups"].append(grp)
                created.append(name)
            g["group_id"] = grp["id"]
            applied += 1
        return created, applied

    def apply_auto_plan(self, mode, proposals):
        """应用前端预览后确认的方案，不再重复联网分析。"""
        if mode not in ("nature", "genre", "tags", "meta") or not isinstance(proposals, list):
            return {"ok": False, "msg": "参数不正确"}
        db = load_db()
        created, applied = self._apply_auto(db, mode, proposals)
        save_db(db)
        self._emit("games_changed", "")
        return {"ok": True, "applied": applied, "created_groups": created}

    # v4.9.0：重新扫描现有库的启动路径——按新规则修正「抓错 exe」的条目
    _CN_MARK_RE = re.compile(r"(?:^|[^a-z0-9])(?:cn|ch|chs|zh|zh_cn|zhcn|sc|simplified|schinese|simp)(?:$|[^a-z0-9])", re.I)

    def rescan_launch_paths(self, apply=False):
        """按 v4.8.9 的抓取规则，检查并修正现有游戏的启动路径。

        只处理两类「明确抓错」的情况，绝不碰用户手动指定到其他目录的路径：
        1. 已知二次元手游（异环/鸣潮等）当前指向游戏本体，而同安装目录存在启动器
           → 改为启动器 exe，并记录 watch_exe 供计时监控。
        2. 游戏 exe 所在目录里同时有「同名 + 中文标识」候选（Game.exe / Game_cn.exe）
           且当前 exe 不含中文标识 → 换成中文版。

        apply=False 只返回预览清单（不写库）；apply=True 才真正应用。
        每条变更都记录 原名/旧路径/新路径/原因，前端展示供用户确认。
        """
        db = load_db()
        plans = []
        # ---- 1) 手游：本体 → 启动器 ----
        # 目录名 → (启动器相对路径, 游戏本体 glob, 显示名关键字)
        mobile_by_name = {
            "终末地": ("Launcher.exe", "games/*/Endfield.exe"),
            "异环": ("NTELauncher.exe", "NTELauncher/NTEGame.exe"),
            "鸣潮": ("launcher.exe", "Wuthering Waves Game/Wuthering Waves.exe"),
            "战双": ("launcher.exe", ""),
        }
        for g in db["games"]:
            cur = g.get("exe", "")
            if not cur or not os.path.isfile(cur):
                continue
            name = g.get("name", "")
            if g.get("launcher_game") and g.get("watch_exe"):
                continue   # 已经是启动器模式，无需改
            for key, (launcher_rel, game_glob) in mobile_by_name.items():
                if key not in name:
                    continue
                # 从当前本体路径反推安装根目录（本体可能在 Wuthering Waves Game/ 子目录）
                curp = Path(cur)
                base = curp.parent
                # 尝试往上找含启动器的目录（最多 3 层）
                for _ in range(4):
                    cand_launcher = base / launcher_rel
                    if cand_launcher.is_file():
                        watch = str(curp)
                        if game_glob:
                            matches = list(base.glob(game_glob))
                            if matches:
                                watch = str(matches[0])
                        plans.append({
                            "gid": g["id"], "name": name, "old": cur,
                            "new": str(cand_launcher), "reason": "手游改抓启动器",
                            "launcher_game": True, "watch_exe": watch,
                        })
                        break
                    base = base.parent
                break
        # ---- 2) galgame：非中文版 → 同目录中文版 ----
        for g in db["games"]:
            if any(p["gid"] == g["id"] for p in plans):
                continue
            cur = g.get("exe", "")
            if not cur or not os.path.isfile(cur):
                continue
            curp = Path(cur)
            stem = curp.stem
            if self._CN_MARK_RE.search(stem):
                continue   # 当前已是中文版
            # 同目录内找「当前文件名 + 中文后缀」的兄弟 exe（如 Game.exe → Game_cn.exe）
            try:
                sibs = [p for p in curp.parent.glob("*.exe")
                        if p.name.lower() != curp.name.lower()
                        and self._CN_MARK_RE.search(p.stem)
                        and p.stem.lower().startswith(stem.lower())]
            except Exception:
                sibs = []
            if sibs:
                # 多个中文候选时按打分规则选最优
                best = max(sibs, key=lambda p: _exe_score(p, curp.parent, g.get("name", "")))
                plans.append({
                    "gid": g["id"], "name": g.get("name", ""), "old": cur,
                    "new": str(best), "reason": "优先中文版启动程序",
                    "launcher_game": bool(g.get("launcher_game")),
                    "watch_exe": g.get("watch_exe", ""),
                })
        if not apply:
            return {"ok": True, "preview": True, "plans": plans, "count": len(plans)}
        # ---- 应用 ----
        applied = 0
        for p in plans:
            for g in db["games"]:
                if g["id"] == p["gid"]:
                    g["exe"] = p["new"]
                    g["launcher_game"] = p.get("launcher_game", False)
                    g["watch_exe"] = p.get("watch_exe", "")
                    break
            applied += 1
        if applied:
            save_db(db)
            self._emit("games_changed", "")
        return {"ok": True, "preview": False, "applied": applied, "plans": plans}

    def browse_file(self, mode="file", multi=False, initial_dir=""):
        """调用系统文件选择框。mode: file / dir / image
        v4.9.0：initial_dir 指定打开时的初始目录（编辑游戏时默认定位到当前 exe 所在目录）。
        """
        import webview
        file_types = ("游戏程序 (*.exe)", "所有文件 (*.*)")
        if mode == "image":
            file_types = ("图片 (*.png;*.jpg;*.jpeg;*.webp;*.gif)", "所有文件 (*.*)")
        if mode == "le":
            # pywebview 要求每个过滤器严格形如 "描述 (*.扩展名)"：括号内必须是
            # 带 *. 前缀的扩展名，且描述只允许 \w 与空格。否则 parse_file_type
            # 抛 ValueError，点「手动指定」会直接报错。LE.exe / LEProc.exe 都是
            # exe，用 *.exe 覆盖即可。
            file_types = ("Locale Emulator (*.exe)", "所有文件 (*.*)")
        # v4.9.1：初始目录——pywebview 各版本参数名不同（新 directory / 旧 initial_directory），
        # 按 inspect 签名自动匹配；都不支持就不传，退回系统记忆目录
        # v4.9.4：WinForms 的 InitialDirectory 不认正斜杠路径（前端统一转成 / 了），
        # 必须先 normpath 标准化成反斜杠，否则静默失效、对话框回退上次目录
        kw = {}
        if initial_dir and os.path.isdir(initial_dir):
            try:
                import inspect as _inspect
                params = _inspect.signature(
                    webview.Window.create_file_dialog).parameters
                native = os.path.normpath(initial_dir)
                if "directory" in params:
                    kw["directory"] = native
                elif "initial_directory" in params:
                    kw["initial_directory"] = native
            except Exception:
                kw = {}
        if mode == "dir":
            result = webview.windows[0].create_file_dialog(
                webview.FOLDER_DIALOG, allow_multiple=False, **kw)
        else:
            result = webview.windows[0].create_file_dialog(
                webview.OPEN_DIALOG, allow_multiple=multi, file_types=file_types, **kw)
        if not result:
            return []
        return list(result) if isinstance(result, (tuple, list)) else [result]

    def reveal_exe(self, gid):
        db = load_db()
        for g in db["games"]:
            if g["id"] == gid:
                if str(g.get("exe") or "").lower().startswith("steam://"):
                    return {"ok": False,
                            "msg": "这是 Steam 游戏，没有本地路径。可在 Steam 客户端右键游戏 → 管理 → 浏览本地文件"}
                folder = os.path.dirname(g["exe"])
                try:
                    if os.name == "nt":
                        subprocess.Popen(["explorer", folder])
                    elif sys.platform == "darwin":
                        subprocess.Popen(["open", folder])
                    else:
                        subprocess.Popen(["xdg-open", folder])
                    return {"ok": True}
                except Exception as e:
                    return {"ok": False, "msg": str(e)}
        return {"ok": False}

    # ---- v1.4.0 存档自动备份 ----
    def _save_dirs(self, game):
        """取游戏的存档目录列表（支持用 ; 或 | 分隔的多个目录）。"""
        raw = str((game or {}).get("save_path") or "")
        parts = [p.strip() for p in re.split(r"[;|]", raw) if p.strip()]
        return [p for p in parts if os.path.isdir(p)]

    def backup_save(self, gid="", note="", manual=True):
        """把游戏存档目录打包成 zip。返回 {ok, id, msg, size}。"""
        db = load_db()
        game = next((g for g in db.get("games", []) if str(g.get("id")) == str(gid)), None)
        if not game:
            return {"ok": False, "msg": "未找到游戏"}
        dirs = self._save_dirs(game)
        if not dirs:
            return {"ok": False, "msg": "该游戏未设置有效的存档目录"}
        gdir = SAVES / str(gid)
        gdir.mkdir(parents=True, exist_ok=True)
        now = time.time()
        bid = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + ("-%d" % int(now % 100))
        zpath = gdir / (bid + ".zip")
        tmp = gdir / (bid + ".zip.tmp")
        count = 0
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for d in dirs:
                    base = os.path.basename(os.path.normpath(d)) or "save"
                    for root, _sub, files in os.walk(d):
                        for fn in files:
                            fp = Path(root) / fn
                            try:
                                rel = Path(os.path.relpath(fp, d))
                                zf.write(fp, str(Path(base) / rel))
                                count += 1
                            except Exception:
                                continue
            if count == 0:
                tmp.unlink(missing_ok=True)
                return {"ok": False, "msg": "存档目录里没有文件"}
            tmp.replace(zpath)
            meta = {"id": bid, "time": now, "note": str(note or "")[:120],
                    "manual": bool(manual), "files": count,
                    "size": zpath.stat().st_size, "dirs": dirs}
            (gdir / (bid + ".json")).write_text(
                json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            # 轮换：超出 max_save_backups 时删最旧的（保留手动标记为 pinned 的）
            try:
                cap = max(1, min(int(load_settings().get("max_save_backups", 10)), 100))
                metas = []
                for f in gdir.glob("*.json"):
                    try:
                        metas.append(json.loads(f.read_text(encoding="utf-8")))
                    except Exception:
                        continue
                metas.sort(key=lambda m: m.get("time", 0), reverse=True)
                for m in metas[cap:]:
                    if m.get("pinned"):
                        continue
                    (gdir / (m["id"] + ".zip")).unlink(missing_ok=True)
                    (gdir / (m["id"] + ".json")).unlink(missing_ok=True)
            except Exception:
                pass
            return {"ok": True, "id": bid, "files": count, "size": meta["size"]}
        except Exception as e:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return {"ok": False, "msg": "备份失败：" + str(e)[:120]}

    def list_saves(self, gid=""):
        gdir = SAVES / str(gid)
        if not gdir.is_dir():
            return {"ok": True, "saves": []}
        out = []
        for f in gdir.glob("*.json"):
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
                m["exists"] = (gdir / (m.get("id", "") + ".zip")).exists()
                out.append(m)
            except Exception:
                continue
        out.sort(key=lambda m: m.get("time", 0), reverse=True)
        return {"ok": True, "saves": out}

    def restore_save(self, gid="", backup_id=""):
        """恢复备份。目标文件比备份新时拒绝覆盖，防止丢失进度。"""
        gdir = SAVES / str(gid)
        zpath = gdir / (str(backup_id) + ".zip")
        mpath = gdir / (str(backup_id) + ".json")
        if not zpath.exists() or not mpath.exists():
            return {"ok": False, "msg": "备份不存在"}
        try:
            meta = json.loads(mpath.read_text(encoding="utf-8"))
        except Exception:
            return {"ok": False, "msg": "备份信息损坏"}
        backup_time = float(meta.get("time", 0))
        # mtime 保护：任一目标文件比备份新（2 秒容差）就拒绝
        for d in (meta.get("dirs") or []):
            if not os.path.isdir(d):
                continue
            for root, _sub, files in os.walk(d):
                for fn in files:
                    fp = Path(root) / fn
                    try:
                        if fp.stat().st_mtime > backup_time + 2:
                            return {"ok": False,
                                    "msg": "存档目录里有比备份更新的文件（%s），为防丢失进度已拒绝覆盖。"
                                           "确认要强制覆盖请先手动移走该文件。" % fp.name}
                    except Exception:
                        continue
        # 解压到临时目录再写回，避免半写入
        tmpdir = gdir / (".restore-" + str(backup_id))
        try:
            if tmpdir.exists():
                shutil.rmtree(tmpdir)
            tmpdir.mkdir(parents=True)
            with zipfile.ZipFile(zpath) as zf:
                zf.extractall(tmpdir)
            restored = 0
            for d in (meta.get("dirs") or []):
                if not os.path.isdir(d):
                    continue
                base = os.path.basename(os.path.normpath(d)) or "save"
                src = tmpdir / base
                if src.is_dir():
                    for item in src.rglob("*"):
                        if item.is_file():
                            dst = Path(d) / item.relative_to(src)
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(item, dst)
                            restored += 1
            return {"ok": True, "restored": restored}
        except Exception as e:
            return {"ok": False, "msg": "恢复失败：" + str(e)[:120]}
        finally:
            try:
                shutil.rmtree(tmpdir, ignore_errors=True)
            except Exception:
                pass

    def delete_save(self, gid="", backup_id=""):
        gdir = SAVES / str(gid)
        zpath = gdir / (str(backup_id) + ".zip")
        mpath = gdir / (str(backup_id) + ".json")
        if not zpath.exists():
            return {"ok": False, "msg": "备份不存在"}
        try:
            zpath.unlink()
            mpath.unlink(missing_ok=True)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)[:100]}

    def toggle_save_pin(self, gid="", backup_id=""):
        gdir = SAVES / str(gid)
        mpath = gdir / (str(backup_id) + ".json")
        if not mpath.exists():
            return {"ok": False, "msg": "备份不存在"}
        try:
            m = json.loads(mpath.read_text(encoding="utf-8"))
            m["pinned"] = not bool(m.get("pinned"))
            mpath.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "pinned": m["pinned"]}
        except Exception as e:
            return {"ok": False, "msg": str(e)[:100]}

    # v1.4.7：只认真正的存档类目录名。之前把 Data/Games 也算进去，
    # 《太太的恢复术》的候选成了游戏本体 Data 目录（备份会把游戏数据全打包）。
    _SAVE_DIR_HINT = re.compile(
        r"(save|セーブ|存档|备份|backup|セーブデータ)", re.I)

    def scan_save_dirs(self, gid):
        """v1.4.6：自动扫描游戏的存档目录候选，免手动填路径。

        三路并查：①exe 所在目录 2 层内的 save 类子目录；
        ②Saved Games / Documents/My Games 下与游戏名同名的目录；
        ③AppData(Roaming|Local) 下与游戏名或开发商名匹配的目录。
        返回 [{path, how}]，已过滤不存在项。
        """
        db = load_db()
        g = next((x for x in db["games"] if x["id"] == gid), None)
        if not g:
            return {"ok": False, "msg": "游戏不存在"}
        out, seen = [], set()

        def add(p, how):
            p = str(p or "").strip()
            if not p or not os.path.isdir(p):
                return
            key = os.path.normcase(os.path.normpath(p))
            if key in seen:
                return
            seen.add(key)
            out.append({"path": p, "how": how})

        # 名字关键词：取游戏名的显著片段（去括号副标题、取前 8 字）与开发商名。
        # v1.4.10：补 exe 名与安装目录名——很多 galgame 在 AppData/Saved Games
        # 的存档目录用的是 exe 名或安装目录名，跟中文游戏名对不上号
        name = re.sub(r"[（(【\[].*?[)）\]】]", "", str(g.get("name") or "")).strip()
        tokens = [name[:8]] if len(name) >= 2 else []
        for extra in (g.get("name_orig"), g.get("developer")):
            e = re.sub(r"[（(【\[].*?[)）\]】]", "", str(extra or "")).strip()
            if len(e) >= 3:
                tokens.append(e[:12])
        exe = str(g.get("exe") or "")

        def _push_token(tk):
            tk = (tk or "").strip()
            if len(tk) >= 3 and tk.lower() not in {t.lower() for t in tokens}:
                tokens.append(tk[:24])

        if exe and not exe.lower().startswith("steam://"):
            _ex = exe.replace("/", "\\")
            _push_token(os.path.splitext(os.path.basename(_ex))[0])
            _push_token(os.path.basename(os.path.dirname(_ex)))
        # ①exe 目录 2 层内的 save 类目录（本体目录本身绝不能当候选——
        #   备份会把整个游戏打包进去）
        if exe and os.path.isdir(os.path.dirname(exe) or ""):
            root = os.path.dirname(exe)
            try:
                for cur, dirs, _f in os.walk(root):
                    depth = os.path.relpath(cur, root).count(os.sep)
                    if depth >= 2:
                        dirs[:] = []
                        continue
                    for d in list(dirs):
                        if self._SAVE_DIR_HINT.search(d):
                            add(os.path.join(cur, d), "游戏目录内的存档夹")
            except Exception:
                pass
        # ②③ 常见用户目录。v1.4.10：补 Documents 本体与 AppData\LocalLow
        # （Unity 游戏存 LocalLow/<厂商>/<游戏名>）；支持两层匹配
        # （Roaming\<厂商>\<游戏名> 这种厂商在上、游戏在下的结构）
        prof = os.environ.get("USERPROFILE") or ""
        docs = os.path.join(prof, "Documents") if prof else ""
        roots = [
            (os.path.join(prof, "Saved Games"), "Saved Games"),
            (docs, "文档"),
            (os.path.join(docs, "My Games"), "文档\\My Games"),
            (os.path.join(prof, r"AppData\Roaming"), "AppData\\Roaming"),
            (os.path.join(prof, r"AppData\Local"), "AppData\\Local"),
            (os.path.join(prof, r"AppData\LocalLow"), "AppData\\LocalLow"),
        ]
        for base, label in roots:
            if not base or not os.path.isdir(base):
                continue
            try:
                for d in os.listdir(base):
                    full = os.path.join(base, d)
                    if not os.path.isdir(full):
                        continue
                    dl = d.lower()
                    hit = any(t and t.lower() in dl for t in tokens)
                    if not hit:
                        # 两层结构：本层不匹配 → 看子目录名是否匹配游戏关键词
                        try:
                            for s in os.listdir(full):
                                if os.path.isdir(os.path.join(full, s)) and \
                                        any(t and t.lower() in s.lower() for t in tokens):
                                    sub2 = [x for x in (os.listdir(os.path.join(full, s)) or [])
                                            if self._SAVE_DIR_HINT.search(x)
                                            and os.path.isdir(os.path.join(full, s, x))]
                                    if sub2:
                                        for x in sub2[:3]:
                                            add(os.path.join(full, s, x),
                                                "%s · %s\\%s 下的存档夹" % (label, d, s))
                                    else:
                                        add(os.path.join(full, s),
                                            "%s · %s 下的同名目录" % (label, d))
                                    hit = True
                                    break
                        except Exception:
                            pass
                    if hit:
                        # 匹配目录本身；若其下有 save 类子目录优先给子目录
                        sub = [s for s in (os.listdir(full) or [])
                               if self._SAVE_DIR_HINT.search(s)
                               and os.path.isdir(os.path.join(full, s))]
                        if sub:
                            for s in sub[:3]:
                                add(os.path.join(full, s), "%s · %s 下的存档夹" % (label, d))
                        else:
                            add(full, "%s · 与游戏名匹配" % label)
            except Exception:
                pass
        return {"ok": True, "count": len(out), "dirs": out[:14],
                "current": str(g.get("save_path") or "")}

    def set_save_path(self, gid, path=""):
        """v1.4.6：只更新存档目录（扫描结果一键采用）。"""
        return self.update_game(gid, save_path=str(path or "").strip())

    def open_save_path(self, gid):
        """打开游戏的自定义存档目录。"""
        db = load_db()
        game = next((g for g in db["games"] if g["id"] == gid), None)
        if not game:
            return {"ok": False, "msg": "未找到游戏"}
        sp = game.get("save_path", "")
        if not sp:
            return {"ok": False, "msg": "该游戏未设置存档位置，请先在编辑中添加"}
        if not os.path.isdir(sp):
            return {"ok": False, "msg": "存档目录不存在或已被移动，请检查设置"}
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", sp])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", sp])
            else:
                subprocess.Popen(["xdg-open", sp])
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    # ---- 启动与计时 ----
    def launch_game(self, gid):
        db = load_db()
        game = next((g for g in db["games"] if g["id"] == gid), None)
        if not game:
            return {"ok": False, "msg": "未找到游戏"}
        with _sessions_lock:
            if gid in _sessions:
                return {"ok": False, "msg": "该游戏已在运行"}

        exe = game["exe"]
        # v1.4.0：Steam 游戏用 steam://rungameid/ 协议启动，没有本地 exe 文件。
        # 这类游戏不做本地进程计时（Steam 客户端会拉起游戏，进程名不可预知），
        if str(exe).lower().startswith("steam://"):
            try:
                if os.name == "nt":
                    os.startfile(exe)   # noqa: S606  交给系统协议处理
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", exe])
                else:
                    subprocess.Popen(["xdg-open", exe])
            except Exception as e:
                return {"ok": False, "msg": "启动 Steam 游戏失败：%s" % str(e)[:100]}
            with _DB_LOCK:
                db2 = load_db()
                for g in db2["games"]:
                    if g["id"] == gid:
                        g["last_played"] = int(time.time())
                        break
                save_db(db2)
            self._emit("launched", gid)
            return {"ok": True, "steam": True,
                    "msg": "已交给 Steam 启动；时长可用「同步 Steam」更新"}
        if not os.path.isfile(exe):
            return {"ok": False, "msg": "游戏文件不存在，可能被移动或删除"}
        args = game.get("args", "")
        run_admin = bool(game.get("run_as_admin", False))
        run_jp = bool(game.get("run_japanese", False))

        # v1.7.3 聚合启动器：启动的是启动器，但计时目标是游戏本体进程。
        # 启动器可能一直开着，用进程名快照而不是启动器 PID 判断游戏是否结束。
        watch_exe = (game.get("watch_exe") or "").strip()
        launcher_game = bool(game.get("launcher_game")) and bool(watch_exe) and os.path.isfile(watch_exe)
        grace_sec = 600 if launcher_game else 60

        # 构造实际启动目标：日语模式用 Locale Emulator 包装游戏
        launch_target = exe
        launch_args = args
        no_pid = launcher_game
        monitor_name = os.path.basename(watch_exe if launcher_game else exe).lower()

        if run_jp:
            # v1.3.2：自动找到 Locale Emulator 并用 -runas 指定配置启动
            le, _src = find_le()
            if le:
                guid = load_settings().get("le_guid", "")
                launch_target = le
                # LEProc.exe -runas "<guid>" "<game.exe>" [游戏参数]
                parts = ["-runas"]
                if guid:
                    parts.append(f'"{guid}"')
                parts.append(f'"{exe}"')
                if args:
                    parts.append(args)
                launch_args = " ".join(parts)
                monitor_name = os.path.basename(exe).lower()
                no_pid = True
            else:
                # 本机没装 LE：按普通方式启动，不让用户卡在报错上
                run_jp = False

        cwd = os.path.dirname(exe)

        # 进程名快照需在真正启动前采集（供 LE / 提权等无稳定 PID 的场景计时）
        baseline = process_pids_by_name(monitor_name)
        # 全局开关：是否让游戏以普通权限启动（默认开）
        want_unelevated = bool(load_settings().get("unelevated_game", True))

        try:
            if run_admin and os.name == "nt":
                # 用户显式勾选「以管理员身份运行」：走提权路径（SynthKeep 自身已提权，不再弹 UAC）
                ok, msg = launch_elevated(launch_target, launch_args, cwd)
                if not ok:
                    return {"ok": False, "msg": msg}
                name_probe = {
                    "exe_name": monitor_name, "baseline": baseline,
                    "seen": False, "grace_until": time.time() + grace_sec,   # LE/提权/启动器：给外壳进程留足拉起时间
                }
                sess = Session(gid, None, None, name_probe=name_probe, exe_path=(watch_exe or exe))
            else:
                # 默认降权启动：游戏以普通权限(Medium IL)运行，Magpie 等窗口挂钩/注入
                # 工具便无需管理员即可作用到游戏窗口（UIPI 不再拦截）。
                # 若游戏 manifest 强制 requireAdministrator，降权会失败(740)，
                # 此时自动回退到继承 SynthKeep 高权限的直接启动，且不会弹 UAC。
                proc = None
                if os.name == "nt" and want_unelevated:
                    ue_ok, ue_proc, ue_msg = launch_unelevated(launch_target, launch_args, cwd)
                    if ue_ok:
                        proc = ue_proc
                    else:
                        print(f"[launch] 降权启动不可用，回退高权限启动：{ue_msg}", flush=True)
                if proc is None:
                    # Windows 下必须传命令行字符串：传列表会被 list2cmdline 二次加引号，
                    # 带引号的参数（如 LE 的 -runas）会被拼坏。
                    if os.name == "nt":
                        cmdline = f'"{launch_target}"' + ((" " + launch_args) if launch_args else "")
                        proc = subprocess.Popen(
                            cmdline, cwd=cwd,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                        )
                    else:
                        proc = subprocess.Popen(
                            [launch_target] + ([launch_args] if launch_args else []), cwd=cwd
                        )
                if no_pid:
                    # 日语 LE 模式：LE 主进程常会退出，用游戏本体进程名快照计时
                    name_probe = {
                        "exe_name": monitor_name, "baseline": baseline,
                        "seen": False, "grace_until": time.time() + grace_sec,   # LE/提权/启动器：给外壳进程留足拉起时间
                    }
                    sess = Session(gid, proc.pid, proc, name_probe=name_probe, exe_path=(watch_exe or exe))
                else:
                    sess = Session(gid, proc.pid, proc, exe_path=(watch_exe or exe))
        except OSError as e:
            if getattr(e, "winerror", None) == 740:
                return {"ok": False, "msg": "该程序需要管理员权限，请在编辑游戏中勾选「以管理员身份运行」"}
            return {"ok": False, "msg": f"启动失败：{e}"}
        except Exception as e:
            return {"ok": False, "msg": f"启动失败：{e}"}

        with _sessions_lock:
            _sessions[gid] = sess
        game["last_played"] = int(time.time())
        save_db(db)
        self._emit("launched", gid)
        return {"ok": True, "pid": sess.pid}

    def stop_tracking(self, gid):
        with _sessions_lock:
            sess = _sessions.pop(gid, None)
        if not sess:
            return {"ok": False, "msg": "该游戏未在运行"}
        self._settle(sess)
        return {"ok": True}

    def get_running(self):
        # v1.4.0 修「运行时长与结算对不上」：旧版返回 seconds=now-start（已实时），
        # 前端又加 Date.now()-_at，把刷新间隔重复计了一遍，越刷新越偏大。
        # 现在只回会话开始时间戳，由前端单点计算 elapsed，杜绝双重计时。
        with _sessions_lock:
            return {gid: {"pid": s.pid, "start": s.start,
                          "seconds": int(time.time() - s.start)}  # seconds 兼容旧调用方
                    for gid, s in _sessions.items()}

    def _settle(self, sess):
        # 无 PID 会话若从未真正启动，不计入时长（写一行日志便于排查：SynthKeep_Data/track.log）
        if sess.name_probe and not sess.name_probe.get("seen"):
            try:
                with open(DATA / "track.log", "a", encoding="utf-8") as f:
                    f.write("%s  未探测到进程 %s（游戏 %s），本次不计时\n"
                            % (time.strftime("%Y-%m-%d %H:%M:%S"),
                               sess.name_probe.get("exe_name"), sess.game_id))
            except Exception:
                pass
            self._emit("games_changed")
            return
        # v1.4.0：扣掉失焦暂停时间；若结算时仍处于失焦，先把这段也算上
        paused = float(getattr(sess, "paused_seconds", 0) or 0)
        if getattr(sess, "pause_since", None):
            paused += time.time() - sess.pause_since
        elapsed = max(0, int(time.time() - sess.start - paused))
        # v4.5：读-改-写整体加锁，避免与 API 写库/另一会话结算发生 lost update
        with _DB_LOCK:
            db = load_db()
            for g in db["games"]:
                if g["id"] == sess.game_id:
                    g["total_seconds"] = g.get("total_seconds", 0) + elapsed
                    g["last_played"] = int(time.time())
                    break
            save_db(db)
            # v1.3：记录每日时长明细（按会话开始当天归属）
            day = time.strftime("%Y-%m-%d", time.localtime(sess.start))
            hist = load_history()
            per_game = hist.setdefault(sess.game_id, {})
            per_game[day] = per_game.get(day, 0) + elapsed
            save_history(hist)
        # v1.4.0：游戏退出时自动备份存档（设置开关，默认关——避免悄悄占空间）
        try:
            cfg = load_settings()
            if bool(cfg.get("auto_backup_save", False)):
                self.backup_save(sess.game_id, note="自动备份", manual=False)
        except Exception:
            pass
        self._emit("session_ended", sess.game_id, elapsed)
        self._emit("games_changed")

    def _monitor_loop(self):
        global _last_game_running
        while True:
            time.sleep(3)
            now = time.time()
            with _sessions_lock:
                items = list(_sessions.items())
            # v1.4.0：前台失焦暂停计时（设置 pause_on_blur 可关，默认开）。
            # 每 30 秒读一次配置，避免 3 秒循环频繁读盘。
            if now - _blur_cfg["at"] > 30:
                try:
                    _blur_cfg["on"] = bool(load_settings().get("pause_on_blur", True))
                except Exception:
                    pass
                _blur_cfg["at"] = now
            fg = foreground_pids() if (_sessions and _blur_cfg["on"]) else set()
            for gid, sess in items:
                if not session_alive(sess, now):
                    with _sessions_lock:
                        if _sessions.get(gid) is sess:
                            del _sessions[gid]
                    self._settle(sess)
                    continue
                # 前台进程的父链已包含在 fg 里（LE 等启动器场景）。
                # fg 为空 = 检测不到前台（桌面/无窗口），保守按计时处理，不误暂停。
                if getattr(sess, "pid", None) and _blur_cfg["on"]:
                    if fg and sess.pid not in fg:
                        if sess.pause_since is None:
                            sess.pause_since = now
                    elif sess.pause_since is not None:
                        sess.paused_seconds += now - sess.pause_since
                        sess.pause_since = None

    # ---- 皮肤 ----
    def get_theme(self):
        t = load_theme()
        bg = t.get("bg_image", "")
        if bg and (DATA / bg).exists():
            # 加版本号破缓存：WebView 会缓存固定 URL，换图后必须让 URL 变化才能显示新图
            ver = _safe_num(t.get("bg_version", 0), 0, int)
            # v4.5：bg_image 来自可导入的 theme.json，白名单校验防 CSS/路径注入
            bg_norm = str(bg).replace("\\", "/")
            safe_bg = (not any(c in bg_norm for c in ("'", '"', ";", "(", ")", ":", "?"))
                       and ".." not in bg_norm
                       and re.match(r"^skins/[\w\-./]+\.(png|jpg|jpeg|webp|gif)$", bg_norm, re.I))
            t["bg_url"] = f"/__file__/{bg_norm}?v={ver}" if safe_bg else ""
        else:
            t["bg_url"] = ""
        return t

    def get_about_info(self):
        # v1.6.11：关于页「内核」= WebView2 运行时版本。此前剥离音乐/本机配置时
        # 误删了本方法，前端一直卡在「检测中…」。这里补回。
        return {"ok": True, "webview2": _webview2_runtime_version()}

    def set_theme(self, accent=None, accent2=None, bg_color=None,
                  card_alpha=None, bg_alpha=None, font_scale=None, text_color=None):
        t = load_theme()
        if accent: t["accent"] = accent
        if accent2: t["accent2"] = accent2
        if bg_color: t["bg_color"] = bg_color
        if card_alpha is not None: t["card_alpha"] = _safe_num(card_alpha, 0.85, lo=0.0, hi=1.0)
        if bg_alpha is not None: t["bg_alpha"] = _safe_num(bg_alpha, 0.5, lo=0.0, hi=1.0)
        if font_scale is not None: t["font_scale"] = _safe_num(font_scale, 1.0, lo=0.5, hi=2.5)
        if text_color is not None: t["text_color"] = text_color   # v1.5.3 空字符串=跟随色调
        save_theme(t)
        return {"ok": True, "theme": self.get_theme()}

    def set_bg_image(self, img_path):
        if not img_path or not os.path.isfile(img_path):
            return {"ok": False, "msg": "图片文件不存在"}
        ext = Path(img_path).suffix.lower() or ".png"
        target = SKINS / f"background{ext}"
        for f in SKINS.glob("background.*"):
            if f != target:
                try: f.unlink()
                except Exception: pass
        shutil.copy2(img_path, target)
        t = load_theme()
        t["bg_image"] = f"skins/{target.name}"
        t["bg_version"] = _safe_num(t.get("bg_version", 0), 0, int) + 1  # 每次换图递增，强制前端重新加载
        save_theme(t)
        return {"ok": True, "theme": self.get_theme()}

    def clear_bg_image(self):
        t = load_theme()
        t["bg_image"] = ""
        save_theme(t)
        for f in SKINS.glob("background.*"):
            try: f.unlink()
            except Exception: pass
        return {"ok": True, "theme": self.get_theme()}

    def reset_theme(self):
        _save_json(THEME_FILE, {
            "accent": "#7d55e6", "accent2": "#5666f7", "bg_image": "",
            "bg_color": "#12101e", "card_alpha": 0.85, "bg_alpha": 0.5,
            "font_scale": 1.0, "bg_version": 0, "color_mode": "light",
        })
        for f in SKINS.glob("background.*"):
            try: f.unlink()
            except Exception: pass
        return {"ok": True, "theme": self.get_theme()}

    def reset_color_settings(self):
        """v4.7.7：只重置「颜色设定」（色调模式 / 主色调 / 辅助色 / 背景色 /
        文字色 / 界面透明度），不动背景图片与桌面歌词样式。"""
        t = load_theme()
        t["color_mode"] = "light"
        t["accent"] = "#7d55e6"
        t["accent2"] = "#5666f7"
        t["bg_color"] = "#12101e"
        t["text_color"] = ""        # 空 = 跟随当前色调模式
        t["card_alpha"] = 0.85
        save_theme(t)
        return {"ok": True, "theme": self.get_theme()}

    # ---- 全局设置（Locale Emulator 等） ----
    def get_settings(self):
        return load_settings()

    def set_settings(self, settings):
        """v5.0.2：保存整份设置（前端 toggles 用）。沿用 load/save 保证字段兼容。"""
        try:
            if not isinstance(settings, dict):
                return {"ok": False, "msg": "设置格式不正确"}
            s = load_settings()
            # 只接收本次新增的开关，避免旧版前端缺字段时把其它配置清掉
            # v1.4.0 存档自动备份开关
            if "auto_backup_save" in settings:
                s["auto_backup_save"] = bool(settings["auto_backup_save"])
            if "pause_on_blur" in settings:
                s["pause_on_blur"] = bool(settings["pause_on_blur"])
            if "max_save_backups" in settings:
                try:
                    s["max_save_backups"] = max(1, min(int(settings["max_save_backups"]), 100))
                except Exception:
                    pass
            # v1.4.0 Steam 库导入配置
            save_settings(s)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)[:120]}

    def get_bgm_token(self):
        tok = str(load_settings().get("bgm_token") or "").strip()
        return {"ok": True, "token": tok, "configured": bool(tok)}

    def set_bgm_token(self, token):
        tok = str(token or "").strip()
        s = load_settings()
        if tok:
            s["bgm_token"] = tok
        else:
            for k in ("bgm_token", "bgm_refresh_token", "bgm_token_expiry",
                      "bgm_user_id", "bgm_username"):
                s.pop(k, None)
        save_settings(s)
        return {"ok": True, "configured": bool(tok)}

    def verify_bgm_token(self, token=None):
        """用 /v0/me 验证令牌。不传 token 时用当前保存的。"""
        tok = str(token if token is not None else
                  load_settings().get("bgm_token") or "").strip()
        if not tok:
            return {"ok": False, "msg": "请先填写访问令牌"}
        try:
            txt = _http_text("https://api.bgm.tv/v0/me", timeout=8,
                             headers={"Authorization": "Bearer " + tok})
            d = json.loads(txt)
            uid = d.get("id")
            if uid is None:
                return {"ok": False, "msg": "令牌无效或已过期"}
            return {"ok": True, "user_id": uid,
                    "username": str(d.get("username") or d.get("nickname") or "")}
        except Exception as e:
            code = getattr(e, "code", None)
            msg = "令牌无效或已过期" if code in (401, 403) else (
                "无法连接 Bangumi，请检查代理" if code is None else "验证失败：" + str(code))
            return {"ok": False, "msg": msg}

    # ---- v3.5：OAuth 一键登录（授权码换令牌 + 自动刷新） ----
    def bgm_oauth_login_url(self, state):
        """生成 Bangumi 授权页 URL（state 用于防跨站，回调时校验）。"""
        import urllib.parse
        _cid, _sec = _bgm_keys()
        q = urllib.parse.urlencode({
            "client_id": _cid,
            "response_type": "code",
            "redirect_uri": BGM_REDIRECT_URI,
            "state": state,
        })
        return "https://bgm.tv/oauth/authorize?" + q

    def bgm_oauth_exchange(self, code):
        """用户授权后拿 code 换 access_token / refresh_token，并存入设置。"""
        code = str(code or "").strip()
        if not code:
            return {"ok": False, "msg": "授权码为空"}
        _cid, _sec = _bgm_keys()
        if not _cid or not _sec:
            return {"ok": False, "msg": "未配置 Bangumi 应用凭据（请在 SynthKeep_Data/settings.json 填入 bgm_client_id / bgm_client_secret）"}
        try:
            txt = _http_text("https://bgm.tv/oauth/access_token", {
                "grant_type": "authorization_code",
                "client_id": _cid,
                "client_secret": _sec,
                "code": code,
                "redirect_uri": BGM_REDIRECT_URI,
            }, timeout=12, form=True)
            d = json.loads(txt)
            if not d.get("access_token"):
                return {"ok": False, "msg": "换取令牌失败：" + str(d.get("error") or d.get("error_description") or "未知错误")}
            _bgm_store_tokens(d)
            # 换取名号用于界面显示（存进设置，重开软件也能显示）
            name = ""
            try:
                me = json.loads(_http_text("https://api.bgm.tv/v0/me", timeout=8))
                name = str(me.get("username") or me.get("nickname") or "")
            except Exception:
                pass
            if name:
                s = load_settings()
                s["bgm_username"] = name
                save_settings(s)
            return {"ok": True, "username": name,
                    "user_id": d.get("user_id"), "configured": True}
        except Exception as e:
            return {"ok": False, "msg": "换取令牌失败：" + str(e)[:120]}

    def bgm_refresh_token(self):
        """用 refresh_token 续期（access_token 默认 7 天过期）。"""
        try:
            return {"ok": True, "configured": True} if _bgm_do_refresh() else \
                   {"ok": False, "msg": "刷新失败，请重新登录"}
        except Exception as e:
            return {"ok": False, "msg": "刷新失败：" + str(e)[:100]}

    # ---- v3.11 导入 Bangumi 账户数据（评分 / 评价 / 标签 / 游玩状态） ----
    # 游戏条目（subject_type=4）的收藏类型：1 想玩 / 2 玩过 / 3 在玩 / 4 搁置 / 5 抛弃
    _BGM_STATUS = {1: "want", 2: "done", 3: "doing", 4: "onhold", 5: "dropped"}

    def bgm_status(self):
        """v3.17：Bangumi 登录状态（资料分析页据此提示 R18 条目受限）。"""
        s = load_settings()
        tok = str(s.get("bgm_token") or "").strip()
        exp = 0.0
        try:
            exp = float(s.get("bgm_token_expiry") or 0)
        except Exception:
            exp = 0.0
        expired = bool(tok and exp and time.time() > exp)
        return {"ok": True,
                "logged_in": bool(tok) and not expired,
                "username": str(s.get("bgm_username") or ""),
                "expired": expired}

    def dlsite_info(self, query="", limit=8):
        """v1.4.1：查 DLsite 作品（RJ/VJ 编号直接查详情，关键词走搜索）。"""
        try:
            import dlsite as _dl
        except Exception:
            return {"ok": False, "msg": "DLsite 模块缺失"}
        q = str(query or "").strip()
        if not q:
            return {"ok": False, "msg": "请给出 RJ/VJ 编号或作品名关键词"}
        try:
            lim = max(1, min(int(limit), 12))
        except Exception:
            lim = 8
        wid = _dl.normalize_id(q)
        if wid:
            d = _dl.detail(wid)
            if not d:
                return {"ok": False, "msg": "没找到 DLsite 作品 %s（可能已下架或编号错误）" % wid}
            lines = ["《%s》" % d["name"],
                     "DLsite 评分：%s（%d 人评价，5 分制已换算为 10 分制）"
                     % (d["score"] if d["score"] else "暂无", d["votes"])]
            if d.get("maker_id"):
                lines.append("社团/开发商：" + d["maker_id"])
            if d.get("date"):
                lines.append("发售：" + d["date"])
            if d.get("tags"):
                lines.append("题材：" + "、".join(d["tags"][:6]))
            lines.append("链接：" + d["url"])
            return {"ok": True, "text": "\n".join(lines), "items": [d], "source": "DLsite"}
        items = _dl.search(q, limit=lim)
        if not items:
            return {"ok": False, "msg": "DLsite 没搜到「%s」相关的作品（DLsite 以同人作品为主）" % q[:40]}
        # 关键词搜索只给列表（逐条查评分太慢），用户可再给编号查详情
        lines = ["DLsite 搜到 %d 部作品：" % len(items)]
        for i, it in enumerate(items, 1):
            bits = []
            if it.get("developer"):
                bits.append(it["developer"][:20])
            if it.get("score"):
                bits.append("评分 %s" % it["score"])
            lines.append("%d. 《%s》%s，编号 %s" %
                         (i, it["name"][:60], (" · " + " · ".join(bits)) if bits else "", it["id"]))
        lines.append("要查某部的评分/详情，请告诉我它的 RJ 编号。")
        return {"ok": True, "text": "\n".join(lines), "items": items, "source": "DLsite"}

    def bgm_friend_top(self, username="", limit=2, sort="recent", days=0, tag=""):
        """v1.3.3 只读查询：Bangumi 好友的收藏。

        收藏接口每一条就已经内嵌了作品名 / 作品标签 / Bangumi 均分 / 收藏更新时间，
        所以一次分页读完即可，不需要像以前那样逐条再查详情（那是 17 秒的来源）。

        sort=recent 按他最近更新时间倒序（问「最近玩过 / 最近打的」）
        sort=rate   按他打的分数倒序（问「评分最高 / 最推荐」）
        days>0      只看最近 N 天
        tag         按作品本身的 Bangumi 标签过滤（ntr/寝取/纯爱…），也匹配原名与中文名
        """
        from urllib.parse import quote as _quote
        from datetime import datetime, timezone

        try:
            lim = int(limit)
        except Exception:
            lim = 2
        lim = max(1, min(lim, 20))
        try:
            days = int(days)
        except Exception:
            days = 0
        days = max(0, min(days, 3650))
        sort = "rate" if str(sort or "").lower() in ("rate", "score", "top", "rating") else "recent"
        tag = str(tag or "").strip().lower().lstrip("#")
        # v1.4.1：galgame/旮旯给木 是"游戏大类"不是标签，问「最近玩过哪些 galgame」
        # 就是问最近玩过哪些游戏，带这个 tag 去筛会 0 命中、答非所问。
        if tag in ("galgame", "gal", "旮旯给木", "给木", "游戏", "gall", "all"):
            tag = ""

        # 标签同义词：网上对这类的写法很杂，只匹配 ntr 会漏掉「寝取られ」
        _alias = {
            "ntr": ("ntr", "寝取", "netorare"),
            "寝取": ("ntr", "寝取", "netorare"),
            "寝取られ": ("ntr", "寝取", "netorare"),
            "纯爱": ("纯爱", "pure"),
            "百合": ("百合", "yuri"),
        }
        keys = [tag] if tag else []
        for k, vs in _alias.items():
            if tag and (tag in k or k in tag):
                keys = list(vs)
                break

        s = load_settings()
        if not str(s.get("bgm_token") or "").strip():
            return {"ok": False, "msg": "请先在「设置 → 高级设置 → Bangumi 账号」登录"}

        target = str(username or "").strip().lstrip("@")
        if target.lower().startswith("http"):
            target = [p for p in target.replace("#", "").split("/") if p][-1].split("?")[0]
        if not target:
            return {"ok": False,
                    "msg": ("Bangumi 开放接口不提供好友列表。请告诉我好友的用户名或他的个人主页链接"
                            "（形如 https://bgm.tv/user/xxx），我就能查他玩过哪些游戏。")}

        # 1) 拉取收藏（只看游戏类条目 subject_type=4）
        #    单页 100 条实测可用（200 直接 400）；先拿 total 再并发补齐其余页，
        #    747 条收藏从串行 17 秒降到几秒。
        base = ("https://api.bgm.tv/v0/users/%s/collections?subject_type=4&limit=100&offset=%%d"
                % _quote(target))
        try:
            first = json.loads(_http_text(base % 0, timeout=15))
        except Exception as e:
            if getattr(e, "code", None) == 404:
                return {"ok": False,
                        "msg": ("没找到 Bangumi 用户「%s」。开放接口只认用户名或数字 ID，"
                                "请给我他的个人主页链接（形如 https://bgm.tv/user/xxx）" % target)}
            return {"ok": False, "msg": "读取「%s」的收藏失败：%s" % (target, str(e)[:100])}
        pages = [first] if isinstance(first, dict) else []
        try:
            total = int((first or {}).get("total") or 0)
        except Exception:
            total = 0
        if total > 100:
            offsets = list(range(100, min(total, 2000), 100))

            def _fetch(off):
                try:
                    return json.loads(_http_text(base % off, timeout=15))
                except Exception:
                    return None
            # v1.4.1：加总超时保护。旧版 ex.map 会无限等最慢的页，网络抖动时
            # 整次查询超过前端 60 秒超时，按钮永远停在「重试中」。
            # 现在最多等 35 秒，已完成的页照常处理（数据只是少几页，不会卡死）。
            try:
                from concurrent.futures import ThreadPoolExecutor, as_completed
                deadline = time.time() + 35
                with ThreadPoolExecutor(max_workers=4) as ex:
                    futs = [ex.submit(_fetch, off) for off in offsets]
                    for fut in as_completed(futs, timeout=35):
                        try:
                            d = fut.result()
                            if isinstance(d, dict):
                                pages.append(d)
                        except Exception:
                            pass
                        if time.time() > deadline:
                            break
            except Exception:
                pass

        items = []
        seen = set()
        for d in pages:
            for it in (d.get("data") or []):
                sub = it.get("subject") or {}
                sid = str(it.get("subject_id") or sub.get("id") or "")
                if not sid or sid in seen:
                    continue
                seen.add(sid)
                try:
                    rate = int(it.get("rate") or 0)
                except Exception:
                    rate = 0
                tg = []
                for t in (sub.get("tags") or []):
                    nm = str((t or {}).get("name") or "").strip()
                    if nm:
                        tg.append(nm)
                try:
                    score = float(sub.get("score") or 0) or None
                except Exception:
                    score = None
                items.append({
                    "id": sid,
                    "name": str(sub.get("name_cn") or sub.get("name") or ("Bangumi 条目 " + sid)),
                    "name_jp": str(sub.get("name") or ""),
                    "friend_rate": rate,
                    "bgm_score": score,
                    "updated": str(it.get("updated_at") or ""),
                    "tags": tg[:12],
                })

        if not items:
            return {"ok": False, "msg": "「%s」没有公开的游戏收藏，或接口没返回数据" % target}

        # 2) 计算「距今天数」
        now = datetime.now(timezone.utc)
        for x in items:
            age = None
            try:
                dt = datetime.fromisoformat(x["updated"].replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                age = max(0, int((now - dt).total_seconds() // 86400))
            except Exception:
                age = None
            x["age_days"] = age

        pool = items
        scope = "全部收藏"
        if days > 0:
            pool = [x for x in pool if x["age_days"] is not None and x["age_days"] <= days]
            scope = "最近 %d 天" % days
        if keys:
            hit = []
            for x in pool:
                nm = (x["name"] + " " + x["name_jp"]).lower()
                matched_tags = [str(t) for t in (x["tags"] or [])
                                if any(k in str(t).lower() for k in keys)]
                if matched_tags or any(k in nm for k in keys):
                    x = dict(x)
                    x["matched_tags"] = matched_tags[:4]
                    hit.append(x)
            pool = hit

        # 3) 排序
        if sort == "rate":
            pool.sort(key=lambda x: (-x["friend_rate"],
                                     x["age_days"] if x["age_days"] is not None else 9999))
        else:
            pool.sort(key=lambda x: (x["age_days"] if x["age_days"] is not None else 9999,
                                     -x["friend_rate"]))
        out = pool[:lim]

        # 4) 组织成可读清单
        head = "好友 %s 共 %d 条游戏收藏；%s" % (target, len(items), scope)
        if keys:
            head += " 里带「%s」标签的有 %d 条" % (tag, len(pool))
        else:
            head += " 有 %d 条" % len(pool)
        lines = [head]
        if out:
            lines.append("按%s取前 %d 条：" % ("他的评分" if sort == "rate" else "最近更新时间", len(out)))
            for i, g in enumerate(out, 1):
                bits = []
                bits.append("他评分 %d/10" % g["friend_rate"] if g["friend_rate"] > 0 else "他没打分")
                if g.get("updated"):
                    bits.append("更新于 %s（%s天前）" % (g["updated"][:10], g["age_days"]))
                if g.get("matched_tags"):
                    bits.append("命中标签：" + "、".join(g["matched_tags"]))
                elif keys:
                    bits.append("命中标签：名称/简介匹配")
                if g.get("bgm_score"):
                    bits.append("Bangumi 均分 %s" % g["bgm_score"])
                if g.get("tags"):
                    bits.append("作品标签：" + "、".join(g["tags"][:6]))
                lines.append("%d. 《%s》%s，链接 https://bgm.tv/subject/%s"
                             % (i, g["name"], "，".join(bits), g["id"]))
        else:
            lines.append("没有符合条件的收藏。")
            # 附上最近更新条目，便于核对筛选结果
            recent = sorted(items, key=lambda x: x["age_days"] if x["age_days"] is not None else 9999)[:6]
            if recent:
                lines.append("这期间他最近更新的作品（仅供参考，不含上述标签）：")
                for g in recent:
                    lines.append("- 《%s》%s，更新于 %s，标签：%s"
                                 % (g["name"],
                                    ("他评分 %d/10" % g["friend_rate"]) if g["friend_rate"] > 0 else "未评分",
                                    (g.get("updated") or "")[:10],
                                    "、".join(g["tags"][:5]) or "无"))
        return {"ok": True, "text": "\n".join(lines), "friend": target,
                "played": len(items), "scope": scope, "sort": sort,
                "matched": len(pool), "top": out, "friends": []}

    def import_bgm_collections(self, apply=False, gids=None):
        """拉取当前登录账户的「游戏」收藏，按 bgm_id 与本地库匹配。

        apply=False 只返回预览；True 时写回玩家评分 / 评价 / 标签 / 游玩状态。
        gids 非空时只写入这些游戏（用于应用预览里被取消勾选的项）。
        """
        if offline_enabled():
            return _offline_result()
        s = load_settings()
        if not str(s.get("bgm_token") or "").strip():
            return {"ok": False, "msg": "请先在「高级设置 → Bangumi 账号」登录"}
        user = str(s.get("bgm_username") or "").strip()
        if not user:
            try:
                me = json.loads(_http_text("https://api.bgm.tv/v0/me", timeout=10))
                user = str(me.get("username") or "")
                if user:
                    s["bgm_username"] = user
                    save_settings(s)
            except Exception:
                pass
        if not user:
            return {"ok": False, "msg": "无法获取 Bangumi 用户名，请重新登录"}

        from urllib.parse import quote
        # v3.12：按账户里的 total 一页页取完（以前写死 20 页=1000 条，
        # 老用户收藏超过 1000 就会被截断）。max_pages 只是防跑飞的兜底。
        coll = {}
        fetched = 0
        total = 0
        page = 0
        partial_note = ""
        max_pages = 400          # 50×400 = 2 万条，正常账户远远到不了
        deadline = time.time() + 300   # v4.5：总时限 5 分钟，防止网络抖动累积卡死
        while page < max_pages and time.time() < deadline:
            url = ("https://api.bgm.tv/v0/users/%s/collections"
                   "?subject_type=4&limit=50&offset=%d" % (quote(user), page * 50))
            try:
                d = json.loads(_http_text(url, timeout=12))
            except Exception as e:
                code = getattr(e, "code", None)
                if not coll:
                    if code in (401, 403):
                        return {"ok": False, "msg": "登录已过期，请重新登录 Bangumi 账号"}
                    return {"ok": False, "msg": "读取账户收藏失败"
                            + ("（HTTP %s）" % code if code else "") + "：" + str(e)[:80]}
                # 已经取到一部分：按部分数据处理，并把原因带回去
                partial_note = "读取第 %d 页中断（已获取 %d 条）：%s" % (page + 1, fetched, str(e)[:60])
                break
            data = d.get("data") or []
            if not total:
                try:
                    total = int(d.get("total") or 0)
                except Exception:
                    total = 0
            for it in data:
                sid = str(it.get("subject_id") or "")
                if sid:
                    coll[sid] = it
            fetched += len(data)
            page += 1
            if len(data) < 50:
                break
            if total and fetched >= total:
                break
            try:
                pct = int(fetched * 100 / total) if total else min(90, page * 8)
                self._emit("auto_progress", min(96, pct),
                           "正在读取账户收藏 %d/%s…" % (fetched, total or "?"))
            except Exception:
                pass

        db = load_db()
        by_bgm = {}
        for g in db["games"]:
            bid = str(g.get("bgm_id") or "").strip()
            if bid and bid not in by_bgm:
                by_bgm[bid] = g

        proposals = []
        for sid, it in coll.items():
            g = by_bgm.get(sid)
            if not g:
                continue
            try:
                typ = int(it.get("type") or 0)
            except Exception:
                typ = 0
            rate = it.get("rate")
            try:
                rate = float(rate) if rate not in (None, "") else None
            except Exception:
                rate = None
            if rate is not None and rate <= 0:
                rate = None      # Bangumi 用 0 表示「未评分」，不要写成 0 分
            comment = re.sub(r"\s+", " ", str(it.get("comment") or "")).strip()[:1000]
            names = []
            for t in (it.get("tags") or []):
                nm = (str(t.get("name") or "") if isinstance(t, dict) else str(t or "")).strip()
                if nm and nm not in names:
                    names.append(nm)
            proposals.append({
                "id": g["id"], "name": g.get("name", ""), "subject_id": sid,
                "status": self._BGM_STATUS.get(typ, ""), "rate": rate,
                "comment": comment, "tags": names[:20], "skip": False,
            })
        proposals.sort(key=lambda x: (x.get("status") or "zz", x.get("name") or ""))

        base = {"ok": True, "total_collections": len(coll), "matched": len(proposals),
                "proposals": proposals, "username": user,
                "account_total": total or fetched, "fetched": fetched, "note": partial_note}
        if not apply:
            base.update({"applied": 0, "created_tags": 0})
            return base

        keep = set(gids) if isinstance(gids, (list, tuple)) and gids else None
        name2id = {t.get("name", ""): t.get("id") for t in db.get("tags", [])}
        used_ids = {t.get("id") for t in db.get("tags", [])}
        applied = created = 0
        for p in proposals:
            if keep is not None and p["id"] not in keep:
                continue
            g = next((x for x in db["games"] if x["id"] == p["id"]), None)
            if not g:
                continue
            if p.get("status"):
                g["play_status"] = p["status"]
            if p.get("rate") is not None:
                g["bgm_rate"] = p["rate"]
            if p.get("comment"):
                g["bgm_comment"] = p["comment"]
            ids = list(g.get("tags") or [])
            for nm in (p.get("tags") or []):
                tid = name2id.get(nm)
                if not tid:
                    stamp = int(time.time() * 1000)
                    tid = "t%d" % stamp
                    k = 0
                    while tid in used_ids:
                        k += 1
                        tid = "t%d_%d" % (stamp, k)
                    db["tags"].append({"id": tid, "name": nm, "color": "#8b5cf6"})
                    used_ids.add(tid)
                    name2id[nm] = tid
                    created += 1
                if tid not in ids:
                    ids.append(tid)
            g["tags"] = ids
            applied += 1
        if applied:
            save_db(db)
            try:
                self._emit("games_changed", "")
            except Exception:
                pass
        base.update({"applied": applied, "created_tags": created})
        return base

    @staticmethod
    def _merge_sync_into_fresh(staged_db):
        """v4.5：把长时间联网分析得到的资料变更，合并进磁盘上的最新库。

        sync_games 开头加载的快照会在数分钟的联网过程中变旧；期间计时结算(_settle)
        或用户编辑可能已写盘。若直接 save_db 旧快照，这些改动会被整体覆盖丢失。
        这里只把本次同步涉及游戏的「资料字段」和新增标签合并进最新库，保留其它改动。
        """
        with _DB_LOCK:
            fresh = load_db()
            fresh_by_id = {g["id"]: g for g in fresh["games"]}
            # 本次同步允许覆盖的资料字段（不碰 total_seconds / last_played 等计时字段）
            meta_fields = ("name", "name_orig", "summary", "developer", "rating",
                           "bgm_rating", "bgm_id", "bgm_url", "cover", "play_status",
                           "bgm_rate", "bgm_comment", "tags")
            for sg in staged_db["games"]:
                fg = fresh_by_id.get(sg.get("id"))
                if fg is None:
                    continue
                for k in meta_fields:
                    if k in sg:
                        fg[k] = sg[k]
            # 合并新增标签（按 id 去重）
            known = {t["id"] for t in fresh.get("tags", [])}
            for t in staged_db.get("tags", []):
                if t.get("id") not in known:
                    fresh.setdefault("tags", []).append(t)
                    known.add(t.get("id"))
            save_db(fresh)
            return fresh

    def sync_games(self, gids=None, timeout=8):
        """v3.15：同步指定游戏（单个 / 批量）的联网资料 + Bangumi 账户数据，直接写库。

        与 auto_organize「先分析再应用」两步不同，这是一步到位，专为详情弹窗和批量条上的
        「同步资料」按钮设计。进度通过 sync_progress 事件推送：('sync_progress', pct, msg)。
        gids 为空表示同步整个游戏库。
        """
        if offline_enabled():
            return _offline_result()
        db = load_db()
        gid_set = _gid_set(gids)   # v4.5：单字符串不再退化为全库
        targets = [g for g in db["games"] if (not gid_set or g["id"] in gid_set)]
        if not targets:
            return {"ok": False, "msg": "没有可同步的游戏"}
        total = len(targets)

        def prog(pct, msg, count=""):
            try:
                self._emit("sync_progress", pct, msg, count)
            except Exception:
                pass

        # ---- 阶段 1：补联网资料（封面 / 原名 / 中文名 / 评分 / 简介 / 开发商） ----
        done = 0
        meta_ok = 0
        for g in targets:
            try:
                rm = _resolve_game_meta(g.get("name", ""), g.get("name_orig", "") or "",
                                        g.get("exe", ""), timeout=timeout,
                                        name_orig_manual=bool(g.get("name_orig_manual")))
                # v4.6.5：用户手改过的原名不覆盖——否则同步成功后又被打回错误值
                if rm.get("name_orig") and not g.get("name_orig_manual"):
                    g["name_orig"] = rm["name_orig"]
                if rm.get("summary"):
                    sm = rm["summary"]
                    g["summary"] = sm
                if rm.get("developer"):
                    g["developer"] = _normalize_developer(rm["developer"])
                if rm.get("name_cn"):
                    g["name"] = rm["name_cn"]
                if rm.get("rating") is not None:
                    g["bgm_rating"] = rm["rating"]
                    g["bgm_id"] = rm.get("bgm_id") or g.get("bgm_id", "")
                    g["bgm_url"] = rm.get("bgm_url") or g.get("bgm_url", "")
                if rm.get("cover"):
                    # v3.18：同步时封面也刷新（旧版只在无封面时下载，导致错配封面永远修不回来）
                    try:
                        rel = _save_cover_bytes(_http_bytes(rm["cover"], timeout=12),
                                                g["id"], rm["cover"])
                        if rel:
                            g["cover"] = rel
                    except Exception:
                        pass
                if (rm.get("name_orig") or rm.get("rating") is not None
                        or rm.get("summary") or rm.get("cover")):
                    meta_ok += 1
            except Exception:
                pass
            done += 1
            prog(int(done * 70 / total), "", "%d/%d" % (done, total))

        # ---- 阶段 2：Bangumi 账户数据（评分 / 评价 / 标签 / 游玩状态） ----
        account_ok = 0
        account_msg = ""
        s = load_settings()
        if not str(s.get("bgm_token") or "").strip():
            account_msg = "未登录 Bangumi，已跳过账户数据"
        else:
            user = str(s.get("bgm_username") or "").strip()
            if not user:
                try:
                    me = json.loads(_http_text("https://api.bgm.tv/v0/me", timeout=10))
                    user = str(me.get("username") or "")
                    if user:
                        s["bgm_username"] = user
                        save_settings(s)
                except Exception:
                    pass
            if not user:
                account_msg = "无法获取 Bangumi 用户名，已跳过账户数据"
            else:
                from urllib.parse import quote as _quote
                coll = {}
                page = 0
                # v4.5：总时限 3 分钟，避免网络抖动时每页超时累积成几十分钟的卡死
                deadline = time.time() + 180
                paged_out = False
                try:
                    while page < 400 and time.time() < deadline:
                        url = ("https://api.bgm.tv/v0/users/%s/collections"
                               "?subject_type=4&limit=50&offset=%d" % (_quote(user), page * 50))
                        d = json.loads(_http_text(url, timeout=12))
                        data = d.get("data") or []
                        for it in data:
                            sid = str(it.get("subject_id") or "")
                            if sid:
                                coll[sid] = it
                        page += 1
                        fetched = page * 50
                        if len(data) < 50:
                            break
                        try:
                            total_c = int(d.get("total") or 0)
                        except Exception:
                            total_c = 0
                        if total_c and fetched >= total_c:
                            break
                    if page >= 400 or time.time() >= deadline:
                        paged_out = True
                except Exception as e:
                    account_msg = "读取账户收藏失败：" + str(e)[:60]
                if paged_out and coll:
                    account_msg = "账户收藏较多，已读取前 %d 条并应用" % len(coll)
                # 按 bgm_id 匹配本次同步目标（用补资料阶段更新后的 bgm_id）
                by_bgm = {}
                for g in targets:
                    bid = str(g.get("bgm_id") or "").strip()
                    if bid:
                        by_bgm[bid] = g
                name2id = {t.get("name", ""): t.get("id") for t in db.get("tags", [])}
                used_ids = {t.get("id") for t in db.get("tags", [])}
                for sid, it in coll.items():
                    g = by_bgm.get(sid)
                    if not g:
                        continue
                    try:
                        typ = int(it.get("type") or 0)
                    except Exception:
                        typ = 0
                    st = self._BGM_STATUS.get(typ, "")
                    if st:
                        g["play_status"] = st
                    rate = it.get("rate")
                    try:
                        rate = float(rate) if rate not in (None, "") else None
                    except Exception:
                        rate = None
                    if rate is not None and rate <= 0:
                        rate = None
                    if rate is not None:
                        g["bgm_rate"] = rate
                    comment = re.sub(r"\s+", " ", str(it.get("comment") or "")).strip()[:1000]
                    if comment:
                        g["bgm_comment"] = comment
                    ids = list(g.get("tags") or [])
                    for t in (it.get("tags") or []):
                        nm = (str(t.get("name") or "") if isinstance(t, dict)
                              else str(t or "")).strip()
                        if not nm:
                            continue
                        tid = name2id.get(nm)
                        if not tid:
                            stamp = int(time.time() * 1000)
                            tid = "t%d" % stamp
                            k = 0
                            while tid in used_ids:
                                k += 1
                                tid = "t%d_%d" % (stamp, k)
                            db["tags"].append({"id": tid, "name": nm, "color": "#8b5cf6"})
                            used_ids.add(tid)
                            name2id[nm] = tid
                        if tid not in ids:
                            ids.append(tid)
                    g["tags"] = ids
                    account_ok += 1
                if not account_msg:
                    account_msg = "已同步 %d 款账户数据" % account_ok
            prog(95, account_msg or "账户数据已同步")

        # v4.5：合并进最新库再保存，避免数分钟联网期间其它写库（计时结算等）被旧快照覆盖
        try:
            db = self._merge_sync_into_fresh(db)
        except Exception:
            save_db(db)  # 合并失败时退回原行为，至少保证本次同步结果落盘
        try:
            self._emit("games_changed", "")
        except Exception:
            pass
        prog(100, "同步完成")
        return {"ok": True, "total": total, "meta_updated": meta_ok,
                "account_updated": account_ok, "account_msg": account_msg}


    # ---- v2.0 运行模式：离线 / 大屏 / 全屏 / 退出 ----
    def set_offline_mode(self, enabled):
        """切换离线模式：开启后所有联网功能立即被网络层闸门拒绝。"""
        s = load_settings()
        s["offline_mode"] = bool(enabled)
        save_settings(s)
        return {"ok": True, "offline_mode": bool(enabled)}

    def get_offline_mode(self):
        return {"ok": True, "offline_mode": offline_enabled()}

    def set_bigscreen(self, enabled):
        """v2.0.8：不再持久化大屏偏好，避免每次启动自动进入大屏。
        大屏模式改为「当次有效」——退出程序后下次启动总是普通界面。"""
        return {"ok": True, "bigscreen": bool(enabled)}

    def toggle_fullscreen(self):
        """切换 WebView 窗口全屏状态（pywebview 6.x）。"""
        try:
            import webview
            for w in webview.windows:
                w.toggle_fullscreen()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    exit_callback = None   # main.py 注入托盘 quit_app，避免打包后 import main 失效

    def exit_app(self):
        """从前端退出程序：优先用 main.py 注入的完整清理流程。"""
        cb = getattr(self, "exit_callback", None)
        if callable(cb):
            try:
                cb()
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "msg": str(e)}
        # 兜底：直接销毁窗口（打包后 webview 会自动结束消息循环）
        try:
            import webview
            for w in webview.windows:
                w.destroy()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    def set_grid_cols(self, cols):
        """v1.5：游戏库每行卡片数，限制 5–8。"""
        try:
            cols = int(cols)
        except Exception:
            cols = 6
        cols = max(5, min(8, cols))
        s = load_settings()
        s["grid_cols"] = cols
        save_settings(s)
        return {"ok": True, "grid_cols": cols}

    def set_display_settings(self, mode="vertical", shape="portrait"):
        """v2.5：保存界面显示选项（翻页模式 + 封面比例）。"""
        mode = mode if mode in ("vertical", "horizontal", "paged") else "vertical"
        shape = shape if shape in ("portrait", "landscape", "square") else "portrait"
        s = load_settings()
        s["display_mode"] = mode
        s["cover_shape"] = shape
        save_settings(s)
        return {"ok": True, "display_mode": mode, "cover_shape": shape}

    def detect_le(self, path=""):
        """检测 Locale Emulator：返回 LEProc 路径 + LEConfig.xml 里的配置列表。
        检测到后写入设置，之后启动日语游戏即可直接用 -runas 拉起。"""
        p = (path or "").strip()
        src = "手动指定" if p else ""
        if p and not os.path.isfile(p):
            return {"ok": False, "msg": "指定的文件不存在", "path": "", "profiles": [], "guid": ""}
        if not p:
            p, src = find_le()
        if not p:
            return {"ok": False, "msg": "未检测到 Locale Emulator，可点「手动指定」选择 LEProc.exe",
                    "path": "", "profiles": [], "guid": "", "config": ""}
        profiles = parse_le_profiles(le_config_path(p))
        s = load_settings()
        guid = s.get("le_guid", "")
        if guid and not any(x["guid"] == guid for x in profiles):
            guid = ""
        if not guid:
            # 优先非管理员的日文配置，其次任意非管理员配置，最后第一个
            jp = [x for x in profiles if not x["admin"] and "japan" in x["name"].lower()]
            cand = jp or [x for x in profiles if not x["admin"]] or profiles
            guid = cand[0]["guid"] if cand else ""
        if s.get("le_path") != p or s.get("le_guid") != guid:
            s["le_path"] = p
            s["le_guid"] = guid
            save_settings(s)
        return {"ok": True, "path": p, "source": src, "profiles": profiles,
                "guid": guid, "config": le_config_path(p)}

    def set_le_path(self, path):
        return self.detect_le(path)

    def set_le_profile(self, guid):
        s = load_settings()
        s["le_guid"] = (guid or "").strip()
        save_settings(s)
        return {"ok": True}

    def set_unelevated_game(self, enabled):
        s = load_settings(); s["unelevated_game"] = bool(enabled); save_settings(s)
        return {"ok": True}

    def pick_le_file(self):
        r = self.browse_file("le")
        return r[0] if r else ""

    def open_data_dir(self):
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", str(DATA)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(DATA)])
            else:
                subprocess.Popen(["xdg-open", str(DATA)])
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    def get_data_dir(self):
        return str(DATA)

    def reset_all_data(self):
        """恢复初始设置：清除本程序保存的全部用户数据。
        包括游戏库、时长历史、全局设置、主题/皮肤、封面、评价汇总、
        诊断日志、备份文件，并关闭开机自启。保留 SynthKeep_Data 空目录结构。
        """
        # 1) 先停掉所有正在计时的会话，避免结算线程把时长回写到刚清空的库
        with _sessions_lock:
            _sessions.clear()

        # 2) 关闭开机自启（注册表在 SynthKeep_Data 之外，单独处理）
        try:
            if os.name == "nt":
                import winreg
                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run",
                    0, winreg.KEY_SET_VALUE)
                for _name in ("SynthKeep", "SynthLib", "GameAdm"):   # 含更名前的旧项
                    try:
                        winreg.DeleteValue(key, _name)
                    except FileNotFoundError:
                        pass
                winreg.CloseKey(key)
        except Exception:
            pass

        # 3) 删除数据目录里的所有内容（含隐藏文件），稍后重建空目录
        removed = 0
        try:
            if DATA.exists():
                for item in list(DATA.iterdir()):
                    try:
                        if item.is_dir() and not item.is_symlink():
                            shutil.rmtree(item)
                        else:
                            item.unlink()
                        removed += 1
                    except Exception:
                        pass
        except Exception:
            pass

        # 4) 重建空目录结构
        for d in (DATA, COVERS, GROUP_COVERS, SKINS, MUSIC):
            try:
                d.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
        return {"ok": True, "removed": removed, "path": str(DATA)}

    def pick_game_file(self, initial_dir=""):
        r = self.browse_file("file", initial_dir=initial_dir)
        return r[0] if r else ""

    def pick_cover_file(self):
        r = self.browse_file("image")
        return r[0] if r else ""

    def pick_bg_file(self):
        r = self.browse_file("image")
        return r[0] if r else ""

    def pick_save_dir(self):
        r = self.browse_file("dir")
        return r[0] if r else ""

    def image_data_url(self, path):
        """把本地图片转成 data URL。
        前端页面跑在 http://127.0.0.1 源下，直接写 file:/// 引用本地文件会被
        WebView2 拦掉（封面预览一片空白），所以选图后由后端读字节回传。"""
        try:
            if not path or not os.path.isfile(path):
                return ""
            p = Path(path)
            if p.stat().st_size > 16 * 1024 * 1024:   # 超过 16MB 不做预览，避免卡界面
                return ""
            mime = {
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
            }.get(p.suffix.lower(), "image/png")
            import base64
            return "data:%s;base64,%s" % (mime, base64.b64encode(p.read_bytes()).decode("ascii"))
        except Exception:
            return ""

    # ==================== v1.3 新增 API ====================
    # ---- 标签管理 ----
    def add_tag(self, name, color=""):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "msg": "标签名不能为空"}
        db = load_db()
        if any(t["name"] == name for t in db["tags"]):
            return {"ok": False, "msg": "标签已存在"}
        tid = _new_id("t")
        tag = {"id": tid, "name": name, "color": color or "#8b5cf6"}
        db["tags"].append(tag)
        save_db(db)
        return {"ok": True, "tag": tag}

    def rename_tag(self, tid, name):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "msg": "标签名不能为空"}
        db = load_db()
        for t in db["tags"]:
            if t["id"] == tid:
                if any(x["name"] == name and x["id"] != tid for x in db["tags"]):
                    return {"ok": False, "msg": "标签已存在"}
                t["name"] = name
                save_db(db)
                return {"ok": True}
        return {"ok": False, "msg": "未找到标签"}

    def delete_tag(self, tid):
        """删除标签，同时从所有游戏上移除该标签。"""
        db = load_db()
        if not any(t["id"] == tid for t in db["tags"]):
            return {"ok": False, "msg": "未找到标签"}
        db["tags"] = [t for t in db["tags"] if t["id"] != tid]
        for g in db["games"]:
            g["tags"] = [x for x in g.get("tags", []) if x != tid]
        # v3.0：连带删除对应的三级标签分组
        removed = [g["id"] for g in db["groups"] if g.get("is_tag") and g.get("tag_id") == tid]
        if removed:
            db["groups"] = [g for g in db["groups"] if g["id"] not in removed]
        save_db(db)
        return {"ok": True}

    def list_tags(self):
        """返回全部标签，每个带使用它的游戏数量。"""
        db = load_db()
        return [dict(t, count=sum(1 for g in db["games"] if t["id"] in g.get("tags", [])))
                for t in db["tags"]]

    def set_game_tags(self, gid, tags_csv):
        """设置某游戏的标签。tags_csv 为逗号分隔的标签 id 字符串（pywebview 传字符串）。"""
        tags = [x.strip() for x in (tags_csv or "").split(",") if x.strip()]
        db = load_db()
        valid = {t["id"] for t in db["tags"]}
        for g in db["games"]:
            if g["id"] == gid:
                g["tags"] = [t for t in tags if t in valid]
                save_db(db)
                return {"ok": True, "tags": g["tags"]}
        return {"ok": False, "msg": "未找到游戏"}

    # ---- 评分 / 评论 ----
    def set_rating(self, gid, rating):
        """评分 0-10，保留一位小数。传 -1 表示清除评分。"""
        try:
            val = float(rating)
        except Exception:
            return {"ok": False, "msg": "评分必须是数字"}
        if val == -1:
            val = None
        elif val < 0 or val > 10:
            return {"ok": False, "msg": "评分需在 0-10 之间"}
        else:
            import math
            val = math.floor(val * 10 + 0.5) / 10.0  # 四舍五入保留一位（避免银行家舍入）
        db = load_db()
        for g in db["games"]:
            if g["id"] == gid:
                g["rating"] = val
                save_db(db)
                return {"ok": True, "rating": val}
        return {"ok": False, "msg": "未找到游戏"}

    def set_comment(self, gid, comment):
        db = load_db()
        for g in db["games"]:
            if g["id"] == gid:
                g["comment"] = comment or ""
                save_db(db)
                return {"ok": True}
        return {"ok": False, "msg": "未找到游戏"}

    def export_reviews(self):
        """导出所有评分/评论为 txt 到 SynthKeep_Data，返回路径。"""
        db = load_db()
        tag_map = {t["id"]: t["name"] for t in db["tags"]}
        lines = ["SynthKeep 游戏评价汇总", "=" * 40,
                 f"导出时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
                 f"游戏总数：{len(db['games'])}", ""]
        rated = [_safe_num(g.get("rating"), None, float) for g in db["games"]
                 if g.get("rating") is not None]
        rated = [r for r in rated if r is not None]
        if rated:
            avg = sum(rated) / len(rated)
            lines.append(f"平均评分：{avg:.2f} / 10（已评分 {len(rated)} 款）")
        else:
            lines.append("平均评分：暂无评分")
        lines.append("=" * 40)
        lines.append("")
        for i, g in enumerate(db["games"], 1):
            rating = _safe_num(g.get("rating"), None, float)
            rating_txt = f"{rating:.1f} / 10" if rating is not None else "未评分"
            tags = "、".join(tag_map.get(t, t) for t in g.get("tags", [])) or "无"
            lines.append(f"[{i}] {g['name']}")
            lines.append(f"    评分：{rating_txt}")
            lines.append(f"    标签：{tags}")
            lines.append(f"    总时长：{fmt_duration(g.get('total_seconds', 0))}")
            comment = (g.get("comment") or "").strip() or "（无评论）"
            lines.append(f"    评论：{comment.replace(chr(10), chr(10) + '          ')}")
            lines.append("")
        path = DATA / "评价汇总.txt"
        path.write_text("\n".join(lines), encoding="utf-8")
        return {"ok": True, "path": str(path)}

    # ==================== v1.7.2 PotatoVN 数据导入（直接读 zip） ====================
    def pick_potatovn_archive(self):
        """选择 PotatoVN 导出的 .zip 压缩包（无需解压）。"""
        import webview
        try:
            result = webview.windows[0].create_file_dialog(
                webview.OPEN_DIALOG, allow_multiple=False,
                file_types=("PotatoVN 数据包 (*.zip)", "所有文件 (*.*)"))
        except Exception as e:
            return {"ok": False, "msg": "打开文件对话框失败：%s" % e}
        if not result:
            return ""
        return (result[0] if isinstance(result, (tuple, list)) else result) or ""

    def import_potatovn(self, path):
        """从 PotatoVN 导出的 .zip 压缩包导入统计数据（无需解压；也兼容已解压的文件夹）。

        导入：名称、总时长、逐日时长明细、评分、评论、封面、游玩状态分组。
        exe 路径：本机存在则自动关联（可直接启动），不存在则跳过该路径、仅保留统计。
        同名游戏按名称跳过；导入前自动备份 library.json / history.json。
        """
        path = (path or "").strip()
        if not path:
            return {"ok": False, "msg": "未选择 PotatoVN 数据包"}
        is_zip = os.path.isfile(path) and path.lower().endswith(".zip")
        folder = path if os.path.isdir(path) else ""
        if not is_zip and not folder:
            return {"ok": False, "msg": "请选择 PotatoVN 导出的 .zip 压缩包（或已解压的 .pvnExport 文件夹）"}

        zf, zprefix, cover_index = None, "", {}
        if is_zip:
            import zipfile
            try:
                zf = zipfile.ZipFile(path)
            except Exception as e:
                return {"ok": False, "msg": "不是有效的 zip 压缩包：%s" % e}
            znames = zf.namelist()
            gj = next((n for n in znames if n.replace("\\", "/").split("/")[-1] == "data.galgames.json"), "")
            if not gj:
                zf.close()
                return {"ok": False, "msg": "压缩包里没有 data.galgames.json，请选择 PotatoVN 导出的 .pvnExport.zip"}
            zprefix = gj.replace("\\", "/").rsplit("/", 1)[0]
            zprefix = zprefix + "/" if zprefix else ""
            # 压缩包内可能平铺，也可能套一层 .pvnExport 文件夹；按文件名建索引兼容两种
            cover_index = {n.replace("\\", "/").split("/")[-1].lower(): n
                           for n in znames if "/Images/" in n.replace("\\", "/")
                           or n.replace("\\", "/").startswith("Images/")}

            def read_pv_json(rel, default):
                target = zprefix + rel
                if target not in znames:
                    target = next((n for n in znames if n.replace("\\", "/").split("/")[-1] == rel), "")
                    if not target:
                        return default
                try:
                    return json.loads(zf.read(target).decode("utf-8-sig"))
                except Exception:
                    return default
        else:
            def read_pv_json(rel, default):
                return _load_json(Path(folder) / rel, default)

        raw = read_pv_json("data.galgames.json", [])
        if not isinstance(raw, list):
            if zf:
                zf.close()
            return {"ok": False, "msg": "data.galgames.json 格式不正确"}

        # 游玩状态：categoryGroups 中 Type==1 的分组，分类名即状态（玩过/在玩/搁置…）
        status_map = {}
        cg_data = read_pv_json("data.categoryGroups.json", []) or []
        if cg_data:
            for grp in cg_data:
                if not isinstance(grp, dict) or grp.get("Type") != 1:
                    continue
                for cat in (grp.get("Categories") or []):
                    if not isinstance(cat, dict):
                        continue
                    cat_name = (cat.get("Name") or "").strip()
                    if not cat_name:
                        continue
                    for uid in (cat.get("GalgamesX") or cat.get("GalgameIds") or []):
                        # v4.5：统一转字符串，避免 dict/int 类型的 uid 作为 key 不匹配或报错
                        status_map[str(_pv_val(uid) or uid)] = cat_name

        # 导入前备份（带时间戳，保留历史备份）
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backups = []
        for f in (DB_FILE, HISTORY_FILE):
            try:
                if f.exists():
                    dst = f.with_name("%s.backup-pvn-%s%s" % (f.stem, stamp, f.suffix))
                    shutil.copy2(f, dst)
                    backups.append(dst.name)
            except Exception:
                pass

        db = load_db()
        hist = load_history()
        existing = {(g.get("name") or "").strip() for g in db["games"]}
        used_ids = {g["id"] for g in db["games"]}
        group_ids = {(g.get("name") or "").strip(): g["id"] for g in db["groups"]}

        def group_for(status):
            """按游玩状态取/建分组。没有状态记录的归入「未设置」，与 PotatoVN 语义一致，
            避免这批游戏只存在于「全部游戏」而在分组面板里看不到。"""
            status = (status or "").strip() or "未设置"
            # v2.10：没有分组状态的游戏直接留在「全部游戏」，不再建「未分组」文件夹
            if status in ("未设置", "未分组"):
                return ""
            if status in group_ids:
                return group_ids[status]
            base = "gp%d" % int(time.time() * 1000)
            gid = base
            n = 1
            while gid in {x["id"] for x in db["groups"]}:
                n += 1
                gid = base + str(n)
            db["groups"].append({"id": gid, "name": status})
            group_ids[status] = gid
            return gid

        base_ms = int(time.time() * 1000)
        seq = 0
        imported = skipped = covers = 0
        linked = path_missing = 0
        total_sec = 0
        detail_days = 0
        status_counts = {}

        for item in raw:
            if not isinstance(item, dict):
                continue
            # v1.7 修复：PotatoVN 的时长单位是「分钟」，TotalPlayTime 是 PlayedTime 每日明细的累加。
            # 旧版直接把分钟当秒存，导致时长缩小 60 倍。现在以每日明细为准 ×60 换算成秒。
            pt = item.get("PlayedTime")
            day_secs = {}
            if isinstance(pt, dict):
                for d, minutes in pt.items():
                    nd = _pv_date_key(d)
                    if not nd:
                        continue
                    try:
                        m = float(minutes or 0)
                    except Exception:
                        continue
                    day_secs[nd] = day_secs.get(nd, 0) + int(round(m * 60))
            try:
                total_minutes = float(item.get("TotalPlayTime") or 0)
            except Exception:
                total_minutes = 0
            play = sum(day_secs.values()) if day_secs else int(round(total_minutes * 60))
            # v1.4：不再按时长过滤，全部游戏都导入（无时长则为 0）

            name = (_pv_val(item.get("ChineseName")) or _pv_val(item.get("CnName"))
                    or _pv_val(item.get("Name")) or _pv_val(item.get("OriginalName")) or "")
            name = _clean_pvn_name(name)
            if not name:
                continue
            # v1.9.4：保留日文原名。中文译名在 VNDB/Bangumi 常常搜不到，
            # 原名才是联网查资料的可靠钥匙。
            orig_name = _clean_pvn_name(_pv_val(item.get("OriginalName")) or "")
            # exe 路径：本机存在则关联（可直接启动）
            exe_path = (_pv_val(item.get("ExePath")) or "").strip()
            linked_exe = ""
            if exe_path:
                if os.path.isfile(exe_path):
                    linked_exe = exe_path
                    linked += 1
                else:
                    path_missing += 1

            if name in existing:
                # 已导入过：不重复添加，但把缺失的原名 / 本机可用的程序路径补上
                for g in db["games"]:
                    if g.get("name") == name:
                        if orig_name and not g.get("name_orig"):
                            g["name_orig"] = orig_name
                        if linked_exe and not g.get("exe"):
                            g["exe"] = linked_exe
                        break
                skipped += 1
                continue

            seq += 1
            gid = "g%d%03d" % (base_ms, seq)
            while gid in used_ids:
                seq += 1
                gid = "g%d%03d" % (base_ms, seq)
            used_ids.add(gid)

            # 封面：复制到 covers/{gid}.ext
            cover_rel = ""
            img = _pv_val(item.get("ImagePath"))
            if img:
                fn = str(img).replace("\\", "/").split("/")[-1]
                ext = Path(fn).suffix.lower() or ".png"
                try:
                    if zf:
                        zn = cover_index.get(fn.lower())
                        if zn:
                            with zf.open(zn) as fsrc, open(COVERS / (gid + ext), "wb") as fdst:
                                shutil.copyfileobj(fsrc, fdst)
                            cover_rel = "covers/%s%s" % (gid, ext)
                            covers += 1
                    else:
                        src = os.path.join(folder, "Images", fn)
                        if os.path.isfile(src):
                            shutil.copy2(src, COVERS / (gid + ext))
                            cover_rel = "covers/%s%s" % (gid, ext)
                            covers += 1
                except Exception:
                    cover_rel = ""

            # 评分：0 或无法解析视为未评分（None）
            rating = _pv_val(item.get("Rating"))
            try:
                rating = round(float(rating), 1) if rating is not None else None
                if rating is not None and rating <= 0:
                    rating = None
            except Exception:
                rating = None

            uid = str(_pv_val(item.get("Uuid")) or item.get("Uuid") or "")
            status = (status_map.get(uid) or "").strip() or "未设置"
            status_counts[status] = status_counts.get(status, 0) + 1

            # exe 路径：本机存在则关联（可直接启动），不存在则跳过该路径只留统计
            db["games"].append({
                "id": gid,
                "name": name,
                "name_orig": orig_name,
                "exe": linked_exe,
                "args": str(_pv_val(item.get("ExeArguments")) or item.get("ExeArguments") or ""),
                "cover": cover_rel,
                "group_id": group_for(status),
                "size_bytes": 0,
                "total_seconds": play,
                "last_played": _pv_iso_ts(item.get("LastPlayTime")),
                "added_at": _pv_iso_ts(item.get("AddTime")) or int(time.time()),
                "run_as_admin": bool(item.get("RunAsAdmin")),
                "run_japanese": bool(item.get("RunInLocaleEmulator")),
                "save_path": "",
                "tags": [],
                "rating": rating,
                # v4.5：外部字段统一转字符串再 strip，非字符串（数字/dict）不再中断整次导入
                "comment": str(_pv_val(item.get("Comment")) or item.get("Comment") or "").strip(),
            })
            existing.add(name)
            total_sec += play
            imported += 1

            # 逐日时长明细（v1.7：用上面已换算好的 day_secs，单位秒）
            if day_secs:
                hist[gid] = day_secs
                detail_days += len(day_secs)

        save_db(db)
        save_history(hist)
        if zf:
            zf.close()

        return {"ok": True, "imported": imported, "skipped": skipped,
                "covers": covers, "total_seconds": total_sec,
                "hours": round(total_sec / 3600.0, 1),
                "detail_days": detail_days, "groups": status_counts,
                "linked": linked, "path_missing": path_missing,
                "backups": backups, "path": str(DATA)}

    # ==================== v1.5 数据包导出 / 导入 ====================
    def export_data_package(self):
        """把游戏数据打包成 zip（library/history/theme/settings + covers + skins），
        方便备份或换机后二次导入。"""
        import webview
        import zipfile
        default_name = "SynthKeep备份_%s.zip" % time.strftime("%Y%m%d-%H%M")
        try:
            result = webview.windows[0].create_file_dialog(
                webview.SAVE_DIALOG, save_filename=default_name,
                file_types=("ZIP 压缩包 (*.zip)", "所有文件 (*.*)"))
        except Exception as e:
            return {"ok": False, "msg": "打开保存对话框失败：%s" % e}
        if not result:
            return {"ok": False, "cancelled": True, "msg": "已取消"}
        path = result if isinstance(result, str) else (result[0] if result else "")
        if not path:
            return {"ok": False, "cancelled": True, "msg": "已取消"}
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
                for f in (DB_FILE, HISTORY_FILE, THEME_FILE, SETTINGS_FILE, MUSIC_FILE):
                    if not f.exists():
                        continue
                    if f == SETTINGS_FILE:
                        # v4.5：备份包绝不携带明文登录凭据（token/refresh_token）
                        s = _load_json(SETTINGS_FILE, {})
                        clean = {k: v for k, v in s.items()
                                 if k not in ("bgm_token", "bgm_refresh_token",
                                              "bgm_token_expiry", "bgm_user_id", "bgm_username")}
                        z.writestr(f.name, json.dumps(clean, ensure_ascii=False, indent=2))
                    else:
                        z.write(f, f.name)
                for folder in (COVERS, GROUP_COVERS, SKINS, MUSIC):
                    if folder.exists():
                        for p in folder.rglob("*"):
                            if p.is_file():
                                z.write(p, str(p.relative_to(DATA)).replace("\\", "/"))
                z.writestr("manifest.json", json.dumps({
                    "app": "SynthKeep",
                    "version": "5.1",
                    "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "games": len(load_db()["games"]),
                }, ensure_ascii=False, indent=2))
            return {"ok": True, "path": path, "size": os.path.getsize(path)}
        except Exception as e:
            return {"ok": False, "msg": "写入压缩包失败：%s" % e}

    def import_data_package(self):
        """导入本程序导出的 zip 数据包：覆盖现有数据（导入前自动备份）。"""
        import webview
        import zipfile
        try:
            result = webview.windows[0].create_file_dialog(
                webview.OPEN_DIALOG, allow_multiple=False,
                file_types=("SynthKeep 数据包 (*.zip)", "所有文件 (*.*)"))
        except Exception as e:
            return {"ok": False, "msg": "打开文件对话框失败：%s" % e}
        if not result:
            return {"ok": False, "cancelled": True, "msg": "已取消"}
        path = result[0] if isinstance(result, (tuple, list)) else result
        if not path or not os.path.isfile(path):
            return {"ok": False, "msg": "文件不存在"}
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
                # v4.5：解压炸弹防护——累计解压后大小，超过 500MB 直接拒绝
                total_uncompressed = sum((i.file_size or 0) for i in z.infolist())
        except Exception as e:
            return {"ok": False, "msg": "不是有效的 zip 文件：%s" % e}
        if "library.json" not in {n.replace("\\", "/") for n in names}:
            return {"ok": False, "msg": "压缩包里没有 library.json，不是 SynthKeep 数据包"}
        if total_uncompressed > 500 * 1024 * 1024:
            return {"ok": False, "msg": "数据包解压后超过 500 MB，已拒绝（可能损坏或异常）"}

        # 覆盖前备份现有数据
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for f in (DB_FILE, HISTORY_FILE, THEME_FILE, SETTINGS_FILE, MUSIC_FILE):
            try:
                if f.exists():
                    shutil.copy2(f, f.with_name("%s.backup-import-%s%s" % (f.stem, stamp, f.suffix)))
            except Exception:
                pass

        # 停掉计时会话，避免结算回写到被覆盖的库
        with _sessions_lock:
            _sessions.clear()

        data_root = DATA.resolve()
        try:
            with zipfile.ZipFile(path) as z:
                for item in z.infolist():
                    name = item.filename.replace("\\", "/")
                    if not name or name.endswith("/"):
                        continue
                    parts = [p for p in name.split("/") if p not in ("", ".")]
                    if not parts or ".." in parts or ":" in parts[0]:
                        continue        # 防路径穿越
                    target = (DATA / "/".join(parts)).resolve()
                    try:
                        target.relative_to(data_root)
                    except ValueError:
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(item) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
        except Exception as e:
            return {"ok": False, "msg": "解压失败：%s" % e}

        db = load_db()
        return {"ok": True, "games": len(db["games"]), "path": path}

    # ==================== v1.7.3 资料库查询（供扫描补全 / 后续 wiki 使用） ====================
    def query_vndb(self, keyword, limit=3):
        try:
            return {"ok": True, "results": _query_vndb(str(keyword or ""), limit)}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    def query_bangumi(self, keyword, limit=3):
        if offline_enabled():
            return _offline_result()
        try:
            return {"ok": True, "results": _query_bangumi(str(keyword or ""), limit)}
        except Exception as e:
            return {"ok": False, "msg": ("Bangumi 连接失败（国内需开启代理/VPN）：%s" % e)}

    def check_meta_sources(self, timeout=8):
        """探测各资料库是否可连，供设置页或后续 wiki 显示状态。"""
        if offline_enabled():
            r = _offline_result(); r["sources"] = {}; return r
        probe = {"VNDB": "CLANNAD", "Bangumi": "CLANNAD"}
        out = {}
        for name, fn in _DB_FUNCS.items():
            try:
                res = fn(probe.get(name, "CLANNAD"), limit=1, timeout=timeout)
                out[name] = {"ok": True, "hits": len(res)}
            except Exception as e:
                out[name] = {"ok": False, "msg": str(e)[:120]}
        return {"ok": True, "sources": out, "proxy": _system_proxy()}

    # ---- 网络代理（自动探测 / 手动覆盖） ----
    def get_network_status(self, probe=False):
        if offline_enabled():
            r = _offline_result()
            r.update({"source": "offline", "proxy": "", "manual": "",
                      "system_proxy": "", "auto_proxy": "", "sources": {}})
            return r
        s = load_settings()
        manual = (s.get("proxy") or "").strip()
        sys_px = _system_proxy()
        auto = _PROXY_SCAN.get("value") or ""
        if manual:
            src, cur = "manual", (manual if "://" in manual else "http://" + manual)
        elif sys_px:
            src, cur = "system", "http://" + sys_px
        elif auto:
            src, cur = "auto", auto
        else:
            src, cur = "direct", ""
        out = {"ok": True, "source": src, "proxy": cur, "manual": manual,
               "system_proxy": sys_px, "auto_proxy": auto}
        if probe:
            try:
                out["sources"] = self.check_meta_sources(timeout=8).get("sources", {})
            except Exception:
                out["sources"] = {}
        return out

    def detect_proxy_now(self):
        """强制重新扫描本机代理端口（忽略缓存）。"""
        if offline_enabled():
            return _offline_result()
        found = _find_working_proxy(force=True)
        return {"ok": True, "found": found,
                "status": self.get_network_status(probe=False)}

    def set_manual_proxy(self, addr):
        """手动指定代理（留空恢复自动）。支持 127.0.0.1:7890 或 http://127.0.0.1:7890。"""
        addr = (addr or "").strip()
        if addr and "://" in addr and not addr.lower().startswith(("http://", "https://")):
            return {"ok": False, "msg": "只支持 HTTP / HTTPS 代理，请去掉其他协议前缀"}
        s = load_settings()
        s["proxy"] = addr
        save_settings(s)
        _PROXY_SCAN["ts"] = 0.0
        return {"ok": True, "status": self.get_network_status(probe=False)}

    def lookup_game_meta(self, names, sources=None, timeout=6):
        """批量查资料：默认 VNDB + Bangumi。
        单个源失败不影响其他源，整体并发执行，避免扫描卡死。"""
        if offline_enabled():
            return _offline_result()
        if isinstance(names, str):
            names = [names]
        names = [str(n).strip() for n in (names or []) if str(n or "").strip()][:6]
        srcs = [s for s in (sources or ["VNDB", "Bangumi"]) if s in _DB_FUNCS]
        if not names or not srcs:
            return {"ok": False, "msg": "没有可查询的游戏名或数据源"}
        out = {}
        dead, lock = set(), threading.Lock()
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=3) as ex:
                futures = [(n, ex.submit(_lookup_one_meta, n, srcs, timeout, dead, lock))
                           for n in names]
                for n, fut in futures:
                    try:
                        out[n] = fut.result(timeout=timeout + 3)
                    except Exception as e:
                        out[n] = {"title": n, "sources": {}, "errors": {"all": str(e)[:120]}}
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True, "results": out, "unavailable": sorted(dead),
                "proxy": _system_proxy()}

    # ==================== v1.7 一键导入游戏 ====================
    def scan_platform_games(self):
        """扫描本机主流游戏平台，返回候选 exe 列表（不入库）。
        平台：Steam / WeGame / Epic Games / Ubisoft Connect / EA Games。
        v1.7.1：注册表定位安装目录、跨盘读取 Steam 游戏库、实时回报进度。
        """
        found = []       # {name, exe, platform}
        seen = set()

        def emit(pct, msg):
            self._emit("scan_progress", pct, msg)

        def add(exe, name, platform, key_suffix="", **extra):
            try:
                p = Path(exe)
                if not p.is_file() or p.suffix.lower() != ".exe":
                    return
                # v5.0：Steam 的软件/工具安装目录（壁纸引擎、OBS 等）一律不收
                low_exe = str(p).replace("/", "\\").lower()
                if any(low_exe.startswith(d) for d in _steam_non_game_install_dirs()):
                    return
                key = (str(p) + key_suffix).lower()
                if key in seen:
                    return
                seen.add(key)
                item = {"name": name or p.stem, "exe": str(p), "platform": platform}
                item.update(extra)
                found.append(item)
            except Exception:
                pass

        def scan_bases(specs, platform):
            checked = []
            for spec in specs:
                p = Path(spec) if not isinstance(spec, Path) else spec
                if p.is_dir() and p not in checked and p != Path(p.anchor):
                    checked.append(p)   # 跳过盘符根目录，避免误扫整块硬盘
            for base in checked:
                for exe, nm in _scan_game_root(base):
                    add(exe, nm, platform)

        def scan_game_dir(d, platform, hint=None, **extra):
            """把一个明确的「游戏安装目录」当作整体处理，只挑一个主 exe。"""
            exe = _find_game_exe(d, hint=hint or Path(d).name)
            if exe:
                add(exe, hint or Path(d).name, platform, **extra)

        # --- Steam：注册表找安装位置 + libraryfolders.vdf 跨盘解析 ---
        emit(6, "正在定位 Steam 安装目录…")
        # v5.0：先清掉历史上误收进库的 Steam 软件/工具（Wallpaper Engine 之类）
        try:
            removed = purge_steam_non_game_entries()
            if removed:
                emit(9, "已剔除 %d 个 Steam 软件/工具：%s"
                     % (len(removed), "、".join(removed[:3])))
        except Exception:
            pass
        steam = _scan_steam(emit)
        for c in steam:
            add(c["exe"], c["name"], "Steam")
        emit(45, "Steam 找到 %d 款游戏，正在扫描其他平台…" % len(steam))

        # --- WeGame ---
        scan_bases(_platform_dirs(["WeGameApps", "WeGame/Apps",
                                   "ProgramFiles(x86)/WeGame", "ProgramFiles/WeGame"]), "WeGame")
        for loc in _installed_app_locations(["wegame"]):
            scan_bases([loc], "WeGame")
        emit(55, "WeGame 扫描完成，当前共 %d 款候选…" % len(found))

        # --- Epic Games ---
        # 卸载表里「Epic Games Launcher」的安装目录只有启动器自身，不能当游戏库扫；
        # 真正的游戏是 InstallLocation 位于 Epic Games 目录下的其他条目。
        scan_bases(_platform_dirs(["ProgramFiles/Epic Games", "ProgramFiles(x86)/Epic Games"]),
                   "Epic Games")
        for disp, loc in _uninstall_entries():
            low = loc.lower()
            if "epic games" not in low and "epicgames" not in low:
                continue
            if "launcher" in disp.lower() or Path(loc).name.lower() in _PLATFORM_SKIP_DIRS:
                continue
            scan_game_dir(loc, "Epic Games", hint=disp)

        # --- Ubisoft Connect ---
        scan_bases(_platform_dirs(["ProgramFiles/Ubisoft/Ubisoft Game Launcher/games",
                                   "ProgramFiles(x86)/Ubisoft/Ubisoft Game Launcher/games"]),
                   "Ubisoft")
        for loc in _installed_app_locations(["ubisoft connect", "ubisoft game launcher"]):
            p = Path(loc)
            scan_bases([p / "games", p.parent / "games"], "Ubisoft")
        emit(63, "Epic / Ubisoft 扫描完成…")

        # --- EA Games / Origin ---
        scan_bases(_platform_dirs(["ProgramFiles/EA Games", "ProgramFiles(x86)/EA Games",
                                   "ProgramFiles/Origin Games", "ProgramFiles(x86)/Origin Games"]),
                   "EA Games")
        for loc in _installed_app_locations(["ea app", "origin"]):
            scan_bases([loc], "EA Games")
        emit(68, "传统平台扫描完成，共 %d 款，正在扫描手游启动器…" % len(found))

        # --- 二次元手游 PC 启动器（鹰角 / 米哈游 / 异环 / 战双 / 鸣潮） ---
        for c in _scan_mobile_launchers(emit):
            add(c["exe"], c["name"], c["platform"],
                key_suffix=c.get("watch_exe") or c["name"],
                launcher_game=c.get("launcher_game", False),
                watch_exe=c.get("watch_exe", ""))
        emit(85, "全部平台扫描完成，共找到 %d 款候选游戏" % len(found))
        return found

    def scan_custom_dir(self, folder, verify_online=False):
        """扫描自定义目录：每个游戏目录只取一个最像游戏本体的 exe。

        旧版把遍历到的每一个 exe 都当成游戏（config / uninst / vcredist 全中招），
        现在按目录分组 + 统一评分，每个目录最多贡献一个候选。
        """
        found = []
        folder = (folder or "").strip()
        if not folder or not os.path.isdir(folder):
            return found
        root = Path(folder)
        seen = set()
        taken_dirs = set()   # v1.5.3：已成功收录的目录，供「附属子目录」判定用
        generic_names = {"games", "game", "mods", "backups", "themes", "locale",
                         "resources", "bin", "cache", "tools", "distribution", "platform"}

        def is_generic(name):
            return name.lower() in generic_names or bool(re.match(r"^[\d.]+$", name.strip()))

        def take(d, hint=None):
            hint = hint or d.name
            if is_generic(hint):
                return
            # v4.6.3：补丁 / 备份 / 汉化 这类目录不是游戏本体
            if _is_patch_like(hint):
                return
            # v1.5.3：语言分支目录（其他语言 / 日语 / 繁体 / English…）是上一级游戏的
            # 语言版本，不能单独成条。实测 E:\galgame\hello_lady_nd\其他语言\hello_nd.exe
            # 被当成一款叫「其他语言」的游戏，永远匹配不到资料。
            # 只在「父目录已经成功收录」时才拦——否则父目录没 exe 匹配的话，
            # 语言子目录里的 exe 是唯一入口，拦了就整款漏扫。
            if str(d.parent).lower() in taken_dirs and _is_lang_dir(hint):
                return
            # v1.5.3：纯中文/非 ASCII 目录名（_norm_name 归一化后为空）无法和 exe 名做
            # 任何匹配，仅凭「exe 在目录根层」就收录等于开盲盒。如果它的父目录已经是
            # 一款收录成功的游戏，这个子目录就是该游戏的附属目录，直接跳过。
            if not _norm_name(hint) and str(d.parent).lower() in taken_dirs:
                return
            exe = ""
            if not exe:
                exe = _find_game_exe(d, hint=hint, max_depth=3)
            if not exe:
                return
            # 名字必须对得上；对不上时只接受根目录下的 exe（兼容中文目录名 + 英文 exe）
            pe = Path(exe)
            ref, sn = _norm_name(hint), _norm_name(pe.stem)
            matched = bool(ref and sn and
                           (sn == ref or sn in ref or ref in sn or
                            any(t in sn for t in _name_tokens(hint))))
            try:
                depth = len(pe.relative_to(d).parts) - 1
            except ValueError:
                depth = 9
            if not matched and depth > 0:
                return
            key = str(exe).lower()
            if key in seen:
                return
            seen.add(key)
            found.append({"name": hint, "exe": exe, "platform": "自定义"})
            taken_dirs.add(str(d).lower())

        # 根目录本身可能就是一款游戏：只有名字强匹配时才整体收录，
        # 避免把「游戏合集」根目录里随便一个 exe 当成游戏。
        try:
            root_exe = _find_game_exe(root, hint=root.name, max_depth=3)
            if root_exe and _exe_score(Path(root_exe), root, root.name) >= 20:
                take(root, root.name)
            for d in sorted(root.iterdir()):
                if not d.is_dir() or d.name.lower() in _PLATFORM_SKIP_DIRS or is_generic(d.name):
                    continue
                take(d, d.name)
                # 兼容「发行商 / 游戏名 / 游戏.exe」结构
                try:
                    for sd in sorted(d.iterdir()):
                        if sd.is_dir() and sd.name.lower() not in _PLATFORM_SKIP_DIRS:
                            take(sd, sd.name)
                except Exception:
                    pass
        except Exception:
            pass
        return found

    def import_scanned_games(self, candidates):
        """把扫描到的候选 exe 批量入库；已存在（按 exe 路径）自动跳过。"""
        if not isinstance(candidates, list):
            return {"ok": False, "msg": "候选列表格式不正确"}
        db = load_db()
        known = {((g.get("exe") or "") +
                  ("|" + (g.get("watch_exe") or "") if g.get("launcher_game") else ""))
                 .lower().replace("/", "\\") for g in db["games"]}
        # v1.5.4：按「游戏根目录」再去重一层。只按 exe 全路径去重时，同一部游戏换了
        # 启动程序（原版 dec.exe → 汉化版 _cn.exe）就会被当成新游戏再入一条，
        # 实测「被黑暗洗礼的天使」「对异形活祭神官缇娜」都成了双份。同一目录只留一条。
        known_roots = set()
        for g in db["games"]:
            ex = (g.get("exe") or "").strip()
            if not ex:
                continue
            try:
                known_roots.add(_game_root_for(ex, g.get("watch_exe") or "")
                                .lower().replace("/", "\\"))
            except Exception:
                pass
        imported, skipped = 0, 0
        now = time.time()
        for i, c in enumerate(candidates):
            try:
                exe = (c.get("exe") or "").strip()
                name = (c.get("name") or "").strip()
                if not exe or not os.path.isfile(exe):
                    skipped += 1
                    continue
                watch_exe = (c.get("watch_exe") or "").strip()
                launcher_game = bool(c.get("launcher_game"))
                norm = (exe + ("|" + watch_exe if launcher_game else "")).lower().replace("/", "\\")
                if norm in known:
                    skipped += 1
                    continue
                try:
                    root_key = _game_root_for(exe, watch_exe).lower().replace("/", "\\")
                except Exception:
                    root_key = ""
                if root_key and root_key in known_roots:
                    skipped += 1
                    continue
                watch_exe = watch_exe if os.path.isfile(watch_exe) else ""
                gid = "g%d%02d" % (int(now * 1000), i)
                while any(g["id"] == gid for g in db["games"]):
                    gid += "x"
                db["games"].append({
                    "id": gid, "name": name or Path(exe).stem, "exe": exe,
                    "args": "", "cover": "", "group_id": "",
                    "size_bytes": dir_size(_game_root_for(exe, watch_exe)), "total_seconds": 0,
                    "last_played": 0, "added_at": int(time.time()),
                    "run_as_admin": False, "run_japanese": False, "save_path": "",
                    "tags": [], "rating": None, "comment": "",
                    # v1.7.3：聚合启动器游戏与联网资料
                    "launcher_game": launcher_game, "watch_exe": watch_exe,
                    "meta": c.get("meta") if isinstance(c.get("meta"), dict) else {},
                })
                known.add(norm)
                if root_key:
                    known_roots.add(root_key)
                imported += 1
            except Exception:
                skipped += 1
        if imported:
            save_db(db)
        self._emit("games_changed", "")
        return {"ok": True, "imported": imported, "skipped": skipped}

    # ---- 统计（今日/本周/本月）----
    def get_play_stats(self):
        """基于 history.json 计算多周期时长（周一起算）。
        v1.7 增加对比周期：昨日/上周/上月/去年，供时长排行的环比变化使用。
        返回 {period:{gid:sec}, period_total:sec, ...}。"""
        from datetime import date, timedelta
        hist = load_history()
        td = date.today()
        today = td.isoformat()
        yesterday = (td - timedelta(days=1)).isoformat()
        monday_d = td - timedelta(days=td.weekday())
        monday = monday_d.isoformat()
        last_monday = (monday_d - timedelta(days=7)).isoformat()
        last_sunday = (monday_d - timedelta(days=1)).isoformat()
        month_prefix = td.strftime("%Y-%m")
        lastmonth_d = td.replace(day=1) - timedelta(days=1)
        lastmonth_prefix = lastmonth_d.strftime("%Y-%m")
        year_prefix = td.strftime("%Y")
        lastyear_prefix = str(td.year - 1)

        periods = ("today", "yesterday", "week", "lastweek",
                   "month", "lastmonth", "year", "lastyear")
        result = {}
        for p in periods:
            result[p] = {}
            result[p + "_total"] = 0

        for gid, days in hist.items():
            for day, sec in days.items():
                try:
                    sec = int(sec)
                except Exception:
                    continue
                hit = []
                if day == today: hit.append("today")
                if day == yesterday: hit.append("yesterday")
                if monday <= day <= today: hit.append("week")
                if last_monday <= day <= last_sunday: hit.append("lastweek")
                if day.startswith(month_prefix): hit.append("month")
                if day.startswith(lastmonth_prefix): hit.append("lastmonth")
                if day.startswith(year_prefix): hit.append("year")
                if day.startswith(lastyear_prefix): hit.append("lastyear")
                for p in hit:
                    result[p][gid] = result[p].get(gid, 0) + sec
                    result[p + "_total"] += sec
        return result

    # ---- 色调模式 ----
    def set_color_mode(self, mode):
        if mode not in ("dark", "light", "system"):
            return {"ok": False, "msg": "无效色调模式"}
        t = load_theme()
        t["color_mode"] = mode
        save_theme(t)
        return {"ok": True}

    # ---- 开机自启动 ----
    def set_autostart(self, enabled):
        """通过注册表 HKCU Run 键实现开机自启。返回 (ok,msg)。"""
        enabled = bool(enabled)
        if os.name != "nt":
            return {"ok": False, "msg": "仅 Windows 支持开机自启动"}
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run",
                                 0, winreg.KEY_SET_VALUE)
            if enabled:
                exe = _real_exe() or str(ROOT / "SynthKeep.exe")
                exe = f'"{exe}"'
                winreg.SetValueEx(key, "SynthKeep", 0, winreg.REG_SZ, exe)
                # 清掉更名前的旧自启项（GameAdm / SynthLib），避免指向不存在的 exe
                for _old in ("SynthLib", "GameAdm"):
                    try:
                        winreg.DeleteValue(key, _old)
                    except FileNotFoundError:
                        pass
            else:
                for _name in ("SynthKeep", "SynthLib", "GameAdm"):
                    try:
                        winreg.DeleteValue(key, _name)
                    except FileNotFoundError:
                        pass
            winreg.CloseKey(key)
            s = load_settings(); s["autostart"] = enabled; save_settings(s)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": f"设置开机自启动失败：{e}"}

    def get_autostart(self):
        """读取注册表实际状态（可能与 settings.json 不同步，以注册表为准）。"""
        if os.name != "nt":
            return False
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run")
            # 新名优先；兼容更名前留下的旧自启项
            for _name in ("SynthKeep", "SynthLib", "GameAdm"):
                try:
                    winreg.QueryValueEx(key, _name)
                    winreg.CloseKey(key)
                    return True
                except FileNotFoundError:
                    continue
            winreg.CloseKey(key)
            return False
        except Exception:
            return False
