# -*- coding: utf-8 -*-
"""v3.14 数据修复：纠正 PotatoVN 导入导致的续作串味 + 开发商分组重复 + 工具 exe 误导入。

用法：
    python fix_library_meta.py            # dry-run，只打印提案，不改数据
    python fix_library_meta.py --apply     # 实际写入（自动备份 library.json）

修复逻辑：
1. 续作串味：exe 所在目录名（用户自己建的文件夹，最可信）与库里的 name 不一致时，
   用目录名重新解析 Bangumi/VNDB。仅当拿到不同的 bgm_id 或更贴切的原名时才更新
   name / name_orig / bgm_id / bgm_rating / summary / developer，封面缺失时补下。
2. 开发商去重：把 ALICESOFT / Alice Soft / Alicesoft 这类别名归一，合并分组。
3. 工具 exe：只列出清单（OpenSaveFolder.exe / エンジン設定.exe 等），不自动删除。
"""
import sys
import json
import shutil
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backend  # noqa: E402

DB = HERE.parent / "SynthKeep" / "SynthKeep_Data" / "library.json"
TOOL_EXES = ("opensavefolder", "filechecker", "filecheck", "エンジン設定",
             "ファイル破損", "bootmenu", "alpharomdie", "filecheck")


def exe_parts(g):
    p = str(g.get("exe", "")).replace("/", "\\").split("\\")
    return (p[-2] if len(p) >= 2 else "", p[-1] if p else "")


def main(apply=False):
    db = json.loads(DB.read_text(encoding="utf-8"))
    games = db["games"]
    fixes = []
    tool_list = []
    # 备份/补丁/免CD 目录不是游戏本体名，不能用它重查
    SKIP_DIRS = ("备份", "免cd", "补丁", "backup", "crack", "patch", "汉化补丁")

    candidates = []
    for g in games:
        exedir, exeexe = exe_parts(g)
        if not exedir:
            continue
        if any(k in exeexe.lower() for k in TOOL_EXES):
            tool_list.append((g["id"], g.get("name", ""), exedir, exeexe))
        if backend._norm_name(exedir) == backend._norm_name(g.get("name", "")):
            continue
        if len(exedir) < 3 or any(k in exedir.lower() for k in SKIP_DIRS):
            continue
        if not any('\u4e00' <= c <= '\u9fff' or '\u3040' <= c <= '\u30ff' for c in exedir):
            continue
        candidates.append((g, exedir, exeexe))

    from concurrent.futures import ThreadPoolExecutor
    def resolve(item):
        g, exedir, exeexe = item
        try:
            return g, exedir, exeexe, backend._resolve_game_meta(exedir, "", g.get("exe", ""), timeout=10)
        except Exception:
            return g, exedir, exeexe, {}

    resolved = list(ThreadPoolExecutor(max_workers=6).map(resolve, candidates))

    for g, exedir, exeexe, r in resolved:
        old = (g.get("name"), g.get("name_orig"), g.get("bgm_id"))
        if not r:
            continue
        new_id = r.get("bgm_id") or ""
        new_cn = r.get("name_cn") or ""
        new_orig = r.get("name_orig") or ""
        # 判定是否值得更新：拿到新的 bgm_id，或原名/中文名与目录名更贴近
        changed = (new_id and new_id != old[2]) or \
                  (new_orig and backend._norm_name(new_orig) != backend._norm_name(old[1] or ""))
        if not changed:
            continue
        fixes.append({
            "id": g["id"], "exedir": exedir, "exe": exeexe,
            "old_name": old[0], "old_orig": old[1], "old_bgm": old[2],
            "new_name": new_cn or exedir, "new_orig": new_orig,
            "new_bgm": new_id, "has_cover": bool(r.get("cover")),
            "summary": bool(r.get("summary")), "developer": r.get("developer") or "",
            "rating": r.get("rating"), "_result": r,
        })

    print("=== 续作串味修复提案：%d 条 ===" % len(fixes))
    for f in fixes:
        print("  [%s] dir=%s" % (f["id"], f["exedir"]))
        print("     name: %r -> %r" % (f["old_name"], f["new_name"]))
        print("     orig: %r -> %r" % (f["old_orig"], f["new_orig"]))
        print("     bgm : %s -> %s  cover=%s summary=%s rating=%s" %
              (f["old_bgm"], f["new_bgm"], f["has_cover"], f["summary"], f["rating"]))
    print("\n=== 工具 exe 误导入清单：%d 条（不自动删）===" % len(tool_list))
    for t in tool_list:
        print("  [%s] %s | dir=%s | exe=%s" % t)

    # 开发商去重预览
    dev_delta = {}
    for g in games:
        d = (g.get("developer") or "").strip()
        n = backend._normalize_developer(d)
        if d and n != d:
            dev_delta[d] = dev_delta.get(d, 0) + 1
    print("\n=== 开发商归一化：%d 种写法待合并 ===" % len(dev_delta))
    for d, c in sorted(dev_delta.items(), key=lambda x: -x[1]):
        print("  %r x%d -> %r" % (d, c, backend._normalize_developer(d)))

    if not apply:
        print("\n[DRY-RUN] 未做任何修改。加 --apply 实际写入。")
        return

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = DB.with_name("library.json.backup-fixmeta-" + stamp)
    shutil.copy2(DB, backup)
    print("\n已备份 ->", backup.name)

    # 写入续作修复
    byid = {g["id"]: g for g in games}
    n = 0
    for f in fixes:
        g = byid[f["id"]]
        r = f["_result"]
        if f["new_name"]:
            g["name"] = f["new_name"]
        if f["new_orig"]:
            g["name_orig"] = f["new_orig"]
        # 只在拿到明确的新条目 id 时才覆盖，绝不因为重查失败而清空已有 bgm_id
        if f["new_bgm"]:
            g["bgm_id"] = f["new_bgm"]
            g["bgm_url"] = r.get("bgm_url") or ""
            if r.get("rating") is not None:
                g["bgm_rating"] = r["rating"]
        if r.get("summary"):
            g["summary"] = r["summary"]
        if r.get("developer"):
            g["developer"] = backend._normalize_developer(r["developer"])
        n += 1
    print("已修正 %d 条续作资料" % n)

    # 开发商归一化（全库）
    nd = 0
    for g in games:
        d = (g.get("developer") or "").strip()
        if d:
            g["developer"] = backend._normalize_developer(d)
            nd += 1
    print("已归一化 %d 条开发商" % nd)

    # 合并重复开发商分组：同一 parent 下、归一化后同名的组归为一个
    groups = db["groups"]
    merged = 0
    by_parent_norm = {}
    dups = []
    for gp in list(groups):
        if gp.get("is_tag"):
            continue
        parent = gp.get("parent_id") or ""
        k = (parent, backend._normalize_developer((gp.get("name") or "").strip()))
        if k in by_parent_norm:
            dups.append((gp, by_parent_norm[k]))
        else:
            by_parent_norm[k] = gp
    for gp, canon in dups:
        for g in games:
            if g.get("group_id") == gp["id"]:
                g["group_id"] = canon["id"]
        # 若有子分组挂在待删组下，改挂到规范组
        for child in groups:
            if child.get("parent_id") == gp["id"]:
                child["parent_id"] = canon["id"]
        groups.remove(gp)
        merged += 1
    print("已合并 %d 个重复分组" % merged)

    DB.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已写入", DB.name)


if __name__ == "__main__":
    main(apply="--apply" in sys.argv)
