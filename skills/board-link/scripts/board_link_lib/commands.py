#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""list / add / remove / network 四个子命令的实现。"""

from __future__ import annotations

import json
import sys

from .core import (BoardCli, cmd_folders, cmd_groups, cmd_linked_boards,
                   cmd_sources, describe_link, orphan_folders)


def run_list(cli: BoardCli, board_id: str) -> dict:
    links = cmd_linked_boards(cli, board_id)
    groups = cmd_groups(cli, board_id)
    sources = cmd_sources(cli, board_id)
    folders = cmd_folders(cli, board_id)
    described = [describe_link(x, groups, folders) for x in links]
    result = {
        "boardId": board_id,
        "linkedBoards": described,
        "orphanFolders": orphan_folders(groups, links, sources, folders),
    }
    print(f"看板 {board_id} 已关联 {len(described)} 个看板：")
    for i, d in enumerate(described, 1):
        print(f"  {i}. {d['title']}  board={d['linkedBoardId']}  group={d['groupId']} ({d['groupPath']})  source={d['sourceBindingId']}")
    if result["orphanFolders"]:
        print(f"残留文件夹 {len(result['orphanFolders'])} 个（未出现在 linked-boards，但像关联残留）：")
        for o in result["orphanFolders"]:
            print(f"  - {o['path']} (groupId={o['groupId']}, isReadonly={o['isReadonly']})")
    return result


def run_add(cli: BoardCli, target: str, source: str, move_into: str | None, json_out: bool) -> int:
    before = run_list(cli, target)
    existed = any(d["linkedBoardId"] == source for d in before["linkedBoards"])
    if existed:
        for d in before["linkedBoards"]:
            if d["linkedBoardId"] == source:
                print(f"该看板此前已关联，位于 folder: {d['groupPath'] or '(根目录)'} (groupId={d['groupId']})")
        print("无需重复建立关联。")
        return 0

    board_meta = cli.json(["get-board", "-b", source, "--json"])
    if isinstance(board_meta, dict):
        board_meta = board_meta.get("data", board_meta)
    name_hint = (board_meta or {}).get("name") or ""
    print(f"目标 {target} -> 关联 {source} ({name_hint or '未知名称'})")
    if cli.dry_run:
        print("[dry-run] 未写入；去掉 --dry-run 才建立关联。")
        if move_into:
            print(f"[dry-run] 关联文件夹建立后会被移动到已有分组 {move_into!r}。")
        return 0

    res = cli.api("POST", f"/boards/{target}/linked-boards", {"boardId": source})
    gid = str(res.get("groupId") or "")
    print(f"关联结果: alreadyExists={res.get('alreadyExists')} groupId={gid} boardItemId={res.get('boardItemId')}")
    if res.get("alreadyExists"):
        print("该看板已关联，未重复创建。")

    location = ""
    if move_into and gid:
        moved = cli.run(["mv", gid, move_into, "-b", target, "--json"])
        if moved[0] == 0:
            location = f"{move_into}/{name_hint or source}"
            print(f"已将关联文件夹 {gid} 移动到 {move_into!r}。")
        else:
            print(f"移动关联文件夹 {gid} 到 {move_into!r} 失败：{(moved[1] or moved[2]).strip()[:400]}")
            print("关联本身已建立；可用 `board mv <groupId> <分组> -b <target>` 手工重试。")

    print(f"已建立关联：{target} -> {source} (groupId={gid}) location={location or '(根目录)'}")
    if json_out:
        after = run_list(cli, target)
        print(json.dumps(after, ensure_ascii=False, indent=1))
    return 0


def run_remove(cli: BoardCli, target: str, source: str, cleanup: str, json_out: bool) -> int:
    links = cmd_linked_boards(cli, target)
    hit = next((x for x in links if x.get("linkedBoardId") == source), None)
    if hit is None:
        print(f"目标 {target} 上没有关联看板 {source}，无需解除。")
        return 0
    binding = hit.get("sourceBindingId")
    gid = str(hit.get("groupId") or "")
    print(f"解除 {target} -> {source}：sourceBindingId={binding} groupId={gid}")

    if cli.dry_run:
        print("[dry-run] 未写入；将执行: board source delete -b %s --source-id %s -y" % (target, binding))
        if cleanup == "delete":
            print(f"[dry-run] 随后删除残留只读文件夹 groupId={gid}（--cleanup delete）")
        return 0

    rc, out, err = cli.run(["source", "delete", "-b", target, "--source-id", str(binding), "-y"])
    print((out or err).strip()[:400])
    if rc != 0:
        print(f"source delete 失败 exit={rc}", file=sys.stderr)
        return 1

    links_after = cmd_linked_boards(cli, target)
    gone = not any(x.get("linkedBoardId") == source for x in links_after)
    print(f"解绑后 linked-boards 中是否还有 {source}：{'否（已解除）' if gone else '是（仍残留，需排查）'}")

    groups = cmd_groups(cli, target)
    folders = cmd_folders(cli, target)
    g = next((x for x in groups if str(x.get("id")) == gid), None)
    if g is not None:
        if cleanup == "delete":
            rc, out, err = cli.run(["delete-folder", gid, "-b", target, "-y"])
            print(f"删除残留文件夹 groupId={gid}：exit={rc} {(out or err).strip()[:300]}")
        elif cleanup == "move-to-root":
            rc, out, err = cli.run(["mv", gid, "/", "-b", target])
            print(f"移动残留文件夹 groupId={gid} 到根：exit={rc} {(out or err).strip()[:300]}")
        else:
            print(f"保留残留文件夹 groupId={gid}（--cleanup keep，需自行 board delete-folder {gid} -b {target} -y）")
    else:
        print(f"未找到 groupId={gid} 的文件夹（可能已清理）。")

    if json_out:
        print(json.dumps(run_list(cli, target), ensure_ascii=False, indent=1))
    return 0


def run_network(cli: BoardCli, board_id: str, json_out: bool) -> int:
    data = cli.api("GET", f"/boards/{board_id}/network")
    nodes = data.get("nodes") or []
    edges = data.get("edges") or []
    print(f"网络（节点 {len(nodes)} / 边 {len(edges)}）：")
    for e in edges:
        kind = e.get("type") or e.get("relation") or ""
        print(f"  {e.get('source')} -> {e.get('target')} {kind}")
    if json_out:
        print(json.dumps(data, ensure_ascii=False, indent=1))
    return 0
