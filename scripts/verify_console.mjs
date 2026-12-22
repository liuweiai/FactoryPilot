import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { mkdir, writeFile } from 'node:fs/promises'
import path from 'node:path'

// Entry point: scripts/run-local.ps1 -CheckUI. The login, decisions and
// resulting Java order are restricted to a newly provisioned local demo.
const demo = path.resolve(process.argv[2] ?? '.')
if (!/^demo-[a-f0-9]{32}$/.test(path.basename(demo)) || path.dirname(demo) !== path.resolve('.test-tmp')
  || path.resolve(process.env.DATABASE_PATH ?? '.') !== path.join(demo, 'agent.db')
  || process.env.AGENT_MODE !== 'demo' || process.env.WORK_ORDER_BACKEND !== 'java'
  || !existsSync(path.join(demo, 'agent.db')) || !existsSync(path.join(demo, 'mes-core.mv.db'))) {
  throw new Error('Run the browser check via scripts/run-local.ps1 -CheckUI')
}
const output = path.join(demo, 'console')
await mkdir(output)
const chromium = [process.env.CHROME_PATH,
  ...[process.env.ProgramFiles, process.env['ProgramFiles(x86)'], process.env.LOCALAPPDATA].filter(Boolean)
    .flatMap(root => ['Google/Chrome/Application/chrome.exe', 'Microsoft/Edge/Application/msedge.exe']
      .map(file => path.join(root, file)))].find(file => file && existsSync(file))
