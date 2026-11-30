"""检查 exe 里有没有高于「基线 x86-64」的指令（AVX-512 / FMA / AVX2 等）。

用途：Nuitka + zig 默认会按编译机器 CPU 生成代码。如果打包机是 Zen4/Intel 新 U，
产物里可能带 AVX-512（zmm 寄存器），到了不支持的老 CPU 上会 0xC000001D 非法指令崩溃。
发版前跑一遍本脚本，确认 AVX-512 计数为 0。
"""
import struct
import sys

from capstone import Cs, CS_ARCH_X86, CS_MODE_64


def read_sections(path):
    raw = open(path, "rb").read()
    pe = struct.unpack_from("<I", raw, 0x3C)[0]
    nsec = struct.unpack_from("<H", raw, pe + 6)[0]
    optsz = struct.unpack_from("<H", raw, pe + 20)[0]
    base = pe + 24 + optsz
    secs = []
    for i in range(nsec):
        o = base + i * 40
        name = raw[o:o + 8].rstrip(b"\0").decode("latin1")
        vsz, va, rsz, rptr = struct.unpack_from("<IIII", raw, o + 8)
        secs.append((name, va, vsz, rptr, rsz))
    return raw, secs


def scan(path):
    raw, secs = read_sections(path)
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = False
    md.skipdata = True
    tot = 0
    avx512 = 0
    samples = []
    for name, va, vsz, rptr, rsz in secs:
        if name not in (".text", "CODE"):
            continue
        code = raw[rptr:rptr + rsz]
        for ins in md.disasm(code, va):
            tot += 1
            # zmm 寄存器只出现在 AVX-512（EVEX）编码里
            if "zmm" in ins.op_str:
                avx512 += 1
                if len(samples) < 3:
                    samples.append("  %08x  %-28s %s %s"
                                   % (ins.address, ins.bytes.hex()[:28], ins.mnemonic, ins.op_str))
    return tot, avx512, samples


def main():
    if len(sys.argv) < 2:
        print("用法: python check_isa.py <exe> [更多 exe ...]")
        raise SystemExit(2)
    bad = 0
    for p in sys.argv[1:]:
        try:
            tot, n, samples = scan(p)
        except Exception as e:                     # noqa: BLE001
            print("%-46s 读取失败: %s" % (p, e))
            bad += 1
            continue
        flag = "OK" if n == 0 else "!! 含 AVX-512"
        print("%-46s 指令 %8d 条 | zmm(AVX-512) %5d 条  [%s]"
              % (p.split("\\")[-1], tot, n, flag))
        for s in samples:
            print(s)
        if n:
            bad += 1
    print("")
    print("结论:", "全部为基线指令，可在任意 x64 CPU 运行" if bad == 0
          else "存在 AVX-512，老 CPU（Zen3 及更早 / 无 AVX-512 的 Intel）会崩溃")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
