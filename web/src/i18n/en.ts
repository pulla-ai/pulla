import type { zh } from "./zh";
import { coreEn } from "./locales/core.en";
import { chatEn } from "./locales/chat.en";
import { workEn } from "./locales/work.en";
import { studioEn } from "./locales/studio.en";
import { adminEn } from "./locales/admin.en";
import { settingsEn } from "./locales/settings.en";

export const en = {
  ...coreEn,
  ...chatEn,
  ...workEn,
  ...studioEn,
  ...adminEn,
  ...settingsEn,
} as const satisfies Record<keyof typeof zh, string>;
