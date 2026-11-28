/**
 * DSH skill bundle: register the `repo-update` skill into `ctx.skills`.
 *
 * The skill body and the tool it drives (`scripts/repo-update.py`,
 * `rules.toml`, `codes.md`) live in `skills/repo-update/` and ship inside the
 * npm package. Registration resolves `{{SKILL_DIR}}` to that absolute
 * directory, so the loaded skill points at a runnable script instead of a
 * relative path that only worked in one checkout.
 *
 * @module dsh-skill-repo-update
 */
import { existsSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

/** Cordis plugin name. */
export const name = 'skill-repo-update'

/** `ctx.skills` is the only host capability this plugin needs. */
export const inject = ['skills']

/** Absolute directory holding the skill body and its vendored tool. */
export const SKILL_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', 'skills', 'repo-update')

/** Skill id presented to the model and to human `/` commands. */
export const SKILL_NAME = 'repo-update'

/**
 * Single-line routing description. Kept here (not parsed from the markdown) so
 * a malformed skill file can never silently become an unlabelled catalog row.
 */
export const SKILL_DESCRIPTION =
  '批量维护「主仓 + 子模块」的 super-repo：fetch、子仓 ff/rebase 到主干、提交指针、推送、断点续跑。Use when the user asks to update every repo in a submodule super-repo, bump submodule pointers, or says "把所有 repo 更新到最新版本".'

/**
 * Strip a leading YAML frontmatter block, as the filesystem skill provider does.
 * @param {string} text - raw markdown file contents.
 * @returns {string} markdown body without the frontmatter fence.
 */
export function stripFrontmatter(text) {
  return text.replace(/^\uFEFF?---\r?\n[\s\S]*?\r?\n---\r?\n?/, '')
}

/**
 * Read the packaged skill body and resolve its resource placeholder.
 * @param {string} [dir] - skill directory override (tests).
 * @returns {{ name: string, description: string, content: string, resourceBase: { kind: 'directory', path: string } }}
 */
export function loadSkill(dir = SKILL_DIR) {
  const content = stripFrontmatter(readFileSync(join(dir, 'SKILL.md'), 'utf8')).replaceAll('{{SKILL_DIR}}', dir)
  return {
    name: SKILL_NAME,
    description: SKILL_DESCRIPTION,
    content,
    source: 'bundled',
    resourceBase: { kind: 'directory', path: dir },
  }
}

/**
 * Register the skill for the lifetime of this plugin fiber.
 * @param {import('@deepseek-ai/cordis').Context} ctx - host context carrying `skills`.
 */
export function apply(ctx) {
  const skill = loadSkill()
  const script = join(SKILL_DIR, 'scripts', 'repo-update.py')
  if (!existsSync(script)) {
    ctx.logger?.warn?.(`repo-update skill: ${script} is missing from the installed package; the skill will describe a tool that cannot run`)
  }
  ctx.skills.register(skill)
}
