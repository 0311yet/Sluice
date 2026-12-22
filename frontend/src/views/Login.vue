<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { api } from '../api'

const router = useRouter()
const auth = useAuthStore()
const password = ref('')
const loading = ref(false)
const error = ref('')

async function handleLogin() {
  if (!password.value) {
    error.value = 'Please enter the admin password'
    return
  }
  loading.value = true
  error.value = ''
  try {
    const res = await api.post('/admin/login', { password: password.value })
    auth.setToken(res.data.token)
    router.push('/dashboard')
  } catch (e: any) {
    error.value = e?.response?.data?.detail || 'Login failed'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="min-h-screen flex items-center justify-center bg-background p-4">
    <div class="w-full max-w-sm">
      <div class="text-center mb-8 flex flex-col items-center">
        <div class="w-14 h-14 rounded-2xl bg-primary-container flex items-center justify-center mb-4 shadow-[0_0_30px_rgba(64,158,255,0.3)]">
          <span class="material-symbols-outlined text-white text-[28px]">widgets</span>
        </div>
        <h1 class="text-xl font-semibold text-text-primary">Sluice</h1>
        <p class="text-sm text-text-secondary mt-1">Infrastructure Admin</p>
      </div>

      <div class="bg-surface-container border border-border rounded-2xl p-6">
        <form @submit.prevent="handleLogin" class="flex flex-col gap-4">
          <div>
            <label class="block text-xs text-text-secondary mb-1.5">Admin Password</label>
            <input v-model="password" type="password" class="w-full bg-surface-container-high border border-border rounded-lg px-3 py-2 text-sm text-text-primary outline-none focus:border-primary transition-colors" placeholder="Enter password" autofocus />
          </div>
          <p v-if="error" class="text-xs text-red-400">{{ error }}</p>
          <button type="submit" :disabled="loading" class="w-full bg-primary-container hover:bg-primary text-white text-sm font-medium rounded-lg py-2.5 transition-colors disabled:opacity-50">
            {{ loading ? 'Signing in...' : 'Sign in' }}
          </button>
        </form>
      </div>
    </div>
  </div>
</template>
