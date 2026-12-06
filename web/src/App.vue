<script setup lang="ts">
import { onBeforeUnmount, ref } from "vue";
import { useRouter } from "vue-router";
import { getActor, observeSession, setUnauthorizedHandler } from "./api";

const router = useRouter();
const actor = ref(getActor());
const switching = ref(false);
setUnauthorizedHandler(() => {
  const route = router.currentRoute.value;
  if (route.path !== "/login") void router.replace({ path: "/login", query: { next: route.fullPath } });
});
const unsubscribe = observeSession((next, previous, external) => {
  actor.value = next;
  if (external || (previous && next)) {
    switching.value = true;
    void router.replace(next ? "/chat/new" : "/login").finally(() => {
      if (actor.value === next) switching.value = false;
    });
  }
});
onBeforeUnmount(unsubscribe);
</script>

<template>
  <router-view v-if="!switching && (actor || $route.meta.public)" :key="actor" />
</template>
