# -*- coding: utf-8 -*-
"""SynthKeep 主程序：本地静态服务 + WebView 窗口 + 系统托盘。打包入口。"""
import os
import re
import sys
import json
import time
import threading
import subprocess
import mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, unquote
from pathlib import Path

# v4.9.8：splash 独立进程模式——必须在 webview/backend 等重导入之前分流，
# 否则打包后 import 失败会让 splash 分支根本走不到（进程活着但无窗口）。
if __name__ == "__main__" and "--splash" in sys.argv:
    try:
        _i = sys.argv.index("--splash")
        _flag = sys.argv[_i + 1] if len(sys.argv) > _i + 1 else None
        import splash as _sp
        _sp.run_standalone(_flag)
    except Exception:
        pass
    sys.exit(0)

# ---------- v5.0.1 启动自检 ----------
# 打包版没有控制台：出问题必须"弹窗告诉用户 + 写日志"，否则表现就是"双击没反应"。
_LOG_FILE = os.path.join(os.environ.get("TEMP") or os.path.expanduser("~"),
                         "synthkeep_start.log")


def _startup_log(msg):
    try:
        try:
            if os.path.isfile(_LOG_FILE) and os.path.getsize(_LOG_FILE) > 128 * 1024:
                os.remove(_LOG_FILE)
        except Exception:
            pass
        with open(_LOG_FILE, "a", encoding="utf-8") as f:
            f.write("%s [pid %s] %s\n"
                    % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), msg))
    except Exception:
        pass


def _start_hang_watchdog(hwnd):
    """主窗口连续几秒不处理消息时，把所有 Python 线程栈写进日志。

    v1.3.2：之前几次「界面未响应」只能凭现象猜原因。这里每秒用
    SendMessageTimeout(WM_NULL) 探活，卡住就把 sys._current_frames()
    整个 dump 下来（含 evaluate_js / Semaphore / SendMessage 等调用点），
    下次再卡能直接看到是谁把 UI 线程堵死的。
    """
    try:
        import ctypes
        u32 = ctypes.windll.user32
        u32.SendMessageTimeoutW.restype = ctypes.c_size_t
        u32.SendMessageTimeoutW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t,
                                            ctypes.c_ssize_t, ctypes.c_uint, ctypes.c_uint,
                                            ctypes.POINTER(ctypes.c_size_t)]
    except Exception:
        return

    def loop():
        import sys as _sys
        import tempfile as _tempfile
        import traceback as _tb
        try:
            _startup_log("hang watchdog on hwnd=%d" % hwnd)
        except Exception:
            pass
        bad = 0
        alive = 0
        while True:
            time.sleep(1.0)
            alive += 1
            if alive % 60 == 0:
                # 心跳：证明看门狗线程活着。之前 hang.log 不出现的疑点之一
                # 就是无法确认看门狗自身是否还在跑。
                try:
                    with open(os.path.join(_tempfile.gettempdir(),
                                           "synthkeep_watchdog.log"), "a",
                              encoding="utf-8") as _f:
                        _f.write("%s alive bad=%d\n" % (time.strftime("%H:%M:%S"), bad))
                except Exception:
                    pass
            ok = 0
            try:
                res = ctypes.c_size_t(0)
                ok = u32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x0002, 400, ctypes.byref(res))
            except Exception:
                ok = 0
            if ok:
                bad = 0
                continue
            bad += 1
            if bad not in (3, 5, 15, 60):
                continue
            try:
                p = os.path.join(_tempfile.gettempdir(), "synthkeep_hang.log")
                with open(p, "a", encoding="utf-8") as f:
                    f.write("\n===== HANG %s pid=%s bad=%d =====\n"
                            % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), bad))
                    for tid, frame in _sys._current_frames().items():
                        f.write("--- thread %s ---\n" % tid)
                        f.write("".join(_tb.format_stack(frame)))
                    f.flush()
            except Exception:
                pass
            if bad == 60:
                bad = -3600       # 一分钟还在卡：一小时后不再重复 dump
    threading.Thread(target=loop, daemon=True).start()


def _patch_webview_context_menu():
    """v1.4.2：全局启用 WebView2 原生右键菜单（复制/剪切/粘贴/全选）。

    pywebview 的 edgechromium.py 里写死
        settings.AreDefaultContextMenusEnabled = _state['debug']
    正式版 debug=False → 所有窗口右键菜单全禁，界面文字无法复制。
    这里在 webview.start 前 monkey-patch EdgeChrome.on_webview_ready，
    让它在原方法执行完（CoreWebView2 已就绪）后强制把开关改回 True。
    一次性 patch 覆盖全部 EdgeChrome 窗口（主窗口 + 内嵌网页窗口）。
    """
    if os.name != "nt":
        return
    try:
        import webview.platforms.edgechromium as _ec
        if getattr(_ec, "_sk_ctx_patched", False):
            return
        _orig = _ec.EdgeChrome.on_webview_ready
        _ctx_handlers = []   # v1.4.3：保住事件委托引用，防止被 Python GC 掉
        def _patched(self, sender, args):
            try:
                _orig(self, sender, args)
            except Exception:
                pass
            try:
                if args.IsSuccess:
                    st = sender.CoreWebView2.Settings
                    st.AreDefaultContextMenusEnabled = True
                    st.AreBrowserAcceleratorKeysEnabled = True
                    # v1.4.3：剔除默认菜单里的「另存为 / 打印」（本地应用里没有意义）
                    core = sender.CoreWebView2
                    try:
                        def _on_ctx_menu(s2, a2):
                            try:
                                # v1.4.6：只在输入框等可编辑处弹菜单（剪切/复制/粘贴/全选）。
                                # 普通文字和空白处不再弹「刷新/另存为/打印/更多工具」这种
                                # 浏览器菜单——选中文字后 Ctrl+C 就能复制。
                                tgt = getattr(a2, "ContextMenuTarget", None)
                                editable = False
                                try:
                                    editable = bool(tgt is not None and tgt.IsEditable)
                                except Exception:
                                    editable = False
                                if not editable:
                                    a2.Handled = True
                                    return
                                items = a2.MenuItems
                                drop = []
                                for i in range(items.Count):
                                    it = items[i]
                                    k = str(getattr(it, "Kind", "") or it.Kind.ToString())
                                    if k in ("SaveAs", "Print", "SaveAsPdf", "PrintToPdf",
                                             "Reload", "SaveAsPdf"):
                                        drop.append(i)
                                for i in reversed(drop):
                                    items.RemoveAt(i)
                            except Exception:
                                pass
                        core.ContextMenuOpening += _on_ctx_menu
                        _ctx_handlers.append(_on_ctx_menu)  # 防 GC
                    except Exception:
                        pass
                    try:
                        _startup_log("ctx menu patched=True")
                    except Exception:
                        pass
            except Exception:
                pass
        _ec.EdgeChrome.on_webview_ready = _patched
        _ec._sk_ctx_patched = True
    except Exception as e:
        try:
            _startup_log("ctx patch failed: " + str(e)[:100])
        except Exception:
            pass


