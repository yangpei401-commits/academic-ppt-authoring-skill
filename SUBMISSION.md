# 提交说明：学术 PPT 生成与编辑 Skill

> 本提交是一个可复用的 Agent Skill，不是针对固定测评案例的预制答案或成品 PPT。所有示例与本地验证均为合成材料，并已明确标注“NOT real research / 非真实研究”。

## 好任务

### 真实问题

学术汇报场景里，Agent 生成或修改 PPT 的失败通常不是“不会写字”，而是以下问题叠加：

1. **证据链断裂**：结论、数字、图表来源没有落到具体页码/段落，读者无法核验，模型容易编造百分比、样本量或结论。
2. **模板被破坏**：重建幻灯片时覆盖母版、版式或主题，交付物看似能打开，实际不符合实验室/会议模板规范。
3. **不可编辑**：用截图拼成 PPT，后续无法改标题、改要点或补备注。
4. **编辑不可控**：直接重写整份文件，无法回答“改了哪一页、哪一段、为什么改”，也没有版本回滚。
5. **导出不诚实**：没有 Office 渲染器却声称已生成 PDF，或用示意图冒充真实渲染效果。
6. **异常不透明**：缺少模板、起始稿、来源文本或渲染器时静默降级，最终结果却标记为“完成”。

### 任务定义

把上述需求收敛为一个可在受限沙箱内运行的 Skill：

- 输入：`/input/case.json`、`task.md`、真实论文/材料/数据表、可选模板或起始稿。
- 工作区：`/app/work`；输出区：`/app/output`。
- 输出：可编辑 PPTX、真实 PDF/PNG 预览（若渲染器存在）、逐页证据映射、讲稿、逐页差异、版本记录，以及包含全部 `output_contract` 字段和诚实状态/不确定性/变更记录的 `result.json`。
- 运行预算：64 次模型请求、900 秒、单次 16384 token；本 Skill 的流水线是确定性的，零模型调用，不依赖临时推理。

### 适用边界与不适用

适用：有真实论文/文本/数据表、明确页数/受众/语言约束，需要生成或局部编辑可编辑 PPTX，并保留逐页证据、讲稿、差异和版本；可提供模板或起始稿。

不适用：没有真实材料却要求编造结果/数字/引用；只要视觉设计或动画、不要求来源可核验；要求从不可读的位图/扫描图精确取数却没有 OCR 或源表；要求把不可取数的曲线重绘成新数据图；运行环境不允许写入 `/app/work` 或 `/app/output`。遇到这些情况，本 Skill 会明确记录边界或 `partial`，不会用伪造内容补齐。

## 好作品

### 交付形态

提交包根目录即 Skill 安装目录，安装到 `/skills/weekly-skill` 即可使用：

```bash
python /skills/weekly-skill/scripts/run_pipeline.py \
  --input /input --output /app/output --work /app/work
```

提交包只含文本文件（`.md/.py/.json/.txt`），当前 43 个文件、约 843 KB，不含 PPTX/PDF/DOCX 二进制、凭据、API key 或符号链接；文件数与体积均低于限制。

### 核心设计

1. **确定性抽取式规划器**（`scripts/planner.py`）
   - 逐句抽取真实来源文本，按 slide role 评分并去重。
   - 识别 empirical/review/theory 文档类型并切换页序角色；综述使用 landscape/theme，理论论文突出 proposition/result。
   - 主句预留策略：先保留结论/局限/背景/方法主句，再分配结果主句，避免结论句被误用为“Key finding 2”；候选选择加入 MMR 多样性惩罚，支持要点优先同段/同节；跨节兜底增加主题词重合与摘要排除，避免把结果段的数字当成背景页要点。
   - 标题从 section 与 claim 的核心短语生成（不再机械使用 `Key finding N`），并在相对从句、介词短语处收束，避免截断成半个短语；重名自动加序号；讲稿补充过渡、限制、可能追问与证据定位。
   - 支持中英文长度阈值、角色标签、来源定位与可选真实表格/原生图表绑定；PDF 标题候选避开期刊页眉/图注；原生图表仅在任务提到 chart/plot 且真实源表有数值列时生成，每个绘图值回查源表。
   - 无法解析的编辑指令不猜测，进入 `ops_unparsed`。

