# X2Strategy Skill 详细功能说明

## 一、整体概述

**X2Strategy** 是一个量化金融 Agent Skill，其核心能力是将**任意研究输入**（PDF 论文、Markdown 草稿、DOCX 研报、纯文本）自动转化为**可执行的 Backtrader 交易策略代码**，并执行回测、生成诊断报告。整个管线分为两大核心能力模块：

```
任意输入 → PaperContent → StrategySpec → Backtrader代码 → 回测 → 诊断报告
```

---

## 二、核心模块：paper2spec（论文→策略规格）

### 第一步：输入格式自动检测

**位置**: `paper2spec/parser.py` 中的 `aparse_document()` 函数

| 格式 | 扩展名 | 解析方式 |
|------|--------|---------|
| PDF | `.pdf` | PyMuPDF 提取文本 |
| Markdown | `.md` / `.markdown` | 直接读取文件文本 |
| DOCX | `.docx` | python-docx 提取段落 |
| 纯文本 | `.txt` | 直接读取 |

系统根据文件扩展名自动分发到对应的解析函数，无需手动指定。

---

### 第二步：Stage 1 — 解析器（Parser）：文档 → PaperContent

**功能**: 从文档中提取三个核心部分：**方法论(methodology)**、**数据描述(data_description)**、**信号逻辑(signal_logic)**，以及标题、摘要。

有两种互斥模式：

#### Mode A（内置/直接模式，默认）

```
PDF → pymupdf4llm 提取文本 → 全文 Markdown
                                    │
                          ≤100K字符 → 直接使用全文
                          >100K字符 → 截断：前90K + 后10K
                                    │
                                    ▼
                          3 个并行 LLM 调用：
                          asyncio.gather(
                            methodology_prompt,
                            data_description_prompt,
                            signal_logic_prompt
                          )
                                    │
                                    ▼
                              PaperContent
```

- 标题和摘要通过正则表达式启发式提取（无 LLM 开销）
- 3 个 LLM 调用**并行执行**（asyncio.gather）
- 速度：每篇论文约 20-60 秒

#### Mode B（Agent/FAISS 语义检索模式）

```
PDF → pymupdf4llm 提取文本
         │
         ▼
RecursiveCharacterTextSplitter (chunk_size=1500, overlap=200)
         │
         ▼
FAISS 索引 (bge-small-en-v1.5, 384维, CPU, 归一化)
         │
         ▼
每个部分用 5-6 个领域特定查询做语义检索  →  去重片段  →  LLM
         │
         ▼
   PaperContent
```

- 适用场景：论文 >100 页，或 Mode A 遗漏细节时
- 速度：约 60-120 秒
- 模式选择由系统自动决定，不询问用户

---

### 第三步：Stage 2 — 提取器（Extractor）：PaperContent → StrategySpec[]

这是整个系统的核心，采用**5 层 LLM 提取架构**。每层是独立的 LLM 调用，层层递进。

#### Layer 0：策略检测

**输入**: `title` + `abstract` + `methodology` + `signal_logic`
**输出**: `List[StrategyBrief]`（每个包含 `name`, `strategy_type`, `brief_description`, `differentiation`, `key_section_hints`）

- 判断论文包含多少个**独立可实现的**策略
- 保守策略：参数变体不算独立策略，只有根本不同的信号逻辑才算
- 如果只检测到 1 个策略 → 走单策略路径
- 如果检测到 N>1 个策略 → 走多策略路径，Layer 1-4 **按策略并行执行**

#### Layer 1：元数据 + 数据需求 + 性能指标

**提取内容**:
- `strategy_name`：策略名称
- `strategy_type`：技术面(technical) / 基本面(fundamental) / 混合(hybrid) / 多资产(multi_asset)
- `asset_class`：资产类别
- `description`：核心交易思路的 2-4 句话描述
- 数据字段：`price_data`, `volume_data`, `fundamental_data`, `alternative_data`
- `lookback_period`, `data_frequency`, `data_source`, `time_period`
- `universe_assets`（资产池）, `universe_selection_criteria`（选股条件）
- `expected_sharpe`, `expected_return`, `max_drawdown`（论文报告的性能指标）
- `needs_human_review`：标记需要人工确认的歧义字段

#### Layer 2：指标/因子提取

**提取内容**: `List[Indicator]`，每个包含：
- `indicator_id`：唯一标识符
- `name`：可读名称
- `category`：技术面 / 基本面 / 衍生
- `formula`：计算公式的自然语言描述
- `latex`：LaTeX 公式
- `inputs`：输入数据字段
- `parameters`：参数（如 `{"period": 20}`）
- `scope`：时间序列 / 横截面
- `output_type`：输出类型（标量/布尔/排名/向量/矩阵/序列）
- `data_semantics`：数据语义（价格序列/收益序列）
- `executable_explanation`：可执行解释

