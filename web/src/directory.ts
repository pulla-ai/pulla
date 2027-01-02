import { request } from "./api";
import { t } from "./i18n";

export function templateTags(text: string) {
  const tags = [...new Set(text.split(/[,，、]/).map(label => label.trim()).filter(Boolean))];
  return tags.length <= 8 && tags.every(label => [...label].length <= 32) ? tags : null;
}

export function roleLabels(): Record<string, string> {
  return {
    super_admin: t("admin.roleSuperAdmin"),
    template_admin: t("admin.roleTemplateAdmin"),
    connector_admin: t("admin.roleConnectorAdmin"),
    skill_admin: t("admin.roleSkillAdmin"),
    mcp_admin: t("admin.roleMcpAdmin"),
  };
}
export function roleLabel(role: string): string {
  return roleLabels()[role] || role;
}
export interface Member { name: string; roles: string[]; groups: string[]; direct_templates: string[] }
export interface Group { id: string; name: string; description?: string; members?: string[] }
export interface Policy { access_mode: string; tags: string[]; allowed_groups: string[]; allowed_actors: string[]; visibility?: "enterprise_archive" | "private" | string }
export async function memberNames() {
  const names: string[] = [];
  for (let offset = 0; ; offset += 200) {
    const result = await request<{ accounts: {name: string}[]; more: boolean }>(`/api/auth/accounts?offset=${offset}&limit=200`);
    names.push(...result.accounts.map(m => m.name));
    if (!result.more) return names;
  }
}
export const groups = async () => (await request<{ groups: Group[] }>("/api/groups")).groups;