2. **模板感知的可编辑构建**（`scripts/pptx_kit.py`）
   - 读取模板母版/版式/主题；仅删除示例页，新增页继承模板版式。
   - 标题/正文使用真实 placeholder；图片按比例适配；原生可编辑表格与原生柱状/折线图；讲稿、证据标记、页码为原生对象。
   - 以 XML part 哈希核验母版/版式/主题完整性；notes master 新增的主题文件不被误判为母版改动。
   - 修复无模板 bare deck 下标题文本框被误当作正文覆盖的问题，中英文 bare deck 均保留真实标题。

3. **部件级与语义编辑**
   - 支持 `set_title`、`set_subtitle`、`set_claim`、`replace_text`、`set_bullets`、`append_bullets`、`delete_bullet`、`compress_slide`、`set_notes`、`add_notes`、`delete_slide`、`move_slide`、`duplicate_slide`、`replace_image`、`insert_slide`，以及显式 `reorder_slides`、`translate_slide`、`adapt_audience`；自然语言翻译/换受众若无作者提供的新文本，明确记入 `ops_unparsed` 为 `requires_authored_rewrite`，不猜测生成。
   - 内容操作支持 slide 列表/范围；`replace_text` 支持全篇 `scope=all`。
   - `edited_claims`：编辑 workorder 可给出某页的新 claim/bullets/notes 与逐字 evidence，自动转换为 `set_bullets`/`set_claim`/`set_title`/`set_notes`，并在最终 PPTX 上重新做证据、数字、方向、否定与一致性校验。
   - `compress_slide` 只删除多余要点/截断主张并记录 removed/truncated，不编造新内容。
   - 只改请求对象，保留其余形状/备注/版式；生成前后快照，输出逐页差异；编辑后的逐页内容映射回来源 chunk，未匹配文本显式列出。
   - 版本目录保存起始稿与最终稿，`rollback.py` 恢复并校验哈希。

4. **证据、主张与数字核验**（`scripts/verify_export.py`）
   - 证据引文与真实 chunk 做规范化比对；支持省略号分段与字母数字归一化；定位修正会记录。
   - 双层内容契约：`evidence.quote` 必须逐字匹配；页面 `claim` 允许 Agent 压缩/换受众/翻译，但校验数字、增减方向、否定关系、单位变化、关联到因果的强化与情态强度；`claim_low_lexical_overlap` 仅作 warning。
   - 数字审计采用“逐页证据白名单”：只允许该页证据引文/定位、图表定位、任务元数据和文档标题候选中的数字；其他页面的数字不算合法来源。移除了早期 1–40 的统一放行，只显式允许当前页 id/生成标签与总页数元数据。
   - 表格单元格逐个对照真实来源表格，图表每个值逐个对照其绑定的来源表格；捏造数值为 error；实际 PPTX 文本与 workorder 的一致性由 `deck_consistency.json` 检查。
   - 结构检查覆盖页数、标题、讲稿、占位文本、文本溢出估计、文本形状重叠、过小字号、图片比例、模板完整性；figure locator 与页面 caption/label 做 weak 校验。

5. **诚实渲染、资源探测与降级**
   - 支持 LibreOffice/soffice、`office-renderer` 多种调用形式、`OFFICE_RENDERER_BIN`/`OFFICE_RENDERER_CMD`；读取 `environment/resources.yaml` 的 renderer 提示。
   - OCR 与渲染设置总时间预算（`PPT_OCR_BUDGET_SEC`、`PPT_RENDER_BUDGET_SEC`），避免最坏情况越过 900 秒执行预算；预算耗尽显式记录。
   - 支持 PDF 真实页面裁图：PyMuPDF 优先；无 PyMuPDF 时用 Poppler `pdftotext -bbox-layout` + `pdftoppm` + Pillow 裁出带 caption 的真实页图；保证非 ASCII 工作路径可用。
   - DOCX 提取 `word/media` 真实图片并按邻近 caption 绑定定位；DOCX XML 回退也解析真实表格；XLSX 在无 openpyxl 时走 OOXML XML 回退（共享字符串、inline string、多数 sheet、合并表头填充）；PDF 表格使用可选 pdfplumber 或保守的 `pdftotext -layout` 回退。
   - 无渲染器时不伪造 Office 渲染，写明确标注的 Pillow 布局代理图与带水印的代理 PDF（`preview_kind=layout_proxy_pdf`、`layout_proxy_pdf_not_office_render`），`render_status=proxy_only`，并保持 `status=partial`；真实 PDF 会做 `pdfinfo`/`pdffonts`/`pdftotext` 的页数、字体嵌入与可提取文本检查，并记录 `renderer_attempts`。
   - 记录渲染器 manifest 的缺字体告警与空白预览页；图像型 renderer 汇编 PDF 时明确标注 `pdf_assembled_from_real_office_rendered_images`。
   - 模板不可读/损坏时不再让整次运行失败：回退到干净的 16:9 deck，在 `template_fallback` 与 `warnings` 中记录原因；模板槽位清单、主题字体/颜色/字号写入 `build_report.json`、`checks.json` 和 `result.json.template`。
   - 缺少 `python-pptx` 时启用纯标准库 OOXML 降级，仍产出合法可编辑 PPTX、备注、图片与**原生表格**，并标记 `engine=fallback_ooxml`；若计划含原生图表，降级为带明确提示的原生数据表 `chart_downgraded_to_table_in_fallback`。

