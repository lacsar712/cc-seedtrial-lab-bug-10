export const locksView = `
<section class="view" v-if="tab===6">
  <header class="view-head"><h2>争用锁</h2><p class="muted">发证互斥占位 · 作废看板互斥键</p></header>
  <details class="help-block" open>
    <summary>作废看板互斥口径</summary>
    <p>作废证翻旗与看板季账重算的临界区抢占位键 <code>作废看板互斥</code>：原子裁决，并发两路不得双成算。</p>
    <p>落败会话只落「看板争用」审计痕（本页锁表与操作审计可查），不翻作废旗、不重灌累计；持锁方在同事务收口后释放。</p>
  </details>
  <div class="toolbar" v-if="canDispatch">
    <input v-model="lockKey" placeholder="锁键 cert:season:variety" />
    <button class="btn sm" @click="lockKey='作废看板互斥'">填占位键：作废看板互斥</button>
    <button class="btn accent" @click="acquireLock">获取</button>
    <button class="btn" @click="releaseLock">释放</button>
  </div>
  <table class="data-table">
    <thead><tr><th>键</th><th>持有人</th><th>获取时刻</th><th>TTL</th></tr></thead>
    <tbody>
      <tr v-for="l in locks" :key="l.lock_key" :class="{ 'lock-void-key': l.lock_key==='作废看板互斥' }">
        <td>
          {{ l.lock_key }}
          <span class="pill warn" v-if="l.lock_key==='作废看板互斥'">作废看板互斥</span>
        </td>
        <td>{{ l.holder }}</td><td>{{ l.acquired_at }}</td><td class="num">{{ l.ttl_seconds }}</td>
      </tr>
      <tr v-if="!locks.length"><td colspan="4" class="muted">当前无持锁；作废临界区收口后占位键即释放。</td></tr>
    </tbody>
  </table>
</section>`;
