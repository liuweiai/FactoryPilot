import ReactEChartsCore from 'echarts-for-react/lib/core'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'

echarts.use([LineChart, GridComponent, MarkLineComponent, TooltipComponent, SVGRenderer])

const renderer = { renderer: 'svg' as const }

export default function YieldChart({ option, description }: { option: object; description: string }) {
  return <div role="img" aria-label={description}>
    <ReactEChartsCore echarts={echarts} opts={renderer} option={option} style={{ height: 'var(--chart-height)' }} notMerge />
  </div>
}
