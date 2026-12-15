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

## 好作品

### 交付形态

提交包根目录即 Skill 安装目录，安装到 `/skills/weekly-skill` 即可使用：

```bash
python /skills/weekly-skill/scripts/run_pipeline.py \
  --input /input --output /app/output --work /app/work
```

提交包只含文本文件（`.md/.py/.json/.txt`），不含 PPTX/PDF/DOCX 二进制、凭据、API key 或符号链接；文件数与体积均低于限制。

### 核心设计

1. **确定性抽取式规划器**（`scripts/planner.py`）
   - 逐句抽取真实来源文本，按 slide role 评分并去重。
   - 主句预留策略：先保留结论/局限/背景/方法主句，再分配结果主句，避免结论句被误用为“Key finding 2”。
   - 支持中英文长度阈值、角色标签、来源定位与可选真实表格绑定。
   - 无法解析的编辑指令不猜测，进入 `ops_unparsed`。

2. **模板感知的可编辑构建**（`scripts/pptx_kit.py`）
   - 读取模板母版/版式/主题；仅删除示例页，新增页继承模板版式。
   - 标题/正文使用真实 placeholder；图片按比例适配；可选原生表格；讲稿、证据标记、页码为原生对象。
   - 以 XML part 哈希核验母版/版式/主题完整性；notes master 新增的主题文件不被误判为母版改动。

3. **部件级编辑**
   - 支持 `set_title`、`set_subtitle`、`replace_text`、`set_bullets`、`append_bullets`、`set_notes`、`add_notes`、`delete_slide`、`move_slide`、`duplicate_slide`、`replace_image`、`insert_slide`。
   - 只改请求对象，保留其余形状/备注/版式；生成前后快照，输出逐页差异。
   - 版本目录保存起始稿与最终稿，`rollback.py` 恢复并校验哈希。

4. **证据与数字核验**（`scripts/verify_export.py`）
   - 证据引文与真实 chunk 做规范化比对；支持省略号分段与字母数字归一化；定位修正会记录。
   - 数字审计不允许“幻灯片自己证明自己”：只从来源、证据、定位与任务元数据取允许集合，幻灯片中的捏造数字会被判为 error。
   - 结构检查覆盖页数、标题、讲稿、占位文本、文本溢出估计、图片比例、模板完整性。

5. **诚实渲染与降级**
   - 支持 LibreOffice/soffice、`office-renderer` 多种调用形式、`OFFICE_RENDERER_BIN`/`OFFICE_RENDERER_CMD`。
   - 无渲染器时不伪造 PDF，写明确标注的 Pillow 布局代理图，`render_status=proxy_only`，并保持 `status=partial`。
   - 缺少 `python-pptx` 时启用纯标准库 OOXML 降级（`scripts/fallback_pptx.py` + 文本化基础包），仍产出合法可编辑 PPTX、备注与常见编辑操作，并在 `build_report.json` 标记 `engine=fallback_ooxml`。

6. **契约镜像与诚实状态**（`scripts/result_io.py`）
   - 动态识别 `output_contract` 的 list/dict/schema/字符串形式，把每个键映射到结果或明确置 `null` 并写 `null_reasons`。
   - 记录 `contract_fields` 的映射方式与类型；状态使用 `complete/partial/failed/running`，`outcome=success` 仅在 `complete` 时成立。

### 文档与可复用性

- `SKILL.md`：触发条件、硬规则、工作流、输入输出、失败处理、依赖降级与局限。
- `README.md`：安装、快捷命令、目录结构、设计选择、回滚方式。
- `references/`：证据与核验规则、模板与编辑规则、workorder schema、失败目录。
- `examples/`：最小可运行示例，全部为合成文本并明确标注。

## 好效果

### 本地验证（合成材料）

以下均为本地合成测试，不是官方测评分数，也不代表真实论文实验结论：

| 测试 | 结果 |
|---|---|
| `scripts/smoke_test.py` 模板生成 | 6 页生成成功；模板母版/版式/主题未变；证据 10/10 通过；图片插入成功；`passed=true` |
| `smoke_test.py` 编辑 | 4/4 操作完成；删除 1 页，其余页保持/修改符合预期；回滚哈希匹配 |
| 合成 PDF 生成 | 5 页角色为 title/background/result/result/conclusion；证据 4/4 通过；无未核验项 |
| 合成中文生成 | 5 页角色正确；证据 5/5 通过；数字审计 0 问题 |
| 合成 CSV 表格 | 4×4 原生可编辑表格，单元格数值与 CSV 完全一致；数字审计 0 问题 |
| 无 `python-pptx` 降级生成 | 6 页合法 PPTX，可被 `python-pptx` 打开；标题占位符、独立备注、图片均正常 |
| 无 `python-pptx` 降级编辑 | 8 种操作全部完成（含复制/插入/移动/换图）；最终 8 页可正常打开 |
| 最小示例 | 3 页、证据 2/2 通过；无模板/无渲染器时如实返回 `partial` |
| `office-render` 图像输出分支（本地模拟接口） | 6 页 PNG 被识别为真实页面渲染；Pillow 汇编 6 页 PDF；`render_status=rendered`、`status=complete`；警告明确记录 PDF 为页面图汇编 |

### 诚实限制

- **官方测评尚未运行**：按要求“完成之后先不要提交，先通知我”，当前未调用 `playground submit`，因此没有官方得分。上述数字仅为本地合成验证。
- **官方数据集未取得**：任务元数据中有数据集引用，但本地 Wenyon 认证返回 401，未成功下载/检查该数据集；本提交不声称已经查看官方测试案例。
- **本地无 Office 渲染器**：本机未安装 `soffice`/`libreoffice`/`office-renderer`，本地结果均为 `render_status=proxy_only`，因此保持 `partial`；一旦评测环境提供渲染器，代码会走真实 PDF/PNG 路径并重新判定状态。
- **公开 GitHub 链接已提供**：[https://github.com/yangpei401-commits/academic-ppt-authoring-skill](https://github.com/yangpei401-commits/academic-ppt-authoring-skill)。仓库根目录即提交包根目录，`GITHUB_URL.txt` 第一行写入该链接；匿名访问已核验。
- **未提交二进制**：提交包只含文本；运行产物 PPTX/PDF/PNG 只出现在 `/app/output`。

### 复现入口

```bash
python submission/scripts/check_env.py

python submission/scripts/smoke_test.py --root /tmp/ppt-smoke
```

或按 `examples/README.md` 运行最小示例；或直接对真实输入运行 `run_pipeline.py`。
