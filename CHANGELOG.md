# Changelog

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
