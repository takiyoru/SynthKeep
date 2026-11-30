# -*- coding: utf-8 -*-
"""SynthKeep 环境检测工具（SynthKeepCheck）

用途：当 SynthKeep 在别人电脑上「双击没反应 / 打不开」时，把它放到
SynthKeep.exe 同一个文件夹里运行，逐项检查可能的原因，并生成一份可以
直接发给作者的报告。

检查项：
  1. Windows 版本 / 位数 / CPU / 内存 / 是否管理员
  2. WebView2 运行时、Edge、.NET Framework、VC++ 运行库
  3. 程序文件是否齐全（只拷了 exe 没拷整个文件夹是最常见的原因）
  4. 文件是否被标记「来自网络」、程序目录是否可写
  5. 实际启动一次 SynthKeep，观察进程是否存活
  6. 收集 SynthKeep 自己写下的启动日志
"""
import os
import sys
import time
import ctypes
import platform
import subprocess

HERE = os.path.dirname(os.path.abspath(sys.argv[0]))
APP = os.path.join(HERE, "SynthKeep.exe")
REPORT = os.path.join(os.path.expanduser("~"), "Desktop",
                      "SynthKeep诊断报告.txt")
TEMP = os.environ.get("TEMP") or os.path.expanduser("~")

lines = []
issues = []       # (严重程度, 描述, 建议)


def out(s=""):
    print(s, flush=True)
    lines.append(s)


def add(label, value, ok=None):
    mark = "" if ok is None else ("  [OK]" if ok else "  [X]")
    out("%-22s %s%s" % (label + "：", value, mark))


def problem(level, desc, fix):
    issues.append((level, desc, fix))


# ---------------- 系统信息 ----------------
def windows_info():
    try:
        v = sys.getwindowsversion()
        build = v.build
    except Exception:
        build = 0
    name = platform.system()
    rel = platform.release()
    ed = ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            for key in ("ProductName", "DisplayVersion"):
                try:
                    ed += str(winreg.QueryValueEx(k, key)[0] or "") + " "
                except OSError:
                    pass
    except Exception:
        pass
    bits = platform.architecture()[0]
    ed = ed.strip()
    # 微软的 ProductName 在新系统里仍写着 Windows 10，按 build 号纠正
    if build >= 22000:
        head = "Windows 11"
        ed = ed.replace("Windows 10", "Windows 11")
    else:
        head = ed if ed.startswith("Windows") else ("Windows 10" if build >= 10240 else "Windows")
    arch = os.environ.get("PROCESSOR_ARCHITECTURE", "")
    return ("%s（%s build %s, %s, %s）" % (head, ed or name, build, bits, arch),
            build, bits)


def cpu_name():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except Exception:
        return platform.processor() or "未知"