#### Layer 3：逻辑管线

**提取内容**: `List[LogicStep]`，每个步骤包含：
- `step_id`, `description`
- `function`：操作类型（filter / rank / quantile_sort / condition / threshold / crossover 等）
- `scope`：时间序列 / 横截面 / group内
- `inputs`：输入来源
- `parameters`：参数
- `expression`：逻辑表达式
- `output`：输出名称
- `output_type`：输出类型

这层描述的是**如何将指标转化为交易信号**的完整逻辑管线。

#### Layer 4：执行计划 + 风控

**提取内容**:
- `List[ExecutionPlan]`，每个执行计划包含：
  - `trigger`：触发条件（时间驱动 / 信号驱动，频率，延迟K线数，价格类型）
  - `action`：交易动作（信号来源，逻辑，默认动作）
  - `position_sizing`：仓位管理（方法，最大仓位%，总敞口，多空结构，仓位计算步骤 `List[SizingStep]`）
- `risk_management`：风控规则列表
- `executable_explanation`：整体可执行解释
- `needs_human_review`：需要人工确认的问题

#### 多策略并行化

当 Layer 0 检测到 N>1 个策略时，每个策略的 Layer 1-4 提取**并行执行**（`asyncio.gather`），每个策略注入独立的 `strategy_focus` 上下文块，确保互不干扰。

#### 后处理

提取完成后，`_postprocess_spec` 函数进行：
- 推断 `output_type` 的正则维度（vector/matrix/series/label）
- 将最终权重向量规范化为 `portfolio_weights`
- 为直接权重策略自动补全 `position_sizing.steps`

---

### 第四步：渲染输出

`paper2spec/render.py` 将结构化数据渲染为：
- `content.md`：论文内容的人类可读 Markdown 摘要
- `spec.md`：策略规格的人类可读 Markdown 摘要

两种格式（JSON + Markdown）同时输出，满足机器处理和人类阅读的需要。

---

### 第五步（可选）：策略修复/审计

在生成代码之前，需要执行质量审计流程：

#### 5a. 读取 `references/extraction_quality.md`

这是一个详细的质量规则文档，定义了：
- **证据优先级**：论文原文 > 策略上下文 > 用户指令文件 > 已提取的 content/spec > Operator Pitfall 索引
- **需求确认规则**：公式/常量缺失时，写出 `needs_human_review` 而不是自己编造
- **不能从记忆中重构公式**，必须依据原文

#### 5b. Operator Pitfall 检索

`paper2spec/operator_pitfall.py` 通过语义相似度检索：

1. 将草稿 spec 按组件（indicators / logic_pipeline / execution_plan / expected_performance）拆分成独立查询
2. 对 `paper2spec/resources/operator_pitfall_index.md` 中的已知坑点条目做 FAISS 语义搜索
3. 返回高于阈值的匹配条目，作为审计检查清单
4. 修复时，LLM 读取匹配到的坑点上下文，对照检查，而不是自己从全文挑选

#### 5c. Human-in-the-loop

如果提取结果中有 `needs_human_review` 未解决项，通过交互对话框询问用户。确认完毕后才进入代码生成。

---

## 三、核心模块：spec2code（策略规格→代码生成）

### 第六步：读取 StrategySpec

Agent 读取 `spec.json`，理解策略的每个组成部分以及它们如何映射到 Backtrader：

| Spec 概念 | Backtrader 映射 |
|-----------|----------------|
| 技术指标 (Indicator) | `bt.indicators.SMA/RSI/MACD/...` 在 `__init__()` 中定义 |
| 自定义/复合指标 | 定义 `bt.Indicator` 子类或内联计算 |
| 横截面指标 | 在 `next()` 中跨数据源计算 |
| 逻辑管线 (LogicStep) | 映射为 `next()` 中的条件判断和操作 |
| 执行计划 (ExecutionPlan) | 映射为 `self.buy()` / `self.sell()` / `order_target_percent()` |
| 仓位管理 (PositionSizing) | 映射为 `self.broker.getvalue()` 计算 |

### 第七步：生成代码

基于 `assets/backtrader_template.py` 模板，生成单个独立的 Python 文件，包含：

