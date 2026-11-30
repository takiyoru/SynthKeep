"""组装发布目录并压缩。

用法（在 GameAdm_Source 下）：
    python make_release.py                      # 默认用 PyInstaller 产物 dist_release/SynthKeep
    python make_release.py --src nuitka_dist/main.dist   # 用 Nuitka(MSVC) 产物

前置：主程序产物目录、diag_pyi/SynthKeepCheck.exe
两种布局都支持：PyInstaller onedir（资源在 _internal/）与 Nuitka standalone（资源在根目录）。
"""
import argparse
import os
import shutil
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REL_ROOT = os.path.join(ROOT, "release_out")
REL = os.path.join(REL_ROOT, "SynthKeep")
ZIP = os.path.join(ROOT, "SynthKeep_v5.1_win64.zip")

EXTRA = [
    (os.path.join(HERE, "diag_pyi", "SynthKeepCheck.exe"), "SynthKeepCheck.exe"),
    (os.path.join(ROOT, "SynthKeepCheck.bat"), "SynthKeepCheck.bat"),
    (os.path.join(ROOT, "skcheck.ps1"), "skcheck.ps1"),
    (os.path.join(HERE, "docs", "使用说明.pdf"), "使用说明.pdf"),
]

COMMON_REQUIRED = ["SynthKeep.exe", "SynthKeepCheck.exe", "SynthKeepCheck.bat",
                   "skcheck.ps1", "使用说明.pdf"]
# 资源既可能在根目录（Nuitka），也可能在 _internal 下（PyInstaller onedir）
LAYOUT_REQUIRED = [
    ("web", "index.html"),
    ("web", "app.js"),
    ("web", "splash.png"),
    ("data", "hw_models.json"),
]


def exists_either(rel_root, *parts):
    for base in (rel_root, os.path.join(rel_root, "_internal")):
        if os.path.exists(os.path.join(base, *parts)):
            return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.join(HERE, "dist_release", "SynthKeep"))
    ap.add_argument("--no-zip", action="store_true")
    args = ap.parse_args()
    src = args.src if os.path.isabs(args.src) else os.path.join(HERE, args.src)

    if not os.path.isdir(src):
        raise SystemExit("找不到主程序产物目录: %s" % src)
    if os.path.isdir(REL_ROOT):
        shutil.rmtree(REL_ROOT)
    shutil.copytree(src, REL)
    for path, name in EXTRA:
        if not os.path.isfile(path):
            raise SystemExit("缺少附件: %s" % path)
        shutil.copy2(path, os.path.join(REL, name))

    for name in COMMON_REQUIRED:
        if not os.path.exists(os.path.join(REL, name)):
            raise SystemExit("发布目录缺少: %s" % name)
    for parts in LAYOUT_REQUIRED:
        if not exists_either(REL, *parts):
            raise SystemExit("发布目录缺少资源: %s" % os.path.join(*parts))
    if not exists_either(REL, "python313.dll"):
        raise SystemExit("发布目录缺少 python313.dll")
    if os.path.isdir(os.path.join(REL, "SynthKeep_Data")):
        raise SystemExit("发布目录里混进了 SynthKeep_Data，必须删掉再打包（会带走用户数据）")

    files = [os.path.relpath(os.path.join(r, f), REL) for r, _, fs in os.walk(REL) for f in fs]
    print("发布目录: %s（%d 个文件，%.1f MB）"
          % (REL, len(files),
             sum(os.path.getsize(os.path.join(REL, f)) for f in files) / 1024 / 1024))

    if args.no_zip:
        return
    if os.path.exists(ZIP):
        os.remove(ZIP)
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for rel in files:
            z.write(os.path.join(REL, rel), rel)
    print("压缩包:   %s（%.1f MB）" % (ZIP, os.path.getsize(ZIP) / 1024 / 1024))


if __name__ == "__main__":
    main()
