# -*- mode: python; coding: utf-8 -*-
"""拉取 Bangumi 全站游戏评分库，生成 data/bgm_games.json（软件自带基底数据库）。

数据源：api.bgm.tv/v0/subjects?type=4&sort=rank —— 有排名的约 11000 款游戏，
每条自带 rating.score（Bangumi 均分）/rating.total（评分人数）/tags（中文标签+票数）/
name_cn/date/platform/collection（收藏人数）/images（封面）。

只保留对「按社区共识挑游戏」有用的字段，省掉 summary 全文、infobox、eps 等，
控制体积到几 MB。分页并发拉取，失败页重试，输出带元信息。

用法：
    python build_bgm_db.py            # 全量
    python build_bgm_db.py --limit-pages 5   # 只拉前 5 页做测试
"""
import json
import sys
import time
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backend as b

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "data" / "bgm_games.json"
API = "https://api.bgm.tv/v0/subjects?type=4&sort=rank&limit=100&offset=%d"


def slim(s):
    """精简单条：只留挑游戏需要的字段。"""
    rating = s.get("rating") or {}
    coll = s.get("collection") or {}
    imgs = s.get("images") or {}
    tags = []
    for t in (s.get("tags") or [])[:16]:
        nm = str(t.get("name") or "").strip()
        if nm:
            tags.append([nm, int(t.get("count") or 0), int(t.get("total_count") or 0)])
    return {
        "id": s.get("id"),
        "name": str(s.get("name") or ""),
        "cn": str(s.get("name_cn") or ""),
        "score": float(rating.get("score") or 0),
        "votes": int(rating.get("total") or 0),
        "rank": int(rating.get("rank") or 0),
        "date": str(s.get("date") or ""),
        "platform": str(s.get("platform") or ""),
        "collect": int(coll.get("collect") or 0),
        "wish": int(coll.get("wish") or 0),
        "tags": tags,
        "cover": str(imgs.get("large") or imgs.get("grid") or ""),
    }


def fetch_page(off, tries=3):
    last = ""
    for i in range(tries):
        try:
            d = json.loads(b._http_text(API % off, timeout=25))
            return [slim(x) for x in (d.get("data") or [])], d.get("total") or 0, ""
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, str(e)[:80])
            time.sleep(1.2 * (i + 1))
    return [], 0, last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-pages", type=int, default=0)
    ap.add_argument("--workers", type=int, default=5)
    args = ap.parse_args()

    # 首页拿 total
    first, total, err = fetch_page(0)
    if err:
        print("首页拉取失败:", err)
        sys.exit(1)
    pages = (total + 99) // 100
    if args.limit_pages:
        pages = min(pages, args.limit_pages)
    print("总条目 %d，共 %d 页，并发 %d" % (total, pages, args.workers))

    results = {0: first}
    offsets = [i * 100 for i in range(1, pages)]
    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_page, off): off for off in offsets}
        for fut in as_completed(futs):
            off = futs[fut]
            arr, _, e = fut.result()
            done += 1
            if e:
                print("  页 %d 失败: %s" % (off // 100, e))
            else:
                results[off] = arr
            if done % 10 == 0 or done == len(offsets):
                print("  进度 %d/%d" % (done, len(offsets)))

    games = []
    for off in sorted(results):
        games.extend(results[off])
    # 去重（按 id）
    seen = set()
    uniq = []
    for g in games:
        if g["id"] and g["id"] in seen:
            continue
        seen.add(g["id"])
        uniq.append(g)
    uniq.sort(key=lambda x: (x.get("rank") or 999999))

    # 补充：热榜只覆盖有排名的热门游戏，冷门 galgame 大多不在其中。
    # 用活跃用户收藏里的内嵌 subject（自带 score 均分 + 中文标签）补齐，
    # 只收有均分的条目；这些条目的 votes 用 collection_total 近似，rank=0。
    if not args.limit_pages:
        known = {g["id"] for g in uniq}
        extras = {}
        users = ("yinli", "524630")
        def pull(user, off):
            try:
                u = "https://api.bgm.tv/v0/users/%s/collections?subject_type=4&limit=100&offset=%d" % (user, off)
                return json.loads(b._http_text(u, timeout=20)).get("data") or []
            except Exception:
                return []
        for user in users:
            first_arr = pull(user, 0)
            # 估算页数：从首条拿不到 total，直接用较大上限并并发
            offs = [i * 100 for i in range(1, 22)]
            arrays = [first_arr]
            with ThreadPoolExecutor(max_workers=args.workers) as ex:
                for arr in ex.map(lambda o: pull(user, o), offs):
                    arrays.append(arr)
            for arr in arrays:
                for it in arr:
                    sub = it.get("subject") or {}
                    sid = sub.get("id")
                    if not sid or sid in known or sid in extras:
                        continue
                    score = float(sub.get("score") or 0)
                    if score <= 0:
                        continue
                    tags = [[str(t.get("name") or ""), int(t.get("count") or 0), 0]
                            for t in (sub.get("tags") or [])[:16] if t.get("name")]
                    imgs = sub.get("images") or {}
                    extras[sid] = {
                        "id": sid, "name": str(sub.get("name") or ""),
                        "cn": str(sub.get("name_cn") or ""), "score": score,
                        "votes": 0, "rank": 0, "date": str(sub.get("date") or ""),
                        "platform": "", "collect": int(sub.get("collection_total") or 0),
                        "wish": 0, "tags": tags,
                        "cover": str(imgs.get("large") or imgs.get("grid") or ""),
                    }
            print("  %s 收藏补充后累计冷门 %d 款" % (user, len(extras)))
        uniq.extend(extras.values())
        uniq.sort(key=lambda x: (x.get("rank") or 999999, -x.get("score", 0)))

    out = {
        "version": 1,
        "source": "Bangumi API v0 /v0/subjects?type=4&sort=rank",
        "updated": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "total": len(uniq),
        "games": uniq,
    }
    OUT.parent.mkdir(exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT)
    sz = OUT.stat().st_size
    print("写出 %s：%d 款，%.2f MB" % (OUT, len(uniq), sz / 1024 / 1024))
    if uniq:
        top = [g for g in uniq if g["score"] >= 8 and g["votes"] >= 100]
        print("评分>=8 且投票>=100：%d 款" % len(top))


if __name__ == "__main__":
    main()
