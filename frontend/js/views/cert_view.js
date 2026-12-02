export const certView = `
<section class="view" v-if="tab===5">
  <header class="view-head"><h2>审定证书</h2><p class="muted">正式证须已封存 DUS；可先落影子草案再升正；作废即同事务剔出季累计</p></header>
  <details class="help-block">
    <summary>落库路径说明</summary>
    <p>甲路径把封存校验与正式证插入捆在同一事务，不齐套则正式证表不增行。</p>
    <p>乙路径只写独立影子草案，升正前正式表不动，齐套后由服务端一次迁入正式区。</p>
    <p>作废走唯一写口：先抢占位键「作废看板互斥」，持锁后同事务翻转作废旗并重算季账；落败会话只记看板争用痕，不灌累计。</p>
    <p>未封存 DUS 时页面应读得出「不可正式发证」；有草案双影时要看得出尚未消影；已作废证显示「已作废」且不计入正式有效数。</p>
  </details>
  <div class="panel" v-if="canDispatch">
    <div class="toolbar">
      <select v-model.number="certForm.season_id"><option v-for="s in seasons" :key="s.id" :value="s.id">{{ s.code }}</option></select>
      <select v-model.number="certForm.variety_id"><option v-for="v in varieties" :key="v.id" :value="v.id">{{ v.name }}</option></select>
      <input v-model="certForm.conclusion" placeholder="审定结论" style="min-width:180px" />
      <button class="btn" @click="draftCert">写草案</button>
      <button class="btn accent" @click="postFormalCert">正式发证</button>
      <button class="btn" @click="promoteCert">升正草案</button>
    </div>
    <p class="hint">未封存 DUS 时正式发证不得落正式行；草案可先落影子，升正后正式区才增行。作废按钮仅对正式证开放，作废后看板季账即时剔减。</p>
  </div>
  <table class="data-table stripe">
    <thead><tr><th>证号</th><th>季</th><th>品种</th><th>性质</th><th>结论</th><th>开立人</th><th>操作</th></tr></thead>
    <tbody>
      <tr v-for="c in certificates" :key="c.id" :class="c.cert_kind">
        <td>{{ c.cert_no || '—' }}</td><td>{{ c.season_code }}</td><td>{{ c.variety_name }}</td>
        <td>
          <span class="pill" :class="c.cert_kind==='formal'?'ok':(c.cert_kind==='voided'?'bad':'warn')">
            {{ c.kind_label || (c.cert_kind==='formal'?'正式证':(c.cert_kind==='draft'?'影子草案':'已作废')) }}
          </span>
        </td>
        <td>{{ c.conclusion }}</td><td class="muted">{{ c.created_by }}</td>
        <td>
          <button class="btn sm danger" v-if="canDispatch && c.cert_kind==='formal'" @click="voidCert(c)">作废</button>
          <span class="muted" v-else-if="c.cert_kind==='voided'">已剔出累计</span>
        </td>
      </tr>
    </tbody>
  </table>
</section>`;
