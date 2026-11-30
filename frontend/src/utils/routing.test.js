import test from 'node:test'
import assert from 'node:assert/strict'

import { makeRouting } from './routing.js'

test('web build under /gstr2tally/ prefixes history paths and strips them on read', () => {
  const r = makeRouting('/gstr2tally/')
  assert.equal(r.appPath('/login'), '/gstr2tally/login')
  assert.equal(r.appPath('/gst-tally/step-2'), '/gstr2tally/gst-tally/step-2')
  assert.equal(r.stripBase('/gstr2tally/gst-tally'), '/gst-tally')
  assert.equal(r.stripBase('/gstr2tally/'), '/')
  assert.equal(r.stripBase('/gstr2tally'), '/')
})

test('never rewrites other projects paths', () => {
  const r = makeRouting('/gstr2tally/')
  assert.equal(r.stripBase('/nexus/admin'), '/nexus/admin')
  assert.equal(r.stripBase('/gstr2tally-other/x'), '/gstr2tally-other/x')
})

test('root and desktop (./) builds are unchanged', () => {
  for (const base of ['/', './', undefined]) {
    const r = makeRouting(base)
    assert.equal(r.appPath('/login'), '/login')
    assert.equal(r.stripBase('/gst-tally'), '/gst-tally')
  }
})
