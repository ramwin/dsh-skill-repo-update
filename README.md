# dsh-skill-repo-update

[![npm](https://img.shields.io/npm/v/dsh-skill-repo-update?logo=npm&color=cb3837)](https://www.npmjs.com/package/dsh-skill-repo-update)
[![license](https://img.shields.io/npm/l/dsh-skill-repo-update?color=blue)](LICENSE)
[![dsh-plugin](https://img.shields.io/badge/DSH-skill%20bundle-4d6bfe)](https://github.com/topics/dsh-plugin)

> 给 DeepSeek Harness 装一个 `repo-update` 技能：**主仓 + 子模块**的批量维护——fetch、
> 每个子仓快进或 rebase 到主干、把指针提交回来、推送、中断后断点续跑。
> 常态只回一行 `ok`，异常只回一个带 `code` 的信封。
>
> A DSH skill bundle for maintaining a git super-repo and its submodules in one
> pass, with a one-line success contract and a structured error envelope.

---

## 它解决什么问题

带几十个子模块的主仓，每维护一轮都要重复同一套动作：逐个子仓 `fetch` → 看落后没
→ 落后就 `rebase`/快进 → 回主仓 `git add <子仓>` 提交指针 → 先推子仓再推主仓。
过程中全是坑：`submodule.recurse = true` 让 `rebase` 递归卡死、`.git/modules` 有而
工作区缺 `.git` 被当普通目录、`git add` 因 `.gitignore` 返回 1 但其实已经暂存成功、
`stash` 不捕获 gitlink……

这个包把这些固化成**一个技能 + 一个脚本 + 一张错误规则表**：

- 技能告诉模型「先出计划、只有 push 不可逆、遇到 `ASK_*` 停下问人」；
- 脚本负责采集与执行，成功一行 `ok steps=7 pointers=3`；
- 失败给一个 JSON 信封（`step / rc / code / affected / stderr_tail / hint /
  reversible / rollback / suggested_next / log`），`rules.toml` 里存已知错误的修法。

## 安装

```bash
dsh plugin add dsh-skill-repo-update
```

装完这条 bundle 会在 profile 里加一行宿主插件；它只用 `ctx.skills`，没有浏览器端。
重启（或 patch 热加载）之后 `repo-update` 就进了技能目录。

> 只想要文件不装插件：把 `skills/repo-update/` 整个目录丢进
> `~/.dsh/skills/repo-update/` 也行（同一份 SKILL.md + 脚本）。

## 触发方式

技能名 `repo-update`，模型可自动路由，也可以直接点名：

- 「把所有 repo 更新到最新版本，本地有新 commit 就 rebase 到主干」
- 「主仓的指针 bump 一下」
- 「跑一下 repo-update，先 dry-run」
- 或者显式 `/repo-update`

模型拿到技能后会照里面的三段式走：**`--dry-run` 出计划 → 你确认 → `--apply`**。

## 手动用（不装插件也成立）

```bash
RU=$(npm root -g)/dsh-skill-repo-update/skills/repo-update/scripts/repo-update.py

python3 "$RU" --repo ~/github --dry-run              # 只出计划，不动任何东西
python3 "$RU" --repo ~/github --apply --no-push      # 本地做完（子仓 ff/rebase + 提交指针）
python3 "$RU" --repo ~/github --apply                # 连推送一起（不可逆）
python3 "$RU" --repo ~/github --apply --resume       # 中断后续跑
python3 "$RU" --explain                              # 逻辑摘要（给模型的最小上下文）
python3 "$RU" --self-test                            # 自测 + 规则表一致性
```

退出码：`0` 成功 / `2` 需人决策 / `3` 可重试 / `4` 已自愈 / `5` 未知。

## 三个自动档（0.2.0，默认全关）

默认约定没变：**遇到 `ASK_*` 就停下问人**。但真实维护里，一个多远端分叉的子仓
不该拖住整轮，主仓「只 bump 了指针」撞上远端的指针提交也不该变成人工 rebase。
于是有三个**显式**降级档：

| 旗标 | 作用 |
|---|---|
| `--skip-ask` | `ASK_*` → `WARN_SKIP_*`：跳过那个子仓/指针，其余照常处理（计入 `skipped=N`，不静默） |
| `--trunk-map '路径=引用'` | 直接指定某子仓主干；可重复，也可 `@文件`（每行一条，`#` 注释） |
| `--main-rebase pointers` | 主仓既领先又落后时自动 rebase，**只解子模块指针冲突**（后代优先） |

```bash
# 一个多远端子仓挡住整轮时：跳过它，其余做完
python3 "$RU" --repo ~/github --all-subs --apply --skip-ask

# 已经看清哪个远端才是主干
python3 "$RU" --repo ~/github --all-subs --apply --trunk-map 'django/x=origin/main'

# 主仓只是指针 bump 撞车（每周都遇到）
python3 "$RU" --repo ~/github --apply --main-rebase pointers
```

`--main-rebase` 三档：`ask`（默认）/ `pointers` / `off`。`pointers` 严格保守：
出现非指针冲突、或两边指针互相分叉（谁都不是谁的祖先）就 `rebase --abort`，
返回 `ERR_MAIN_REBASE_CONFLICT`，仓库回到调用前状态。

> 实现细节：git 自己合并子模块指针时**并不保证选后代**（同一个 fixture 实测能
> 出现两种结果），所以 rebase 成功后脚本会按「后代优先」把索引校回期望值，再
> `submodule update --checkout` 同步工作区，最后 amend 掉这次本地提交。

## 终态（脚本保证）

1. 每个已初始化子仓：`HEAD` == 自己主干 tip，或本地领先；
2. 主仓索引记录的指针 == 子仓实际 `HEAD`；
3. 主仓 `HEAD` == `origin/<主干>` 或本地领先；
4. 主仓工作区除子模块指针外没有别的已跟踪改动。

## 安全边界

- `push` 是唯一不可逆步骤，脚本把推送放最后一步；`--no-push` 可只做本地。
- 多远端分叉、要求改写已推送历史、指针悬空 → `ASK_*` 退出码 2，脚本**不猜**；
  自动档（`--skip-ask` / `--trunk-map` / `--main-rebase`）必须显式开启。
- 从不 `--force`，rebase 冲突只 `--abort` 后退出，交给人。

## 依赖

- `git`（有 `--recurse-submodules` 的现代版本）
- `python3` ≥ 3.9（只用标准库）
- 不联网、不调 API、不写仓外文件（状态与日志落在 `/tmp/repo-update/`）

## 开发

```bash
npm test          # node --test，自动发现 test/ 下用例
```

测试覆盖：frontmatter 剥离、`{{SKILL_DIR}}` 替换、脚本存在性、`apply()` 注册契约、
`cordis.patch.yml` 与包名一致、内嵌 `repo-update.py --self-test`，以及两条端到端集成测试
（真建 super-repo fixture）：`--main-rebase pointers` 能解「一方是后代」的指针冲突并
把工作区同步干净；两边指针互相分叉时返回 `ERR_MAIN_REBASE_CONFLICT` 并回滚。

## 许可

MIT © ramwin
