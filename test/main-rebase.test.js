import { strict as assert } from 'node:assert'
import { spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'

import { ENV, buildFixture, git } from './fixtures.js'
import { SKILL_DIR } from '../lib/index.js'

const SCRIPT = join(SKILL_DIR, 'scripts', 'repo-update.py')

function runScript(cwd, ...args) {
  return spawnSync('python3', [SCRIPT, '--repo', cwd, ...args], { encoding: 'utf8', env: ENV })
}

function skipWithoutPython(t) {
  const probe = spawnSync('python3', ['--version'], { encoding: 'utf8' })
  if (probe.error) {
    t.skip(`python3 unavailable: ${probe.error.message}`)
    return true
  }
  return false
}

test('--main-rebase pointers：指针分叉但一方是后代时自动解，工作区同步干净', (t) => {
  if (skipWithoutPython(t)) return
  const { main, shas } = buildFixture('descendant')

  const run = runScript(main, '--apply', '--no-push', '--main-rebase', 'pointers')
  assert.equal(run.status, 0, run.stdout + run.stderr)
  assert.match(run.stdout, /ok steps=6/, run.stdout)

  // 主仓:1 个本地提交叠到远端之上
  assert.equal(git(main, 'rev-list', '--count', 'origin/master..HEAD'), '1')
  // 冲突按后代优先:sub1 取上游 c3,sub2 取本地 c3
  assert.equal(git(main, 'rev-parse', ':sub1'), shas.sub1c3)
  assert.equal(git(main, 'rev-parse', ':sub2'), shas.sub2c3)
  // 子仓检出必须与索引指针一致(否则下一步会误报旧指针)
  assert.equal(git(join(main, 'sub1'), 'rev-parse', 'HEAD'), shas.sub1c3)
  assert.equal(git(join(main, 'sub2'), 'rev-parse', 'HEAD'), shas.sub2c3)
  assert.equal(git(main, 'status', '--porcelain'), '')
})

test('--main-rebase pointers：两边指针互相分叉 → ERR_MAIN_REBASE_CONFLICT 并回滚', (t) => {
  if (skipWithoutPython(t)) return
  const { main } = buildFixture('diverged')
  const before = git(main, 'rev-parse', 'HEAD')

  const run = runScript(main, '--apply', '--no-push', '--main-rebase', 'pointers')
  assert.equal(run.status, 2, run.stdout + run.stderr)
  assert.match(run.stderr, /ERR_MAIN_REBASE_CONFLICT/)

  assert.equal(git(main, 'rev-parse', 'HEAD'), before, '失败后 HEAD 必须回到调用前')
  assert.equal(existsSync(join(main, '.git', 'rebase-merge')), false, 'rebase 必须已 abort')
  assert.equal(git(main, 'status', '--porcelain'), '')
})

test('默认档仍然是「停下问人」：不加旗标时主仓分叉 exit 2', (t) => {
  if (skipWithoutPython(t)) return
  const { main } = buildFixture('descendant')

  const run = runScript(main, '--apply', '--no-push')
  assert.equal(run.status, 2, run.stdout + run.stderr)
  assert.match(run.stderr, /ASK_MAIN_DIVERGED/)
  assert.equal(git(main, 'rev-list', '--count', 'origin/master..HEAD'), '1', '默认档不得改历史')
})