def _enable_context_menu_async(window):
    """v1.4.1：在 UI 线程上启用 WebView2 默认右键菜单（复制/粘贴/全选）。

    pywebview 把 AreDefaultContextMenusEnabled 绑在 debug 上，正式版(False)下
    右键完全没菜单，用户无法复制界面上的文字。

    注意：必须用 native.Invoke() 调度到 UI 线程——跨线程遍历 WinForms 控件树
    会和 UI 线程死锁（早期版本直接调，_finish_startup 卡死、后续日志全无）。
    """
    if os.name != "nt":
        return
    native = getattr(window, "native", None)
    if native is None:
        return

    def _do():
        try:
            found = [0]
            def walk(ctrl):
                if found[0]:
                    return
                try:
                    if "WebView2" in ctrl.GetType().Name:
                        core = getattr(ctrl, "CoreWebView2", None)
                        if core is not None:
                            core.Settings.AreDefaultContextMenusEnabled = True
                            core.Settings.AreBrowserAcceleratorKeysEnabled = True
                            found[0] += 1
                            return
                    for child in ctrl.Controls:
                        walk(child)
                except Exception:
                    pass
            walk(native)
            try:
                _startup_log("context menu enabled=" + str(found[0] > 0))
            except Exception:
                pass
        except Exception:
            pass

    try:
        if getattr(native, "InvokeRequired", False):
            native.BeginInvoke(_do)   # 异步投递，绝不阻塞调用方
        else:
            _do()
    except Exception:
        pass


