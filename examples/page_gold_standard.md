# page-gold-standard.md — 页级质量金标准（说明性示例）

本文件是 **说明性示例**，不是官方测试案例、不是预生成的正式答案，也不冒充平台页级金标准。它展示如何把“可核验的页面质量”写成逐页检查表，便于评审、用户或后续 Agent 独立复核本 Skill 的产物。

## 一页必须回答的六个问题

| 维度 | 通过条件 | 机读位置 |
|---|---|---|
| 叙事角色 | 本页明确承担 title / background / methods / result / limitation / conclusion 等角色，且页序能讲出主线 | `plan.json` 的 `slides[].role`；`content_map.json` |
| 单一主张 | 内容页只有一个核心 claim；标题是其短名词短语，不是“Key finding 1”或整段正文 | `slides[].claim` / `title`；`deck_consistency.json` |
| 证据逐字 | 每个数字/实质主张挂 `evidence.quote`，能在 `source_index.json` 中逐字定位 | `checks.evidence` / `content_map.json` |
| 数字与方向 | 页面数字、单位、增减方向、否定与证据一致；表格单元格逐值来自真实表格 | `numeric_audit.json` / `checks.claim_fidelity` |
| 视觉承载 | 真实图像或原生表格/图表有来源定位，不挤占正文、不拉伸；无占位图/编造曲线 | `build_report.json` / `structural_checks.json` |
| 讲解与导出 | 有 speaker notes（至少说明过渡、限制或可能追问）；有真实渲染或明确标注的代理预览 | `speaker_notes.json` / `render` |

## 最小示例的页级骨架（合成材料）

以下只对应 `examples/minimal_source.md`，用于说明检查粒度：

| 页 | 角色 | 主张/标题 | 证据 | 备注 | 视觉 |
|---|---|---|---|---|---|
| 1 | title | 文档标题（非 claims） | 无 | 一段开场与路线图 | 无 |
| 2 | result | “The structured condition improved the primary endpoint by 18.5% (control 10.0%).” | 含 18.5% 与 10.0% 的原文句 + locator | 说明对照和样本边界，不口述原文没有的数字 | 无图/表时只用文字 |
| 3 | conclusion | 用一句可核验的 take-home message；不得新增结果 | 对应原文句 + locator | 回到问题、指出适用边界 | 可放来源列表 |

实际运行时还要检查：页数等于约束、母版/版式/主题未改、`result.json` 含契约字段、`render_status` 与真实产物一致、`review_report.json` 的 error flag 为 0。任何无法定位的数字/图注都进入 exceptions/uncertainty，不能隐藏。
