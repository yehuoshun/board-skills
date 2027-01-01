#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI 入口。"""

from __future__ import annotations

import argparse
import collections
import os
import sys

from .common import BoardCli, BoardError, export_board, log, save_json
from .merge import run_merge
from .verify import run_verify


def main() -> int:
    parser = argparse.ArgumentParser(description="Board 知识图谱导出 / 合并 / 校验工具")
    parser.add_argument("--board-cmd", default=os.environ.get("BOARD_CMD", "board"),
                        help="board CLI 可执行文件名或完整路径（默认取 BOARD_CMD 或 board）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="导出知识图谱为 JSON")
    p_exp.add_argument("--board", required=True)
    p_exp.add_argument("--out", required=True)

    p_merge = sub.add_parser("merge", help="合并来源知识图谱到目标看板（默认 dry-run）")
    p_merge.add_argument("--source", required=True, help="来源 boardId 或已导出的 JSON 文件路径")
    p_merge.add_argument("--target-board", required=True)
    p_merge.add_argument("--workdir", default="board-merge-work", help="状态 / 快照 / payload 目录")
    p_merge.add_argument("--apply", action="store_true", help="真正写入目标看板（不加只做 dry-run）")
    p_merge.add_argument("--no-cross-links", dest="cross_links", action="store_false",
                         help="禁用跨图主题关联（related 关系）")
    p_merge.set_defaults(cross_links=True)
    p_merge.add_argument("--no-validate", dest="validate", action="store_false",
                         help="跳过首个批次写入前的 validate-only 预检")
    p_merge.set_defaults(validate=True)

    p_ver = sub.add_parser("verify", help="合并后校验")
    p_ver.add_argument("--target-board", required=True)
    p_ver.add_argument("--workdir", default="board-merge-work")
    p_ver.add_argument("--source", default=None, help="默认读 workdir/source.json")

    # --board-cmd 写在子命令后面也能识别（argparse 默认只认写在子命令前）；
    # 用 SUPPRESS 做默认值，避免子命令没传时覆盖全局解析到的值。
    for p in (p_exp, p_merge, p_ver):
        p.add_argument("--board-cmd", default=argparse.SUPPRESS,
                       help="board CLI 可执行文件名或完整路径（也可写在子命令前）")

    args = parser.parse_args()
    try:
        if args.cmd == "export":
            cli = BoardCli(args.board_cmd)
            data = export_board(cli, args.board)
            save_json(os.path.abspath(args.out), data)
            counts = dict(collections.Counter(it.get("layer") for it in data["items"]))
            log(f"导出完成: {args.out} total={len(data['items'])} layers={counts}")
            return 0
        if args.cmd == "merge":
            return run_merge(args)
        if args.cmd == "verify":
            return run_verify(args)
    except BoardError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0
