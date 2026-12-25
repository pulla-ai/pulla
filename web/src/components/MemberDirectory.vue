<script setup lang="ts">
import ConfirmButton from "./ConfirmButton.vue";
import { computed, onMounted, ref, watch } from "vue";
import { api, request } from "../api";
import { groups, memberNames, roleLabel, roleLabels, type Group, type Member } from "../directory";
import { t } from "../i18n";
import DetailDrawer from "./DetailDrawer.vue";

const props = defineProps<{ groupMode: boolean }>();
const teams = ref<Group[]>([]), members = ref<Member[]>([]), people = ref<string[]>([]);
const assignments = ref<{kind:string; title:string}[]>([]);
const query = ref(""), role = ref(""), page = ref(0), total = ref(0), error = ref(""), busy = ref(false);
const member = ref<Member>(), group = ref<Group>(), showAdd = ref(false), search = ref("");
const name = ref(""), password = ref(""), size = 15;
let sequence = 0;
const teamNames = computed(() => Object.fromEntries(teams.value.map(g => [g.id,g.name])));
async function load() {
  const seq = ++sequence;
  const params = new URLSearchParams({ q: query.value, role: role.value, limit: String(size), offset: String(page.value * size) });
  try {
    const [g, m] = await Promise.all([groups(), request<{accounts: Member[]; total: number}>("/api/auth/accounts?" + params)]);
    if (sequence === seq) { teams.value = g; members.value = m.accounts; total.value = m.total; }
  } catch (e) { if (sequence === seq) error.value = String(e); }
}
watch([query,role], () => { page.value = 0; });
watch([query,role,page], load);
watch(() => props.groupMode, () => { group.value = undefined; member.value = undefined; error.value = ""; query.value = ""; });
onMounted(load);
const revokeStatus = ref("");
async function editMember(row: Member) {
  revokeStatus.value = "";
  try {
    const [templates, catalog] = await Promise.all([api.listTemplates(),request<{templates:{kind:string;title:string;access_mode?:string}[]}>("/api/work/templates")]);
    assignments.value = [...new Map([...templates.templates,...catalog.templates].filter(t => t.kind && t.access_mode === "scoped").map(t => [t.kind,t])).values()];
    member.value = { ...row, groups:[...row.groups], roles:[...row.roles], direct_templates:[...row.direct_templates] };
    error.value = "";
  } catch(e) { error.value = String(e); }
}
async function editGroup(item?: Group) {
  try {
    people.value = await memberNames();
    search.value = ""; error.value = "";
    group.value = item ? {...item, members: [...item.members || []]} : {id:"",name:"",description:"",members:[]};
  } catch(e) { error.value = String(e); }
}
async function save(action: string) {
  if (busy.value) return;
  busy.value = true; error.value = "";
  try {
    if (action === "revokeTokens" && member.value) {
      const result = await request<{revoked:number}>("/api/admin/accounts/"+encodeURIComponent(member.value.name)+"/tokens",{method:"DELETE"});
      revokeStatus.value = t("admin.revokedTokensNotice", { count: result.revoked });
      return;
    } else if (action === "add") {
      await api.createAccount(name.value.trim(), password.value);
      query.value = name.value.trim(); name.value = ""; password.value = ""; showAdd.value = false;
    } else if (member.value) {
      await request("/api/auth/accounts/"+encodeURIComponent(member.value.name)+"/roles", {method:"PUT",body:JSON.stringify(member.value)});
      member.value = undefined;
    } else if (group.value) {
      const g = group.value, path = "/api/groups" + (g.id ? "/" + g.id : "");
      if (action === "delete") {
        if (!window.confirm(t("admin.deleteGroupConfirm", { name: g.name }))) return;
        await request(path,{method:"DELETE"});
      } else {
        await request(path,{method:g.id ? "PUT":"POST",body:JSON.stringify(g)});
      }
      group.value = undefined;
    }
    await load();
  } catch (e) { error.value = String(e); } finally { busy.value = false; }
}
</script>
<template>
  <section class="card-block">
    <header class="card-head"><h2 class="card-title">{{ groupMode ? t("admin.tabGroups") : t("admin.teamMembers") }} · {{ groupMode ? teams.length : total }}</h2>
      <button class="btn primary" @click="groupMode ? editGroup() : showAdd = !showAdd">{{ groupMode ? t("admin.newGroup") : showAdd ? t("admin.cancelAdd") : t("admin.addMember") }}</button></header>
    <p v-if="error && !member && !group" class="error" role="alert">{{ error }}</p>
    <form v-if="!groupMode && showAdd" class="form-grid" @submit.prevent="save('add')">
      <label class="field">{{ t("admin.username") }}<input v-model="name" required maxlength="40"></label>
      <label class="field">{{ t("admin.initialPassword") }}<input v-model="password" type="password" minlength="8" autocomplete="new-password" required></label>
      <button class="btn" :disabled="busy">{{ t("admin.addMember") }}</button>
    </form>
    <template v-if="groupMode">
      <p v-if="!teams.length" class="hint">{{ t("admin.emptyGroupsHint") }}</p>
      <div v-else class="directory-list">
        <button v-for="g in teams" :key="g.id" class="directory-row group-row" @click="editGroup(g)">
          <span class="member-name">{{ g.name }}</span>
          <span class="member-muted">{{ g.description || t("admin.noGroupDesc") }}</span>
          <span class="member-action">{{ t("admin.memberCount", { count: g.members?.length || 0 }) }}</span>
        </button>
      </div>
    </template>
    <template v-else>
      <div class="member-filter-bar">
        <input v-model="query" class="filter-search" type="search" :placeholder="t('admin.searchMembers')" :aria-label="t('admin.searchMembers')" />
        <select v-model="role" class="filter-select" :aria-label="t('admin.filterByRoleAria')">
          <option value="">{{ t("admin.allRoles") }}</option>
          <option value="member">{{ t("admin.regularMember") }}</option>
          <option v-for="(label,id) in roleLabels()" :key="id" :value="id">{{ label }}</option>
        </select>
      </div>
      <p v-if="!members.length" class="hint">{{ t("admin.noMatchingMembers") }}</p>
      <div v-else class="directory-list">
        <button v-for="m in members" :key="m.name" class="directory-row member-row" @click="editMember(m)">
          <span class="member-ident">
            <span class="member-avatar" aria-hidden="true">{{ (m.name[0] || "?").toUpperCase() }}</span>
            <span class="member-info">
              <span class="member-name" :title="m.name">{{ m.name }}</span>
              <span v-for="r in m.roles" :key="r" class="role-chip admin-chip">{{ roleLabel(r) }}</span>
              <span v-if="!m.roles.length" class="role-chip muted-chip">{{ t("admin.regularMember") }}</span>
              <span v-if="m.groups.length" class="member-groups">{{ m.groups.map(g => teamNames[g]).filter(Boolean).join(t("admin.listSep")) }}</span>
            </span>
          </span>
          <span class="member-action">{{ t("admin.manageArrow") }}</span>
        </button>
      </div>
      <footer v-if="page || total > size" class="toolbar member-pager"><button class="btn compact" :disabled="!page" @click="page--">{{ t("admin.prevPage") }}</button><span class="member-muted">{{ page+1 }} / {{ Math.max(1, Math.ceil(total/size)) }}</span><button class="btn compact" :disabled="(page+1)*size >= total" @click="page++">{{ t("admin.nextPage") }}</button></footer>
    </template>
  </section>
  <DetailDrawer v-if="group || member" :title="member?.name || group?.name || t('admin.newGroup')" @close="group=undefined;member=undefined">
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <template v-if="member">
      <h3>{{ t("admin.adminRoles") }}</h3><label v-for="(label,r) in roleLabels()" :key="r"><input type="checkbox" v-model="member.roles" :value="r"> {{ label }}</label>
      <h3>{{ t("admin.externalAccess") }}</h3><ConfirmButton btn-class="btn ghost danger sm" :label="t('admin.revokeAllTokens')" :confirm-text="t('admin.confirmRevoke')" :cancel-text="t('admin.cancel')" :disabled="busy" :message="t('admin.revokeConfirmMsg', { name: member.name })" @confirm="save('revokeTokens')" /><p role="status" v-if="revokeStatus">{{ revokeStatus }}</p>
      <h3>{{ t("admin.memberGroups") }}</h3><label v-for="g in teams" :key="g.id"><input type="checkbox" v-model="member.groups" :value="g.id"> {{ g.name }}</label><small v-if="!teams.length">{{ t("admin.noGroups") }}</small>
      <h3>{{ t("admin.directTemplates") }}</h3><label v-for="tpl in assignments" :key="tpl.kind"><input type="checkbox" v-model="member.direct_templates" :value="tpl.kind"> {{ tpl.title }}</label><small v-if="!assignments.length">{{ t("admin.noScopedTemplates") }}</small>
    </template>
    <div v-else-if="group" class="form-grid">
      <label class="field">{{ t("admin.groupName") }}<input v-model="group.name" required></label><label class="field">{{ t("admin.groupDesc") }}<input v-model="group.description"></label>
      <label class="field">{{ t("admin.selectMembers") }}<input v-model="search" type="search" :placeholder="t('admin.searchAccounts')"></label>
      <label v-for="n in people.filter(n => n.includes(search))" :key="n"><input type="checkbox" v-model="group.members" :value="n"> {{ n }}</label>
    </div>
    <template #footer><div class="toolbar"><button class="btn primary" :disabled="busy" @click="save('edit')">{{ t("admin.save") }}</button><button v-if="group?.id" class="btn danger" :disabled="busy" @click="save('delete')">{{ t("admin.deleteGroup") }}</button></div></template>
  </DetailDrawer>
