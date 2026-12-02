# Wine-QA-System · 宁夏葡萄酒智能问答系统

**当前版本 v0.6.2「脱敏公开版」。** 使用 Vue 3、Element Plus、FastAPI、MySQL 和 Neo4j，面向酒庄、葡萄酒产品、条件筛选和知识问答。

酒款和酒庄列表支持指定数量、列出全部和会话内翻页。产品问价与预算筛选使用已审核的展示价格，并在回答中注明来源性质。

- [v0.6.2 版本说明](docs/releases/v0.6.2.md) · [变更记录](CHANGELOG.md)
- [后端接口说明](docs/后端接口说明.md) · [后端框架说明](docs/后端框架说明.md) · [系统架构设计](docs/系统架构设计.md)
- [MySQL 与 Neo4j 联合问答实现指南](docs/MySQL与Neo4j联合问答实现指南.md)
- [问答双层兜底与启用配置](docs/问答双层兜底技术设计.md#5-开关调用预算和日志)
- [公开发布与数据范围](docs/公开发布与数据范围.md)

## 启动网页

在仓库根目录执行。需要 Python 3.11+ 以及 Node.js 20.19+（20 系列）或 22.12+。已有的 `.env` 可以直接沿用。 [Vite 环境要求](https://v7.vite.dev/guide/)

```powershell
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
npm.cmd --prefix fronted ci
npm.cmd --prefix fronted run build
python app.py
```

打开 [本地问答页面](http://127.0.0.1:8000/)。FastAPI 同时提供 API 和 `fronted/dist` 中的 Vue 页面。[交互式接口说明](http://127.0.0.1:8000/docs) · [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)

前端开发时，在一个终端运行 `python app.py`，在另一个终端运行 `npm.cmd --prefix fronted run dev`，然后打开 [Vite 开发页面](http://127.0.0.1:5173/)。Vite 将 `/api` 转发到本机的 `8000` 端口；可通过 `QA_API_TARGET` 指定其他后端地址。若 npm 镜像解析失败，可用 `npm.cmd --prefix fronted ci --registry=https://registry.npmjs.org`。

配置模板启用 `QA_BACKEND=demo`，并留空外部模型配置。按模板运行时只读取正式清洗数据，可以查询产品和酒庄、按条件选酒及多轮追问；知识语义问答需要数据库、知识向量和 Embedding 模型。若本地 `.env` 已配置数据库模式，网页也会使用该模式。

### 命令行

```powershell
python -m qa --interactive
python -m qa "介绍一下西鸽酒庄"
python -m qa "找几款750毫升的干红" --json
```

交互模式下输入 `:new` 开启新会话，输入 `:quit` 退出。

## 数据库与模型配置

编辑本地 `.env`，将 `QA_BACKEND` 改为 `database`，填写 `MYSQL_*`、`NEO4J_*`、`LLM_*` 和 `EMBEDDING_*`。真实密码和 API Key 只放在本地 `.env`，不要写进示例、文档或 Git 提交。

- MySQL 使用 `Wine_QA_System`。应用执行只读查询，并核对实际字段与正式数据。
- Neo4j 使用配置中的实际数据库名；本版开发环境已将项目数据导入 `wine-qa-system`。
- `QA_DATASET=wine-qa-system` 是库内的数据归属标识，不会切换或迁移实际数据库。
- 大模型与 Embedding 分别配置；供应商可以不同。当前适配器兼容 `/chat/completions` JSON 模式与 `/embeddings` 浮点向量协议。
- `EMBEDDING_DIMENSIONS` 必须与服务实际输出一致。当前适配器校验维度，不向接口发送降维参数；例如 Qwen3-Embedding-8B 原生为 4096 维。

MySQL/Neo4j 导入方法见 [数据库说明](database/README.md)。导入 Neo4j 时明确指定实际目标库：

```powershell
python database/import_neo4j.py --database wine-qa-system --dry-run
python database/import_neo4j.py --database wine-qa-system --report-file database/neo4j_import_report.json
```

导入脚本不自动读取 `.env`，会提示输入密码；也可读取进程环境变量。应用启动不会自动建表、导入数据或写入向量。

配置完成后，按需执行：

```powershell
# 只读检查两库；不请求模型
python -m scripts.check_backend --online

# 离线写入知识向量并创建索引，会调用配置的 Embedding 服务
python -m scripts.build_embeddings --batch-size 16

# 要求知识向量与索引完整就绪；不请求模型
python -m scripts.check_backend --online --require-vectors
```

构建批次大小应遵守实际模型服务的限制。数据库模式失败不会自动切换 demo；更换文本或模型后需更新对应向量。

## 当前能力与限制

| 范围 | 当前实现 |
|---|---|
| 指定酒庄/产品资料 | 已提供查询与来源整理路径，需继续做真实问句验收 |
| 类型、容量、单一品种等硬条件 | 校验字段资格与实际值；未知值不当作匹配 |
| 连续追问 | 提供条件继承/删除与上轮展示顺序定位 |
| 知识问答 | 提供向量、召回、证据生成接口；就绪不等于答案质量达标 |
| 产品列表 | 默认最多 10 条，支持指定数量、列出全部及会话内继续翻页 |
| 酒庄和品种的泛化列表 | 查询意图仍需完善 |
| 产品问价、价格预算筛选 | 支持已审核的生成展示价格；已核验零售价仍受独立资格与时效检查 |
| 单款酒风味 | 支持按产品名称、ID 或会话指代查询已收录风味，回答展示标签及其出处 |
| 风味等偏好排序 | 记录偏好，列表继续按业务 ID 排序 |

### 酒款风味问答

可以问“P046 有什么香气？”或“Jiajuan Marselan 闻起来怎样？”，随后用“这款的口感怎么样？”追问。查询列表后也可以指定“第二款”。数据库模式先用 MySQL 确认酒款，再用产品 ID 从 Neo4j 读取已审核风味关系及来源。demo 模式从正式清洗数据读取同类记录。当前标签按来源原文展示。

“P001 的口感怎么样？”可用于验收酒款已收录但缺少风味的情况。图谱暂不可用时，页面继续展示酒款基础资料，并提示风味查询状态。 [数据库联调与验收](docs/MySQL与Neo4j联合问答实现指南.md)

### 价格问答

可以直接问“贺兰红赤霞珠干红葡萄酒N.28多少钱？”、“300元以下的葡萄酒”，或接着问“第二款多少钱？”。
数据库模式与demo模式使用同一取价规则；先选符合资格且未过期的已核验报价，否则使用与逐字段审核记录一致的 `product.price_cny`。
生成值显示为“展示价格：298 元（生成数据，非实时零售价）”，预算依据各产品实际展示的价格筛选，未知价格不当作匹配。

`QA_DISPLAY_PRICE_ENABLED=true` 默认启用本次审核的生成展示价格；设为false可关闭。
`QA_PRICE_ENABLED=false` 仍控制已核验零售报价，未改动数据库中的核验标记或时间。
产品问价和明确预算的规则解析直接走结构化查询；这两类已识别问句不调用外部模型，也不从知识摘要猜价格。

## 验证

```powershell
python -m unittest discover -s tests -v
python -m unittest discover -s database -p test_scripts.py -v
python -m unittest discover -s data_cleaning -p 'test_*.py' -v
```

后端回归包含问答 API、会话隔离、分页、酒款风味和双层兜底。分页验收见 [v0.6.1 版本说明](docs/releases/v0.6.1.md#验证)。

## 项目结构

```text
app.py                 FastAPI 及本地网页启动文件
fronted/               Vue 3 / Element Plus 问答页面
qa/                    问答应用，python -m qa 从此启动
  router/              HTTP 接口、浏览器会话与命令行
  service/             问题理解、问答编排与回答生成
  schemas/             查询、响应和证据的 Pydantic 契约
  models/              会话、数据快照与业务规则
  repository/          事实与知识仓库，负责具体查询
  db/                  连接、事务、快照及 MySQL 字段映射
  clients/             外部大模型和 Embedding 接口
  core/                配置、异常、路径和文本处理
  bootstrap.py         根据配置组装服务
scripts/               向量构建和按需诊断
tests/                 后端回归用例
database/              MySQL SQL、Neo4j 导入和离线测试
data_cleaning/         原始资料清洗与验证工具
data/                  正式清洗数据、Schema、manifest 与报告
docs/                  架构、数据规范和版本说明
CHANGELOG.md           版本变更记录
VERSION                当前版本号
```

原始采集、游客评论、待审材料、审计明细和本地配置不随公开仓库发布，详见 [数据范围](docs/公开发布与数据范围.md)。

<details>
<summary>横幅素材</summary>

贺兰山东麓葡萄园为 ImageGen 生成的区域意象，文件为 [helan-vineyard.webp](fronted/src/assets/helan-vineyard.webp)。

> Use case: photorealistic-natural. Asset type: panoramic website hero background for a premium Ningxia wine question-and-answer app. An editorial landscape photograph of the eastern foothills of the Helan Mountains in Ningxia, horizontal vineyard rows converging through the lower-right foreground into big recognizable rugged dry mountain ridges across the center-right, warm golden dusk light on the right, hazy subdued wine-toned shadow in the foreground. Ultra-wide cinematic framing, understated analog film grain, tasteful warm highlights, realistic vines and dry foothill topography, rich aubergine shadows and delicate amber haze. The left third is quieter, dark plum in shade, with low detail so cream text can overlay it; the right half clearly shows vineyard and mountain detail. Place slopes and vines around the middle vertical band to survive a very wide banner crop. Beautiful editorial travel photography, premium regional wine branding. No bottles, people, structures in foreground, text, logos, watermarks or signage.

</details>
