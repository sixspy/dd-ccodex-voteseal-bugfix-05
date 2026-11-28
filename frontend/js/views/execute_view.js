window.VSExecute = {
  data() {
    return { rows: [], tl: {}, err: "", form: { code: "", queue_id: 1, note: "" } };
  },
  async mounted(){ await this.load(); },
  methods: {
    async load(){
      try{
        this.rows = await VSApi.receipts();
        const queue = await VSApi.timelock();
        const byId = {};
        queue.forEach(q => { byId[q.id] = q; });
        this.tl = byId;
        this.err="";
      } catch(e){ this.err=e.message; }
    },
    async run(){ try{ await VSApi.execute(this.form); await this.load(); } catch(e){ this.err=e.message; } },
    queueStatus(id){ return this.tl[id] ? this.tl[id].status : "-"; },
    queueExecAt(id){ const q=this.tl[id]; return q && q.executed_at ? new Date(q.executed_at*1000).toLocaleString() : "未回写"; },
  },
  template: `
  <div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="panel">
      <h2>执行到期提案</h2>
      <div class="form-row">
        <div class="field"><label>回执号</label><input v-model="form.code" /></div>
        <div class="field"><label>时锁条目 ID（ready）</label><input type="number" v-model.number="form.queue_id" /></div>
      </div>
      <button class="btn" @click="run">写入正式执行回执</button>
      <p class="msg">回执正式落库即时锁终态同刻写为 executed；回写未命中则整笔回滚、正式回执零增。</p>
    </div>
    <div class="panel">
      <h2>执行回执</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>回执</th><th>提案</th><th>队列</th><th>回执状态</th><th>时锁终态</th><th>时锁执行时刻</th><th>摘要</th><th>执行人</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td>{{ r.code }}</td><td>{{ r.proposal_id }}</td><td>{{ r.queue_id }}</td>
              <td><span class="tag ok">{{ r.status }}</span></td>
              <td><span class="tag" :class="queueStatus(r.queue_id)==='executed'?'ok':'warn'">{{ queueStatus(r.queue_id) }}</span></td>
              <td>{{ queueExecAt(r.queue_id) }}</td>
              <td>{{ r.tx_digest }}</td><td>{{ r.executed_by }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>`
};
