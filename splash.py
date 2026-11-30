# -*- coding: utf-8 -*-
"""启动画面（splash）——Win32 分层窗口实现，v4.9.8。

设计要点：
- 用 WS_EX_LAYERED + UpdateLayeredWindow 显示一张自带 alpha 的 PNG（圆角透明），
  不依赖 WebView2，进程起来就能画，解决主窗口加载前的黑屏空档。
- 淡入/淡出通过 BLENDFUNCTION.SourceConstantAlpha 逐帧改变实现；
  字体（Great Vibes 花体）已烤进位图，换电脑不依赖系统字体。
- 窗口跑在独立线程的消息循环里；所有 GDI 操作都在该线程完成，
  外部只通过标志位请求关闭，避免跨线程操作 GDI 对象。
- 任何异常都吞掉并放行——splash 失败绝不能阻止主程序启动。
"""
import os
import sys
import time
import threading

_SPLASH_PNG = None   # 由 main 注入路径


def _log(msg):
    """诊断日志：写到 %TEMP%\\synthkeep_splash.log（打包后没有控制台，排查只能靠它）。"""
    try:
        p = os.path.join(os.environ.get("TEMP") or os.path.expanduser("~"),
                         "synthkeep_splash.log")
        try:
            if os.path.isfile(p) and os.path.getsize(p) > 64 * 1024:
                os.remove(p)
        except Exception:
            pass
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s  pid=%s  %s\n" % (time.strftime("%H:%M:%S"), os.getpid(), msg))
    except Exception:
        pass

# ---------- Win32 常量 ----------
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_POPUP = 0x80000000
SW_SHOW = 5
SW_SHOWNOACTIVATE = 4   # 不抢前台：SW_SHOW 会尝试激活窗口，前台被别的进程占用时要等几秒
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
SM_CXSCREEN, SM_CYSCREEN = 0, 1
PM_REMOVE = 0x0001
WM_DESTROY = 0x0002
WM_QUIT = 0x0012


def _load_bgra(path):
    """PIL 读 PNG → BGRA bytes + 尺寸。失败返回 (None, None, None)。

    v1.5.8：UpdateLayeredWindow + AC_SRC_ALPHA 要求 **预乘 alpha**（PARGB）。
    以前 splash.png 只有 0/255 两种 alpha（硬边），不预乘也看不出问题；现在四角
    是抗锯齿弧边、存在大量半透明像素，不预乘的话 Windows 会把边缘的白色当成
    已预乘值，结果是四角露出一块纯白方块（实测 px=(255,255,255)），圆角等于白做。
    这里用 ImageChops 按 a/255 预乘 RGB——**不能 import numpy**（build_onedir.spec
    的 excludes 里有 numpy，打包后 import 会失败并让整个 splash 静默消失）。
    """
    try:
        from PIL import Image, ImageChops
        im = Image.open(path).convert("RGBA")
        r, g, b, a = im.split()
        if a.getextrema()[0] < 255:      # 有半透明像素才需要预乘
            r = ImageChops.multiply(r, a)   # r * a / 255
            g = ImageChops.multiply(g, a)
            b = ImageChops.multiply(b, a)
        bgra = Image.merge("RGBA", (b, g, r, a))
        return bgra.tobytes(), im.width, im.height
    except Exception:
        return None, None, None


class _Structs:
    """按需构建 ctypes 结构（避免在非 Windows 上失败）。"""
    def __init__(self, ctypes, wintypes):
        self.ctypes = ctypes
        self.wintypes = wintypes

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class SIZE(ctypes.Structure):
            _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                        ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

        LRESULT = getattr(wintypes, "LRESULT", ctypes.c_ssize_t)
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                                     wintypes.WPARAM, wintypes.LPARAM)

        HANDLE = ctypes.c_void_p   # wintypes 不保证有 HCURSOR/HBRUSH 等全部句柄别名
        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", HANDLE), ("hIcon", HANDLE),
                        ("hCursor", HANDLE), ("hbrBackground", HANDLE),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        class MSG(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                        ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                        ("time", wintypes.DWORD), ("pt", POINT)]

        self.POINT, self.SIZE, self.BLENDFUNCTION = POINT, SIZE, BLENDFUNCTION
        self.BITMAPINFOHEADER, self.BITMAPINFO = BITMAPINFOHEADER, BITMAPINFO
        self.WNDPROC, self.WNDCLASSW, self.MSG = WNDPROC, WNDCLASSW, MSG