if (!chromium) throw new Error('Install Chrome or Edge or set CHROME_PATH to the browser executable')
const browser = spawn(chromium, [
  '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
  '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
  '--user-data-dir=' + path.join(output, 'profile'),
  'about:blank',
], { windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'] })
let socket
const pause = (ms) => new Promise(resolve => setTimeout(resolve, ms))
try {
  const endpoint = await new Promise((resolve, reject) => {
    let stderr = ''
    const timeout = setTimeout(() => reject(new Error('Browser startup timed out')), 15000)
    browser.stderr.on('data', data => {
      stderr += data.toString()
      const match = stderr.match(/DevTools listening on (ws:\/\/[^\s]+)/)
      if (match) { clearTimeout(timeout); resolve(match[1]) }
    })
    browser.on('error', reject)
  })
  const browserAddress = new URL(endpoint)
  const targets = await (await fetch(`http://${browserAddress.host}/json/list`)).json()
  const target = targets.find(item => item.type === 'page')
  socket = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject })
  let nextId = 0
  const pending = new Map()
  socket.onmessage = event => {
    const result = JSON.parse(event.data)
    if (result.method === 'Network.responseReceived' && result.params.response.status >= 400) {
      const { status, url } = result.params.response
      const pathname = new URL(url).pathname
      if (pathname.startsWith('/api/') && pathname !== '/api/auth/me') console.warn('API response:', pathname, status)
    }
    const request = pending.get(result.id)
    if (!request) return
    pending.delete(result.id)
    clearTimeout(request.timeout)
    result.error ? request.reject(new Error(JSON.stringify(result.error))) : request.resolve(result.result)
  }
  const command = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++nextId
    const timeout = setTimeout(() => { pending.delete(id); reject(new Error(`${method} timed out`)) }, 15000)
    pending.set(id, { resolve, reject, timeout })
    socket.send(JSON.stringify({ id, method, params }))
  })
  const evaluate = async expression => {
    const result = await command('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails))
    return result.result.value
  }
  await command('Page.enable')
  await command('Network.enable')
  const width = async (pixels,height = 910) => {
    await command('Emulation.setDeviceMetricsOverride', {width:pixels,height,deviceScaleFactor:1,mobile:pixels<600})
    await pause(250)
  }
  const wait = async (expression, label) => {
    for (let i = 0; i < 105; i++) {
      if (await evaluate("Boolean("+expression+")")) return
      await pause(150)
    }
    throw new Error(label + " failed: " + await evaluate("document.body.innerText.slice(0,1250)"))
  }
  const click = async selector => {
    const where = 'document.querySelector('+JSON.stringify(selector)+')'
    await wait(where+' && !'+where+'.disabled',selector)
    await evaluate(where+'.click()')
  }
  const keypress = async (key, code, modifiers = 0) => {
    await command('Input.dispatchKeyEvent',{type:'keyDown', key, code, modifiers})
    await command('Input.dispatchKeyEvent',{type:'keyUp', key, code, modifiers})
  }
  const setFilter = async (selector, value) => {
    await evaluate("(()=>{const select=document.querySelector("+JSON.stringify(selector)+");select.value="+JSON.stringify(value)+";select.dispatchEvent(new Event('change',{bubbles:true}))})()")
  }
  const shot = async name => {
    await pause(450)
    const screenshot=await command('Page.captureScreenshot',{format:'png',captureBeyondViewport:false})
    await writeFile(path.join(output,name+'.png'),Buffer.from(screenshot.data,'base64'))
  }
  const fit = async () => {
    const overflow=await evaluate("document.documentElement.scrollWidth - innerWidth")
    if(overflow>1)throw new Error("page overflow "+overflow+" at width "+await evaluate("innerWidth"))
  }
  await width(1440)
  await command('Page.navigate', {url: 'http://localhost:5173/?view=console'})
  await wait("document.querySelector('#login-name')", 'login form')
  await shot('login')
  await width(360)
  await fit()
  await shot('login-mobile')
  await click('.login-roles button:nth-child(2)')
  await wait("document.querySelector('#login-name').value==='operator' && document.querySelector('.access-hint').innerText.includes('不能审批')", 'operator limitations')
  await click('.login-roles button:first-child')
  await width(1440)
  await click('.ant-modal-wrap:not([style*="display: none"]) .ant-modal-footer .ant-btn-primary')
  await wait("document.querySelector('.identity')?.innerText.includes('supervisor') || document.querySelector('.identity')?.innerText.includes('主管')", 'authenticated login')
  await wait("Array.from(document.querySelectorAll('.ant-modal-wrap')).every(node => !node.offsetWidth)", 'login closed')
  await wait("document.querySelectorAll('.recent-run-item').length===0", 'new demo database')
  const create = '.query-box .start-diagnosis'
  const compose = async () => {
    await click('.app-header .new-diagnosis')
    await wait("document.querySelector('#diagnosis-input') && !document.querySelector('.incident-card')", 'new diagnosis')
  }
  await wait("document.querySelector('.query-quick') && document.querySelector('.start-diagnosis')", 'composer ready')
  for (const size of [320,360,390,640,768,960,1024,1181,1440]) {
    await width(size)
    await fit()
    if(size===390 || size===1440) await shot('start-'+size)
  }
  await width(390)
  await click('.mobile-menu')
  await wait("document.querySelector('.nav-drawer .workspace-nav') && document.querySelector('.nav-drawer .ant-drawer-close')", 'navigation drawer')
  await shot('menu-mobile')
  await click('.nav-drawer .sidebar-nav-item:nth-child(2)')
  await wait("document.querySelector('.task-view') && !document.querySelector('.ant-drawer-open')", 'drawer task route')
  await fit()
  await width(1440)
  await compose()
  await click('.query-quick button:first-child')
  await wait("document.querySelector('.start-diagnosis').textContent.includes('只读')", 'query preset changes mode')
  await click('.query-quick button:nth-child(3)')
  await keypress('Enter','Enter',2)
  await wait("document.querySelector('.approval-alert button') && document.querySelector('.cause-card .citation-actions button')", 'approval state')
  await wait("document.querySelector('.chart-card [role=img] svg path')", 'chart loading')
  await wait("document.querySelector('.recent-run-item.active')?.innerText.includes('等待审批')", "matching status")
  await wait("document.querySelector('.approval-alert button').getBoundingClientRect().bottom < 700 && document.querySelector('.cause-card').getBoundingClientRect().top < 650 && !document.querySelector('#diagnosis-input')", 'first-screen decision')
  await wait("document.querySelector('.chart-card [role=img] svg').getBoundingClientRect().bottom <= innerHeight", 'entire trend visible at 1440')
  await shot('pending')
  await width(1366,768)
  await fit()
  await shot('pending-1366')
  await width(1440)
  await click('.cause-card .more-citations')
  await wait("document.querySelectorAll('.cause-card .citation-actions button:not(.more-citations)').length > 4", 'more citations')
  await click('.cause-card .citation-actions button:nth-child(5)')
  await wait("document.querySelector('.cause-card .citation-excerpt')", 'extra source')
  await click('.cause-card .more-citations')
  await wait("!document.querySelector('.cause-card .citation-excerpt')", 'collapsed source cleared')
  for(const size of [320,360,640,768,960,961,1024,1080,1180,1280]){
    await width(size)
    await fit()
    await wait("document.querySelector('.chart-card [role=img] svg').getBoundingClientRect().right <= innerWidth", 'chart fits')
  }
  await width(390)
  await fit()
  await shot('pending-mobile')
  await click('.incident-meta a')
  await wait("document.activeElement?.id==='run-evidence' && document.activeElement.getBoundingClientRect().top >= 58", 'mobile evidence anchor')
  await shot('evidence-mobile')
  await evaluate('scrollTo(0,0)')
  await width(1440)
  await click('.evidence-filter button[data-source="alarm"]')
  await wait("document.querySelectorAll('.evidence-card').length > 0 && Array.from(document.querySelectorAll('.evidence-card')).every(n=>n.dataset.source==='alarm')", 'filter evidence')
  await click('.evidence-filter button[data-source="all"]')
  await click('.timeline-toggle')
  await wait("document.querySelector('.workflow-log')", 'full timeline')
  await click('.timeline-toggle')
  await evaluate('scrollTo(0,0)')
  const pendingUrl = await evaluate("location.href")
  if (!/[?&]run=[a-f0-9]{32}/.test(pendingUrl)) throw new Error('Missing run URL')
  await click('.audit-run')
  await wait("document.querySelector('.audit-scope') && document.querySelector('.audit-table .run-link')", 'scoped audit')
  const selectedId = new URL(pendingUrl).searchParams.get('run')
  const scopeLabel = 'RUN ' + selectedId.slice(0,8).toUpperCase()
  await wait("Array.from(document.querySelectorAll('.audit-table .run-link')).every(el=>el.innerText==="+JSON.stringify(scopeLabel)+")", 'scoped audit entries')
  await command('Page.reload')
  await pause(550)
  await wait("document.querySelector('.audit-scope')?.innerText.includes("+JSON.stringify(scopeLabel)+") && document.querySelector('.audit-table .run-link')", 'audit scope survives reload')
  await command('Network.setBlockedURLs', {urls: ['*/api/runs/' + selectedId]})
  await click('.audit-scope button')
  await wait("document.querySelector('.load-error') && !document.querySelector('.incident-card')", 'failed load never shows wrong details')
  await command('Network.setBlockedURLs',{urls:[]})
  await click('.load-error button')
  await wait("document.querySelector('.approval-alert button')", 'scoped audit returns to diagnosis')
  await command('Page.reload')
  await pause(650)
  await wait("document.querySelector('.approval-alert button') && document.querySelector('.chart-card [role=img] svg path')", 'reload restores pending diagnosis')
  if (pendingUrl !== await evaluate("location.href")) throw new Error('Reload changed run identity')
  await compose()
  await wait("!new URL(location.href).searchParams.has('run')", 'new diagnosis clears selected run URL')
  await click('.composer-heading button')
  await wait("location.href==="+JSON.stringify(pendingUrl), 'cancel restores selected run')
  await click('.cause-card .citation-actions button')
  await wait("document.querySelector('.cause-card .citation-excerpt')", 'citation')
  await evaluate("document.querySelector('.cause-card').scrollIntoView({block:'center'})")
  await shot('citation')
  await evaluate("scrollTo(0,0)")
  await click('.approval-alert button')
  await wait("document.querySelectorAll('.action-parameters dd').length === 6", 'all six reviewed fields')
  await shot('approval')
  await keypress('k','KeyK',2)
  await wait("document.querySelector('.incident-card') && !document.querySelector('.task-view')", 'modal protects keyboard focus')
  await width(390)
  await fit()
  await wait("document.querySelector('.review-modal .ant-modal-footer').getBoundingClientRect().bottom <= innerHeight", 'mobile decisions visible')
  await shot('mobile-approval')
  await command('Emulation.setDeviceMetricsOverride',{width:320,height:568,deviceScaleFactor:1,mobile:true})
  await pause(300)
  await fit()
  await wait("Array.from(document.querySelectorAll('.review-modal .ant-modal-footer button')).every(b=>b.getBoundingClientRect().bottom<=innerHeight && b.getBoundingClientRect().right<=innerWidth)", 'small viewport decisions visible')
  await width(1440)
  await click('.ant-modal-wrap:not([style*="display: none"]) .ant-modal-footer .ant-btn-primary')
  await wait("document.querySelector('.outcome-alert')?.textContent.includes('等待维修验收')", 'write verification')
  await shot('complete')
  const summary = await evaluate("document.querySelector('.outcome-alert').innerText")
  await click('.open-linked-order')
  await wait("document.querySelector('.ant-table-tbody')?.innerText.includes('光学组件')", 'Java order list')
  await wait("document.querySelector('.workorder-description .ant-btn-link')", 'linked order')
  const order = await evaluate("document.querySelector('.workorder-id').innerText")
  if (!order || !summary.includes(order)) throw new Error('Java order differs from the Agent receipt')
  await wait("!document.querySelector('.ant-message-notice')", 'no toast over work order')
  await shot('work-order')
  await click('.workorder-description .ant-btn-link')
  await wait("document.querySelector('.outcome-alert')?.innerText.includes('等待维修验收')", 'return to diagnosis')
  if (await evaluate("!!document.querySelector('.demo-inspections')")) throw new Error("QA enabled before acceptance")
  // A second, isolated session acts as the technician while the browser stays signed in as supervisor.
  const local = 'http://127.0.0.1:5173'
  const login = await fetch(local+'/api/auth/login', { method: 'POST', redirect: 'error',
    headers: {'Content-Type':'application/json'}, body: JSON.stringify({username:'operator',password:'operator123'}) })
  const session = login.headers.get('set-cookie')?.split(';')[0]
  if (!login.ok || !session) throw new Error('Operator login failed')
  for (const [version,action] of ['CLAIM','START','SUBMIT'].entries()) {
    const response = await fetch(local+'/api/work-orders/'+encodeURIComponent(order)+'/transitions', {
      method:'POST', redirect:'error', headers:{'Content-Type':'application/json',Cookie:session,'Idempotency-Key':'ui-'+action},
      body:JSON.stringify({version,action,comment:'演示工单，已按操作规程检查光学组件。'}),
    })
    if (!response.ok || (await response.json()).version !== version+1) throw new Error(action+' failed: '+response.status)
  }
  await click('.open-linked-order')
  await wait("document.querySelector('.workorder-actions .ant-btn-primary')?.innerText.includes('验收通过')", 'awaiting supervisor')
  await click('.workorder-actions .ant-btn-primary')
  await wait("document.querySelector('.workorder-modal textarea')", 'verification form')
  await evaluate("(()=>{const t=document.querySelector('.workorder-modal textarea');Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(t,'模拟验收，维修记录与设备编号一致。'); t.dispatchEvent(new Event('input',{bubbles:true}))})()")
  await click('.workorder-modal .ant-modal-footer .ant-btn-primary')
  await wait("document.querySelector('.workorder-detail-heading')?.innerText.includes('已关闭')", 'verified Java order')
  await click('.workorder-description .ant-btn-link')
  await wait("document.querySelector('.open-linked-order')", 'back from verified order')
  // The work order can close before the diagnosis receives the asynchronous Java event.
  await wait("document.querySelector('.demo-inspections')", 'automatic verification refresh and isolated QA controls')
  for (const [i, [reading, streak]] of [['pass',1],['defect',0],['low',0],['pass',1],['pass',2],['pass',3]].entries()) {
    await click('.demo-inspections button[data-reading="'+reading+'"]')
    await wait("document.querySelector('.quality-observation')?.dataset.sequence === '"+(i+1)+"'", 'QA batch '+(i+1))
    if (await evaluate("document.querySelector('.quality-observation').dataset.streak") !== String(streak)) throw new Error('Wrong QA streak at batch '+(i+1))
    if (reading==='defect') await wait("document.querySelector('.batch-history')?.innerText.includes('关键缺陷') && document.querySelector('.outcome-alert')?.innerText.includes('清零')", 'high yield with critical defect')
  }
  await command('Page.reload')
  await wait("document.querySelector('.outcome-alert')?.innerText.includes('未自动放行') && document.querySelector('.batch-history')?.innerText.includes('SIM-006') && document.querySelector('.batch-history')?.innerText.includes('supervisor')", 'six delivered batches survive reload')
  await evaluate("document.querySelector('.incident-card').scrollIntoView({block:'start'});window.scrollBy(0,-76)")
  await pause(800)
  await shot('quality')
  await wait("document.querySelector('.yield-legend')?.innerText.includes('验收后质检 6') && document.querySelector('.threshold-key')?.innerText.includes('97%') && document.querySelector('.chart-card [role=img] svg path')", 'separate post-repair series')
  await evaluate("document.querySelector('.chart-card').scrollIntoView({block:'center'})")
  await shot('recovery-chart')
  for (const size of [1181,960,640,390,360]) {
    await width(size)
    await fit()
    if (size===390) {
      await evaluate("document.querySelector('.outcome-alert').scrollIntoView({block:'start'});window.scrollBy(0,-68)")
      await shot('quality-mobile')
    }
  }
  await width(1440)
  await evaluate("scrollTo(0,0)")
  await compose()
  await click('.query-quick button:first-child')
  await click(create)
  await wait("document.querySelector('.outcome-alert')?.textContent.includes('只读') && document.querySelector('.incident-card h3')?.innerText.includes('维修记录')", 'readonly')
  await wait("document.querySelector('.outcome-alert')?.textContent.includes('（UTC）维修记录共')", 'calendar query total')
  await shot('lookup')
  await compose()
  await evaluate("(()=>{const t=document.querySelector('#diagnosis-input');Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(t,'LINE-03激光打码良率下降到91%，请分析原因并处置。'); t.dispatchEvent(new Event('input',{bubbles:true}))})()")
  await click(create)
  await wait("document.querySelector('.outcome-alert')?.textContent.includes('不一致')",'scope')
  await shot('mismatch')
  await click('.incident-card .read-trace button')
  await wait("document.querySelector('.diagnosis-controls select').value==='LINE-03'",'corrected scope')
  await click(create)
  await wait("document.querySelector('.incident-card .ant-btn-link')?.textContent.includes('上一次') && !document.querySelector('.approval-alert') && !!document.querySelector('.outcome-alert')",'followup')
  for (const size of [1440,1280,1181,1024,961,960,768,640,390,360]) {
    await width(size)
    await fit()
    if(size===390 || size===1181) await shot('size-'+size)
  }
  await width(1440)
  await compose()
  await click('.query-quick button:nth-child(3)')
  await click(create)
  await click('.approval-alert button')
  await click('.ant-modal-wrap:not([style*="display: none"]) .ant-modal-footer button:first-child')
  await wait("document.querySelector('.report-card')?.innerText.includes('人工拒绝')",'rejection')
  await compose()
  await evaluate("(()=>{const t=document.querySelector('#diagnosis-input');Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(t,'2号线和3号线两台激光设备同时发生良率下降'); t.dispatchEvent(new Event('input',{bubbles:true}))})()")
  await click(create)
  await wait("document.querySelectorAll('.split-actions button').length===2", 'two target scopes')
  await shot('split')
  await click('.split-actions button')
  await wait("document.querySelector('.diagnosis-controls select').disabled && document.querySelector('.diagnosis-controls label:nth-child(2) select').value==='read_only'", 'locked child')
  await click(create)
  await wait("document.querySelector('.outcome-alert')?.textContent.includes('只读') && document.querySelector('.incident-card .ant-btn-link')?.textContent.includes('上一次')", 'child diagnosis')
  await click('.app-header .search-runs')
  await wait("document.activeElement?.id==='task-search'", 'keyboard-ready task search')
  await evaluate("(()=>{const t=document.querySelector('#task-search');Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(t,'维修记录');t.dispatchEvent(new Event('input',{bubbles:true}))})()")
  await wait("document.querySelectorAll('.task-view .ant-table-tbody .table-primary').length===1", 'filter tasks')
  await shot('tasks')
  await setFilter('.task-view select','rejected')
  await wait("document.querySelector('.task-view .table-filters [role=status]').innerText.includes('共 0 条')", 'combined filters')
  await click('.task-view .table-filters button')
  await width(390)
  await wait("document.querySelectorAll('.task-view .record-link').length >= 6", 'compact tasks')
  await fit()
  await shot('tasks-mobile')
  await click('.task-view .record-link')
  await wait("document.querySelector('.incident-header')", 'open compact task')
  await click('.mobile-menu')
  await wait("document.querySelector('.nav-drawer .workspace-nav')", 'open mobile navigation')
  await click('.nav-drawer .sidebar-nav-item:nth-child(3)')
  await wait("document.querySelector('.workorder-view .record-link') && !document.querySelector('.ant-drawer-open')", 'compact orders')
  await fit()
  await shot('orders-mobile')
  await click('.workorder-view .record-link')
  await wait("document.querySelector('.workorder-description')", 'compact order detail')
  await fit()
  await click('.workorder-drawer .ant-drawer-close')
  await wait("!document.querySelector('.ant-drawer-open')", 'order closed')
  await width(1440)
  await keypress('k','KeyK',2)
  await wait("document.activeElement?.id==='task-search'", 'Ctrl+K focuses search')
  await click('.app-sidebar .sidebar-nav-item:nth-child(5)')
  await wait("document.querySelector('.audit-table .table-primary, .audit-table .ant-table-tbody .ant-tag')", 'audit columns')
  await wait("!document.querySelector('.audit-scope')", 'all audit entries')
  await shot('audit')
  await setFilter('.audit-view select','rejected')
  await wait("document.querySelector('.audit-table .ant-tag-gold')?.innerText==='人工拒绝'", 'manual rejection distinct')
  await width(390)
  await wait("document.querySelector('.audit-record')", 'compact audit')
  await click('.audit-record summary')
  await wait("document.querySelector('.audit-record details[open]')?.innerText.includes('rejected')", 'raw audit details')
  await fit()
  await shot('audit-mobile')
  await width(1440)
  await click('.app-sidebar .sidebar-nav-item:nth-child(4)')
  await wait("document.querySelector('.quality-gates')", 'evaluation loaded')
  await wait("document.querySelector('.decision-groups')?.innerText.includes('20 / 20') && document.body.innerText.includes('200 / 200')", 'expanded checks')
  await wait("document.querySelector('.decision-summary .ant-typography-secondary') && Array.from(document.querySelectorAll('.decision-summary .ant-typography-secondary')).every(n=>getComputedStyle(n).color.match(/[0-9]+/g).slice(0,3).every(c=>Number(c)>130))", 'secondary text is visible on dark background')
  await shot('evaluation')
  await click('.decision-cases summary')
  await wait("document.querySelectorAll('.case-row').length===14", 'critic details')
  await wait("document.querySelector('.case-row')?.textContent.includes('原规则')", 'legacy score')
  await click('.case-filters input')
  await wait("document.querySelector('.decision-cases')?.textContent.includes('没有样本')", 'no failures')
  await click('.case-filters input')
  await evaluate("(()=>{let t=document.querySelector('.case-filters select'); t.value='workflow'; t.dispatchEvent(new Event('change',{bubbles:true}))})()")
  await wait("document.querySelectorAll('.case-row').length===20", 'workflow samples')
  await evaluate("document.querySelector('.decision-cases').scrollIntoView({block:'start'})")
  for (const size of [1600,1440,1280,1181,1024,961,960,768,640,390,360]) {
    await width(size)
    await fit()
    if (size===1440 || size===390) await shot('cases-'+size)
  }
  if(await evaluate("/NaN%|undefined ms/.test(document.body.innerText)"))throw new Error('invalid metrics')
  console.log('PASS mobile navigation, keyboard shortcuts, citations, filters, scoped audit, compact records and modal bounds')
  console.log('PASS login, approval and rejection, Java work order, supervisor verification, six inspections, evidence, lookup, split, follow-up, evaluation and layout')
  console.log('UI screenshots:', output)
  await command('Browser.close')
} catch (error) {
  console.error(error)
  process.exitCode=1
} finally {
  socket?.close()
  browser.kill()
}
