<script setup lang="ts">
import type { Alert, Heatmap, Request, SlaRow, Stay, StayDetail } from '~/composables/useApi'

// Дашборд дежурного менеджера. Обновление — поллинг: запрос /api/stays заодно пересчитывает GJI и создаёт алерты по SLA
const POLL_MS = 5000
const api = useApi()

const stays = ref<Stay[]>([])
const alerts = ref<Alert[]>([])
const requests = ref<Request[]>([])
const heat = ref<Heatmap>()
const sla = ref<SlaRow[]>([])
const selectedId = ref<number>()
const detail = ref<StayDetail>()
const updated = ref('')
const error = ref('')
let busy = false

async function load() {
  if (busy) return
  busy = true
  try {
    const [s, a, r, h, l] = await Promise.all([
      api<Stay[]>('/api/stays'), api<Alert[]>('/api/alerts'), api<Request[]>('/api/requests'),
      api<Heatmap>('/api/analytics/heatmap'), api<SlaRow[]>('/api/analytics/sla'),
    ])
    stays.value = s.sort((x, y) => x.gji - y.gji) // худшие сверху
    alerts.value = a
    requests.value = r
    heat.value = h
    sla.value = l
    if (!s.some(x => x.id === selectedId.value)) selectedId.value = s[0]?.id
    detail.value = selectedId.value ? await api<StayDetail>(`/api/stays/${selectedId.value}`) : undefined
    updated.value = new Date().toLocaleTimeString('ru')
    error.value = ''
  } catch {
    error.value = 'API недоступен, повторяю…'
  } finally {
    busy = false
  }
}

let timer: ReturnType<typeof setInterval>
onMounted(() => {
  load()
  timer = setInterval(load, POLL_MS)
})
onUnmounted(() => clearInterval(timer))

async function act(path: string, body?: object) {
  try {
    await api(path, { method: 'POST', body })
  } catch {
    error.value = 'Не удалось выполнить действие'
  }
  await load()
}
function select(id: number) {
  selectedId.value = id
  load()
}

const isOpen = (r: Request) => r.status === 'new' || r.status === 'in_progress'
const openReqs = computed(() => requests.value.filter(isOpen))
const closedReqs = computed(() => requests.value.filter(r => !isOpen(r)).slice(0, 8))
const openAlerts = computed(() => alerts.value.filter(a => !a.ack).length)
const avgGji = computed(() => stays.value.length ? Math.round(stays.value.reduce((s, x) => s + x.gji, 0) / stays.value.length) : 0)
const minutesLeft = (r: Request) => Math.round((Date.parse(r.created_at) + r.sla_minutes * 60000 - Date.now()) / 60000)

const synthetic = computed(() => stays.value.some(s => s.synthetic))
const cell = (stage: string, dep: string) => heat.value?.cells.find(c => c.stage === stage && c.department === dep)
// ячейка из пары сообщений с 100% негатива перетягивает внимание: при малой выборке не красим
const MIN_COUNT = 10
const few = (stage: string, dep: string) => (cell(stage, dep)?.count || MIN_COUNT) < MIN_COUNT
const pct = (x: number | null | undefined) => `${Math.round((x || 0) * 100)}%`
</script>

