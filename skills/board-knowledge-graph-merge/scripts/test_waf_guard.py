#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线自测：网关（WAF）保护层（净化 / 二分拆批 / 阶梯降级 / 隔离）。

不连真实看板：本脚本会在临时目录里生成一个假 board CLI（`fake_board.py` + `fake_board.cmd`），
它模拟两类拒绝——字段值以 `wget` / `curl` 开头，或含 `TOXIC` 子串——返回真实网关的 405 文案。

跑法：python skills/board-knowledge-graph-merge/scripts/test_waf_guard.py
退出码 0 = 全部通过。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import board_graph_merge as bg  # noqa: E402


def read_json(path: str):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)

FAKE_PY = '''# -*- coding: utf-8 -*-
"""假 board CLI：对 wget/curl 开头的值或含 TOXIC 的字段回 405（模拟网关）。"""
import json
import os
import sys


def strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from strings(v)


def main() -> int:
    args = sys.argv[1:]
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if not args or args[0] != "apply-knowledge":
        sys.stderr.write("unsupported\\n")
        return 1
    validate = "--validate-only" in args
    path = None
    i = 1
    while i < len(args):
        if args[i] == "--from-file":
            path = args[i + 1]
            i += 2
            continue
        i += 1
    with open(path, encoding="utf-8") as fh:
        items = (json.load(fh).get("items") or [])
    for it in items:
        for s in strings(it):
            t = s.strip().lower()
            if t.startswith("wget") or t.startswith("curl") or "TOXIC" in s:
                sys.stderr.write("API 错误 (405): 服务端返回 HTML 页面而非 JSON"
                                 "（页面标题：「405」）。\\n")
                return 1
    if validate:
        print(json.dumps({"data": {"valid": True}}, ensure_ascii=False))
        return 0
    seq = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seq.txt")
    n = 1000
    if os.path.exists(seq):
        with open(seq, encoding="utf-8") as fh:
            n = int(fh.read())
    out = []
    for idx, it in enumerate(items):
        n += 1
        out.append({"inputIndex": idx, "knowledgeId": n, "action": "created",
                    "layer": it.get("layer"), "name": it.get("name")})
    with open(seq, "w", encoding="utf-8") as fh:
        fh.write(str(n))
    print(json.dumps({"data": {"items": out}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def build_fake(tmproot: str) -> str:
    cli_dir = os.path.join(tmproot, "bin")
    os.makedirs(cli_dir, exist_ok=True)
    py = os.path.join(cli_dir, "fake_board.py")
    with open(py, "w", encoding="utf-8") as fh:
        fh.write(FAKE_PY)
    if os.name == "nt":
        cmd = os.path.join(cli_dir, "fake_board.cmd")
        with open(cmd, "w", encoding="utf-8") as fh:
            fh.write('@echo off\r\n"%s" "%s" %%*\r\n' % (sys.executable, py))
        return cmd
    sh = os.path.join(cli_dir, "fake_board.sh")
    with open(sh, "w", encoding="utf-8") as fh:
        fh.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, py))
    os.chmod(sh, 0o755)
    return sh


def item(name: str, description: str = "", excerpt: str = "") -> dict:
    sources = []
    if excerpt:
        sources.append({"sourceType": "document", "sourceId": "doc-1", "excerpt": excerpt})
    return {"operation": "upsert", "layer": "fact", "name": name,
            "description": description, "metadata": {"epistemicStatus": "claimed"},
            "confidence": 0.7, "sources": sources}


class Case:
    def __init__(self):
        self.failures: list[str] = []
        self.checks = 0

    def check(self, cond, msg: str):
        self.checks += 1
        if not cond:
            self.failures.append(msg)


def test_sanitizer_regex(c: Case):
    """真实网关实测命中的写法都要被净化，不相干的不能动。"""
    hit = [
        "wget https://npm.taobao.org/mirrors/node/v14.11.0/node-v14.11.0-linux-x64.tar.xz；tar xf node-v14.11.0-linux-x64.tar.xz",
        "wget node.tar.xz",
        "curl node.tar.xz",
        "  wget node.tar.xz",  # 前置空格同样会被拦
        "WGET MO.DEB",
    ]
    miss = [
        "wget",
        "hello wget world",
        "curl -fsSL URL",
        "tar xf x.tar.xz",
        "https://example.com/a.tar.gz",
        "用 wget 下载 node.tar.xz",
    ]
    for s in hit:
        c.check(bg.WAF_CMD_PREFIX_RE.match(s) is not None, f"应命中未命中: {s!r}")
        c.check(bg.sanitize_waf(s).startswith(bg.WAF_SAFE_PREFIX), f"未加前缀: {s!r}")
        c.check(bg.sanitize_waf(s)[len(bg.WAF_SAFE_PREFIX):] == s, f"原文被改动: {s!r}")
    for s in miss:
        c.check(bg.WAF_CMD_PREFIX_RE.match(s) is None, f"不应命中却命中: {s!r}")
    c.check(bg.sanitize_waf(["a", {"b": "wget x.tar"}])[1]["b"].startswith(bg.WAF_SAFE_PREFIX),
            "嵌套字段未净化")


def run_batch(cli_cmd: str, items: list[dict], workdir: str, dry_run: bool = False):
    os.makedirs(workdir, exist_ok=True)
    cli = bg.BoardCli(cli_cmd)
    waf = {"sanitized": [], "degraded": [], "quarantined": []}
    keys = [f"src-{i}" for i in range(len(items))]
    res = bg.apply_items(cli, "board-test", items, workdir, "t01",
                         dry_run=dry_run, validate_first=not dry_run, waf=waf, keys=keys)
    return res, waf


def test_clean_batch(c: Case, cli_cmd: str, tmproot: str):
    res, waf = run_batch(cli_cmd, [item("普通事实A"), item("普通事实B")],
                         os.path.join(tmproot, "w-clean"))
    c.check(all(r["knowledgeId"] for r in res)
            and len({str(r["knowledgeId"]) for r in res}) == len(res),
            f"干净批次应全部写入且 ID 互不相同: {res}")
    c.check(waf["sanitized"] == [] and waf["quarantined"] == [], f"干净批次不应有净化/隔离: {waf}")


def test_sanitized_write(c: Case, cli_cmd: str, tmproot: str):
    """命中网关模式的 excerpt 先被加前缀，整批照常写入、原文保留。"""
    bad = "wget https://npm.taobao.org/mirrors/node/v14.11.0/node-v14.11.0-linux-x64.tar.xz"
    items = [item("普通事实C"), item("Linux 安装 Node.js", excerpt=bad), item("普通事实D")]
    work = os.path.join(tmproot, "w-sanitize")
    res, waf = run_batch(cli_cmd, items, work)
    c.check(len(res) == 3 and all(r["knowledgeId"] for r in res), f"净化后应全部写入: {res}")
    c.check(len(waf["sanitized"]) == 1, f"应记 1 条净化: {waf['sanitized']}")
    c.check(waf["sanitized"] and waf["sanitized"][0]["before"] == bad, "净化记录应保留原文")
    c.check(waf["quarantined"] == [], f"不应隔离: {waf['quarantined']}")
    # 落盘 payload 里也应带前缀
    payload = read_json(os.path.join(work, "payload_t01.json"))
    sent = [it for it in payload["items"] if it["sources"]][0]["sources"][0]["excerpt"]
    c.check(sent.startswith(bg.WAF_SAFE_PREFIX) and sent.endswith(bad), f"payload 未净化: {sent!r}")


def test_bisect_and_ladder(c: Case, cli_cmd: str, tmproot: str):
    """整批被拒 → 二分定位；单条先丢 excerpt（成功记 degraded），再丢 sources，最后隔离。"""
    items = [
        item("普通事实E"),
        item("出处带噪声 A", excerpt="TOXIC 出现在 excerpt"),          # 丢 excerpt 即可写
        item("描述带噪声 B", description="这句话里有 TOXIC"),           # 阶梯走完 → 隔离
        item("来源ID带噪声 C", excerpt=""),                             # 丢 sources 才可写
        item("普通事实F"),
    ]
    items[3]["sources"] = [{"sourceType": "document", "sourceId": "TOXIC-doc"}]
    work = os.path.join(tmproot, "w-bisect")
    res, waf = run_batch(cli_cmd, items, work)
    c.check(len(res) == len(items), f"结果需与输入等长: {len(res)} vs {len(items)}")
    c.check([r["knowledgeId"] is None for r in res] == [False, False, True, False, False],
            f"只有第 3 条应被隔离: {[r.get('knowledgeId') for r in res]}")
    c.check(res[1].get("degraded") == "drop_excerpt", f"第 2 条应记 drop_excerpt: {res[1]}")
    c.check(res[3].get("degraded") == "drop_sources", f"第 4 条应记 drop_sources: {res[3]}")
    c.check([d["sourceId"] for d in waf["degraded"]] == ["src-1", "src-3"],
            f"降级账本不对: {waf['degraded']}")
    c.check(len(waf["quarantined"]) == 1 and waf["quarantined"][0]["sourceId"] == "src-2",
            f"隔离账本不对: {waf['quarantined']}")
    q = waf["quarantined"][0]
    c.check(os.path.exists(q["path"]), f"隔离文件应落盘: {q['path']}")
    saved = read_json(q["path"])
    c.check(saved["items"][0]["description"].endswith("TOXIC"), "隔离文件应保留原始条目")


def test_dry_run(c: Case, cli_cmd: str, tmproot: str):
    """dry-run 不写入，但仍然要净化并落一份 payload。"""
    bad = "curl https://example.com/x.tar.gz"
    work = os.path.join(tmproot, "w-dry")
    res, waf = run_batch(cli_cmd, [item("dry", excerpt=bad)], work, dry_run=True)
    c.check(res and res[0]["knowledgeId"] < 0, f"dry-run 应返回负占位 ID: {res}")
    c.check(len(waf["sanitized"]) == 1, f"dry-run 也要记净化: {waf['sanitized']}")
    payload = read_json(os.path.join(work, "payload_t01.json"))
    c.check(payload["items"][0]["sources"][0]["excerpt"].startswith(bg.WAF_SAFE_PREFIX),
            "dry-run payload 未净化")


def test_gateway_detection(c: Case):
    c.check(bg.is_gateway_error(bg.BoardError("API 错误 (405): 服务端返回 HTML 页面而非 JSON")),
            "405 HTML 应识别为网关错误")
    c.check(not bg.is_gateway_error(bg.BoardError("未预期的错误：HTTP 请求失败: error sending request")),
            "传输失败不算内容拒绝（要重试，不能拿去二分/隔离）")
    c.check(not bg.is_gateway_error(bg.BoardError("validate-only 失败 t01: {}")),
            "校验失败不应误判为网关错误")


def main() -> int:
    c = Case()
    tmproot = tempfile.mkdtemp(prefix="board-waf-guard-")
    try:
        cli_cmd = build_fake(tmproot)
        test_sanitizer_regex(c)
        test_gateway_detection(c)
        test_clean_batch(c, cli_cmd, tmproot)
        test_sanitized_write(c, cli_cmd, tmproot)
        test_bisect_and_ladder(c, cli_cmd, tmproot)
        test_dry_run(c, cli_cmd, tmproot)
    finally:
        import shutil
        shutil.rmtree(tmproot, ignore_errors=True)
    if c.failures:
        print(f"FAILED: {len(c.failures)}/{c.checks} 项不通过")
        for f in c.failures:
            print(f"  - {f}")
        return 1
    print(f"OK: {c.checks} 项检查全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
