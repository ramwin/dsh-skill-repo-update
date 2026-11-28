---
name: repo-update
description: "批量维护「主仓 + 子模块」的 super-repo：fetch、子仓快进或 rebase 到主干、提交指针、推送、断点续跑。用户说'把所有 repo 更新到最新版本'、'主仓 bump 指针'、'跑 repo-update' 时使用。"
---

# repo-update — 主仓 + 子模块的批量维护

把「逐个子仓 fetch / rebase / 推 / 回来提交指针」这一套重复劳动固化成一个
脚本：**常态只输出一行 `ok`，异常只输出一个带 `code` 的信封**。你的工作是读
那一行或那一个信封，而不是逐条 git 命令去探索。

## 何时用

- 用户说「有差异的 repo 都更新到最新版本」「本地有新 commit 就 rebase 到主干」
  「主仓指针 bump 一下」「跑 repo-update」。
- 主仓收了一堆子模块，每轮维护都要重采状态、重踩同样的坑。

**何时不用**：只动一个普通仓库（直接 `git pull`/`push` 更快）；远端主干到底是谁
没有唯一答案（多远端分叉）——那不是脚本能猜的，先问人。

## 终态（脚本保证的不变量）

1. 每个已初始化的子仓：`HEAD` == 自己主干 tip，或本地领先（有未推送提交）；
2. 主仓索引记录的指针 == 子仓实际 `HEAD`（不存在「旧指针」）；
3. 主仓 `HEAD` == `origin/<主干>` 或本地领先；
4. 主仓工作区除子模块指针外没有别的已跟踪改动。

## 工具位置

```bash
RU="{{SKILL_DIR}}/scripts/repo-update.py"   # 本 skill 自带的脚本，npm 包里同一份
python3 "$RU" --self-test                   # 环境自检，先跑这个确认可用
```

包内还带 `codes.md`（逻辑摘要 / 步骤表 / 退出码）和 `rules.toml`（错误码 → 修法）。

## 三段式流程（顺序不能跳）

### 1. 永远先出计划

```bash
python3 "$RU" --repo <super-repo 根> --dry-run
```

把结果翻译成人话给用户，至少回答三件事：**哪些子仓落后、要不要提交指针、
会不会 push**。`--dry-run` 不动任何东西。

### 2. 用户确认后才执行

```bash
python3 "$RU" --repo <super-repo 根> --apply            # 推子仓 → 提交指针 → 推主仓
python3 "$RU" --repo <super-repo 根> --apply --no-push  # 只做到提交指针，不推
```

**push 是整个流程里唯一不可逆的一步**；用户只说「更新到最新」但没说推，优先
`--no-push` 或先问一句。

### 3. 中断了用续跑，不要从头来

```bash
python3 "$RU" --repo <super-repo 根> --apply --resume
```

`--resume` 按 `/tmp/repo-update/state.json` 跳过已完成步骤（`verify` 除外）。

## 常用命令

| 目的 | 命令 |
|---|---|
| 打印逻辑摘要（给模型的最小上下文） | `python3 "$RU" --explain` |
| 只出计划 | `python3 "$RU" --repo . --dry-run` |
| 执行并推送 | `python3 "$RU" --repo . --apply` |
| 执行不推送 | `python3 "$RU" --repo . --apply --no-push` |
| 断点续跑 | `python3 "$RU" --repo . --apply --resume` |
| 体检全部子仓（不只指针变了的） | `python3 "$RU" --repo . --all-subs --dry-run` |
| 主仓有脏文件时继续 | 加 `--dirty warn`（默认 `ask` 会停） |
| 机器可读 | 任意命令加 `--json` |
| 自测 | `python3 "$RU" --self-test` |

## 输出契约

- **成功**：一行，例如 `ok steps=7 pointers=3`。
- **异常**：一个 JSON 信封，字段固定为
  `step / rc / code / affected / stderr_tail / hint / reversible / rollback / suggested_next / log`。
- **退出码**：`0` 成功、`2` 需人决策（停下问）、`3` 可重试、`4` 已自愈、`5` 未知。

## 出错时怎么处理（不要读整个脚本）

1. 取信封里的 `code`。
2. 需要背景时读 `--explain`（就是 `codes.md`），不要 `cat` 脚本。
3. `rules.toml` 里同 `code` 有 `fix`：按模板执行一次；`retry = true` 才重跑该步。
4. `severity = "ask"`：停下问用户，**不要自行选方向**（典型：多远端分叉、要改写
   已推送历史、记录的指针不是 HEAD 祖先）。
5. `severity = "fatal"`：把 `stderr_tail` 与 `log` 路径报给用户，给出 `rollback`。
6. 未知 `code`：只报 `step` + `rc` + `stderr_tail` 末尾 20 行 + `log`。

## 已知坑（脚本已内建，别手工重来）

| 现象 | 真因 | 脚本处理 |
|---|---|---|
| `cannot checkout new HEAD` / 子仓被当普通目录 | `.git/modules/<path>` 有、工作区缺 `.git` | `preflight` 补 `gitdir:` 文件 |
| `git add` 返回 1 但其实已暂存 | `.gitignore` 忽略的是已跟踪子模块，警告也算失败 | 用 `git diff --cached --name-status` 判成败 |
| `reset`/`rebase` 递归进子模块卡住 | 全局 `submodule.recurse = true` | 所有命令带 `-c submodule.recurse=false` |
| `stash` 后子仓还是 modified | stash 不捕获 gitlink | 不靠 stash，按子仓实际 HEAD 重建 |
| 子仓改动丢了 | 默认 detached HEAD | 先 `checkout <trunk>` 再动 |
| 主仓 rebase 被拒：`locally recorded submodule modifications` | 索引指针与子仓 HEAD 不一致 | 先 checkout 到 `origin/<主干>` 记录的 commit，rebase 后再 `submodule update` |

## 硬规则

- 没出过 `--dry-run` 计划就 `--apply` = 违规。
- 禁止 `--force`、`git push --force`、手写 `git reset --hard`。
- 多远端分叉、要改写已推送历史、指针悬空：**只汇报，不决策**。
- `--repo` 必须指向 super-repo 根（有 `.gitmodules` 的那层）。
- rebase 冲突时脚本会 `rebase --abort` 并退出；冲突必须人解决，然后从 `--resume` 起。
