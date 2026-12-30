#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Board 知识图谱合并工具（概念 / 事实 / 关系 / 规律）。

子命令：
  export  导出某个 Board 的知识图谱为 JSON
  merge   把来源 Board 的知识图谱合并到目标 Board（默认只做 dry-run 预览，加 --apply 才写入）
  verify  合并后重新导出目标 Board，校验映射、引用完整性与数量

运行时依赖：本机可用的 board CLI（Board 知识图谱 REST 封装）以及 Python 3.9+。
实现按职责拆分在 board_graph_merge_lib/，本文件保留原有入口与公开名。
"""

from __future__ import annotations

from board_graph_merge_lib.cli import main
from board_graph_merge_lib.common import (
    EXPORT_RETRY, LAYERS, MAX_BATCH, PAGE_SIZE, SIMILARITY_THRESHOLD,
    SOURCE_WEIGHT_BONUS, TEXT_LINK_THRESHOLD, BoardCli, BoardError,
    build_fact_item, chunks, clean_fact_sources, concept_text, export_board,
    fact_text, fetch_board_resources, group, load_json, log, mapped_facts,
    rel_key, resource_ids, rule_key, save_json, strip_parens, tokens, uniq,
)
from board_graph_merge_lib.merge import run_merge
from board_graph_merge_lib.setup import MergeContext, prepare
from board_graph_merge_lib.verify import run_verify
from board_graph_merge_lib.waf_guard import (
    WAF_CMD_PREFIX_RE, WAF_DEGRADE_LADDER, WAF_GATEWAY_MARKERS, WAF_SAFE_PREFIX,
    apply_items, apply_once, degrade_single, is_gateway_error, sanitize_waf,
    strip_field, write_batch,
)

__all__ = [
    "BoardCli", "BoardError", "EXPORT_RETRY", "LAYERS", "MAX_BATCH", "MergeContext",
    "PAGE_SIZE", "SIMILARITY_THRESHOLD", "SOURCE_WEIGHT_BONUS", "TEXT_LINK_THRESHOLD",
    "WAF_CMD_PREFIX_RE", "WAF_DEGRADE_LADDER", "WAF_GATEWAY_MARKERS", "WAF_SAFE_PREFIX",
    "apply_items", "apply_once", "build_fact_item", "chunks", "clean_fact_sources",
    "concept_text", "degrade_single", "export_board", "fact_text",
    "fetch_board_resources", "group", "is_gateway_error", "load_json", "log",
    "mapped_facts", "main", "prepare", "rel_key", "resource_ids", "run_merge",
    "run_verify", "rule_key", "sanitize_waf", "save_json", "strip_field",
    "strip_parens", "tokens", "uniq", "write_batch",
]

if __name__ == "__main__":
    raise SystemExit(main())
