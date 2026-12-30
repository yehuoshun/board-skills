#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""board CLI 薄封装与关联/分组/文件夹查询工具。"""

from __future__ import annotations

import json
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


def group_by_id(cli: BoardCli, board_id: str, gid: str) -> dict | None:
    groups = cmd_groups(cli, board_id)
    return next((g for g in groups if str(g.get("id")) == str(gid)), None)
