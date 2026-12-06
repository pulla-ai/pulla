import { createApp } from "vue";
import App from "./App.vue";
import { router } from "./router";
import "./styles.css";
import { applyPrefs } from "./prefs";
import { initI18n, locale } from "./i18n";
import { registerLocaleReader } from "./api";

applyPrefs();
registerLocaleReader(() => locale.value);
initI18n();

createApp(App).use(router).mount("#app");
