# 演示素材清单（手动下载，约 25 个）

Pexels 的 API 暂停发放新 key，但**网站下载不需要 API，也不需要登录**。在网站上搜索关键词，打开视频页，点 Free download 即可。下载时如果能选尺寸，选 **Full HD 1920x1080**，不要选 4K（选了也没关系，导入时加 `--max-short-side 1080` 会自动缩小）。

其他同样免费可商用的素材站：Pixabay（pixabay.com/videos）、Mixkit（mixkit.co）。三个站的素材可以混着用，许可证分别填 `Pexels License`、`Pixabay Content License`、`Mixkit License`。

## 挑选要求

- 时长 8–40 秒；画面里能清楚看到手和动作；
- 尽量一个视频只有一种主要动作；
- 同一作者、同一场景的相似视频**可以留一两组**，正好检验去重。

## 按用途分配

| 用途 | 数量 | 搜索关键词 | 演示里的作用 |
|---|---|---|---|
| 切菜 | 6 | chopping vegetables, cutting onion, slicing bread, dicing | 第一轮主力 |
| 剁肉 | 1 | mincing meat cleaver | 边界：澄清后算切菜 |
| 削皮 | 1 | peeling potato | 边界：澄清后不算切菜；第二轮"第 7 段是削皮"的来源 |
| 搅拌 | 4 | stirring soup, stirring pot, stirring coffee | 第一轮主力 |
| 打蛋 / 翻炒 | 2 | whisking eggs, stir fry wok | 边界：澄清后算搅拌 |
| 倒入液体 | 4 | pouring milk, pouring coffee, pouring oil, pouring sauce | 第二轮补充类别 |
| 倒粉末 | 1 | pouring flour | 干扰项：不算液体 |
| 放置 | 1 | plating food | 其他类别，参与竞争 |
| 慢动作 | 2 | slow motion pouring, slow motion cooking | `SLOW_MOTION`（标题里要保留 slow motion） |
| 多人操作 | 2 | two people cooking, couple cooking together | 第三轮团队规则 |
| **合计** | **24** | | 其中 9 个会被 make_traps.py 加工成陷阱素材 |

## 下载后

```bash
./.conda/python.exe scripts/import_local.py data/demo/raw --template
```

在 `data/demo/raw/sources.csv` 里给每个视频补一个英文标题（慢动作素材要保留 slow motion），note 可选。Pexels 的来源链接和许可证从文件名自动推断，不用填。然后：

```bash
./.conda/python.exe scripts/import_local.py data/demo/raw --max-short-side 1080
```

```bash
./.conda/python.exe scripts/make_traps.py --raw data/demo/raw --originals data/demo/originals --truth data/demo/traps.json
```

```bash
./.conda/python.exe -m clipforge ingest data/demo/raw
```
