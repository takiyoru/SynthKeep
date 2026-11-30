# -*- coding: utf-8 -*-
"""v2.0.9 手柄服务：Windows 原生 XInput + WinMM 只读轮询。

为什么不用 SDL / pygame：
  实测（本机 DualSense 蓝牙 + 飞智黑武士3 2.4G）SDL_GameController 打开
  DualSense 后 1~2 秒内设备就被挤下线——HIDAPI 驱动与 Windows 蓝牙栈冲突。
  而 XInputGetState / joyGetPosEx 是**纯只读**轮询，不打开设备，实测 8 秒
  两只手柄全程稳定，且零第三方依赖、打包体积更小。

覆盖范围：
  - XInput  ：Xbox 类手柄（飞智黑武士3 等），标准按钮位映射
  - WinMM   ：HID / DInput 设备（DualSense 蓝牙等），按 DualShock 布局映射
"""
import ctypes
import json
import os
import threading
import time
from ctypes import wintypes

# ---------------- 参数 ----------------
# 死区均相对「动态基线」计算，而非绝对 0。
# 原因：部分国产手柄（如飞智）XInput 静止时报告 lx=-32767 这类极端值，
# 固定死区会一直误判为「摇杆推到最左」，必须用它自己的静止值当中心。
DEADZONE_XI = 11000        # XInput 摇杆死区（相对基线）
DEADZONE_MM = 8000         # WinMM 摇杆死区（相对基线）
REPEAT_SEC = 0.16          # 按住方向连发间隔
POLL_SEC = 0.016           # 有手柄时轮询间隔
IDLE_POLL_SEC = 0.2        # 无手柄时降频
RESCAN_SEC = 1.5           # 重新枚举设备间隔

# ---------------- XInput ----------------
XINPUT_BUTTONS = {
    0x0001: "UP", 0x0002: "DOWN", 0x0004: "LEFT", 0x0008: "RIGHT",
    0x0010: "START", 0x0020: "BACK",
    0x0040: "LSTICK", 0x0080: "RSTICK",
    0x0100: "LB", 0x0200: "RB",
    0x1000: "A", 0x2000: "B", 0x4000: "X", 0x8000: "Y",
}


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", wintypes.BYTE),
        ("bRightTrigger", wintypes.BYTE),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", XINPUT_GAMEPAD)]


def _load_xinput():
    for name in ("XInput1_4.dll", "XInput1_3.dll", "XInput9_1_0.dll"):
        try:
            lib = ctypes.WinDLL(name)
            lib.XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_STATE)]
            lib.XInputGetState.restype = wintypes.DWORD
            return lib
        except OSError:
            continue
    return None


# ---------------- WinMM ----------------
class JOYCAPS(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
        ("szPname", wintypes.WCHAR * 32),
        ("wXmin", wintypes.UINT), ("wXmax", wintypes.UINT),
        ("wYmin", wintypes.UINT), ("wYmax", wintypes.UINT),
        ("wZmin", wintypes.UINT), ("wZmax", wintypes.UINT),
        ("wNumButtons", wintypes.UINT),
        ("wPeriodMin", wintypes.UINT), ("wPeriodMax", wintypes.UINT),
        ("wRmin", wintypes.UINT), ("wRmax", wintypes.UINT),
        ("wUmin", wintypes.UINT), ("wUmax", wintypes.UINT),
        ("wVmin", wintypes.UINT), ("wVmax", wintypes.UINT),
        ("wCaps", wintypes.UINT), ("wMaxAxes", wintypes.UINT),
        ("wNumAxes", wintypes.UINT), ("wMaxButtons", wintypes.UINT),
        ("szRegKey", wintypes.WCHAR * 32), ("szOEMVxD", wintypes.WCHAR * 260),
    ]


class JOYINFOEX(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("dwXpos", wintypes.DWORD), ("dwYpos", wintypes.DWORD),
        ("dwZpos", wintypes.DWORD), ("dwRpos", wintypes.DWORD),
        ("dwUpos", wintypes.DWORD), ("dwVpos", wintypes.DWORD),
        ("dwButtons", wintypes.DWORD), ("dwButtonNumber", wintypes.DWORD),
        ("dwPOV", wintypes.DWORD),
        ("dwReserved1", wintypes.DWORD), ("dwReserved2", wintypes.DWORD),
    ]


# DualShock / DualSense 在 Windows DInput 下的按钮位（bit index, 0 起）
# 1=□ 2=× 3=○ 4=△ 5=L1 6=R1 7=L2 8=R2 9=Share 10=Options 11=L3 12=R3 13=PS 14=Pad
# 映射到 Xbox 语义：× -> A(确认)、○ -> B(返回)
WINMM_BUTTONS = {
    0: "X",        # □
    1: "A",        # ×
    2: "B",        # ○
    3: "Y",        # △
    4: "LB",       # L1
    5: "RB",       # R1
    6: "LT",       # L2
    7: "RT",       # R2
    8: "BACK",     # Share
    9: "START",    # Options
    10: "LSTICK",  # L3
    11: "RSTICK",  # R3
    12: "GUIDE",   # PS
    13: "GUIDE",   # Touchpad
}


