# -*- coding: utf-8 -*-
"""SynthKeep 内置「二次元手游」名录（v2.3 自动分组资料补充）。

作用
----
自动分组原先只靠联网抓 VNDB / Bangumi / 萌娘百科的关键词打分，遇到中文译名、
副标题、国服/国际服后缀时经常判不出来，棕2、妮姬、雀魂这类"看着不像手游"的
作品更容易被误归到「网络游戏」。这里维护一份人工整理的本地名录，按
中文名 / 英文名 / 日文名 / 别名 / exe 路径做归一化匹配，命中即直接判定性质，
不再依赖网络，也不会被简介里的"网络游戏"字样带偏。

字段
----
zh     中文名（常用简体译名）
en     英文名（官方英文名，无则空串）
ja     日文名（官方日文名，无则空串）
alias  其他叫法：国服名、简称、罗马音、繁体名、常见错写
genre  题材，取值须与 backend._GENRE_RULES 的键一致
pc     PC 端形态：native 官方原生客户端 / emulator 官方模拟器或需模拟器
       / web 网页版 / google Google Play 电脑版
note   备注（可空）

维护约定
--------
- 只收「确实有 PC 端可玩」的二次元手游，端游 / 主机游戏不要放进来。
- 国服与国际服是两套运营的（如 NIKKE、棕色尘埃2），分开写两条也行，靠 alias 兜住。
- 名称有出入时宁可多写 alias，匹配是「归一化后精确比对 + 长名包含」。
"""

PC_LABELS = {
    "native": "原生PC端",
    "emulator": "官方模拟器",
    "web": "网页版",
    "google": "Google Play PC",
}

