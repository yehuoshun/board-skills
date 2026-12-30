#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合并编排与汇总报告。"""

from __future__ import annotations

import collections
import json
import os

from .common import log, save_json
from .cross import run_cross_links
from .entities import run_concepts, run_relations
from .facts import build_resource_indexes, run_facts
from .links import plan_concept_links
from .rules import run_rules
from .setup import prepare


def save_summary(ctx) -> int:
    # 8) 汇总
    def created(m, reused):
        return len(m) - len(reused)

    how_counts = dict(collections.Counter(v["how"] for v in ctx.state["concept_links"].values()))
    rule_how_counts = dict(collections.Counter(v.get("how") for v in ctx.state.get("rule_links", {}).values()))
    rule_fact_how_counts = dict(collections.Counter(v.get("factHow") for v in ctx.state.get("rule_links", {}).values()))
    summary = {
        "dryRun": ctx.dry_run,
        "sourceBoard": ctx.src.get("boardId"),
        "targetBoard": ctx.args.target_board,
        "sourceCounts": {k: len(v) for k, v in ctx.S.items()},
        "beforeCounts": {k: len(v) for k, v in ctx.D.items()},
        "created": {
            "fact": created(ctx.state["fact_map"], ctx.state["fact_reused"]),
            "concept": created(ctx.state["concept_map"], ctx.state["concept_reused"]),
            "relation": created(ctx.state["relation_map"], ctx.state["relation_reused"]) + len(ctx.state["cross"]),
            "rule": created(ctx.state["rule_map"], ctx.state["rule_reused"]),
        },
        "reusedExisting": {
            "fact": len(ctx.state["fact_reused"]), "concept": len(ctx.state["concept_reused"]),
            "relation": len(ctx.state["relation_reused"]), "rule": len(ctx.state["rule_reused"]),
        },
        "crossLinks": len(ctx.state["cross"]),
        "skipped": ctx.state["skipped"],
        "conceptLinkHow": how_counts,
        "ruleLinkHow": rule_how_counts,
        "ruleFactHow": rule_fact_how_counts,
        "wafGuard": {
            "sanitized": len(ctx.waf["sanitized"]),
            "degraded": len(ctx.waf["degraded"]),
            "quarantined": len(ctx.waf["quarantined"]),
            "sanitizedFields": ctx.waf["sanitized"],
            "degradedItems": ctx.waf["degraded"],
            "quarantine": ctx.waf["quarantined"],
        },
    }
    ctx.state["summary"] = summary
    ctx.persist()
    report = {"summary": summary, "heuristicLinks": ctx.audit}
    save_json(os.path.join(ctx.workdir, "plan.json" if ctx.dry_run else "apply_report.json"), report)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if ctx.dry_run:
        log("dry-run 完成，未写入目标看板；加 --apply 才会真正写入。")
    else:
        log(f"merge 完成；使用 verify 子命令做合并后校验。workdir={ctx.workdir}")
    return 0


def run_merge(args) -> int:
    ctx = prepare(args)
    run_facts(ctx)
    build_resource_indexes(ctx)
    plan_concept_links(ctx)
    run_concepts(ctx)
    run_relations(ctx)
    run_cross_links(ctx)
    run_rules(ctx)
    return save_summary(ctx)
