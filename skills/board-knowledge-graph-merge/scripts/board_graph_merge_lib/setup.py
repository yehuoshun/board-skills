#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合并前置：来源/目标快照、state 校验与去重索引。"""

from __future__ import annotations

import os

from .common import (BoardCli, export_board, group, load_json, log,
                     mapped_facts, rel_key, rule_key, save_json)

class MergeContext:
    """合并各阶段共享的状态与写盘入口。"""

    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)
        self.src_facts_by_res: dict[str, list] = {}
        self.src_concepts_by_res: dict[str, list] = {}
        self.src_concept_by_id: dict[str, dict] = {}
        self.concept_links: dict[str, dict] = {}
        self.audit: list[dict] = []

    def persist(self) -> None:
        if not self.dry_run:
            save_json(self.state_path, self.state)

    def mapped_of(self, ids) -> list:
        return mapped_facts(ids, self.state["fact_map"])



def prepare(args) -> MergeContext:
    cli = BoardCli(args.board_cmd)
    workdir = os.path.abspath(args.workdir)
    os.makedirs(workdir, exist_ok=True)
    dry_run = not args.apply

    # 1) 来源图谱 & 目标图谱（首次运行沉淀快照，续跑复用 target_before）
    if os.path.isfile(args.source):
        src = load_json(args.source)
    else:
        log(f"导出来源看板 {args.source} ...")
        src = export_board(cli, args.source)
        save_json(os.path.join(workdir, "source.json"), src)
    target_before_path = os.path.join(workdir, "target_before.json")
    if os.path.exists(target_before_path):
        target_before = load_json(target_before_path)
    else:
        log(f"导出目标看板 {args.target_board} ...")
        target_before = export_board(cli, args.target_board)
        if not dry_run:
            save_json(target_before_path, target_before)

    if target_before.get("boardId") not in (None, args.target_board):
        raise SystemExit(
            f"workdir 里的 target_before.json 属于看板 {target_before.get('boardId')}，"
            f"与 --target-board {args.target_board} 不一致；请换一个干净的 workdir")

    state_path = os.path.join(workdir, "state.json")
    if os.path.exists(state_path):
        state = load_json(state_path)
    else:
        state = {}
    if state:
        prev_src, prev_tgt = state.get("source_board"), state.get("target_board")
        if (prev_src not in (None, src.get("boardId"))
                or prev_tgt not in (None, args.target_board)):
            raise SystemExit(
                f"workdir 里的 state.json 属于 {prev_src} → {prev_tgt}，"
                f"与本次 {src.get('boardId')} → {args.target_board} 不一致；请换一个干净的 workdir")
    state.setdefault("source_board", src.get("boardId"))
    state.setdefault("target_board", args.target_board)
    for key in ("fact_map", "fact_reused", "concept_map", "concept_reused",
                "relation_map", "relation_reused", "rule_map", "rule_reused",
                "concept_links", "rule_links", "cross", "cross_reused", "skipped"):
        state.setdefault(key, {} if key != "skipped" else [])
    # 网关保护层的账本：净化（改写了哪些字段）、降级（丢了哪一段）、隔离（哪条没写进去）
    state.setdefault("waf_guard", {"sanitized": [], "degraded": [], "quarantined": []})
    waf = state["waf_guard"]

    S, D = group(src["items"]), group(target_before["items"])
    D_fact_by_name = {f["name"]: f for f in D["fact"]}
    D_concept_by_name = {c["name"]: c for c in D["concept"]}

    # 既有目标关系 / 规律的去重索引
    rel_dedupe: dict[tuple, object] = {}
    for r in D["relation"]:
        md = r.get("metadata") or {}
        rel_dedupe[rel_key(r["name"], md.get("sourceConceptId"), md.get("targetConceptId"), md.get("relationType"))] = r["knowledgeId"]
    rule_dedupe: dict[tuple, object] = {}
    for r in D["rule"]:
        md = r.get("metadata") or {}
        rule_dedupe[rule_key(r["name"], md.get("conceptIds"), md.get("pattern"))] = r["knowledgeId"]


    return MergeContext(
        cli=cli, workdir=workdir, dry_run=dry_run, args=args,
        src=src, target_before=target_before, state_path=state_path,
        state=state, waf=waf, S=S, D=D,
        D_fact_by_name=D_fact_by_name, D_concept_by_name=D_concept_by_name,
        rel_dedupe=rel_dedupe, rule_dedupe=rule_dedupe,
    )
