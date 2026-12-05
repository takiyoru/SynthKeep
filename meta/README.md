# SynthKeep 本地资料库（meta）

`synthkeep-meta.sqlite.gz` 是 SynthKeep Pro「添加游戏资料」用的**本地身份索引**，
由 VNDB 公开数据构建。它不是游戏本体、不含任何图片文件，只用来在匹配作品时
先查本地、减少联网请求和超时。

- 文件：`synthkeep-meta.sqlite.gz`（gzip 压缩的 SQLite）
- 内容：作品 ID / 多语言标题与别名 / 发售日 / 评分 / 开发商 / 外链 / 封面 URL
- 不含：封面图片、简介全文、标签明细、用户数据
- 更新：随 VNDB 数据定期重建，客户端点「下载数据库」即可拉取最新版

## 客户端怎么用

下载地址固定为：

```
https://raw.githubusercontent.com/takiyoru/SynthKeep/main/meta/synthkeep-meta.sqlite.gz
```

程序下载后会校验 `schema_version` 与作品数量，然后原子替换
`SynthKeep_Data/meta/synthkeep-meta.sqlite`。文件缺失、版本不符或下载失败时，
程序自动回落到纯联网查询，不影响任何现有功能。

## 许可

本数据库是 VNDB 数据的衍生数据库，按 **ODbL 1.0 + DbCL** 发布，
详见同目录 `LICENSE-DATA.txt`。应用代码不受该许可影响。

## 重新构建

推荐用官方 dump（一次拿全量，不受 API 限流）：

```bash
python build_meta_db_dump.py --dump vndb-db-latest.tar.zst
```

没有 dump 时可用 API 分页（慢，但只需标准库）：

```bash
python build_meta_db.py --limit 300   # 冒烟
python build_meta_db.py               # 全量
```

dump 方式额外依赖 `zstandard`；API 方式只依赖标准库。
产出在 `tools/out/`，把 `synthkeep-meta.sqlite.gz` 覆盖到本目录即可发布。

## 表结构（schema_version = 1）

| 表 | 说明 |
|---|---|
| `meta` | `schema_version` / `built_at` / `work_count` / `source` / `license` |
| `work` | 作品主表：标题、原名、发售日、评分、开发商、封面 URL |
| `work_title` | 多语言标题与别名，`norm` 为归一化串，`alias=1` 表示别名 |
| `work_title_fts` | trigram 全文索引，用于中日英混合模糊匹配 |
| `work_tag` / `tag` | 预留表，当前发布库未导入标签明细（体积大且与身份无关） |
| `extlink` | 外链（可用于 VNDB ↔ DLsite 等跨源映射） |