class Splash:
    """启动画面控制器。show() 后自动淡入；request_close() 请求淡出并销毁。"""

    def __init__(self, png_path=None, fade_in_ms=200, fade_out_ms=200, stop_flag=None,
                 cells_png=None, bar_ms=None, total_ms=2500):
        # v1.5.9：默认无容量条；淡入/淡出各 200ms；从淡入开始到淡出结束至少展示 2500ms
        self.png = png_path or _SPLASH_PNG
        # 容量条默认关闭（原科幻风启动动画已移除）
        self.cells_png = cells_png or (
            os.path.join(os.path.dirname(self.png), "splash_cells.png") if self.png else None)
        self.bar_ms = 0 if bar_ms is None else bar_ms
        self.fade_in_ms = fade_in_ms
        self.fade_out_ms = fade_out_ms
        self.total_ms = total_ms          # 淡入→淡出总时长下限（主程序过早写停止标记时补足）
        self.stop_flag = stop_flag   # 独立进程模式：该标记文件出现即淡出
        self._close_req = threading.Event()
        self._closed = threading.Event()
        self._thread = None

    def _should_close(self):
        return self._close_req.is_set() or (
            self.stop_flag and os.path.exists(self.stop_flag))


    def _run(self):
        """窗口线程：创建分层窗口 → 淡入 → 消息循环（检测关闭请求）→ 淡出 → 销毁。"""
        try:
            _t0 = time.time()
            import ctypes
            from ctypes import wintypes
            LRESULT = getattr(wintypes, "LRESULT", ctypes.c_ssize_t)
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
            S = _Structs(ctypes, wintypes)
            bgra, w, h = _load_bgra(self.png)
            _log("t+%.0fms png loaded" % ((time.time() - _t0) * 1000))
            if not bgra:
                return
            # v1.5.7：逐格推进——把 BGRA 转成可变 bytearray，动画时只改容量条那 20 格
            frame = bytearray(bgra)
            cell_data, cell_w, cell_h = _load_bgra(self.cells_png) if self.cells_png else (None, 0, 0)
            # 格子布局：按 1200x600 基准（X0=544, Y0=492, 16x26, 步进 22, 20 格）等比缩放，
            _bs = w / 1200.0
            _BAR_N = 20
            _BAR_X0 = int(round(544 * _bs))
            _BAR_Y0 = int(round(492 * _bs))
            _BAR_W = max(1, int(round(16 * _bs)))
            _BAR_H = max(1, int(round(26 * _bs)))
            _BAR_STEP = max(1, int(round(22 * _bs)))
            def set_cell(i):
                """把第 i 格涂成青色（从模板左半逐行取 BGRA）。"""
                if not cell_data or i < 0 or i >= _BAR_N:
                    return
                x0 = _BAR_X0 + i * _BAR_STEP
                for dy in range(_BAR_H):
                    y = _BAR_Y0 + dy
                    off = (y * w + x0) * 4
                    src = (dy * cell_w) * 4          # 模板第 dy 行起点
                    frame[off:off + _BAR_W * 4] = cell_data[src:src + _BAR_W * 4]
            hwnd_dc = user32.GetDC(0)
            hdc = gdi32.CreateCompatibleDC(hwnd_dc)
            bi = S.BITMAPINFO()
            bi.bmiHeader.biSize = ctypes.sizeof(S.BITMAPINFOHEADER)
            bi.bmiHeader.biWidth = w
            bi.bmiHeader.biHeight = -h          # 负高度 = 自上而下，与 PIL 输出一致
            bi.bmiHeader.biPlanes = 1
            bi.bmiHeader.biBitCount = 32
            bi.bmiHeader.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bi), 0,
                                          ctypes.byref(bits), None, 0)
            if not hbmp:
                gdi32.DeleteDC(hdc); user32.ReleaseDC(0, hwnd_dc); return
            ctypes.memmove(bits, bgra, len(bgra))
            old_bmp = gdi32.SelectObject(hdc, hbmp)

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                              wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = LRESULT

            @S.WNDPROC
            def wnd_proc(hwnd, msg, wp, lp):
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                try:
                    return user32.DefWindowProcW(hwnd, msg, wp, lp)
                except Exception:
                    return 0

            wc = S.WNDCLASSW()
            wc.style = 0
            wc.lpfnWndProc = wnd_proc
            wc.hInstance = ctypes.windll.kernel32.GetModuleHandleW(None)
            wc.lpszClassName = "SynthKeepSplash"
            user32.RegisterClassW(ctypes.byref(wc))
            sx = user32.GetSystemMetrics(SM_CXSCREEN)
            sy = user32.GetSystemMetrics(SM_CYSCREEN)
            x, y = (sx - w) // 2, (sy - h) // 2
            # 关键：必须声明 argtypes，否则 hMenu 传 0 会被 ctypes 当成超大整数
            # 而 OverflowError（打包后比源码运行更严格）
            user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR,
                wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                wintypes.HINSTANCE, wintypes.LPVOID]
            user32.CreateWindowExW.restype = wintypes.HWND
            hwnd = user32.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                "SynthKeepSplash", "", WS_POPUP, x, y, w, h,
                None, None, wc.hInstance, None)
            _log("t+%.0fms window created" % ((time.time() - _t0) * 1000))
            if not hwnd:
                gdi32.SelectObject(hdc, old_bmp); gdi32.DeleteObject(hbmp)
                gdi32.DeleteDC(hdc); user32.ReleaseDC(0, hwnd_dc); return
            # UpdateLayeredWindow 必须有完整 argtypes——否则 crKey=0/指针参数
            # 在打包后的严格 ctypes 下会内存越界直接崩进程（无 Python 异常）
            user32.UpdateLayeredWindow.argtypes = [
                wintypes.HWND, wintypes.HDC, ctypes.POINTER(S.POINT),
                ctypes.POINTER(S.SIZE), wintypes.HDC, ctypes.POINTER(S.POINT),
                wintypes.COLORREF, ctypes.POINTER(S.BLENDFUNCTION), wintypes.DWORD]
            user32.UpdateLayeredWindow.restype = wintypes.BOOL
            blend = S.BLENDFUNCTION(AC_SRC_OVER, 0, 0, AC_SRC_ALPHA)
            pzero = S.POINT(0, 0)
            psize = S.SIZE(w, h)
            pdst = S.POINT(x, y)

            def paint(alpha):
                # v1.5.7：每次绘制前把可变帧缓冲同步进 DIB（容量条逐格推进依赖它）
                ctypes.memmove(bits, bytes(frame), len(frame))
                blend.SourceConstantAlpha = max(0, min(255, int(alpha)))
                ok = user32.UpdateLayeredWindow(hwnd, hwnd_dc, ctypes.byref(pdst),
                                                ctypes.byref(psize), hdc, ctypes.byref(pzero),
                                                0, ctypes.byref(blend), ULW_ALPHA)
                if not ok and os.environ.get("SK_SPLASH_DEBUG"):
                    raise ctypes.WinError(ctypes.get_last_error())

            # 其余 Win32 函数同样声明签名，避免打包后整数/指针转换崩溃
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.ShowWindow.restype = wintypes.BOOL
            user32.PeekMessageW.argtypes = [ctypes.POINTER(S.MSG), wintypes.HWND,
                                            wintypes.UINT, wintypes.UINT, wintypes.UINT]
            user32.PeekMessageW.restype = wintypes.BOOL
            user32.TranslateMessage.argtypes = [ctypes.POINTER(S.MSG)]
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(S.MSG)]
            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.GetDC.argtypes = [wintypes.HWND]
            user32.GetDC.restype = wintypes.HDC
            user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
            user32.RegisterClassW.argtypes = [ctypes.POINTER(S.WNDCLASSW)]
            user32.GetSystemMetrics.argtypes = [ctypes.c_int]
            gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
            gdi32.CreateCompatibleDC.restype = wintypes.HDC
            gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
            gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            gdi32.DeleteDC.argtypes = [wintypes.HDC]
            # 先把首帧画进分层窗口再显示，避免"窗口出现但内容是黑/空"闪一下
            paint(0)
            _log("t+%.0fms pre-show" % ((time.time() - _t0) * 1000))
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            _log("window shown after %.0f ms (png %dx%d)"
                 % ((time.time() - _t0) * 1000, w, h))
            # 淡入（从这一刻起计时，保证淡入→淡出总展示时长）
            _fade_start = time.time()
            steps = max(1, self.fade_in_ms // 20)
            for i in range(steps + 1):
                if self._should_close():
                    break
                paint(255 * i / steps)
                time.sleep(self.fade_in_ms / 1000.0 / steps)
            # v1.5.7：容量条逐格推进（粉色底 → 青色逐格填充），播完再通知主程序
            if cell_data and self.bar_ms > 0 and not self._should_close():
                try:
                    _bar_t0 = time.time()
                    for k in range(1, _BAR_N + 1):
                        if self._should_close():
                            break
                        set_cell(k - 1)
                        paint(255)
                        time.sleep(self.bar_ms / 1000.0 / _BAR_N)
                    _log("capacity bar done in %.0f ms"
                         % ((time.time() - _bar_t0) * 1000))
                except Exception as _be:
                    _log("bar anim failed: %s" % _be)
            # 通知主程序「已经画好了」（主程序据此再写停止标记，避免一帧都看不到）
            try:
                if self.stop_flag and not self._should_close():
                    with open(self.stop_flag + ".ready", "w", encoding="utf-8") as _rf:
                        _rf.write("ready")
            except Exception:
                pass
            # 消息循环：等关闭请求；期间持续泵消息保持响应。
            # v1.5.8：即使停止标记来得很早，也至少展示到 total_ms 再淡出，
            # 保证「淡入 → 淡出」总时长稳定在 3 秒左右（淡入淡出本身已耗时则不再补）。
            _fade_out_at = _fade_start + max(0, self.total_ms - self.fade_out_ms) / 1000.0
            msg = S.MSG()
            while (not self._should_close()) or time.time() < _fade_out_at:
                while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, PM_REMOVE):
                    if msg.message == WM_QUIT:
                        self._close_req.set(); break
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                time.sleep(0.01)
            # 淡出（按绝对时间推进，避免 Windows sleep 粒度累积误差）
            steps = max(1, self.fade_out_ms // 20)
            _fo_start = time.time()
            for i in range(steps, -1, -1):
                paint(255 * i / steps)
                _wait = _fo_start + (steps - i) * self.fade_out_ms / 1000.0 / steps - time.time()
                if _wait > 0:
                    time.sleep(_wait)

            user32.DestroyWindow(hwnd)
            gdi32.SelectObject(hdc, old_bmp)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc)
            user32.ReleaseDC(0, hwnd_dc)
        except Exception as e:
            try:
                import traceback
                _log("run failed: %s\n%s" % (e, traceback.format_exc()[-1200:]))
            except Exception:
                pass
        finally:
            self._closed.set()

    def show(self):
        """启动 splash 线程（非阻塞）。"""
        if not sys.platform.startswith("win") or not self.png or not os.path.isfile(self.png):
            _log("show aborted: png=%r exists=%s"
                 % (self.png, os.path.isfile(self.png or "")))
            self._closed.set()
            return self
        try:
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name="SynthKeepSplash")
            self._thread.start()
        except Exception:
            self._closed.set()
        return self

    def request_close(self):
        """请求淡出关闭（幂等，非阻塞）。"""
        self._close_req.set()

    def wait_closed(self, timeout=2.0):
        try:
            self._closed.wait(timeout)
        except Exception:
            pass


