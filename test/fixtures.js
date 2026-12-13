import { strict as assert } from 'node:assert'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

/** 干净环境：不读用户全局配置（含 commit-msg 钩子），身份走环境变量。 */
export const ENV = {
  ...process.env,
  GIT_CONFIG_GLOBAL: '/dev/null',
  GIT_CONFIG_SYSTEM: '/dev/null',
  GIT_AUTHOR_NAME: 'fixture',
  GIT_AUTHOR_EMAIL: 'fixture@example.com',
  GIT_COMMITTER_NAME: 'fixture',
  GIT_COMMITTER_EMAIL: 'fixture@example.com',
}

export function git(cwd, ...args) {
  const run = spawnSync('git', args, { cwd, encoding: 'utf8', env: ENV })
  assert.equal(run.status, 0, `git ${args.join(' ')} @${cwd}\n${run.stdout}\n${run.stderr}`)
  return run.stdout.trim()
}

export function commit(cwd, file, text, message) {
  writeFileSync(join(cwd, file), text)
  git(cwd, 'add', '-A')
  git(cwd, 'commit', '-qm', message)
  return git(cwd, 'rev-parse', 'HEAD')
}

function fileUrl(p) {
  return `file://${p}`
}

/**
 * 建裸仓，并把它的 HEAD 钉到 refs/heads/master。
 *
 * fixture 里所有 push 都显式写 `HEAD:refs/heads/master`，但裸仓的 HEAD 由
 * `init.defaultBranch` 决定：Linux 上默认 master 所以一直没人发现，Apple Git
 * (2.50) 默认 main 时两头对不上，`git submodule add` 会报
 * `fatal: You are on a branch yet to be born`。别依赖宿主默认值，直接钉死。
 */
function initBare(root, name) {
  git(root, 'init', '-q', '--bare', name)
  const path = join(root, name)
  git(path, 'symbolic-ref', 'HEAD', 'refs/heads/master')
  return path
}

/**
 * 造 fixture：本地主仓 1 个提交（sub1→c2, sub2→c3），远端 1 个提交（sub1→c3, sub2→c2）。
 * @param {'descendant'|'diverged'} kind
 */
export function buildFixture(kind) {
  const root = mkdtempSync(join(tmpdir(), `ru-fx-${kind}-`))
  const shas = {}
  for (const sub of ['sub1', 'sub2']) {
    initBare(root, `${sub}.git`)
    const work = join(root, sub)
    git(root, 'init', '-q', work)
    shas[`${sub}c1`] = commit(work, 'f.txt', 'one\n', 'c1')
    shas[`${sub}c2`] = commit(work, 'f.txt', 'one\ntwo\n', 'c2')
    shas[`${sub}c3`] = commit(work, 'f.txt', 'one\ntwo\nthree\n', 'c3')
    git(work, 'remote', 'add', 'origin', fileUrl(join(root, `${sub}.git`)))
    git(work, 'push', '-q', 'origin', 'HEAD:refs/heads/master')
  }

  initBare(root, 'origin.git')
  const main = join(root, 'main')
  git(root, 'init', '-q', '-b', 'master', main)
  for (const sub of ['sub1', 'sub2']) {
    git(main, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', fileUrl(join(root, `${sub}.git`)), sub)
    git(join(main, sub), 'checkout', '-q', shas[`${sub}c1`])
  }
  git(main, 'add', '-A')
  git(main, 'commit', '-qm', 'init pointers')
  git(main, 'remote', 'add', 'origin', fileUrl(join(root, 'origin.git')))
  git(main, 'push', '-q', '-u', 'origin', 'HEAD:refs/heads/master')

  // 本地提交：sub1 → c2，sub2 → c3
  git(join(main, 'sub1'), 'checkout', '-q', shas.sub1c2)
  git(join(main, 'sub2'), 'checkout', '-q', shas.sub2c3)
  git(main, 'add', 'sub1', 'sub2')
  git(main, 'commit', '-qm', 'local: bump pointers')

  // 远端提交：sub1 → c3（后代）/ 或旁支，sub2 → c2（祖先）
  const other = join(root, 'other')
  git(root, 'clone', '-q', fileUrl(join(root, 'origin.git')), other)
  git(other, '-c', 'protocol.file.allow=always', 'submodule', 'update', '-q', '--init')
  if (kind === 'diverged') {
    const sub1 = join(other, 'sub1')
    git(sub1, 'fetch', '-q', 'origin')
    git(sub1, 'checkout', '-q', shas.sub1c1)
    shas.sub1side = commit(sub1, 'side.txt', 'side\n', 'side: parallel branch')
    git(sub1, 'push', '-q', 'origin', 'HEAD:refs/heads/side')
    git(sub1, 'checkout', '-q', shas.sub1side)
  } else {
    git(join(other, 'sub1'), 'fetch', '-q')
    git(join(other, 'sub1'), 'checkout', '-q', shas.sub1c3)
  }
  git(join(other, 'sub2'), 'fetch', '-q')
  git(join(other, 'sub2'), 'checkout', '-q', shas.sub2c2)
  git(other, 'add', 'sub1', 'sub2')
  git(other, 'commit', '-qm', 'remote: bump pointers')
  git(other, 'push', '-q', 'origin', 'HEAD:refs/heads/master')

  git(main, 'fetch', '-q')
  return { root, main, shas }
}

