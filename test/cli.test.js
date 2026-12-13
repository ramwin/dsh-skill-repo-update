import { strict as assert } from 'node:assert'
import { spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'

import { SKILL_DIR } from '../lib/index.js'

const SCRIPT = join(SKILL_DIR, 'scripts', 'repo-update.py')
const NEW_FLAGS = ['--skip-ask', '--trunk-map', '--main-rebase']

function py(...args) {
  return spawnSync('python3', [SCRIPT, ...args], { encoding: 'utf8' })
}

test('新旗标出现在 --help 里（且 python3 可用时）', (t) => {
  const run = py('--help')
  if (run.error) {
    t.skip(`python3 unavailable: ${run.error.message}`)
    return
  }
  assert.equal(run.status, 0, run.stderr)
  for (const flag of NEW_FLAGS) assert.ok(run.stdout.includes(flag), `--help 缺 ${flag}`)
})

test('--trunk-map 写错时的信封式退出：缺 `=` 直接 exit 2', (t) => {
  const run = py('--trunk-map', '没有等号', '--dry-run', '--repo', SKILL_DIR)
  if (run.error) {
    t.skip(`python3 unavailable: ${run.error.message}`)
    return
  }
  assert.equal(run.status, 2, run.stdout + run.stderr)
  assert.match(run.stderr, /--trunk-map 解析失败/)
})

test('--main-rebase 只接受三个档位', (t) => {
  const run = py('--main-rebase', 'auto', '--dry-run', '--repo', SKILL_DIR)
  if (run.error) {
    t.skip(`python3 unavailable: ${run.error.message}`)
    return
  }
  assert.equal(run.status, 2, 'argparse 拒绝非法枚举应退出 2')
  assert.match(run.stderr, /invalid choice/)
})

test('SKILL.md 与 codes.md 都记录三个自动档（文档不能只改一半）', () => {
  for (const file of ['SKILL.md', 'codes.md']) {
    const text = readFileSync(join(SKILL_DIR, file), 'utf8')
    for (const flag of NEW_FLAGS) assert.ok(text.includes(flag), `${file} 缺 ${flag}`)
  }
  const codes = readFileSync(join(SKILL_DIR, 'codes.md'), 'utf8')
  for (const code of ['ERR_MAIN_REBASE_CONFLICT', 'WARN_SKIP_MULTI_TRUNK', 'WARN_TRUNK_OVERRIDE']) {
    assert.ok(codes.includes(code), `codes.md 缺 ${code}`)
  }
})