1. **导入**：`backtrader`, `yfinance`, `datetime`, `json`, `matplotlib`(Agg 模式)
2. **数据加载（带本地缓存）**：从 yfinance/akshare/FRED 等下载数据，缓存到本地
3. **Strategy 类**：`class MyStrategy(bt.Strategy)`，包含 `__init__()`(指标定义) 和 `next()`(交易逻辑)
4. **Cerebro 设置**：Broker 配置、分析器(analyzers)、初始资金
5. **指标输出**：打印关键指标为 JSON
6. **可视化输出**：保存权益曲线、回撤图、指标图到 `results/`
7. **佣金对比**：保存 0%、0.01%、0.05% 佣金率下的权益曲线对比图
8. **`if __name__ == "__main__"` 入口守卫**

生成策略类型判别：
- **signal** 类型：输出由 `execution_plan` 定义（分类标签/排序分数/预测/方向分数）
- **allocation** 类型：输出为目标敞口/直接组合权重（可负可不归1，不自行归一化）
- **hybrid** 类型：先选择/排名/预测，再分配

### 第八步：代码验证

`spec2code/validator.py` 执行三级检查：

| 层级 | 检查内容 | 严重程度 |
|------|---------|---------|
| **Level 1** | AST 语法检查（`ast.parse`） | 硬错误 |
| **Level 2** | 结构检查：是否有 `import backtrader`、是否有 `bt.Strategy` 子类、是否有 `Cerebro` 运行器、是否有 `__main__` 守卫 | 警告 |
| **Level 3** | 指标存在性检查：通过 `inspect.getmembers` 反射 `bt.indicators`，确认引用的指标真正存在 | 硬错误 |

验证不通过则最多进行**一轮定向修复**，仍失败则停止并报告用户。

### 第九步：回测执行

以子进程方式执行生成的策略代码：
- 设置超时（默认 300 秒）
- 捕获 stdout/stderr
- 从 stdout 的 JSON 输出中提取性能指标

### 第十步：诊断报告

`spec2code/models.py` 中的 `DiagnosisReport` 对比回测结果与论文报告的预期：

- `match_status`：match（匹配）/ partial（部分匹配）/ mismatch（不匹配）/ no_expectation（无预期）
- `expected` vs `actual`：预期与实际指标的对比
- `deviations`：偏差列表
- `recommendations`：改进建议
- `summary`：总结

---

## 四、辅助功能

### 学术搜索

`scripts/search.py` 支持在 arXiv 和 SSRN 上搜索量化金融论文。

### JSON Schema 生成

`scripts/generate_schemas.py` 从 dataclass 模型生成 `schemas/paper_content.schema.json` 和 `schemas/strategy_spec.schema.json`。

### 一键分析

`scripts/analyze.py` 将 Stage1(解析) + Stage2(提取) 合并为一条命令，同时输出 JSON + Markdown 两份产物。

---

## 五、LLM 调用次数总结

| 配置 | LLM 调用数 |
|------|-----------|
| Mode A，单策略 | 3（解析器）+ 1（L0检测）+ 4（L1-L4提取）= **8 次** |
| Mode A，N 策略 | 3 + 1 + N×4 = **4 + 4N 次** |
| Mode B，单策略 | 与 Mode A 相同 = **8 次** |
| Mode B，N 策略 | 与 Mode A 相同 = **4 + 4N 次** |

LLM 通信通过 `paper2spec/llm.py` 中的 litellm 封装实现，支持 OpenAI、Anthropic、DeepSeek、OpenRouter 等任意兼容模型。

---

## 六、输出产物清单

一次完整的端到端运行，输出目录结构：

```
library/<paper_slug>/
├── <原始文件>              # 自动复制的原始文档
├── content.json            # PaperContent（机器可读 JSON）
├── content.md              # PaperContent（人类可读 Markdown）
├── spec.json               # 提取后的策略规格（JSON）
├── spec.md                 # 策略规格（Markdown 摘要）
├── metadata.json           # 分析元数据
├── *_operator_pitfall_context.md  # Operator Pitfall 审计上下文（可选）
├── strategy_1.py           # 生成的策略代码
├── results/
│   ├── metrics.json        # 回测指标
│   ├── equity_curve.png    # 权益曲线图
│   ├── drawdown.png        # 回撤图
│   └── commission_comparison.png  # 佣金对比图
└── report.md               # 诊断报告
```

---

## 七、关键设计原则

1. **保守策略检测**：宁可将相似策略合并，也不过度拆分。参数变体不算独立策略。
2. **生成一次 + 最多一轮修复**：代码生成后失败最多修一轮，仍失败则报告用户，不无限循环修补。
3. **证据优先级**：论文原文 > 用户指令 > 已提取内容 > Pitfall 索引。绝不从记忆编造公式。
4. **Human-in-the-loop**：`needs_human_review` 项必须在代码生成前通过交互确认。
5. **LLM 不做 Pitfall 选择**：Pitfall 匹配通过 FAISS 语义搜索确定，LLM 只读取结果做审计，不自选。
