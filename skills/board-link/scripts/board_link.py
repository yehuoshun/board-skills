#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Board 关联看板（Board2Board）工具：查看 / 建立 / 解除 / 校验 / 网络查看。

子命令：
  list     查看某个看板当前关联了哪些看板（linked-boards + source 绑定 + 文件夹路径）
  add      把另一个看板作为只读关联加到目标看板（可选把只读文件夹移到已有分组下）
  remove   解除目标看板对某个看板的关联，并按 --cleanup 策略处理残留只读文件夹
  network  查看看板关联网络（nodes / edges），标明谁指向谁

运行时依赖：本机可用的 board CLI（Raw API 走 `board api`）以及 Python 3.9+。
本脚本不创建 / 删除看板；只改关联、source 绑定与关联产生的只读文件夹。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover
    pass


class BoardError(RuntimeError):
    pass


class BoardCli:
    """薄封装：每次调用 `board ...`，返回 (returncode, stdout, stderr)。"""

    def __init__(self, cmd: str, dry_run: bool = False):
        self.cmd = cmd
        self.dry_run = dry_run

    def run(self, args: list[str], timeout: int = 180):
        try:
            p = subprocess.run([self.cmd] + args, capture_output=True, timeout=timeout)
        except FileNotFoundError as exc:
            raise BoardError(
                f"找不到 board CLI（{self.cmd!r}）：用 --board-cmd 指定可执行文件，或设置环境变量 BOARD_CMD"
            ) from exc
        out = p.stdout.decode("utf-8", "replace")
        err = p.stderr.decode("utf-8", "replace")
        return p.returncode, out, err

    def json(self, args: list[str], timeout: int = 180):
        rc, out, err = self.run(args, timeout)
        if rc != 0:
            raise BoardError(f"board {' '.join(args[:2])} 失败 (exit {rc}): {(err or out).strip()[:1200]}")
        txt = out.strip()
        try:
            return json.loads(txt)
        except Exception as exc:
            raise BoardError(f"board 输出不是合法 JSON: {txt[:300]} / stderr: {err[:300]}") from exc

    def api(self, method: str, path: str, body=None):
        args = ["api", method, path]
        if body is not None:
            args += ["--json", json.dumps(body, ensure_ascii=False)]
        data = self.json(args)
        return data.get("data", data) if isinstance(data, dict) else data


def cmd_linked_boards(cli: BoardCli, board_id: str) -> list[dict]:
    data = cli.api("GET", f"/boards/{board_id}/linked-boards")
    items = data.get("linkedBoards") if isinstance(data, dict) else data
    return items or []


def cmd_sources(cli: BoardCli, board_id: str) -> list[dict]:
    data = cli.json(["source", "list", "-b", board_id, "--json"])
    if isinstance(data, dict) and "data" in data:
        data = data["data"]
    if isinstance(data, dict):
        return data.get("sources") or []
    return data or []


def cmd_groups(cli: BoardCli, board_id: str) -> list[dict]:
    data = cli.json(["get-board", "-b", board_id, "--json"])
    if isinstance(data, dict) and "data" in data:
        data = data["data"]
    return (data or {}).get("groups") or []


def cmd_folders(cli: BoardCli, board_id: str) -> list[dict]:
    """取 board 的 folder 列表（含 path/ID/parentId）。"""
    data = cli.json(["ls", "-b", board_id, "-d", "--json"])
    if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
        data = data["data"]
    if isinstance(data, dict):
        return data.get("folders") or []
    return data if isinstance(data, list) else []


def folder_path(folders: list[dict], fid) -> str:
    """找 fid 对应的文件夹并给出完整路径；ls 返回里可能有虚拟条目（id 形如 virtual:...），一律兼容。"""
    key = str(fid)
    by_id = {str(f.get("id")): f for f in folders}
    by_id.update({str(f.get("id")).split(":")[-1]: f for f in folders if ":" in str(f.get("id"))})
    cur = by_id.get(key)
    if cur is not None and cur.get("path"):
        return cur["path"]
    virtual = next((f for f in folders if ":" in str(f.get("id")) and str(f.get("id")).split(":")[-1] == key), None)
    if virtual is not None and virtual.get("path"):
        return virtual["path"]
    chain = []
    cur = by_id.get(key)
    while cur is not None:
        chain.append(cur.get("name") or "")
        nxt = cur.get("parentId")
        if nxt is None or nxt in chain:
            break
        cur = by_id.get(str(nxt))
    return "/".join(reversed(chain))


