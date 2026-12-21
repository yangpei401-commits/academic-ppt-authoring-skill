# innovation-boundaries.md — 与基线方案的差异和能力边界

## 对比口径

| 维度 | 无 Skill 的基础 Agent | 通用 `python-pptx` 包装 | 本 Skill |
|---|---|---|---|
| 运行预算 | 模型在排版、读文件、拼 JSON 上消耗多 | 不改变模型预算 | 抽取/构建/核验/导出确定性脚本；模型只写或修施工单 |
| 来源可核验 | 容易把摘要改写成新结论 | 通常只保证文件能打开 | 每个内容页挂逐字 `evidence.quote`、`source_id`、`locator`；不匹配项显式报告 |
| 数字/方向/否定 | 容易出现取整、漏单位、反向改写 | 未涉及 | `claim_fidelity` + 逐页数字白名单 + 表格单元格审计 |
| 模板继承 | 常重建母版或覆盖版式 | 需要自己写版式代码 | 只删示例页/追加 slide；母版、版式、主题哈希核验 |
| 图表来源 | 可能生成示意曲线或占位图 | 只能插入用户给的文件 | 真实嵌入图、DOCX media、带 caption 的真实 PDF 页裁图；原生图表只取真实源表数值列并逐值审计；不重绘无源数据 |
| 编辑可控性 | 常整份重写 | 缺少语义 diff | 部件级 ops、`edited_claims`、逐页 diff、快照与回滚 |
| 失败行为 | 报错即停或静默降级 | 抛异常 | 分阶段状态、`partial_reasons`、`ops_unparsed`、`uncertainty`；缺渲染器不伪造 PDF |
| 复现 | 依赖临时推理 | 依赖手写脚本 | 同输入、同选项下确定性输出；每步写入 `run_log.md` |

## 能力边界（不冒充）

- 本 Skill **不从无源像素重绘数据图**、不做 OCR 造数、不自动补造缺失实验值；只插入源文件中可定位的真实图像、表格、页裁图，以及从真实源表数值列生成的、逐值可审计的原生图表。
- 无 Office/LibreOffice 渲染器时仅输出明确水印的 Pillow 布局代理图和带 `LAYOUT PROXY` 水印的代理 PDF（`preview_kind=layout_proxy_pdf`），`render_status=proxy_only`，不声称完成真实 Office 渲染。
- 无法从 `case.json`/`task.md` 确定页数时默认 8 页并记录来源；不把默认值伪装成任务要求。
- `evidence.quote` 必须能在提取文本中逐字定位；PDF 是纯扫描件且 OCR 不可用时，明确记录 `ocr_unavailable`/`pdf_text_empty`，不臆造文本。
- `python-pptx` 不可用时走纯标准库 OOXML 降级；仍产出可编辑 PPTX 和原生表格，绑定的图表以原生数据表保留并明确记录 `chart_downgraded_to_table_in_fallback`；复杂动画、SmartArt 与主题级特效不保证保留。
- `review_report.json` 是启发式自检，不是官方评分；本地测试数值仅用于回归，不代表隐藏案例得分。

## 设计取舍

把“页面质量”拆成可核验的机械项（页数、证据、数字、母版、备注、结构告警、渲染状态）与模型负责的编辑判断（标题、claim、bullets、notes）。这样模型预算不会被文件解析和 XML 操作吃掉，也不会用不可复查的自由生成替代来源事实。
