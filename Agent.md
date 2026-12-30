# 仓库约定（Agent.md）

## 文件行数上限

- 仓库内**每个代码文件和 Markdown 文件均不得超过 300 行**（含 `Agent.md`、`README.md`、`SKILL.md`、脚本、测试与拆分出的模块；空行、注释均计入）。
- 超出时**按职责拆分**，不得靠删注释、删空行或把多行挤成一行来凑数。
- **门面保留原公开名**：拆分出的子模块放进该脚本同级的专属目录，原路径文件保留为门面，显式再导出原有公开函数、类、常量，并保持 CLI 入口、子命令、参数与行为不变；外部调用方和自测无需改导入路径。

## 拆分后的收尾

- 同步更新 `README.md` 与相关 `SKILL.md` 里对脚本和自测的描述（如果提到实现结构）。
- 跑通仓库自测与语法检查，并确认所有代码 / Markdown 文件都不超过 300 行。

## 自检命令

在仓库根目录执行（只统计代码与 Markdown，忽略 `.git`、缓存与虚拟环境）：

```bash
python -c "
import os
exts = ('.py', '.md', '.js', '.ts', '.mjs', '.cjs', '.sh', '.bash', '.ps1', '.yml', '.yaml', '.json')
skip = {'.git', '__pycache__', '.venv', 'node_modules', 'tmp'}
bad = []
for root, dirs, files in os.walk('.'):
    dirs[:] = [d for d in dirs if d not in skip]
    for f in files:
        if not f.lower().endswith(exts):
            continue
        p = os.path.join(root, f)
        with open(p, encoding='utf-8') as fh:
            n = sum(1 for _ in fh)
        if n > 300:
            bad.append((p, n))
print('超 300 行:', bad or '无')
raise SystemExit(1 if bad else 0)
"
```
