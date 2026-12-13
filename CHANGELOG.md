# Changelog

## 0.2.1 — 2026-12-13

测试在 macOS（Apple Git 2.50，`init.defaultBranch=main`）上整片红，
`npm test` 在 Node 24 上直接起不来。两处都只影响开发，但「跑不了/跑不过的
检查等于没有检查」，所以照发一版钉住。

- **fix(test)**: fixture 建完裸仓立刻 `git symbolic-ref HEAD refs/heads/master`，
  不再依赖宿主 `init.defaultBranch`。此前 fixture 里所有 push 都显式写
  `HEAD:refs/heads/master`，而裸仓 HEAD 跟着默认分支走：Linux 默认 master 所以一直
  绿，Apple Git 默认 main 时 `git submodule add` 报
  `fatal: You are on a branch yet to be born`，3 个 `main-rebase` 集成测试全红。
  现状：macOS `node --test` 15/15 通过。
- **fix(scripts)**: `npm test` 从 `node --test test/` 改成 `node --test`。Node 24 把
  `test/` 当模块入口解析，报 `Cannot find module '.../test'`；无参数的自动发现
  在 20/22/24 上都能跑。README 同步。

## 0.2.0 — 2026-12-13

真实一轮同步暴露的问题：`~/github` 主仓「本地 1 个指针提交 + 远端 4 个提交」直接
被 `ASK_MAIN_DIVERGED` 挡住，`--all-subs` 又因为一个多远端分叉的子仓整轮退出，
最后 66 个子仓的状态是我另起脚本并发 fetch 才看清的（多花了 12 分钟）。这一版把
那三类「本该机器定」的决策做成显式自动档。

- **feat**: `--skip-ask` —— `ASK_*` 降级成 `WARN_SKIP_*`，跳过该子仓/指针，其余照常
  处理；被跳过的对象进 `warnings` 与 `skipped=N`（`--json` 时写 stderr），不静默。
- **feat**: `--trunk-map '路径=引用'` —— 直接指定子仓主干，可重复，也可 `@文件`；
  引用不存在时记 `WARN_TRUNK_OVERRIDE_INVALID` 并回落自动判定。
- **feat**: `--main-rebase pointers` —— 主仓既领先又落后时自动 rebase，只自动解
  子模块指针冲突（后代优先），解不了就 `--abort` 并回 `ERR_MAIN_REBASE_CONFLICT`。
  `off` 档不 rebase 不追问；默认仍是 `ask`。
- **fix**: 主仓 rebase 后 git 可能只更新索引里的 gitlink、把子仓工作区留在旧提交，
  下一步会误报 `ASK_STALE_POINTER`。现在 rebase 成功后会 `submodule update --checkout`
  同步，并按「后代优先」复核指针（git 自己合并子模块指针时不保证选后代）。
- **test**: 新增端到端集成测试 `test/main-rebase.test.js`：真建 super-repo fixture，
  覆盖「一方是后代→自动解且工作区干净」「互相分叉→冲突码 + 回滚」「默认档仍停下问人」；
  `test/cli.test.js` 钉住三个新旗标与文档一致性（SKILL.md / codes.md 少写一个就红）。
- **docs**: `codes.md` 补三个自动档说明与新码；`SKILL.md` 补「什么时候才该开自动档」
  与硬规则；README 补用法。

## 0.1.1 — 2026-11-28

- **fix**: 打包后的脚本找不到 `codes.md` / `rules.toml`。0.1.0 里数据文件在
  `skills/repo-update/` 根，而脚本按自己的目录（`scripts/`）去找，于是
  `--explain` 只打印「(codes.md 缺失)」，`--self-test` 因规则表为空把「code 都在
  codes.md 里」这条检查 skip 掉，**看起来照样 PASS**。
  现在先看上一级、再回落到同级，包内布局与源仓 `script/repo-update/` 布局都能跑。
- **test**: 钉住自测里「规则都在 codes.md 里(N 条)」这一行并禁止 `skip rules.toml`，
  另加一条 `--explain` 不得输出「codes.md 缺失」的用例，防止同类回归再假 PASS。

## 0.1.0 — 2026-11-28

- 首个版本：`repo-update` 技能 + 主仓/子模块批量维护脚本、`rules.toml`、`codes.md`。