</template>
<style scoped>
.member-filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  margin: 14px 0 8px;
}
.member-filter-bar .filter-search {
  flex: 5 1 150px;
  min-width: 0;
}
.member-filter-bar .filter-select {
  flex: 1 1 138px;
  max-width: 180px;
  min-width: 138px;
}
.directory-list {
  display: grid;
}
.directory-row {
  width: 100%;
  text-align: left;
  border: 0;
  border-bottom: 1px solid #f0ebe2;
  background: transparent;
  color: inherit;
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
  align-items: center;
  padding: 11px 10px;
  border-radius: 8px;
  cursor: pointer;
  transition: background-color 0.14s ease;
}
.directory-row.group-row {
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr) auto;
}
.directory-row:last-child {
  border-bottom-color: transparent;
}
.directory-row:hover {
  background: var(--surface-soft, #faf7f2);
}
.member-ident {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
.member-avatar {
  flex: 0 0 auto;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: #f0e8da;
  border: 1px solid #e2d6c3;
  color: #5b4c39;
  font-size: 12px;
  font-weight: 600;
  display: grid;
  place-items: center;
}
.member-name {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.member-info {
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  align-items: center;
}
.role-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.45;
  white-space: nowrap;
}
.role-chip.admin-chip {
  background: var(--brand-soft, #f7ece1);
  color: var(--brand, #8a4b12);
  font-weight: 500;
}
.role-chip.muted-chip {
  background: #f3efe7;
  color: var(--muted);
}
.member-groups,
.member-muted {
  font-size: 12.5px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.member-action {
  font-size: 12.5px;
  color: var(--muted);
  white-space: nowrap;
  transition: color 0.14s ease;
}
.directory-row:hover .member-action {
  color: var(--brand, #8a4b12);
}
.toolbar {
  margin: 14px 0;
  flex-wrap: wrap;
}
.member-pager {
  margin: 12px 0 0;
  justify-content: flex-end;
}
label:not(.field) {
  display: inline-flex;
  gap: 6px;
  margin: 4px 12px 4px 0;
  align-items: center;
}
</style>
