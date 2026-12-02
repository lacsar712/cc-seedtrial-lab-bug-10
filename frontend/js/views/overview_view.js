export const overviewView = `
<section class="view" v-if="tab===0">
  <header class="view-head"><h2>审定总览</h2><p class="muted">试验季 · 小区 · DUS · 证书同源计数（作废证已剔出正式累计）</p></header>
  <div class="cards">
    <div class="card"><div class="k">试验季</div><div class="v">{{ overview.seasons }}</div></div>
    <div class="card"><div class="k">小区</div><div class="v">{{ overview.plots }}</div></div>
    <div class="card"><div class="k">性状行</div><div class="v">{{ overview.phenotype_rows }}</div></div>
    <div class="card"><div class="k">DUS已封</div><div class="v">{{ overview.dus_sealed }}</div></div>
    <div class="card"><div class="k">正式有效证（已剔作废）</div><div class="v">{{ overview.certs_formal }}</div></div>
    <div class="card"><div class="k">已作废证</div><div class="v" :style="{color: overview.certs_voided ? 'var(--accent2)' : ''}">{{ overview.certs_voided || 0 }}</div></div>
    <div class="card"><div class="k">草案证</div><div class="v">{{ overview.certs_draft }}</div></div>
    <div class="card" :class="(overview.paint_chip && overview.paint_chip.aligned) ? '' : 'card-warn'">
      <div class="k">{{ overview.paint_title || "口径灯" }}</div>
      <div class="v" :style="{fontSize:'1.05rem', color: (overview.paint_chip && overview.paint_chip.aligned) ? 'var(--accent)' : 'var(--danger)'}">{{ (overview.paint_chip && overview.paint_chip.chip) || "—" }}</div>
      <div class="muted" style="font-size:.72rem;margin-top:.15rem">
        灯口径 formal={{ overview.paint_chip && overview.paint_chip.formal }} / 作废={{ overview.paint_chip && overview.paint_chip.voided }}
      </div>
    </div>
  </div>
  <div class="panel">
    <h3>当前试验季看板 · 正式季账</h3>
    <div class="toolbar">
      <select v-model.number="selectedSeason"><option v-for="s in seasons" :key="s.id" :value="s.id">{{ s.code }} · {{ s.crop }}</option></select>
      <button class="btn" @click="loadSeasonBoard">刷新</button>
    </div>
    <p class="muted" v-if="seasonBoard">
      入试 {{ seasonBoard.entries }} · 小区 {{ seasonBoard.plots }} · DUS {{ formatMap(seasonBoard.dus_by_status) }} · 证书 {{ formatMap(seasonBoard.certs_by_kind) }}
    </p>
    <div class="cards" v-if="seasonBoard && seasonBoard.cert_cumulative">
      <div class="card"><div class="k">季账·正式有效</div><div class="v">{{ seasonBoard.cert_cumulative.formal_total }}</div></div>
      <div class="card"><div class="k">季账·已作废</div><div class="v">{{ seasonBoard.cert_cumulative.voided_total }}</div></div>
      <div class="card"><div class="k">季账·草案</div><div class="v">{{ seasonBoard.cert_cumulative.draft_total }}</div></div>
      <div class="card"><div class="k">账次修订 / 同窗对齐</div><div class="v" style="font-size:1.05rem">{{ seasonBoard.cert_cumulative.revision }} / {{ seasonBoard.cert_cumulative.aligned ? '齐' : '撕裂' }}</div></div>
    </div>
    <p class="hint">作废旗翻转与季账重算在同一事务收口；并发抢「作废看板互斥」落败会话只留争用痕，不灌累计。</p>
  </div>
</section>`;