<template>
  <div class="page">
    <header class="top">
      <div>
        <div class="brand title">Космос.<b>Путь гостя</b></div>
        <div class="muted">Дашборд дежурного менеджера · Cosmos Москва ВДНХ</div>
      </div>
      <div class="status">
        <span v-if="synthetic" class="chip gji-warn" title="Пути сгенерированы симулятором: python -m app.simulate">синтетические данные</span>
        <span v-if="error" class="chip gji-bad">{{ error }}</span>
        <span v-else-if="updated" class="muted">Обновлено {{ updated }} · каждые {{ POLL_MS / 1000 }} с</span>
        <NuxtLink class="btn" to="/chat?room=412" target="_blank">Виджет гостя ↗</NuxtLink>
      </div>
    </header>

    <section class="kpis">
      <div class="kpi"><b>{{ stays.length }}</b><span>активных проживаний</span></div>
      <div class="kpi" :class="gjiClass(avgGji)"><b>{{ avgGji }}</b><span>средний GJI</span></div>
      <div class="kpi" :class="{ 'gji-bad': openAlerts }"><b>{{ openAlerts }}</b><span>алертов без ответа</span></div>
      <div class="kpi"><b>{{ openReqs.length }}</b><span>открытых заявок</span></div>
      <div class="kpi" :class="{ 'gji-bad': openReqs.some(r => r.overdue) }"><b>{{ openReqs.filter(r => r.overdue).length }}</b><span>с нарушением SLA</span></div>
    </section>

    <div class="grid">
      <section class="panel stays">
        <h2>Гости в отеле</h2>
        <table>
          <thead><tr><th>Номер</th><th>Гость</th><th>GJI</th><th>Этап</th></tr></thead>
          <tbody>
            <tr v-for="s in stays" :key="s.id" :class="{ sel: s.id === selectedId }" @click="select(s.id)">
              <td><b>{{ s.room }}</b></td>
              <td>{{ s.guest_name }} <span v-if="s.open_alerts" class="chip gji-bad" title="Алерт без ответа">!</span></td>
              <td><span class="chip gji" :class="gjiClass(s.gji)">{{ s.gji }}</span></td>
              <td class="muted">{{ s.stage }}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="!stays.length" class="muted">Активных проживаний нет</p>
        <p class="legend muted">
          <span class="chip gji-good">≥ 70</span> хорошо
          <span class="chip gji-warn">50–69</span> внимание
          <span class="chip gji-bad">&lt; 50</span> риск
        </p>
      </section>

      <StayCard v-if="detail" :stay="detail" class="panel detail" />
      <section v-else class="panel detail muted">Выберите проживание</section>

      <section class="panel alerts">
        <h2>Алерты <span v-if="openAlerts" class="chip gji-bad">{{ openAlerts }}</span></h2>
        <div v-for="a in alerts" :key="a.id" class="alert" :class="{ acked: a.ack }">
          <div class="arow">
            <b>Номер {{ a.room }}</b>
            <span class="chip" :class="gjiClass(a.gji)">GJI {{ a.gji }}</span>
            <span class="muted">{{ hhmm(a.created_at) }}</span>
          </div>
          <div class="areason">{{ a.reason }}</div>
          <div class="arow">
            <button class="link" @click="select(a.stay_id)">Открыть карточку</button>
            <button v-if="!a.ack" class="btn btn-primary" @click="act(`/api/alerts/${a.id}/ack`)">Подтвердить</button>
            <span v-else class="muted">подтверждён {{ hhmm(a.acked_at) }}</span>
          </div>
        </div>
        <p v-if="!alerts.length" class="muted">Алертов нет</p>
      </section>

      <section class="panel requests">
        <h2>Заявки</h2>
        <div class="board">
          <div>
            <h3>Открытые · {{ openReqs.length }}</h3>
            <div v-for="r in openReqs" :key="r.id" class="req" :class="{ overdue: r.overdue }">
              <div class="arow">
                <b>№{{ r.id }} · номер {{ r.room }}</b>
                <span v-if="r.overdue" class="chip gji-bad">SLA нарушен</span>
                <span v-else class="chip">ещё {{ minutesLeft(r) }} мин</span>
              </div>
              <div class="arow">
                <span>{{ r.department }} <span v-if="r.urgency === 'high'" class="chip gji-warn">срочно</span></span>
                <button v-if="r.status === 'new'" class="btn" @click="act(`/api/requests/${r.id}/start`)">В работу</button>
                <span v-else class="chip gji-good">{{ STATUS[r.status] }}</span>
              </div>
              <div class="muted">{{ r.details }} · {{ hhmm(r.created_at) }}, SLA {{ r.sla_minutes }} мин</div>
              <div class="close">
                <span class="muted">Закрыть, оценка гостя:</span>
                <button v-for="n in 5" :key="n" class="btn csat" :title="`Закрыть с CSAT ${n}`" @click="act(`/api/requests/${r.id}/close`, { csat: n })">{{ n }}</button>
                <button class="btn" @click="act(`/api/requests/${r.id}/close`, {})">без оценки</button>
              </div>
            </div>
            <p v-if="!openReqs.length" class="muted">Открытых заявок нет</p>
          </div>
          <div>
            <h3>Закрытые</h3>
            <div v-for="r in closedReqs" :key="r.id" class="req done">
              <div class="arow">
                <b>№{{ r.id }} · номер {{ r.room }}</b>
                <span v-if="r.csat" class="chip" :class="r.csat >= 4 ? 'gji-good' : r.csat === 3 ? 'gji-warn' : 'gji-bad'">CSAT {{ r.csat }}</span>
              </div>
              <div class="muted">{{ r.department }} · закрыта {{ hhmm(r.closed_at) }}<span v-if="r.overdue" class="neg"> · позже SLA</span></div>
            </div>
          </div>
        </div>
      </section>

      <section class="panel sla">
        <h2>SLA по службам</h2>
        <table>
          <thead><tr><th>Служба</th><th>Заявок</th><th>Ср. время</th><th>Нарушения</th><th>CSAT</th></tr></thead>
          <tbody>
            <tr v-for="d in sla" :key="d.department">
              <td>{{ d.department }}</td>
              <td>{{ d.closed }} / {{ d.total }}</td>
              <td>{{ d.avg_close_minutes != null ? `${d.avg_close_minutes} мин` : '—' }}</td>
              <td>
                <div class="bar"><i :style="{ width: pct(d.breach_share) }" /></div>
                {{ pct(d.breach_share) }}
              </td>
              <td>{{ d.avg_csat ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
        <p class="muted legend">Заявок — закрыто / всего. Нарушения — доля заявок, закрытых позже SLA или открытых дольше SLA.</p>
      </section>

      <section v-if="heat" class="panel heat">
        <h2>Тепловая карта «этап пути × служба» <span v-if="synthetic" class="chip gji-warn">синтетические данные</span></h2>
        <div class="hm" :style="{ gridTemplateColumns: `110px repeat(${heat.departments.length}, 1fr)` }">
          <div />
          <div v-for="d in heat.departments" :key="d" class="hm-h">{{ d }}</div>
          <template v-for="s in heat.stages" :key="s">
            <div class="hm-s">{{ s }}</div>
            <div
              v-for="d in heat.departments" :key="d" class="hm-c"
              :class="{ empty: !cell(s, d), few: few(s, d), hot: !few(s, d) && (cell(s, d)?.negative_share || 0) > 0.5 }"
              :style="cell(s, d) && !few(s, d) ? { background: `color-mix(in srgb, var(--bad) ${Math.round(cell(s, d)!.negative_share * 85)}%, var(--accent-soft))` } : {}"
              :title="cell(s, d) ? `${s} × ${d}: ${cell(s, d)!.count} обращ., негатив ${pct(cell(s, d)!.negative_share)}` : ''"
            >
              <template v-if="cell(s, d)">
                <b>{{ cell(s, d)!.count }}</b>
                <span>{{ few(s, d) ? 'мало данных' : `негатив ${pct(cell(s, d)!.negative_share)}` }}</span>
              </template>
            </div>
          </template>
        </div>
        <p class="muted legend">Число сообщений гостей и доля негатива (тональность ниже −0,2). Чем краснее ячейка, тем больше негатива. Ячейки меньше чем с {{ MIN_COUNT }} сообщениями не закрашиваются («мало данных»).</p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.page { max-width: 1480px; margin: 0 auto; padding: 20px 24px 40px; }
.top { display: flex; justify-content: space-between; align-items: center; gap: 16px; flex-wrap: wrap; margin-bottom: 16px; }
.title { font-size: 24px; }
.status { display: flex; gap: 12px; align-items: center; }
.status .btn { text-decoration: none; }

.kpis { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 16px; }
.kpi { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 12px 16px; }
.kpi b { display: block; font: 600 28px/1.1 var(--serif); }
.kpi span { font-size: 12px; color: var(--muted); }
.kpi.gji-good, .kpi.gji-warn, .kpi.gji-bad { border-color: transparent; }
.kpi.gji-good b { color: var(--good); }
.kpi.gji-warn b { color: var(--warn); }
.kpi.gji-bad b { color: var(--bad); }

.grid {
  display: grid;
  grid-template-columns: 320px minmax(0, 1fr) minmax(0, 1fr) 320px;
  grid-template-areas:
    "stays detail detail alerts"
    "requests requests sla sla"
    "heat heat heat heat";
  gap: 16px;
  align-items: start;
}
.stays { grid-area: stays; }
.detail { grid-area: detail; }
.alerts { grid-area: alerts; }
.requests { grid-area: requests; }
.sla { grid-area: sla; }
.heat { grid-area: heat; }
.panel { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 16px; min-width: 0; }
.panel h2 { font-size: 17px; margin-bottom: 10px; }
h3 { font-size: 14px; margin: 0 0 8px; }

table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-weight: 500; font-size: 12px; color: var(--muted); padding: 4px 6px; border-bottom: 1px solid var(--line); }
td { padding: 7px 6px; border-bottom: 1px solid var(--line); }
.stays tbody tr { cursor: pointer; }
.stays td { white-space: nowrap; }
.stays tbody tr:hover { background: var(--bg); }
.stays tr.sel { background: var(--accent-soft); }
.chip.gji { font-weight: 600; min-width: 34px; text-align: center; }
.legend { font-size: 12px; margin: 10px 0 0; }
.legend .chip { margin-left: 6px; }

.alerts { max-height: 900px; overflow-y: auto; }
.alert { border-left: 3px solid var(--bad); background: var(--bad-soft); border-radius: 6px; padding: 8px 10px; margin-bottom: 8px; }
.alert.acked { border-color: var(--line); background: var(--bg); }
.arow { display: flex; gap: 8px; align-items: center; justify-content: space-between; flex-wrap: wrap; }
.areason { font-size: 13px; margin: 4px 0 6px; }
.link { border: 0; background: none; color: var(--accent); padding: 0; text-decoration: underline; }

.board { display: grid; grid-template-columns: 3fr 2fr; gap: 16px; }
.req { border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; margin-bottom: 8px; font-size: 13px; }
.req.overdue { border-left: 3px solid var(--bad); }
.req.done { background: var(--bg); }
.close { display: flex; gap: 4px; align-items: center; flex-wrap: wrap; margin-top: 6px; }
.close .btn { padding: 2px 10px; font-size: 12px; }
.csat { min-width: 30px; }
.neg { color: var(--bad); }

.bar { display: inline-block; width: 60px; height: 8px; background: var(--bg); border-radius: 4px; vertical-align: middle; margin-right: 4px; overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--bad); }

.hm { display: grid; gap: 4px; }
.hm-h { font-size: 12px; color: var(--muted); text-align: center; align-self: end; padding-bottom: 4px; }
.hm-s { font-size: 13px; align-self: center; }
.hm-c { border-radius: 6px; min-height: 58px; display: flex; flex-direction: column; align-items: center; justify-content: center; }
.hm-c b { font: 600 20px/1 var(--serif); }
.hm-c span { font-size: 11px; }
.hm-c.empty { background: var(--bg); }
.hm-c.few { background: var(--bg); border: 1px dashed var(--line); color: var(--muted); }
.hm-c.hot { color: #fff; }

@media (max-width: 1200px) {
  .grid { grid-template-columns: 1fr; grid-template-areas: "stays" "detail" "alerts" "requests" "sla" "heat"; }
  .kpis { grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); }
  .board { grid-template-columns: 1fr; }
  .heat { overflow-x: auto; }
  .hm { min-width: 760px; }
}
</style>
