import { coreZh } from "./locales/core.zh";
import { chatZh } from "./locales/chat.zh";
import { workZh } from "./locales/work.zh";
import { studioZh } from "./locales/studio.zh";
import { adminZh } from "./locales/admin.zh";
import { settingsZh } from "./locales/settings.zh";

export const zh = {
  ...coreZh,
  ...chatZh,
  ...workZh,
  ...studioZh,
  ...adminZh,
  ...settingsZh,
} as const;

export type MessageKey = keyof typeof zh;