6. **契约镜像、自检与诚实状态**（`scripts/result_io.py`、`scripts/review_report.py`）
   - 动态识别 `output_contract` 的 list/dict/schema/字符串形式，把每个键映射到结果或明确置 `null` 并写 `null_reasons`；扩充 deck/output_pptx/page_evidence/edit_log/quality_report/limitations 等别名。
   - `contract_validation` 对嵌套 schema 的 `type`/`required`/`enum`、`oneOf`/`anyOf`/`allOf`、`pattern`、长度/数值/数组边界、`const` 与 `additionalProperties:false` 做校验；类型不符、必填嵌套键缺失或枚举不符会写入 checks/exceptions 并将 complete 降为 partial。
   - 记录 `contract_fields` 的映射方式与类型；状态使用 `complete/partial/failed/running`，`outcome=success` 仅在 `complete` 时成立。
   - 顶层显式暴露 `version_history`、`deck_diff`、`speaker_notes`、`ops`、`ops_unparsed`、`limitations`、`deck_consistency`、`claim_fidelity`、`contract_validation`、`review_report`，以及 `page_gold_standard`、`artifact_manifest`、`stage_timings`、`tool_versions`、`cache`、`renderer_attempts` 与 `warnings_summary`。
   - 每次运行从实际 workorder、证据映射、核验结果、渲染结果和最终 deck 快照生成 `page_gold_standard.json`/`.md`：逐页记录期望主张、要点、数字、视觉绑定、讲稿、证据定位、预览路径与 pass/warn/fail 标记；这是复核辅助，不是预写答案或官方分数。
   - `artifact_manifest.json` 为所有真实输出文件记录 SHA-256、字节数、角色，并用 `path_self_check` 检查引用路径是否实际存在。
   - `review_report.py` 生成 advisory 质量报告；每个 flag 附具体 `fix`，`next_actions` 按 error/warning/info 排序，不冒充官方评分；新增通用/过长标题、要点过多、缺讲稿、表格过密和图表缺坐标轴检查。
   - 无模板主引擎 bare deck 增加克制的主题色竖条/标题线；fallback 同样保留标题、正文、页码与原生表格。
   - 媒体路径白名单：authored figure/edited image 必须位于 input/work/source/template 根内；可信外部路径需显式 `PPT_ALLOW_EXTERNAL_FIGURES=1`。

7. **质量优先的 Agent 编排模式**
   - `prepare_authoring_packet.py` 输出紧凑 packet（任务约束、按 section 分组的真实 chunk、图表、schema 与硬规则），支持 `--max-total-chars` 全局上限与任务关键词优先级；超限写 `packet_truncated`/`omitted_sections`。
   - `SKILL.md` 把“packet → Agent 写/修施工单 → validate → build”列为推荐路径，并给出可执行的页面写作配方（一页一个 claim、标题即核心名词短语、2–3 条短 support bullets、讲稿承担过渡/解释/限制）；耗时紧张时才回退到单命令确定性基线。这样模型预算只用于内容判断，抽取、构建、核验、渲染仍确定性运行。
   - Agent 可写更有叙事的 `slide-workorder.json`：压缩、换受众、翻译，但必须保留逐字 evidence quote；`validate_workorder.py` 在构建前检查证据、数字/方向/否定、表格、`edited_claims` 与 figure 路径。
   - 这使 Skill 同时具备确定性基线与模型编排能力，而不是把“改写”交给不可核验的自由生成。
