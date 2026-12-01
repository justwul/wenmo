<p align="center">
  <img src="web/logo-256.png" width="112" alt="文墨">
</p>

<h1 align="center">文墨 · 公文写作台</h1>

<p align="center">
  给机关文稿起草用的一台本地写作台<br>
  素材库 · 版本链 · 旧稿检索 · 审校词库<br>
  数据全部留在自己机器上，不联网也能写
</p>

<p align="center">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-b4491f">
  <img alt="python" src="https://img.shields.io/badge/python-3.9%2B-b4491f">
  <img alt="flask" src="https://img.shields.io/badge/flask-3.x-b4491f">
</p>

```
Flask + SQLite + 原生 JS，单进程，端口 7801
```

## 它解决什么

起草重要文稿时，来回几件事最耗时间：

- 上一稿改了什么、为什么改，散落在十几个「最终版」「最终版2」里
- 手边有一千多篇旧稿，想找去年写过的那段话，只能翻文件夹
- 同一份材料里，口径前后不一致，靠人眼比对
- 领导姓名、单位全称、政治术语写错一个字，校稿时才发现

这台台子把这几件事收在一处：写、比、查、校。

## 快速开始

```bash
git clone https://github.com/justwul/wenmo.git
cd wenmo
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python server.py
# 打开 http://127.0.0.1:7801
```

也可以直接双击启动（会自己建虚拟环境、装依赖、挑空闲端口、开浏览器）：

| 系统 | 双击这个 |
|---|---|
| macOS | `启动写作台.command` |
| Windows | `启动写作台.bat` |
| Linux | `启动写作台.sh` |

三个壳都是薄薄一层，真正的启动逻辑在 `run.py`，跨平台一份。

第一次启动是**完全空**的库：没有项目、没有稿件、没有词表。
代码包里不带任何词条和数据，词表在「词表」「校词库」两个页面里自己建。

如果你手上已经有一份词表（别的机器导出的备份），放进
`<数据目录>/seed/words.json` 再跑：

```bash
./.venv/bin/python scripts/init_words.py
```

## 免安装包（推荐给不折腾环境的同事）

嫌装 Python 麻烦，直接用打包好的免安装版：解压、双击、完事。
里面自带 Python 运行时和全部依赖，**目标机器不需要装任何东西**。

| 系统 | 下载 | 解压后双击 |
|---|---|---|
| macOS（Apple 芯片） | `wenmo-1.0.1-macos-arm64.zip` | `启动文墨.command` |
| Windows（64 位） | `wenmo-1.0.1-windows-x64.zip` | `启动文墨.bat` |
| Linux（x86_64） | `wenmo-1.0.1-linux-x64.tar.gz` | `./启动文墨.sh` |

数据就存在解压目录的 `data/` 里，整个文件夹拷到 U 盘就能带走；
不想要了，删文件夹就是卸载，系统里什么都不留。

> macOS 上第一次打开如果提示「无法验证开发者」，**右键 →「打开」**即可，
> 之后不再拦。

### 自己重新打包

```bash
python3 build_release.py              # 打当前平台的
python3 build_release.py --all        # 三个平台都打
python3 build_release.py --target windows-x64
```