def _msgbox(title, text, icon=0x10):
    """系统对话框（MB_TOPMOST | 图标）。不能弹窗时静默失败。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(text)[:2000], str(title),
                                         0x00040000 | icon)
    except Exception:
        pass


def webview2_version():
    """已安装的 Microsoft Edge WebView2 运行时版本；未安装返回空串。"""
    best = ""
    try:
        import winreg
        roots = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
        ]
        for hive, sub in roots:
            try:
                with winreg.OpenKey(hive, sub) as parent:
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
                                    nm = str(winreg.QueryValueEx(k, "name")[0] or "")
                                except OSError:
                                    nm = ""
                                if "webview2" not in nm.lower():
                                    continue
                                try:
                                    pv = str(winreg.QueryValueEx(k, "pv")[0] or "")
                                except OSError:
                                    pv = ""
                                if pv and pv > best:
                                    best = pv
                        except OSError:
                            continue
            except OSError:
                continue
    except Exception:
        pass
    if best:
        return best
    # 注册表没读到就按安装目录兜底（用户级 / 系统级都查）
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if not base:
            continue
        appdir = os.path.join(base, "Microsoft", "EdgeWebView", "Application")
        try:
            for name in os.listdir(appdir):
                if (os.path.isfile(os.path.join(appdir, name, "msedgewebview2.exe"))
                        and name > best):
                    best = name
        except Exception:
            continue
    return best


def _ensure_webview2():
    """启动前确认 WebView2 运行时存在，缺失时给出可操作的提示后退出。"""
    v = webview2_version()
    _startup_log("webview2 runtime = %r" % (v,))
    if v or os.name != "nt":
        return True
    _msgbox(
        "SynthKeep 无法启动：缺少 WebView2 运行时",
        "这台电脑没有安装「Microsoft Edge WebView2 运行时」，界面无法显示。\n\n"
        "这是微软免费提供的组件：Windows 11 一般自带；Windows 10 如果卸载过 "
        "Edge（或精简版系统）就会缺失。\n\n"
        "解决办法：\n"
        "1) 打开 https://developer.microsoft.com/microsoft-edge/webview2/\n"
        "2) 下载「Evergreen Bootstrapper」（约 2MB）并安装\n"
        "3) 重新打开 SynthKeep\n\n"
        "装过仍提示：把 %TEMP%\\synthkeep_start.log 发给作者排查。",
        0x30)
    return False


try:
    import webview
    from backend import Api, ROOT, DATA
except Exception:
    import traceback as _tb
    _startup_log("import failed:\n" + _tb.format_exc())
    _msgbox("SynthKeep 启动失败",
            "缺少必要组件或文件，程序无法启动。\n\n"
            "请确认是把整个文件夹解压后运行（不要只把 exe 单独拷出来），"
            "然后重试。\n\n日志：%TEMP%\\synthkeep_start.log")
    raise

# web 前端目录：开发态在 src/web；PyInstaller 在 _MEIPASS/web；
# v4.3.10 Nuitka 在 exe 同目录（standalone）——按优先级探测，哪一个存在用哪一个
def _self_exe():
    """能用来重新拉起本程序的 exe 路径；源码运行时返回空串。"""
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


def _bundle_res_dir():
    """返回打包后的资源根（web/icon/data 所在目录）。

    v5.0.1：不再依赖 sys.frozen（Nuitka 不设置），改为多路探测：
    _MEIPASS → argv[0]/exe 所在目录 → _internal → 源码目录。
    """
    candidates = []
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        candidates.append(Path(meipass))                    # PyInstaller onefile
    dirs = []
    try:
        if sys.argv and sys.argv[0]:
            dirs.append(Path(sys.argv[0]).resolve().parent)
    except Exception:
        pass
    try:
        if sys.executable:
            dirs.append(Path(sys.executable).resolve().parent)   # exe 同目录
    except Exception:
        pass
    for d in dirs:
        candidates.append(d)
        candidates.append(d / "_internal")                   # PyInstaller onedir
    candidates.append(Path(__file__).resolve().parent)        # 源码 / 兜底
    for c in candidates:
        if (c / "web" / "index.html").exists():
            return c
    return Path(__file__).resolve().parent   # 开发态


def web_dir():
    return _bundle_res_dir() / "web"

WEB = web_dir()
try:
    _startup_log("res=%r web=%r root=%r" % (_bundle_res_dir(), WEB, ROOT))
except Exception:
    pass
PORT = 0  # 运行时分配

# ---------- 托盘相关 ----------
_window = None
_tray = None
_quitting = False  # True 时放行关闭事件，允许真正退出
_bgm_window = None  # v3.5 Bangumi 令牌生成页（内嵌窗口）
# ---------- v2.6 窗口最小尺寸 ----------
APP_TITLE = "SynthKeep · 本地游戏管理助手"
MIN_SIZE = (640, 360)   # 只限制最小尺寸，不限制最大（用户要求取消上限）
_WIN_W, _WIN_H = 1280, 820   # 标准版固定初始窗口尺寸（删除科幻风档位后恢复为常量）


def icon_path():
    """托盘/窗口图标路径（ico）。v4.3.10 兼容 Nuitka 资源根。"""
    base = _bundle_res_dir()
    p = base / "icon.ico"
    if p.exists():
        return p
    # 兜底：数据目录根（部分打包布局把图标放在 exe 旁）
    return ROOT / "icon.ico"


def make_tray_image():
    """用 PIL 从 ico 生成托盘图标；失败则画一个粉色手柄兜底。"""
    try:
        from PIL import Image
        img = Image.open(icon_path()).convert("RGBA")
        return img.resize((64, 64), Image.LANCZOS)
    except Exception:
        from PIL import Image, ImageDraw
        img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([4, 18, 60, 46], radius=10, fill=(214, 51, 108, 255))
        d.ellipse([14, 28, 22, 36], fill=(255, 255, 255, 255))
        d.ellipse([42, 28, 50, 36], fill=(255, 255, 255, 255))
        return img


def show_window(icon=None, item=None):
    """从托盘恢复窗口。"""
    if _window:
        _window.show()
        try:
            _window.restore()
        except Exception:
            pass


BGM_CALLBACK_PORT = 17321
BGM_REDIRECT_URI = "http://localhost:%d/callback" % BGM_CALLBACK_PORT
_bgm_state = ""          # OAuth state，防跨站
_bgm_states = []         # v3.9 最近生成过的 state（兼容多次点击/残留标签页）
_bgm_codes_used = set()  # v5.2.2：已换取过的授权码（一次性，防重放；取代旧的一次性 state 作废）
_bgm_state_ts = {}       # state -> 生成时间（v5.2.2 有效期 5 分钟 → 15 分钟：Bangumi 站内重新登录耗时会超过 5 分钟）
_bgm_exchange_lock = threading.Lock()  # v5.2.2：串行化换 token，杜绝并发回调对同一 code 双重 exchange
_bgm_callback_server = None
_bgm_result = None       # {"ok":bool, "msg":str, "username":str}
_bgm_url = ""            # v3.7 本次授权页 URL（窗口被带偏时用它送回）


def _bgm_log(line):
    """回调诊断日志：只记少量行，超 64KB 就重写，防止无限增长。"""
    try:
        p = Path(DATA) / "bgm_oauth.log"
        if p.exists() and p.stat().st_size > 65536:
            p.write_text("", encoding="utf-8")
        with open(p, "a", encoding="utf-8") as f:
            f.write(time.strftime("%m-%d %H:%M:%S ") + line + "\n")
    except Exception:
        pass


class BgmCallbackHandler(BaseHTTPRequestHandler):
    """接收 Bangumi OAuth 回调：/callback?code=...&state=... → 换 token → 通知前端。"""
    def log_message(self, *args):
        pass

    def _send_page(self, head, sub, color, retry=False):
        body = sub.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        html = ("<!doctype html><meta charset=utf-8><title>" + head + "</title>"
                "<style>body{font-family:system-ui;background:#14161c;color:#e8e8ec;"
                "display:flex;align-items:center;justify-content:center;height:100vh;margin:0}"
                "div{text-align:center;line-height:1.8;max-width:520px}h2{color:" + color + "}</style>"
                "<div><h2>" + head + "</h2><p>" + body + "</p></div>")
        if retry:
            # v3.10：code 有可能落在 # 片段里（服务端看不到），让页面把它转成查询参数再来一次；
            # 确实什么都没有时才上报 __missing=1，避免死循环。
            html += ("<script>(function(){var h=location.hash||'';"
                     "if(h.length>1){location.replace('/callback?'+h.slice(1));return;}"
                     "setTimeout(function(){location.replace('/callback?__missing=1');},300);})();</script>")
        try:
            raw = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        except Exception:
            pass

    def do_GET(self):
        global _bgm_result
        # v4.3.10：Host 头校验，拒绝 DNS rebinding / 外部页面伪造的回调
        host = (self.headers.get("Host") or "").lower().split(":")[0]
        if host not in ("localhost", "127.0.0.1", "::1", "[::1]"):
            try:
                self.send_response(403); self.end_headers()
            except Exception:
                pass
            return
        u = urlparse(self.path)
        path = (u.path or "/").rstrip("/") or "/"
        # v3.10：只认 /callback。favicon 之类的杂请求以前也会走回调逻辑，
        # 把「刚刚成功」的结果覆盖成「缺少授权码」，这就是那次误报的根因。
        if path != "/callback":
            try:
                self.send_response(204)
                self.end_headers()
            except Exception:
                pass
            return

        from urllib.parse import parse_qs
        q = parse_qs(u.query)
        code = (q.get("code") or [""])[0]
        state = (q.get("state") or [""])[0]
        err = (q.get("error") or [""])[0]
        missing = bool(q.get("__missing"))
        # v4.3.10：绝不记录原始 query（含完整 code + state）。只记布尔与 state 前 4 位。
        _bgm_log("callback code=%s state=%s error=%s missing=%s"
                 % (bool(code), (state or "-")[:4], (err or "-")[:40], missing))

        # 已经成功过：重复回调只回页面，绝不改写结果
        if _bgm_result and _bgm_result.get("ok"):
            self._send_page("授权已完成", "可以关闭此窗口，回到 SynthKeep。", "#2fbf71")
            return

        # 取不到 code、也没有 error/missing：先让页面把 # 片段转成查询参数再试
        if not code and not err and not missing:
            self._send_page("正在完成授权", "正在校验授权信息…", "#e8e8ec", retry=True)
            return

        res = None
        try:
            if missing:
                res = {"ok": False, "msg": "回调缺少授权码（未拿到 Bangumi 授权码）"}
            elif err:
                res = {"ok": False, "msg": "授权被取消或失败：" + err[:60]}
            else:
                # v4.3.10：无条件精确校验 state（CSRF 防护）。
                # v5.2.2：state 有效期 15 分钟，且不再一次性作废——同一授权页刷新/重发
                # 的回调依然合法，杜绝并发回调被误判成「state 已使用」的假报错。
                # 防重放改由「按 code 去重」承担：同一 code 绝不重复换 token。
                now = time.time()
                valid_states = set(_bgm_states) | ({_bgm_state} if _bgm_state else set())
                fresh = [s for s in valid_states
                         if now - _bgm_state_ts.get(s, 0) <= 900]
                if (not state or state not in fresh):
                    res = {"ok": False, "msg": "授权校验失败（state 无效或已过期），请重新点登录"}
                elif code and code in _bgm_codes_used:
                    # 同一 code 已换取过：幂等复用已有结果（真实成功或真实失败原因）。
                    res = _bgm_result or {"ok": False, "msg": "该授权码已处理过，请重新点登录"}
                else:
                    # v5.2.2：加锁串行化——并发回调（WebView 等不到响应重发）时，
                    # 第二个线程等第一个换完再进来，命中 code 去重复用结果，
                    # 既不会对同一 code 双重 exchange，也不会在 exchange 进行中
                    # 误报「state 无效」覆盖真实结果。
                    with _bgm_exchange_lock:
                        if code in _bgm_codes_used:
                            res = _bgm_result or {"ok": False, "msg": "该授权码已处理过，请重新点登录"}
                        else:
                            r = getattr(self.server, "api", None)
                            got = r.bgm_oauth_exchange(code) if r else {"ok": False, "msg": "后端未就绪"}
                            _bgm_codes_used.add(code)
                            _bgm_log("exchange ok=%s msg=%s" % (bool(got.get("ok")), (got.get("msg") or "-")[:60]))
                            res = {"ok": bool(got.get("ok")),
                                   "msg": got.get("msg") or "",
                                   "username": got.get("username") or ""}
        except Exception as e:
            res = {"ok": False, "msg": "处理回调失败：" + str(e)[:80]}

        # v5.2.2：成功必覆盖、失败只在没有结论时写入——
        # 并发回调的假错误永远盖不掉真实结果（包括网络往返慢时后到的成功）。
        if res and (res.get("ok") or _bgm_result is None):
            _bgm_result = res

        ok = bool(_bgm_result and _bgm_result.get("ok"))
        if ok:
            self._send_page("授权已完成", "可以关闭此窗口，回到 SynthKeep。", "#2fbf71")
        else:
            self._send_page("授权未完成",
                            str((_bgm_result or {}).get("msg") or "授权失败")[:120] + " —— 请回到 SynthKeep 重试。",
                            "#e8505b")

        # 通知主窗口 + 关闭授权窗口
        def _notify():
            time.sleep(0.5)
            try:
                if _window:
                    js = "window.dispatchEvent(new CustomEvent('bgm-oauth-result',{detail:%s}))" % (
                        json.dumps(_bgm_result, ensure_ascii=False))
                    _window.evaluate_js(js)
            except Exception:
                pass
            try:
                if _bgm_window:
                    _bgm_window.destroy()
            except Exception:
                pass
        threading.Thread(target=_notify, daemon=True).start()


class _BgmCallbackServer(ThreadingHTTPServer):
    """独占 17321 端口：被别的程序占用时直接报错，好给用户明确提示。"""
    allow_reuse_address = False
    daemon_threads = True


def _bgm_ensure_server(api):
    """启动（或复用）本地回调服务，端口固定 17321。"""
    global _bgm_callback_server
    if _bgm_callback_server is not None:
        return
    srv = _BgmCallbackServer(("127.0.0.1", BGM_CALLBACK_PORT), BgmCallbackHandler)
    srv.api = api
    _bgm_callback_server = srv
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def bgm_oauth_begin(api):
    """v3.7：备好回调服务并生成授权 URL（本身不弹窗、不开浏览器）。

    v3.9：若上一次授权还没拿到结果，直接复用同一个 state 与 URL ——
    用户多点一次、或在浏览器与内嵌窗口之间切换，都不会把上一处的 state 顶掉。
    """
    global _bgm_state, _bgm_result, _bgm_url, _bgm_states
    try:
        api.bgm_redirect_uri = BGM_REDIRECT_URI
        _bgm_ensure_server(api)
    except OSError:
        return {"ok": False, "msg": "本地端口 %d 被占用，请关闭占用它的程序后重试" % BGM_CALLBACK_PORT}
    except Exception as e:
        return {"ok": False, "msg": "启动登录失败：" + str(e)[:120]}
    # v4.3.10：复用旧 state 前先确认它未过期，否则重新生成
    # v5.2.2：state 不再一次性作废，有效期与回调侧一致为 15 分钟
    reusable = (_bgm_result is None and _bgm_url and _bgm_state
                and time.time() - _bgm_state_ts.get(_bgm_state, 0) <= 900)
    if reusable:
        return {"ok": True, "url": _bgm_url, "reused": True}
    _bgm_result = None
    try:
        import secrets
        _bgm_state = secrets.token_urlsafe(24)
        _bgm_states = ([_bgm_state] + _bgm_states)[:5]
        _bgm_state_ts[_bgm_state] = time.time()
        _bgm_url = api.bgm_oauth_login_url(_bgm_state)
        return {"ok": True, "url": _bgm_url}
    except Exception as e:
        return {"ok": False, "msg": "启动登录失败：" + str(e)[:120]}


def bgm_oauth_open_browser(api):
    """v3.7：在系统默认浏览器打开授权页 —— 复用浏览器已有的登录态，最快。"""
    r = bgm_oauth_begin(api)
    if not r.get("ok"):
        return r
    try:
        import webbrowser
        webbrowser.open(r["url"])
        return {"ok": True, "url": r["url"]}
    except Exception as e:
        return {"ok": False, "msg": "打开浏览器失败：" + str(e)[:100], "url": r["url"]}


def _bgm_fail(msg):
    """v3.8：授权页明确报错时直接结束等待，别让用户干等 3 分钟。"""
    global _bgm_result, _bgm_window
    if _bgm_result is None:
        _bgm_result = {"ok": False, "msg": msg}
    try:
        if _bgm_window:
            _bgm_window.destroy()
    except Exception:
        pass


def _bgm_nudge_thread():
    """窗口被带到站点其它页面（例如开发者后台）时，把用户送回授权页。

    只对 bgm.tv / bangumi.tv 生效，登录、注册、回调页不打扰；
    若页面本身是 Bangumi 的报错页（如 app_nonexistence），不再重载，
    直接把失败原因交给前端。
    """
    global _bgm_window
    try:
        time.sleep(1.4)
        w = _bgm_window
        if not w:
            return
        try:
            href = str(w.get_current_url() or "")
        except Exception:
            href = ""
        if not href:
            try:
                href = str(w.evaluate_js("location.href") or "")
            except Exception:
                href = ""
        low = href.lower()
        if not low:
            return
        if "oauth/authorize" in low or ("localhost:%d" % BGM_CALLBACK_PORT) in low:
            return
        if "/login" in low or "/signup" in low or "/register" in low:
            return
        if "bgm.tv" not in low and "bangumi.tv" not in low:
            return
        # 报错页（例如 app_nonexistence）：识别出来并直接反馈，不重载
        body = ""
        try:
            body = str(w.evaluate_js("document.body?document.body.innerText:''") or "")
        except Exception:
            body = ""
        if "app_nonexistence" in body:
            _bgm_fail("Bangumi 授权失败：应用不存在（app_nonexistence），请检查 App ID / Secret")
            return
        if "呜咕，出错了" in body or "出错了" in body:
            _bgm_fail("Bangumi 授权页报错，请稍后重试或改用浏览器登录")
            return
        n = getattr(_bgm_nudge_thread, "n", 0)
        if n >= 1 or not _bgm_url:
            return
        _bgm_nudge_thread.n = n + 1
        w.load_url(_bgm_url)
    except Exception:
        pass


def bgm_oauth_open_window(api):
    """v3.7：应用内窗口登录（浏览器打不开时的备用路径）。"""
    global _bgm_window
    r = bgm_oauth_begin(api)
    if not r.get("ok"):
        return r
    _bgm_nudge_thread.n = 0
    if _bgm_window:
        try:
            _bgm_window.load_url(r["url"])
            _bgm_window.show()
            return {"ok": True, "msg": "已切换到登录窗口"}
        except Exception:
            _bgm_window = None
    try:
        _bgm_window = webview.create_window(
            "使用 Bangumi 账号登录", r["url"],
            width=900, height=700, min_size=(640, 480),
            background_color="#14161c",
            text_select=True,   # v1.4.3：登录页文字也要能选中复制
        )

        def _on_closed():
            global _bgm_window
            _bgm_window = None

        def _on_loaded():
            threading.Thread(target=_bgm_nudge_thread, daemon=True).start()

        _bgm_window.events.closed += _on_closed
        _bgm_window.events.loaded += _on_loaded
        return {"ok": True, "msg": "已打开登录窗口"}
    except Exception as e:
        return {"ok": False, "msg": "打开登录窗口失败：" + str(e)[:120]}


def bgm_oauth_poll():
    """前端轮询用：返回当前授权结果，None 表示还在等待。"""
    return _bgm_result


def bgm_oauth_cancel():
    """用户主动取消：结束等待并关掉授权窗口。"""
    global _bgm_result, _bgm_window
    if _bgm_result is None:
        _bgm_result = {"ok": False, "msg": "已取消登录"}
    try:
        if _bgm_window:
            _bgm_window.destroy()
    except Exception:
        pass
    return {"ok": True}


def open_settings(icon=None, item=None):
    """从托盘直接打开设置页（v1.5.4）。"""
    show_window()
    def _click():
        time.sleep(0.25)   # 等窗口恢复后再切视图
        # v1.5.1 修：原来找的是 [data-view="settings"]，可界面里只有
        # settings-system / settings-skin / settings-advanced / settings-about
        # 四个子视图，选择器永远匹配不到 → 点「设置」毫无反应，
        # 异常还被 except: pass 吞掉。现在按真实存在的父级导航按钮点。
        for expr in (
            "document.querySelector('#settingsNavBtn')",
            "document.querySelector('.nav-item[data-view=\"settings-system\"]')",
        ):
            try:
                ok = _window.evaluate_js(
                    "(function(){var b=%s;if(!b){return false;}b.click();return true;})()" % expr)
                if ok:
                    return
            except Exception:
                continue
        try:
            _window.evaluate_js("if(typeof switchView==='function')"
                                "{switchView('settings-system',"
                                "document.querySelector('#settingsNavBtn'));}")
        except Exception:
            pass
    threading.Thread(target=_click, daemon=True).start()


def _force_exit_soon(delay=1.2):
    """兜底强制退出：WebView2 清理 / 托盘线程有时会把进程挂在后台，
    窗口都销毁后延时硬退出，保证任务管理器里不留残影。"""
    def _run():
        time.sleep(delay)
        try:
            os._exit(0)
        except Exception:
            pass
    t = threading.Thread(target=_run, daemon=True)
    t.start()


def quit_app(icon=None, item=None):
    """真正退出：置标志位放行 closing，销毁所有窗口，最后硬退出兜底。"""
    global _quitting
    _quitting = True
    # v1.1.3：先把「硬退出」计时器挂上——即使下面某一步卡住（托盘线程/WebView2 清理），
    # 1.5 秒后也一定结束进程，不会在任务管理器里留残影。
    _force_exit_soon(1.5)
    try:
        if _tray:
            _tray.stop()
    except Exception:
        pass
    # v1.6.8：功能页是独立窗口，退出时一并销毁，否则进程会被残留窗口拖住
    try:
        for _w in list(getattr(webview, "windows", []) or []):
            try:
                _w.destroy()
            except Exception:
                pass
    except Exception:
        pass
    if _window:
        try:
            _window.destroy()
        except Exception:
            pass


def on_closing():
    """点窗口 X 时拦截，隐藏到托盘而非退出；计时线程继续后台运行。"""
    if _quitting:
        return True  # 放行，允许真正关闭
    if _window:
        _window.hide()
    return False  # 阻止关闭


def setup_tray():
    """在独立线程启动系统托盘。"""
    global _tray
    try:
        import pystray
        menu = pystray.Menu(
            pystray.MenuItem("显示主界面", show_window, default=True),
            pystray.MenuItem("设置", open_settings),
            pystray.MenuItem("退出程序", quit_app),   # v1.9.9：退出放最下面，避免误点
        )
        _tray = pystray.Icon("SynthKeep", make_tray_image(), "SynthKeep · 本地游戏管理助手", menu)
        threading.Thread(target=_tray.run, daemon=True).start()
    except Exception as e:
        # 托盘初始化失败时写日志到数据目录（正常情况下不产生此文件）
        try:
            (DATA / "tray_error.log").write_text(f"托盘初始化失败: {e}", encoding="utf-8")
        except Exception:
            pass
        print(f"[tray] 托盘初始化失败（不影响主功能）: {e}", flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # 静默，降低噪音与开销

    # v2.11：音频 MIME 补全（mimetypes 在 Windows 上对 m4a/flac 识别不全）
    _AUDIO_MIME = {
        ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
        ".ogg": "audio/ogg", ".wav": "audio/wav", ".flac": "audio/flac",
        ".wma": "audio/x-ms-wma",
        # v4.6.5：歌词文件（UTF-8 避免中文乱码）
        ".lrc": "text/plain; charset=utf-8",
    }

    def _serve_file(self, target, ctype, enable_range=False):
        """发送文件；enable_range=True 时支持字节范围（音频拖动进度条必需）。"""
        size = target.stat().st_size
        start, end = 0, size - 1
        status = 200
        if enable_range:
            rng = self.headers.get("Range", "")
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                g1, g2 = m.group(1), m.group(2)
                try:
                    if g1 and g2:
                        # bytes=start-end
                        start, end = int(g1), int(g2)
                    elif g1 and not g2:
                        # bytes=start-  （读到末尾）
                        start, end = int(g1), size - 1
                    elif g2 and not g1:
                        # bytes=-N  （ RFC 后缀范围：最后 N 字节）
                        n = int(g2)
                        start, end = max(0, size - n), size - 1
                    else:
                        start, end = 0, size - 1
                except Exception:
                    start, end = 0, size - 1
                # v4.3.10：边界校验——start>=size 或 start>end 都返回 416，避免非法 Content-Length
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes" if enable_range else "none")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with target.open("rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_GET(self):
        # v4.3.10：Host 头校验——只接受本机访问，抵御 DNS rebinding 读取本地数据
        host = (self.headers.get("Host") or "").lower().split(":")[0]
        if host not in ("localhost", "127.0.0.1", "::1", "[::1]"):
            try:
                self.send_response(403); self.end_headers()
            except Exception:
                pass
            return
        path = unquote(urlparse(self.path).path)
        try:
            if path.startswith("/__file__/"):
                rel = path[len("/__file__/"):]
                # v4.3.10：目录白名单——只允许展示用的资源目录，
                # 拒绝 settings.json（含明文 token）/ library.json / *.log 等敏感文件
                top = rel.replace("\\", "/").split("/")[0].lower()
                if top not in ("covers", "group_covers", "skins"):
                    self.send_error(403); return
                target = (DATA / rel).resolve()
                if DATA.resolve() not in target.parents and target != DATA.resolve():
                    self.send_error(403); return
            else:
                rel = path.lstrip("/") or "index.html"
                target = (WEB / rel).resolve()
                if WEB.resolve() not in target.parents and target != WEB.resolve():
                    self.send_error(403); return
            if not target.exists() or not target.is_file():
                fallback = WEB / "index.html"
                if fallback.exists():
                    target = fallback
                else:
                    self.send_error(404); return
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or "javascript" in ctype or "json" in ctype:
                ctype += "; charset=utf-8"
            self._serve_file(target, ctype)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 音频拖动进度时客户端主动断连属正常现象
        except Exception:
            self.send_error(500)


def _msgbox_yn(text, title, flags):
    try:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
        u32.MessageBoxW.restype = ctypes.c_int
        return u32.MessageBoxW(None, text, title, flags)
    except Exception:
        return 0


def _own_exe_names():
    """本程序可能的进程名（打包后 SynthKeep.exe）。"""
    names = []
    try:
        exe = _self_exe() or ""
        n = os.path.basename(exe)
        if n.lower().endswith(".exe"):
            names.append(n)
    except Exception:
        pass
    for n in ("SynthKeep.exe",):
        if n not in names:
            names.append(n)
    return names


def _other_instance_alive():
    """还有没有别的同名进程活着（排除自己）。"""
    try:
        import subprocess
        me = str(os.getpid())
        for name in _own_exe_names():
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq " + name, "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=8,
                                 errors="ignore").stdout or ""
            for line in out.splitlines():
                if name.lower() in line.lower() and ('"%s"' % me) not in line:
                    return True
    except Exception:
        pass
    return False


def _kill_other_instances():
    """结束其他 SynthKeep 进程（用户选择「强制重启」时调用）。"""
    try:
        import subprocess
        for name in _own_exe_names():
            subprocess.run(["taskkill", "/F", "/IM", name, "/FI", "PID ne %d" % os.getpid()],
                           capture_output=True, text=True, timeout=10, errors="ignore")
    except Exception:
        pass
    time.sleep(0.8)
    return not _other_instance_alive()


def acquire_single_instance():
    """v1.3：命名互斥体保证全局只有一个 SynthKeep 实例。
    返回 (should_exit, mutex)：should_exit=True 表示已有实例、应弹窗并退出；
    mutex 句柄需保持引用防止被 GC 释放（检测失败时为 None，放行不影响主功能）。"""
    if os.name != "nt":
        return False, None
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        # 先清零 last error，避免残留值误判
        k32.SetLastError(0)
        # Local\ 前缀限定当前会话，避免多用户互相干扰
        # v1.6.0：调试/预览用——换互斥体名字可以并行开第二个实例（不设置时与以前一致）
        _mname = os.environ.get("SYNTHKEEP_MUTEX_NAME") or r"Local\SynthKeep_SingleInstance_Mutex"
        mutex = k32.CreateMutexW(None, True, _mname)
        ERROR_ALREADY_EXISTS = 183
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            # v1.1.3：给一个「强制重启」的出口——旧进程卡在后台时不用去任务管理器
            MB_YESNO, MB_ICONQUESTION, IDYES = 0x04, 0x20, 6
            MB_TOPMOST, MB_SETFOREGROUND = 0x40000, 0x10000
            r = _msgbox_yn(
                "SynthKeep 已经在运行（可能隐藏到了系统托盘）。\n\n"
                "· 能正常使用：点「否」，再双击托盘里的 SynthKeep 图标打开窗口。\n"
                "· 已经打不开 / 关不掉（后台残影）：点「是」，结束旧进程并重新启动。",
                "SynthKeep 已在运行",
                MB_YESNO | MB_ICONQUESTION | MB_TOPMOST | MB_SETFOREGROUND)
            if r == IDYES:
                if _kill_other_instances():
                    return False, mutex      # 旧进程已清掉，继续正常启动
                _msgbox_yn("旧进程无法结束（可能以管理员权限运行）。\n\n"
                        "请打开任务管理器，结束 SynthKeep 后再启动。",
                        "结束失败",
                        0x30 | 0x40000 | 0x10000)  # MB_ICONWARNING|TOPMOST|SETFOREGROUND
                return True, None
            return True, None
        return False, mutex
    except Exception:
        return False, None  # 单实例检测失败时放行，不影响主功能



# ---------------------------------------------------------------------------
def main():
    global PORT, _window
    # v5.0.1：先做环境预检，缺少 WebView2 时弹窗说明原因，而不是"双击没反应"
    _startup_log("==== start exe=%r argv=%r" % (_self_exe() or sys.executable, sys.argv[1:]))
    if not _ensure_webview2():
        return
    # v1.3 单实例保护：必须在创建窗口/服务前检测
    should_exit, _mutex = acquire_single_instance()
    if should_exit:
        return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    PORT = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    api = Api()
    server.api = api            # 供本地 HTTP 处理层取后端实例
    api.exit_callback = quit_app   # v2.0：供大屏模式「退出程序」调用
    api.open_bgm_window = lambda: bgm_oauth_open_window(api)   # v3.5/3.7：应用内窗口登录
    api.bgm_oauth_browser = lambda: bgm_oauth_open_browser(api)  # v3.7：默认走系统浏览器
    api.bgm_oauth_poll = bgm_oauth_poll                          # v3.7：轮询授权结果
    api.bgm_oauth_cancel = bgm_oauth_cancel                      # v3.7：取消等待
    # v2.6：最小窗口 640×360（防止缩到布局崩溃）；不限制最大尺寸。
    # 注：当前 pywebview 的 create_window 只支持 min_size，不支持 max_size。
    # v4.9.7：hidden=True——窗口先不显示，等 WebView2 把页面渲染完（loaded 事件）
    # 再 show，消除启动时先露一瞬纯色黑底的问题。兜底定时器防止事件没触发
    # 导致「程序启动了但看不见窗口」。
    _main_revealed = {"v": False}
    _hang_watch = {"v": False}
    def _reveal_main_window():
        if _main_revealed["v"]:
            return
        _main_revealed["v"] = True
        # v1.6.1：建窗那一刻进程还是 DPI 不感知状态，SystemParametersInfo 返回的是
        # 被缩放过的"工作区"（4K@133% 下只有真实值的 3/4），算出来的窗口偏小。
        # WebView2 / WinForms 起来之后再算一次就正常了——此时窗口还在屏幕外，
        # 纠正尺寸用户看不到跳变。
        # v1.6.0：窗口在屏幕外已经渲染好，这里只把它移到屏幕中央再确保可见。
        # screens 与 move 的坐标单位在 pywebview 内部一致（其自带居中算法同源）。
        try:
            _sc = webview.screens[0]
            _startup_log("reveal screens: %r" % ((_sc.x, _sc.y, _sc.width, _sc.height),))
            _window.move(_sc.x + (_sc.width - _WIN_W) // 2,
                         _sc.y + (_sc.height - _WIN_H) // 2)
            _startup_log("reveal moved ok")
        except Exception as _e:
            _startup_log("reveal move failed: " + repr(_e)[:200])
        try:
            _window.show()
        except Exception:
            pass
    # v4.9.8：启动画面——独立进程显示，主窗口 hidden 加载；加载完成后
    # 写停止标记让 splash 淡出，再显示主窗口。进程级隔离避免 GUI 线程冲突。
    _splash_proc = None
    _splash_env = dict(os.environ)
    _splash_flag = os.path.join(
        os.environ.get("TEMP", os.path.dirname(DATA)), "synthkeep_splash_stop.flag")
    _splash_ready = _splash_flag + ".ready"
    try:
        for _f in (_splash_flag, _splash_ready):
            if os.path.exists(_f):
                os.remove(_f)
        # v5.0.1：spawn 自己不能直接信 sys.executable——Nuitka 下它可能是
        # dist 里的 python.exe（GUI 模式甚至不存在），之前启动动画"消失"正是这个原因：
        # Popen 抛 FileNotFoundError 被吞掉，子进程根本没起来。
        _self = _self_exe()
        if _self:
            _cmd = [_self, "--splash", _splash_flag]
        else:
            _cmd = [sys.executable, os.path.abspath(__file__), "--splash", _splash_flag]
        _splash_proc = subprocess.Popen(
            _cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=_splash_env)
    except Exception as _se:
        _splash_proc = None
        _startup_log("splash spawn failed: %r" % (_se,))

    def _finish_startup():
        _startup_log("finish_startup called")
        # v1.4.2：右键菜单改由 _patch_webview_context_menu() 在 start 前全局 patch，
        # 这里不再单独操作控件（跨线程遍历 WinForms 会死锁）。
        # v1.3.2：给主窗口挂看门狗，卡死时自动留线程栈
        if not _hang_watch["v"]:
            _hang_watch["v"] = True
            try:
                _start_hang_watchdog(int(_window.native.Handle.ToInt64()))
            except Exception as _e:
                _startup_log("hang watchdog skipped: " + str(_e)[:120])
        # 先等 splash 真的画出来（最多 1.5 秒），否则可能在它启动完成之前就写停止标记，
        # 结果一帧都看不到——Nuitka 版启动比 PyInstaller 慢，这个等待是必须的。
        try:
            _t0 = time.time()
            while time.time() - _t0 < 2.5:   # v1.5.7：容量条动画约 1.14s，放宽等待避免动画被截断
                if os.path.exists(_splash_ready):
                    break
                if _splash_proc is None or _splash_proc.poll() is not None:
                    break     # 子进程没起来/已退出，别干等
                time.sleep(0.03)
        except Exception:
            pass
        # 写停止标记 → splash 进程检测后淡出；必须等它彻底退出再显示主窗口
        try:
            with open(_splash_flag, "w", encoding="utf-8") as _f:
                _f.write("stop")
        except Exception:
            pass

        def _reveal_after_splash():
            _startup_log("reveal thread start, splash_proc=%r" % (_splash_proc,))
            if _splash_proc is not None:
                try:
                    # splash 动画总时长约 2.5s，留足余量；进程卡死也不无限等
                    _splash_proc.wait(timeout=8.0)
                    _startup_log("splash proc exited rc=%s" % (_splash_proc.returncode,))
                except Exception as _e:
                    _startup_log("splash wait timeout: " + repr(_e)[:120])
            _reveal_main_window()

        t = threading.Thread(target=_reveal_after_splash, daemon=True,
                             name="SynthKeepReveal")
        t.start()
    # v1.6.0：不再 hidden。hidden 会让 pywebview 执行 Show→Hide，窗口一隐藏
    # WebView2 就停止合成，2.5 秒启动动画期间只加载 DOM 不绘制，主窗口 show 的
    # 瞬间才第一次画，于是先露一帧窗口底色（黑一下）。改为起始放在屏幕外正常
    # 显示：WebView2 在 splash 展示期间就完成渲染，splash 结束后再移入居中。
    _window = webview.create_window(
        APP_TITLE,
        f"http://127.0.0.1:{PORT}/",
        js_api=api,
        width=_WIN_W, height=_WIN_H,
        x=-20000, y=-20000,   # 屏幕外起始（WebView2 保持可见状态，持续渲染）
        min_size=MIN_SIZE,
        background_color="#14161c",
        text_select=True,   # v1.4.3：False 时 pywebview 给整窗注入 user-select:none，文字全选不中
        frameless=False,
        easy_drag=False,              # 只让 .pywebview-drag-region 区域可拖动
        shadow=True,
    )
    _window.events.loaded += lambda: _finish_startup()
    _reveal_timer = threading.Timer(8.0, _finish_startup)
    _reveal_timer.daemon = True
    _reveal_timer.start()
    _window.events.closing += on_closing
    setup_tray()
    # v4.9.5：private_mode=False——pywebview 4.x 起默认隐私模式，WebView2 用临时
    # profile，localStorage 完全不落盘，导致循环模式 / 歌词样式 / 显示模式等
    # 所有前端设置重启全丢。关掉隐私模式后浏览器存储持久化（用户数据目录固定）。
    # v5.0.0：桌面歌词浮窗的拖动区域改为「只认 .pywebview-drag-region 元素」。
    # 此前 easy_drag 允许在窗口任意位置起拖，点播放/关闭按钮时 mousedown 也会
    # 进入拖动流程（要再点一次才生效，= 悬浮窗开关不稳）。
    try:
        webview.settings['DRAG_REGION_DIRECT_TARGET_ONLY'] = True
    except Exception:
        pass
    # v1.4.2：全局启用 WebView2 右键菜单（在 start 前 patch，覆盖所有窗口）
    _patch_webview_context_menu()
    webview.start(gui="edgechromium" if os.name == "nt" else None, debug=False,
                  private_mode=False)
    _startup_log("webview.start returned")
    # v1.1.3：主循环已经退出，剩下的清理（splash / 托盘 / http server）任何一步卡住
    # 都不该让进程留在后台 —— 先挂 3 秒硬退出兜底，再照常清理。
    _force_exit_soon(3.0)
    # v4.9.8：兜底——webview 退出时写停止标记并强杀残留的 splash 进程
    try:
        with open(_splash_flag, "w", encoding="utf-8") as _f:
            _f.write("stop")
        if _splash_proc and _splash_proc.poll() is None:
            time.sleep(0.5)
            if _splash_proc.poll() is None:
                _splash_proc.terminate()
    except Exception:
        pass
    # webview 退出后清理托盘
    try:
        if _tray:
            _tray.stop()
    except Exception:
        pass
    server.shutdown()
    # v1.1.3：主循环结束后直接硬退出，避免残留后台线程让进程挂在任务管理器里
    try:
        os._exit(0)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        import traceback as _tb
        _tbt = _tb.format_exc()
        _startup_log("fatal:\n" + _tbt)
        _msgbox("SynthKeep 启动失败",
                "程序在启动过程中出错，已写入日志：\n%TEMP%\\synthkeep_start.log\n\n"
                + _tbt[-900:])
        sys.exit(1)