CATALOG = [
    # ---------------- 米哈游 ----------------
    {"zh": "原神", "en": "Genshin Impact", "ja": "原神",
     "alias": ["Genshin", "原神国际服", "原神国服"], "genre": "角色扮演", "pc": "native"},
    {"zh": "崩坏3", "en": "Honkai Impact 3rd", "ja": "崩壊3rd",
     "alias": ["崩坏三", "崩壊3", "Honkai Impact 3", "Honkai Impact 3rd"], "genre": "动作", "pc": "native"},
    {"zh": "崩坏：星穹铁道", "en": "Honkai: Star Rail", "ja": "崩壊:スターレイル",
     "alias": ["星穹铁道", "崩铁", "Star Rail", "Honkai Star Rail"], "genre": "角色扮演", "pc": "native"},
    {"zh": "绝区零", "en": "Zenless Zone Zero", "ja": "ゼンレスゾーンゼロ",
     "alias": ["ZZZ", "ZenlessZoneZero"], "genre": "动作", "pc": "native"},
    {"zh": "未定事件簿", "en": "Tears of Themis", "ja": "未定事件簿",
     "alias": ["Tears of Themis", "未定"], "genre": "文字冒险", "pc": "native"},
    {"zh": "崩坏学园2", "en": "Guns GirlZ", "ja": "崩壊学園2",
     "alias": ["崩坏学园", "Guns Girl Z", "GunsGirlZ"], "genre": "动作", "pc": "native"},

    # ---------------- 鹰角 / 库洛 ----------------
    {"zh": "明日方舟", "en": "Arknights", "ja": "アークナイツ",
     "alias": ["Arknights", "方舟"], "genre": "策略", "pc": "native"},
    {"zh": "明日方舟：终末地", "en": "Arknights: Endfield", "ja": "アークナイツ：エンドフィールド",
     "alias": ["终末地", "Endfield", "Arknights Endfield"], "genre": "角色扮演", "pc": "native"},
    {"zh": "战双帕弥什", "en": "Punishing: Gray Raven", "ja": "パニシング:グレイレイヴン",
     "alias": ["战双", "PGR", "帕弥什", "Punishing Gray Raven"], "genre": "动作", "pc": "native"},
    {"zh": "鸣潮", "en": "Wuthering Waves", "ja": "鳴潮",
     "alias": ["Wuthering Waves", "明潮", "WutheringWaves"], "genre": "动作", "pc": "native"},

    # ---------------- 国产二次元（策略 / 角色扮演） ----------------
    {"zh": "碧蓝航线", "en": "Azur Lane", "ja": "アズールレーン",
     "alias": ["AzurLane", "碧蓝", "舰B"], "genre": "射击", "pc": "native"},
    {"zh": "少女前线", "en": "Girls' Frontline", "ja": "少女前線",
     "alias": ["少前", "GFL", "Girls Frontline", "GirlsFrontline"], "genre": "策略", "pc": "native"},
    {"zh": "少女前线2：追放", "en": "Girls' Frontline 2: Exilium", "ja": "少女前線2：追放",
     "alias": ["少前2", "追放", "GFL2", "Exilium", "Girls Frontline 2"], "genre": "策略", "pc": "native"},
    {"zh": "少女前线：云图计划", "en": "Neural Cloud", "ja": "ニューラルクラウド",
     "alias": ["云图计划", "少前云图", "Neural Cloud"], "genre": "策略", "pc": "native"},
    {"zh": "蔚蓝档案", "en": "Blue Archive", "ja": "ブルーアーカイブ",
     "alias": ["碧蓝档案", "ブルアカ", "BA", "BlueArchive"], "genre": "角色扮演", "pc": "native"},
    {"zh": "公主连结！Re:Dive", "en": "Princess Connect! Re:Dive", "ja": "プリンセスコネクト！Re:Dive",
     "alias": ["公主连结", "公主链接", "Priconne", "プリコネ", "Princess Connect"], "genre": "角色扮演", "pc": "native"},
    {"zh": "幻塔", "en": "Tower of Fantasy", "ja": "幻塔",
     "alias": ["ToF", "Tower of Fantasy", "TowerOfFantasy"], "genre": "角色扮演", "pc": "native"},
    {"zh": "深空之眼", "en": "Aether Gazer", "ja": "エーテルゲイザー",
     "alias": ["Aether Gazer", "AetherGazer"], "genre": "动作", "pc": "native"},
    {"zh": "无期迷途", "en": "Path to Nowhere", "ja": "無期迷途",
     "alias": ["Path to Nowhere", "无期"], "genre": "策略", "pc": "native"},
    {"zh": "交错战线", "en": "", "ja": "",
     "alias": [], "genre": "策略", "pc": "native"},
    {"zh": "白夜极光", "en": "Alchemy Stars", "ja": "白夜極光",
     "alias": ["Alchemy Stars", "白夜"], "genre": "策略", "pc": "native"},
    {"zh": "重返未来：1999", "en": "Reverse: 1999", "ja": "リバース：1999",
     "alias": ["重返未来1999", "Reverse 1999", "Reverse1999"], "genre": "角色扮演", "pc": "native"},
    {"zh": "尘白禁区", "en": "Snowbreak: Containment Zone", "ja": "スノウブレイク：禁域降臨",
     "alias": ["Snowbreak", "尘白", "Snowbreak Containment Zone"], "genre": "射击", "pc": "native"},
    {"zh": "白荆回廊", "en": "Ash Echoes", "ja": "白荊回廊",
     "alias": ["Ash Echoes", "AshEchoes"], "genre": "策略", "pc": "native"},
    {"zh": "铃兰之剑", "en": "Sword of Convallaria", "ja": "鈴蘭の剣",
     "alias": ["Sword of Convallaria", "SwordOfConvallaria"], "genre": "策略", "pc": "native"},
    {"zh": "梦幻模拟战", "en": "Langrisser Mobile", "ja": "ラングリッサー モバイル",
     "alias": ["Langrisser", "梦战", "梦幻模拟战手游"], "genre": "策略", "pc": "native"},
    {"zh": "阴阳师", "en": "Onmyoji", "ja": "陰陽師",
     "alias": ["Onmyoji", "阴阳师手游"], "genre": "角色扮演", "pc": "native"},
    {"zh": "机动都市阿尔法", "en": "Super Mecha Champions", "ja": "スーパーメカチャンピオン",
     "alias": ["Super Mecha Champions", "机动都市"], "genre": "射击", "pc": "native"},
    {"zh": "无限暖暖", "en": "Infinity Nikki", "ja": "インフィニティニキ",
     "alias": ["Infinity Nikki", "无限暖暖"], "genre": "角色扮演", "pc": "native"},
    {"zh": "以闪亮之名", "en": "Life Makeover", "ja": "ライフメイクオーバー",
     "alias": ["Life Makeover", "以闪"], "genre": "角色扮演", "pc": "native"},

    # ---------------- 二次元棋牌 / 休闲 ----------------
    {"zh": "雀魂麻将", "en": "Mahjong Soul", "ja": "雀魂 -じゃんたま-",
     "alias": ["雀魂", "雀魂麻將", "MahjongSoul", "MajSoul", "じゃんたま", "Jantama"],
     "genre": "策略", "pc": "native", "note": "官网提供 Windows 客户端与网页版"},

    # ---------------- 乙女 / 女性向 ----------------
    {"zh": "光与夜之恋", "en": "Light and Night", "ja": "光と夜の恋",
     "alias": ["光夜", "Light and Night"], "genre": "文字冒险", "pc": "emulator"},
    {"zh": "恋与深空", "en": "Love and Deepspace", "ja": "恋と深空",
     "alias": ["Love and Deepspace", "LoveandDeepspace"], "genre": "文字冒险", "pc": "emulator"},
    {"zh": "恋与制作人", "en": "Mr. Love: Queen's Choice", "ja": "恋とプロデューサー",
     "alias": ["恋与", "Mr Love", "MrLove"], "genre": "文字冒险", "pc": "emulator"},
    {"zh": "时空中的绘旅人", "en": "", "ja": "時空の絵旅人",
     "alias": ["绘旅人"], "genre": "文字冒险", "pc": "native"},

    # ---------------- 日本二次元 ----------------
    {"zh": "Fate/Grand Order", "en": "Fate/Grand Order", "ja": "フェイト/グランドオーダー",
     "alias": ["FGO", "命运冠位指定", "命运-冠位指定", "Fate Grand Order"],
     "genre": "角色扮演", "pc": "emulator"},
    {"zh": "赛马娘 Pretty Derby", "en": "Uma Musume Pretty Derby", "ja": "ウマ娘 プリティーダービー",
     "alias": ["赛马娘", "ウマ娘", "Uma Musume", "UmaMusume"], "genre": "经营模拟", "pc": "native"},
    {"zh": "BanG Dream! 少女乐团派对", "en": "BanG Dream! Girls Band Party!",
     "ja": "バンドリ！ ガールズバンドパーティ！",
     "alias": ["邦邦", "邦多利", "BanG Dream", "ガルパ", "Bandori"], "genre": "音乐", "pc": "emulator"},
    {"zh": "世界计划 缤纷舞台！feat. 初音未来", "en": "Project SEKAI COLORFUL STAGE! feat. Hatsune Miku",
     "ja": "プロジェクトセカイ カラフルステージ！ feat. 初音ミク",
     "alias": ["pjsk", "世界计划", "プロセカ", "Project Sekai", "ProjectSekai"],
     "genre": "音乐", "pc": "emulator"},
    {"zh": "Love Live! 学园偶像祭", "en": "Love Live! School Idol Festival",
     "ja": "ラブライブ！スクールアイドルフェスティバル",
     "alias": ["スクフェス", "SIF", "学园偶像祭", "LoveLive"], "genre": "音乐", "pc": "emulator"},
    {"zh": "偶像大师 灰姑娘女孩 星光舞台", "en": "THE IDOLM@STER Cinderella Girls Starlight Stage",
     "ja": "アイドルマスター シンデレラガールズ スターライトステージ",
     "alias": ["デレステ", "Deresute", "星光舞台", "Cinderella Girls"], "genre": "音乐", "pc": "emulator"},
    {"zh": "偶像大师 闪耀色彩", "en": "THE IDOLM@STER Shiny Colors",
     "ja": "アイドルマスター シャイニーカラーズ",
     "alias": ["シャニマス", "Shiny Colors", "ShinyColors"], "genre": "经营模拟", "pc": "emulator"},
    {"zh": "学园偶像大师", "en": "Gakuen Idolmaster", "ja": "学園アイドルマスター",
     "alias": ["学マス", "Gakumas", "学园偶像"], "genre": "音乐", "pc": "emulator"},
    {"zh": "偶像梦幻祭!!", "en": "Ensemble Stars!!", "ja": "あんさんぶるスターズ！！",
     "alias": ["あんスタ", "Enstars", "偶像梦幻祭", "EnsembleStars"],
     "genre": "音乐", "pc": "emulator"},
    {"zh": "影之诗", "en": "Shadowverse", "ja": "シャドウバース",
     "alias": ["シャドバ", "Shadowverse"], "genre": "策略", "pc": "native"},
    {"zh": "游戏王 Master Duel", "en": "Yu-Gi-Oh! Master Duel", "ja": "遊戯王マスターデュエル",
     "alias": ["Master Duel", "游戏王MD", "YGO MD", "MasterDuel"], "genre": "策略", "pc": "native"},
    {"zh": "魔法纪录 魔法少女小圆外传", "en": "Magia Record",
     "ja": "マギアレコード 魔法少女まどか☆マギカ外伝",
     "alias": ["マギレコ", "Magia Record", "魔法纪录"], "genre": "角色扮演", "pc": "emulator"},
    {"zh": "碧蓝幻想", "en": "Granblue Fantasy", "ja": "グランブルーファンタジー",
     "alias": ["グラブル", "GBF", "Granblue"], "genre": "角色扮演", "pc": "web"},
    {"zh": "白猫计划", "en": "White Cat Project", "ja": "白猫プロジェクト",
     "alias": ["白猫", "Shironeko", "WhiteCatProject"], "genre": "动作", "pc": "emulator"},
    {"zh": "怪物弹珠", "en": "Monster Strike", "ja": "モンスターストライク",
     "alias": ["モンスト", "Monst", "弹珠"], "genre": "动作", "pc": "google"},

    # ---------------- 韩国二次元 ----------------
    {"zh": "棕色尘埃", "en": "Brown Dust", "ja": "ブラウンダスト",
     "alias": ["Brave Nine", "棕色塵埃", "BrownDust"], "genre": "策略", "pc": "native"},
    {"zh": "棕色尘埃2", "en": "Brown Dust 2", "ja": "ブラウンダスト2",
     "alias": ["棕色塵埃2", "BD2", "BrownDust2", "Brown Dust II"], "genre": "角色扮演", "pc": "native"},
    {"zh": "胜利女神：妮姬", "en": "GODDESS OF VICTORY: NIKKE", "ja": "勝利の女神：NIKKE",
     "alias": ["NIKKE", "妮姬", "胜利女神", "ニケ", "Goddess of Victory"],
     "genre": "射击", "pc": "native"},
    {"zh": "胜利女神：新的希望", "en": "NIKKE", "ja": "勝利の女神：NIKKE",
     "alias": ["新的希望", "妮姬国服", "NIKKE国服", "胜利女神新的希望"],
     "genre": "射击", "pc": "native", "note": "国服，腾讯代理，PC/移动互通"},
    {"zh": "第七史诗", "en": "Epic Seven", "ja": "エピックセブン",
     "alias": ["EpicSeven", "第七史詩", "E7"], "genre": "角色扮演", "pc": "native"},
    {"zh": "边狱公司", "en": "Limbus Company", "ja": "リンバス・カンパニー",
     "alias": ["Limbus", "边狱巴士", "LimbusCompany"], "genre": "角色扮演", "pc": "native"},
    {"zh": "坎公骑冠剑", "en": "Guardian Tales", "ja": "ガーディアンテイルズ",
     "alias": ["守望传说", "Guardian Tales", "GuardianTales"], "genre": "角色扮演", "pc": "google"},

    # ---------------- 音游 ----------------
    {"zh": "Arcaea", "en": "Arcaea", "ja": "アーケア",
     "alias": ["Arcaea"], "genre": "音乐", "pc": "native"},
    {"zh": "Phigros", "en": "Phigros", "ja": "ファイグロス",
     "alias": ["Phigros"], "genre": "音乐", "pc": "emulator"},
    {"zh": "Cytus II", "en": "Cytus II", "ja": "サイタスII",
     "alias": ["Cytus2", "Cytus"], "genre": "音乐", "pc": "native"},
    {"zh": "喵斯快跑", "en": "Muse Dash", "ja": "ミューズダッシュ",
     "alias": ["Muse Dash", "MuseDash"], "genre": "音乐", "pc": "native"},
]


