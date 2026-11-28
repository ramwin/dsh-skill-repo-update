import { strict as assert } from 'node:assert'
import { spawnSync } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'

import { SKILL_DIR, apply, loadSkill, stripFrontmatter } from '../lib/index.js'

test('stripFrontmatter removes the YAML block only', () => {
  assert.equal(stripFrontmatter('---\nname: x\n---\n\n# body\n'), '\n# body\n')
  assert.equal(stripFrontmatter('# no frontmatter\n'), '# no frontmatter\n')
})

test('loadSkill resolves {{SKILL_DIR}} and keeps no placeholder', () => {
  const skill = loadSkill()
  assert.equal(skill.name, 'repo-update')
  assert.ok(skill.description.length > 0)
  assert.ok(!skill.content.includes('{{'), 'placeholder left unresolved')
  assert.ok(skill.content.includes(SKILL_DIR), 'absolute skill dir not injected')
  assert.ok(!skill.content.startsWith('---'), 'frontmatter leaked into the body')
  assert.deepEqual(skill.resourceBase, { kind: 'directory', path: SKILL_DIR })
})

test('the resolved script path in the body actually exists', () => {
  const script = join(SKILL_DIR, 'scripts', 'repo-update.py')
  assert.ok(existsSync(script), `${script} missing from the package`)
  assert.ok(loadSkill().content.includes(script))
})

test('apply registers exactly one skill with a usable contract', () => {
  const registered = []
  const warnings = []
  apply({ skills: { register: (skill) => registered.push(skill) }, logger: { warn: (m) => warnings.push(m) } })
  assert.equal(registered.length, 1)
  const [skill] = registered
  assert.equal(skill.name, 'repo-update')
  assert.ok(skill.description.includes('super-repo'))
  assert.ok(skill.content.length > 500)
  assert.equal(warnings.length, 0)
})

test('cordis.patch.yml declares this package name', () => {
  const patch = readFileSync(new URL('../cordis.patch.yml', import.meta.url), 'utf8')
  const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
  assert.ok(patch.includes(`name: '${pkg.name}'`) || patch.includes(`name: "${pkg.name}"`), 'patch row does not name the package')
  assert.ok(patch.includes('id: skill-repo-update'))
})

test('bundled tool passes its own self-test', (t) => {
  const script = join(SKILL_DIR, 'scripts', 'repo-update.py')
  const run = spawnSync('python3', [script, '--self-test'], { encoding: 'utf8' })
  if (run.error) {
    t.skip(`python3 unavailable: ${run.error.message}`)
    return
  }
  assert.equal(run.status, 0, run.stdout + run.stderr)
  assert.match(run.stdout, /self-test: PASS/)
})
