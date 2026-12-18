# board-skills

Board 平台相关的可复用 Agent Skills。

## Skills

| Skill | 说明 |
|---|---|
| [board-knowledge-graph-merge](skills/board-knowledge-graph-merge/SKILL.md) | 把 Board 知识图谱（概念 / 事实 / 关系 / 规律）合并到另一个看板，含 ID 映射、去重、概念-事实-关系-规律串联、跨图主题关联与写入后校验 |
| [board-link](skills/board-link/SKILL.md) | 管理 Board 看板之间的只读关联（Board2Board）：查看关联列表与残留文件夹、建立关联并可挂到已有分组下、解除关联并处理残留、查看看板关联网络 |

## 使用方式

每个 skill 目录包含 `SKILL.md`（触发条件与流程）和 `scripts/`（可选脚本）。把 skill 目录放入你的 agent skills 目录，或直接按 `SKILL.md` 的流程执行脚本即可。

- 依赖：本机可用的 `board` CLI（Board 平台命令行）与 Python 3.9+。
- 文档与脚本里的 `<source-board-id>` / `<target-board-id>` 都是占位符，不包含任何真实看板 ID、账号或数据。