# ---------- 名称归一化与匹配 ----------
def _build_punct_re():
    import re
    # 中日英常见标点、间隔符、括号全部剔除；保留字母数字与假名/汉字
    return re.compile(
        r"[\s\u3000:：·・\-—–－_/\\|,，.。!！?？'\"“”‘’()（）\[\]【】《》<>〈〉~～+＋&＆@#*※…]+"
    )


_PUNCT_RE = _build_punct_re()

# 常见版本 / 区服后缀：匹配前先剥掉
_SUFFIXES = (
    "官方版", "正版", "中文版", "完整版", "豪华版", "终极版", "数字版",
    "pc版", "电脑版", "手机版", "客户端", "启动器", "launcher",
    "国服", "国际服", "台服", "日服", "韩服", "亚服", "东南亚服", "港澳台服",
    "global", "globalversion", "cn", "jp", "kr", "sea", "tw",
)


def normalize(text):
    """把名称压成可比较的形态：小写、去标点空格、剥版本后缀。"""
    if not text:
        return ""
    try:
        import unicodedata
        s = unicodedata.normalize("NFKC", str(text)).lower()
    except Exception:
        s = str(text).lower()
    s = _PUNCT_RE.sub("", s)
    s = s.strip()
    changed = True
    while changed:
        changed = False
        for suf in _SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf) + 1:
                s = s[: -len(suf)]
                changed = True
    return s


