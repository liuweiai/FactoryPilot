import type { ReactNode } from 'react'
import { Empty, Input, Pagination, Spin } from 'antd'
import { SearchOutlined } from '@ant-design/icons'

type FilterProps = {
  label: string
  id: string
  placeholder: string
  selectLabel: string
  search: string
  filter: string
  options: Record<string, string>
  count: number
  onChange: (search: string, filter: string) => void
}

export function RecordFilters({ label, id, placeholder, selectLabel, search, filter, options, count, onChange }: FilterProps) {
  return <div className="table-filters">
    <Input id={id} prefix={<SearchOutlined />} value={search} aria-label={label} allowClear
      placeholder={placeholder} onChange={event => onChange(event.target.value, filter)} />
    <select aria-label={selectLabel} value={filter} onChange={event => onChange(search, event.target.value)}>
      {Object.entries(options).map(([value, title]) => <option key={value} value={value}>{title}</option>)}
    </select>
    <span role="status">共 {count} 条</span>
    {(search || filter !== 'all') && <button type="button" onClick={() => onChange('', 'all')}>清除筛选</button>}
  </div>
}

type CompactProps = {
  label: string
  count: number
  page: number
  size: number
  empty: string
  children: ReactNode
  onPage: (page: number) => void
  loading?: boolean
}

export function CompactRecords({ label, count, page, size, empty, children, onPage, loading }: CompactProps) {
  return <Spin spinning={!!loading}>
    {count ? <ul className="compact-records" aria-label={label}>{children}</ul>
      : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={empty} />}
    {count > size && <Pagination simple className="compact-pagination" current={page} pageSize={size}
      total={count} onChange={next => {
        onPage(next)
        document.querySelector('.page-view .data-card')?.scrollIntoView({block: 'start'})
      }} />}
  </Spin>
}
