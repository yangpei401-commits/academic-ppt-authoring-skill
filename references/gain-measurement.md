# gain-measurement.md — 使用增益的公平对照规程

本文件定义如何验证“加载 Skill 后是否真的减少返工、提高可核验性”。它不是官方分数，也不宣称没有实测的收益。平台以相同输入、模板和预算做 A/B 对照时，可直接使用下表作为机读记录格式。

## 对照设置（四同）

1. **同输入**：同一篇论文/材料、同一模板或起始稿、同一 `case.json` / `task.md`。
2. **同约束**：同一 `slide_count`、受众、语言、时长与证据范围。
3. **同预算**：同一模型请求上限与墙钟上限；Skill 侧只把模型请求花在写/修 `slide-workorder.json`，抽取、构建、核验、导出不调用模型。
4. **同判据**：两边都用同一组核验脚本与人工抽查表，保留会话记录。

## 机读指标（逐页，可复算）

| 指标 | 计算方式 | 方向 |
|---|---|---|
| 页数符合率 | 实际页数 / 目标页数；精确约束时为 1/0 | B ≥ A |
| 证据逐字率 | `verified_items / evidence_items` | B ≥ A |
| 未验证证据数 | `verification.unverified_items` | B ≤ A |
| 数字审计错误数 | `checks.numeric_audit.issue_count` 中 severity=error | B ≤ A |
| 表格/图表数据核验数 | `numeric_audit.table_cells_checked`、`chart_values_checked` | 记录，不下降 |
| claim 忠实性错误数 | `checks.claim_fidelity.issues` 中 severity=error | B ≤ A |
| 母版零改动 | `template.master_unchanged == true` | B ≥ A |
| 模板/版式继承 | `build_report.layout_usage` 非空且母版/版式/主题哈希未变 | B ≥ A |
| 讲稿覆盖率 | 有 notes 且长度 ≥ 30 字符的页数 / 内容页数 | B ≥ A |
| 文本溢出告警 | `structural.issues` 中 `possible_text_overflow` 数 | B ≤ A |
| 重叠/出界告警 | `text_box_overlap` + `shape_out_of_slide_bounds` 数 | B ≤ A |
| 幻灯片可编辑性 | 非图片形状中含标题/正文/备注；无整页截图 | B ≥ A |
| 渲染诚实性 | `render.render_status` 与真实产物一致，不伪造 PDF | B ≥ A |

## 效率与返工指标

| 指标 | 记录方式 | 期望 |
|---|---|---|
| 墙钟耗时 | `run_log.md` 首尾时间与 `stage_times_seconds` | B ≤ A |
| 返工页数 | 评审记录中要求重做的页数 | B < A |
| 重排次数 | 交付后调整页序的次数 | B < A |
| 导出复查轮次 | 人工检查 PDF/PNG 的轮次 | B < A |

## 本地可复现实测（合成夹具，非官方分数）

本仓库自带 `scripts/self_test.py --full` 与 `scripts/smoke_test.py`，用于在安装环境确认以下基线行为；每次改动后重新运行并把输出路径写进会话记录：

| 检查 | 命令 | 期望 |
|---|---|---|
| 模板生成 smoke | `python scripts/smoke_test.py --root <tmp>` | 页数匹配、证据全部通过、数字审计 0、母版未变 |
| 编辑 smoke | `smoke_test.py --root <tmp>` | 操作完成、diff 可读、回滚哈希一致 |
| 随包快速回归 | `python scripts/self_test.py` | 12 项检查通过（含 page gold、扩展契约、代理 PDF 与 fake Office renderer） |
| 报告与契约 | `python scripts/self_test.py --full` | 额外端到端 smoke 通过、`result.json` 含契约字段、运行时 page gold 与 artifact manifest |
| A/B 机读对比 | `python scripts/benchmark_ab.py --baseline-dir <A> --skill-dir <B> --output ab_report.json` | 只在两边都有 `result.json` 时比较；不生成质量分 |

`benchmark_ab.py` 只读取两边的 `result.json`、`checks.json`、`review_report.json`、`content_map.json`、`page_gold_standard.json` 与 `artifact_manifest.json`，逐项报告差值（含 page-gold、artifact、cache、render、edit-diff 字段）并保留“未跑基线时 0 值不可解释”的 caveat；它不代替同预算模型运行。逐页运行时检查见每轮生成的 `page_gold_standard.json`/`.md`，示意性清单见 `examples/page_gold_standard.md`；人工评分与机读指标分开保存。

官方 A/B 结果仅在平台真实运行后产生；不要把本文件的本地合成测试写成平台增益。记录时至少保存：输入哈希、模板哈希、Skill 版本、命令、墙钟耗时、`result.json` 路径、`content_map.json` 路径、人工评审备注。