def mem_gb():
    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MS()
    m.dwLength = ctypes.sizeof(MS)
    try:
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return m.ullTotalPhys / (1024.0 ** 3)
    except Exception:
        pass
    return 0.0


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------- 运行依赖 ----------------
def _edge_clients():
    """返回 {产品名: 版本}（来自 EdgeUpdate 注册表）。"""
    found = {}
    try:
        import winreg
    except Exception:
        return found
    roots = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
             (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients")]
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
                            try:
                                pv = str(winreg.QueryValueEx(k, "pv")[0] or "")
                            except OSError:
                                pv = ""
                            if nm and pv and pv > found.get(nm, ""):
                                found[nm] = pv
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def webview2_version():
    """WebView2 运行时版本；未安装返回空串。"""
    best = ""
    for nm, pv in _edge_clients().items():
        if "webview2" in nm.lower() and pv > best:
            best = pv
    if best:
        return best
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


def edge_version():
    best = ""
    for nm, pv in _edge_clients().items():
        low = nm.lower()
        if "microsoft edge" in low and "webview" not in low and pv > best:
            best = pv
    return best


def dotnet_release():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full") as k:
            return int(winreg.QueryValueEx(k, "Release")[0])
    except Exception:
        return 0


def dotnet_name(rel):
    table = [(533320, "4.8.1"), (528040, "4.8"), (461808, "4.7.2"), (460798, "4.7"),
             (394802, "4.6.2"), (393295, "4.6")]
    for r, n in table:
        if rel >= r:
            return n
    return "低于 4.6 / 未安装" if rel else "未检测到"


def vcruntime_version():
    for dll in ("vcruntime140_1.dll", "vcruntime140.dll"):
        p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", dll)
        if os.path.isfile(p):
            return "%s 存在" % dll
    return "缺失"


# ---------------- 程序文件 ----------------
def check_files():
    rows = [
        ("SynthKeep.exe", True),
        ("python313.dll", True),
        ("vcruntime140.dll", True),
        ("web\\index.html", True),
        ("web\\splash.png", True),
        ("webview\\lib\\Microsoft.Web.WebView2.Core.dll", True),
        ("webview\\lib\\runtimes\\win-x64\\native\\WebView2Loader.dll", True),
        ("data\\hw_models.json", True),
        ("icon.ico", False),
    ]
    missing = []
    for rel, must in rows:
        p = os.path.join(HERE, rel)
        ok = os.path.isfile(p)
        if ok:
            add("  " + rel, "存在 (%.1f KB)" % (os.path.getsize(p) / 1024.0), True)
        else:
            add("  " + rel, "缺失", False)
            if must:
                missing.append(rel)
    return missing


def has_motw(path):
    """文件是否带「来自 Internet」标记（会触发 SmartScreen / 只读）。"""
    try:
        with open(path + ":Zone.Identifier", "rb"):
            return True
    except Exception:
        return False


def dir_writable():
    try:
        p = os.path.join(HERE, "_write_test.tmp")
        with open(p, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(p)
        return True
    except Exception:
        return False


# ---------------- 启动测试 ----------------
def _proc_running(name="SynthKeep.exe"):
    try:
        out_b = subprocess.check_output(["tasklist", "/FI", "IMAGENAME eq " + name],
                                        stderr=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return name.lower() in out_b.decode("mbcs", "ignore").lower()
    except Exception:
        return False


def try_launch(wait=10):
    if not os.path.isfile(APP):
        add("启动测试", "跳过（同目录没有 SynthKeep.exe）")
        return
    if _proc_running():
        add("启动测试", "跳过（SynthKeep 已经在运行）")
        return
    out("")
    out("即将启动一次 SynthKeep 做实测。若弹出「用户账户控制」，请点「是」。")
    elev = False
    try:
        proc = subprocess.Popen([APP])
    except OSError as e:
        if getattr(e, "winerror", None) == 740:      # 需要提权：用 runas 走 UAC
            elev = True
        else:
            add("启动测试", "无法启动：%s" % e, False)
            problem("严重", "程序无法被拉起：%s" % e,
                    "确认 exe 没有被杀毒软件隔离、路径不过长。")
            return
    except Exception as e:
        add("启动测试", "无法启动：%s" % e, False)
        return

    if elev:
        try:
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", APP, None, HERE, 1)
        except Exception as e:
            add("启动测试", "提权启动失败：%s" % e, False)
            return
        if rc <= 32:
            add("启动测试", "用户取消了 UAC 授权（返回 %s）" % rc, False)
            problem("提示", "启动时被 UAC 拦下",
                    "SynthKeep 需要管理员权限，弹窗时请点「是」；若公司电脑禁止提权，需要管理员放行。")
            return
        out("  已请求提权，等待程序起来…")
        deadline = time.time() + wait
        while time.time() < deadline:
            if _proc_running():
                add("启动测试", "进程已启动（提权成功）", True)
                return
            time.sleep(0.5)
        add("启动测试", "%.0f 秒内没看到进程" % wait, False)
        problem("严重", "提权后仍未出现进程",
                "可能是缺少 WebView2 运行时或程序文件不全，见下方日志。")
        return

    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.3)
    code = proc.poll()
    if code is None:
        add("启动测试", "进程存活（%.0f 秒内未退出）" % wait, True)
        out("  → 看起来能启动。若界面上仍看不到窗口，检查是否被最小化到托盘。")
    else:
        add("启动测试", "进程已退出，返回码 %s" % code, False)
        problem("严重", "启动后进程立刻退出（返回码 %s）" % code,
                "通常是缺少 WebView2 运行时，或程序文件不完整；请看下面日志段。")


def tail(path, n=15):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-n:]).rstrip()
    except Exception:
        return ""


