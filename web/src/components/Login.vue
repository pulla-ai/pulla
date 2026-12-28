<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, setSession } from "../api";
import { locale, t, toggleLocale } from "../i18n";
import BrandMark from "./BrandMark.vue";

const route = useRoute();
const router = useRouter();
const name = ref("");
const password = ref("");
const confirmPassword = ref("");
const error = ref("");
const busy = ref(false);
const checking = ref(true);
const needsSetup = ref(false);

onMounted(async () => {
  try {
    const state = await api.authSetupStatus();
    needsSetup.value = Boolean(state.needs_setup);
    if (needsSetup.value && !name.value) {
      name.value = state.default_admin || "admin";
    }
  } catch {
    // Fallback gracefully to regular login if probe fails.
    needsSetup.value = false;
  } finally {
    checking.value = false;
  }
});

async function submit() {
  if (!name.value.trim() || !password.value || busy.value) return;
  if (needsSetup.value) {
    if (password.value.length < 8) {
      error.value = t("login.errPasswordShort");
      return;
    }
    if (password.value !== confirmPassword.value) {
      error.value = t("login.errPasswordMismatch");
      return;
    }
  }
  busy.value = true;
  error.value = "";
  try {
    const result = needsSetup.value
      ? await api.authSetup(name.value.trim(), password.value)
      : await api.login(name.value.trim(), password.value);
    setSession(result.token, result.actor);
    password.value = "";
    confirmPassword.value = "";
    const next =
      typeof route.query.next === "string" && route.query.next.startsWith("/") ? route.query.next : "/chat/new";
    await router.replace(needsSetup.value ? "/ledger" : next);
  } catch (item) {
    error.value = item instanceof Error ? item.message : needsSetup.value ? t("login.errSetupFailed") : t("login.errLoginFailed");
    if (needsSetup.value && (item as { status?: number }).status === 409) {
      needsSetup.value = false;
    }
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <main class="login-page">
    <form class="login-card" @submit.prevent="submit">
      <div class="login-head-bar">
        <div class="login-mark">
          <BrandMark tone="light" :size="34" />
          <div class="login-mark-text">
            <span>PULLA</span>
            <small v-if="locale === 'zh'">{{ t("brand.subtitle") }}</small>
          </div>
        </div>
        <button
          type="button"
          class="lang-toggle lang-toggle-light"
          :title="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
          :aria-label="locale === 'zh' ? t('lang.switchToEn') : t('lang.switchToZh')"
          @click="toggleLocale()"
        >
          {{ t("lang.toggleLogin") }}
        </button>
      </div>
      <template v-if="checking">
        <div class="login-title-group">
          <h1>{{ t("login.connecting") }}</h1>
          <p class="muted">{{ t("login.checkingInit") }}</p>
        </div>
      </template>
      <template v-else-if="needsSetup">
        <div class="login-title-group">
          <h1>{{ t("login.setupTitle") }}</h1>
          <p class="muted">{{ t("login.setupSubtitle") }}</p>
        </div>
        <div class="login-fields">
          <label class="field">
            {{ t("login.adminUsername") }}
            <input v-model="name" autocomplete="username" autofocus :placeholder="t('login.usernamePlaceholder')" />
          </label>
          <label class="field">
            {{ t("login.setPassword") }}
            <input
              v-model="password"
              type="password"
              autocomplete="new-password"
              :placeholder="t('login.setPasswordPlaceholder')"
            />
          </label>
          <label class="field">
            {{ t("login.confirmPassword") }}
            <input
              v-model="confirmPassword"
              type="password"
              autocomplete="new-password"
              :placeholder="t('login.confirmPasswordPlaceholder')"
            />
          </label>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <button
          class="btn primary block login-submit"
          type="submit"
          :disabled="busy || !name.trim() || !password || !confirmPassword"
        >
          {{ busy ? t("login.creating") : t("login.createAndEnter") }}
        </button>
        <p class="hint login-foot">{{ t("login.setupHint") }}</p>
      </template>
      <template v-else>
        <div class="login-title-group">
          <h1>{{ t("login.title") }}</h1>
          <p class="muted">{{ t("login.subtitle") }}</p>
        </div>
        <div class="login-fields">
          <label class="field">
            {{ t("login.username") }}
            <input v-model="name" autocomplete="username" autofocus :placeholder="t('login.usernamePlaceholder')" />
          </label>
          <label class="field">
            {{ t("login.password") }}
            <input v-model="password" type="password" autocomplete="current-password" :placeholder="t('login.passwordPlaceholder')" />
          </label>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <button class="btn primary block login-submit" type="submit" :disabled="busy || !name.trim() || !password">
          {{ busy ? t("login.signingIn") : t("login.signIn") }}
        </button>

        <p class="hint login-foot">{{ t("login.forgotHint") }}</p>
      </template>
    </form>
  </main>
</template>
