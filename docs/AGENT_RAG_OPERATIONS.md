# Agent证据门禁与知识检索运行说明

当前版本把“能生成结构化JSON”“引用ID存在”“结论受来源支持”分开记录。前两项有程序校验；事实忠实度仍需独立人工标注或模型评审，当前评测显示未评估，不把ID有效率称为事实正确率。

## 证据不足时的行为

`needs_evidence` 是终态：本次任务不再进入审批或调用写工具，报告保留原因与补充材料建议，用户补充后应新建任务。

- 问题明确包含多产线、多设备，或者文本范围与表单产线不一致时，先要求按单产线、单设备拆分。当前没有实现联合诊断，旧评测中 `scope_separated` 的期望保留失败。
- 模型返回空列表、全部引用无效，或者生产窗口与设备上下文不足时，停止生成处置计划。
- 知识为空时仍保留有依据的统计诊断。当前写计划包含光学维护与抽检周期修改，需要检索到适用维护安全规定和抽检规则；缺少这些政策依据时，停止写计划。知识文档存在本身不等于适用当前动作。
- 计划是受控的光学故障处置模板；不支持的故障类型或低置信度假设需要进一步取证，不自动套用同一维修方案。

`state.evidence_assessment` 包含 `status/reasons/knowledge_available/diagnosis_available`、适用政策是否存在、引用ID校验结果及模型调用元数据。工单的标题、描述、设备、优先级全部存入动作参数；审批显示、计划摘要校验和执行读取同一份计划。

旧checkpoint可能缺少证据评估或完整动作参数。即使恢复位置已经到执行节点，也会转为 `needs_evidence`，要求新建诊断后重新审批，不会自动补写或更改已批准的旧计划。审批节点重入时保持持久审批对应的可恢复阶段，不把已批准任务重新置为等待审批；人工决定和计划摘要始终以SQL持久记录为准。

模型输出长度上限由 `LLM_MAX_OUTPUT_TOKENS` 实际传入模型客户端；`LLM_MAX_CONTEXT_CHARS` 控制拼接上下文的字符预算，按证据分数选择并截断段落，记录纳入和省略的证据数。字符预算不是精确Tokenizer计数。真实Token来自供应商的usage返回，成本未知为null。

## 选择检索模式

| 配置 | 行为 |
| --- | --- |
| `KNOWLEDGE_BACKEND=lexical` | 词法召回，无训练语义模型。没有查询词匹配时返回空列表，不强行召回四条。 |
| `KNOWLEDGE_BACKEND=milvus` + `EMBEDDING_BACKEND=hash_demo` | 用确定性字符哈希向量演示基础设施，只在词法候选内融合排序，不声称有真实语义理解。 |
| `KNOWLEDGE_BACKEND=milvus` + `EMBEDDING_BACKEND=sentence_transformers` | 使用指定本地模型的真实语义向量；需要安装 `agent-service[semantic]` 并配置 `EMBEDDING_MODEL_PATH`。 |

语义适配器只加载已存在的本地模型目录，设置 `local_files_only=True`，不会隐式下载模型或读取用户模型API Key。实际维度从模型读取；本地模型文件内容、维度和段落处理版本共同决定索引集合指纹，不会把新模型向量混入旧集合。

Compose的knowledge-mcp可设置 `INSTALL_SEMANTIC=true` 后重建，安装CPU语义依赖；设置 `EMBEDDING_MODEL_DIR` 为宿主模型目录，以只读方式挂载 `/models/embedding`，并选择 `EMBEDDING_BACKEND=sentence_transformers`。默认镜像仍不包含语义模型权重，也不会自动下载。

`KNOWLEDGE_MIN_DENSE_SCORE` 控制语义候选的余弦分数门槛，默认0.35；`KNOWLEDGE_MIN_LEXICAL_MATCHES` 控制词法匹配数。默认阈值是可配置起点，仍需用真实业务标注集校准，不能解释为已验证的生产阈值。

## 更新与故障恢复

知识SQL表仍是权威来源。首次检索时才连接Milvus和构建索引，初始化失败也进入明确的词法降级路径；短暂退避后后续请求会重新尝试连接，不需要重启进程。

`KNOWLEDGE_SYNC_SECONDS` 默认30秒。在同步周期内复用文档快照，不再对每个查询全表扫描。到期比较文档内容和版本的 `source_hash`，仅upsert变化的文档，并删除已从来源移除的索引项。搜索命中必须与当前快照的source_hash一致，避免用旧向量为另一版正文背书。旧模型集合不会自动删除，需确认不再使用后由运维清理。

这是一种面向小知识库的周期核对方案，允许同步周期内的陈旧窗口，没有实现CDC或海量文档摄取平台。当前段落来自预置知识表，未新增文档上传、OCR或自动切分产品功能。

## 复现实验

离线回归入口为 `evals/evaluate.py`：保留原80条样本与预期，另外运行8条边界场景，分开输出实际分母。完整流程仅包含批准与拒绝各一次，不能把该成功率解释为真实模型效果；历史在线三样本结果另列在JSON的historical字段。

独立检索入口支持多相关文档、同义表达与无关问题：

```powershell
.\.venv\Scripts\python.exe evals/retrieval_benchmark.py `
  --model-path '<已下载的本地模型目录>' `
  --output '.test-tmp/retrieval-comparison.json'
```

该脚本比较词法、哈希演示与真实本地语义模型的Hit@4、宏平均Recall@4、MRR和无关问题拒答率。它使用同一套业务知识、评分融合与阈值，在本地进行余弦排序，无需Milvus或远程LLM。样本是小规模人工编写的合成问题，结果不能当作Milvus容量测试、生产SLA或LLM事实忠实度证据。
