#!/usr/bin/env python3
"""repo-update —— 主仓 + 子仓的重复性维护入口.

设计目标(见 ai/coding/repetitive-ops-automation.md):
  常态路径只输出一行 `ok ...`;异常只输出结构化信封(错误码 + 最小字段),
  由 rules.toml 承接已知错误的自动修法,未知错误才交给 AI/人。

用法:
  repo-update.py --explain              # 打印逻辑摘要(给 AI 的最小上下文)
  repo-update.py --dry-run              # 只采集 + 出计划,不动任何东西
  repo-update.py --apply                # 执行
  repo-update.py --apply --no-push      # 执行到提交指针,不推
  repo-update.py --apply --resume       # 断点续跑
  repo-update.py --self-test            # 纯函数自测
  repo-update.py --json ...             # 成功行与信封都走 JSON

退出码: 0 成功 / 2 需人决策 / 3 可重试 / 4 已自愈 / 5 未知
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent  # npm 包里是 skills/repo-update/scripts
# codes.md / rules.toml 与脚本的相对位置取决于布局:
#   npm 包      —— skills/repo-update/{codes.md,scripts/repo-update.py}  → 在上一级
#   源仓 script —— script/repo-update/{codes.md,repo-update.py}          → 在同一级
# 两种都要能跑，先看上一级，再回落到同级。
SKILL_ROOT = HERE.parent if (HERE.parent / "codes.md").exists() else HERE
CODES_MD = SKILL_ROOT / "codes.md"
RULES_TOML = SKILL_ROOT / "rules.toml"
STATE_DIR = Path(os.environ.get("REPO_UPDATE_STATE", "/tmp/repo-update"))
STEPS = ("preflight", "fetch", "rebase-subs", "ff-main", "commit-pointers", "push", "verify")
ENVELOPE_KEYS = ("step", "rc", "code", "affected", "stderr_tail", "hint", "reversible", "rollback", "suggested_next", "log")

# 退出码语义见 codes.md
EXIT_OK, EXIT_ASK, EXIT_RETRY, EXIT_FIXED, EXIT_UNKNOWN = 0, 2, 3, 4, 5


# ---------------------------------------------------------------- 过程控制


@dataclass
class Run:
    repo: Path
    run_id: str
    log_dir: Path
    apply: bool
    push: bool
    json_out: bool
    timeout: int
    start_head: str = ""
    start_origin: str = ""
    skip_ask: bool = False
    main_rebase: str = "ask"
    trunk_map: dict[str, str] = field(default_factory=dict)
    done: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)
    warns: list[str] = field(default_factory=list)
    staged: list[str] = field(default_factory=list)
    pushed_subs: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def log_file(self, step: str) -> Path:
        return self.log_dir / f"{step}.log"

    def event(self, step: str, code: str = "", affected: str = "") -> None:
        ev = {"ts": round(time.time(), 3), "run": self.run_id, "step": step, "code": code, "affected": affected}
        with (self.log_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")


def git(args: list[str], cwd: Path, timeout: int = 120, extra_env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """跑一条 git(或任意)命令,永不抛异常,把输出截断保存。"""
    cmd = ["git", *args]
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    try:
        cp = subprocess.run(
            cmd, cwd=str(cwd), timeout=timeout, capture_output=True,
            text=True, encoding="utf-8", errors="replace", env=env,
        )
        return cp.returncode, cp.stdout or "", cp.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s: {' '.join(args)}"
    except FileNotFoundError as exc:
        return 127, "", str(exc)


def tail(text: str, n: int = 20) -> list[str]:
    return [line.rstrip() for line in text.strip().splitlines()[-n:]]


def write_log(run: Run, step: str, text: str) -> None:
    with run.log_file(step).open("a", encoding="utf-8") as fh:
        fh.write(text if text.endswith("\n") else text + "\n")


# ---------------------------------------------------------------- 信封 / 退出


def envelope(run: Run, *, step: str, rc: int, code: str, affected: list[str],
             stderr: str = "", hint: list[str] | None = None, reversible: bool = True,
             rollback: str = "", suggested_next: list[str] | None = None) -> None:
    """只把最小字段交给调用方(AI);完整日志留在 log 路径里。"""
    env = {
        "step": step,
        "rc": rc,
        "code": code,
        "affected": affected,
        "stderr_tail": tail(stderr, 20),
        "hint": hint or [],
        "reversible": reversible,
        "rollback": rollback,
        "suggested_next": suggested_next or [],
        "log": str(run.log_file(step)),
    }
    assert set(env) == set(ENVELOPE_KEYS), "信封字段漂移"
    run.event(step, code, ",".join(affected))
    print(json.dumps(env, ensure_ascii=False), file=sys.stderr)
    if not run.json_out:
        print(f"  ({code} 的说明见 {CODES_MD.name};完整日志 {env['log']})", file=sys.stderr)


def bail(run: Run, exit_code: int, **kw) -> "NoReturn":  # type: ignore[name-defined]
    rc = kw.pop("rc", 1)
    envelope(run, rc=rc, **kw)
    raise SystemExit(exit_code)


# ---------------------------------------------------------------- 采集


@dataclass
class Sub:
    path: str
    head: str
    index: str
    flag: str  # ' ' 一致 / '+' 指针不同 / '-' 未初始化

    @property
    def pointer_differs(self) -> bool:
        return self.index and self.head and self.index != self.head


def parse_submodule_status(text: str) -> list[Sub]:
    """解析 `git submodule status` 的一行: 前缀 + sha + 空格 + 路径 (可带 (heads/xxx))。"""
    subs: list[Sub] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        flag, rest = line[0], line[1:].strip()
        parts = rest.split(None, 1)
        if len(parts) != 2:
            continue
        sha, path = parts[0], parts[1].split(" (")[0].strip()
        # 注意: status 行里的 sha 是"工作区检出"的提交,不是索引里的指针,
        # 指针必须另取 `git rev-parse :<path>`,否则比较永远相等(实测踩过)。
        subs.append(Sub(path=path, head=sha, index="", flag=flag))
    return subs


def collect(run: Run) -> list[Sub]:
    # 注意: 不要加 --recursive —— 嵌套子模块的 .gitmodules 映射一旦坏了,
    # git 会中途报错并截断输出,导致后面的子仓被漏采(实测踩过)。
    rc, out, err = git(["submodule", "status"], run.repo)
    write_log(run, "collect", out + err)
    subs = parse_submodule_status(out)
    keep: list[Sub] = []
    for sub in subs:
        if sub.flag == "-":
            continue  # 未初始化,不碰
        p = run.repo / sub.path
        r, h, _ = git(["rev-parse", "HEAD"], p, run.timeout)
        if r != 0:
            continue
        sub.head = h.strip()
        ri, idx, _ = git(["rev-parse", ":" + sub.path], run.repo, run.timeout)
        sub.index = idx.strip() if ri == 0 else ""
        keep.append(sub)
    return keep


# ---------------------------------------------------------------- 规则


def load_rules() -> dict[str, dict]:
    if not RULES_TOML.exists():
        return {}
    try:
        import tomllib

        with RULES_TOML.open("rb") as fh:
            return {r["code"]: r for r in tomllib.load(fh).get("rule", [])}
    except Exception:  # 规则文件坏了不应该挡住主流程
        return {}


# ---------------------------------------------------------------- 子仓主干判定


def _trunk_map_lines(raw: str) -> list[str]:
    """`@文件` 读文件内容,否则单行;`#` 注释在调用处剥掉。"""
    if raw.startswith("@"):
        return Path(raw[1:]).read_text(encoding="utf-8").splitlines()
    return [raw]


def parse_trunk_map(values: list[str]) -> dict[str, str]:
    """解析 `--trunk-map`:每个值是 `子仓路径=远端引用`,可重复,也可用 `@文件`。

    纯函数,便于自测;路径与引用都不做 git 校验(校验在 sub_trunk 里做,
    失效的映射只记 WARN 并回落到自动判定)。
    """
    out: dict[str, str] = {}
    for raw in values or []:
        for line in _trunk_map_lines(raw):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            if "=" not in line:
                raise ValueError(f"--trunk-map 需要 `子仓路径=引用`,收到: {line}")
            path, ref = (x.strip() for x in line.split("=", 1))
            if not path or not ref:
                raise ValueError(f"--trunk-map 路径或引用为空: {line}")
            out[path] = ref
    return out


def sub_trunk(run: Run, sub: Sub) -> tuple[str | None, str]:
    """返回 (主干引用, 错误码)。优先级: --trunk-map → upstream → 远端同名分支 → main → master。"""
    p = run.repo / sub.path
    override = run.trunk_map.get(sub.path)
    if override:
        rc = git(["rev-parse", "--verify", "--quiet", override + "^{commit}"], p, run.timeout)[0]
        if rc == 0:
            run.warns.append(f"WARN_TRUNK_OVERRIDE {sub.path} {override}")
            return override, ""
        run.warns.append(f"WARN_TRUNK_OVERRIDE_INVALID {sub.path} {override}")
        # 映射失效 → 回落到自动判定,不因手滑让整轮停工

    rc, out, _ = git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], p, run.timeout)
    if rc == 0 and out.strip():
        return out.strip(), ""

    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], p, run.timeout)[1].strip()
    rc, out, _ = git(["for-each-ref", "--format=%(refname)", "refs/remotes/"], p, run.timeout)
    remotes = [r for r in out.split() if r and not r.endswith("/HEAD")]

    candidates: list[str] = []
    if branch and branch != "HEAD":
        candidates += [r for r in remotes if r.endswith("/" + branch)]
    for name in ("main", "master"):
        candidates += [r for r in remotes if r.endswith("/" + name) and r not in candidates]
    if not candidates:
        return None, "WARN_NO_TRUNK"

    # 多个候选且互相分叉 → 主干不唯一,必须问人
    base = candidates[0]
    for other in candidates[1:]:
        c = git(["rev-list", "--left-right", "--count", f"{base}...{other}"], p, run.timeout)
        if c[0] != 0:
            continue
        behind, ahead = (int(x) for x in c[1].split())
        if behind and ahead:
            return None, "ASK_MULTI_TRUNK"
    return base, ""


def ahead_behind(run: Run, path: Path, left: str, right: str) -> tuple[int, int]:
    rc, out, _ = git(["rev-list", "--left-right", "--count", f"{left}...{right}"], path, run.timeout)
    if rc != 0:
        return -1, -1
    b, a = out.split()
    return int(b), int(a)


def is_published(run: Run, path: Path, ref: str = "HEAD") -> bool:
    rc, out, _ = git(["for-each-ref", "--contains", ref, "--format=%(refname)", "refs/remotes/"], path, run.timeout)
    return rc == 0 and bool(out.strip())


def has_worktree_changes(run: Run, path: Path) -> bool:
    """子仓工作区是否有非指针改动(有就不碰它)。"""
    rc, out, _ = git(["status", "--porcelain", "--untracked-files=no"], path, run.timeout)
    return rc == 0 and bool(out.strip())


# ---------------------------------------------------------------- 各步骤


def step_preflight(run: Run, dirty_policy: str) -> None:
    rc, out, err = git(["rev-parse", "--show-toplevel"], run.repo)
    if rc != 0:
        bail(run, EXIT_ASK, step="preflight", rc=rc, code="ERR_NOT_A_REPO",
             affected=[str(run.repo)], stderr=err)
    run.repo = Path(out.strip())
    run.start_head = git(["rev-parse", "HEAD"], run.repo, run.timeout)[1].strip()
    run.start_origin = git(["rev-parse", "--abbrev-ref", "@{u}"], run.repo, run.timeout)[1].strip()

    # 只采集一次,后面两步复用
    subs_found = collect(run)

    # gitfile 修复: .git/modules 有、工作区缺 .git
    for sub in subs_found:
        p = run.repo / sub.path
        gitfile = p / ".git"
        module = run.repo / ".git" / "modules" / sub.path
        if not gitfile.exists() and module.exists():
            rel = os.path.relpath(module, p)
            if run.apply:
                gitfile.write_text(f"gitdir: {rel}\n", encoding="utf-8")
                run.fixed.append("ERR_GITFILE_MISSING")
                run.event("preflight", "ERR_GITFILE_MISSING", sub.path)
            else:
                print(f"plan fix ERR_GITFILE_MISSING {sub.path}")

    # 主仓脏文件策略: 非子模块的已跟踪改动 → 默认停下问人
    rc, out, _ = git(["status", "--porcelain=v1"], run.repo, run.timeout)
    subs = {s.path for s in subs_found}
    blocked = []
    for line in out.splitlines():
        if not line.strip():
            continue
        code, path = line[:2], line[3:].strip().strip('"')
        if code == "??":
            run.warns.append(f"WARN_UNTRACKED {path}")
            continue
        if path in subs or any(path.startswith(s + "/") for s in subs):
            continue  # 子模块指针/内容变化由后面步骤处理
        blocked.append(path)
    if blocked:
        if dirty_policy == "ask":
            bail(run, EXIT_ASK, step="preflight", rc=0, code="ASK_DIRTY_WORKTREE",
                 affected=blocked, hint=["先提交或 stash 这些文件"],
                 suggested_next=["git status --porcelain"], reversible=True)
        run.warns.append("WARN_DIRTY_WORKTREE " + ",".join(blocked))
    run.done.append("preflight")


def step_fetch(run: Run) -> None:
    rc, out, err = git(["fetch", "--all", "--prune", "--quiet"], run.repo, run.timeout)
    write_log(run, "fetch", out + err)
    if rc != 0:
        run.warns.append("WARN_REMOTE_UNREACHABLE main:" + tail(err, 1)[0] if err.strip() else "WARN_REMOTE_UNREACHABLE main")
    run.done.append("fetch")


def skip_ask(run: Run, step: str, code: str, target: str, dry_line: str = "") -> None:
    """`--skip-ask`:把一次 ASK 降级成 WARN + 跳过,继续处理其余子仓/指针。"""
    warn = f"WARN_SKIP_{code.removeprefix('ASK_')} {target}"
    run.warns.append(warn)
    run.skipped.append(target)
    run.event(step, warn.split(" ", 1)[0], target)
    if dry_line:
        print(dry_line)


def step_rebase_subs(run: Run, all_subs: bool = False) -> None:
    changed = 0
    subs = collect(run)
    targets = subs if all_subs else [s for s in subs if s.pointer_differs]
    for sub in targets:
        p = run.repo / sub.path
        if has_worktree_changes(run, p):
            run.warns.append(f"WARN_SUB_DIRTY {sub.path}")
            continue
        trunk, code = sub_trunk(run, sub)
        if code == "ASK_MULTI_TRUNK":
            if not run.skip_ask:
                bail(run, EXIT_ASK, step="rebase-subs", rc=0, code=code, affected=[sub.path],
                     hint=["同一子仓的多个远端主干已分叉,选一个再继续",
                           "或用 --trunk-map '<子仓路径>=<远端引用>' 指定,或 --skip-ask 跳过"],
                     suggested_next=[f"git -C {shlex.quote(sub.path)} log --oneline --graph --all -12"],
                     reversible=False)
            skip_ask(run, "rebase-subs", code, sub.path, f"plan skip {sub.path} ASK_MULTI_TRUNK (--skip-ask)")
            continue
        if not trunk:
            run.warns.append(f"{code} {sub.path}")
            continue
        rr, out, err = git(["fetch", "--quiet", "--all", "--prune"], p, run.timeout)
        if rr != 0:
            run.warns.append(f"WARN_REMOTE_UNREACHABLE {sub.path}")
        behind, ahead = ahead_behind(run, p, trunk, "HEAD")
        if behind <= 0:
            continue
        if ahead > 0 and is_published(run, p):
            if not run.skip_ask:
                bail(run, EXIT_ASK, step="rebase-subs", rc=0, code="ASK_HISTORY_REWRITE",
                     affected=[sub.path],
                     hint=[f"{sub.path} 有已推送的本地提交,rebase 会改写公开历史",
                           "或 --skip-ask 跳过它、人工决定是否改写"],
                     suggested_next=[f"git -C {shlex.quote(sub.path)} log --oneline {trunk}..HEAD"],
                     reversible=False)
            skip_ask(run, "rebase-subs", "ASK_HISTORY_REWRITE", sub.path,
                     f"plan skip {sub.path} ASK_HISTORY_REWRITE behind={behind} ahead={ahead}")
            continue
        if not run.apply:
            print(f"plan rebase {sub.path} behind={behind} ahead={ahead} trunk={trunk}")
            continue
        rb, o, e = git(["rebase", trunk], p, run.timeout)
        write_log(run, "rebase-subs", f"{sub.path} rebase {trunk}: rc={rb}\n{o}{e}")
        if rb != 0:
            git(["rebase", "--abort"], p, run.timeout)
            bail(run, EXIT_UNKNOWN, step="rebase-subs", rc=rb, code="ERR_REBASE_CONFLICT",
                 affected=[sub.path], stderr=e, hint=["冲突需要人判断"],
                 rollback=f"git -C {shlex.quote(sub.path)} rebase --abort", reversible=True)
        changed += 1
        run.event("rebase-subs", "", sub.path)
    if not run.apply:
        print(f"plan rebase-subs targets={len(targets)} changed={changed}")
    run.done.append("rebase-subs")


def unmerged_paths(run: Run) -> list[str]:
    rc, out, _ = git(["diff", "--name-only", "--diff-filter=U"], run.repo, run.timeout)
    return [line for line in out.splitlines() if line.strip()] if rc == 0 else []


def gitlink_stages(run: Run, path: str) -> dict[str, tuple[str, str]]:
    """读一个冲突路径的 `git ls-files -u`:返回 {stage: (mode, sha)}。"""
    rc, out, _ = git(["ls-files", "-u", "--", path], run.repo, run.timeout)
    stages: dict[str, tuple[str, str]] = {}
    if rc != 0:
        return stages
    for line in out.splitlines():
        meta, _, _path = line.partition("\t")
        parts = meta.split()
        if len(parts) >= 3:
            stages[parts[2]] = (parts[0], parts[1])
    return stages


def pick_descendant(run: Run, sub_path: str, ours: str, theirs: str) -> tuple[str | None, str]:
    """主仓 rebase 冲突里挑「后代那个」提交。

    rebase 语义:stage2 = ours(rebase 目标/上游),stage3 = theirs(正在重放的本地提交)。
    只有一方是另一方的祖先时才能自动取舍;两边都前进过 → 不能猜。
    """
    p = run.repo / sub_path
    if git(["merge-base", "--is-ancestor", ours, theirs], p, run.timeout)[0] == 0:
        return theirs, "local-descendant"
    if git(["merge-base", "--is-ancestor", theirs, ours], p, run.timeout)[0] == 0:
        return ours, "upstream-descendant"
    return None, "diverged"


def sync_sub_checkouts(run: Run) -> None:
    """让子仓工作区检出与索引指针一致。

    rebase 可能只更新索引里的 gitlink、把工作区留在旧提交(实测:指针冲突被 git
    自动解决时就是这样),不修的话下一步会把「旧检出」当成待提交的新指针。
    """
    for sub in collect(run):
        if not sub.pointer_differs:
            continue
        rc, out, err = git(["-c", "submodule.recurse=false", "submodule", "update",
                            "--checkout", "--", sub.path], run.repo, run.timeout)
        write_log(run, "ff-main", f"submodule update {sub.path}: rc={rc}\n{out}{err}")
        if rc != 0:
            run.warns.append(f"WARN_SUB_CHECKOUT {sub.path}")


def rebase_in_progress(run: Run) -> bool:
    for name in ("rebase-merge", "rebase-apply"):
        rc, out, _ = git(["rev-parse", "--git-path", name], run.repo, run.timeout)
        if rc == 0 and out.strip() and (run.repo / out.strip()).exists():
            return True
    return False


def resolve_pointer_conflicts(run: Run, conflicts: list[str]) -> tuple[bool, str]:
    """把所有子模块指针冲突按「后代优先」解决;出现任何不能自动判定的冲突就整体放弃。"""
    for path in conflicts:
        stages = gitlink_stages(run, path)
        if not {"2", "3"} <= set(stages):
            return False, f"{path}: 只有单边改动(缺 stage2/3),不是双方指针冲突"
        if stages["2"][0] != "160000" or stages["3"][0] != "160000":
            return False, f"{path}: 不是子模块指针冲突(mode {stages['2'][0]}/{stages['3'][0]})"
        chosen, why = pick_descendant(run, path, stages["2"][1], stages["3"][1])
        if not chosen:
            return False, (f"{path}: 上游与本地指针互相分叉"
                           f"({stages['2'][1][:7]} vs {stages['3'][1][:7]}),不能自动取舍")
        git(["update-index", "--cacheinfo", f"160000,{chosen},{path}"], run.repo, run.timeout)
        # 工作区跟上索引,否则下一步会把「旧检出」当成待提交的指针
        git(["-c", "submodule.recurse=false", "submodule", "update", "--checkout", "--", path],
            run.repo, run.timeout)
        run.event("ff-main", "WARN_POINTER_RESOLVED", f"{path} {chosen[:7]} {why}")
    return True, ""


def snapshot_pointers(run: Run, upstream: str) -> tuple[dict[str, str], dict[str, str]]:
    """记下 rebase 前后要用的两份指针:上游记录 vs 本地 HEAD 记录。"""
    up: dict[str, str] = {}
    local: dict[str, str] = {}
    for sub in collect(run):
        a = git(["rev-parse", "--verify", "-q", f"HEAD:{sub.path}"], run.repo, run.timeout)[1].strip()
        b = git(["rev-parse", "--verify", "-q", f"{upstream}:{sub.path}"], run.repo, run.timeout)[1].strip()
        if a and b:
            local[sub.path] = a
            up[sub.path] = b
    return up, local


def reconcile_pointers(run: Run, up: dict[str, str], local: dict[str, str]) -> int:
    """rebase 后把指针校回「后代优先」。

    git 自己合并子模块指针时并不保证选后代(实测同一种 fixture 两种结果),
    所以结果不信 git:两边指针可比时,直接按后代把索引校回期望值。
    """
    fixed = 0
    for path, up_sha in up.items():
        local_sha = local.get(path)
        if not local_sha or local_sha == up_sha:
            continue
        chosen, why = pick_descendant(run, path, up_sha, local_sha)
        if not chosen:
            continue  # 互相分叉:留给冲突处理/人
        cur = git(["rev-parse", f":{path}"], run.repo, run.timeout)[1].strip()
        if cur == chosen:
            continue
        git(["update-index", "--cacheinfo", f"160000,{chosen},{path}"], run.repo, run.timeout)
        run.event("ff-main", "WARN_POINTER_RESOLVED", f"{path} {chosen[:7]} {why}(git 选了 {cur[:7]})")
        fixed += 1
    return fixed


def rebase_main_pointers(run: Run, upstream: str) -> tuple[bool, str]:
    """主仓「本地提交 + 落后远端」时的自动降级:只自动解子模块指针冲突。

    严格保守:出现非指针冲突、或两边指针互相分叉,就 `--abort` 并返回原因。
    """
    no_recurse = ["-c", "submodule.recurse=false"]
    edit_env = {"GIT_EDITOR": "true"}
    rc, out, err = git([*no_recurse, "rebase", upstream], run.repo, run.timeout)
    write_log(run, "ff-main", f"auto rebase {upstream}: rc={rc}\n{out}{err}")
    last = err or out
    up_ptrs, local_ptrs = snapshot_pointers(run, upstream)
    for _ in range(40):
        if rc == 0:
            fixed = reconcile_pointers(run, up_ptrs, local_ptrs)
            sync_sub_checkouts(run)
            if fixed:
                a_rc, a_out, a_err = git(["commit", "--amend", "--no-edit", "--no-verify"],
                                         run.repo, run.timeout)
                write_log(run, "ff-main", f"amend after reconcile: rc={a_rc}\n{a_out}{a_err}")
                if a_rc != 0:
                    run.warns.append("WARN_AMEND_FAILED")
            return True, ""
        if not rebase_in_progress(run):
            return False, (tail(last, 3) or ["rebase 未启动"])[-1]
        conflicts = unmerged_paths(run)
        if conflicts:
            ok, why = resolve_pointer_conflicts(run, conflicts)
            if not ok:
                git([*no_recurse, "rebase", "--abort"], run.repo, run.timeout)
                return False, why
            rc, out, err = git([*no_recurse, "rebase", "--continue"], run.repo, run.timeout, extra_env=edit_env)
            write_log(run, "ff-main", f"rebase --continue: rc={rc}\n{out}{err}")
            last = err or out
            continue
        # 没有冲突却停住:要么已有暂存改动等着落成提交,要么这个补丁是空的
        if git(["diff", "--cached", "--quiet"], run.repo, run.timeout)[0] != 0:
            c_rc, c_out, c_err = git(["commit", "--no-verify", "-C", "REBASE_HEAD"], run.repo, run.timeout)
            write_log(run, "ff-main", f"commit -C REBASE_HEAD: rc={c_rc}\n{c_out}{c_err}")
            if c_rc != 0:
                git([*no_recurse, "rebase", "--abort"], run.repo, run.timeout)
                return False, (tail(c_err, 3) or ["提交重放失败"])[-1]
            rc, out, err = git([*no_recurse, "rebase", "--continue"], run.repo, run.timeout, extra_env=edit_env)
            write_log(run, "ff-main", f"rebase --continue: rc={rc}\n{out}{err}")
            last = err or out
            continue
        rc, out, err = git([*no_recurse, "rebase", "--skip"], run.repo, run.timeout)
        write_log(run, "ff-main", f"rebase --skip: rc={rc}\n{out}{err}")
        last = err or out
    git([*no_recurse, "rebase", "--abort"], run.repo, run.timeout)
    return False, "自动 rebase 超过 40 轮仍未结束，已 abort"


def step_ff_main(run: Run) -> None:
    if not run.start_origin:
        run.warns.append("WARN_NO_UPSTREAM main")
        run.done.append("ff-main")
        return
    behind, ahead = ahead_behind(run, run.repo, run.start_origin, "HEAD")
    if behind > 0 and ahead > 0:
        if run.main_rebase == "pointers":
            if not run.apply:
                print(f"plan main-rebase pointers behind={behind} ahead={ahead}")
                run.done.append("ff-main")
                return
            ok, why = rebase_main_pointers(run, run.start_origin)
            if not ok:
                bail(run, EXIT_ASK, step="ff-main", rc=0, code="ERR_MAIN_REBASE_CONFLICT",
                     affected=["<主仓>"],
                     hint=[f"自动解指针冲突失败:{why}", "--main-rebase=pointers 只解子模块指针冲突"],
                     suggested_next=["git log --oneline --graph --all -12"], reversible=False)
            run.event("ff-main", "", "auto-rebase-pointers")
            run.done.append("ff-main")
            return
        if run.main_rebase == "off" or run.skip_ask:
            run.warns.append("WARN_MAIN_DIVERGED_SKIPPED <主仓>")
            run.skipped.append("<主仓>")
            run.done.append("ff-main")
            return
        bail(run, EXIT_ASK, step="ff-main", rc=0, code="ASK_MAIN_DIVERGED",
             affected=["<主仓>"], hint=["主仓既有本地提交又落后远端",
                                        "或 --main-rebase pointers 自动解指针冲突,或 --skip-ask 跳过"],
             suggested_next=["git log --oneline --graph --all -12"], reversible=False)
    if behind == 0:
        run.done.append("ff-main")
        return
    print(f"plan ff-main {behind} commits")
    if not run.apply:
        run.done.append("ff-main")
        return
    rc, out, err = git(["-c", "submodule.recurse=false", "rebase", run.start_origin], run.repo, run.timeout)
    write_log(run, "ff-main", out + err)
    if rc != 0:
        git(["rebase", "--abort"], run.repo, run.timeout)
        bail(run, EXIT_UNKNOWN, step="ff-main", rc=rc, code="ERR_MAIN_REBASE",
             affected=["<主仓>"], stderr=err, hint=["用 -c submodule.recurse=false 避免递归进子模块"],
             rollback="git rebase --abort", reversible=True)
    sync_sub_checkouts(run)
    run.done.append("ff-main")


def step_commit_pointers(run: Run) -> None:
    subs = collect(run)
    stale = []
    for sub in subs:
        if not sub.pointer_differs:
            continue
        p = run.repo / sub.path
        rc, _, _ = git(["merge-base", "--is-ancestor", sub.index, sub.head], p, run.timeout)
        if rc != 0:
            if run.skip_ask:
                skip_ask(run, "commit-pointers", "ASK_STALE_POINTER", sub.path,
                         f"plan skip pointer {sub.path} {sub.index[:7]}->{sub.head[:7]} (旧指针/悬空)")
                continue
            stale.append(f"{sub.path} {sub.index[:7]}->{sub.head[:7]}")
            continue
        print(f"plan pointer {sub.path} {sub.index[:7]}->{sub.head[:7]}")
        run.staged.append(sub.path)
        if not run.apply:
            continue
        add_rc, add_out, add_err = git(["add", "--", sub.path], run.repo, run.timeout)
        staged = git(["diff", "--cached", "--name-only", "--", sub.path], run.repo, run.timeout)[1].strip()
        if add_rc != 0 and not staged:
            bail(run, EXIT_UNKNOWN, step="commit-pointers", rc=add_rc, code="ERR_ADD_FAILED",
                 affected=[sub.path], stderr=add_err, reversible=True)
        if add_rc != 0 and staged:
            run.fixed.append("WARN_IGNORED_PATH")
            run.event("commit-pointers", "WARN_IGNORED_PATH", sub.path)

    if stale:
        bail(run, EXIT_ASK, step="commit-pointers", rc=0, code="ASK_STALE_POINTER",
             affected=stale, hint=["索引里的指针不是 HEAD 的祖先(旧指针/悬空对象),不能自动降级",
                                    "或 --skip-ask 跳过这些指针、其余照常提交"],
             suggested_next=["git submodule status --recursive"], reversible=True)

    if not run.apply:
        run.done.append("commit-pointers")
        return
    if not run.staged:
        run.done.append("commit-pointers")
        return
    if git(["rev-parse", "HEAD"], run.repo, run.timeout)[1].strip() != run.start_head:
        bail(run, EXIT_ASK, step="commit-pointers", rc=0, code="ERR_HEAD_MOVED",
             affected=["<主仓>"], hint=["提交前发现 HEAD 已变(疑似并发会话),停止"],
             reversible=True)
    msg = "chore: 同步子模块指针\n\n" + "\n".join(f"- {p}" for p in run.staged) + "\n"
    rc, out, err = git(["commit", "-m", msg], run.repo, run.timeout)
    write_log(run, "commit-pointers", out + err)
    if rc != 0:
        bail(run, EXIT_UNKNOWN, step="commit-pointers", rc=rc, code="ERR_COMMIT_FAILED",
             affected=run.staged, stderr=err, reversible=True,
             suggested_next=["git diff --cached --name-status"])
    run.event("commit-pointers", "", ",".join(run.staged))
    run.done.append("commit-pointers")


def step_push(run: Run) -> None:
    if not run.push:
        run.done.append("push")
        return
    if not run.apply:
        for sub in collect(run):
            p = run.repo / sub.path
            if git(["rev-parse", "--abbrev-ref", "@{u}"], p, run.timeout)[0] == 0:
                _, ahead = ahead_behind(run, p, "@{u}", "HEAD")
                if ahead > 0:
                    print(f"plan push {sub.path} ({ahead} commits)")
        run.done.append("push")
        return
    # 子仓先推,主仓后推:主仓指针必须指向"远端已存在"的提交
    failed: list[str] = []
    for sub in collect(run):
        p = run.repo / sub.path
        rc_up, up, _ = git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], p, run.timeout)
        if rc_up != 0:
            continue
        _, ahead = ahead_behind(run, p, "@{u}", "HEAD")
        if ahead <= 0:
            continue
        remote = up.strip().split("/", 1)[0]
        print(f"plan push {sub.path} -> {remote} ({ahead} commits)")
        rc, out, err = git(["push", remote, "HEAD"], p, max(run.timeout, 300))
        write_log(run, "push", f"{sub.path}: rc={rc}\n{out}{err}")
        if rc != 0:
            run.warns.append(f"WARN_REMOTE_UNREACHABLE {sub.path}")
            failed.append(sub.path)
        else:
            run.pushed_subs.append(sub.path)

    # 刚提交的指针里,只要有一个子仓没推上去,就不推主仓
    blocked = [p for p in failed if p in run.staged]
    if blocked:
        bail(run, EXIT_RETRY, step="push", rc=0, code="ERR_SUBMODULE_PUSH_FAILED",
             affected=blocked, hint=["子仓提交没推上去,主仓指针不能指向不存在的提交"],
             suggested_next=[f"git -C {shlex.quote(p)} push" for p in blocked],
             reversible=True)

    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], run.repo, run.timeout)[1].strip()
    rc, out, err = git(["push", "--no-recurse-submodules", "origin", branch], run.repo, max(run.timeout, 300))
    write_log(run, "push", out + err)
    if rc != 0:
        bail(run, EXIT_RETRY, step="push", rc=rc, code="ERR_PUSH_REJECTED", affected=[branch],
             stderr=err, hint=["常见原因: 远端有新提交 / 钩子拒绝 / 网络"],
             suggested_next=[f"git -c submodule.recurse=false pull --rebase && git push --no-recurse-submodules origin {branch}"],
             reversible=False)
    run.event("push", "", branch)
    run.done.append("push")


def step_verify(run: Run) -> None:
    subs = [s for s in collect(run) if s.pointer_differs]
    head = git(["rev-parse", "HEAD"], run.repo, run.timeout)[1].strip()
    state = "ok"
    if subs:
        state = "pending-pointers"
    print(f"{state} steps={len(run.done)} pointers={len(run.staged)} fixed={len(run.fixed)} "
          f"warnings={len(run.warns)} skipped={len(run.skipped)} "
          f"pushed_subs={len(run.pushed_subs)} head={head[:9]}")
    if run.warns:
        write_log(run, "verify", "\n".join(run.warns))
    if run.warns and run.json_out:
        print(json.dumps({"warnings": run.warns}, ensure_ascii=False), file=sys.stderr)
    run.event("verify", "", "")
    run.done.append("verify")


# ---------------------------------------------------------------- 状态/自测


def save_state(run: Run, args: argparse.Namespace) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "state.json").write_text(json.dumps({
        "run": run.run_id, "done": run.done, "warns": run.warns,
        "flags": {"no_push": not run.push, "repo": str(run.repo)},
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def load_done() -> list[str]:
    try:
        return json.loads((STATE_DIR / "state.json").read_text(encoding="utf-8")).get("done", [])
    except Exception:
        return []


def self_test() -> int:
    fails = 0

    def check(name: str, cond: bool) -> None:
        nonlocal fails
        print(("  ok   " if cond else "  FAIL ") + name)
        if not cond:
            fails += 1

    subs = parse_submodule_status(
        " 5eb0da1 c/x (heads/master)\n+90dcfa9 d/y (heads/main)\n-097da9d e/z\n"
    )
    check("解析: 一致行 flag 为空格", subs[0].flag == " " and subs[0].path == "c/x")
    check("解析: '+' 标记且路径去括号", subs[1].flag == "+" and subs[1].path == "d/y")
    check("解析: '-' 未初始化", subs[2].flag == "-" and subs[2].path == "e/z")
    check("解析: 索引 SHA 不从 status 行取", subs[1].index == "")
    check("信封字段固定", set(ENVELOPE_KEYS) == {
        "step", "rc", "code", "affected", "stderr_tail", "hint",
        "reversible", "rollback", "suggested_next", "log"})
    check("tail 截断到 n 行", len(tail("\n".join(str(i) for i in range(50)), 20)) == 20)

    # --trunk-map / --skip-ask / --main-rebase 的纯逻辑
    tm = parse_trunk_map(["a/b=origin/main", "c/d=origin/master  # 行尾注释", "a/b=origin/dev"])
    check("trunk-map: 解析 + 后者覆盖 + 剥注释", tm == {"a/b": "origin/dev", "c/d": "origin/master"})
    try:
        parse_trunk_map(["缺少等号"])
        check("trunk-map: 缺 `=` 必须报错", False)
    except ValueError:
        check("trunk-map: 缺 `=` 必须报错", True)
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "map.txt"
        f.write_text("# 注释\nx/y=origin/main\n\nz/w=origin/test\n", encoding="utf-8")
        check("trunk-map: @文件 + 空行/注释",
              parse_trunk_map(["@" + str(f)]) == {"x/y": "origin/main", "z/w": "origin/test"})

    class _Stub:
        def __init__(self) -> None:
            self.warns: list[str] = []
            self.skipped: list[str] = []
            self.events: list[tuple[str, str, str]] = []

        def event(self, step: str, code: str = "", affected: str = "") -> None:
            self.events.append((step, code, affected))

    stub = _Stub()
    skip_ask(stub, "rebase-subs", "ASK_MULTI_TRUNK", "x/y")  # type: ignore[arg-type]
    check("skip-ask: WARN 码由 ASK 码派生", stub.warns == ["WARN_SKIP_MULTI_TRUNK x/y"]
          and stub.skipped == ["x/y"] and stub.events[0][1] == "WARN_SKIP_MULTI_TRUNK")

    opts = {o for a in build_parser()._actions for o in a.option_strings}
    check("新旗标都已接上", {"--skip-ask", "--trunk-map", "--main-rebase"} <= opts)
    check("--main-rebase 默认 ask", build_parser().parse_args([]).main_rebase == "ask")

    rules = load_rules()
    if rules:
        codes = set(re.findall(r"`([A-Z][A-Z0-9_]+)`", CODES_MD.read_text(encoding="utf-8"))) if CODES_MD.exists() else set()
        missing = [c for c in rules if c not in codes]
        check(f"规则都在 codes.md 里({len(rules)} 条)", not missing)
        if missing:
            print("     缺失:", missing)
    else:
        print("  skip rules.toml 为空")
    print(f"self-test: {'PASS' if not fails else f'{fails} FAILED'}")
    return EXIT_OK if not fails else EXIT_UNKNOWN


# ---------------------------------------------------------------- 入口


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="主仓 + 子仓的重复性维护(常态一行输出,异常一个信封)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="退出码: 0 成功 / 2 需人决策 / 3 可重试 / 4 已自愈 / 5 未知",
    )
    ap.add_argument("--repo", default=os.getcwd(), help="主仓路径,默认当前目录")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="只采集 + 出计划")
    g.add_argument("--apply", action="store_true", help="执行")
    g.add_argument("--explain", action="store_true", help="打印逻辑摘要(给 AI 的最小上下文)")
    g.add_argument("--self-test", action="store_true", help="纯函数自测")
    ap.add_argument("--json", action="store_true", help="成功行/警告也走 JSON")
    ap.add_argument("--resume", action="store_true", help="跳过 state.json 里已完成步骤")
    ap.add_argument("--no-push", action="store_true", help="只做到提交指针,不推送")
    ap.add_argument("--all-subs", action="store_true",
                    help="体检全部子仓(默认只处理指针变了的那些)")
    ap.add_argument("--dirty", choices=("ask", "warn"), default="ask",
                    help="主仓有非子模块脏文件时: ask 停下(默认) / warn 继续")
    ap.add_argument("--skip-ask", action="store_true",
                    help="把 ASK_* 降级成 WARN + 跳过,继续处理其余子仓/指针(默认停下问人)")
    ap.add_argument("--trunk-map", action="append", default=[], metavar="PATH=REF",
                    help="指定子仓主干,如 'django/django-eventlog=origin/main';可重复,也可写 @文件")
    ap.add_argument("--main-rebase", choices=("ask", "pointers", "off"), default="ask",
                    help="主仓既有本地提交又落后远端时: ask 停下(默认) / "
                         "pointers 自动解子模块指针冲突(后代优先) / off 跳过不管")
    ap.add_argument("--timeout", type=int, default=180, help="单条命令超时秒数")
    return ap


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)

    if args.explain:
        print(CODES_MD.read_text(encoding="utf-8") if CODES_MD.exists() else "(codes.md 缺失)")
        return EXIT_OK
    if args.self_test:
        return self_test()

    if not args.dry_run and not args.apply:
        build_parser().print_help()
        return EXIT_ASK

    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    try:
        trunk_map = parse_trunk_map(args.trunk_map)
    except (ValueError, OSError) as exc:
        print(f"--trunk-map 解析失败: {exc}", file=sys.stderr)
        return EXIT_ASK
    run = Run(
        repo=Path(args.repo).resolve(),
        run_id=f"{stamp}-{os.getpid()}",
        log_dir=STATE_DIR / "logs" / f"{stamp}-{os.getpid()}",
        apply=args.apply,
        push=not args.no_push,
        json_out=args.json,
        timeout=args.timeout,
        skip_ask=args.skip_ask,
        main_rebase=args.main_rebase,
        trunk_map=trunk_map,
    )
    run.log_dir.mkdir(parents=True, exist_ok=True)
    done_before = set(load_done()) if args.resume else set()

    steps = {
        "preflight": lambda: step_preflight(run, args.dirty),
        "fetch": lambda: step_fetch(run),
        "rebase-subs": lambda: step_rebase_subs(run, args.all_subs),
        "ff-main": lambda: step_ff_main(run),
        "commit-pointers": lambda: step_commit_pointers(run),
        "push": lambda: step_push(run),
        "verify": lambda: step_verify(run),
    }
    try:
        for name in STEPS:
            if name in done_before and name not in ("verify",):
                print(f"skip {name} (resume)")
                continue
            steps[name]()
    finally:
        save_state(run, args)
    return EXIT_OK if not run.warns or run.apply else EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
