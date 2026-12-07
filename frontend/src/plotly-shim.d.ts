// plotly.js-dist-min 不自带类型声明，这里复用 @types/plotly.js 的类型
declare module 'plotly.js-dist-min' {
  import * as PlotlyNS from 'plotly.js'
  export default PlotlyNS
}
