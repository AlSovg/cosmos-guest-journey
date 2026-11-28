<script setup lang="ts">
import type { StayDetail, StayEvent } from '~/composables/useApi'

const props = defineProps<{ stay: StayDetail }>()
const STAGES = ['бронь', 'заезд', 'проживание', 'выезд', 'после выезда']
const KIND: Record<string, string> = {
  base: 'Старт', negative: 'Негатив', repeat: 'Повтор', sla_breach: 'SLA', escalation: 'Эскалация', on_time: 'В срок', csat: 'CSAT',
}

// Водопад GJI: каждая строка — вклад фактора от накопленного значения до нового
const clamp = (x: number) => Math.max(0, Math.min(100, x))
const rows = computed(() => {
  let run = 0
  return props.stay.factors.map((f) => {
    const from = run
    run += f.delta
    return { ...f, left: clamp(Math.min(from, run)), width: clamp(Math.max(from, run)) - clamp(Math.min(from, run)) }
  })
})
const minus = computed(() => props.stay.factors.filter(f => f.delta < 0).reduce((s, f) => s + f.delta, 0))
const plus = computed(() => props.stay.factors.filter(f => f.kind !== 'base' && f.delta > 0).reduce((s, f) => s + f.delta, 0))

// учебный кейс — только по проживанию, где был алерт или эскалация
const canCase = computed(() => props.stay.alerts.length > 0 || props.stay.events.some(e => e.type === 'escalation'))

const tone = (s: number | null) => (s == null ? '' : s < -0.2 ? 'neg' : s > 0.2 ? 'pos' : '')

function ev(e: StayEvent) {
  const d = e.data
  switch (e.type) {
    case 'message': return { label: 'Сообщение гостя', text: `«${d.text}» · ${d.intent}, ${d.department}`, cls: tone(d.sentiment) }
    case 'request_created': return { label: `Заявка №${d.request_id}`, text: `${d.department}, SLA ${d.sla_minutes} мин`, cls: 'req' }
    case 'request_closed': return { label: `Заявка №${d.request_id} закрыта`, text: d.department, cls: 'pos' }
    case 'sla_breach': return { label: 'Нарушен SLA', text: d.text, cls: 'neg' }
    case 'csat': return { label: 'Оценка гостя', text: `${d.csat} из 5 по заявке №${d.request_id}`, cls: d.csat >= 4 ? 'pos' : 'neg' }
    case 'escalation': return { label: 'Эскалация менеджеру', text: d.reason, cls: 'neg' }
    case 'alert': return { label: 'Алерт менеджеру', text: `${d.reason} · GJI ${d.gji}`, cls: 'neg' }
    default: return { label: e.type, text: '', cls: '' }
  }
}
</script>

<template>
  <section class="card">
    <header>
      <div>
        <h2>Номер {{ stay.room }} · {{ stay.guest_name }}</h2>
        <div class="muted">Проживание {{ stay.check_in }} — {{ stay.check_out }}</div>
      </div>
      <div class="head-right">
        <NuxtLink v-if="canCase" class="btn" :to="`/case?stay=${stay.id}`">{{ stay.has_case ? 'Учебный кейс' : 'Сгенерировать учебный кейс' }}</NuxtLink>
        <div class="score" :class="gjiClass(stay.gji)">
          <b>{{ stay.gji }}</b><span>индекс пути гостя</span>
        </div>
      </div>
    </header>

    <ol class="stages">
      <li v-for="s in STAGES" :key="s" :class="{ done: STAGES.indexOf(s) < STAGES.indexOf(stay.stage), now: s === stay.stage }">{{ s }}</li>
    </ol>

    <h3>Из чего сложился индекс</h3>
    <p class="formula">
      {{ stay.factors[0]?.delta }} старт <span class="neg">− {{ -minus }} штрафы</span> <span class="pos">+ {{ plus }} бонусы</span> = <b>{{ stay.gji }}</b>
      <span v-if="stay.gji !== (stay.factors[0]?.delta ?? 0) + minus + plus" class="muted">(индекс ограничен диапазоном 0–100)</span>
      <span class="muted">· пунктир: 50 — порог алерта, 70 — норма</span>
    </p>
    <div class="factors">
      <div class="scale"><span style="left: 0">0</span><span style="left: 50%">50</span><span style="left: 70%">70</span><span style="left: 100%">100</span></div>
      <div v-for="(f, i) in rows" :key="i" class="frow">
        <div class="ftext">
          <span class="chip" :class="`k-${f.kind}`">{{ KIND[f.kind] }}</span>
          {{ f.text }} <span class="muted">{{ hhmm(f.ts) }}</span>
        </div>
        <div class="track">
          <i class="mark" style="left: 50%" /><i class="mark" style="left: 70%" />
          <div class="seg" :class="f.kind === 'base' ? 'base' : f.delta < 0 ? 'neg' : 'pos'" :style="{ left: f.left + '%', width: f.width + '%' }" />
        </div>
        <div class="delta" :class="f.kind === 'base' ? '' : f.delta < 0 ? 'neg' : 'pos'">{{ f.kind === 'base' ? f.delta : (f.delta > 0 ? '+' : '') + f.delta }}</div>
      </div>
      <div class="frow total">
        <div class="ftext"><b>Итог</b></div>
        <div class="track">
          <i class="mark" style="left: 50%" /><i class="mark" style="left: 70%" />
          <div class="seg" :class="gjiClass(stay.gji)" :style="{ left: 0, width: stay.gji + '%' }" />
        </div>
        <div class="delta"><b>{{ stay.gji }}</b></div>
      </div>
    </div>

    <div class="cols">
      <div>
        <h3>Сообщения и разметка</h3>
        <div class="msgs">
          <div v-for="m in stay.messages" :key="m.id" class="m" :class="m.role">
            <div class="mtext"><span class="muted">{{ hhmm(m.ts) }}</span> {{ m.text }}</div>
            <div v-if="m.role === 'user'" class="labels">
              <span class="chip">{{ m.stage }}</span>
              <span class="chip">{{ m.intent }}</span>
              <span class="chip" :class="tone(m.sentiment)">тон {{ m.sentiment?.toFixed(1) }}</span>
              <span class="chip">{{ m.department }}</span>
            </div>
          </div>
          <p v-if="!stay.messages.length" class="muted">Сообщений нет</p>
        </div>
      </div>
      <div>
        <h3>Таймлайн</h3>
        <ol class="timeline">
          <li v-for="e in stay.events" :key="e.id" :class="ev(e).cls">
            <span class="muted">{{ hhmm(e.ts) }}</span> <b>{{ ev(e).label }}</b>
            <div class="etext">{{ ev(e).text }}</div>
          </li>
        </ol>
      </div>
    </div>
  </section>
