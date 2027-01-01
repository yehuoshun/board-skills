#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI 入口。"""

from __future__ import annotations

import argparse
import os
import sys

from .commands import run_add, run_list, run_network, run_remove
from .core import BoardCli, BoardError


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

    # 全局参数写在子命令后面也能识别（argparse 默认只认写在子命令前）；
    # 用 SUPPRESS 做默认值，避免子命令没传时覆盖全局解析到的值。
    for p in (p_add, p_remove):
        p.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS,
                       help="只预览，不写入（也可写在子命令前）")
        p.add_argument("--board-cmd", default=argparse.SUPPRESS,
                       help="board CLI 可执行文件名或完整路径（也可写在子命令前）")
    for p in (p_list, p_network):
        p.add_argument("--board-cmd", default=argparse.SUPPRESS,
                       help="board CLI 可执行文件名或完整路径（也可写在子命令前）")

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
