# -*- mode: python; coding: utf-8 -*-
"""DLsite 数据源（v1.4.1）。

来源：Vnite 4.15 的 dlsite provider 移植，改为纯标准库实现（项目不带 bs4）。
两个入口：
  - detail(rj_id)：product/info/ajax 的 JSON，一次拿全字段（作品名/封面/开发商/
    发售日/评分/标签/价格），无需解析 HTML —— 这是主力路径。
  - search(keyword)：搜索页 HTML 用正则提取 data-list_item_product_id + 作品名。

评分：DLsite 的 rate_average 是 5 分制，×2 转成软件统一的 10 分制。
来源标注：所有结果都带 source='DLsite'，与 Bangumi 均分区分。
"""
import re
import json
import urllib.parse

# 复用后端的请求链（代理探测 / UA / User-Agent 一致）
import backend as _b

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8,en;q=0.7",
    "Cookie": "adultchecked=1; locale=zh_CN",
}
ID_RE = re.compile(r"^(RJ|VJ|RE)\d{4,}$", re.I)
ANY_ID_RE = re.compile(r"\b((?:RJ|VJ|RE)\d{4,})\b", re.I)


def _section(rj_id):
    """VJ（一般向）在 pro 站，RJ/RE（R18/同人）在 maniax 站。"""
    return "pro" if str(rj_id).upper().startswith("VJ") else "maniax"


def normalize_id(raw):
    """从输入里抽 DLsite 作品编号；支持 RJ/VJ/RE + 4 位以上数字。"""
    s = str(raw or "").strip()
    m = ID_RE.match(s)
    if m:
        return s.upper()
    m = ANY_ID_RE.search(s)
    return m.group(1).upper() if m else ""


def detail(rj_id, timeout=15):
    """查作品详情（JSON，无需 HTML 解析）。返回 dict 或 None。"""
    wid = normalize_id(rj_id)
    if not wid:
        return None
    sec = _section(wid)
    url = "https://www.dlsite.com/%s/product/info/ajax?product_id=%s" % (sec, wid)
    try:
        txt = _b._http_text(url, timeout=timeout, headers=HEADERS)
        data = json.loads(txt)
    except Exception:
        # 换另一站点再试一次（RJ 在 maniax、VJ 在 pro，个别作品跨平台）
        try:
            other = "maniax" if sec == "pro" else "pro"
            txt = _b._http_text(
                "https://www.dlsite.com/%s/product/info/ajax?product_id=%s" % (other, wid),
                timeout=timeout, headers=HEADERS)
            data = json.loads(txt)
        except Exception:
            return None
    d = (data or {}).get(wid) or {}
    if not d:
        return None
    # 评分 5 分制 → 10 分制；rate_average_2dp 精度更高
    rate = d.get("rate_average_2dp") or d.get("rate_average") or 0
    try:
        score = round(float(rate) * 2, 1) if rate else None
    except Exception:
        score = None
    votes = int(d.get("rate_count") or 0)
    img = str(d.get("work_image") or "")
    if img.startswith("//"):
        img = "https:" + img
    # custom_genres 是官方题材标签；maniax 里很多作品为空，属正常
    tags = [str(t) for t in (d.get("custom_genres") or []) if t]
    reg = str(d.get("regist_date") or "")[:10]
    return {
        "id": wid,
        "name": str(d.get("work_name") or d.get("work_name_masked") or ""),
        "maker_id": str(d.get("maker_id") or ""),
        "score": score,
        "votes": votes,
        "cover": img,
        "date": reg,
        "tags": tags,
        "price": d.get("price_str") or "",
        "age": int(d.get("age_category") or 0),
        "work_type": str(d.get("work_type") or ""),
        "dl_count": int(d.get("dl_count") or 0),
        "source": "DLsite",
        "url": "https://www.dlsite.com/%s/work/=/product_id/%s.html" % (sec, wid),
    }


def search(keyword, limit=10, timeout=20):
    """按关键词搜作品。返回 [{id,name,developer,cover}]，失败返回 []。"""
    kw = str(keyword or "").strip()
    if not kw:
        return []
    # 输入本身就是 RJ 号：直接查详情，最准
    wid = normalize_id(kw)
    if wid:
        d = detail(wid, timeout=timeout)
        return [{"id": wid, "name": d["name"], "developer": d["maker_id"],
                 "cover": d["cover"], "score": d["score"]}] if d else []
    q = urllib.parse.quote(kw)
    url = ("https://www.dlsite.com/maniax/fsr/=/language/jp/"
           "work_type_category%5B0%5D/game/keyword/" + q + "/?locale=zh_CN")
    try:
        html = _b._http_text(url, timeout=timeout, headers=HEADERS)
    except Exception:
        return []
    # 结构：<li data-list_item_product_id="RJ01499436" ...> ... <a title="作品名">
    out = []
    seen = set()
    for m in re.finditer(r'data-list_item_product_id="((?:RJ|VJ|RE)\d{4,})"', html, re.I):
        wid = m.group(1).upper()
        if wid in seen:
            continue
        seen.add(wid)
        chunk = html[m.end(): m.end() + 4000]
        # 名称优先取 alt="..."，其次 work_name 里的 title/text
        name = ""
        nm = re.search(r'alt="([^"]{2,120})"', chunk)
        if nm:
            name = nm.group(1)
        if not name:
            nm = re.search(r'class="work_name"[^>]*>\s*<a[^>]*title="([^"]+)"', chunk)
            if nm:
                name = nm.group(1)
        if not name:
            nm = re.search(r'class="work_name"[^>]*>\s*<a[^>]*>([^<]+)', chunk)
            if nm:
                name = nm.group(1)
        maker = ""
        mk = re.search(r'class="maker_name"[^>]*>\s*<a[^>]*>([^<]+)', chunk)
        if mk:
            maker = mk.group(1).strip()
        img = ""
        im = re.search(r"\['(//img\.dlsite\.jp/[^']+?_img_(?:main|sam)\.(?:jpg|webp))'", chunk)
        if im:
            img = "https:" + im.group(1)
        if name:
            out.append({"id": wid, "name": name.strip(), "developer": maker,
                        "cover": img, "score": None})
            if len(out) >= limit:
                break
    return out


def top_by_score(keyword="", tag="", min_score=7.0, limit=8):
    """按评分从搜索结果里挑作品（逐条查 detail 拿评分，数量受 limit 限制）。"""
    items = search(keyword, limit=min(max(limit * 2, 10), 30))
    out = []
    for it in items:
        d = detail(it["id"])
        if not d or not d.get("score") or d["score"] < min_score:
            continue
        if tag and not any(tag.lower() in str(t).lower() for t in d.get("tags", [])):
            continue
        out.append(d)
    out.sort(key=lambda x: (x["score"], x["votes"]), reverse=True)
    return out[:limit]