def _load_winmm():
    try:
        lib = ctypes.WinDLL("winmm.dll")
        lib.joyGetDevCapsW.argtypes = [wintypes.UINT, ctypes.POINTER(JOYCAPS), wintypes.UINT]
        lib.joyGetDevCapsW.restype = wintypes.UINT
        lib.joyGetPosEx.argtypes = [wintypes.UINT, ctypes.POINTER(JOYINFOEX)]
        lib.joyGetPosEx.restype = wintypes.UINT
        lib.joyGetNumDevs.restype = wintypes.UINT
        return lib
    except OSError:
        return None


class GamepadService:
    """后台线程轮询 XInput + WinMM，把按钮/方向事件以回调形式推送。"""

    def __init__(self, emit=None):
        self._emit_cb = emit
        self.ok = False
        self.ready = False
        self.names = []
        self.error = ""
        self._states = {}        # src -> {prev:set, dir, last_repeat}
        self._mm_devs = []       # [(id, num_buttons, label)] 缓存，避免每帧枚举
        self._count = 0
        self._kinds = []         # 已连接手柄的类型集合：xbox / playstation
        self._lock = threading.Lock()
        self._stop = False
        self._thread = None
        self._log_path = None
        self.counters = {"button": 0, "nav": 0, "connect": 0}
        self._xi = None
        self._mm = None

    # ---------- 对外 ----------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="gamepad")
        self._thread.start()

    def stop(self):
        self._stop = True

    def set_log(self, path):
        self._log_path = str(path) if path else None

    def status(self):
        with self._lock:
            return {
                "ok": self.ok,
                "ready": self.ready,
                "count": self._count,
                "names": list(self.names),
                "kinds": list(self._kinds),
                "error": self.error,
                "counters": dict(self.counters),
            }

    # ---------- 内部 ----------
    def _emit(self, payload):
        t = payload.get("type")
        if t in self.counters:
            self.counters[t] += 1
        self._log_event(payload)
        if not self._emit_cb:
            return
        try:
            self._emit_cb(payload)
        except Exception:
            pass

    def _log_event(self, payload):
        if not self._log_path:
            return
        try:
            line = time.strftime("%H:%M:%S") + " " + json.dumps(payload, ensure_ascii=False) + "\n"
            if os.path.exists(self._log_path) and os.path.getsize(self._log_path) > 200_000:
                with open(self._log_path, "w", encoding="utf-8"):
                    pass
            with open(self._log_path, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

    def _init(self):
        self._xi = _load_xinput()
        self._mm = _load_winmm()
        if not self._xi and not self._mm:
            self.error = "XInput 与 WinMM 均不可用"
            return False
        self.ok = True
        return True

    def _rescan_devices(self):
        """重新枚举 WinMM 设备（每 1.5 秒一次，缓存 caps 供每帧读取）。"""
        devs = []
        if self._mm:
            try:
                total = int(self._mm.joyGetNumDevs())
            except Exception:
                total = 0
            for i in range(total):
                caps = JOYCAPS()
                try:
                    if self._mm.joyGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) != 0:
                        continue
                except Exception:
                    continue
                nb = int(caps.wNumButtons)
                if nb <= 0:
                    continue
                # v2.0.13：这里先全部收下，是否跳过 <12 键的「XInput DInput 影子」
                # 放到 _read_all 里按「当前有没有 XInput 设备」动态判断——
                # 否则只有 PS 手柄的机器（尤其 10 键老手柄）会被一刀切掉。
                label = "PlayStation 手柄" if nb >= 13 else "手柄"
                devs.append((i, nb, f"{label}（{nb} 键）"))
        self._mm_devs = devs

    def _read_all(self):
        """读取一次全部手柄的实时状态。"""
        pads = []
        # XInput
        if self._xi:
            for slot in range(4):
                st = XINPUT_STATE()
                try:
                    if self._xi.XInputGetState(slot, ctypes.byref(st)) != 0:
                        continue
                except Exception:
                    continue
                g = st.Gamepad
                pressed = set()
                for mask, name in XINPUT_BUTTONS.items():
                    if g.wButtons & mask:
                        pressed.add(name)
                pads.append({
                    "src": f"xi{slot}",
                    "name": f"Xbox 手柄 {slot + 1}",
                    "kind": "xbox",
                    "pressed": pressed,
                    "lx": int(g.sThumbLX),
                    "ly": int(g.sThumbLY),
                    "dead": DEADZONE_XI,
                    "raw": f"0x{g.wButtons:04X}",
                })
        # WinMM：已有 XInput 设备时，跳过 <12 键设备（那是 Xbox 手柄在 DInput
        # 下的影子，同一次按键会重复触发）；没有 XInput 设备时全收，保证
        # 只接 PS/杂牌手柄的机器也能用。
        has_xi = len(pads) > 0
        if self._mm:
            for (dev_id, nb, label) in self._mm_devs:
                if has_xi and nb < 12:
                    continue
                info = JOYINFOEX()
                info.dwSize = ctypes.sizeof(info)
                info.dwFlags = 0xFF
                try:
                    if self._mm.joyGetPosEx(dev_id, ctypes.byref(info)) != 0:
                        continue
                except Exception:
                    continue
                pressed = set()
                mask = int(info.dwButtons)
                for bit, name in WINMM_BUTTONS.items():
                    if mask & (1 << bit):
                        pressed.add(name)
                pov = int(info.dwPOV)
                if pov != 0xFFFF:
                    ang = pov / 100.0
                    if ang >= 315 or ang < 45:
                        pressed.add("UP")
                    elif 45 <= ang < 135:
                        pressed.add("RIGHT")
                    elif 135 <= ang < 225:
                        pressed.add("DOWN")
                    elif 225 <= ang < 315:
                        pressed.add("LEFT")
                pads.append({
                    "src": f"mm{dev_id}",
                    "name": label,
                    "kind": "playstation",
                    "pressed": pressed,
                    "lx": int(info.dwXpos) - 32767,
                    "ly": int(info.dwYpos) - 32767,
                    "dead": DEADZONE_MM,
                    "raw": f"0x{mask:08X} pov={pov}",
                })
        return pads

    @staticmethod
    def _dir_of(pad, st):
        """方向判定：十字键优先，其次左摇杆（相对动态基线的偏移）。"""
        p = pad["pressed"]
        if "UP" in p:
            return "up"
        if "DOWN" in p:
            return "down"
        if "LEFT" in p:
            return "left"
        if "RIGHT" in p:
            return "right"

        lx, ly = pad["lx"], pad["ly"]
        base = st.get("base")
        if base is None:
            # 首次读到：以当前值作为静止中心（飞智等手柄静止值可能偏离 0 很远）
            st["base"] = (lx, ly)
            return None
        bx, by = base
        dx, dy = lx - bx, ly - by
        dead = pad["dead"]

        # 基线缓慢跟随静止漂移：只在偏差很小时更新，推着摇杆时不会跟着走
        if abs(dx) < dead and abs(dy) < dead:
            st["base"] = (bx * 0.97 + lx * 0.03, by * 0.97 + ly * 0.03)

        if dy < -dead:
            return "up"
        if dy > dead:
            return "down"
        if dx < -dead:
            return "left"
        if dx > dead:
            return "right"
        return None

    def _run(self):
        if not self._init():
            return
        self._rescan_devices()
        self.ready = True
        prev_names = []

        while not self._stop:
            pads = self._read_all()
            names = [p["name"] for p in pads]

            # 连接/断开事件
            if names != prev_names:
                prev_names = names
                kinds = []
                for p in pads:
                    k = p.get("kind", "xbox")
                    if k not in kinds:
                        kinds.append(k)
                with self._lock:
                    self.names = names
                    self._count = len(pads)
                    self._kinds = kinds
                if names:
                    self._emit({"type": "connect", "names": names, "kinds": kinds})
                else:
                    self._emit({"type": "disconnect"})

            alive = set()
            for p in pads:
                src = p["src"]
                alive.add(src)
                st = self._states.get(src)
                if st is None:
                    st = {"prev": set(), "dir": None, "last_repeat": 0.0, "base": None}
                    self._states[src] = st

                kind = p.get("kind", "xbox")
                pressed = p["pressed"]
                # 1) 按钮按下沿
                for name in (pressed - st["prev"]):
                    self._emit({"type": "button", "name": name, "kind": kind,
                                "raw": p.get("raw", "")})
                st["prev"] = set(pressed)

                # 2) 方向（含按住连发）
                d = self._dir_of(p, st)
                t = time.time()
                if d:
                    if d != st["dir"] or (t - st["last_repeat"]) >= REPEAT_SEC:
                        self._emit({"type": "nav", "dir": d, "kind": kind})
                        st["last_repeat"] = t
                st["dir"] = d

            # 清理已断开的设备状态
            for src in list(self._states):
                if src not in alive:
                    self._states.pop(src, None)
            if not pads:
                self._count = 0

            time.sleep(POLL_SEC)

            # 定期重扫设备列表（热插拔）
            if time.time() - getattr(self, "_last_scan_t", 0) > RESCAN_SEC:
                self._last_scan_t = time.time()
                try:
                    self._rescan_devices()
                except Exception:
                    pass


_service = None


def get_service():
    return _service


def create_service(emit):
    global _service
    if _service is None:
        _service = GamepadService(emit)
    return _service