8. **随包自测与可复算的增益记录**
   - `scripts/self_test.py` 覆盖编辑指令解析（含 insert/replace-image/requires-authored）、标题/讲稿、claim 数字/方向/单位/情态、逐页数字、表格单元格、原生图表绑定与值审计、`edited_claims`、packet 上限、扩展契约 schema、运行时 page gold、代理 PDF 与 fake Office renderer 路径；`--full` 额外运行合成 smoke。
   - 抽取缓存按“输入内容 + 提取器版本/选项”指纹复用 `source_index.json`/`figure_index.json`；记录 `cache.hit/reused/reason/key`，只改 workorder 时不必重跑 PDF/DOCX 提取，`--no-reuse-extraction` 可强制重跑。
   - 记录 `stage_timings`、`tool_versions`、`renderer_attempts` 与 `warnings_summary`；来源文本做 prompt-injection 样式扫描（`security_scan`），可疑文本只告警不改写证据，图片/编辑路径继续受 allowlist 限制。
   - `scripts/benchmark_ab.py` 只读取基线与 Skill 两边的结果文件，输出机读指标差值与 caveat（含 page-gold、artifact、cache、render 与 edit-diff 字段），不计算或伪造质量分。
   - `references/page-skeletons.md` 给出经验页序/页型检查表；分页不再静默压到 3–20 页，精确页数同时在生成与编辑模式检查。
   - 保守绑定一个真实源表/图表到内容页；图表支持柱/条/线/饼、坐标轴标题/单位/数据标签；PDF 表格剔除以 Table/Note/Source 开头的装饰行；图片 alt text 取自已绑定图注。
   - `smoke_test.py` 的合成图放入 input 根，验证媒体路径白名单与真实图插入。
   - `references/gain-measurement.md` 定义“四同”A/B 对照、逐页机读指标（证据逐字率、数字/claim 错误数、母版未动、结构告警、讲稿覆盖、墙钟耗时）和本地回归入口；明确区分本地合成自测与平台官方增益，不预填未经实测的分数。
   - `references/innovation-boundaries.md` 给出与“基础 Agent / 通用 python-pptx 包装”的差异表与能力边界（不重绘数据图、不 OCR 造数、缺渲染器不伪造 PDF）。

### 文档与可复用性

- `SKILL.md`：触发条件、硬规则、质量优先 authoring 工作流、确定性基线、输入输出、失败处理、依赖降级与局限。
- `README.md`：安装、快捷命令、目录结构、设计选择、回滚方式。
- `references/`：证据与核验规则、模板与编辑规则、workorder schema、Agent authoring playbook、增益测量规程、页级骨架、创新边界与能力边界、失败目录。
- `examples/`：最小可运行示例、编辑操作示例、`edited_claims` 示例与说明性的页级质量金标准；全部为合成文本并明确标注，不冒充正式案例结果或官方页级金标准。
- `CHANGELOG.md`、`LICENSE`：版本记录与 MIT 许可；`scripts/self_test.py` 随包提供本地回归入口。

## 好效果

### 本地验证（合成材料）

以下均为本地合成测试，不是官方测评分数，也不代表真实论文实验结论：

