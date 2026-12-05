# -*- coding: utf-8 -*-
"""构建 SynthKeep 本地资料库（VNDB → SQLite）。

只取「身份识别 + 基础字段」需要的数据：标题 / 别名 / 发售日 / 评分 / 开发商 /
标签 / 外链 / 封面 URL。**不下载封面图片**，图片仍由客户端按需联网取。

用法：
    python tools/build_meta_db.py                 # 全量（约 320 页，约 10 分钟）
    python tools/build_meta_db.py --limit 500     # 抽 500 条做冒烟
    python tools/build_meta_db.py --no-tags       # 跳过标签名表

输出：
    tools/out/synthkeep-meta.sqlite        未压缩数据库
    tools/out/synthkeep-meta.sqlite.gz     发布用压缩包（gzip，Python 标准库即可解压）

数据许可：VNDB 数据为 ODbL 1.0 + DbCL，本脚本产出的衍生库同样按 ODbL 发布。
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.vndb.org/kana/vn"
TAGS_URL = "https://vndb.org/api/tags.json.gz"
UA = "SynthKeep-MetaDB-Builder/1.0 (+https://github.com/takiyoru/SynthKeep)"
FIELDS = ",".join([
    "title", "alttitle", "olang", "released", "rating", "average", "votecount",
    "length_minutes", "image.url", "aliases",
    "titles{lang,title,latin,official,main}",
    "developers{id,name}",
    "tags{id,rating,spoiler}",
    "extlinks{url,label}",
])
ROOT = Path(__file__).resolve().parent
RAW = ROOT / "out" / "vn_raw.jsonl"
OUT_DB = ROOT / "out" / "synthkeep-meta.sqlite"
OUT_GZ = ROOT / "out" / "synthkeep-meta.sqlite.gz"
SCHEMA_VERSION = 1

_PUNCT = re.compile(r"[\s\-—–_~～:：·・！!\"'“”‘’（）()\[\]【】《》〈〉、,，.。/\\|+＋]+")


def norm(s: str) -> str:
    """与后端 _title_norm 完全同口径：NFKC → 小写 → 去空格标点，保留字母数字 / 汉字 / +。"""
    try:
        s = unicodedata.normalize("NFKC", str(s or ""))
    except Exception:
        s = str(s or "")
    s = s.lower().replace("＋", "+")
    return re.sub(r"[^\w\u4e00-\u9fff+]", "", s)


def _request(url: str, body: dict | None, timeout=40) -> bytes:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json, */*"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code} {url} {detail}") from exc


def fetch_page(page: int, results=100, retries=4) -> dict:
    body = {"filters": [], "fields": FIELDS, "sort": "id", "reverse": False,
            "results": results, "page": page}
    delay = 3
    for attempt in range(retries):
        try:
            return json.loads(_request(API, body))
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(delay)
            delay *= 2
    raise RuntimeError("unreachable")


def collect(limit: int = 0, pause: float = 1.55) -> int:
    """按 id 升序抓取；已抓过的页写在 jsonl 里，可断点续跑。"""
    RAW.parent.mkdir(parents=True, exist_ok=True)
    seen = 0
    done_pages = set()
    if RAW.exists():
        with RAW.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                seen += 1
                done_pages.add(int(row.get("_page") or 0))
        print(f"[续跑] 已有 {seen} 条 / {len(done_pages)} 页")
    if limit and seen >= limit:
        return seen
    page = max(done_pages) + 1 if done_pages else 1
    with RAW.open("a", encoding="utf-8") as out:
        while True:
            if limit and seen >= limit:
                break
            data = fetch_page(page)
            rows = data.get("results") or []
            for row in rows:
                out.write(json.dumps(dict(row, _page=page), ensure_ascii=False) + "\n")
            out.flush()
            seen += len(rows)
            print(f"[抓取] page={page} 本页 {len(rows)} 条，累计 {seen}", flush=True)
            if not rows or not data.get("more"):
                break
            page += 1
            time.sleep(pause)
    return seen


def fetch_tags():
    try:
        raw = gzip.decompress(_request(TAGS_URL, None, timeout=60))
        return json.loads(raw)
    except Exception as exc:
        print(f"[标签] 拉取失败（不影响主体）：{exc}")
        return []


def build(tags: list, limit: int = 0) -> dict:
    OUT_DB.parent.mkdir(parents=True, exist_ok=True)
    if OUT_DB.exists():
        OUT_DB.unlink()
    con = sqlite3.connect(OUT_DB)
    cur = con.cursor()
    cur.executescript("""
      PRAGMA journal_mode=OFF;
      PRAGMA synchronous=OFF;
      CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
      CREATE TABLE work(
        id TEXT PRIMARY KEY, title TEXT, alttitle TEXT, olang TEXT, released TEXT,
        rating REAL, average REAL, votecount INTEGER, length_minutes INTEGER,
        image_url TEXT, developer TEXT, developers_json TEXT
      );
      CREATE TABLE work_title(
        work_id TEXT, lang TEXT, title TEXT, latin TEXT,
        official INTEGER, main INTEGER, alias INTEGER, norm TEXT
      );
      CREATE TABLE work_tag(work_id TEXT, tag_id TEXT, rating REAL, spoiler INTEGER);
      CREATE TABLE tag(id TEXT PRIMARY KEY, name TEXT, cat TEXT, vns INTEGER);
      CREATE TABLE extlink(work_id TEXT, url TEXT, label TEXT, host TEXT);
      CREATE INDEX idx_title_work ON work_title(work_id);
      CREATE INDEX idx_title_norm ON work_title(norm);
      CREATE INDEX idx_tag_work ON work_tag(work_id);
      CREATE INDEX idx_ext_work ON extlink(work_id);
      CREATE VIRTUAL TABLE work_title_fts USING fts5(norm, work_id UNINDEXED, tokenize='trigram');
    """)
    counts = {"work": 0, "title": 0, "tag_link": 0, "ext": 0}
    batch_t = []
    batch_g = []
    batch_e = []
    batch_f = []
    if not RAW.exists():
        raise SystemExit("没有抓到任何数据")
    with RAW.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except Exception:
                continue
            if limit and counts["work"] >= limit:
                break
            vid = str(row.get("id") or "")
            if not vid:
                continue
            prelim = (row.get("title") or "").strip()
            alt = (row.get("alttitle") or "").strip()
            title = prelim or alt
            devs = [str(d.get("name") or "").strip() for d in (row.get("developers") or []) if d.get("name")]
            rating = row.get("rating")
            cur.execute("INSERT OR REPLACE INTO work VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                vid, title, alt, row.get("olang"), row.get("released"),
                (float(rating)) if rating is not None else None,
                row.get("average"), row.get("votecount") or 0, row.get("length_minutes"),
                ((row.get("image") or {}).get("url") or "").strip(),
                " / ".join(devs), json.dumps(devs, ensure_ascii=False),
            ))
            counts["work"] += 1
            titles = row.get("titles") or []
            seen = set()
            for t in titles:
                for text, latin, alias in ((t.get("title") or "", t.get("latin") or "", 0),):
                    n = norm(text) or norm(latin)
                    if not n or n in seen:
                        continue
                    seen.add(n)
                    batch_t.append((vid, t.get("lang") or "", text, latin,
                                    1 if t.get("official") else 0, 1 if t.get("main") else 0,
                                    alias, n))
                    batch_f.append((n, vid))
            for alias in (row.get("aliases") or []):
                n = norm(alias)
                if not n or n in seen:
                    continue
                seen.add(n)
                batch_t.append((vid, "", alias, "", 0, 0, 1, n))
                batch_f.append((n, vid))
            # 标签只留权重最高的 12 个：全量 taggings 会把库撑到 60MB+，而客户端
            # 打标签最多也就取前 10 个，留 12 个足够，体积能省一半以上。
            work_tags = sorted((t for t in (row.get("tags") or []) if t.get("id")),
                               key=lambda t: float(t.get("rating") or 0), reverse=True)[:12]
            for t in work_tags:
                batch_g.append((vid, str(t.get("id")), t.get("rating"), t.get("spoiler") or 0))
            for e in (row.get("extlinks") or []):
                url = str(e.get("url") or "").strip()
                if not url:
                    continue
                host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0].lower()
                batch_e.append((vid, url, str(e.get("label") or ""), host))
            if len(batch_t) >= 4000:
                cur.executemany("INSERT INTO work_title VALUES (?,?,?,?,?,?,?,?)", batch_t)
                cur.executemany("INSERT INTO work_title_fts(norm, work_id) VALUES (?,?)", batch_f)
                batch_t.clear(); batch_f.clear()
                counts["title"] += 4000
            if len(batch_g) >= 4000:
                cur.executemany("INSERT INTO work_tag VALUES (?,?,?,?)", batch_g)
                counts["tag_link"] += len(batch_g); batch_g.clear()
            if len(batch_e) >= 4000:
                cur.executemany("INSERT INTO extlink VALUES (?,?,?,?)", batch_e)
                counts["ext"] += len(batch_e); batch_e.clear()
    if batch_t:
        cur.executemany("INSERT INTO work_title VALUES (?,?,?,?,?,?,?,?)", batch_t)
        cur.executemany("INSERT INTO work_title_fts(norm, work_id) VALUES (?,?)", batch_f)
        counts["title"] += len(batch_t)
    if batch_g:
        cur.executemany("INSERT INTO work_tag VALUES (?,?,?,?)", batch_g)
        counts["tag_link"] += len(batch_g)
    if batch_e:
        cur.executemany("INSERT INTO extlink VALUES (?,?,?,?)", batch_e)
        counts["ext"] += len(batch_e)

    for t in tags:
        tid = str(t.get("id") or "")
        if not tid:
            continue
        cur.execute("INSERT OR REPLACE INTO tag VALUES (?,?,?,?)", (
            tid, str(t.get("name") or ""), str(t.get("cat") or ""), int(t.get("vns") or 0)))
    cur.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", [
        ("schema_version", str(SCHEMA_VERSION)),
        ("built_at", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("source", "vndb.org database via API v2"),
        ("license", "ODbL-1.0 + DbCL"),
        ("work_count", str(counts["work"])),
        ("title_count", str(counts["title"])),
        ("tag_count", str(len(tags))),
    ])
    cur.execute("INSERT INTO work_title_fts(work_title_fts) VALUES('optimize')")
    con.commit()
    con.execute("VACUUM")
    con.close()
    return counts


def compress() -> tuple[int, int]:
    raw = OUT_DB.read_bytes()
    with gzip.open(OUT_GZ, "wb", compresslevel=9) as out:
        out.write(raw)
    return len(raw), OUT_GZ.stat().st_size


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只取前 N 条（冒烟用）")
    ap.add_argument("--pause", type=float, default=1.55, help="请求间隔秒")
    ap.add_argument("--no-tags", action="store_true", help="跳过标签名表")
    ap.add_argument("--build-only", action="store_true", help="不联网，只用已有 jsonl 重建")
    args = ap.parse_args()

    if not args.build_only:
        collect(args.limit, args.pause)
    tags = [] if args.no_tags or args.build_only else fetch_tags()
    counts = build(tags, args.limit)
    size_raw, size_gz = compress()
    print("[完成] " + json.dumps(counts, ensure_ascii=False))
    print(f"[输出] {OUT_DB} ({size_raw/1024/1024:.1f} MB) -> {OUT_GZ} ({size_gz/1024/1024:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
