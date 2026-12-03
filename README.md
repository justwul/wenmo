<p align="center">
  <img src="web/logo-256.png" width="104" alt="文墨">
</p>

<h1 align="center">文墨 · 公文写作台</h1>

<p align="center">
  <b>写公文的人自己用的台子：稿件有版本链，旧稿能全文搜，错字和禁用表述边写边标。</b><br>
  本地运行，数据不出机器；带一个能直接改稿存版本、还会查公文技法的 AI 助手。
</p>

<p align="center">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-b4491f">
  <img alt="python" src="https://img.shields.io/badge/python-3.9%2B-b4491f">
  <img alt="platform" src="https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux-b4491f">
  <img alt="version" src="https://img.shields.io/badge/version-1.1.0-b4491f">
</p>

> **免费，MIT 许可**。工具本身不收费、不联网验证、不收集任何数据。
> 里面的 AI 助手需要你自己去大模型厂商开个 API Key，**API 调用费直接付给厂商，本工具不经手、不加价**。
> 也支持接本地模型（Ollama 等），那样零成本。不填 Key 不影响其它功能。

![主界面：左侧项目、中间编辑、右侧版本链与逐条改动](docs/screenshots/editor-version-diff.png)

## 它解决什么

起草重要文稿时，最耗时间的往往不是写，而是这几件事：

| 痛点 | 这台台子怎么管 |
|---|---|
| 上一稿改了什么、为什么改，散在十几个「最终版」里 | 每存一次就是一个版本，两版之间做**句级 diff**，改词/增补/删减/重写分类列出 |
| 手边上千篇旧稿，想找去年那段话只能翻文件夹 | 建**只读索引**，中文全文检索，原文件一个字不动 |
| 同一份材料里数据口径前后不一致 | 素材切段后自动比对，冲突项列为「口径待定」，导出前拦截 |
| 领导姓名、单位全称、政治术语错一个字，校稿才发现 | **正负词库**实时审校：多字、缺字、形近字、负词高亮 |

## 快速开始

**不想装环境**，直接下免安装包，解压双击，目标机器什么都不用装：

| 系统 | 文件 | 双击 |
|---|---|---|
| macOS（Apple 芯片） | `wenmo-<版本>-macos-arm64.zip` | `启动文墨.command` |
| Windows（64 位） | `wenmo-<版本>-windows-x64.zip` | `启动文墨.bat` |
| Linux（x86_64） | `wenmo-<版本>-linux-x64.tar.gz` | `./启动文墨.sh` |
| Linux（ARM64） | `wenmo-<版本>-linux-arm64.tar.gz` | `./启动文墨.sh` |

