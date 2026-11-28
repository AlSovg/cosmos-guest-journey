<template>
  <main class="home">
    <h1 class="brand">Космос.<b>Путь гостя</b></h1>
    <p class="muted">ИИ-консьерж для гостя и индекс пути гостя для менеджера. Прототип.</p>
    <nav>
      <NuxtLink class="btn btn-primary" to="/chat?room=412">Виджет гостя · номер 412</NuxtLink>
      <NuxtLink class="btn" to="/admin">Дашборд менеджера</NuxtLink>
    </nav>
  </main>
</template>

<style scoped>
.home { max-width: 560px; margin: 18vh auto 0; padding: 0 16px; text-align: center; }
h1 { font-size: 34px; }
nav { display: flex; gap: 12px; justify-content: center; flex-wrap: wrap; margin-top: 24px; }
nav a { text-decoration: none; padding: 10px 20px; }
</style>
