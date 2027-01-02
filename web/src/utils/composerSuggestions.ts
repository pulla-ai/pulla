import { computed, ref, watch, type Ref } from "vue";
import { api, type SkillOrigin, type WorkspaceFile } from "../api";
import { fileApi } from "../fileApi";

const perLocation = 8;

// Session paths are relative. Account paths stay absolute so two files with
// the same name remain distinct and a reference never becomes an upload.
export function useComposerSuggestions(
  text: Ref<string>,
  files: Ref<WorkspaceFile[]>,
  sessionSkills: () => SkillOrigin[] | undefined,
  draft: Readonly<Ref<string>>,
) {
  const accountSkills = ref<SkillOrigin[]>([]);
  const skills = computed(() => {
    const current = sessionSkills();
    return current?.length ? current : accountSkills.value;
  });
  const needsSkills = computed(() => text.value.startsWith("/") && !text.value.includes("\n") && !sessionSkills()?.length);
  watch([needsSkills, draft], async ([needed], _, onCleanup) => {
    accountSkills.value = [];
    if (!needed) return;
    let active = true;
    onCleanup(() => { active = false; });
    try {
      const result = await api.mySkills();
      if (active) accountSkills.value = result.skills.filter((item) => item.enabled);
    } catch { /* Built-in commands still work offline. */ }
  }, { immediate: true });

  const mentionDismissed = ref(false);
  watch(text, () => { mentionDismissed.value = false; });
  const mentionQuery = computed(() =>
    mentionDismissed.value ? null : text.value.match(/(?:^|\s)@([^\s@"]*)$/)?.[1] ?? null,
  );
  const accountFiles = ref<WorkspaceFile[]>([]);
  const loadingFiles = ref(false);
  watch([mentionQuery, draft], ([query], _, onCleanup) => {
    accountFiles.value = [];
    loadingFiles.value = query !== null;
    if (query === null) return;
    let active = true;
    async function search(query: string) {
      const results = await Promise.allSettled(
        ["/pulla/files", "/pulla/home"].map((root) => fileApi.list(root, { query, limit: perLocation })),
      );
      if (!active) return;
      accountFiles.value = results.flatMap((result) => result.status === "fulfilled" ? result.value.files : []);
      loadingFiles.value = false;
    }
    // Opening the menu lists each root. Only recursive name searches need debouncing.
    const timer = query ? setTimeout(() => search(query), 180) : undefined;
    if (!query) void search(query);
    onCleanup(() => { active = false; clearTimeout(timer); });
  }, { immediate: true });

  const mentionItems = computed(() => {
    const query = mentionQuery.value?.toLowerCase();
    if (query == null) return [];
    const local = files.value.filter((file) => file.path && file.path !== "shared" && file.path.toLowerCase().includes(query));
    return [...local.slice(0, perLocation), ...accountFiles.value];
  });
  return { skills, mentionQuery, mentionItems, loadingFiles, mentionDismissed };
}
