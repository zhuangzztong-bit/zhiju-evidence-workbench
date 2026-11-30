# 引用规范（specs）

每个 `.json` 文件是一种引用规范。**加一种规范 = 加一个文件，不用改代码。**
保存后下一次请求即生效，不需要重启服务。加载失败的文件会在界面上报警，不会被静默跳过。

## 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | ✅ | 小写字母开头，2–40 位 `[a-z0-9_-]`。用于 `?style=` 参数。 |
| `name` | ✅ | 界面上显示的名字。 |
| `description` | | 一句话说明，显示在规范列表里。 |
| `rank` | | 排序权重，0–1000，越小越靠前。默认 100。 |
| `sort` | | `citation_order`（按首次引用顺序）或 `alphabetical`（按条目字母序）。默认 citation_order。 |
| `numbering` | | 编号前缀，`{n}` 会被替换成序号。例如 `"[{n}] "`。留空则不编号。 |
| `terminal` | | 结尾必须的标点，用于机械检查。通常是 `"."`。 |
| `require_type_marker` | | `true` 时，机械检查会要求在条目里出现 `[M]`/`[J]`/`[D]`。 |
| `authors.format` | | `inverted_initials`（Cobden R.）／`surname_comma_initials`（Cobden, R.）／`surname_comma_full`（Cobden, Richard）／`uppercase_initials`（COBDEN R.）／`natural`（Richard Cobden）。中文姓名在这些格式下都保持原样。 |
| `authors.separator` | | 著者之间的分隔符。 |
| `authors.before_last` | | 末位连接符，例如 APA 的 `", & "`。 |
| `authors.truncate_at` | | 超过几个人就截断。 |
| `authors.suffix_zh` / `suffix_en` | | 截断后缀，例如 `", 等"` / `", et al."`。 |
| `source` | | `place_colon_publisher`（北京: 三联书店）／`publisher_only`／`place_only`。 |
| `pages_prefix` | | 页码前缀，例如 `": "`、`", "`、`": pp. "`。 |
| `fallbacks` | | 缺字段时的替代文本。常见：`title`/`journal`/`place`/`publisher`/`institution`/`year`。 |
| `types` | ✅ | 三种文献类型 `M`（图书）、`J`（期刊）、`D`（学位论文）各一个模板。 |

## 模板语法

```
{field}          插入字段；没有值就是空
{?field} ... {/?} 该字段有值时才输出这一段
{?a|b}  ... {/?} 任意一个有值就输出
```

可用字段：`authors` `title` `journal` `volume` `issue` `edition` `year` `place`
`publisher` `institution` `source` `pages`（带前缀）`pages_bare`（不带前缀）。

## 例子：最小可用的学校模板

```json
{
  "id": "my-school",
  "name": "我的学校模板",
  "rank": 10,
  "sort": "citation_order",
  "numbering": "",
  "terminal": ".",
  "authors": { "format": "uppercase_initials", "separator": ", ", "truncate_at": 3, "suffix_zh": ", 等" },
  "source": "place_colon_publisher",
  "pages_prefix": ": ",
  "fallbacks": { "place": "出版地不详", "publisher": "出版者不详", "year": "[出版年不详]" },
  "types": {
    "M": "{?authors}{authors}. {/?}{title}. {source}, {year}{pages}.",
    "J": "{?authors}{authors}. {/?}{title}. {journal}, {year}{?volume}, {volume}{/?}{?issue}({issue}){/?}{pages}.",
    "D": "{?authors}{authors}. {/?}{title}. {place}: {institution}, {year}{pages}."
  }
}
```

## 机械检查查什么

同一份规范同时驱动渲染和检查。检查项都是不需要判断力的：连续标点、标点前空格、
结尾标点、类型标识、页码格式、著录缺项。

**检查通过只说明格式合规，不说明引文内容正确。** 内容是否支持论文表述，仍由人工复核。

## 注意

- 同一目录里 `id` 不能重复；重复的会被报错并跳过后者。
- 条件块 `{?...}` 必须成对，否则整份规范加载失败。
- 规范文件不参与核验绑定：改规范不会让已完成的引文复核失效。
