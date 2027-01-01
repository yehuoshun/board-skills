---
name: board-knowledge-graph-merge
description: 把 Board（看板）的 AI 知识图谱从一个看板合并 / 迁移到另一个看板，并把概念、事实、关系、规律重新串联起来，而不是只搬条目。Use when the user asks to merge or migrate a knowledge graph / 知识图谱 / 知识库 into another board or the default knowledge base, and wants concepts/relations/rules interconnected and verified.
---

# Board 知识图谱合并（含概念 / 关系 / 规律串联）

把来源看板的 **fact / concept / relation / rule** 四层语义图合并到目标看板：ID 重新映射、同名去重、补齐引用、补跨层链接，并在写入后做引用完整性与数量校验。

脚本：`skills/board-knowledge-graph-merge/scripts/board_graph_merge.py`  
接口细节与坑位：`references/knowledge-api-notes.md`

## 前置条件

- 本机有可用的 `board` CLI（`board whoami` 正常），当前账号对来源和目标看板都有读写权限。
- Python 3.9+，只依赖标准库。
- 写入前确认目标看板 ID；默认知识库也当普通看板处理，不要写死任何 ID 到脚本或文档里。

## 不变量（先记住这几条）

| 层 | 字段 | 硬约束 |
|---|---|---|
| fact | 可核验命题，`metadata` 含 `epistemicStatus` / `subject` / `predicate` / `object` / `scope` / `rationale` 等 | 必须有 `name` |
| concept | 概念/实体，`metadata`: `aliases` / `category` / `factIds` | `factIds` 必须非空，且每条都指向**目标看板**存在的 fact |
| relation | 概念关系，`metadata`: `sourceConceptId` / `targetConceptId` / `relationType` / `factIds` | 两端必须是目标概念 ID，`factIds` 非空且指向目标 fact |
| rule | 跨概念规律，`metadata`: `conceptIds` / `pattern` / `patternType` / `supportFactIds` | `supportFactIds` 必须非空且用目标 ID；`conceptIds` 用目标 ID，源图本身没有概念链接时保留空数组（verify 记 warning，不算错） |

- 知识 ID 只在各自看板内有效：来源的每一条 ID（含概念 `factIds`、关系两端、规律 `conceptIds`、`supportFactIds`）都要映射，不能直接照抄。
- 写入走 `board apply-knowledge --from-file payload.json`，单批最多 100 条；`{"items":[...]}` 中每项 `operation: "upsert"`。
- **写响应里没有 `valid` 字段**（只有 `--validate-only` 有 `data.valid`）；成功判定看返回码 0 且 `data.items` 列表长度等于输入条数，再按 `inputIndex` 取 `knowledgeId` 建映射。
- upsert 以 layer + name 幂等，重复写会更新并递增 version 而非产生重复条目；映射落盘成功前崩溃，重跑最多多一次 update，不会多出重复节点。
- 网关会按字段值内容拦：任何值以 `wget` / `curl` + 空白 + 带点 token 开头就回 405 HTML，与本批体积无关。脚本已内置净化 / 二分 / 阶梯降级 / 隔离四层保护（见 `references/knowledge-api-notes.md`）。

## 推荐流程

设工作目录 `WORK`（放临时目录，别放仓库内）：

```bash
SCRIPT="skills/board-knowledge-graph-merge/scripts/board_graph_merge.py"
# Windows 下 board 是 .cmd 时：--board-cmd board.cmd 或完整路径；其余平台 --board-cmd board

# 1) 预览（dry-run，不写入；会导出两图并打印统计）
python "$SCRIPT" merge \
  --source <source-board-id> \
  --target-board <target-board-id> \
  --workdir "$WORK/merge"

# 2) 看预览输出：四层新增/复用数、conceptLinkHow / ruleLinkHow / ruleFactHow 分布、plan.json 里的 heuristicLinks
#    重点扫一眼 text / dst-text / similarity 的链接是否合理；来源看板的规则缺 conceptIds 时会读一次 board ls 按目录补

# 3) 真正写入（首片自动 validate-only；中途失败可用同一 workdir 续跑）
python "$SCRIPT" merge \
  --source <source-board-id> \
  --target-board <target-board-id> \
  --workdir "$WORK/merge" --apply

# 4) 合并后校验
python "$SCRIPT" verify --target-board <target-board-id> --workdir "$WORK/merge"
```

`--no-cross-links` 可关闭跨图主题关联；`--no-validate` 可跳过首个批次写入前的预检（不建议）。

脚本会把 `source.json`、`target_before.json`、`state.json`、分片 `payload_*.json`、`apply_report.json`、`verify_report.json` 写到 `WORK`；`verify` 会重新导出目标看板到 `target_after.json`。

## 串联策略（脚本做了什么）

1. **事实**：来源 fact 按名称与目标已有 fact 对照——同名复用目标 ID 不重复创建，其余按原 metadata / sources 新建。
2. **概念链接**：每条来源概念按以下优先级解析非空 `factIds`（全部映射为**目标**事实 ID）：
   - `own`：概念自带的 factIds；
   - `relation`：来源关系里以该概念为端点的事实引用；
   - `rule`：来源规律里引用该概念的事实引用；
   - `resource`：与概念同来源资源（`sources[].sourceId` / `resourceId` 相同）的来源事实；出处最硬，优先于全局文本匹配；
   - `text`：概念名 / 别名 / 描述与**来源事实**的 token 覆盖度（中文 bigram + 英文词），阈值 0.5，最多 3 条；
   - `dst-text`：与**目标既有事实**做同样文本匹配；
   - `similarity`：兜底，与所有可用事实按同样系数排序，≥0.55 取前 3，否则取最相近的 1 条。
   同资源来源在文本 / 相似度打分时也加 0.1 权重。兜底链接只指向真实存在的事实，**不伪造事实**；它们会记录在 `plan.json` 的 `heuristicLinks`，交付前应人工过一遍。
