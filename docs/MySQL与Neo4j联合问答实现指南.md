# MySQL 与 Neo4j 联合问答实现指南

## 先完成单款酒的风味查询

以「P046 有什么香气？」为例。先从 MySQL 确认酒名、年份和产品 ID，再用同一个 `product_id` 到 Neo4j 查风味，最后把风味和来源放在回答前面。

当前快照中，两库的 47 款酒一一对应。Neo4j 的 77 条 `HAS_FLAVOR` 关系覆盖其中 27 款。开发时固定使用下面两款做对照。

| 样例 | 当前数据 | 完成后的回答 |
|---|---|---|
| `P046` · Jiajuan Marselan | “深色莓果”“质地柔顺”，来源 `S029` | 展示风味描述和出处 |
| `P001` · 贺兰红赤霞珠干红葡萄酒 N.28 | 有产品记录，暂无 `HAS_FLAVOR` 关系 | 识别酒款，提示“当前资料未收录该酒款的风味” |

现有产品详情会从 MySQL 取字段，再通过 Neo4j 的 `ABOUT` 查相关知识片段。本次新增的风味来自 `Product -[:HAS_FLAVOR]-> Flavor`。第一版只完成明确的单款风味查询，后面的对比和推荐复用这条链路。 [产品详情代码](../qa/service/chat.py#L135) · [P046 的来源评价](../data/professional_reviews.jsonl#L5)

## 第一步 · 手动查询两个数据库

在 MySQL 客户端执行下面的只读查询，确认两款酒都能按 ID 找到。

~~~sql
SELECT product_id, name, winery_id, vintage, vintage_status, volume_ml
FROM Wine_QA_System.product
WHERE product_id IN ('P046', 'P001')
ORDER BY product_id;
~~~

在 Neo4j Browser 选中 `wine-qa-system` 后执行下面的只读查询。示例里的快照是本指南使用的数据版本。如果你已更新数据，在项目根目录运行 `python database/import_databases.py`，将预演输出中的 `snapshot` 填入查询。

~~~cypher
WITH ['P046', 'P001'] AS product_ids,
     'wine-qa-system' AS dataset,
     'dd23a36daaa13299896edf831638d09be283243f4f2c9a2efe0ff5dc839cd67f' AS snapshot
MATCH (p:QAEntity:Product)-[r:HAS_FLAVOR]->(f:QAEntity:Flavor)
WHERE p.product_id IN product_ids
  AND p.qa_dataset = dataset AND p.qa_snapshot = snapshot
  AND r.qa_dataset = dataset AND r.qa_snapshot = snapshot
  AND f.qa_dataset = dataset AND f.qa_snapshot = snapshot
  AND r.review_status = 'accepted'
RETURN p.product_id AS product_id,
       f.entity_id AS flavor_id,
       f.name AS label,
       r.source_ids AS source_ids
ORDER BY product_id, flavor_id;
~~~

**验收**：MySQL 返回两条产品记录；Neo4j 返回 `P046` 的两条风味，来源均为 `S029`。如果 MySQL 找到了产品而 Neo4j 没查到风味，先核对业务 ID、项目归属和快照。 [MySQL 表结构](../database/01_schema_mysql.sql#L72) · [Neo4j 导入映射](../database/import_neo4j.py#L54)

## 第二步 · 定义查询和返回的数据

1. 在 `qa/schemas/query.py` 的 `ParsedQuery` 增加 `detail: Literal["flavor"] | None = None`。明确问一款酒的风味时继续使用 `intent="product"`，由 `detail` 表达具体要查的内容。
2. 在 `qa/schemas/response.py` 增加 `ProductFlavor` 模型，并给 `QAResponse` 增加 `detail` 和 `product_flavors` 两个可选字段。
3. 在 `qa/repository/contracts.py` 的 `KnowledgeRepository` 声明 `product_flavors(self, product_ids: list[str]) -> list[ProductFlavor]`。接口接收一组 ID，方便后续一次对比多款酒。

可以从这个最小结构开始：

~~~python
class ProductFlavor(Contract):
    product_id: str
    flavor_id: str
    label: str
    source_ids: list[str] = Field(min_length=1)

# 放入 QAResponse
detail: Literal["flavor"] | None = None
product_flavors: list[ProductFlavor] | None = None
~~~

`product_flavors=[]` 表示已查过但没有匹配记录。`None` 表示本轮没有拿到风味查询结果；如果是图数据库不可用，通过 `notices` 说明。用这两个状态区分“资料未收录”和“暂时查不了”。

**验收**：普通查询仍可用原来的参数构造响应；风味记录可以携带来源 ID。 [查询契约](../qa/schemas/query.py#L50) · [响应契约](../qa/schemas/response.py#L44) · [仓库接口](../qa/repository/contracts.py#L21)

## 第三步 · 实现 Neo4j 和 demo 仓库

**Neo4j 仓库**在 `qa/repository/neo4j.py` 实现 `Neo4jRepository.product_flavors()`。

1. 收到空的 ID 列表时返回 `[]`。
2. 复用第一步的 Cypher，从 `MATCH` 开始，分别将 `product_ids`、`dataset`、`snapshot` 换成 `$product_ids`、`$dataset`、`$snapshot`。
3. 调用 `self._read(cypher, product_ids=product_ids)`。现有 `_read()` 会传入项目归属和快照，并使用只读事务。
4. 用 `ProductFlavor(**row)` 转换结果。保留 `r.source_ids`，它指向这款酒与该风味之间的具体依据。

**demo 仓库**在 `qa/repository/demo.py` 实现同名方法。筛选 `self.dataset.tables["relations"]` 中类型为 `HAS_FLAVOR`、`head_id` 在目标 ID 内、且 `review_status == "accepted"` 的关系；用 `tail_id` 在 `self.catalog` 查标签名，用关系自己的 `source_ids` 构造记录。按 `product_id`、`flavor_id` 排序，便于和 Neo4j 对照。

**验收**：两个仓库输入 `["P046", "P001"]` 都只返回 `P046` 的两条标签，输入 `[]` 都返回空列表。 [Neo4j 读取方法](../qa/repository/neo4j.py#L30) · [demo 数据访问](../qa/repository/demo.py#L13)

## 第四步 · 把风味问句路由到产品详情

修改 `qa/service/understand.py`，复用当前的酒名和业务 ID 匹配，以及 `QAService._resolve()` 的指代解析。

- 明确的「有什么香气」「香气是什么」「闻起来怎样」「口感怎么样」是第一版的识别范围。
- 命中一个明确酒款，或问句里有「这款」「第二款」时，设置 `intent="product"`、`detail="flavor"`，保留 `entity_ids`、`references_current` 或 `result_position`。
- 将明确的酒款风味问法放在通用知识判断之前。现有规则会将「P046 的香气是什么」按「是什么」分到知识问答，而「P046 有什么香气」会进产品详情。改完后应进入同一条风味路径。
- 在 `QueryUnderstander.analyze()` 中，可沿用明确问价的处理方式，让已经识别清楚的风味详情直接采用规则解析结果。「单宁是什么」继续走知识问答；「推荐几款有果香的干红」留给后续的偏好推荐。

**验收**：两种 P046 问法得到相同的产品 ID 和 `detail="flavor"`；会话里有唯一目标时，「这款酒有什么香气」沿用该目标，指代有歧义时提示补充酒名、年份或编号。 [规则解析](../qa/service/understand.py#L54) · [指代定位](../qa/service/chat.py#L53)

## 第五步 · 合并查询结果并生成回答

在 `qa/service/chat.py` 的 `QAService._run()` 找到产品详情分支。在 MySQL 返回 `response.products` 后，取**实际查到的** `product_id` 调用 `self.knowledge.product_flavors()`。将 `parsed.detail` 和风味查询结果写入响应。

- 原来的 `_related()` 可以继续补充 `ABOUT` 知识片段。新方法专门读取 `HAS_FLAVOR`。
- 风味查询遇到 `BackendUnavailable` 或 `DataVersionError` 时，参考 `_related()` 保留 MySQL 基础资料，并给出风味查询暂不可用的提示。
- 在 `_attach_sources()` 把风味记录的 `source_ids` 纳入现有来源收集流程，用 `self.facts.sources(ids)` 补齐出处。

在 `qa/service/answer.py` 的 `AnswerBuilder.facts()` 中，当 `detail == "flavor"` 时，按产品 ID 组织风味并优先展示，基础商品卡片放在后面。例如：

> P046 Jiajuan Marselan 的来源评价描述了深色莓果，并提到质地柔顺。 [S029]

目前风味标签保留来源中的字面描述。可先统一展示为「已收录风味」；只有资料明确区分时，再分成「香气」和「口感」。 [服务层和来源收集](../qa/service/chat.py#L135) · [事实回答模板](../qa/service/answer.py#L47)

## 第六步 · 按问句验收

在 `tests/test_backend.py` 中复用已有的 `DemoRepository` 和 `ConversationState`。先断言 `intent`、`product_ids`、`product_flavors` 和 `sources`，再检查回答文字。

| 问句或场景 | 预期 |
|---|---|
| `P046 有什么香气？` | 命中 P046，显示深色莓果，来源包含 S029 |
| `P046 的香气是什么？` | 同样走产品详情，返回相同的风味 |
| `P001 的口感怎么样？` | 命中 P001，风味为空列表，提示当前资料未收录 |
| 先查 P046，再问「这款有什么香气？」 | 沿用当前会话的 P046 |
| 新会话直接问「这款有什么香气？」 | 提示指定酒款 |
| 模拟 Neo4j 风味读取失败 | 能显示 MySQL 产品资料，并说明风味暂不可查 |
| 「单宁是什么？」与「列出 5 款干红」 | 分别进入知识问答和产品筛选。demo 模式下知识语义问答返回 `not_ready` 属于预期 |

在项目根目录用 PowerShell 运行：

~~~powershell
python -m unittest discover -s tests -v
~~~

离线通过后，用本机数据库配置核对两条主验收问句。下列命令采用项目已有依赖的 Python 环境。

~~~powershell
python -m scripts.check_backend --online
python -m qa 'P046 有什么香气？' --json
python -m qa 'P001 的口感怎么样？' --json
~~~

最后按项目 README 启动 Vue 页面，核对风味、来源和「这款」追问。 [网页启动](../README.md#启动网页) · [后端测试入口](../tests/test_backend.py) · [命令行参数](../qa/router/cli.py#L14)

## 单款风味完成后，扩展其他功能

| 下一项 | 实现方法 | 验收问题 |
|---|---|---|
| **两款酒对比** | 增加明确的对比意图和多产品 ID 解析。MySQL 批量取酒款，Neo4j 批量取风味，按 ID 对齐各自的规格和描述。当前单款详情对多个产品会要求澄清，因此为对比单独开分支。 | 「对比 P046 和 P047 的香气和酒精度。」 |
| **按偏好推荐** | MySQL 先按预算、酒型等硬条件确定候选；Neo4j 批量取标签，按有依据的标签匹配度排序，最后再按用户要求的数量截取。同分时可按 ID 稳定排序。 | 「推荐 5 款有莓果风味的干红。」 |
| **找相似酒** | 通过 `目标产品 → 风味 ← 候选产品` 找共享标签，去掉目标酒，再由 MySQL 核对价格及规格。解释相似之处时展示共享标签。 | 「找与 P046 口感相近、价格更低的酒。」 |
| **看某酒庄的风味分布** | 在 Neo4j 用 `Winery -[:PRODUCES]-> Product -[:HAS_FLAVOR]-> Flavor` 两跳找酒款，再用 MySQL 补规格。 | 「这家酒庄哪些酒有莓果风味？」 |
| **追溯回答依据** | 先展示 `HAS_FLAVOR` 上的直接来源；需要补充阅读材料时，再沿 `Document -[:HAS_CHUNK]-> Chunk -[:ABOUT]-> Product` 查该酒款的来源片段。 | 「为什么说 P046 有莓果风味？」 |

未记录风味的候选标为「风味未知」。现有预算规则继续适用，生成展示价仍要明确标注。如果以后增加配餐、聚餐或送礼推荐，先准备酒款级来源或有依据的通用搭配规则，再把它们加入匹配流程。 [图谱数据说明](../data/README.md#图关系与节点映射) · [两跳查询示例](../database/README.md#导入后查询示例)
