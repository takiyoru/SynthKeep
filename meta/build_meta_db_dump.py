# -*- coding: utf-8 -*-
"""从 VNDB 官方数据库 dump 构建本地资料库（比 API 分页快得多，一次拿全量）。

用法：
    python tools/build_meta_db_dump.py --dump _meta_dump/vndb-db.tar.zst
    python tools/build_meta_db_dump.py --dump ... --skip-extlinks

输出与 build_meta_db.py 相同的 schema_version=1 库：
    tools/out/synthkeep-meta.sqlite / .sqlite.gz

dump 内表：vn / vn_titles / releases / releases_vn / producers /
releases_producers / vn_extlinks。不导入用户投票与标签明细（体积大且与身份无关）。
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import shutil
import sqlite3
import sys
import tarfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import zstandard

ROOT = Path(__file__).resolve().parent
OUT_DB = ROOT / "out" / "synthkeep-meta.sqlite"
OUT_GZ = ROOT / "out" / "synthkeep-meta.sqlite.gz"
SCHEMA_VERSION = 1

TABLES = {
    "db/vn": "vn",
    "db/vn_titles": "vn_titles",
    "db/releases": "releases",
    "db/releases_vn": "releases_vn",
    "db/producers": "producers",
    "db/releases_producers": "releases_producers",
    "db/vn_extlinks": "vn_extlinks",
}


def norm(s: str) -> str:
    try:
        s = unicodedata.normalize("NFKC", str(s or ""))
    except Exception:
        s = str(s or "")
    s = s.lower().replace("＋", "+")
    return re.sub(r"[^\w\u4e00-\u9fff+]", "", s)


def unescape(field: str) -> str:
    if field == "\\N":
        return ""
    if "\\" not in field:
        return field
    out = []
    i = 0
    while i < len(field):
        ch = field[i]
        if ch == "\\" and i + 1 < len(field):
            nxt = field[i + 1]
            out.append({"t": "\t", "n": "\n", "r": "\r", "\\": "\\"}.get(nxt, nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def rows(stream):
    for line in stream:
        line = line.decode("utf-8", "replace").rstrip("\n")
        if not line:
            continue
        yield [unescape(f) for f in line.split("\t")]


def load_dump(path: Path, want_extlinks=True):
    data = {name: [] for name in TABLES.values() if name != "vn_extlinks"}
    if want_extlinks:
        data["vn_extlinks"] = []
    with path.open("rb") as raw:
        stream = zstandard.ZstdDecompressor().stream_reader(raw)
        tf = tarfile.open(fileobj=stream, mode="r|")
        for member in tf:
            target = TABLES.get(member.name)
            if not target or (target == "vn_extlinks" and not want_extlinks):
                continue
            print(f"[读取] {member.name} ({member.size/1048576:.1f} MB)", flush=True)
            # tar 流是顺序读的，必须当场把表读成列表，不能留着生成器
            data[target] = list(rows(tf.extractfile(member)))
    return data


def build(data, out_db=OUT_DB) -> dict:
    vn_rows = data["vn"]
    print(f"[构建] vn={len(vn_rows)} titles={len(data['vn_titles'])}", flush=True)

    titles = {}
    for row in data["vn_titles"]:
        if len(row) < 5:
            continue
        vid, lang, official, title, latin = row[0], row[1], row[2], row[3], row[4]
        if title or latin:
            titles.setdefault(vid, []).append((lang, (official or "").lower() in ("t", "true"),
                                               title, latin))

    release_date = {}
    official_rids = set()
    for row in data["releases"]:
        if len(row) < 22:
            continue
        rid, released, official = row[0], row[3], (row[21] or "").lower()
        release_date[rid] = released
        if official in ("t", "true"):
            official_rids.add(rid)

    rid_vid = {}
    vids_releases = {}
    for row in data["releases_vn"]:
        if len(row) >= 3 and row[2] not in ("trial",):
            rid_vid[row[0]] = row[1]
            vids_releases.setdefault(row[1], []).append(row[0])

    dev_by_rid = {}
    for row in data["releases_producers"]:
        if len(row) >= 3 and (row[2] or "").lower() in ("t", "true"):
            dev_by_rid.setdefault(row[0], []).append(row[1])

    producer_name = {}
    for row in data["producers"]:
        if len(row) >= 5:
            producer_name[row[0]] = (row[3] or row[4] or "").strip()

    ext = {}
    for row in data.get("vn_extlinks", []):
        if len(row) >= 2 and row[1]:
            ext.setdefault(row[0], []).append(row[1])

    out_db.parent.mkdir(parents=True, exist_ok=True)
    if out_db.exists():
        out_db.unlink()
    con = sqlite3.connect(out_db)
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
      CREATE INDEX idx_ext_work ON extlink(work_id);
      CREATE VIRTUAL TABLE work_title_fts USING fts5(norm, work_id UNINDEXED, tokenize='trigram');
    """)

    title_batch, fts_batch, ext_batch = [], [], []
    counts = {"work": 0, "title": 0, "ext": 0}
    for row in vn_rows:
        if len(row) < 12:
            continue
        vid = row[0]
        image = row[1]
        olang = row[3] or ""
        rating = row[5] or ""
        average = row[6] or ""
        votes = row[4] or "0"
        length = row[9] or ""
        aliases = [a.strip() for a in re.split(r"[\n,]", row[11] or "") if a.strip()]
        vt = titles.get(vid, [])
        main = next((t for t in vt if t[1] and t[0] == olang), None) or next((t for t in vt if t[1]), None) \
            or (vt[0] if vt else ("", False, "", ""))
        display, alt = main[2] or main[3], next((t[2] for t in vt if t[2] and t[2] != main[2]), "")
        released = ""
        devs = []
        for rid in vids_releases.get(vid, ()):
            day = release_date.get(rid) or ""
            if day and (not released or day < released):
                released = day
            for pid in dev_by_rid.get(rid, []):
                name = producer_name.get(pid)
                if name and name not in devs:
                    devs.append(name)
        cover = ""
        if image:
            m = re.fullmatch(r"([a-z]+)(\d+)", image)
            if m:
                cover = f"https://t.vndb.org/{m.group(1)}/{m.group(2)[-2:]}/{image}.jpg"
        try:
            rating_val = float(rating) if rating else None
        except ValueError:
            rating_val = None
        try:
            votes_val = int(votes)
        except ValueError:
            votes_val = 0
        try:
            length_val = int(float(length)) if length else None
        except ValueError:
            length_val = None
        cur.execute("INSERT OR REPLACE INTO work VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            vid, display, alt, olang, released, rating_val, None, votes_val,
            length_val, cover, " / ".join(devs), json.dumps(devs, ensure_ascii=False)))
        counts["work"] += 1
        seen = set()
        for lang, official, title, latin in vt:
            for text, is_alias in ((title, 0), (latin, 0)):
                n = norm(text)
                if not n or n in seen:
                    continue
                seen.add(n)
                title_batch.append((vid, lang, text, latin, 1 if official else 0,
                                    1 if (lang, official) == (main[0], main[1]) else 0,
                                    is_alias, n))
                fts_batch.append((n, vid))
        for alias in aliases:
            n = norm(alias)
            if not n or n in seen:
                continue
            seen.add(n)
            title_batch.append((vid, "", alias, "", 0, 0, 1, n))
            fts_batch.append((n, vid))
        for url in ext.get(vid, []):
            host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0].lower()
            ext_batch.append((vid, url, "", host))
            counts["ext"] += 1
        if len(title_batch) >= 5000:
            cur.executemany("INSERT INTO work_title VALUES (?,?,?,?,?,?,?,?)", title_batch)
            cur.executemany("INSERT INTO work_title_fts(norm, work_id) VALUES (?,?)", fts_batch)
            counts["title"] += len(title_batch)
            title_batch.clear(); fts_batch.clear()
        if len(ext_batch) >= 5000:
            cur.executemany("INSERT INTO extlink VALUES (?,?,?,?)", ext_batch)
            ext_batch.clear()

    if title_batch:
        cur.executemany("INSERT INTO work_title VALUES (?,?,?,?,?,?,?,?)", title_batch)
        cur.executemany("INSERT INTO work_title_fts(norm, work_id) VALUES (?,?)", fts_batch)
        counts["title"] += len(title_batch)
    if ext_batch:
        cur.executemany("INSERT INTO extlink VALUES (?,?,?,?)", ext_batch)

    cur.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", [
        ("schema_version", str(SCHEMA_VERSION)),
        ("built_at", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("source", "vndb.org database dump"),
        ("license", "ODbL-1.0 + DbCL"),
        ("work_count", str(counts["work"])),
        ("title_count", str(counts["title"])),
        ("tag_count", "0"),
    ])
    cur.execute("INSERT INTO work_title_fts(work_title_fts) VALUES('optimize')")
    con.commit()
    con.execute("VACUUM")
    con.close()
    return counts


def compress(src=OUT_DB, dest=OUT_GZ):
    with gzip.open(dest, "wb", compresslevel=9) as out, src.open("rb") as fh:
        shutil.copyfileobj(fh, out, 1024 * 1024)
    return src.stat().st_size, dest.stat().st_size


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump", required=True)
    ap.add_argument("--skip-extlinks", action="store_true")
    args = ap.parse_args()
    data = load_dump(Path(args.dump), want_extlinks=not args.skip_extlinks)
    counts = build(data)
    raw, gz = compress()
    print("[完成] " + json.dumps(counts, ensure_ascii=False))
    print(f"[输出] {OUT_DB} ({raw/1048576:.1f} MB) -> {OUT_GZ} ({gz/1048576:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