def resource_count(cli: BoardCli, board_id: str) -> int | None:
    data = cli.json(["get-board", "-b", board_id, "--json"])
    if isinstance(data, dict) and "data" in data:
        data = data["data"]
    for key in ("craftsCount", "itemsCount", "resourcesCount"):
        if isinstance(data, dict) and isinstance(data.get(key), int):
            return data[key]
    return None


def describe_link(link: dict, groups: list[dict], folders: list[dict]) -> dict:
    gid = str(link.get("groupId") or "")
    group = next((g for g in groups if str(g.get("id")) == gid), None)
    path = folder_path(folders, gid) if gid else ""
    if not path:
        path = link.get("groupPath") or ""
    return {
        "linkedBoardId": link.get("linkedBoardId"),
        "title": link.get("title") or (group or {}).get("name") or "",
        "groupId": gid or None,
        "groupPath": path,
        "groupPathFromApi": link.get("groupPath"),
        "sourceBindingId": link.get("sourceBindingId"),
        "folderExists": bool(group),
        "readonly": bool(group.get("isReadonly")) if group else None,
        "readonlySourceId": (group or {}).get("readonlySourceId"),
    }


def orphan_folders(groups: list[dict], linked: list[dict], sources: list[dict],
                   folders: list[dict]) -> list[dict]:
    """只读分组但没有对应 linked-boards，且其 source 绑定不在（即真正的关联残留）。

    - 只读分组可能来自非看板来源（语雀书等），这类有 source 绑定，不算残留。
    - 关联残留：分组 isReadonly=1 但没有出现在 linked-boards，且找不到指向它的 source。
    """
    linked_gids = {str(x.get("groupId")) for x in linked}
    source_gids = {str(s.get("groupId")) for s in sources if s.get("groupId") is not None}
    out = []
    for g in groups:
        gid = str(g.get("id"))
        if gid in linked_gids or gid in source_gids:
            continue
        if not g.get("isReadonly"):
            continue
        out.append({
            "groupId": gid,
            "name": g.get("name") or "",
            "path": folder_path(folders, gid),
            "isReadonly": True,
            "readonlySourceId": g.get("readonlySourceId"),
        })
    return out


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


def group_by_id(cli: BoardCli, board_id: str, gid: str) -> dict | None:
    groups = cmd_groups(cli, board_id)
    return next((g for g in groups if str(g.get("id")) == str(gid)), None)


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


def main() -> int:
    parser = argparse.ArgumentParser(description="Board 关联看板（Board2Board）工具")
    parser.add_argument("--board-cmd", default=os.environ.get("BOARD_CMD", "board"),
                        help="board CLI 可执行文件名或完整路径（默认取 BOARD_CMD 或 board）")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不写入（add / remove 生效）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="查看看板当前关联了哪些看板")
    p_list.add_argument("-b", "--board", required=True)

    p_add = sub.add_parser("add", help="把另一个看板作为只读关联加到目标看板")
    p_add.add_argument("--target-board", required=True)
    p_add.add_argument("--source-board", required=True)
    p_add.add_argument("--move-into", default=None,
                       help="关联文件夹建立后移动到的已有分组路径（如 '数据源'）")
    p_add.add_argument("--json", action="store_true")

    p_remove = sub.add_parser("remove", help="解除目标看板对某个看板的关联")
    p_remove.add_argument("--target-board", required=True)
    p_remove.add_argument("--source-board", required=True)
    p_remove.add_argument("--cleanup", choices=["keep", "move-to-root", "delete"], default="keep",
                          help="解绑后如何处理残留的只读关联文件夹（默认 keep，保守不删）")
    p_remove.add_argument("--json", action="store_true")

    p_network = sub.add_parser("network", help="查看看板关联网络")
    p_network.add_argument("-b", "--board", required=True)
    p_network.add_argument("--json", action="store_true")

    args = parser.parse_args()
    cli = BoardCli(args.board_cmd, dry_run=args.dry_run)
    try:
        if args.cmd == "list":
            run_list(cli, args.board)
        elif args.cmd == "add":
            return run_add(cli, args.target_board, args.source_board, args.move_into, args.json)
        elif args.cmd == "remove":
            return run_remove(cli, args.target_board, args.source_board, args.cleanup, args.json)
        elif args.cmd == "network":
            return run_network(cli, args.board, args.json)
    except BoardError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
