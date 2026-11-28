export default defineNuxtConfig({
  compatibilityDate: '2026-10-01',
  // ponytail: SPA без SSR — API дергает только браузер, CORS бэкенда уже открыт для :3000
  ssr: false,
  devtools: { enabled: false },
  css: ['~/assets/main.css'],
  runtimeConfig: {
    public: { apiBase: 'http://127.0.0.1:8000' }, // переопределяется NUXT_PUBLIC_API_BASE в .env
  },
  app: {
    head: {
      title: 'Космос.Путь гостя',
      htmlAttrs: { lang: 'ru' },
      meta: [{ name: 'viewport', content: 'width=device-width, initial-scale=1, viewport-fit=cover' }],
    },
  },
})