_INDEX = None


def _index():
    """归一化名 → 条目。同名冲突时保留先出现的一条（名录顺序即优先级）。"""
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    idx = {}
    for item in CATALOG:
        names = [item.get("zh"), item.get("en"), item.get("ja")] + list(item.get("alias") or [])
        for nm in names:
            key = normalize(nm)
            if key and key not in idx:
                idx[key] = item
    _INDEX = idx
    return idx


def match(*texts):
    """依次用若干候选文本匹配名录，返回条目或 None。

    规则：归一化后精确命中优先；否则用长度足够的词做包含匹配，
    兜住「原神国际服」「GenshinImpact.exe」这类带前后缀的写法。
    """
    idx = _index()
    cands = [(t, normalize(t)) for t in texts if t]
    for _raw, key in cands:
        if key and key in idx:
            return idx[key]
    # 包含匹配：英文/罗马音词 >= 6 字符，中日文 >= 3 字，避免「幻塔」「白猫」这类短词误伤
    for _raw, key in cands:
        if not key:
            continue
        best = None
        for k, item in idx.items():
            if len(k) < 3:
                continue
            cjk = any("\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" for ch in k)
            if (not cjk and len(k) < 6):
                continue
            if k in key:
                if best is None or len(k) > len(best[0]):
                    best = (k, item)
        if best:
            return best[1]
    return None


def pc_label(code):
    return PC_LABELS.get(code or "", "")


def stats():
    return {"count": len(CATALOG),
            "titles": [it.get("zh") or it.get("en") or it.get("ja") for it in CATALOG]}