| 测试 | 结果 |
|---|---|
| `scripts/smoke_test.py` 模板生成 | 6 页；模板母版/版式/主题未变；证据 14/14 通过；图片插入成功；数字审计 0；`passed=true` |
| `smoke_test.py` 编辑 | 4/4 操作完成；证据 11/11 通过（编辑后快照回映来源）；diff 3 unchanged / 2 modified / 1 removed；回滚哈希匹配 |
| 合成 PDF 生成 | 5 页角色 title/background/result/result/conclusion；证据 4/4 通过；数字审计 0；deck 一致性通过 |
| 标题收束与结构告警 | smoke 生成标题不再以 “with … / in this synthetic …” 截断；6 页无溢出/重叠/过小字号告警 |
| 无模板任务状态 | 最小示例无模板且任务未要求模板：`partial` 仅来自 `render_status:proxy_only`，不再误报 `template_missing` |
| 合成中文生成 | 5 页角色正确；证据 5/5 通过；数字审计 0；标题保留；deck 一致性通过 |
| 合成 CSV 表格 | 4×4 原生可编辑表格；证据 1/1；16 个表格单元格逐值审计 0 问题 |
| 合成图表夹具 | 4 页；1 个原生柱状图（2 个系列、6 个绘图值）；`chart_values_checked=6`、数字审计 0；无图表值审计错误 |
| 图表 fallback 降级 | 强制 `PPT_SKILL_FORCE_FALLBACK=1` 时，绑定的图表以原生数据表保留；`chart_downgraded_to_table_in_fallback` 明确记录 |
| 抽取缓存 | 同一输入二次运行命中 `extract_sources reused fingerprint=…`，无需重跑 PDF/CSV 提取 |
| DOCX XML 表格回退 | 屏蔽 python-docx 后仍解析出 1 个真实表格，行为 `Method/Accuracy` 与 `Baseline/78.4` |
| A/B 机读比较 | `benchmark_ab.py` 对两个夹具输出生成 `ab_report.json`，只报告实测差值与 caveat，不生成质量分 |
| 最小示例 | 显式指定 case/task 后 3 页、证据 6/6、数字审计 0、deck 一致性通过；无模板/无渲染器时如实返回 `partial` |
| 无 `python-pptx` 降级生成/编辑 | smoke 降级路径通过；新增 `set_claim`/`delete_bullet`/`compress_slide`/全篇替换在本机两个引擎中均完成 |
| 双层主张核验 | 合法同义改写通过；把 18.5% 改为 19.5% 被 claim fidelity 与数字审计同时拒绝 |
| 严格数字/表格审计 | 使用仅存在于另一页的数字被判 error；捏造表格单元格 92% 被判 error |
| PDF 真实页裁图 | 用 fake-PyMuPDF 本地夹具验证 `kind=page_crop`、caption 绑定与 PNG 写出；真实 PyMuPDF 未在本机安装 |
| Authoring 工具 | `prepare_authoring_packet.py` 生成 1 文档/6 chunks packet；`validate_workorder.py` 对合法 workorder 通过、对捏造数字失败 |
| 资源探测 | 合成 `environment/resources.yaml` 被识别并提取 renderer 候选 |
| Poppler 页面裁图 | 无 PyMuPDF 的本机生成带 Figure caption 的 PDF，提取 `page_crop` / `pdftoppm_page_crop`（`Fig 1`），并成功绑定到生成的幻灯片；无 caption PDF 正确返回 0 |
| DOCX 图片/caption | 合成 DOCX 嵌入图片，提取 `docx_image`、`Fig 1`、`¶2 image (Fig 1)`、caption 与尺寸 |
| XLSX 无 openpyxl 回退 | 2 个 sheet、共享字符串、合并表头填充；`xlsx_xml_fallback`；pipeline 绑定 4×4 表并审计 8 个单元格 |
| `edited_claims` 编辑语义校验 | 正确改写：claim fidelity 1/1、证据 1/1、deck_edited passed；把 18.5% 改为 19.5%：claim/numeric error、status partial；claim+bullets 保持正确 |
| fallback 原生表格 | 强制 fallback 生成 4×4 原生 OOXML table，可被 python-pptx 打开；表格 16 单元格审计 0 问题 |
| 契约 schema 校验 | 嵌套 `type`/`required` 正确值通过；错误 content_map 类型产生 `contract_type_mismatch` 并失败 |
| 随包 `self_test.py` | 12 项 fast checks 全部通过（含 page gold、扩展契约、claim 单位/情态、代理 PDF 与 fake Office renderer）；`--full` 额外运行 smoke 通过 |
| 运行时 page gold | 每次 smoke 输出生成 `page_gold_standard.json`/`.md` 且与 workorder/证据/预览对应；`result.json` 和契约别名可读取 `page_gold_standard` |
| 代理 PDF 与假渲染器 | 无渲染器时输出带 `LAYOUT PROXY` 水印的 `presentation.pdf` 且 `preview_kind=layout_proxy_pdf`；fake Office renderer 的 1 页 PNG 被识别为 `rendered` 并汇编 PDF |
| 模板回退 | 损坏模板触发 `template_unusable_fallback_bare`，仍产出干净 16:9 deck 并记录 `template_fallback` |
| 新契约校验 | `oneOf`/`pattern`/`minItems`/`additionalProperties:false` 均产生预期错误或通过；旧嵌套校验回归通过 |
| 图表增强 | 真实源表可绑定为原生表或 pie/轴标题/单位/数据标签图表；PDF 表格装饰行清洗；图表值与表格值逐项审计 |
| `office-render` 图像输出分支（本地模拟） | 6 页 PNG 被识别为真实页面渲染；Pillow 汇编 6 页 PDF；`render_status=rendered`；警告记录 PDF 为页面图汇编 |

