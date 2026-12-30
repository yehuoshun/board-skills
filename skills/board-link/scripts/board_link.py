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
实现按职责拆分在 board_link_lib/，本文件保留原有入口与公开名。
"""

from __future__ import annotations

from board_link_lib.cli import main
from board_link_lib.commands import (run_add, run_list, run_network,
                                     run_remove)
from board_link_lib.core import (BoardCli, BoardError, cmd_folders, cmd_groups,
                                 cmd_linked_boards, cmd_sources, describe_link,
                                 folder_path, group_by_id, orphan_folders,
                                 resource_count)

__all__ = [
    "BoardCli", "BoardError", "cmd_folders", "cmd_groups", "cmd_linked_boards",
    "cmd_sources", "describe_link", "folder_path", "group_by_id", "main",
    "orphan_folders", "resource_count", "run_add", "run_list", "run_network",
    "run_remove",
]

if __name__ == "__main__":
    raise SystemExit(main())