**去 [Releases](https://github.com/justwul/wenmo/releases/latest) 下最新版**，文件名里的版本号以页面为准。

> Linux ARM64 版适用于麒麟、统信 UOS、鲲鹏、飞腾等 **glibc** 发行版；
> Alpine 这类 musl 发行版跑不起来，需要自己另打一份。

数据存在解压目录的 `data/` 里，整个文件夹拷到 U 盘就能带走；删文件夹即卸载。

> macOS 首次打开若提示「无法验证开发者」，**右键 →「打开」**即可。

**从源码跑**：

```bash
git clone https://github.com/justwul/wenmo.git
cd wenmo
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python server.py
# 打开 http://127.0.0.1:7801
```

Windows 下把 `./.venv/bin/` 换成 `.venv\Scripts\`。也可以双击对应平台的启动壳
（`启动写作台.command` / `.bat` / `.sh`），它会自己建虚拟环境、装依赖、挑空闲端口、开浏览器。

第一次启动是**完全空的库**：没有项目、稿件、词表。代码包里不带任何数据。
手上有旧词表的话，放进 `<数据目录>/seed/words.json` 再跑 `python scripts/init_words.py`。

## 五个视图

顶部导航：**拟写 / 素材库 / 旧稿 / 词表 / 校词库** 五个视图，加一个设置页，右上角是回收站。
日夜主题可切，配色走暖白与暖墨。

### 拟写

Markdown 源码 + 实时渲染的单栏 Live Preview：光标那行显示源码，其余行渲染成排版效果。
一个自然段一行，符合公文习惯。工具栏是中文层级按钮——**主标题 / 副标题 / 一级 / 二级 / 三级**，
再加加粗、斜体、删除线、列表、引用、分隔线，以及撤销重做（`Cmd/Ctrl+Z`、`Shift+Cmd/Ctrl+Z`，可连续 200 步）。
选中文字浮出快捷条，只有「一级 / 二级 / 三级 / 清除」四项：一级作用于整行，
二三级若选了文字就只包住选中那段。行首敲 `/` 弹斜杠命令，`Cmd/Ctrl+S` 保存。

**层级跟 Markdown 语法一一对应**，写什么就是什么，不用记快捷键：

| 层级 | Markdown 写法 | 导出 docx |
|---|---|---|
| 主标题 | `# 标题` | 方正小标宋 22pt，居中 |
| 副标题 | `> **文字**` | 加粗 + 下划线，居中 |
| 一级 | `## 一、……` | 黑体 16pt，两端对齐 |
| 二级 | 整行 `**（一）……**` | 楷体 16pt 加粗，两端对齐 |
| 三级 | 整行 `***1. ……***` | 楷体 16pt 加粗加斜，两端对齐 |

一、二、三级都首行缩进两字符；抬头（主送单位，以「：」结尾的短行）自动不缩进。
切换层级前会先清掉旧标记，来回点不会越点越长。

顶栏四个按钮：**保存**（更新当前版本，并重算与上一版的 diff）、**新版**（在保存基础上另存一个版本）、
**导出**（出 docx）、**删除**（进回收站）。文稿多了顶栏排成标签页，最多四个，多出来的收进「⋯」。

**版本链**：只有点「保存」或「新版」才生成节点，平时敲字只存草稿（停手 1.5 秒自动存）。
每版记录版本号、来源（人工/AI/领导审定/导入）、字数、修改说明。删掉的版本进回收站，
版本号自动续接，不会出现负号或断号。

点右侧任意一版，侧栏展开成两栏：左边还是版本列表，右边逐条列出这一版跟上一版差在哪儿，
点另一版直接换内容，再点同一版收起。

**版本对比**用句级 diff：按 `。！？；` 切句，`difflib.SequenceMatcher` 找对应句，
再按**改动比例**判类型。用比例而不是相似度，因为相似度对句长敏感，
「开展→推进」和「加一个活动名」会算反。

### 素材库

- **网页获取**：关键词搜索，或贴链接直取正文
- 取回的正文可以直接改，标签点开就地编辑
- **自动打标**三层：业务词典 → jieba TF-IDF（正文 ≥240 字才启用）→ 结构标签（来源、年份）
- 素材可带进某个项目，也可从项目素材反向存成通用素材

点任意一条素材，右侧显示全文与标签，正文可选中，也可以一键复制。

![素材详情：右侧显示全文与标签](docs/screenshots/material-detail.png)

### 旧稿

给一个根目录，建只读索引：路径、日期、版本号、正文全文进 FTS5，原文件不动。
中文检索靠写入前 jieba 预分词，FTS5 的 unicode61 分词器才认中文。

「导入文件夹 = 一个项目」：选文件夹后列出全部文档（docx / doc / wps / txt / md / rtf，含子文件夹），
勾掉不要的，然后选导入方式——

- **全部作为同一篇稿的版本**（默认）：按修改时间排成 v1…vN，一条版本链
- **每个文件单独一个文档**：文件夹里混了多个文种时用

公文层级会自动转成 Markdown，版本链建好后改动关系重算一遍。

### 词表 / 校词库

两个页面共用一套分类管理：可新建、改名、↑↓ 调序、合并、拖拽归类；未分类的标签自动收进来等你整理。

**词表**决定素材自动打什么标签，词越长越优先匹配（「群众体育」不会被「体育」抢走）。

**校词库**是正负词，编辑时实时审校：

| 类型 | 用途 |
|---|---|
| 正词 | 正确写法基准，出现漏字、多字、字序颠倒、形近错字时告警 |
| 负词 | 出现即高亮（已废止提法、不宜出现的表述） |

形近字覆盖 30 组易混字（州/洲、禺/禹、湾/弯、埔/浦、珠/朱、沙/砂……），
只对已登记的 4 字以上词条生成候选。三道防误报：正确简称白名单、漏字变体卡词边界、短正词不遮蔽长变体。

### 导出

顶栏「导出」一键出 docx，按公文格式排好：

| 元素 | 默认规格 |
|---|---|
| 主标题 | 方正小标宋简体 22pt，行距 34pt，居中 |
| 副标题 | 楷体 16pt，加粗 + 下划线，居中 |
| 一级标题 | 黑体 16pt，两端对齐 |
| 二级标题 | 楷体_GB2312 16pt，加粗，两端对齐 |
| 三级标题 | 楷体_GB2312 16pt，加粗 + 斜体，两端对齐 |
| 正文 | 仿宋_GB2312 16pt，首行缩进 2 字符，固定行距 30pt |
| 数字与字母 | Times New Roman |
| 页脚 | 页码域 |

「设置 → Word 导出格式」里六行都能改：字体（读本机已装的，只列中文字体）、字号、行距、
是否加粗、对齐方式（左 / 居中 / 两端 / 右）；页边距按毫米填，首行缩进按字符填。
改完可以「下载预览」先看一眼，不满意「恢复默认」回公文标准。

导出前会检查未定夺的口径冲突，有则拦截。界面上的导出只出 docx，
Markdown / 纯文本接口留在 `/api/versions/<id>/export/md`、`/export/txt`，日常用不着。

## AI 助手

> **再说一次费用**：AI 功能不收你钱，但模型 API 是厂商收费的，你自己去开 Key、自己付。
> 不想花钱就接本地 Ollama，走「自定义提供商」，那样一分钱不花。

页面左下角有个朱红的「AI」按钮，点一下面板就从那儿弹出来。面板开着时按钮自动收起，不挡输入框。

它调的是**真读写本台数据**的工具，不是只会聊天：

| 能力 | 工具 |
|---|---|
| 查项目 / 文档 / 版本链 | `list_projects` `list_docs` `list_versions` |
| **新建项目 / 稿件** | `create_project` `create_doc` |
| 读某一版正文 | `read_version` |
| **起草并直接存成新版本** | `write_version` |
| 搜素材 / 读素材 / 存素材 | `search_materials` `read_material` `save_material` |
| 联网搜索与读网页 | `web_search` `fetch_url` |
| 看词表、加词 | `list_words` `add_words` |
| **查公文技法库** | `read_skill` |
| **换模型 / 换提供商** | `set_ai` |
| 错字与禁用表述自查 | `check_text` |

典型用法：

```
这台写作台里有哪些稿件？
把当前这篇压到 800 字，语气再硬一点，存成新版本
搜一下今年的政策提法，整理成三条要点存进素材库
```

写稿前它会先读现状（版本链 + 最近几版正文），再翻技法库里对应的文种
（怎么起标题、怎么搭骨架、哪些是常见翻车），写完用校词库自查一遍，
然后把结果存成新版本，并告诉你存在了哪儿。左侧列表和版本链会自动刷新。

![AI 助手：工具调用链与回答](docs/screenshots/ai-assistant.png)

对话是流式的：思考时有动画，调工具时实时显示进度，正文按 Markdown 渲染。
每轮对话自动存进数据库，面板头上 `☰` 可以翻历史接着聊。

工具调用有轮次上限，默认 12 轮（设置里可选 8 / 12 / 20 / 30）。真跑满了不硬停，
按同一批量自动接着跑，界面提示「已用 N 轮工具，继续跑（上限 M）」，最多放到 60 轮。
长稿分章改、或者要连查十几个旧稿时，不用你反复喊「继续」。

### 用哪家的模型

「设置 → AI 设置」里选提供商、填 Key，都是 OpenAI 兼容接口：

| 提供商 | 接口地址 | 获取 Key |
|---|---|---|
| DeepSeek（默认） | `api.deepseek.com` | [platform.deepseek.com/api_keys](https://platform.deepseek.com/api_keys) |
| 月之暗面 Kimi | `api.moonshot.cn/v1` | [platform.moonshot.cn → API Keys](https://platform.moonshot.cn/console/api-keys) |
| 智谱 GLM | `open.bigmodel.cn/api/paas/v4` | [bigmodel.cn → 用户中心 → API Keys](https://bigmodel.cn/usercenter/proj-mgmt/apikeys) |
| 阿里通义千问 | `dashscope.aliyuncs.com/compatible-mode/v1` | [百炼控制台](https://bailian.console.aliyun.com/) |
| 火山方舟 豆包 | `ark.cn-beijing.volces.com/api/v3` | [方舟控制台](https://console.volcengine.com/ark) |
| 百度文心 | `qianfan.baidubce.com/v2` | [千帆控制台](https://console.bce.baidu.com/qianfan/overview) |
| OpenAI | `api.openai.com/v1` | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) |

**自定义 / 自建**也能接：填显示名、接口地址（到 `/v1` 这一级）、模型名即可。
本地 Ollama、vLLM、单位内网模型、中转站，都能塞进来。

> 模型要支持 function calling，否则用不了查稿件、写版本这些能力。
> 换提供商会清掉上一家的 Key，避免拿 A 的钥匙开 B 的门。

### 公文技法库

内置 9 份公文写作方法论：文种骨架、统领句与小标题、标题弹药库、六题提问、
定稿精修、写作文种模板、领导发言与汇报材料、批示落实与政策对接。

AI 起草前会自己查对应那几份。在「设置 → 公文技法库」里可以逐份停用、
上传自己的、写一段写作偏好让它遵守。自己的技法存在 `<数据目录>/skills/`。

![设置页：三栏，技法库可逐份启停、写写作偏好](docs/screenshots/settings.png)

## 数据与代码分离

**代码目录里不含任何数据。** 稿件、词库、备份、API Key 全在数据目录：

| 数据 | 位置 |
|---|---|
| 数据库（项目/稿件/版本/素材/词库） | `<数据目录>/station.db` |
| 备份 | `<数据目录>/backups/` |
| 机器配置 | `<数据目录>/config.json` |
| 自己的技法与初始词表 | `<数据目录>/skills/`、`<数据目录>/seed/words.json` |

数据目录按这个顺序确定：环境变量 `GONGWEN_DATA_DIR` → 代码目录下的 `data/`（**当里面已有
station.db 时**才沿用）→ `~/.gongwen-station`（全新安装的默认）。

所以克隆下来就能跑，`git status` 永远是干净的。

`config.json` 常用项：

| 键 | 作用 |
|---|---|
| `port` | 端口，默认 7801，改了要重启 |
| `legacy_root` | 旧稿索引根目录，留空则跳过旧稿功能 |
| `skill_dir` | 可选，指向自己的一组技法 Markdown |
| `ai` | AI 配置，Key 也可以写这里（等同在设置页填） |
| `alias_ok` | 规范简称白名单，避免漏字检测把「某某中心」当成«某某某某中心» |

所有项留空都不影响其他功能。**这些是机器相关配置，属于数据目录，不进版本库。**

## 跨平台

Windows、macOS、Linux 都能跑，Linux 分 x86_64 与 ARM64 两种包。
核心逻辑（Flask、SQLite、jieba、python-docx）没有平台依赖，几处系统能力做了分支：

| 能力 | macOS | Windows | Linux |
|---|---|---|---|
| 选文件夹 | `osascript` 原生框 | PowerShell 文件夹对话框 | `zenity` / `kdialog` |
| `.doc` / `.wps` 抽正文 | `textutil` 优先，`soffice` 兜底 | `soffice` 兜底 | `soffice` 兜底 |
| 扫描件 OCR | tesseract 或 Vision | tesseract | tesseract |

选不到原生对话框时（比如 Linux 没装 zenity），前端会退回手填路径，功能不受影响。

可选依赖：`.doc` / `.wps` 需要 [LibreOffice](https://www.libreoffice.org/) 的 `soffice`；
扫描件 OCR 需要 [tesseract](https://github.com/UB-Mannheim/tesseract/wiki)。
`.docx` / `.txt` / `.md` 不依赖任何外部程序。

### 自己打免安装包

```bash
python3 build_release.py              # 打当前平台的
python3 build_release.py --all        # 三个平台都打
python3 build_release.py --target windows-x64
python3 build_release.py --target linux-arm64
```

产物在 `dist/`。做法是给每个平台下一份预编译的便携 Python
（[python-build-standalone](https://github.com/astral-sh/python-build-standalone)），
再用 `pip install --target --platform` 装上目标平台的依赖（只有 lxml 带二进制）。

## 备份

```bash
./.venv/bin/python backup.py           # 手动备份
./.venv/bin/python backup.py 改稿前     # 带标签
```

**不要直接 `cp station.db`。** WAL 模式下最新数据还在 `-wal` 文件里，拷出来是空壳。
`backup.py` 用 SQLite 原生 `backup()` 加 `wal_checkpoint(TRUNCATE)`，保证一致性，保留最近 20 份。

## 文件结构

```
server.py        Flask 路由与业务
db.py            schema、连接、FTS5 索引
paths.py         应用/数据目录解析
agent.py         AI 助手：工具集、提供商表与调用循环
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
ocr.py           图片 OCR
backup.py        数据库备份
run.py           跨平台启动器：建环境、装依赖、挑端口、开浏览器
fontscan.py      读宿主机已装字体（导出格式设置用）
build_release.py 打免安装包
CHANGELOG.md     更新日志
skills/gongwen/  内置公文技法库（9 份）
web/index.html   单文件前端
docs/screenshots/  README 用的截图
```

## 更新记录

最新是 **1.1.0**（2026-12-03）：拟写页重做——中文层级按钮、撤销重做、回收站、文稿标签页、
Word 导出格式自定义、AI 工具轮次可调且跑满自动续跑，另修掉版本号负数等问题。

完整历史见 [CHANGELOG.md](CHANGELOG.md)。

## 已知限制

- 单机单用户，没有登录与权限体系（多人用就自己套一层反代加认证）
- 旧稿扫描只处理 `.docx/.doc/.wps/.txt/.md`，PDF 不支持
- 链接直取对纯 JS 渲染的页面无效，会退回搜索反查
- 触屏设备不支持拖拽换分类，用点标签代替
- 「网页获取」要联网，需要填 Key；不填就用不了这一个功能
- AI 助手要挂一家大模型，Key 自备、费用自付；不想花钱接本地 Ollama
- 对话越长越贵，长稿建议分段让它改，别一次甩十万字进去

## 许可

MIT。截图里的数据是虚构的演示内容。