产物在 `dist/`。做法是给每个平台下一份预编译的便携 Python
（[python-build-standalone](https://github.com/astral-sh/python-build-standalone)），
再用 `pip install --target --platform` 装上目标平台的依赖（只有 lxml 带二进制）。

## 跨平台

Windows、macOS、Linux 都能跑。核心逻辑（Flask、SQLite、jieba、python-docx）
本身没有平台依赖，几处系统能力做了分支：

| 能力 | macOS | Windows | Linux |
|---|---|---|---|
| 选文件夹 | `osascript` 原生框 | PowerShell 文件夹对话框 | `zenity` / `kdialog` |
| `.doc` / `.wps` 抽正文 | `textutil` 优先，`soffice` 兜底 | `soffice` 兜底 | `soffice` 兜底 |
| 扫描件 OCR | tesseract 或 Vision | tesseract | tesseract |
| 启动 | `.command` | `.bat` | `.sh` |

选不到原生对话框时（比如 Linux 上没装 zenity），前端会退回手填路径，功能不受影响。

> `启动写作台.bat` 用 GBK 编码存（中文 Windows 的 cmd 默认代码页是 936），
> 在英文 Windows 上提示文字可能显示为乱码，但不影响启动。

老格式 `.doc` / `.wps` 在 Windows 和 Linux 上需要装
[LibreOffice](https://www.libreoffice.org/)（提供 `soffice` 命令）。
`.docx` / `.txt` / `.md` 不依赖任何外部程序。

扫描件 OCR 需要 `tesseract`（可选，不装只是不能识别图片 PDF）：

```bash
# macOS
brew install tesseract tesseract-lang
# Ubuntu / Debian
sudo apt install tesseract-ocr tesseract-ocr-chi-sim
# Windows（装完把安装目录加进 PATH）
https://github.com/UB-Mannheim/tesseract/wiki
```

## 数据与代码分离

**代码目录里不含任何数据。** 稿件、词库、备份、API Key 全部在数据目录：

| 数据 | 位置 |
|---|---|
| 数据库（项目/稿件/版本/素材/词库） | `<数据目录>/station.db` |
| 备份 | `<数据目录>/backups/` |
| 机器配置 | `<数据目录>/config.json` |
| DeepSeek Key | `<数据目录>/ai.json`（权限 600） |
| 自己的初始词表 | `<数据目录>/seed/words.json` |

数据目录按下列顺序确定：

1. 环境变量 `GONGWEN_DATA_DIR`
2. 代码目录下的 `data/`（**当里面已经有 station.db 时**才沿用，兼容早期布局）
3. `~/.gongwen-station`（全新安装的默认）

所以克隆下来就能跑，`git status` 永远是干净的。

### config.json

```json
{
  "port": 7801,
  "legacy_root": "/path/to/你的旧稿根目录",
  "skill_dir": "/path/to/写作技法参考资料",
  "ai_json": "/path/to/别的应用里的 ai.json",
  "org_name": "某某市某某局",
  "alias_ok": ["某某中心", "某某活动简称"],
  "ai": {
    "provider": "deepseek",
    "model": "deepseek-flash",
    "thinking": "disabled",
    "temperature": 0.7,
    "key": "sk-…"
  }
}
```

- `org_name`：显示在顶栏的单位名，留空则不显示
- `legacy_root`：旧稿索引的根目录，留空则跳过旧稿功能
- `skill_dir`：可选，指向一组写作技法 Markdown，`/api/technique` 会按文种返回对应篇目
- `ai_json`：可选，复用别处已有的 DeepSeek Key 配置
- `ai`：AI 助手配置，Key 也可以直接写这里（等同在设置页填）
- `alias_ok`：你自己的规范简称白名单。校词库的「漏字检测」会把「某某中心」
  当成「某某某某中心」的漏字，把这些简称写进来就不会误报

所有项留空都不影响其他功能。**这些是机器相关配置，属于数据目录，不进版本库。**

## 界面

三个区域：左边项目与稿件，中间编辑区，右边素材与版本链。

顶部五个视图：**拟写 / 素材库 / 旧稿 / 词表 / 校词库**。
日夜主题可切换，颜色用暖白与暖墨，长看眼睛不累。

## 拟写：写、比、存

### 编辑器

Markdown 源码 + 实时渲染，单栏 Live Preview：光标所在行显示源码，其余行渲染成排版效果。
一个自然段一行，符合公文习惯。

- 工具栏：`H1 H2 H3`、加粗、斜体、无序/有序列表、引用、分隔线
- 选中文字浮出快捷格式条
- 斜杠命令：行首敲 `/` 弹出命令面板
- 快捷键：`Cmd/Ctrl+B` 加粗、`Tab` 缩进、`Cmd/Ctrl+S` 存版本

### 版本链

「保存版本」才生成版本节点，平时敲字只存草稿（停手 1.5 秒自动存，关页时同步存一次）。

每个版本记录：版本号、来源（人工/AI/领导修改/导入）、字数、修改说明。
右侧版本链可以切版本、写说明、删版本。删中间版本后版本号会自动续接，修改链一并重算。

### 版本对比

句级 diff：按 `。！？；` 切句，`difflib.SequenceMatcher` 找对应句，再按**改动比例**
判定类型（改词 / 增删 / 重写）。用改动比例而不是相似度，是因为相似度对句长敏感，
「开展→推进」和「加一个活动名」的相似度会算反。

## 素材库：长期资产，按标签组织

- **◈ 网页获取**：关键词搜索（走 DeepSeek `/v1/tools/search` 直接取回正文）或链接直取（自己解析正文容器）
- 取回的正文**可以直接改**，标签也能手改：点标签就地编辑，`×` 删、`＋` 加
- **自动打标**三层：业务词典 → jieba TF-IDF（正文 ≥240 字才启用）→ 结构标签（来源网站、年份）
- 素材可一键带进某个稿件目录，也可从项目素材反向存成通用素材

## AI 助手

顶栏右上角「AI」按钮打开抽屉，用自然语言让它干活。

它能调这些工具（每一个都真实读写本台数据）：

| 能力 | 工具 |
|---|---|
| 查项目 / 文档 / 版本链 | `list_projects` `list_docs` `list_versions` |
| **新建项目 / 稿件** | `create_project` `create_doc` |
| 读某一版正文 | `read_version` |
| **起草并直接存成新版本** | `write_version` |
| 搜素材 / 读素材 / 存素材 | `search_materials` `read_material` `save_material` |
| 联网搜索与读网页 | `web_search` `fetch_url` |
| 看词表、加词 | `list_words` `add_words` |
| 错字与禁用表述自查 | `check_text` |

典型用法：

```
这台写作台里有哪些稿件？
把当前这篇压到 800 字，语气再硬一点，存成新版本
搜一下今年全民健身的政策提法，整理成三条要点存进素材库
把「某某中心」加进校词库的「单位名称」分类
```

写稿前它会先读现状（版本链 + 最近几版正文）再动笔，写完还会用校词库自查一遍。
写进版本或素材后会明确告诉你存在了哪里。

对话是**流式**的：先出「思考中」的三点动画，调工具时实时冒出「正在查看项目…」
这样一条进度，拿到结果打勾再继续；正文一个字一个字往外吐，输出按 Markdown 渲染
（标题、列表、加粗、代码块、引用都认）。

面板浮在左下角，不挡侧边栏。头上有四个按钮：

- `☰` 历史对话：每条对话自动存进数据库，点开接着聊
- `＋` 新对话
- `⌫` 清空当前
- `✕` 收起

AI 写完版本、建完项目，左侧列表和版本链会**自动刷新**，不用手动刷页面。

### 配置

「设置 → AI 设置」里填 API Key，内置 DeepSeek：

- 模型：`deepseek-flash`（快）/ `deepseek-v4-pro`（长文与复杂推敲更好）
- 思考模式：改词查数据时关掉更快，起草长篇时打开更稳
- 温度：公文一般 0.3–0.8

Key 存在 `<数据目录>/config.json`（权限 600），不进版本库。
要换自建代理，在 config.json 的 `ai.base_url` 里填。

## 设置

「设置」页一屏看完，左右两栏：

- **基本信息**：单位名称（顶栏显示）、旧稿根目录、技法资料目录、端口
- **AI 设置**：提供商、Key、模型、思考模式、温度，带「测试连接」
- **数据位置**：数据目录与程序目录的实际路径
- **关于**：版本、GitHub 与反馈入口
- **请我喝杯咖啡**：赞赏码，图在 `web/coffee.png`

## 旧稿：只读索引

给一个旧稿根目录，建一份**只读索引**：文件路径、日期、版本号、正文全文进 FTS5，
原文件一个字不动。

- 中文检索：写入前用 jieba 预分词，FTS5 的 unicode61 分词器才认得中文
- 跨项目搜索，按项目聚合结果
- 导入到写作台时支持勾选文档、指定版本号，公文层级自动转成 Markdown

### 导入文件夹 = 一个项目

「旧稿」页的「导入文件夹」：选一个文件夹，里面的文档建成一个项目。

- macOS 上点「选择…」弹原生目录框，也可以直接粘路径
- 扫描后列出全部文档（docx / doc / wps / txt / md / rtf，子文件夹一并扫），
  勾掉不想导的；隐藏文件、同步冲突副本（`.sync-conflict`）自动跳过
- 两种导入方式：
  - **全部作为同一篇稿的版本**——按修改时间排成 v1…vN，一个文档、一条版本链（默认）
  - **每个文件单独一个文档**——文件夹里混了多个文种时用
- 原文件不动，只复制正文；版本链建好后改动关系自动算一遍

## 词表与校词库

两个页面，同一套分类管理。

### 词表（打标词典）

决定素材自动打出什么标签。词越长越优先匹配，「群众体育」不会被「体育」抢走。

- 分类可新建、改名、↑↓ 调序、合并
- 每个分类词条末尾 `＋` 直接往该分类加词
- **未分类**：你在素材里手动打过、词表里没有的标签，打开词表页时自动收进来等你整理
- 点标签或拖标签即可换分类
- **导入 / 还原备份**：点开会先讲清楚认哪些 JSON、每个字段什么意思、
  合并与清空的区别，再让你选文件

### 校词库（正负词库）

编辑态实时审校，命中就高亮：

| 类型 | 用途 |
|---|---|
| 正词 | 正确写法基准。出现漏字、多字、字序颠倒、形近错字时告警 |
| 负词 | 出现即高亮（已废止提法、不宜出现的表述） |

形近错字覆盖 30 组易混字（州/洲、禺/禹、湾/弯、埔/浦、珠/朱、沙/砂……），
只对已登记的 4 字以上词条生成候选，替换结果等于某个正确写法时不报。

三道防误报：正确简称白名单（`ALIAS_OK`）、漏字变体卡词边界、短正词不遮蔽长变体。

## 导出

一键出 Word（`.docx`），按公文格式：

| 元素 | 规格 |
|---|---|
| 标题 | 方正小标宋简体 22pt，行距 34pt |
| 一级标题 | 黑体 16pt |
| 二级标题 | 楷体_GB2312 16pt |
| 正文 | 仿宋_GB2312 16pt，首行缩进 2 字符，固定行距 30pt |
| 数字与字母 | Times New Roman |
| 页脚 | 页码域 |

导出前会检查未定夺的口径冲突，有则拦截。也支持导出 Markdown 和纯文本。

## 备份

```bash
./.venv/bin/python backup.py           # 手动备份
./.venv/bin/python backup.py 改稿前     # 带标签
```

**不要直接 `cp station.db`。** WAL 模式下最新数据还在 `-wal` 文件里，
拷出来的是一具空壳。`backup.py` 用 SQLite 原生 `backup()` API 加
`wal_checkpoint(TRUNCATE)`，保证一致性，保留最近 20 份。

## 文件结构

```
server.py        Flask 路由与业务
db.py            schema、连接、FTS5 索引
paths.py         应用/数据目录解析
agent.py         AI 助手：工具集与调用循环
differ.py        句级 diff 与改动分类
materials.py     素材切分与口径冲突检测
tagger.py        自动打标
wordcheck.py     正负词库审校引擎
catman.py        分类管理
mdconv.py        Markdown → docx（公文格式）
mdimport.py      公文 → Markdown
index_legacy.py  旧稿只读索引
webfetch.py      网页获取
extract.py       各类文档正文抽取
ocr.py           图片 OCR（macOS Vision）
backup.py        数据库备份
web/index.html   单文件前端
run.py           跨平台启动器：建环境、装依赖、挑端口、开浏览器
build_release.py 打免安装包：三个平台各下一份便携 Python 塞进去
启动写作台.command / .bat / .sh   三平台双击壳
scripts/init_words.py  一次性导入自己的词表（读数据目录里的 seed/words.json）
```

## 已知限制

- 单机单用户，没有登录与权限体系（要多人用就自己套一层反代加认证）
- 旧稿扫描只处理 `.docx/.doc/.wps/.txt/.md`，PDF 不支持（macOS 无头环境下 OCR 取不到）
- 链接直取对纯 JS 渲染的页面无效，会退回搜索反查
- 触屏设备不支持拖拽换分类，用点标签代替
- 网页获取需要 DeepSeek Key，在设置里填一次即可

## 许可

MIT