补充：`review_report.py` 在最终 smoke 输出上生成 advisory 报告（无 error flag，仅 proxy 渲染 warning），每个 flag 均带 `fix`；空白预览页与 renderer manifest 缺字体检查已接入，但本地无真实 Office manifest 可验证。

### 评分维度对照（自检，不是官方分数）

| 维度 | 本提交的可复核证据 |
|---|---|
| 实际效果 | 生成/编辑 smoke 覆盖页数、角色、证据、数字、讲稿、模板完整性、逐页 diff、运行日志与版本；`content_map.json` 支持逐页回查；原生图表/表格均来自真实源表并逐值审计；渲染器存在时导出真实 PDF/PNG，缺失时明确标 `proxy_only`。 |
| 使用增益 | 默认提供质量优先的 Agent authoring 路径和确定性快速基线；抽取指纹缓存降低二次构建成本；`references/gain-measurement.md` 给出“四同”对照与逐页机读指标，`benchmark_ab.py` 可复算差值。 |
| 创新增益 | 逐页证据契约、数字/方向/否定核验、模板哈希完整性、真实 PDF 页裁图、DOCX/XLSX 回退、原生表格与原生图表、局部编辑与回滚、提取缓存、claim-derived 标题；`references/innovation-boundaries.md` 说明与基础 Agent/通用库的边界。 |
| 可靠体验 | 单命令/分步调用均可；缺少模板、渲染器、字体、图片或输出契约字段时给出 `partial_reasons`/`uncertainty`/`null_reasons`；随包 `self_test.py` 可快速回归。 |
| 生态贡献 | `SKILL.md`、`README.md`、`references/`、`examples/`、可复用 `slide-workorder.json` schema、编辑 ops/edited_claims 示例、页级质量检查表与公开 GitHub 仓库；全部为文本资源。 |

### 诚实限制

- **官方测评不冒充本地结果**：平台历史已评分尝试中，0.4.0 attempt 166095 为 71.3333/100，0.5.0 attempt 174503 为 76/100，0.6.0 attempt 174758 为 72.3333/100。当前 0.6.0 包是随后做保守回退与解析修复的维护版，不预填新的官方得分，也不把本地合成验证写成平台 A/B 增益。`references/gain-measurement.md` 记录了可复算的对照口径，正式增益仍以平台真实运行为准。
- **官方数据集未取得**：任务元数据中有数据集引用，但本地 Wenyon 认证返回 401，未成功下载/检查该数据集；本提交不声称已经查看官方测试案例。
- **本地无 Office 渲染器**：本机未安装 `soffice`/`libreoffice`/`office-renderer`，本地结果均为 `render_status=proxy_only`，因此保持 `partial`；一旦评测环境提供渲染器，代码会走真实 PDF/PNG 路径并重新判定状态。
- **本地无真实 PyMuPDF**：PDF 页面裁图分支用 fake-PyMuPDF 夹具验证（caption 绑定、PNG 写出、locator），同时实现了不依赖 PyMuPDF 的 Poppler 回退并在本机用带 caption 的合成 PDF 实测通过（`pdftoppm_page_crop`）；真实矢量 PDF 的裁图效果仍建议在装有 PyMuPDF 的环境复核；嵌入位图与 `pdftotext` 路径已本地验证。
- **XLSX 公式/图表未覆盖**：无 openpyxl 时只读取缓存值/共享字符串/内联字符串与合并单元格；公式无缓存值、legacy `.xls`、图表和复杂样式需人工核验。
- **advisory 报告不冒充分数**：`review_report.json` 只是启发式自检；本地没有与基础 Agent 的正式 A/B 对比，使用增益以平台实际测评为准。
- **公开 GitHub 链接**：[https://github.com/yangpei401-commits/academic-ppt-authoring-skill](https://github.com/yangpei401-commits/academic-ppt-authoring-skill)。本地 `submission/` 已准备并同步 0.6.0 提交包（43 个文件，仓库根目录即提交包根目录，`GITHUB_URL.txt` 第一行写入该链接）；公开仓库默认分支 `main` 已更新到 0.6.0。
- **未提交二进制**：提交包只含文本；运行产物 PPTX/PDF/PNG 只出现在 `/app/output`。

### 复现入口

```bash
python submission/scripts/check_env.py

python submission/scripts/self_test.py --full

python submission/scripts/smoke_test.py --root /tmp/ppt-smoke
```

或按 `examples/README.md` 运行最小示例；或直接对真实输入运行 `run_pipeline.py`。
