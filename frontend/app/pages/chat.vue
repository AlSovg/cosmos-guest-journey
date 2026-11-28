<script setup lang="ts">
import type { Message, ToolCall } from '~/composables/useApi'

// Виджет гостя: как мини-приложение в мессенджере. GJI гостю не показываем.
const room = String(useRoute().query.room || '412')
const api = useApi()

type Line = { role: 'user' | 'assistant' | 'error'; text: string; tools?: ToolCall[] }
const lines = ref<Line[]>([])
const input = ref('')
const typing = ref(false)
const feed = ref<HTMLElement>()
const field = ref<HTMLInputElement>()

const greeting = 'Здравствуйте! Я консьерж отеля Cosmos Москва ВДНХ. Подскажу про завтрак, услуги и окрестности, а просьбу передам в нужную службу.'
const quick = [
  { label: 'Завтрак', text: 'Во сколько и где завтрак?' },
  { label: 'Уборка', text: 'Пришлите, пожалуйста, уборку в номер' },
  { label: 'Поздний выезд', text: 'Можно поздний выезд до 14:00?' },
  { label: 'Проблема в номере', text: 'В номере проблема: ', draft: true },
]

const scrollDown = () => nextTick(() => feed.value?.scrollTo({ top: feed.value.scrollHeight, behavior: 'smooth' }))

onMounted(async () => {
  // история текущего проживания вместе с вызовами инструментов — карточки заявок переживают перезагрузку
  try {
    const h = await api<{ stay_id: number | null; messages: Message[] }>('/api/chat', { query: { room } })
    lines.value = h.messages.map(m => ({ role: m.role, text: m.text, tools: m.tool_calls }))
    if (lines.value.length) scrollDown()
  } catch { /* истории нет — начинаем с приветствия */ }
})

async function send(text: string) {
  text = text.trim()
  if (!text || typing.value) return
  lines.value.push({ role: 'user', text })
  input.value = ''
  typing.value = true
  scrollDown()
  try {
    const r = await api<{ reply: string; tool_calls: ToolCall[] }>('/api/chat', { method: 'POST', body: { room, message: text } })
    lines.value.push({ role: 'assistant', text: r.reply, tools: r.tool_calls })
  } catch {
    lines.value.push({ role: 'error', text: 'Консьерж сейчас недоступен. Позвоните на ресепшен с телефона в номере.' })
  } finally {
    typing.value = false
    scrollDown()
  }
}

function pick(q: (typeof quick)[number]) {
  if (!q.draft) return send(q.text)
  input.value = q.text
  field.value?.focus()
}

// Карточка вызова инструмента: что консьерж реально сделал
function card(t: ToolCall) {
  const r = t.result
  if (r.error) return { title: 'Не удалось выполнить', sub: r.error, bad: true }
  if (t.name === 'request_status')
    return { title: 'Статус заявок', items: (r.requests || []).map((q: any) => `№${q.id} · ${q.department} · ${STATUS[q.status] || q.status}`) }
  const sla = `SLA ${r.sla_minutes} мин`
  if (t.name === 'escalate') return { title: `Передано дежурному менеджеру · №${r.request_id}`, sub: `Ответ в течение ${r.sla_minutes} мин` }
  if (t.name === 'late_checkout') return { title: `Поздний выезд · заявка №${r.request_id}`, sub: `${r.department} · тариф: ${r.tariff} · ${sla}` }
  if (t.name === 'book_restaurant') return { title: `Бронь стола · заявка №${r.request_id}`, sub: `${r.department} · ${sla}` }
  return { title: `Заявка №${r.request_id} создана`, sub: `Служба: ${r.department} · ${sla}` }
}

const plain = (s: string) => s.replace(/\*\*/g, '') // модели любят markdown-жирный
</script>

<template>
  <div class="chat">
    <header>
      <div class="brand">Космос.<b>Путь гостя</b></div>
      <div class="sub"><span class="dot" /> Консьерж · номер {{ room }}</div>
    </header>

    <main ref="feed" class="feed">
      <div class="msg assistant">{{ greeting }}</div>
      <template v-for="(l, i) in lines" :key="i">
        <div v-for="(t, j) in l.tools" :key="j" class="tool" :class="{ bad: card(t).bad }">
          <div class="tool-title">{{ card(t).title }}</div>
          <div v-if="card(t).sub" class="tool-sub">{{ card(t).sub }}</div>
          <div v-for="it in card(t).items" :key="it" class="tool-sub">{{ it }}</div>
        </div>
        <div class="msg" :class="l.role">{{ plain(l.text) }}</div>
      </template>
      <div v-if="typing" class="msg assistant typing" aria-label="Консьерж печатает">
        <i /><i /><i />
      </div>
    </main>

    <footer>
      <div class="quick">
        <button v-for="q in quick" :key="q.label" class="btn" :disabled="typing" @click="pick(q)">{{ q.label }}</button>
      </div>
      <form @submit.prevent="send(input)">
        <input ref="field" v-model="input" placeholder="Напишите консьержу…" maxlength="2000" aria-label="Сообщение">
        <button class="btn btn-primary" :disabled="typing || !input.trim()" aria-label="Отправить">➤</button>
      </form>
    </footer>
  </div>
</template>

<style scoped>
.chat {
  max-width: 480px;
  height: 100dvh;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  background: var(--surface);
  box-shadow: 0 0 0 1px var(--line);
}
header { padding: 14px 16px 10px; border-bottom: 1px solid var(--line); background: var(--navy); color: #fff; }
header .brand { font-size: 18px; }
header .brand b { color: #d9bf8f; }
.sub { font-size: 12px; opacity: .8; margin-top: 2px; }
.dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #5fd08a; margin-right: 4px; }

.feed { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 8px; background: var(--bg); }
.msg { max-width: 85%; padding: 9px 13px; border-radius: 16px; white-space: pre-wrap; word-wrap: break-word; }
.msg.assistant { align-self: flex-start; background: var(--surface); border: 1px solid var(--line); border-bottom-left-radius: 4px; }
.msg.user { align-self: flex-end; background: var(--navy); color: #fff; border-bottom-right-radius: 4px; }
.msg.error { align-self: center; background: var(--bad-soft); color: var(--bad); font-size: 13px; }

.tool { align-self: flex-start; max-width: 85%; border-left: 3px solid var(--accent); background: var(--accent-soft); border-radius: 8px; padding: 8px 12px; }
.tool.bad { border-color: var(--bad); background: var(--bad-soft); }
.tool-title { font-weight: 600; }
.tool-sub { font-size: 12px; color: var(--muted); }

.typing { display: flex; gap: 4px; padding: 13px 14px; }
.typing i { width: 7px; height: 7px; border-radius: 50%; background: var(--muted); animation: blink 1.2s infinite; }
.typing i:nth-child(2) { animation-delay: .2s; }
.typing i:nth-child(3) { animation-delay: .4s; }
@keyframes blink { 0%, 80%, 100% { opacity: .25; } 40% { opacity: 1; } }

footer { border-top: 1px solid var(--line); padding: 8px 12px calc(10px + env(safe-area-inset-bottom)); }
.quick { display: flex; flex-wrap: wrap; gap: 6px; padding-bottom: 8px; }
.quick .btn { white-space: nowrap; font-size: 13px; padding: 5px 12px; }
form { display: flex; gap: 8px; }
input { flex: 1; min-width: 0; border: 1px solid var(--line); border-radius: 999px; padding: 9px 14px; font: inherit; outline: none; }
input:focus { border-color: var(--accent); }
form .btn { width: 40px; padding: 0; }
</style>