3. **概念写入**：同名概念不新建，与目标已有概念合并（aliases 取并集、factIds 取并集再补链接），其余新建。
4. **关系**：两端概念映射到目标 ID；来源关系缺 `factIds` 时按「两端概念链接事实的交集 → 同来源资源的事实 → 两端概念链接事实的并集」补齐（不再用全局第一条事实乱挂），并最多保留 20 条；端点概念映射失败的关系跳过并记入 `skipped`（verify 会报出来）。
5. **跨图主题关联**（默认开启）：来源概念与目标既有概念去括号后的基础名相同，或高置信包含（短名 ≥4 字符、长度比 ≥0.5）时，创建一条 `relationType=related` 的跨图关系，名字形如 `主题关联：<来源概念> → <目标概念>`，挂来源概念的链接事实。排除自环与「伞概念」（同一目标概念被 >3 个来源概念按包含命中时丢弃这些包含匹配）。
6. **规律**：`conceptIds` 缺失时依次用「同一来源资源下的来源概念 → 来源文档所在目录名与概念来源资源标题相同且同父目录的文档级概念」（目录信息用 `board ls -b <source> --json` 懒加载）补齐；`supportFactIds` 缺失时依次用「同来源资源下的来源事实 → 所选概念的链接事实」补齐，不再挂全局第一条事实。`supportFactIds` 为空会在 verify 报错；`conceptIds` 只有「有计划链接却没写进去」才报错，源图本身无概念链接时保留空数组，verify 记 warning。
7. **校验**：`verify` 检查每个来源条目的映射是否存在、所有 `factIds` / 关系两端概念 / `supportFactIds` 是否指向目标看板真实条目、导入概念是否非空、relation / rule / 跨图关联的链接字段是否非空、规律链接是否符合 `rule_links` 计划、跨图关联是否成立，以及四层数量是否等于「合并前 + 本次新建」。
8. **网关保护层**（写入路径统一实现，四层都走）：命中网关模式的值加前缀 `示例命令：` 保留原文 → 整批 405 时二分拆批定位 → 单条仍 405 依次丢 `excerpt`、丢 `sources` → 都失败则落 `quarantine_<tag>.json` 并记 `waf_guard`，结果 `knowledgeId` 为 `null`，调用方跳过映射。净化 / 降级 / 隔离三类计数进 `summary` 与 `verify_report.json` 的 `wafGuard`；`verify` 把隔离条目单列，不算「未映射」错误。离线自测：`python skills/board-knowledge-graph-merge/scripts/test_waf_guard.py`。

## 交付回报

给用户的结果至少包含：

- 四层 before / source / created / reused / after 统计（concept 另报链接 `how` 分布与相似度兜底条数；rule 另报概念/事实链接 `how` 分布）。
- 去重了哪些同名事实 / 概念（2 条同名概念如何合并 aliases 与 factIds）。
- 跨图主题关联条数与例子；是否用了 `--no-cross-links`。
- `verify` 的 `errors` 是否为 `[]`。
- 网关保护层三档计数：净化（哪些字段、原文摘要）、降级（哪条、丢了哪段）、隔离（哪条、文件路径、为什么不自动改写）；隔离为零也要写「0」。
- 可选：在目标看板创建一条执行记录 craft（数据源、目标、统计、串联规则、校验结论），便于回溯。
- 若产生临时工作目录，交付前按工作区规则清理或说明保留原因。

## 常见坑

- **写响应判断错**：拿 `valid` 判写成功会误判失败并重复提交，版本号涨到 3；只认 `data.items` + 长度 + `inputIndex`。
- **405 被当成限流 / 登录过期**：其实多半是网关按字段值内容拦（`wget`/`curl` + 带点文件名开头）。别去刷新登录、别把批次改小、别去改内容语义；净化由脚本负责，隔离条目要在交付里点名。日志里出现 `被网关拒绝` 与 `隔离` / `降级` 就是它。
- **写失败自动重试**：只有在返回码非 0 / 超时才重试；解析失败不要重试，先看原始响应。
- **概念缺 factIds**：服务端会拒收；先走链接计划再写入，别把空数组送上去。
- **规律 / 关系 / 跨图关联缺链接**：来源 metadata 为空时不要挂全局第一条事实充数；按同资源 / 目录 / 端点概念链接补齐，verify 会校验非空与计划一致性（规律 `conceptIds` 例外：源图本身无概念链接时保留空数组，记 warning）。目录级补链接需要 `board ls` 可读来源看板，失败只跳过目录兜底并打日志（此时缺链接会在 verify 报出来）。
- **来源资源引用**：concept / relation / rule 的 `sources` 统一置空；fact 的 sources 裁剪为 `sourceType/sourceId/excerpt` 后保留。
- **续跑**：同一 workdir 重跑会从 `state.json` 跳过已完成条目；不要手工改 state 里的 ID 映射。workdir 绑定看板：`state.json` 的 `source_board` / `target_board` 或 `target_before.json` 的 `boardId` 与本次参数不一致时会直接报错退出，必须换一个干净 workdir（别拿测试或别的看板的 workdir 复用）。
- **dry-run 合成 ID**：预览时新建条目使用负 ID 占位，只用于统计，不会写入；真实 ID 以 apply 响应为准。
- **不要直接复制看板 ID**：脚本和文档里的 `<source-board-id>` / `<target-board-id>` 是占位符。