</template>

<style scoped>
.card header { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; }
h2 { font-size: 20px; }
h3 { font-size: 15px; margin: 18px 0 8px; }
.head-right { display: flex; align-items: center; gap: 12px; }
.head-right .btn { text-decoration: none; white-space: nowrap; }
.score { border-radius: var(--radius); padding: 8px 14px; text-align: center; min-width: 110px; }
.score b { display: block; font: 600 34px/1 var(--serif); }
.score span { font-size: 11px; }

.stages { display: flex; list-style: none; padding: 0; margin: 14px 0 0; gap: 4px; }
.stages li { flex: 1; text-align: center; font-size: 12px; padding: 4px 0; border-radius: 4px; background: var(--bg); color: var(--muted); }
.stages li.done { background: var(--accent-soft); color: var(--ink); }
.stages li.now { background: var(--navy); color: #fff; }

.formula { margin: 0 0 8px; font-size: 13px; }
.neg { color: var(--bad); }
.pos { color: var(--good); }

.factors { display: flex; flex-direction: column; gap: 6px; }
.scale { position: relative; height: 14px; margin-left: calc(100% - 260px); width: 200px; font-size: 10px; color: var(--muted); }
.scale span { position: absolute; transform: translateX(-50%); white-space: nowrap; }
.frow { display: grid; grid-template-columns: 1fr 200px 48px; gap: 12px; align-items: center; }
.ftext { font-size: 13px; }
.track { position: relative; height: 14px; background: var(--bg); border-radius: 3px; }
.mark { position: absolute; top: -3px; bottom: -3px; border-left: 1px dashed #b8ae9c; }
.seg { position: absolute; top: 0; bottom: 0; border-radius: 3px; }
.seg.base { background: #8a97a8; }
.seg.neg { background: var(--bad); }
.seg.pos { background: var(--good); }
.seg.gji-good { background: var(--good); }
.seg.gji-warn { background: var(--warn); }
.seg.gji-bad { background: var(--bad); }
.delta { text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; }
.total { border-top: 1px solid var(--line); padding-top: 6px; }
.k-negative, .k-repeat, .k-sla_breach, .k-escalation { background: var(--bad-soft); color: var(--bad); }
.k-on_time, .k-csat { background: var(--good-soft); color: var(--good); }

.cols { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
.msgs, .timeline { max-height: 340px; overflow-y: auto; }
.m { padding: 6px 0; border-bottom: 1px solid var(--line); }
.m.assistant .mtext { color: var(--muted); font-size: 12px; }
.labels { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
.chip.neg { background: var(--bad-soft); }
.chip.pos { background: var(--good-soft); }

.timeline { list-style: none; margin: 0; padding: 0 0 0 14px; border-left: 2px solid var(--line); }
.timeline li { position: relative; padding: 0 0 10px 6px; font-size: 13px; }
.timeline li::before { content: ''; position: absolute; left: -21px; top: 5px; width: 10px; height: 10px; border-radius: 50%; background: #b8ae9c; }
.timeline li.req::before { background: var(--accent); }
.timeline li.pos::before { background: var(--good); }
.timeline li.neg::before { background: var(--bad); }
.etext { color: var(--muted); font-size: 12px; }

@media (max-width: 900px) {
  .cols { grid-template-columns: 1fr; }
  .frow { grid-template-columns: 1fr 120px 40px; }
  .scale { display: none; }
}
</style>
