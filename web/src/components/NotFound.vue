<script setup lang="ts">
import { useRoute } from "vue-router";
import { t } from "../i18n";
const route = useRoute();
</script>
<template>
  <section class="page">
    <h1 class="title">{{ t("notFound.title") }}</h1>
    <p class="muted">{{ t("notFound.desc", { path: route.fullPath }) }}</p>
    <RouterLink class="btn primary" to="/chat/new">{{ t("notFound.backToChat") }}</RouterLink>
  </section>
</template>
