<script setup lang="ts">
import type { TrainingCase } from '~/composables/useApi'

// Учебный кейс для обучения персонала: первый запрос генерирует его моделью (до ~1 мин), следующие отдают из БД
const api = useApi()
const stayId = Number(useRoute().query.stay)
const data = ref<TrainingCase>()
const error = ref('')

onMounted(async () => {
  try {
    data.value = await api<TrainingCase>(`/api/stays/${stayId}/case`, { method: 'POST' })
  } catch (e: any) {
    error.value = e?.data?.detail || 'Не удалось получить кейс'
  }
})
</script>

<template>
  <div class="page">
    <header class="top">
      <div>
        <div class="brand title">Космос.<b>Путь гостя</b></div>
        <div class="muted">Учебный кейс для обучения персонала · гость обезличен</div>
      </div>
      <NuxtLink class="btn" to="/admin">← Назад к дашборду</NuxtLink>
    </header>

    <section class="panel">
      <p v-if="error" class="chip gji-bad">{{ error }}</p>
      <p v-else-if="!data" class="muted">Модель разбирает диалог и события проживания… обычно до минуты.</p>
      <template v-else>
        <h1>{{ data.title }}</h1>
        <h2>Ситуация</h2>
        <p>{{ data.situation }}</p>
        <h2>Ошибка / узкое место</h2>
        <p class="problem">{{ data.problem }}</p>
        <h2>Правильный сценарий действий</h2>
        <ol><li v-for="s in data.scenario" :key="s">{{ s }}</li></ol>
        <h2>Вопросы для самопроверки</h2>
        <ol><li v-for="q in data.questions" :key="q">{{ q }}</li></ol>
        <p class="muted small">Сгенерировано {{ data.created_at.slice(0, 16).replace('T', ' ') }} по проживанию №{{ data.stay_id }}</p>
      </template>
    </section>
  </div>
</template>

<style scoped>
.page { max-width: 820px; margin: 0 auto; padding: 20px 16px 40px; }
.top { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; }
.title { font-size: 22px; }
.top .btn { text-decoration: none; }
.panel { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 20px 24px; }
h1 { font-size: 24px; margin-bottom: 12px; }
h2 { font-size: 16px; margin: 18px 0 6px; color: var(--navy); }
p, li { line-height: 1.55; }
ol { margin: 0; padding-left: 22px; }
li + li { margin-top: 4px; }
.problem { border-left: 3px solid var(--bad); padding-left: 12px; }
.small { font-size: 12px; margin-top: 20px; }
</style>