# ---------------- 主流程 ----------------
def main():
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:
            pass
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    out("=" * 66)
    out(" SynthKeep 环境检测")
    out(" 生成时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    out(" 检测工具位置：%s" % HERE)
    out("=" * 66)

    out("")
    out("【一、系统】")
    win, build, bits = windows_info()
    add("Windows", win)
    add("CPU", cpu_name())
    mem = mem_gb()
    add("内存", "%.1f GB" % mem if mem else "读取失败")
    admin = is_admin()
    add("当前权限", "管理员" if admin else "普通用户")
    if "32bit" in bits:
        problem("严重", "系统是 32 位 Windows",
                "SynthKeep 是 64 位程序，32 位系统无法运行，需要 64 位 Windows 10/11。")
    if build and build < 17763:
        problem("提示", "Windows 版本较旧（build %s）" % build,
                "Windows 10 1809 以下的系统兼容性较差，建议先更新系统。")

    out("")
    out("【二、运行依赖】")
    wv = webview2_version()
    add("WebView2 运行时", wv if wv else "未安装", bool(wv))
    if not wv:
        problem("严重", "缺少 Microsoft Edge WebView2 运行时",
                "去 https://developer.microsoft.com/microsoft-edge/webview2/ 下载 "
                "「Evergreen Bootstrapper」安装后重试。这是 Win10「双击没反应」最常见的原因。")
    ev = edge_version()
    add("Microsoft Edge", ev if ev else "未检测到（不影响启动）")
    drel = dotnet_release()
    add(".NET Framework", "%s（Release %s）" % (dotnet_name(drel), drel or "-"),
        drel >= 528040)
    if 0 < drel < 528040:
        problem("提示", ".NET Framework 版本偏低（%s）" % dotnet_name(drel),
                "不影响主界面，但「桌面歌词透明效果」可能失效；装 .NET Framework 4.8 即可。")
    add("VC++ 运行库", vcruntime_version(),
        vcruntime_version() != "缺失")

    out("")
    out("【三、程序文件】")
    out("  程序目录：%s" % HERE)
    beside = os.path.isfile(APP)
    if not beside:
        out("  [注意] 检测工具没有和 SynthKeep.exe 放在同一个文件夹里。")
        out("         请把 SynthKeepCheck.exe 复制到 SynthKeep.exe 旁边再运行，")
        out("         否则文件完整性、启动测试这两项查不了。")
    missing = check_files()
    if missing and beside:
        problem("严重", "程序文件不完整，缺少：%s" % "、".join(missing),
                "请把下载的压缩包整个解压后再运行，不要只把 SynthKeep.exe 单独拷出来。")
    elif missing and not beside:
        out("  [提示] 上面这些「缺失」是因为工具没放在程序目录里，不代表程序有问题。")
    if os.path.isfile(APP) and has_motw(APP):
        add("来自网络标记", "有（可能被 SmartScreen 拦截）", False)
        problem("提示", "SynthKeep.exe 带「来自网络」标记",
                "右键 SynthKeep.exe → 属性 → 勾选/点击「解除锁定」→ 确定，再打开。")
    else:
        add("来自网络标记", "无")
    if len(HERE) > 100:
        add("路径长度", "%d 个字符（偏长）" % len(HERE), False)
        problem("提示", "程序路径过长（%d 字符）" % len(HERE),
                "建议挪到较短路径下，例如 D:////Games////SynthKeep，避免文件读不到。")
    else:
        add("路径长度", "%d 个字符" % len(HERE), True)
    try:
        HERE.encode("ascii")
    except Exception:
        add("路径含中文", "是（一般不影响的）")
    wr = dir_writable()
    add("程序目录可写", "可以" if wr else "不可写（数据存不下来）", wr)
    if not wr:
        problem("严重", "程序所在目录没有写入权限",
                "不要把程序放在 C:\\Program Files 等受保护目录；换到桌面或 D 盘再解压。")
    data_dir = os.path.join(HERE, "SynthKeep_Data")
    add("数据目录", "已存在" if os.path.isdir(data_dir) else "尚未创建（首次运行会建）")

    out("")
    out("【四、启动日志】")
    for name in ("synthkeep_start.log", "synthkeep_splash.log"):
        p = os.path.join(TEMP, name)
        txt = tail(p)
        if txt:
            out("  --- %s（最后若干行）---" % name)
            for ln in txt.splitlines():
                out("  " + ln)
        else:
            out("  %s：无（说明程序可能根本没运行到写日志那一步）" % name)

    try_launch()

    out("")
    out("【五、结论】")
    if not issues:
        out("  [OK] 没有发现明显问题。")
        out("  若仍然打不开，请把本报告发给作者，并描述具体表现（有没有弹窗 / 卡在哪一步）。")
    else:
        out("  发现 %d 个可能原因：" % len(issues))
        for i, (lvl, desc, fix) in enumerate(issues, 1):
            out("  %d) [%s] %s" % (i, lvl, desc))
            out("     建议：%s" % fix)

    out("")
    out("=" * 66)
    out(" 报告已保存到：%s" % REPORT)

    try:
        os.makedirs(os.path.dirname(REPORT), exist_ok=True)
        with open(REPORT, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:
        print("写报告失败：%s" % e)

    if not os.environ.get("SKCHECK_NO_OPEN"):
        try:
            os.startfile(REPORT)
        except Exception:
            pass

    print("")
    try:
        input("按回车键关闭…")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        try:
            input("检测过程出错，按回车关闭…")
        except Exception:
            pass