# 全局实例（main 里按需调用）
_instance = None


def start_splash(png_path):
    global _instance
    try:
        _instance = Splash(png_path)
        _instance.show()
    except Exception:
        _instance = None
    return _instance


def close_splash(wait=False):
    global _instance
    if _instance:
        try:
            _instance.request_close()
            if wait:
                _instance.wait_closed(2.0)
        except Exception:
            pass


def splash_resource_path():
    """返回启动图路径（PyInstaller onedir / Nuitka standalone / 源码 都适用）。

    v5.0.1：不再依赖 sys.frozen——Nuitka 不设置该标记，之前靠它判断会导致
    打包后找不到图片（表现为「启动动画没了」）。改为按 exe 所在目录多路探测。
    """
    fname = "splash.png"
    dirs = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(os.path.join(meipass, "web"))
    try:
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    except Exception:
        exe_dir = ""
    if exe_dir:
        dirs.append(os.path.join(exe_dir, "web"))
        dirs.append(os.path.join(exe_dir, "_internal", "web"))
    try:
        a0 = os.path.dirname(os.path.abspath(sys.argv[0]))
        if a0:
            dirs.append(os.path.join(a0, "web"))
    except Exception:
        pass
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        for up in range(4):
            dirs.append(os.path.normpath(os.path.join(here, *([".."] * up), "web")))
    except Exception:
        pass
    try:
        dirs.append(os.path.join(os.getcwd(), "web"))
    except Exception:
        pass
    seen = []
    names = ["splash.png"]
    for name in names:
        for d in dirs:
            p = os.path.join(d, name)
            if p in seen:
                continue
            seen.append(p)
            try:
                if os.path.isfile(p):
                    _log("splash png: %r" % (p,))
                    return os.path.abspath(p)
            except Exception:
                continue
    _log("splash.png not found, tried: %r" % (seen[:6],))
    return seen[0] if seen else None


def run_standalone(stop_flag_path, png_path=None):
    """独立进程模式：阻塞运行直到 stop_flag 文件出现，然后淡出退出。

    主程序用同一个 exe 加 --splash 参数启动本进程，进程级隔离可彻底
    避开 splash GUI 线程与 pywebview GUI 线程的冲突（v4.9.8 实测踩坑）。
    """
    try:
        png = png_path or splash_resource_path()
        _log("standalone start: exe=%r file=%r png=%r ok=%s"
             % (sys.executable, __file__, png, os.path.isfile(png or "")))
        s = Splash(png, stop_flag=stop_flag_path)
        s._run()          # 直接跑（阻塞），_run 内部轮询 stop_flag 后淡出退出
    except Exception:
        pass
