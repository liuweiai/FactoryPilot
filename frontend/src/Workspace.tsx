import { useEffect, useState } from 'react'
import { Drawer } from 'antd'
import {
  AuditOutlined, ClockCircleOutlined, DashboardOutlined, LogoutOutlined,
  MenuOutlined, PlusOutlined, RightOutlined, SafetyCertificateOutlined,
  SearchOutlined, ThunderboltFilled, ToolOutlined, UserOutlined,
} from '@ant-design/icons'
import type { AuthUser, RunSummary, RunStatus } from './types'

const pages = {
  console: { title: '异常诊断', group: '生产运营', icon: DashboardOutlined },
  tasks: { title: '异常任务', group: '生产运营', icon: ClockCircleOutlined },
  'work-orders': { title: '维修工单', group: '生产运营', icon: ToolOutlined },
  evaluation: { title: '评测中心', group: 'Agent 工程', icon: AuditOutlined },
  audit: { title: '审计日志', group: '安全治理', icon: SafetyCertificateOutlined },
}
export type WorkspaceView = keyof typeof pages

export function initialPage(): WorkspaceView {
  const value = new URLSearchParams(window.location.search).get('view')
  return value && Object.prototype.hasOwnProperty.call(pages, value) ? value as WorkspaceView : 'console'
}

export const STATUS: Record<RunStatus, { text: string; color: string }> = {
  queued: { text: '排队中', color: 'default' },
  running: { text: '分析中', color: 'processing' },
  awaiting_approval: { text: '等待审批', color: 'warning' },
  executing: { text: '执行中', color: 'processing' },
  completed: { text: '已完成', color: 'success' },
  rejected: { text: '已拒绝', color: 'default' },
  failed: { text: '执行失败', color: 'error' },
  needs_evidence: { text: '需要补充证据', color: 'warning' },
}

export function Brand() {
  return <div className="brand">
    <span className="brand-mark"><ThunderboltFilled /></span>
    <strong>FactoryPilot</strong>
  </div>
}

type NavigationProps = {
  active: WorkspaceView
  history: RunSummary[]
  selectedId?: string
  user: AuthUser | null
  onOpen: (id: string) => void
  onNavigate: (page: WorkspaceView) => void
  onNew: () => void
  onLogout: () => void
  onSearch: () => void
  busy: boolean
  historyError: boolean
}

export function WorkspaceNavigation({ active, history, selectedId, onOpen, onNavigate, onNew, user,
  onLogout, onSearch, busy, historyError }: NavigationProps) {
  const [menu, setMenu] = useState(false)
  const profile = user?.roles.includes('ADMIN') ? '管理员' : user?.roles.includes('SUPERVISOR') ? '主管' : '操作员'
  const nav = (page: WorkspaceView) => { setMenu(false); onNavigate(page) }
  const index = pages[active]
  const recent = history.slice(0, 5)
  useEffect(() => {
    const handle = (ev: KeyboardEvent) => {
      if (ev.defaultPrevented || !(ev.ctrlKey || ev.metaKey) || ev.key.toLowerCase() !== 'k'
        || busy || document.querySelector('.ant-modal-wrap:not([style*="display: none"]),.ant-drawer-open')) return
      ev.preventDefault()
      onSearch()
    }
    window.addEventListener('keydown', handle)
    return () => window.removeEventListener('keydown', handle)
  }, [busy, onSearch])

  const contents = <>
    <Brand />
    <div className="navigation-body">
      <nav className="workspace-nav" aria-label="主要导航">
        {(Object.keys(pages) as WorkspaceView[]).map(key => {
          const { icon: Icon, title } = pages[key]
          return <button type="button" key={key} className={'sidebar-nav-item' + (active === key ? ' active' : '')}
            aria-current={active === key ? 'page' : undefined} onClick={() => nav(key)}>
            <Icon /><span>{title}</span>
            {key === 'tasks' && history.length > 0 && <small className="nav-count">{history.length}</small>}
          </button>
        })}
      </nav>
      <section className="side-recent">
        <div className="recent-runs-header">
          <strong>最近任务</strong>
          <button type="button" aria-label="所有任务" onClick={() => nav('tasks')}>全部 <RightOutlined /></button>
        </div>
        {recent.map(item => <button type="button" key={item.id} title={item.query}
          className={'recent-run-item' + (selectedId === item.id && active === 'console' ? ' active' : '')}
          aria-current={selectedId === item.id && active === 'console' ? 'true' : undefined}
          disabled={busy} onClick={() => { setMenu(false); onOpen(item.id) }}>
          <span className="recent-title">{item.query}</span>
          <span className="recent-metadata"><span>{item.line_id}</span>
            <span className={'recent-status ' + item.status}>{STATUS[item.status].text}</span></span>
        </button>)}
        {!recent.length && <p>{historyError ? '记录加载失败，可在异常任务页重试。' : '发起诊断后，可在这里继续处理。'}</p>}
      </section>
    </div>
    <div className="sidebar-bottom">
      {user ? <div className="identity">
        <span className="operator-avatar"><UserOutlined /></span>
        <div><strong>{user.display_name || user.username}</strong><small>{profile} · {user.username}</small></div>
        <button type="button" aria-label="退出登录" title="退出登录" disabled={busy}
          onClick={() => { setMenu(false); onLogout() }}><LogoutOutlined /></button>
      </div> : <span>本地演示工作台</span>}
    </div>
  </>

  return <>
    <aside className="app-sidebar">{contents}</aside>
    <Drawer className="nav-drawer" width="min(316px, 91vw)" title={null} placement="left"
      visible={menu} onClose={() => setMenu(false)} destroyOnClose>
      <div className="drawer-navigation">{contents}</div>
    </Drawer>
    <header className="app-header">
      <div className="header-context">
        <button type="button" className="mobile-menu" aria-label="打开导航" aria-expanded={menu} onClick={() => setMenu(true)}><MenuOutlined /></button>
        <span className="header-path">{index.group}<RightOutlined /></span>
        <strong>{index.title}</strong>
      </div>
      <div className="header-actions">
        <span className="simulation-tag" title="生产与质检数据均为合成数据"><i />模拟环境</span>
        <button type="button" className="search-runs" aria-label="搜索任务" aria-keyshortcuts="Control+k Meta+k"
          onClick={onSearch} title="搜索任务 (Ctrl + K)"><SearchOutlined /><span>搜索任务</span><kbd>Ctrl K</kbd></button>
        <button type="button" className="new-diagnosis" disabled={busy} onClick={onNew}><PlusOutlined />新建诊断</button>
      </div>
    </header>
  </>
}
