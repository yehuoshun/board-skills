---
name: board-link
description: 管理 Board 看板之间的「关联看板」（Board2Board 只读关联）——查看某个看板关联了哪些看板、把另一个看板作为只读关联加进来（可选挂到某个分组/文件夹下）、解除关联并处理残留只读文件夹、查看看板关联网络。Use when the user asks to link / unlink boards, 关联看板、添加/删除关联看板、把某看板挂到知识库或数据源文件夹下、查看 board 关联网络。
---

# Board 关联看板（Board2Board）

把看板 A 作为**只读关联**挂到看板 B 上：B 的目录树里多一个只读文件夹（如「数据源」下），里面是 A 的实时内容，A 的内容改动会同步显示。关联由 Board 平台的 `linked-boards` 接口维护，本脚本封装了「查看 / 建立 / 解除 / 网络」四个动作。

脚本：`skills/board-link/scripts/board_link.py`（只依赖标准库 + board CLI）

## 前置条件

- 本机有可用的 `board` CLI（`board whoami` 正常），当前账号对目标看板有写权限。
- Python 3.9+。
- 文档与脚本里的 `<board-id>` / `<source-board-id>` 都是占位符，不写死任何真实看板 ID。

## 几个必须先知道的事实

| 主题 | 事实 |
|---|---|
| 建立关联 | `POST /boards/{target}/linked-boards`，body `{"boardId": "<source>"}`，返回 `{alreadyExists, boardItemId, groupId, linkedBoardId}`；重复 POST 幂等（`alreadyExists=true`） |
| 关联文件夹 | 建立在目标看板的**根目录**，是一个 `isReadonly=1` 的只读分组，`readonlySourceId` 指向绑定；它和普通分组不同，`name` 改不了、不能用 PATCH resource-groups 改 |
| 移到分组下 | 用 `board mv <groupId> <分组路径> -b <target> --json`（对只读关联文件夹这一步是允许的），移进去后 `board ls -d` 里可能以 `virtual:数据源/<name>` 这种虚拟条目出现，按 `path` 字段为准 |
| 解除关联 | `board source delete -b <target> --source-id <sourceBindingId> -y`；没有可用的 `DELETE /boards/{id}/linked-boards/{bid}` 路由（404） |
| 解绑后残留 | 解绑后只读分组不会自动消失，变成 `isReadonly=0` 的空壳分组，需要 `board delete-folder <groupId> -b <target> -y` 或手工处理；脚本按 `--cleanup` 决定 |
| 只读残留判定 | 只看「`isReadonly=1` 且不在 linked-boards 且没有对应 source 绑定」——语雀书等非看板来源也会生成只读分组，那类有 source 绑定，**不算**残留 |

## 推荐流程

设 `WORK` 为临时目录（放 `tmp/<任务id>/`，别放仓库里）：

```bash
SCRIPT="skills/board-link/scripts/board_link.py"
# Windows 下 board 是 .cmd 时：--board-cmd board.cmd 或完整路径

# 1) 查看当前关联了哪些看板（含文件夹路径、绑定 id、是否有残留）
python "$SCRIPT" list -b <board-id>

# 2) 建立关联（默认挂在目标看板根目录；加 --move-into 挂到已有分组下）
python "$SCRIPT" add --target-board <board-id> --source-board <source-board-id> --move-into 数据源
# 先看一眼不写：加 --dry-run

# 3) 解除关联（默认 keep 保留残留文件夹；要一起删用 --cleanup delete）
python "$SCRIPT" remove --target-board <board-id> --source-board <source-board-id> --cleanup delete

# 4) 看关联网络（nodes / edges，谁指向谁）
python "$SCRIPT" network -b <board-id> --json
```

所有子命令都接受全局参数 `--board-cmd`（或环境变量 `BOARD_CMD`）。

## 串联策略（脚本做了什么）

1. **list**：`GET /boards/{id}/linked-boards` + `board get-board --json` 的 groups + `board source list --json` + `board ls -d --json` 的 folders，合成每个关联的 `{linkedBoardId, title, groupId, groupPath, sourceBindingId, readonly, ...}`，并单独列出 `orphanFolders`（只读且无绑定、无 linked 记录的疑似残留）。
2. **add**：先 `list`，已关联则直接回报「已关联、无需重复」；否则 `POST linked-boards`；若给了 `--move-into`，再 `board mv <groupId> <分组> -b <target> --json`。移动失败不影响关联本身，会提示手工重试命令。
3. **remove**：从 `linked-boards` 找到该 source 的 `sourceBindingId`，`board source delete`；解绑后按 `--cleanup` 处理残留分组：`keep`（默认，保守不删）/ `move-to-root` / `delete`（`board delete-folder`）。
4. **network**：`GET /boards/{id}/network`，打印 edge 列表。

## 交付回报

- 操作前后 `list` 的关联数量与路径（关联的看板 id、groupId、folder 路径、source 绑定 id）。
- 是否发生写入（dry-run / 实际写入）、是否移动成功、是否触发 `alreadyExists`。
- 解绑时残留文件夹的处理方式（keep / move-to-root / delete）及结果。
- 若产生临时目录，按工作区规则清理或说明保留原因。

## 常见坑

- **解绑后链接列表空了但文件夹还在**：只读分组要单独处理，别以为解绑就等于删干净。
- **`sourceBindingId` 才是解绑要的 id**：`board source list` 里的 `id` 就是它，不是 `groupId`，也不是看板 id。
- **`board ls -d --json` 的 folder id 可能是 `virtual:...`**：刚移动或刚建完的只读文件夹常以虚拟条目返回；脚本按 `path` 字段匹配，别把 `virtual:` 前缀当真实文件夹 id。
- **往只读分组里 mv 普通内容会被 409 拒绝**（「系统同步分组不可手动修改」）；只有把只读关联文件夹本身 mv 到普通分组下是允许的。
- **不要手改只读分组名**（PATCH resource-groups 对它是 409）。
- **别把非看板来源的只读分组当残留删掉**：先看 `source list` 里有没有指向它的绑定。
- **不要直接复制看板 ID**：文档里的 `<board-id>` / `<source-board-id>` 是占位符。
