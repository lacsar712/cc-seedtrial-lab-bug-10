export const stubsView = `
<section class="view" v-if="tab===8">
  <header class="view-head"><h2>空桩桥</h2><p class="muted">分子标记实验室 · 田间气象站（501）</p></header>
  <details class="help-block">
    <summary>空桩桥与作废累计的边界</summary>
    <p>本页两个空桩返回「未实现」时禁止当通过，也不参与证书/季累计口径；作废证剔除链路只在证书态、报表季账与争用锁之间收口，与空桩桥无关。</p>
  </details>
  <div class="grid-2">
    <div class="panel">
      <h3>分子标记实验室</h3>
      <p class="muted">{{ molabInfo.hint || '加载中…' }}</p>
      <button class="btn" v-if="canDispatch" @click="pingMolab">试跑面板</button>
      <p class="hint" v-if="stubMsg">{{ stubMsg }}</p>
    </div>
    <div class="panel">
      <h3>田间气象站</h3>
      <p class="muted">{{ weatherInfo.hint || '加载中…' }}</p>
      <button class="btn" @click="pingWeather">拉取日值</button>
    </div>
  </div>
</section>`;
