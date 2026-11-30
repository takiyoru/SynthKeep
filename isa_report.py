"""CPU 指令集兼容性普查：统计 exe/dll 的代码段里各等级指令各有多少条。

等级从低到高：
  SSE2    —— x64 的强制基线，任何 x64 CPU 都有（不用管）
  SSE3/SSSE3/SSE4.1/SSE4.2 —— 2006-2008 年的扩展，酷睿2 之后才有
  AVX / AVX2 / FMA        —— 2011/2013 年，Sandy/Ivy/Haswell 之后
  AVX-512                 —— 2017 年，且大量 CPU 至今不支持（Zen3 及更早、多数 Intel 消费级）

用法: python isa_report.py <文件> [更多文件 ...]
"""
import struct
import sys

from capstone import CS_ARCH_X86, CS_MODE_64, Cs

# 只出现在对应等级及以上的助记符
S = {
    "SSE3": {"movddup", "haddps", "haddpd", "hsubps", "hsubpd", "addsubps", "addsubpd",
             "lddqu", "movsldup", "movshdup"},
    "SSSE3": {"pshufb", "pmaddubsw", "phaddw", "phaddd", "phsubw", "phsubd",
              "pabsb", "pabsw", "pabsd", "palignr", "psignb", "psignw", "psignd"},
    "SSE4.1": {"ptest", "pmulld", "pmuldq", "pmovzxbw", "pmovzxbd", "pmovzxbq", "pmovzxwd",
               "pmovzxwq", "pmovzxdq", "pblendw", "pblendvb", "blendvps", "blendvpd",
               "roundps", "roundpd", "roundss", "roundsd", "dpps", "dppd", "extractps",
               "insertps", "movntdqa", "packusdw", "pminud", "pmaxud", "pminsb", "pmaxsb",
               "pminuw", "pmaxuw", "phminposuw", "mpsadbw"},
    "SSE4.2": {"pcmpistri", "pcmpistrm", "pcmpestri", "pcmpestrm", "pcmpgtq", "crc32"},
    "POPCNT": {"popcnt"},
    "LZCNT": {"lzcnt"},
    "BMI": {"andn", "bextr", "blsi", "blsr", "blsmsk", "bzhi", "mulx", "pdep", "pext",
            "rorx", "sarx", "shlx", "shrx"},
    "FMA": {"vfmadd132ps", "vfmadd213ps", "vfmadd231ps", "vfmadd132pd", "vfmadd213pd",
            "vfmadd231pd", "vfmadd132ss", "vfmadd213ss", "vfmadd231ss", "vfmadd132sd",
            "vfmadd213sd", "vfmadd231sd", "vfmsub132ps", "vfmsub213ps", "vfmsub231ps",
            "vfnmadd132ps", "vfnmadd213ps", "vfnmadd231ps", "vfmaddsub132ps", "vfmsubadd132ps"},
    "AVX512专用": {"vpternlogd", "vpternlogq", "vpbroadcastmb2q", "vpcompressd", "vpexpandd",
                   "vplzcntd", "vpopcntd", "vconflictd", "vscatterdps", "vgatherdps"},
    "RDRAND": {"rdrand", "rdseed"},
}

ORDER = ["SSE3", "SSSE3", "SSE4.1", "SSE4.2", "POPCNT", "LZCNT", "BMI",
         "AVX", "AVX2", "FMA", "AVX512", "RDRAND"]


def sections(path):
    raw = open(path, "rb").read()
    pe = struct.unpack_from("<I", raw, 0x3C)[0]
    nsec = struct.unpack_from("<H", raw, pe + 6)[0]
    optsz = struct.unpack_from("<H", raw, pe + 20)[0]
    base = pe + 24 + optsz
    out = []
    for i in range(nsec):
        o = base + i * 40
        name = raw[o:o + 8].rstrip(b"\0").decode("latin1")
        vsz, va, rsz, rptr = struct.unpack_from("<IIII", raw, o + 8)
        out.append((name, va, vsz, rptr, rsz))
    return raw, out


def classify(mnem, op_str):
    """返回该指令需要的最高指令集等级；SSE2 返回 None（基线，忽略）。"""
    if "zmm" in op_str:
        return "AVX512"
    for lvl, names in S.items():
        if mnem in names:
            return "AVX512" if lvl == "AVX512专用" else lvl
    if mnem.startswith("v") and ("xmm" in op_str or "ymm" in op_str or "zmm" in op_str):
        # 只有带向量寄存器的 v* 才是 VEX 编码（verw/verr 这类老指令也以 v 开头，排除掉）
        if "ymm" in op_str:
            # vp* 且操作 ymm 整数 → AVX2；标量/浮点 v* → AVX
            if mnem.startswith("vp") and not mnem.startswith(("vperm2f", "vpermilp")):
                return "AVX2"
            if mnem in ("vpermd", "vpermps", "vpbroadcastb", "vpbroadcastw",
                        "vpbroadcastd", "vpbroadcastq", "vpgatherdd", "vgatherdpd"):
                return "AVX2"
            return "AVX"
        if mnem.startswith("vp"):
            # 128 位整数 vp* 属于 AVX（VEX 编码，非 AVX2）
            return "AVX"
        return "AVX"
    return None


def main():
    if len(sys.argv) < 2:
        print("用法: python isa_report.py <文件> [更多文件 ...]")
        return 2
    for path in sys.argv[1:]:
        raw, secs = sections(path)
        md = Cs(CS_ARCH_X86, CS_MODE_64)
        md.skipdata = True
        counts = {k: 0 for k in ORDER}
        total = 0
        samples = {}
        for name, va, vsz, rptr, rsz in secs:
            if name not in (".text", "CODE"):
                continue
            for ins in md.disasm(raw[rptr:rptr + rsz], va):
                total += 1
                lvl = classify(ins.mnemonic, ins.op_str)
                if lvl:
                    counts[lvl] += 1
                    if lvl not in samples:
                        samples[lvl] = "%08x  %s %s" % (ins.address, ins.mnemonic, ins.op_str)
        print("=" * 74)
        print("%s   代码指令 %d 条" % (path.split("\\")[-1].split("/")[-1], total))
        if not any(counts.values()):
            print("  -> 全部为基线指令（SSE2 及以下），任何 x64 CPU 都能跑")
            continue
        for k in ORDER:
            if counts[k]:
                print("  %-9s %7d 条   例: %s" % (k, counts[k], samples[k]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
